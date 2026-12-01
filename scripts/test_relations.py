"""簇间定量关系：内存层级上验证按篇分组、桥接计数、聚合层级、单对查询与走势列表。"""
import collections
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import relations
import structure_api as api

REV = "a" * 64


def fixture():
    names = [f"c{i}" for i in range(10)]
    defs = [("r0", None, 1, list(range(7)), ["r0/c0", "r0/c1"]), ("r1", None, 1, [7, 8, 9], []),
            ("r0/c0", "r0", 2, [0, 1, 2, 3], []), ("r0/c1", "r0", 2, [4, 5, 6], [])]
    nodes = [{"id": id, "parent_id": parent, "root_id": 0 if id.startswith("r0") else 1, "level": level, "members": members,
              "representatives": members[:3], "children": children, "concept_count": len(members), "display_name": id.upper()}
             for id, parent, level, members, children in defs]
    per_note = {1: {0, 1, 4, 5}, 2: {0, 1, 2, 7, 8}, 3: {4, 5, 7, 8, 9}, 5: {0, 2, 7, 9}, 6: {1, 3, 8, 9}, 7: {2, 3, 5, 6}, 8: {0, 3, 4, 6},
                9: {0, 1}, 10: {7, 8, 9, 0, 1, 2, 3, 4, 5, 6}}
    per_note = {n: {names[i] for i in cs} for n, cs in per_note.items()}
    qs = {1: "2025Q1", 2: "2025Q2", 3: "2025Q3", 5: "2026Q1", 6: "2026Q2", 7: "2026Q1", 8: "2026Q2", 9: "2025Q4", 10: "2026Q2"}
    notes = {n: {"path": f"T/n{n}.md", "title": f"n{n}", "folder": "T", "q": qs[n], "src": "sellside"} for n in per_note}
    notes_of = collections.defaultdict(set)
    for n, cs in per_note.items():
        for c in cs: notes_of[c].add(n)
    g = {"names": names, "hierarchy": {"version": api.VERSION, "structure_revision": REV, "roots": ["r0", "r1"], "nodes": nodes,
                                       "node_paths": [["r0", "r0/c0"]] * 4 + [["r0", "r0/c1"]] * 3 + [["r1"]] * 3, "edges": []}}
    return {"g": g, "notes": notes, "per_note": per_note, "notes_of": notes_of, "df": {c: len(v) for c, v in notes_of.items()},
            "canon": {c: c for c in names}, "snapshot_id": "gen-a", "snapshot_revision": REV}


class RelationsTests(unittest.TestCase):
    def setUp(self):
        self.saved = relations.MIN_LEAF_CONCEPTS
        relations.MIN_LEAF_CONCEPTS = 2
        relations._cache.clear()
        self.d = fixture()
        self.ref = lambda id: f"{REV}:{id}"

    def tearDown(self):
        relations.MIN_LEAF_CONCEPTS = self.saved; relations._cache.clear()

    def test_note_groups(self):
        G = relations.groups_for(self.d)
        self.assertEqual(G.leaves, {"r0/c0", "r0/c1", "r1"})
        self.assertEqual(set(G.note_groups[1]), {"r0/c0", "r0/c1"})
        self.assertEqual(set(G.note_groups[2]), {"r0/c0", "r1"})
        self.assertNotIn(9, G.note_groups)                     # 概念太少
        self.assertEqual(set(G.note_groups[10]), {"r0/c0", "r0/c1", "r1"})
        self.assertIs(relations.groups_for(self.d), G)         # 同一快照复用

    def test_leaf_relations_with_evidence(self):
        r = relations.relations_for(self.d, self.ref("r0/c0"))
        self.assertEqual(r["cluster"]["cluster_id"], self.ref("r0/c0")); self.assertEqual(r["aggregated_by"], "leaf")
        items = {it["other"]["cluster_id"]: it for it in r["items"]}
        self.assertEqual(set(items), {self.ref("r1"), self.ref("r0/c1")})
        r1 = items[self.ref("r1")]
        self.assertEqual(r1["bridge_notes"], 4)                # n2 n5 n6 n10
        self.assertEqual(r1["first_period"], "2025Q2"); self.assertEqual(r1["last_period"], "2026Q2")
        self.assertEqual(len(r1["evidence"]), 4); self.assertTrue(all("path" in e for e in r1["evidence"]))
        self.assertGreater(r1["lift"], 0)
        self.assertEqual(r["note_count"], 7)
        text = relations.render(r)
        self.assertIn("R1", text); self.assertIn("桥接 4 篇", text)

    def test_root_aggregates_by_root_and_pair_query(self):
        r = relations.relations_for(self.d, self.ref("r0"))
        self.assertEqual(r["aggregated_by"], "root")
        self.assertEqual([it["other"]["cluster_id"] for it in r["items"]], [self.ref("r1")])
        self.assertEqual(r["items"][0]["bridge_notes"], 5)     # n2 n3 n5 n6 n10
        pair = relations.relations_for(self.d, self.ref("r0/c1"), other=self.ref("r1"))
        self.assertEqual(len(pair["items"]), 1); self.assertEqual(pair["items"][0]["bridge_notes"], 2)   # 单对查询不设门槛
        with self.assertRaises(api.StructureError): relations.relations_for(self.d, "b" * 64 + ":r0")
        with self.assertRaises(api.StructureError): relations.relations_for(self.d, self.ref("nope"))

    def test_rising_pairs(self):
        r = relations.rising(self.d, min_recent=1, min_ratio=1.0)
        pairs = {(it["a"]["cluster_id"], it["b"]["cluster_id"]): it for it in r["items"]}
        self.assertIn((self.ref("r0/c0"), self.ref("r1")), pairs)
        self.assertEqual(r["recent_periods"], ["2025Q3", "2025Q4", "2026Q1", "2026Q2"])
        self.assertIn("正在变强", relations.render(r))
        self.assertEqual(relations.rising(self.d, min_recent=99)["items"], [])


if __name__ == "__main__": unittest.main()
