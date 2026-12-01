"""演变 v2：内存快照上验证份额、突发、分面、本期独有同现、首次同现与阶段判断；对象可为概念、视角、文件夹、簇。"""
import collections
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import evolve2
from test_structure_api import fixture as hierarchy_fixture

QS = ["2024Q1", "2024Q2", "2024Q3", "2024Q4", "2025Q1", "2025Q2", "2025Q3", "2025Q4"]
COUNTS = {"Alpha": [0, 0, 1, 1, 2, 3, 4, 4], "Beta": [4, 4, 3, 3, 1, 1, 0, 0], "Gamma": [3, 3, 3, 3, 0, 0, 0, 0], "Delta": [0, 0, 0, 0, 0, 2, 3, 4]}


def fixture():
    """每季 4 篇；A 上升、B 退潮、C 沉寂、D 新进入。A 的后期笔记同现 X（本期独有 / 首次同现），Y 全程同现。"""
    notes, per_note, ym, lens, sent = {}, {}, {}, {}, {}
    nid = 0
    for qi, q in enumerate(QS):
        for j in range(4):
            nid += 1
            y, qn = int(q[:4]), int(q[-1])
            folder = "Companies/Semis/Co" if j < 2 else "Journal"
            src = "sellside" if j < 2 else ("diary" if j == 3 else "primary")
            notes[nid] = {"path": f"{folder}/n{nid}.md", "folder": folder, "q": q, "title": f"n{nid}", "src": src}
            ym[nid] = (y, (qn - 1) * 3 + 1 + j % 3)
            cs = {"Yttrium"}
            for c, counts in COUNTS.items():
                if j < counts[qi]: cs.add(c)
            if "Alpha" in cs and qi >= 6: cs.add("Xenon")
            per_note[nid] = cs
            if j == 0: lens[nid] = {"估值"}
            if j == 1: sent[nid] = "pos" if qi >= 4 else "neg"
    notes_of = collections.defaultdict(set)
    for n, cs in per_note.items():
        for c in cs: notes_of[c].add(n)
    return {"notes": notes, "per_note": per_note, "notes_of": notes_of, "canon": {c: c for c in notes_of}, "df": {c: len(v) for c, v in notes_of.items()},
            "g": {"names": sorted(notes_of)}, "ym": ym, "lens": lens, "sent": sent, "date_src": {n: "filename" for n in notes},
            "snapshot_id": "test", "snapshot_revision": None}


class EvolveTests(unittest.TestCase):
    def setUp(self): self.d = fixture()

    def test_rising_concept_periods_and_signals(self):
        r = evolve2.evolve(self.d, "concept", "Alpha", min_total=3, min_period_n=3, z_min=1.0)      # 样本极小，门槛放低才能看到方向
        self.assertEqual(r["notes"], 15); self.assertEqual(r["window"], "quarter")
        self.assertEqual([p["period"] for p in r["periods"]], QS[2:])            # 从首次出现的季度起，含 0 期
        self.assertEqual([p["n"] for p in r["periods"]], [1, 1, 2, 3, 4, 4])
        self.assertEqual(r["periods"][-1]["share_pct"], 100.0); self.assertEqual(r["periods"][-1]["total"], 4)
        self.assertGreater(r["periods"][-1]["burst_z"], 0); self.assertLess(r["periods"][0]["burst_z"], 0)
        self.assertEqual(r["summary"]["stage"], "上升"); self.assertAlmostEqual(r["summary"]["trend_ratio"], 6.5, places=1)
        self.assertEqual(r["summary"]["peak_period"], "2025Q3"); self.assertEqual(r["summary"]["first_period"], "2024Q3")
        late = r["periods"][-1]
        self.assertIn("Xenon", late["distinctive"]); self.assertNotIn("Yttrium", late["distinctive"])
        self.assertIn("Xenon", r["periods"][4]["entrants"])                         # 2025Q3 首次同现
        self.assertEqual(r["periods"][3]["entrants"], [])
        self.assertEqual(late["source"], {"卖方": 2, "一手": 1, "日记": 1})
        self.assertEqual(late["lens"], {"估值": 1}); self.assertEqual(late["sentiment"], {"pos": 1})
        self.assertIn("Companies/Semis", late["area"])
        text = evolve2.render(r)
        self.assertIn("阶段 **上升**", text); self.assertIn("| 2025Q4 | 4 |", text)

    def test_stages(self):
        self.assertEqual(evolve2.evolve(self.d, "concept", "Beta", min_total=3)["summary"]["stage"], "退潮")
        self.assertEqual(evolve2.evolve(self.d, "concept", "Gamma", min_total=3)["summary"]["stage"], "沉寂")
        self.assertEqual(evolve2.evolve(self.d, "concept", "Delta", min_total=3)["summary"]["stage"], "新进入")

    def test_since_and_windows(self):
        r = evolve2.evolve(self.d, "concept", "Alpha", since="2025", min_total=3)
        self.assertEqual([p["period"] for p in r["periods"]], QS[4:])
        r = evolve2.evolve(self.d, "concept", "Beta", window="year", min_total=3)
        self.assertEqual([(p["period"], p["n"]) for p in r["periods"]], [("2024", 14), ("2025", 2)])
        r = evolve2.evolve(self.d, "concept", "Alpha", window="month", min_total=1)
        self.assertTrue(all(len(p["period"]) == 7 for p in r["periods"]))
        self.assertEqual(evolve2.normalize_since("2024Q3", "quarter"), "2024Q3")
        self.assertEqual(evolve2.normalize_since("2024-05", "quarter"), "2024Q2")
        self.assertEqual(evolve2.normalize_since("2024", "month"), "2024-01")
        with self.assertRaises(ValueError): evolve2.normalize_since("Q3", "quarter")
        with self.assertRaises(ValueError): evolve2.evolve(self.d, "concept", "Alpha", window="week")

    def test_other_kinds_and_errors(self):
        r = evolve2.evolve(self.d, "lens", "valuation", min_total=3)
        self.assertEqual((r["target"], r["notes"]), ("估值", 8))
        r = evolve2.evolve(self.d, "folder", "Journal", min_total=3)
        self.assertEqual(r["notes"], 16); self.assertEqual(r["periods"][0]["share_pct"], 50.0)
        with self.assertRaises(ValueError): evolve2.evolve(self.d, "concept", "nope", min_total=3)
        with self.assertRaises(ValueError): evolve2.evolve(self.d, "lens", "nope", min_total=3)
        with self.assertRaises(ValueError): evolve2.evolve(self.d, "folder", "Nowhere", min_total=3)
        with self.assertRaises(ValueError): evolve2.evolve(self.d, "tag", "Alpha", min_total=3)

    def test_cluster_kind_uses_hierarchy_reference(self):
        d = hierarchy_fixture()
        r = evolve2.evolve(d, "cluster", "a" * 64 + ":r0", min_total=1)
        self.assertEqual(r["notes"], 7); self.assertEqual(r["cluster_id"], "a" * 64 + ":r0"); self.assertEqual(r["level"], 1)
        with self.assertRaises(Exception): evolve2.evolve(d, "cluster", "b" * 64 + ":r0", min_total=1)


if __name__ == "__main__": unittest.main()
