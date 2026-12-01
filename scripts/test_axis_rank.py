"""横截面排行：内存快照上验证读数口径、默认期、四种排序、范围、时间分桶、同组合并、来源排除、自定义轴与文字输出。不读磁盘、不联网。"""
import collections
import datetime as dt
import math
import sys
import unittest
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parent))
import axis_rank
import semantic_axes
import structure_api

TODAY = dt.date(2026, 10, 18)
SRC = ["卖方", "独立媒体", "日记"]
SRC_KEY = {"卖方": "sellside", "独立媒体": "indep", "日记": "diary"}
A = "Collection/Companies/Semis/Co"
B = "Collection/Topics/AI"
MONTHS = [(2025, m) for m in range(1, 13)] + [(2026, m) for m in range(1, 11)]


def fixture():
    names = ["Alpha", "Beta", "Gamma", "Delta", "Eps", "Zeta", "ABC", "2024Q1", "Technology"]
    notes, ym, per_note, lens = {}, {}, {}, {}
    paths, nodes, cert, tone = [], [], [], []

    def add(path, y, m, src, concepts, root, sub, c, t, lens_=None):
        nid = len(notes) + 1
        notes[nid] = {"path": path, "folder": path.rsplit("/", 1)[0], "q": f"{y}Q{(m - 1) // 3 + 1}", "title": path.rsplit("/", 1)[-1][:-3], "src": SRC_KEY[SRC[src]]}
        ym[nid] = (y, m); per_note[nid] = set(concepts)
        if lens_: lens[nid] = set(lens_)
        paths.append(path); nodes.append([0.0, 0.0, root, sub, src, y, root]); cert.append(c); tone.append(t)
        return nid

    for k, (y, m) in enumerate(MONTHS):                       # 目录 A：每月两篇，确定性逐月上升
        add(f"{A}/Co note - {y}{m:02d}15.md", y, m, 0, ["Alpha", "Beta", "Gamma", "ABC"], 0, 0 if k < 11 else -1, 1000 + 50 * k, 500)
        add(f"{A}/Co review - {y}{m:02d}20.md", y, m, 0, ["Alpha", "Beta", "Gamma"], 0, 0 if k < 11 else -1, 900 + 50 * k, 600, ["估值"])
    for k, (y, m) in enumerate(MONTHS):                       # 目录 B：每月一篇，确定性逐月下降
        add(f"{B}/AI piece - {y}{m:02d}10.md", y, m, 1, ["Delta", "Eps", "Zeta"], 1, -1, -800 - 20 * k, -300)
    for d in range(1, 15):                                     # 日记：9 月 1–14 日每天一篇，10 月 1–3 日各一篇
        add(f"Journal/2026/2026-09-{d:02d}.md", 2026, 9, 2, ["Alpha", "Delta", "Technology", "2024Q1"], 2, -1, -2000 + 100 * d, 0)
    for d in range(1, 4):
        add(f"Journal/2026/2026-10-{d:02d}.md", 2026, 10, 2, ["Alpha", "Delta"], 2, -1, -500, 0)
    add("Journal/2026/weekly summary.md", 2026, 9, 2, ["Alpha"], 2, -1, 300, 0)           # 只有年月（frontmatter），文件名没有日
    notes_of = collections.defaultdict(set)
    for nid, cs in per_note.items():
        for c in cs: notes_of[c].add(nid)
    n = len(paths)
    src_idx = np.asarray([r[4] for r in nodes])

    def axis(aid, name, pos, neg, scores):
        s = np.asarray(scores, np.float64) / semantic_axes.SCALE
        base = {SRC[k]: round(float(s[src_idx == k].mean()), 5) for k in range(len(SRC)) if (src_idx == k).sum() >= 20}
        return {"id": aid, "name": name, "pos_label": pos, "neg_label": neg, "anchors": [2, 2], "anchors_hash": "x", "pole_cosine": 0.3,
                "covered": n, "mean": round(float(s.mean()), 5), "std": round(float(s.std()), 5), "baseline": base, "top": [], "bottom": []}

    axes = {"version": semantic_axes.VERSION, "status": "ok", "model": "fake", "config_version": 1, "config_source": "bundled",
            "axes": [axis("tone", "乐观—悲观", "乐观", "悲观", tone), axis("certainty", "确定性—不确定性", "确定性高", "不确定性高", cert)],
            "scores": {"tone": [int(v) for v in tone], "certainty": [int(v) for v in cert]}, "correlation": {},
            "ym": [ym[i + 1][0] * 100 + ym[i + 1][1] for i in range(n)]}
    sem = {"version": "semantic-clusters-1.0", "paths": paths, "titles": [p.rsplit("/", 1)[-1][:-3] for p in paths], "nodes": nodes, "src_names": SRC,
           "roots": [{"id": "s0", "level": 1, "size": 44, "display_name": "半导体公司研究"}, {"id": "s1", "level": 1, "size": 22, "display_name": "AI 主题"},
                     {"id": "s2", "level": 1, "size": 18, "display_name": "日记"}],
           "subs": [{"id": "s0/0", "level": 2, "root": "s0", "size": 22, "display_name": "早期材料"}], "link_ids": ["r0", "r1", "r2"], "link_names": ["半导体", "AI", "杂项"],
           "axes": axes, "members": [], "stats": {"notes": n, "roots": 3, "subs": 1}}
    defs = [("r0", [0, 1, 2]), ("r1", [3, 4, 5]), ("r2", [6, 7, 8])]
    hnodes = [{"id": i, "parent_id": None, "root_id": k, "level": 1, "members": mem, "representatives": mem[:3], "children": [], "concept_count": len(mem),
               "split_reason": "small", "display_name": {"r0": "半导体", "r1": "AI", "r2": "杂项"}[i]} for k, (i, mem) in enumerate(defs)]
    g = {"names": names, "nd": [[i, 0, 0., 0.] for i in range(len(names))], "ed": [], "comms": [],
         "hierarchy": {"version": structure_api.VERSION, "structure_revision": "a" * 64, "roots": ["r0", "r1", "r2"], "nodes": hnodes,
                       "node_paths": [["r0"]] * 3 + [["r1"]] * 3 + [["r2"]] * 3, "edges": []},
         "semantic": sem}
    return {"notes": notes, "per_note": per_note, "notes_of": notes_of, "canon": {c: c for c in names}, "df": {c: len(v) for c, v in notes_of.items()},
            "g": g, "ym": ym, "lens": lens, "sent": {}, "date_src": {nid: "filename" for nid in notes}, "nb": collections.defaultdict(dict), "comm": {},
            "snapshot_revision": "a" * 64, "snapshot_id": "rank-test"}


def expected(d, paths, axis="certainty", adjusted=False):
    """直接按口径重算一组笔记的均值：绝对读数 = (分数 − 全库均值) ÷ 全库标准差；adjusted=True 时扣该篇来源的基准。"""
    sem = d["g"]["semantic"]; ax = next(a for a in sem["axes"]["axes"] if a["id"] == axis)
    pos = {p: i for i, p in enumerate(sem["paths"])}
    vals = []
    for p in paths:
        i = pos[p]; src = sem["src_names"][sem["nodes"][i][4]]
        base = ax["baseline"].get(src, ax["mean"]) if adjusted else ax["mean"]
        vals.append((sem["axes"]["scores"][axis][i] / semantic_axes.SCALE - base) / ax["std"])
    return float(np.mean(vals))


class RankTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        import relations
        cls.saved = relations.MIN_LEAF_CONCEPTS; relations.MIN_LEAF_CONCEPTS = 2; relations._cache.clear()

    @classmethod
    def tearDownClass(cls):
        import relations
        relations.MIN_LEAF_CONCEPTS = cls.saved; relations._cache.clear()

    def setUp(self):
        self.d = fixture()

    def rank(self, **kw):
        kw.setdefault("today", TODAY)
        return axis_rank.rank(self.d, **kw)

    def test_default_period_is_latest_finished_and_values_match_formula(self):
        r = self.rank(kind="concept", min_n=3, limit=3)
        self.assertEqual(r["period"], "2026Q3"); self.assertFalse(r["in_progress"]); self.assertEqual(r["previous_period"], "2026Q2")
        self.assertEqual(r["axis"], "certainty"); self.assertTrue(r["unit"].startswith("全库标准差（不扣来源基准"))
        rows = {x["label"]: x for x in r["highest"] + r["lowest"]}
        beta = rows["Beta"]
        self.assertEqual(beta["names"], ["Beta", "Gamma"])                                   # 成员完全相同的概念合成一行
        q3 = [f"{A}/Co note - 2026{m:02d}15.md" for m in (7, 8, 9)] + [f"{A}/Co review - 2026{m:02d}20.md" for m in (7, 8, 9)]
        self.assertEqual(beta["n"], 6); self.assertAlmostEqual(beta["value"], expected(self.d, q3), places=3)
        self.assertAlmostEqual(beta["adjusted"], expected(self.d, q3, adjusted=True), places=3)          # 扣来源基准的读数随行附上
        self.assertNotAlmostEqual(beta["value"], beta["adjusted"], places=2)                               # 卖方基准 ≠ 全库均值，两者应不同
        self.assertLess(beta["lo"], beta["value"]); self.assertGreater(beta["hi"], beta["value"])
        self.assertEqual(beta["sources"], "卖方6"); self.assertEqual(beta["df"], 44)
        q2 = [f"{A}/Co note - 2026{m:02d}15.md" for m in (4, 5, 6)] + [f"{A}/Co review - 2026{m:02d}20.md" for m in (4, 5, 6)]
        self.assertAlmostEqual(beta["previous"], expected(self.d, q2), places=3)
        self.assertAlmostEqual(beta["change"], beta["value"] - beta["previous"], places=2)      # change 由未取整的值算，取整后可差 0.001
        self.assertIsNotNone(beta["z_history"]); self.assertGreater(beta["z_history"], 0)      # 确定性逐月上升，当季高于自身历史
        self.assertNotIn("Technology", rows); self.assertNotIn("2024Q1", rows); self.assertIn("ABC", rows)   # 泛词与期别记号不进排行，三字母实体保留
        self.assertEqual(rows["Alpha"]["n"], 21)                                            # 目录 A 6 篇 + 日记 15 篇（含只有年月的那篇）
        self.assertEqual(r["highest"][0]["rank"], 1); self.assertEqual(r["lowest"][0]["rank"], r["objects"])
        self.assertTrue(all(x["label"] in ("Delta", "Eps", "Zeta", "Alpha") for x in r["lowest"][:2]))
        self.assertEqual([p["period"] for p in r["periods"]][-2:], ["2026Q3", "2026Q4"])

    def test_default_min_n_and_in_progress_period(self):
        r = self.rank(kind="concept")
        self.assertEqual(r["min_n"], 10); self.assertEqual({x["label"] for x in r["highest"]}, {"Alpha", "Delta"})
        r = self.rank(kind="concept", period="2026Q4", min_n=2)
        self.assertTrue(r["in_progress"]); self.assertEqual(r["period"], "2026Q4")
        r = self.rank(kind="concept", min_n=3, today=dt.date(2026, 7, 10))
        self.assertEqual(r["period"], "2026Q2")
        r = self.rank(kind="concept", min_n=3, window="month")
        self.assertEqual(r["period"], "2026-09"); self.assertEqual(r["previous_period"], "2026-08")

    def test_all_and_bounds(self):
        r = self.rank(kind="concept", period="all", min_n=3)
        rows = {x["label"]: x for x in r["highest"] + r["lowest"]}
        self.assertEqual(rows["Beta"]["n"], 44); self.assertIsNone(rows["Beta"]["previous"]); self.assertIsNone(rows["Beta"]["z_history"])
        self.assertAlmostEqual(rows["Beta"]["value"], expected(self.d, [p for p in self.d["g"]["semantic"]["paths"] if p.startswith(A + "/")]), places=3)
        r = self.rank(kind="concept", period="all", min_n=3, until="2025-06")
        rows = {n: x for x in r["highest"] + r["lowest"] for n in x["names"]}
        self.assertEqual(rows["Beta"]["n"], 12); self.assertEqual(rows["Beta"]["names"], ["Alpha", "Beta", "Gamma"])   # 2025 上半年三者成员相同
        r = self.rank(kind="concept", min_n=3, since="2026", until="2026Q2")
        self.assertEqual(r["period"], "2026Q2"); self.assertEqual([p["period"] for p in r["periods"]], ["2026Q1", "2026Q2"])
        with self.assertRaises(axis_rank.RankError): self.rank(kind="concept", since="2026Q3", until="2026Q1")
        with self.assertRaises(axis_rank.RankError): self.rank(kind="concept", since="last year")

    def test_sort_modes(self):
        chg = self.rank(kind="concept", min_n=3, sort="change", limit=2)
        vals = [x["change"] for x in chg["highest"]]
        self.assertEqual(vals, sorted(vals, reverse=True)); self.assertGreater(chg["highest"][0]["change"], chg["lowest"][0]["change"])
        zs = self.rank(kind="concept", min_n=3, sort="z", limit=2)
        self.assertTrue(all(x["z_history"] is not None for x in zs["highest"] + zs["lowest"]))
        self.assertEqual([x["z_history"] for x in zs["highest"]], sorted([x["z_history"] for x in zs["highest"]], reverse=True))
        bound = self.rank(kind="concept", min_n=3, sort="bound", limit=2)
        los = [x["lo"] for x in bound["highest"]]; his = [x["hi"] for x in bound["lowest"]]
        self.assertEqual(los, sorted(los, reverse=True)); self.assertEqual(his, sorted(his))
        with self.assertRaises(axis_rank.RankError): self.rank(kind="concept", sort="random")

    def test_time_buckets_within_diary_folder(self):
        days = self.rank(kind="day", within="Journal")
        self.assertEqual(days["objects"], 17); self.assertEqual(days["period"], "all"); self.assertIsNone(days["window"])
        self.assertEqual(days["within"], ["目录 Journal（18 篇）"])
        top = days["highest"][0]
        self.assertEqual(top["label"], "2026-10-01"); self.assertEqual(top["n"], 1); self.assertIsNone(top["lo"])      # 10 月三天并列最高，按日期先后
        self.assertAlmostEqual(top["value"], expected(self.d, ["Journal/2026/2026-10-01.md"]), places=3)
        self.assertEqual(days["highest"][3]["label"], "2026-09-14")
        self.assertEqual(days["lowest"][0]["label"], "2026-09-01")
        sep2 = next(x for x in days["highest"] + days["lowest"] if x["label"] == "2026-09-02")
        self.assertAlmostEqual(sep2["change"], sep2["value"] - days["lowest"][0]["value"], places=3)
        withday = self.rank(kind="day", within="Journal", day_of={"Journal/2026/weekly summary.md": "2026-09-20"})
        self.assertEqual(withday["objects"], 18)
        self.assertIn("2026-09-20", {x["label"] for x in withday["highest"] + withday["lowest"]})
        bad = self.rank(kind="day", within="Journal", day_of={"Journal/2026/weekly summary.md": "2026-08-20"})   # 与语义层记的年月不符，不采用
        self.assertEqual(bad["objects"], 17)
        weeks = self.rank(kind="week", within="Journal", min_n=2)
        labels = [x["label"] for x in weeks["highest"] + weeks["lowest"]]
        self.assertTrue(any(l.startswith("2026-W37（09-07 ~ 09-13）") for l in labels), labels)
        self.assertEqual(weeks["objects"], 3)                                                 # 8/31–9/6、9/7–9/13、9/14 单独一周只有 1 篇，10 月那周 3 篇
        months = self.rank(kind="month", within="Journal")
        self.assertEqual([x["label"] for x in months["highest"]], ["2026-10", "2026-09"])
        self.assertEqual({x["label"]: x["n"] for x in months["highest"]}, {"2026-10": 3, "2026-09": 15})
        self.assertAlmostEqual(months["highest"][0]["change"], months["highest"][0]["value"] - months["highest"][1]["value"], places=3)
        bounded = self.rank(kind="day", within="Journal", since="2026-09-10", until="2026-09-12")
        self.assertEqual(bounded["objects"], 3); self.assertEqual(bounded["period"], "2026-09-10 ~ 2026-09-12")
        with self.assertRaises(axis_rank.RankError): self.rank(kind="day", within="Journal", period="2026Q3")

    def test_within_cluster_and_folder_kinds(self):
        r = self.rank(kind="concept", within="a" * 64 + ":s2", min_n=3)
        self.assertEqual({x["label"] for x in r["highest"] + r["lowest"]}, {"Alpha", "Delta"})
        self.assertEqual({x["label"]: x["n"] for x in r["highest"] + r["lowest"]}["Alpha"], 15)
        r = self.rank(kind="concept", within=["Journal", "a" * 64 + ":r1"], min_n=3)              # 目录与链接簇的并集
        self.assertEqual({n for x in r["highest"] + r["lowest"] for n in x["names"]}, {"Alpha", "Delta", "Eps", "Zeta"})
        with self.assertRaises(axis_rank.RankError): self.rank(kind="concept", within="Nowhere")
        with self.assertRaises(axis_rank.RankError): self.rank(kind="concept", within="a" * 64 + ":zz")
        f = self.rank(kind="folder", min_n=3)
        self.assertEqual({x["label"] for x in f["highest"] + f["lowest"]}, {"Collection/Companies", "Collection/Topics", "Journal/2026"})
        f = self.rank(kind="folder", within="Collection", min_n=3)
        self.assertEqual({x["label"] for x in f["highest"] + f["lowest"]}, {"Collection/Companies", "Collection/Topics"})
        f = self.rank(kind="folder", within="Collection", depth=3, min_n=3)
        self.assertIn(A, {x["label"] for x in f["highest"] + f["lowest"]})

    def test_semantic_link_lens_note_kinds(self):
        s = self.rank(kind="semantic")
        labels = {x["label"]: x for x in s["highest"] + s["lowest"]}
        self.assertEqual(set(labels), {"半导体公司研究", "日记"})                                   # AI 主题当季 3 篇不足 5；早期材料子簇当季没有材料
        self.assertEqual(labels["半导体公司研究"]["cluster_id"], "a" * 64 + ":s0"); self.assertEqual(labels["半导体公司研究"]["level"], 1)
        s = self.rank(kind="semantic", period="2025Q2", min_n=3)
        self.assertIn("早期材料", {n for x in s["highest"] + s["lowest"] for n in x["names"]})            # 当季成员与大簇完全相同，并成一行
        c = self.rank(kind="cluster", min_n=3)
        rows = {x["label"]: x for x in c["highest"] + c["lowest"]}
        self.assertIn("半导体", rows); self.assertIn("AI", rows); self.assertEqual(rows["半导体"]["membership"], "grouped_notes")
        self.assertEqual(c["membership"], "grouped_notes 优先，取不到时概念并集")
        l = self.rank(kind="lens", min_n=3)
        self.assertEqual([x["label"] for x in l["highest"]], ["估值"]); self.assertEqual(l["highest"][0]["n"], 3)
        n = self.rank(kind="note", within="Journal", limit=3)
        self.assertEqual(n["objects"], 15); self.assertEqual(n["period"], "2026Q3")                  # 单篇也按期：缺省最近一个已结束的季度
        n = self.rank(kind="note", within="Journal", limit=3, period="all")
        self.assertEqual(n["objects"], 18); self.assertEqual(len(n["highest"]), 3); self.assertEqual(len(n["lowest"]), 3)
        self.assertEqual(n["highest"][0]["path"], "Journal/2026/weekly summary.md"); self.assertEqual(n["highest"][0]["n"], 1)

    def test_exclude_sources_and_custom_axis(self):
        r = self.rank(kind="concept", min_n=3, exclude_sources=["日记"])
        self.assertEqual({x["label"]: x["n"] for x in r["highest"] + r["lowest"]}["Alpha"], 6); self.assertEqual(r["exclude_sources"], ["日记"])
        r = self.rank(kind="concept", min_n=3, exclude_sources="diary")
        self.assertEqual({x["label"]: x["n"] for x in r["highest"] + r["lowest"]}["Alpha"], 6)
        with self.assertRaises(axis_rank.RankError): self.rank(kind="concept", exclude_sources=["火星"])
        n = self.d["g"]["semantic"]["stats"]["notes"]
        custom = {"axes": [{"id": "custom", "name": "竞争压力", "pos_label": "压力大", "neg_label": "护城河稳固", "mean": 0.0, "std": 0.01, "baseline": {}}],
                  "scores": {"custom": [100 if i % 2 else -100 for i in range(n)]}}
        r = self.rank(kind="concept", min_n=3, custom_axis=custom)
        self.assertEqual(r["axis"], "custom"); self.assertEqual(r["pos_label"], "压力大")
        r2 = self.rank(kind="concept", min_n=3, custom_axis=custom, axis="tone")
        self.assertEqual(r2["axis"], "tone")
        with self.assertRaises(axis_rank.RankError): self.rank(kind="concept", axis="mood")

    def test_render_and_errors(self):
        text = axis_rank.render(self.rank(kind="concept", min_n=3, limit=2))
        self.assertIn("### 排行 · 概念 · 确定性—不确定性（确定性高 ↔ 不确定性高）· 期 2026Q3 · 范围：全库", text)
        self.assertIn("最偏「确定性高」", text); self.assertIn("最偏「不确定性高」", text); self.assertIn("| 名次 | 概念 | 读数 | 95% 区间 | 篇数 | 来源 | 较 2026Q2 | 相对自身历史 z |", text)
        self.assertIn("Beta＝Gamma", text); self.assertIn("可排的期", text)
        short = axis_rank.render(self.rank(kind="concept", min_n=3))
        self.assertIn("有读数的概念不超过 limit=10 个，已全部列在上表", short); self.assertIn("下一步：evolve(concept=<名>)", text)
        text = axis_rank.render(self.rank(kind="day", within="Journal"))
        self.assertIn("范围 all", text); self.assertIn("| 名次 | 日 |", text); self.assertIn("较上一桶", text)
        text = axis_rank.render(self.rank(kind="concept", period="2026Q4", min_n=2))
        self.assertIn("2026Q4（进行中）", text)
        for bad in ({"kind": "company"}, {"limit": 0}, {"limit": 99}, {"min_n": 0}, {"window": "week"}, {"depth": 9}, {"period": "2031Q1"}):
            with self.assertRaises(axis_rank.RankError, msg=bad): self.rank(**bad)
        with self.assertRaises(axis_rank.RankError): self.rank(kind="concept", min_n=500)
        sem = self.d["g"]["semantic"]; sem["axes"]["status"] = "unavailable"
        with self.assertRaises(axis_rank.RankError): self.rank(kind="concept")
        del self.d["g"]["semantic"]
        with self.assertRaises(axis_rank.RankError): self.rank(kind="concept")


if __name__ == "__main__":
    unittest.main()
