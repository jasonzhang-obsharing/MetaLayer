"""Hierarchy navigation contracts; fixtures stay in memory and never touch vault caches."""
import collections
import copy
import io
import json
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "server"))
import brief
import structure_api as api


def fixture():
    names = list("ABCDEFGH")
    defs = [("r0", None, 0, list(range(6)), ["r0/c0", "r0/c1"]),
            ("r1", None, 1, [6], []), ("r2", None, 2, [7], []),
            ("r0/c0", "r0", 0, [0, 1, 2], []), ("r0/c1", "r0", 0, [3, 4, 5], [])]
    nodes = [{"id": id, "parent_id": parent, "root_id": root, "level": 2 if parent else 1,
              "members": members, "representatives": members[:3], "children": children,
              "concept_count": len(members), "split_reason": "accepted" if children else "small"}
             for id, parent, root, members, children in defs]
    paths = [["r0", "r0/c0"]] * 3 + [["r0", "r0/c1"]] * 3 + [["r1"], ["r2"]]
    edges = [(0, 1, .8, 4), (0, 3, .6, 3), (0, 6, .4, 2), (0, 7, .2, 1), (3, 6, .3, 1)]
    he = [("r0", "r1", 1, .7), ("r0", "r2", 1, .2), ("r0/c0", "r0/c1", 2, .6),
          ("r0/c0", "r1", 2, .4), ("r0/c0", "r2", 2, .2), ("r0/c1", "r1", 2, .3)]
    g = {"names": names, "nd": [[i, 0 if i < 6 else i - 5, 0., 0.] for i in range(8)], "ed": edges,
         "comms": [{"id": 0, "size": 6, "top": list(range(6))}, {"id": 1, "size": 1, "top": [6]}, {"id": 2, "size": 1, "top": [7]}],
         "hierarchy": {"version": api.VERSION, "structure_revision": "a" * 64, "roots": ["r0", "r1", "r2"],
             "nodes": nodes, "node_paths": paths, "edges": [{"source": a, "target": b, "level": level, "weight": w} for a, b, level, w in he]}}
    notes = {i: {"path": f"Test/{i}.md", "title": f"Test {i}", "folder": "Test", "q": "2026Q1", "src": "primary"} for i in range(1, 10)}
    notes_of = {n: {1, i + 2} for i, n in enumerate(names)}
    per_note = collections.defaultdict(set)
    for n, ids in notes_of.items():
        for i in ids: per_note[i].add(n)
    nb = collections.defaultdict(dict)
    for a, b, w, count in edges: nb[names[a]][names[b]] = (w, count); nb[names[b]][names[a]] = (w, count)
    return {"g": g, "notes": notes, "notes_of": notes_of, "per_note": per_note,
            "canon": {**{n: n for n in names}, "Alpha": "A"}, "df": {n: len(ids) for n, ids in notes_of.items()},
            "nb": nb, "comm": {n: g["nd"][i][1] for i, n in enumerate(names)},
            "snapshot_revision": "a" * 64, "snapshot_id": "generation-a"}


class NavigationTests(unittest.TestCase):
    def setUp(self): self.d = fixture(); self.ref = lambda id: "a" * 64 + ":" + id
    def call(self, name, **args): return api.dispatch(name, args, self.d)

    def test_shared_display_names_reach_json_text_paths_and_members(self):
        h = self.d["g"]["hierarchy"]
        h.update(labeling_version="cluster-labels-2.0", labeling_revision="l" * 64,
                 labeling_model="deepseek/deepseek-v4.1-flash", labeling_reasoning_effort="high",
                 labeling_prompt_sha256="b" * 64)
        labels = {"r0": "软件与数据", "r0/c0": "数据库与检索", "r0/c1": "Agent 与开发工具"}
        for n in h["nodes"]:
            n["display_name"] = labels.get(n["id"], "其他主题")
            n.update(label_source="openrouter:deepseek/deepseek-v4.1-flash", label_status="supported", label_evidence=[self.d["g"]["names"][n["members"][0]]])
        before = copy.deepcopy(h)
        listing = self.call("clusters", parent_id=self.ref("r0"), format="json")
        self.assertEqual(listing["items"][0]["display_name"], "数据库与检索")
        self.assertEqual(listing["labeling_version"], "cluster-labels-2.0")
        self.assertEqual(listing["labeling_model"], "deepseek/deepseek-v4.1-flash")
        self.assertEqual(listing["labeling_reasoning_effort"], "high")
        self.assertEqual(listing["labeling_prompt_sha256"], "b" * 64)
        self.assertIn("软件与数据", self.call("clusters"))
        self.assertIn("软件与数据", self.call("neighbors", concept="A"))
        detail = self.call("cluster", cluster_id=self.ref("r0/c0"), include_members=True, format="json")
        self.assertEqual(detail["members"][0]["hierarchy_display_path"], ["软件与数据", "数据库与检索"])
        b = self.call("brief", concept="A", include_hierarchy=True, format="json")
        self.assertEqual(b["hierarchy_path"][-1]["display_name"], "数据库与检索")
        scoped = self.call("neighbors", concept="A", scope="all", format="json")
        self.assertEqual(scoped["hierarchy_display_path"][-1], "数据库与检索")
        self.assertEqual(h, before)

    def test_legacy_cluster_text_and_small_roots_json(self):
        self.assertEqual(self.call("clusters"), "[ 0]     6  A · B · C · D · E · F\n")
        out = self.call("clusters", format="json")
        self.assertEqual(out["total"], 3)
        self.assertEqual([n["concept_count"] for n in out["items"]], [6, 1, 1])

    def test_direct_children_and_leaf(self):
        out = self.call("clusters", parent_id=self.ref("r0"), format="json")
        self.assertEqual([n["id"] for n in out["items"]], ["r0/c0", "r0/c1"])
        self.assertEqual(self.call("clusters", parent_id=self.ref("r1"), format="json")["total"], 0)

    def test_coverage_is_union_and_ancestry_is_ordered(self):
        root = self.call("cluster", cluster_id=self.ref("r0"), format="json")
        self.assertEqual(root["note_count"], 7)
        child = self.call("cluster", cluster_id=self.ref("r0/c0"), format="json")
        self.assertEqual([n["id"] for n in child["ancestry"]], ["r0", "r0/c0"])
        self.assertEqual(child["note_count"], 4)
        self.assertNotIn("members", child)

    def test_root_and_member_pagination(self):
        first = self.call("clusters", limit=2, format="json")
        second = self.call("clusters", limit=2, format="json", cursor=first["next_cursor"])
        self.assertEqual([i["id"] for i in second["items"]], ["r2"])
        args = dict(cluster_id=self.ref("r0/c0"), include_members=True, limit=2, format="json")
        first = self.call("cluster", **args)
        second = self.call("cluster", **args, cursor=first["member_page"]["next_cursor"])
        self.assertEqual([n["concept"] for n in first["members"] + second["members"]], list("ABC"))
        self.assertIsNone(second["member_page"]["next_cursor"])

    def test_cursor_rejects_changed_query_revision_and_invalid_payload(self):
        first = self.call("clusters", format="json", limit=1)
        with self.assertRaisesRegex(api.StructureError, "cursor_query_mismatch"):
            self.call("clusters", format="json", limit=2, cursor=first["next_cursor"])
        self.d["g"]["hierarchy"]["structure_revision"] = "b" * 64; self.d["snapshot_revision"] = "b" * 64
        with self.assertRaisesRegex(api.StructureError, "stale_cursor"):
            self.call("clusters", format="json", limit=1, cursor=first["next_cursor"])
        with self.assertRaisesRegex(api.StructureError, "invalid_cursor"):
            self.call("clusters", format="json", cursor="%%%")

    def test_new_generation_rejects_cursor_but_preserves_unchanged_hierarchy_refs(self):
        first = self.call("clusters", format="json", limit=1)
        root_ref = first["items"][0]["cluster_id"]
        self.d["snapshot_id"] = "generation-b"
        self.d["notes_of"]["A"].add(99)
        with self.assertRaisesRegex(api.StructureError, "stale_cursor: data snapshot changed"):
            self.call("clusters", format="json", limit=1, cursor=first["next_cursor"])
        current = self.call("cluster", cluster_id=root_ref, format="json")
        self.assertEqual(current["cluster_id"], root_ref)
        self.assertEqual(current["structure_revision"], first["structure_revision"])
        self.assertEqual(current["snapshot_id"], "generation-b")
        self.assertEqual(current["note_count"], 8)

    def test_all_hierarchy_outputs_identify_the_data_snapshot(self):
        cases = [("clusters", {}), ("cluster", {"cluster_id": self.ref("r0")}),
                 ("brief", {"concept": "A", "include_hierarchy": True}),
                 ("neighbors", {"concept": "A", "scope": "all"})]
        for name, args in cases:
            with self.subTest(name=name):
                self.assertEqual(self.call(name, format="json", **args)["snapshot_id"], "generation-a")

    def test_refs_require_revision_and_cannot_silently_rebind(self):
        for ref, error in [("r0", "invalid_cluster_ref"), ("b" * 64 + ":r0", "stale_structure_ref"), (self.ref("r99"), "unknown_cluster")]:
            with self.subTest(ref=ref), self.assertRaisesRegex(api.StructureError, error):
                self.call("cluster", cluster_id=ref, format="json")

    def test_concept_scopes_and_alias(self):
        for scope, expected in [("all", list("BDGH")), ("same_subcluster", ["B"]), ("sibling_subclusters", ["D"]), ("cross_root", ["G", "H"])]:
            out = self.call("neighbors", concept="Alpha", scope=scope, format="json")
            self.assertEqual([n["concept"] for n in out["items"]], expected)
            self.assertEqual(out["hierarchy_path"], [self.ref("r0"), self.ref("r0/c0")])

    def test_unsplit_concept_scope_is_explicit(self):
        out = self.call("neighbors", concept="G", scope="same_subcluster", format="json")
        self.assertFalse(out["scope_available"])
        self.assertEqual(out["scope_basis"], "root_only")
        self.assertEqual(out["items"], [])

    def test_cluster_edges_aggregate_and_include_unsplit_roots(self):
        root = self.call("neighbors", cluster_id=self.ref("r0"), format="json")
        self.assertEqual([(n["id"], n["weight"]) for n in root["items"]], [("r1", .7), ("r2", .2)])
        child = self.call("neighbors", cluster_id=self.ref("r0/c0"), scope="cross_root", format="json")
        self.assertEqual([n["id"] for n in child["items"]], ["r1", "r2"])
        sibling = self.call("neighbors", cluster_id=self.ref("r0/c0"), scope="sibling_subclusters", format="json")
        self.assertEqual([n["id"] for n in sibling["items"]], ["r0/c1"])

    def test_new_api_rejects_bad_types_bounds_unknown_fields_and_xor(self):
        cases = [("clusters", {"limit": True}), ("clusters", {"limit": 101}), ("clusters", {"limit": 0}),
                 ("clusters", {"offset": 0}), ("cluster", {"cluster_id": self.ref("r0"), "include_members": "yes"}),
                 ("cluster", {"cluster_id": self.ref("r0"), "cursor": "x"}), ("neighbors", {}),
                 ("neighbors", {"concept": "A", "cluster_id": self.ref("r0")}), ("neighbors", {"concept": "A", "scope": "other"})]
        for name, args in cases:
            with self.subTest(args=args), self.assertRaises(api.StructureError): self.call(name, **args)

    def test_legacy_without_hierarchy_and_explicit_unavailable(self):
        del self.d["g"]["hierarchy"]
        self.assertIn("A · B", self.call("clusters"))
        self.assertIn("簇内近邻", self.call("neighbors", concept="A"))
        self.assertEqual(self.call("brief", concept="A", format="json")["cluster"], 0)
        with self.assertRaisesRegex(api.StructureError, "hierarchy_unavailable"):
            self.call("clusters", format="json")
        with self.assertRaisesRegex(api.StructureError, "hierarchy_unavailable"):
            self.call("brief", concept="A", include_hierarchy=True)

    def test_brief_uses_one_snapshot_and_preserves_root(self):
        with patch.object(brief, "load", return_value=self.d) as load:
            b = api.dispatch("brief", {"concept": "A", "include_hierarchy": True, "format": "json"})
        self.assertEqual(load.call_count, 1)
        self.assertEqual(b["cluster"], 0)
        self.assertEqual([n["id"] for n in b["hierarchy_path"]], ["r0", "r0/c0"])
        self.assertEqual(b["structure_revision"], "a" * 64)

    def test_api_does_not_mutate_snapshot(self):
        before = copy.deepcopy(self.d)
        self.call("cluster", cluster_id=self.ref("r0"), include_members=True, format="json")
        self.call("neighbors", concept="A", scope="all", format="json")
        self.call("brief", concept="A", include_hierarchy=True, format="json")
        self.assertEqual(self.d, before)

    def test_snapshot_revision_mismatch_fails(self):
        self.d["snapshot_revision"] = "b" * 64
        with self.assertRaisesRegex(api.StructureError, "revisions differ"):
            self.call("clusters", format="json")

    def test_residual_group_is_distinguished_and_coverage_retained(self):
        child = next(n for n in self.d["g"]["hierarchy"]["nodes"] if n["id"] == "r0/c1")
        child.update(is_residual=True, stop_reason="small_or_unstable", quality={"internal_weight_share": .2})
        listing = self.call("clusters", parent_id=self.ref("r0"), format="json")
        residual = listing["items"][1]
        self.assertTrue(residual["is_residual"])
        self.assertEqual(residual["stop_reason"], "small_or_unstable")
        self.assertEqual(residual["quality"]["internal_weight_share"], .2)
        detail = self.call("cluster", cluster_id=residual["cluster_id"], include_members=True, format="json")
        self.assertEqual([n["concept"] for n in detail["members"]], list("DEF"))
        b = self.call("brief", concept="D", include_hierarchy=True, format="json")
        self.assertTrue(b["hierarchy_path"][-1]["is_residual"])
        scoped = self.call("neighbors", concept="D", scope="sibling_subclusters", format="json")
        self.assertEqual(scoped["scope_basis"], "residual_group")
        self.assertEqual(scoped["items"][0]["scope_basis"], "structural_subcluster")

    def test_isolated_brief_does_not_add_cache_neighbors(self):
        before = copy.deepcopy(self.d)
        self.call("brief", concept="C", include_hierarchy=True, format="json")
        self.assertEqual(self.d, before)

    def test_boundary_sensitive_group_is_not_reported_as_stable(self):
        child = next(n for n in self.d["g"]["hierarchy"]["nodes"] if n["id"] == "r0/c0")
        child["quality"] = {"ensemble_boundary": {"boundary_status": "merge_split_sensitive"}}
        out = self.call("neighbors", concept="A", scope="same_subcluster", format="json")
        self.assertEqual(out["scope_basis"], "boundary_sensitive_subcluster")


class CacheTests(unittest.TestCase):
    def test_snapshot_identity_uses_generation_or_opaque_all_source_stamp(self):
        self.assertEqual(brief.snapshot_id({"generation": "generation-a"}), "generation-a")
        with patch.object(brief, "_source_stamp", side_effect=[("/private/cache", 1, 2, 3), ("/private/cache", 1, 2, 4)]):
            first = brief.snapshot_id({}); second = brief.snapshot_id({})
        self.assertNotEqual(first, second)
        self.assertNotIn("/private", first)
        self.assertRegex(first, r"^legacy:[a-f0-9]{64}$")

    def test_graph_and_index_stamp_refresh_replace_dictionary(self):
        first = fixture(); second = fixture(); second["notes"][1]["title"] = "new title"
        with patch.object(brief, "_cache", {}), patch.object(brief, "_cache_stamp", None), \
             patch.object(brief, "_paths", return_value={"graph": "graph", "index": "index"}), \
             patch.object(brief, "_source_stamp", side_effect=[(1, 1), (1, 1), (1, 1), (1, 2), (1, 2)]), \
             patch.object(brief, "_load_paths", side_effect=[first, second]) as read:
            old = brief.load(); self.assertIs(brief.load(), old)
            new = brief.load()
            self.assertEqual(read.call_count, 2)
            self.assertEqual(old["notes"][1]["title"], "Test 1")
            self.assertEqual(new["notes"][1]["title"], "new title")

    def test_concurrent_legacy_write_is_not_cached(self):
        with patch.object(brief, "_cache", {}), patch.object(brief, "_cache_stamp", None), \
             patch.object(brief, "_paths", return_value={}), patch.object(brief, "_source_stamp", side_effect=[1, 2]), \
             patch.object(brief, "_load_paths", return_value=fixture()):
            with self.assertRaisesRegex(RuntimeError, "structure_snapshot_changed"): brief.load()
            self.assertEqual(brief._cache, {})


class McpTests(unittest.TestCase):
    def test_http_and_stdio_schema_share_hierarchy_contract(self):
        import mcp_http, mcp_server
        for module in (mcp_http, mcp_server):
            by_name = {t["name"]: t for t in module.TOOLS}
            for tool in api.TOOLS: self.assertEqual(by_name[tool["name"]], tool)
        self.assertEqual(len({t["name"] for t in mcp_http.TOOLS}), len(mcp_http.TOOLS))

    def test_http_stale_ref_returns_tool_error_and_json_has_structured_content(self):
        import mcp_http
        class Router:
            def __init__(self): self.routes = {}
            def add(self, method, path, fn): self.routes[method, path] = fn
        router = Router()
        mcp_http.register(router, {"retriever": None, "store": None}, log=lambda *a: None)
        def invoke(args):
            response = router.routes["POST", "/mcp"]({"headers": {}, "body": {"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": "cluster", "arguments": args}}})
            return response[1]["result"]
        with patch.object(brief, "load", return_value=fixture()):
            error = invoke({"cluster_id": "b" * 64 + ":r0"})
            self.assertTrue(error["isError"])
            good = invoke({"cluster_id": "a" * 64 + ":r0", "format": "json"})
            self.assertFalse(good["isError"])
            self.assertEqual(good["structuredContent"]["level"], 1)

    def test_stdio_json_and_error_flag(self):
        import mcp_server
        requests = [{"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": "clusters", "arguments": {"format": "json"}}},
                    {"jsonrpc": "2.0", "id": 2, "method": "tools/call", "params": {"name": "cluster", "arguments": {"cluster_id": "old:r0"}}}]
        output = io.StringIO()
        with patch.object(sys, "stdin", io.StringIO("\n".join(map(json.dumps, requests)))), patch.object(sys, "stdout", output), patch.object(brief, "load", return_value=fixture()):
            mcp_server.main()
        rows = [json.loads(line)["result"] for line in output.getvalue().splitlines()]
        self.assertEqual(rows[0]["structuredContent"]["total"], 3)
        self.assertTrue(rows[1]["isError"])


if __name__ == "__main__": unittest.main()
