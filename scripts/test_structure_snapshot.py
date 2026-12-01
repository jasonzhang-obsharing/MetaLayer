"""Snapshot integrity tests; fixtures stay under a sanctioned vault staging root."""
import hashlib
import copy
import json
import os
from pathlib import Path
import sqlite3
import unittest
from unittest.mock import patch
import tempfile
import uuid
import time
from types import SimpleNamespace

from hierarchy import ensure_hierarchy
import hierarchy
import structure_build as build
import structure_snapshot as snapshot


class StructureSnapshotTests(unittest.TestCase):
    @staticmethod
    def fake_provider(body):
        members = json.loads(body["messages"][1]["content"])["members"]
        return {"model": body["model"], "choices": [{"finish_reason": "stop", "message": {
            "content": json.dumps({"display_name": "示例主题", "label_status": "needs_review",
                                   "label_evidence": [members[0]["name"]]})}}]}

    def setUp(self):
        transport = patch("cluster_labels._openrouter", side_effect=self.fake_provider)
        transport.start()
        self.addCleanup(transport.stop)
        # 这些夹具只有两个概念、一篇笔记，没有向量存储；语义层（semantic_layer）另有自己的测试与真实数据构建验证
        # 簇对概括同理：它是命名之后的增强步骤，另有 test_relation_summaries；这里关掉，保持“只跑 Dashboard”的断言
        # 公司层同理：另有 test_company_layer；这里关掉
        no_semantic = patch.dict(os.environ, {"METALAYER_SEMANTIC": "0", "METALAYER_PAIR_SUMMARIES": "0", "METALAYER_COMPANY": "0"})
        no_semantic.start()
        self.addCleanup(no_semantic.stop)
        temp = tempfile.TemporaryDirectory(dir=os.environ.get("METALAYER_TEST_TMP"))
        self.addCleanup(temp.cleanup)
        self.work = Path(temp.name)
        env = patch.dict(os.environ, {"METALAYER_VAULT": str(self.work / "vault")})
        (self.work / "vault").mkdir()
        env.start()
        self.addCleanup(env.stop)
        self.cache = self.work / "app" / ".cache"
        self.cache.mkdir(parents=True)
        self.stage = self.work / "stage"
        self.stage.mkdir()
        self.graph = ensure_hierarchy({"names": ["Alpha", "Beta"],
            "nd": [[10, 0, 1, 0, 0], [10, 0, 1, 1, 1]], "ed": [[0, 1, .5, 8]],
            "comms": [{"id": 0, "size": 2, "top": [0, 1]}], "stats": {}, "built": "fixture"})
        self.revision = self.graph["hierarchy"]["structure_revision"]
        self.cache.joinpath("graph.json").write_text(json.dumps(self.graph))
        self.cache.joinpath("audit.json").write_text("{}")
        cx = sqlite3.connect(self.cache / "index.sqlite")
        cx.execute("CREATE TABLE notes(id INTEGER PRIMARY KEY, path TEXT)")
        cx.execute("INSERT INTO notes VALUES(1,'Alpha.md')")
        cx.commit()
        cx.close()

    def make_stage(self):
        build.backup_database(self.cache / "index.sqlite", self.stage / "index.sqlite")
        self.stage.joinpath("graph.json").write_text(json.dumps(self.graph))
        self.stage.joinpath("audit.json").write_text(json.dumps({"structure_revision": self.revision}))
        self.write_dashboard()
        manifest = {"schema": 1, "cache_root": str(self.cache),
            "source": build._source_identity(self.cache), "structure_revision": self.revision,
            "producer": snapshot.structure_code_identity(),
            "hashes": {name: snapshot.sha256(self.stage / name) for name in snapshot.FILES}}
        self.stage.joinpath("staging-manifest.json").write_text(json.dumps(manifest))
        return manifest

    def write_dashboard(self, graph=None):
        graph = copy.deepcopy(self.graph if graph is None else graph)
        revision = graph["hierarchy"]["structure_revision"]
        graph["layout"] = {"version": "cluster-hierarchy-layout-1.0", "structure_revision": revision}
        graph["audit"] = {"structure_revision": revision}
        html = '<script id="DATA" type="application/json">' + json.dumps(graph).replace("</", "<\\/") + '</script>'
        self.stage.joinpath("Dashboard.html").write_text(html)

    def refresh_hash(self, name):
        manifest = json.loads(self.stage.joinpath("staging-manifest.json").read_text())
        manifest["hashes"][name] = snapshot.sha256(self.stage / name)
        self.stage.joinpath("staging-manifest.json").write_text(json.dumps(manifest))

    def publish(self):
        self.make_stage()
        return build.publish(self.cache, self.stage, mirror_dashboard=False)

    def test_legacy_paths_do_not_create_or_require_pointer(self):
        paths = snapshot.load_paths(self.cache)
        self.assertEqual(paths["graph"], self.cache / "graph.json")
        self.assertIsNone(paths["revision"])
        self.assertFalse((self.cache / "structure-current.json").exists())

    def test_published_files_share_generation_and_revision(self):
        pointer = self.publish()
        paths = snapshot.load_paths(self.cache)
        self.assertEqual(paths["revision"], self.revision)
        self.assertEqual(paths["generation"], pointer["generation"])
        self.assertEqual(len({paths[key].parent for key in ("graph", "index", "audit", "dashboard")}), 1)
        self.assertEqual(self.cache.joinpath("graph.json").read_text(), json.dumps(self.graph))

    def test_hashes_are_cached_but_file_mutation_is_rejected(self):
        self.publish()
        paths = snapshot.load_paths(self.cache)
        with patch.object(snapshot, "sha256", side_effect=AssertionError("Rehashed immutable generation")):
            self.assertEqual(snapshot.load_paths(self.cache), paths)
        paths["audit"].chmod(0o644)
        paths["audit"].write_text("{}")
        with self.assertRaisesRegex(ValueError, "mutated_after_publish"):
            snapshot.load_paths(self.cache)

    def test_traversal_and_incomplete_pointer_fail_without_legacy_fallback(self):
        pointer = self.publish()
        pointer["generation"] = "../../outside"
        self.cache.joinpath("structure-current.json").write_text(json.dumps(pointer))
        with self.assertRaisesRegex(ValueError, "invalid_generation"):
            snapshot.load_paths(self.cache)
        pointer["generation"] = "safe"
        del pointer["hashes"]["audit.json"]
        self.cache.joinpath("structure-current.json").write_text(json.dumps(pointer))
        with self.assertRaisesRegex(ValueError, "complete_hashes"):
            snapshot.load_paths(self.cache)

    def test_corrupt_hash_is_rejected(self):
        pointer = self.publish()
        pointer["hashes"]["audit.json"] = "0" * 64
        self.cache.joinpath("structure-current.json").write_text(json.dumps(pointer))
        with self.assertRaisesRegex(ValueError, "hash_mismatch"):
            snapshot.load_paths(self.cache)

    def test_writable_wal_cannot_join_immutable_generation(self):
        self.publish()
        paths = snapshot.load_paths(self.cache)
        paths["index"].with_name("index.sqlite-wal").write_bytes(b"changed")
        with self.assertRaisesRegex(ValueError, "mutable_sqlite_sidecar"):
            snapshot.load_paths(self.cache)

    def test_missing_generation_file_is_rejected(self):
        pointer = self.publish()
        pointer["generation"] = "missing"
        self.cache.joinpath("structure-current.json").write_text(json.dumps(pointer))
        with self.assertRaisesRegex(ValueError, "invalid_file"):
            snapshot.load_paths(self.cache)

    def test_stale_reviewed_stage_does_not_publish(self):
        self.make_stage()
        self.cache.joinpath("audit.json").write_text('{"unrelated":true}')
        cx = sqlite3.connect(self.cache / "index.sqlite")
        cx.execute("INSERT INTO notes VALUES(2,'Beta.md')")
        cx.commit()
        cx.close()
        with self.assertRaisesRegex(RuntimeError, "changed since staging"):
            build.publish(self.cache, self.stage)
        self.assertFalse(self.cache.joinpath("structure-current.json").exists())

    def test_changed_staged_content_does_not_publish(self):
        self.make_stage()
        self.stage.joinpath("Dashboard.html").write_text("wrong")
        with self.assertRaisesRegex(ValueError, "hash_mismatch"):
            build.publish(self.cache, self.stage)
        self.assertFalse(self.cache.joinpath("structure-current.json").exists())

    def test_semantically_mixed_stage_does_not_publish(self):
        manifest = self.make_stage()
        self.stage.joinpath("audit.json").write_text('{"structure_revision":"wrong"}')
        manifest["hashes"]["audit.json"] = snapshot.sha256(self.stage / "audit.json")
        self.stage.joinpath("staging-manifest.json").write_text(json.dumps(manifest))
        with self.assertRaisesRegex(ValueError, "audit_revision_mismatch"):
            build.publish(self.cache, self.stage)
        self.assertFalse(self.cache.joinpath("structure-current.json").exists())

    def test_database_backup_reads_committed_wal(self):
        src = sqlite3.connect(self.cache / "index.sqlite")
        src.execute("PRAGMA journal_mode=WAL")
        src.execute("INSERT INTO notes VALUES(2,'Beta.md')")
        src.commit()
        build.backup_database(self.cache / "index.sqlite", self.stage / "index.sqlite")
        dst = sqlite3.connect(self.stage / "index.sqlite")
        self.assertEqual(dst.execute("SELECT count(*) FROM notes").fetchone()[0], 2)
        dst.close()
        src.close()

    def test_from_current_runs_only_dashboard_and_preserves_original_graph(self):
        def run(command, **kwargs):
            self.assertEqual(Path(command[2]).name, "build_dashboard.py")
            self.assertEqual(kwargs["env"]["METALAYER_STRUCTURE_CACHE"], str(self.stage))
            self.write_dashboard(json.loads(self.stage.joinpath("graph.json").read_text()))
        with patch.object(build.subprocess, "run", side_effect=run) as proc:
            manifest = build.prepare(self.cache, self.stage, from_current=True)
        self.assertEqual(proc.call_count, 1)
        self.assertTrue(manifest["from_current"])
        prepared = json.loads(self.stage.joinpath("graph.json").read_text())
        for key in ("names", "nd", "ed", "comms"):
            self.assertEqual(prepared[key], self.graph[key])
        self.assertEqual(json.loads(self.cache.joinpath("audit.json").read_text()), {})

    def test_pair_summaries_step_runs_after_labels_and_its_failure_is_not_fatal(self):
        seen = []
        def run(command, **kwargs):
            name = Path(command[2]).name; seen.append(name)
            if name == "relation_summaries.py":
                self.assertIn("display_name", json.dumps(json.loads(self.stage.joinpath("graph.json").read_text())["hierarchy"]["nodes"][0]))
                raise build.subprocess.CalledProcessError(1, command)
            self.write_dashboard(json.loads(self.stage.joinpath("graph.json").read_text()))
        with patch.dict(os.environ, {"METALAYER_PAIR_SUMMARIES": "1"}), patch.object(build.subprocess, "run", side_effect=run):
            manifest = build.prepare(self.cache, self.stage, from_current=True)
        self.assertEqual(seen, ["relation_summaries.py", "build_dashboard.py"])
        self.assertTrue(manifest["from_current"])

    def test_company_step_runs_before_dashboard_and_its_failure_is_not_fatal(self):
        seen = []
        def run(command, **kwargs):
            name = Path(command[2]).name; seen.append(name)
            if name == "company_layer.py":
                self.assertEqual(kwargs["env"]["METALAYER_STRUCTURE_CACHE"], str(self.stage))
                self.assertIn("--vault", command)
                graph = json.loads(self.stage.joinpath("graph.json").read_text())
                graph["companies"] = {"version": "half-written"}                  # 写了一半就失败
                self.stage.joinpath("graph.json").write_text(json.dumps(graph))
                cx = sqlite3.connect(self.stage / "index.sqlite"); cx.execute("CREATE TABLE company_notes(company, note_id, tier)"); cx.commit(); cx.close()
                raise build.subprocess.CalledProcessError(1, command)
            self.write_dashboard(json.loads(self.stage.joinpath("graph.json").read_text()))
        with patch.dict(os.environ, {"METALAYER_COMPANY": "1"}), patch.object(build.subprocess, "run", side_effect=run):
            manifest = build.prepare(self.cache, self.stage, from_current=True)
        self.assertEqual(seen, ["company_layer.py", "build_dashboard.py"])
        self.assertTrue(manifest["from_current"])
        self.assertNotIn("companies", json.loads(self.stage.joinpath("graph.json").read_text()))
        cx = sqlite3.connect(self.stage / "index.sqlite")
        self.assertIsNone(cx.execute("SELECT 1 FROM sqlite_master WHERE name='company_notes'").fetchone()); cx.close()
        build.validate_generation_files(self.stage, manifest["structure_revision"], manifest["hashes"])

    def test_company_block_survives_publication(self):
        def run(command, **kwargs):
            if Path(command[2]).name == "company_layer.py":
                graph = json.loads(self.stage.joinpath("graph.json").read_text())
                graph["companies"] = {"version": "companies-1.1", "rows": [{"name": "Alpha", "n": [1, 1, 1], "tier": "focus"}],
                                      "stats": {"typing": {"requests": 2, "tokens": 300, "model": 3, "cache": 5, "failed": 0},
                                                "passage": {"pairs": 40, "scored": 30, "cached": 20, "embedded": 10, "pending": 8, "requests": 3, "tokens": 9000, "failed": 0,
                                                            "no_window": 2, "stopped": "time"}}}
                self.stage.joinpath("graph.json").write_text(json.dumps(graph))
                return
            self.write_dashboard(json.loads(self.stage.joinpath("graph.json").read_text()))
        with patch.dict(os.environ, {"METALAYER_COMPANY": "1"}), patch.object(build.subprocess, "run", side_effect=run):
            manifest = build.prepare(self.cache, self.stage, from_current=True)
        graph = json.loads(self.stage.joinpath("graph.json").read_text())
        self.assertEqual(graph["companies"]["rows"][0]["name"], "Alpha")
        summary = build.api_summary({}, graph)
        self.assertEqual((summary["company_typing"]["requests"], summary["requests"], summary["tokens"]), (2, 2, 300))      # 取向量的用量不计入模型请求的合计
        self.assertEqual(summary["company_passages"], {"pairs": 40, "scored": 30, "cached": 20, "embedded": 10, "pending": 8, "requests": 3, "tokens": 9000, "failed": 0, "stopped": "time"})
        build.publish(self.cache, self.stage, mirror_dashboard=False)
        current = snapshot.load_paths(self.cache)
        self.assertEqual(json.loads(current["graph"].read_text())["companies"]["rows"][0]["name"], "Alpha")
        self.assertIn("companies", snapshot.dashboard_data(current["dashboard"].read_text()))

    def test_old_pinned_generation_remains_readable_after_new_publish(self):
        self.publish()
        old = snapshot.load_paths(self.cache)
        manifest = json.loads(self.stage.joinpath("staging-manifest.json").read_text())
        manifest["source"] = build._source_identity(self.cache)
        self.stage.joinpath("staging-manifest.json").write_text(json.dumps(manifest))
        build.publish(self.cache, self.stage, mirror_dashboard=False)
        current = snapshot.load_paths(self.cache)
        self.assertNotEqual(old["generation"], current["generation"])
        self.assertEqual(old["graph"].read_bytes(), current["graph"].read_bytes())

    def test_stage_requires_matching_cache_owner(self):
        stage = build.new_stage(self.cache)
        self.assertEqual(build._check_stage(stage, self.cache), stage)
        with self.assertRaises(ValueError):
            build._check_stage(self.work, self.cache)

    def test_label_environment_loads_only_its_key(self):
        env_file = self.work / "runtime-env"
        env_file.write_text("OTHER_SERVICE_KEY=fixture-other\nOPENROUTER_API_KEY=fixture-router\n")
        with patch.dict(os.environ, {}, clear=True):
            build.load_label_environment(env_file)
            self.assertEqual(os.environ.get("OPENROUTER_API_KEY"), "fixture-router")
            self.assertNotIn("OTHER_SERVICE_KEY", os.environ)

    def test_label_environment_preserves_inherited_key(self):
        with patch.dict(os.environ, {"OPENROUTER_API_KEY": "fixture-inherited"}, clear=True):
            build.load_label_environment(self.work / "missing-env")
            self.assertEqual(os.environ["OPENROUTER_API_KEY"], "fixture-inherited")

    def test_explicit_missing_label_environment_fails(self):
        with patch.dict(os.environ, {}, clear=True):
            with self.assertRaises(FileNotFoundError):
                build.load_label_environment(self.work / "missing-env")

    def label_fixture(self):
        import cluster_labels
        def provider(body):
            return {"model": body["model"], "choices": [{"finish_reason": "stop", "message": {
                "content": json.dumps({"display_name": "示例主题", "label_status": "needs_review",
                                       "label_evidence": ["Alpha"]})}}]}
        return cluster_labels.ensure_labels(self.graph, request_fn=provider)

    def test_named_generation_survives_new_naming_prompt(self):
        import cluster_labels
        self.graph = self.label_fixture()
        self.publish()
        snapshot._verified.clear()
        prompt, _ = cluster_labels._load_prompt()
        with patch.object(cluster_labels, "_load_prompt", return_value=(prompt, "f" * 64)):
            current = snapshot.load_paths(self.cache)
            stored = json.loads(current["graph"].read_text())
            self.assertEqual(stored["hierarchy"]["labeling_revision"], self.graph["hierarchy"]["labeling_revision"])
            with self.assertRaisesRegex(ValueError, "label_policy_not_current"):
                cluster_labels.validate_labels(stored)

    def test_dashboard_renaming_without_shared_graph_change_is_rejected(self):
        self.graph = self.label_fixture()
        self.make_stage()
        changed = copy.deepcopy(self.graph)
        changed["hierarchy"]["nodes"][0]["display_name"] = "Wrong display-only title"
        self.write_dashboard(changed)
        self.refresh_hash("Dashboard.html")
        with self.assertRaisesRegex(ValueError, "hierarchy_mismatch"):
            build.publish(self.cache, self.stage)

    def test_incomplete_label_metadata_cannot_bypass_generation_validation(self):
        self.graph = self.label_fixture()
        del self.graph["hierarchy"]["labeling_version"]
        h = self.graph["hierarchy"]
        h["content_signature"] = hierarchy._digest({k:v for k,v in h.items() if k != "content_signature"})
        self.make_stage()
        with self.assertRaisesRegex(ValueError, "label_schema_unsupported"):
            build.publish(self.cache, self.stage)
        self.assertFalse((self.cache / "structure-current.json").exists())

    def test_label_failure_keeps_published_generation_and_flat_source(self):
        self.publish()
        current_before = (self.cache / "structure-current.json").read_bytes()
        source_before = (self.cache / "graph.json").read_bytes()
        with patch.object(build, "ensure_labels", side_effect=ValueError("label_provider_http_503_after_2_attempts")) as naming:
            with self.assertRaisesRegex(ValueError, "label_provider_http_503"):
                build.prepare(self.cache, self.stage, from_current=True)
            self.assertEqual(naming.call_args.kwargs["cache_path"], self.cache / "cluster-labels.sqlite")
            self.assertEqual(naming.call_args.kwargs["workers"], 4)
        self.assertEqual((self.cache / "structure-current.json").read_bytes(), current_before)
        self.assertEqual((self.cache / "graph.json").read_bytes(), source_before)
        self.assertEqual(snapshot.load_paths(self.cache)["revision"], self.revision)

    def test_revision_in_comment_cannot_validate_an_old_dashboard(self):
        self.make_stage()
        self.stage.joinpath("Dashboard.html").write_text("<script>oldGraph()</script><!--" + self.revision + "-->")
        self.refresh_hash("Dashboard.html")
        with self.assertRaisesRegex(ValueError, "unique_closed_DATA"):
            build.publish(self.cache, self.stage)
        self.assertFalse(self.cache.joinpath("structure-current.json").exists())

    def test_duplicate_data_scripts_are_rejected(self):
        self.make_stage()
        html = self.stage.joinpath("Dashboard.html").read_text()
        self.stage.joinpath("Dashboard.html").write_text(html + html)
        self.refresh_hash("Dashboard.html")
        with self.assertRaisesRegex(ValueError, "unique_closed_DATA"):
            build.publish(self.cache, self.stage)

    def test_changed_graph_semantics_rejected_even_with_matching_revision(self):
        self.make_stage()
        changed = copy.deepcopy(self.graph)
        changed["ed"][0][2] = 0.7
        self.write_dashboard(changed)
        self.refresh_hash("Dashboard.html")
        with self.assertRaisesRegex(ValueError, "graph_semantics_mismatch"):
            build.publish(self.cache, self.stage)

    def test_changed_hierarchy_payload_with_unchanged_revision_is_rejected(self):
        self.make_stage()
        changed = copy.deepcopy(self.graph)
        changed["hierarchy"]["stats"]["concepts"] += 1
        self.write_dashboard(changed)
        self.refresh_hash("Dashboard.html")
        with self.assertRaisesRegex(ValueError, "hierarchy_mismatch"):
            build.publish(self.cache, self.stage)

    def test_node_metadata_and_nonfinite_coordinates_are_rejected(self):
        self.make_stage()
        changed = copy.deepcopy(self.graph)
        changed["nd"][0][0] += 1
        self.write_dashboard(changed)
        self.refresh_hash("Dashboard.html")
        with self.assertRaisesRegex(ValueError, "node_metadata_mismatch"):
            build.publish(self.cache, self.stage)
        changed["nd"][0][0] -= 1
        changed["nd"][0][3] = float("nan")
        self.write_dashboard(changed)
        self.refresh_hash("Dashboard.html")
        with self.assertRaisesRegex(ValueError, "nonfinite_number"):
            build.publish(self.cache, self.stage)

    def test_display_coordinate_changes_preserve_validity(self):
        self.make_stage()
        changed = copy.deepcopy(self.graph)
        changed["nd"][0][3:5] = [125.0, -50.5]
        self.write_dashboard(changed)
        self.refresh_hash("Dashboard.html")
        build.publish(self.cache, self.stage, mirror_dashboard=False)
        self.assertEqual(snapshot.load_paths(self.cache)["revision"], self.revision)

    def test_published_old_parameters_remain_readable_and_can_upgrade(self):
        self.publish()
        snapshot._verified.clear()
        changed_parameters = {**hierarchy.PARAMETERS, "test_producer_epoch": "next"}
        def run(command, **kwargs):
            self.assertEqual(Path(command[2]).name, "build_dashboard.py")
            self.write_dashboard(json.loads(self.stage.joinpath("graph.json").read_text()))
        with patch.object(hierarchy, "PARAMETERS", changed_parameters):
            old = snapshot.load_paths(self.cache)
            self.assertEqual(old["revision"], self.revision)
            with patch.object(build.subprocess, "run", side_effect=run):
                prepared = build.prepare(self.cache, self.stage, from_current=True)
            self.assertNotEqual(prepared["structure_revision"], self.revision)
            upgraded = build.publish(self.cache, self.stage, mirror_dashboard=False)
            self.assertEqual(snapshot.load_paths(self.cache)["revision"], upgraded["structure_revision"])

    def test_reader_rejects_old_html_with_recomputed_manifest_hash(self):
        pointer = self.publish()
        html = self.cache / "structures" / pointer["generation"] / "Dashboard.html"
        html.chmod(0o644)
        html.write_text("<html>old page<!--" + self.revision + "--></html>")
        pointer["hashes"]["Dashboard.html"] = snapshot.sha256(html)
        self.cache.joinpath("structure-current.json").write_text(json.dumps(pointer))
        with self.assertRaisesRegex(ValueError, "unique_closed_DATA"):
            snapshot.load_paths(self.cache)

    def test_dashboard_audit_and_layout_revision_must_match_generation(self):
        self.make_stage()
        data = snapshot.dashboard_data(self.stage.joinpath("Dashboard.html").read_text())
        data["audit"] = {"structure_revision": self.revision, "stale": "old payload"}
        self.stage.joinpath("Dashboard.html").write_text('<script id="DATA" type="application/json">' + json.dumps(data) + '</script>')
        self.refresh_hash("Dashboard.html")
        with self.assertRaisesRegex(ValueError, "dashboard_audit_mismatch"):
            build.publish(self.cache, self.stage)
        data["audit"] = {"structure_revision": self.revision}
        data["layout"]["structure_revision"] = "0" * 64
        self.stage.joinpath("Dashboard.html").write_text('<script id="DATA" type="application/json">' + json.dumps(data) + '</script>')
        self.refresh_hash("Dashboard.html")
        with self.assertRaisesRegex(ValueError, "layout_revision_mismatch"):
            build.publish(self.cache, self.stage)

    def owned_fixture(self, number, age_days=5):
        name = f"20260101T000000-{number:012x}"
        directory = self.cache / "structures" / name
        directory.mkdir(parents=True)
        for filename in snapshot.FILES:
            directory.joinpath(filename).write_bytes(self.stage.joinpath(filename).read_bytes())
        marker = {"publisher": build.PUBLISHER_ID, "schema": 1, "generation": name,
                  "created_at": time.time() - age_days * 86400, "producer": snapshot.structure_code_identity(),
                  "hashes": {filename: snapshot.sha256(directory / filename) for filename in snapshot.FILES}}
        directory.joinpath(build.GENERATION_MARKER).write_text(json.dumps(marker))
        return directory, marker

    def test_producer_change_since_review_blocks_publish(self):
        self.make_stage()
        identity = {**snapshot.structure_code_identity(), "structure_code_fingerprint": "0" * 64}
        with patch.object(build, "structure_code_identity", return_value=identity):
            with self.assertRaisesRegex(RuntimeError, "producer code changed since staging"):
                build.publish(self.cache, self.stage)
        self.assertFalse(self.cache.joinpath("structure-current.json").exists())

    def test_published_producer_report_does_not_require_current_code_match(self):
        pointer = self.publish()
        with patch.object(snapshot, "structure_code_identity", return_value={"structure_code_fingerprint": "0" * 64}):
            self.assertEqual(snapshot.load_paths(self.cache)["producer"], pointer["producer"])

    def test_space_preflight_blocks_copy_without_publishing(self):
        self.make_stage()
        with patch.object(build.shutil, "disk_usage", return_value=SimpleNamespace(free=0)):
            with self.assertRaisesRegex(RuntimeError, "Insufficient space"):
                build.publish(self.cache, self.stage)
        self.assertFalse(self.cache.joinpath("structure-current.json").exists())
        with patch.object(build.shutil, "disk_usage", return_value=SimpleNamespace(free=2**40)):
            check = build.preflight_space(self.cache, 1234)
        self.assertEqual(check["required_bytes"], 2 * 1234 + 1024 ** 3)

    def test_retention_preserves_current_previous_newest_three_and_24_hours(self):
        pointer = self.publish()
        old, _ = self.owned_fixture(1, 10)
        previous, _ = self.owned_fixture(2, 9)
        third_newest, _ = self.owned_fixture(3, 2)
        young, _ = self.owned_fixture(4, .2)
        also_old, _ = self.owned_fixture(5, 6)
        pointer["previous_generation"] = previous.name
        self.cache.joinpath("structure-current.json").write_text(json.dumps(pointer))
        with patch.object(build, "_delete_owned_generation") as delete:
            result = build.prune_generations(self.cache)
        self.assertEqual({call.args[0] for call in delete.call_args_list}, {old, also_old})
        self.assertEqual(set(result["removed"]), {old.name, also_old.name})
        self.assertTrue(all(path.exists() for path in (old, previous, third_newest, young, also_old)))

    def test_retention_skips_foreign_extra_files_and_symlink_entries(self):
        self.publish()
        foreign, marker = self.owned_fixture(1, 20)
        marker["publisher"] = "foreign"
        foreign.joinpath(build.GENERATION_MARKER).write_text(json.dumps(marker))
        extra, _ = self.owned_fixture(2, 19)
        extra.joinpath("user-note.md").write_text("retain")
        ordinary, _ = self.owned_fixture(3, 18)
        self.assertIsNone(build._owned_generation(foreign))
        self.assertIsNone(build._owned_generation(extra))
        with patch.object(Path, "is_symlink", side_effect=lambda: True):
            self.assertIsNone(build._owned_generation(ordinary))
        with patch.object(build, "_delete_owned_generation") as delete:
            build.prune_generations(self.cache)
        delete.assert_not_called()

    def test_delete_guard_uses_only_exact_owned_filenames_and_no_recursive_delete(self):
        self.make_stage()
        directory, marker = self.owned_fixture(1)
        with patch.object(build.os, "unlink") as unlink, patch.object(build.os, "rmdir") as rmdir:
            build._delete_owned_generation(directory, marker)
        self.assertEqual({call.args[0] for call in unlink.call_args_list}, set(snapshot.FILES) | {build.GENERATION_MARKER})
        self.assertTrue(all("dir_fd" in call.kwargs for call in unlink.call_args_list))
        rmdir.assert_called_once()
        self.assertTrue(directory.exists())
        directory.joinpath("graph.json").write_text("changed")
        with patch.object(build.os, "unlink") as unlink:
            with self.assertRaisesRegex(ValueError, "content changed"):
                build._delete_owned_generation(directory, marker)
        unlink.assert_not_called()

    def test_retention_failure_is_warning_and_does_not_change_pointer(self):
        pointer = self.publish()
        self.owned_fixture(1, 8)
        self.owned_fixture(2, 7)
        self.owned_fixture(3, 6)
        with patch.object(build, "_delete_owned_generation", side_effect=OSError("fixture failure")):
            result = build.prune_generations(self.cache)
        self.assertEqual(result["removed"], [])
        self.assertTrue(result["warnings"])
        self.assertEqual(snapshot.load_paths(self.cache)["generation"], pointer["generation"])


class ApiSummaryTests(unittest.TestCase):
    def test_summary_adds_requests_and_tokens_of_all_three_steps(self):
        graph = {"semantic": {"labeling_stats": {"model": 2, "reused": 150, "requests": 3, "tokens": 700}},
                 "pair_summaries": {"requested": 60, "summarized": 58, "cached": 55, "called": 5, "cooling": 1, "failed": 2,
                                    "requests": 7, "usage": {"total_tokens": 900}}}
        out = build.api_summary({"model": 1, "reused": 90, "requests": 1, "tokens": 100}, graph)
        self.assertEqual((out["requests"], out["tokens"]), (11, 1700))
        self.assertEqual(out["pair_summaries"]["tokens"], 900)
        self.assertEqual(out["semantic_labels"]["reused"], 150)
        empty = build.api_summary({}, {})
        self.assertEqual((empty["requests"], empty["tokens"]), (0, 0))


if __name__ == "__main__":
    unittest.main()
