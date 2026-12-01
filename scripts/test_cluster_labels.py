"""Mock-only tests for model naming, incremental cache, and immutable structure."""
import copy
import json
import os
from pathlib import Path
import sqlite3
import threading
import unittest
from unittest.mock import patch
import urllib.error
import tempfile
import uuid

import cluster_labels as labels
from hierarchy import ensure_hierarchy, validate_hierarchy, _digest, PARAMETERS


def fixture(names=("MCP", "IDE", "Codex"), roots=None):
    roots = roots or [0] * len(names)
    return ensure_hierarchy({"names": list(names),
        "nd": [[10, roots[i], .8, i / 10, -i / 20] for i in range(len(names))],
        "ed": [[a, b, 1.] for a in range(len(names)) for b in range(a + 1, len(names)) if roots[a] == roots[b]],
        "comms": [{"id": root, "size": roots.count(root)} for root in sorted(set(roots))],
        "layout": {"version": "fixture", "unchanged": [1, 2]}, "built": "fixed"})


def mixed_fixture():
    names = ["MCP", "Codex", "IDE", "SFT", "GRPO", "CoT", "PostgreSQL", "MongoDB", "Vector Search", "unplaced"]
    graph = {"names": names, "nd": [[10, 0, .8, i / 10, 0] for i in range(len(names))],
             "ed": [[a, b, 1.] for start in (0, 3, 6) for a in range(start, start + 3)
                    for b in range(a + 1, start + 3)] + [[0, 3, .001], [3, 6, .001]],
             "comms": [{"id": 0, "size": len(names)}]}
    with patch.dict(PARAMETERS, {"eligible_concepts": 9, "min_child_concepts": 3}):
        return ensure_hierarchy(graph)


def resign(graph):
    h = graph["hierarchy"]
    h["content_signature"] = _digest({k: v for k, v in h.items() if k != "content_signature"})


def response(body, *, title="模型生成的主题", status="supported", evidence=None, model=None):
    data = json.loads(body["messages"][1]["content"])
    output = {"display_name": title, "label_status": status,
              "label_evidence": evidence if evidence is not None else [data["members"][0]["name"]]}
    return {"id": "request-" + _digest(data)[:12], "model": model or body["model"],
            "choices": [{"finish_reason": "stop", "message": {"content": json.dumps(output, ensure_ascii=False),
                         "reasoning": "DO_NOT_PERSIST_REASONING"}}],
            "usage": {"prompt_tokens": 12, "completion_tokens": 5, "total_tokens": 17,
                      "private_field": "DO_NOT_PERSIST_PRIVATE_METADATA"}}


class Transport:
    def __init__(self, fn=None):
        self.calls = []
        self.lock = threading.Lock()
        self.fn = fn or response

    def __call__(self, body):
        with self.lock:
            self.calls.append(copy.deepcopy(body))
        return self.fn(body)


class ClusterLabelTests(unittest.TestCase):
    def cache_path(self):
        temp = tempfile.TemporaryDirectory(dir=os.environ.get("METALAYER_LABEL_TEST_DIR"))
        self.addCleanup(temp.cleanup)
        base = Path(temp.name)
        return base / ("mock-label-cache-" + uuid.uuid4().hex + ".sqlite")

    def test_request_body_contains_only_authorized_model_parameters(self):
        client = Transport()
        labels.ensure_labels(fixture(), request_fn=client)
        self.assertEqual(len(client.calls), 1)
        body = client.calls[0]
        self.assertEqual(set(body), {"model", "reasoning", "messages"})
        self.assertEqual(body["model"], "deepseek/deepseek-v4.1-flash")
        self.assertEqual(body["reasoning"], {"effort": "high"})
        self.assertEqual([m["role"] for m in body["messages"]], ["system", "user"])

    def test_full_members_and_df_not_only_representatives(self):
        graph = fixture([f"concept-{i}" for i in range(30)])
        client = Transport()
        labels.ensure_labels(graph, request_fn=client)
        data = json.loads(client.calls[0]["messages"][1]["content"])
        self.assertEqual(len(data["representatives"]), 12)
        self.assertEqual(data["members"], [{"name": n, "df": 10} for n in sorted(graph["names"])])
        self.assertEqual(data["concept_count"], 30)
        self.assertIsNone(data["parent_context"])
        self.assertNotIn("id", data)
        self.assertNotIn(graph["hierarchy"]["structure_revision"], json.dumps(data))

    def test_leaf_first_parent_context_and_residual_no_call(self):
        graph = mixed_fixture()
        events, client = [], Transport()
        result = labels.ensure_labels(graph, request_fn=client, progress=events.append, workers=4)
        nodes = result["hierarchy"]["nodes"]
        expected = sum(not n["is_residual"] for n in nodes)
        self.assertEqual(len(client.calls), expected)
        inputs = [json.loads(c["messages"][1]["content"]) for c in client.calls]
        self.assertEqual([v["level"] for v in inputs], [2, 2, 2, 1])
        parent = inputs[-1]
        self.assertEqual(len(parent["children"]), 4)
        self.assertIn("未细分成员", [c["display_name"] for c in parent["children"]])
        self.assertTrue(all(v["parent_context"]["concept_count"] == 10 for v in inputs[:-1]))
        self.assertEqual(len(parent["members"]), 10)
        self.assertEqual(events[-1]["completed"], len(nodes))
        self.assertEqual(events[-1]["total"], len(nodes))
        residual = next(n for n in nodes if n["is_residual"])
        self.assertEqual(residual["label_source"], "hierarchy_residual")
        self.assertIsNone(residual["label_response_model"])

    def test_all_structure_coordinates_and_source_input_unchanged(self):
        graph = mixed_fixture()
        original = copy.deepcopy(graph)
        result = labels.ensure_labels(graph, request_fn=Transport())
        self.assertEqual(graph, original)
        for key in graph:
            if key != "hierarchy":
                self.assertEqual(graph[key], result[key], key)
        for key in graph["hierarchy"]:
            if key not in {"nodes", "content_signature"}:
                self.assertEqual(graph["hierarchy"][key], result["hierarchy"][key], key)
        for old, new in zip(graph["hierarchy"]["nodes"], result["hierarchy"]["nodes"]):
            self.assertEqual(old, {k: v for k, v in new.items() if k not in labels.LABEL_FIELDS})
        validate_hierarchy(result, require_current=False)
        labels.validate_labels(result)

    def test_cache_reuses_successful_generation(self):
        path, graph, first = self.cache_path(), fixture(), Transport()
        initial = labels.ensure_labels(graph, cache_path=path, request_fn=first)
        later = Transport(lambda b: self.fail("cached request unexpectedly called provider"))
        again = labels.ensure_labels(graph, cache_path=path, request_fn=later)
        self.assertEqual(initial, again)
        self.assertEqual(len(first.calls), 1)
        self.assertEqual(later.calls, [])

    def test_embedded_current_labels_reuse_without_credentials_or_cache(self):
        initial = labels.ensure_labels(fixture(), request_fn=Transport())
        with patch.dict(os.environ, {}, clear=True):
            again = labels.ensure_labels(initial)
        self.assertEqual(initial, again)

    def test_member_df_change_invalidates_cache(self):
        path, graph, client = self.cache_path(), fixture(), Transport()
        labels.ensure_labels(graph, cache_path=path, request_fn=client)
        changed = copy.deepcopy(graph)
        changed["nd"][0][0] += 1
        changed = ensure_hierarchy(changed)
        labels.ensure_labels(changed, cache_path=path, request_fn=client)
        self.assertEqual(len(client.calls), 2)

    def test_prompt_model_and_effort_changes_invalidate_cache(self):
        for field, value in (("MODEL", "another/model"), ("EFFORT", "medium")):
            with self.subTest(field=field):
                path, graph, client = self.cache_path(), fixture(), Transport()
                labels.ensure_labels(graph, cache_path=path, request_fn=client)
                with patch.object(labels, field, value):
                    labels.ensure_labels(graph, cache_path=path, request_fn=client)
                self.assertEqual(len(client.calls), 2)
        path, client = self.cache_path(), Transport()
        labels.ensure_labels(fixture(), cache_path=path, request_fn=client)
        with patch.object(labels, "_load_prompt", return_value=("new prompt", "a" * 64)):
            labels.ensure_labels(fixture(), cache_path=path, request_fn=client)
        self.assertEqual(len(client.calls), 2)

    def test_global_revision_and_cluster_id_are_not_cache_keys(self):
        path, client = self.cache_path(), Transport()
        one = fixture(["alpha", "beta", "gamma", "delta"], [0, 0, 1, 1])
        labels.ensure_labels(one, cache_path=path, request_fn=client)
        moved_ids = fixture(["alpha", "beta", "gamma", "delta"], [7, 7, 9, 9])
        self.assertNotEqual(one["hierarchy"]["structure_revision"], moved_ids["hierarchy"]["structure_revision"])
        labels.ensure_labels(moved_ids, cache_path=path, request_fn=client)
        self.assertEqual(len(client.calls), 2)
        changed = fixture(["alpha", "beta", "gamma", "delta", "epsilon"], [7, 7, 9, 9, 9])
        labels.ensure_labels(changed, cache_path=path, request_fn=client)
        self.assertEqual(len(client.calls), 3)

    def test_successful_request_checkpoint_survives_later_failure(self):
        path, graph = self.cache_path(), fixture(["a", "b", "c", "d"], [0, 0, 1, 1])
        def fail_second(body):
            if json.loads(body["messages"][1]["content"])["members"][0]["name"] == "c":
                raise RuntimeError("secret-provider-body")
            return response(body)
        client = Transport(fail_second)
        with self.assertRaisesRegex(labels.LabelingError, "after_2_attempts") as failure:
            labels.ensure_labels(graph, cache_path=path, request_fn=client, workers=1)
        self.assertNotIn("secret-provider-body", str(failure.exception))
        with sqlite3.connect(path) as db:
            self.assertEqual(db.execute("SELECT count(*) FROM cluster_labels_v2").fetchone()[0], 1)
        resumed = Transport()
        labels.ensure_labels(graph, cache_path=path, request_fn=resumed, workers=1)
        self.assertEqual(len(resumed.calls), 1)
        self.assertNotIn("labeling_version", graph["hierarchy"])

    def test_invalid_result_retried_once_with_safe_repair(self):
        count = 0
        def one_invalid(body):
            nonlocal count
            count += 1
            return response(body, evidence=["not-a-member"] if count == 1 else None)
        client = Transport(one_invalid)
        labels.ensure_labels(fixture(), request_fn=client)
        self.assertEqual(len(client.calls), 2)
        self.assertEqual(len(client.calls[1]["messages"]), 3)
        self.assertIn("label_output_evidence_invalid", client.calls[1]["messages"][-1]["content"])

    def test_second_failure_aborts_without_fallback_name(self):
        client = Transport(lambda b: response(b, evidence=["invented"]))
        original = fixture()
        with self.assertRaisesRegex(labels.LabelingError, "after_2_attempts"):
            labels.ensure_labels(original, request_fn=client)
        self.assertEqual(len(client.calls), 2)
        self.assertFalse(any("display_name" in n for n in original["hierarchy"]["nodes"]))

    def test_empty_malformed_error_or_unfinished_provider_response_rejected(self):
        cases = [
            lambda b: {**response(b), "choices": []},
            lambda b: {**response(b), "error": {"message": "SECRET"}},
            lambda b: {**response(b), "choices": [{"finish_reason": "length", "message": {"content": "{}"}}]},
            lambda b: {**response(b), "choices": [{"finish_reason": "stop", "message": {"content": ""}}]},
            lambda b: {**response(b), "choices": [{"finish_reason": "stop", "message": {"content": "not JSON SECRET"}}]},
        ]
        for fn in cases:
            with self.subTest(fn=fn):
                client = Transport(fn)
                with self.assertRaises(labels.LabelingError) as error:
                    labels.ensure_labels(fixture(), request_fn=client)
                self.assertEqual(len(client.calls), 2)
                self.assertNotIn("SECRET", str(error.exception))

    def test_response_model_must_match_verified_identity(self):
        client = Transport(lambda b: response(b, model="unrelated/model"))
        with self.assertRaisesRegex(labels.LabelingError, "identity"):
            labels.ensure_labels(fixture(), request_fn=client)
        canonical = labels.ensure_labels(fixture(), request_fn=Transport(lambda b: response(b, model=labels.CANONICAL_MODEL)))
        self.assertEqual(canonical["hierarchy"]["nodes"][0]["label_response_model"], labels.CANONICAL_MODEL)

    def test_name_length_controls_fields_and_evidence_are_validated(self):
        for title in ("中" * 25, "with\rcontrol", "with\0control", "with\x7fcontrol", "[[Link]]", "未细分成员"):
            with self.subTest(title=repr(title)):
                with self.assertRaises(labels.LabelingError):
                    labels.ensure_labels(fixture(), request_fn=Transport(lambda b: response(b, title=title)))
        for kwargs in ({"evidence": []}, {"evidence": ["MCP", "MCP"]}, {"status": "wrong"}):
            with self.subTest(kwargs=kwargs):
                with self.assertRaises(labels.LabelingError):
                    labels.ensure_labels(fixture(), request_fn=Transport(lambda b: response(b, **kwargs)))
        labels.ensure_labels(fixture(), request_fn=Transport(lambda b: response(b, title="中" * 24)))

    def test_names_reject_markdown_html_and_unicode_controls_but_keep_technical_punctuation(self):
        for title in ("**数据库与检索**", "<b>数据库与检索</b>", "AI\u0085Agent", "__主题__",
                      "~~主题~~", "*主题*", "# 主题", "[主题](https://x)"):
            with self.subTest(title=repr(title)):
                with self.assertRaisesRegex(labels.LabelingError, "name_invalid"):
                    labels._validate_output({"display_name": title, "label_status": "supported",
                                             "label_evidence": ["MCP"]}, {"MCP"})
        for title in ("C# 与开发工具", "AI/Agent", "C++ 与数据库"):
            labels._validate_output({"display_name": title, "label_status": "supported",
                                     "label_evidence": ["MCP"]}, {"MCP"})

    def test_cache_payload_corruption_is_rejected_without_regeneration(self):
        path, graph = self.cache_path(), fixture()
        labels.ensure_labels(graph, cache_path=path, request_fn=Transport())
        with sqlite3.connect(path) as db:
            db.execute("UPDATE cluster_labels_v2 SET result_json='{}'")
        client = Transport()
        with self.assertRaisesRegex(labels.LabelingError, "signature"):
            labels.ensure_labels(graph, cache_path=path, request_fn=client)
        self.assertEqual(client.calls, [])

    def test_cache_input_binding_corruption_is_rejected(self):
        path, graph = self.cache_path(), fixture()
        labels.ensure_labels(graph, cache_path=path, request_fn=Transport())
        with sqlite3.connect(path) as db:
            db.execute("UPDATE cluster_labels_v2 SET input_json='{}'")
        with self.assertRaisesRegex(labels.LabelingError, "input_signature"):
            labels.ensure_labels(graph, cache_path=path, request_fn=Transport())

    def test_malformed_cache_file_is_rejected(self):
        path = self.cache_path()
        path.write_bytes(b"not sqlite")
        with self.assertRaisesRegex(labels.LabelingError, "cache_invalid"):
            labels.ensure_labels(fixture(), cache_path=path, request_fn=Transport())

    def test_reasoning_and_unapproved_metadata_are_not_persisted(self):
        path = self.cache_path()
        output = labels.ensure_labels(fixture(), cache_path=path, request_fn=Transport())
        self.assertNotIn("DO_NOT_PERSIST", json.dumps(output))
        with sqlite3.connect(path) as db:
            stored = db.execute("SELECT result_json FROM cluster_labels_v2").fetchone()[0]
        self.assertNotIn("DO_NOT_PERSIST", stored)
        self.assertEqual(output["hierarchy"]["nodes"][0]["label_usage"],
                         {"prompt_tokens": 12, "completion_tokens": 5, "total_tokens": 17})

    def test_same_schema_previous_prompt_or_model_readable_without_api(self):
        old = labels.ensure_labels(fixture(), request_fn=Transport())
        for patched in (patch.object(labels, "_load_prompt", return_value=("changed", "b" * 64)),
                        patch.object(labels, "MODEL", "different/model")):
            with patched:
                with self.assertRaisesRegex(labels.LabelingError, "not_current"):
                    labels.validate_labels(old)
                with patch.object(labels, "_openrouter", side_effect=AssertionError("reader called API")):
                    self.assertEqual(labels.validate_labels(old, require_current=False), old["hierarchy"])

    def test_unlabeled_legacy_graph_readable_but_partial_labels_fail(self):
        graph = fixture()
        self.assertEqual(labels.validate_labels(graph), graph["hierarchy"])
        graph["hierarchy"]["nodes"][0]["display_name"] = "partial"
        resign(graph)
        with self.assertRaises(labels.LabelingError):
            labels.validate_labels(graph, require_current=False)

    def test_label_input_and_revision_tampering_rejected(self):
        for field, value in (("display_name", "更改名称"), ("label_input_signature", "0" * 64),
                             ("label_response_model", "unrelated/model")):
            graph = labels.ensure_labels(fixture(), request_fn=Transport())
            graph["hierarchy"]["nodes"][0][field] = value
            resign(graph)
            with self.assertRaises(labels.LabelingError):
                labels.validate_labels(graph)

    def test_api_key_only_in_http_header_and_error_safe(self):
        body = {"model": labels.MODEL, "reasoning": {"effort": "high"}, "messages": []}
        captured = []
        def fake_urlopen(request, timeout):
            captured.append((request, timeout))
            raise urllib.error.HTTPError(request.full_url, 401, "TOKEN-SECRET", {}, None)
        with patch.dict(os.environ, {"OPENROUTER_API_KEY": "TOKEN-SECRET"}), patch.object(labels.urllib.request, "urlopen", side_effect=fake_urlopen):
            with self.assertRaisesRegex(labels.LabelingError, "http_401") as failure:
                labels._openrouter(body)
        self.assertNotIn("TOKEN-SECRET", str(failure.exception))
        self.assertEqual(captured[0][0].get_header("Authorization"), "Bearer TOKEN-SECRET")
        self.assertNotIn("TOKEN-SECRET", captured[0][0].data.decode())
        self.assertGreaterEqual(captured[0][1], 120)
        with patch.dict(os.environ, {}, clear=True):
            with self.assertRaisesRegex(labels.LabelingError, "KEY_missing"):
                labels._openrouter(body)

    def test_progress_callbacks_run_on_calling_thread_with_safe_fields(self):
        original_thread = threading.get_ident()
        events = []
        def progress(event):
            self.assertEqual(threading.get_ident(), original_thread)
            events.append(event)
        labels.ensure_labels(fixture(["a", "b", "c", "d"], [0, 0, 1, 1]),
                             request_fn=Transport(), progress=progress, workers=2)
        self.assertEqual(len(events), 2)
        self.assertNotIn("DO_NOT_PERSIST", json.dumps(events))
        self.assertTrue(all(not event["cached"] for event in events))

    def test_independent_clusters_can_call_provider_concurrently(self):
        barrier = threading.Barrier(2)
        def simultaneous(body):
            barrier.wait(timeout=5)
            return response(body)
        client = Transport(simultaneous)
        labels.ensure_labels(fixture(["a", "b", "c", "d"], [0, 0, 1, 1]),
                             request_fn=client, workers=2)
        self.assertEqual(len(client.calls), 2)

    def test_extra_model_output_fields_are_rejected(self):
        def extra_field(body):
            value = response(body)
            content = json.loads(value["choices"][0]["message"]["content"])
            content["explanation"] = "unrequested text"
            value["choices"][0]["message"]["content"] = json.dumps(content)
            return value
        client = Transport(extra_field)
        with self.assertRaisesRegex(labels.LabelingError, "fields_invalid"):
            labels.ensure_labels(fixture(), request_fn=client)
        self.assertEqual(len(client.calls), 2)


def named(names, request_fn=None, **kw):
    return labels.ensure_labels(fixture(names), request_fn=request_fn or Transport(), **kw)


def fail_transport(test):
    return Transport(lambda b: test.fail("reuse expected; provider called"))


class LabelReuseTests(unittest.TestCase):
    """成员与名称生成时重合 ≥70% 时沿用上一代名称，不调用模型。"""
    def cache_path(self):
        temp = tempfile.TemporaryDirectory(dir=os.environ.get("METALAYER_LABEL_TEST_DIR"))
        self.addCleanup(temp.cleanup)
        base = Path(temp.name)
        return base / ("mock-reuse-cache-" + uuid.uuid4().hex + ".sqlite")

    def test_df_change_keeps_previous_name_without_call(self):
        path, names = self.cache_path(), [f"c{i}" for i in range(20)]
        first = labels.ensure_labels(fixture(names), cache_path=path, request_fn=Transport(lambda b: response(b, title="原名称")))
        changed = copy.deepcopy(fixture(names)); changed["nd"][0][0] += 5
        changed = ensure_hierarchy(changed)
        stats = {}
        again = labels.ensure_labels(changed, cache_path=path, request_fn=fail_transport(self), previous=first, stats=stats)
        node, old = again["hierarchy"]["nodes"][0], first["hierarchy"]["nodes"][0]
        self.assertEqual(node["display_name"], "原名称")
        self.assertEqual(node["label_reused_from"], old["label_request_signature"])
        self.assertNotEqual(node["label_request_signature"], old["label_request_signature"])
        self.assertEqual(node["label_request_id"], old["label_request_id"])
        self.assertEqual((stats["reused"], stats["model"], stats["requests"]), (1, 0, 0))
        labels.validate_labels(again)
        self.assertEqual(again["hierarchy"]["labeling_reuse_policy"], labels.REUSE_POLICY)

    def test_without_previous_behaviour_is_unchanged(self):
        path, graph, client = self.cache_path(), fixture(), Transport()
        labels.ensure_labels(graph, cache_path=path, request_fn=client)
        changed = copy.deepcopy(graph); changed["nd"][0][0] += 1
        labels.ensure_labels(ensure_hierarchy(changed), cache_path=path, request_fn=client)
        self.assertEqual(len(client.calls), 2)

    def test_drift_is_measured_against_the_anchor_not_the_last_generation(self):
        path = self.cache_path()
        base = [f"c{i}" for i in range(20)]
        gen1 = labels.ensure_labels(fixture(base), cache_path=path, request_fn=Transport(lambda b: response(b, title="原名称")))
        gen2_names = base[:17] + ["n1", "n2", "n3"]                 # 与锚点重合 17/23 = 0.74，沿用
        gen2 = labels.ensure_labels(fixture(gen2_names), cache_path=path, request_fn=fail_transport(self), previous=gen1)
        self.assertEqual(gen2["hierarchy"]["nodes"][0]["display_name"], "原名称")
        gen3_names = base[:14] + ["n1", "n2", "n3", "n4", "n5", "n6"]  # 与上一代重合 17/23，但与锚点只有 14/26 = 0.54，重新命名
        client = Transport(lambda b: response(b, title="新名称"))
        gen3 = labels.ensure_labels(fixture(gen3_names), cache_path=path, request_fn=client, previous=gen2)
        self.assertEqual(len(client.calls), 1)
        self.assertEqual(gen3["hierarchy"]["nodes"][0]["display_name"], "新名称")
        self.assertNotIn("label_reused_from", gen3["hierarchy"]["nodes"][0])

    def test_large_member_change_calls_model(self):
        path, base = self.cache_path(), [f"c{i}" for i in range(10)]
        gen1 = labels.ensure_labels(fixture(base), cache_path=path, request_fn=Transport())
        client = Transport()
        labels.ensure_labels(fixture(base[:6] + ["x1", "x2", "x3", "x4"]), cache_path=path, request_fn=client, previous=gen1)
        self.assertEqual(len(client.calls), 1)

    def test_evidence_term_leaving_the_cluster_forces_a_new_name(self):
        path, base = self.cache_path(), [f"c{i:02d}" for i in range(20)]
        gen1 = labels.ensure_labels(fixture(base), cache_path=path, request_fn=Transport(lambda b: response(b, evidence=["c00"])))
        client = Transport()
        labels.ensure_labels(fixture(base[1:] + ["z"]), cache_path=path, request_fn=client, previous=gen1)
        self.assertEqual(len(client.calls), 1)

    def test_expired_anchors_are_renamed_oldest_first_with_a_cap(self):
        path = self.cache_path()
        names = [f"a{i}" for i in range(4)] + [f"b{i}" for i in range(4)] + [f"c{i}" for i in range(4)]
        roots = [0] * 4 + [1] * 4 + [2] * 4
        gen1 = labels.ensure_labels(fixture(names, roots), cache_path=path, request_fn=Transport(), now=1_000_000)
        changed = fixture(names, roots); changed["nd"][0][0] += 1; changed["nd"][5][0] += 1; changed["nd"][9][0] += 1
        changed = ensure_hierarchy(changed)
        client, stats = Transport(), {}
        with patch.object(labels, "REUSE_REFRESH_PER_BUILD", 1):
            labels.ensure_labels(changed, cache_path=path, request_fn=client, previous=gen1, stats=stats,
                                 now=1_000_000 + 31 * 86400)
        self.assertEqual(len(client.calls), 1)
        self.assertEqual((stats["refreshed"], stats["reused"], stats["model"]), (1, 2, 1))
        labels.ensure_labels(changed, cache_path=path, request_fn=fail_transport(self), previous=gen1,
                             now=1_000_000 + 10 * 86400)                            # 未到期：全部沿用

    def test_parent_renamed_only_when_a_child_name_changes(self):
        path = self.cache_path()
        gen1 = labels.ensure_labels(mixed_fixture(), cache_path=path, request_fn=Transport(lambda b: response(b, title="原名称")), now=0)
        changed = copy.deepcopy(mixed_fixture()); changed["nd"][0][0] += 1
        with patch.dict(PARAMETERS, {"eligible_concepts": 9, "min_child_concepts": 3}):
            changed = ensure_hierarchy(changed)
        labels.ensure_labels(changed, cache_path=path, request_fn=fail_transport(self), previous=gen1, now=10)
        client = Transport(lambda b: response(b, title="新名称"))
        with patch.object(labels, "REUSE_REFRESH_PER_BUILD", 1):
            out = labels.ensure_labels(changed, cache_path=path, request_fn=client, previous=gen1, now=31 * 86400 + 1)
        levels = [json.loads(c["messages"][1]["content"])["level"] for c in client.calls]
        self.assertEqual(levels, [2, 1])                                           # 一个子簇到期换名，父簇随之重命名
        labels.validate_labels(out)

    def test_previous_named_under_another_prompt_is_not_reused(self):
        path, names = self.cache_path(), [f"c{i}" for i in range(20)]
        gen1 = labels.ensure_labels(fixture(names), cache_path=path, request_fn=Transport())
        changed = copy.deepcopy(fixture(names)); changed["nd"][0][0] += 1
        client = Transport()
        with patch.object(labels, "_load_prompt", return_value=("new prompt", "c" * 64)):
            labels.ensure_labels(ensure_hierarchy(changed), cache_path=path, request_fn=client, previous=gen1)
        self.assertEqual(len(client.calls), 1)

    def test_reuse_can_be_switched_off(self):
        path, names = self.cache_path(), [f"c{i}" for i in range(20)]
        gen1 = labels.ensure_labels(fixture(names), cache_path=path, request_fn=Transport())
        changed = copy.deepcopy(fixture(names)); changed["nd"][0][0] += 1
        client = Transport()
        with patch.dict(os.environ, {"METALAYER_LABEL_REUSE": "0"}):
            labels.ensure_labels(ensure_hierarchy(changed), cache_path=path, request_fn=client, previous=gen1)
        self.assertEqual(len(client.calls), 1)

    def test_reuse_without_cache_rows_uses_previous_embedded_result(self):
        names = [f"c{i}" for i in range(20)]
        gen1 = labels.ensure_labels(fixture(names), request_fn=Transport(lambda b: response(b, title="原名称")))
        changed = copy.deepcopy(fixture(names)); changed["nd"][0][0] += 1
        out = labels.ensure_labels(ensure_hierarchy(changed), request_fn=fail_transport(self), previous=gen1)
        self.assertEqual(out["hierarchy"]["nodes"][0]["display_name"], "原名称")

    def test_reuse_field_tampering_rejected(self):
        names = [f"c{i}" for i in range(20)]
        gen1 = labels.ensure_labels(fixture(names), request_fn=Transport())
        changed = copy.deepcopy(fixture(names)); changed["nd"][0][0] += 1
        out = labels.ensure_labels(ensure_hierarchy(changed), request_fn=fail_transport(self), previous=gen1)
        for bad in ("zz", out["hierarchy"]["nodes"][0]["label_request_signature"]):
            broken = copy.deepcopy(out)
            broken["hierarchy"]["nodes"][0]["label_reused_from"] = bad
            broken["hierarchy"]["labeling_revision"] = labels._labels_revision(broken["hierarchy"])
            resign(broken)
            with self.assertRaisesRegex(labels.LabelingError, "reuse_invalid"):
                labels.validate_labels(broken)

    def test_generation_with_reused_names_reads_like_0_9_3(self):
        """回滚安全：去掉 label_reused_from 后修订号不变，旧版读取端（不认识这个字段）照样校验通过。"""
        names = [f"c{i}" for i in range(20)]
        gen1 = labels.ensure_labels(fixture(names), request_fn=Transport())
        changed = copy.deepcopy(fixture(names)); changed["nd"][0][0] += 1
        out = labels.ensure_labels(ensure_hierarchy(changed), request_fn=fail_transport(self), previous=gen1)
        self.assertIn("label_reused_from", out["hierarchy"]["nodes"][0])
        stripped = copy.deepcopy(out)
        for node in stripped["hierarchy"]["nodes"]:
            node.pop("label_reused_from", None)
        self.assertEqual(labels._labels_revision(stripped["hierarchy"]), out["hierarchy"]["labeling_revision"])

    def test_embedded_reused_labels_survive_from_current_rebuild(self):
        names = [f"c{i}" for i in range(20)]
        gen1 = labels.ensure_labels(fixture(names), request_fn=Transport())
        changed = copy.deepcopy(fixture(names)); changed["nd"][0][0] += 1
        gen2 = labels.ensure_labels(ensure_hierarchy(changed), request_fn=fail_transport(self), previous=gen1)
        again = labels.ensure_labels(gen2, request_fn=fail_transport(self))
        self.assertEqual(again["hierarchy"]["nodes"][0]["label_reused_from"], gen2["hierarchy"]["nodes"][0]["label_reused_from"])
        self.assertEqual(again["hierarchy"]["labeling_revision"], gen2["hierarchy"]["labeling_revision"])

    def test_match_predecessors_is_one_to_one_by_overlap(self):
        cur = {"r0": {"a", "b", "c"}, "r1": {"d", "e"}}
        prev = {"r1": {"a", "b", "c", "x"}, "r0": {"d", "e"}, "r2": {"a"}}
        self.assertEqual(labels.match_predecessors(cur, prev), {"r0": "r1", "r1": "r0"})
        self.assertEqual(labels.match_predecessors({"r0": {"a", "b"}}, {"r0": {"a", "x", "y"}}), {})

    def test_requests_carry_app_title_for_the_activity_page(self):
        captured = []
        def fake_urlopen(request, timeout):
            captured.append(request)
            raise urllib.error.HTTPError(request.full_url, 500, "x", {}, None)
        with patch.dict(os.environ, {"OPENROUTER_API_KEY": "k"}), patch.object(labels.urllib.request, "urlopen", side_effect=fake_urlopen):
            with self.assertRaises(labels.LabelingError):
                labels._openrouter({"model": labels.MODEL, "messages": []})
        self.assertEqual(captured[0].get_header("X-title"), "MetaLayer")
        self.assertTrue(captured[0].get_header("Http-referer"))


if __name__ == "__main__":
    unittest.main()
