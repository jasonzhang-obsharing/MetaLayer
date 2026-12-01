"""簇的材料新旧、语义维度之间的同向与背离、审计“升温”一栏：内存快照与临时文件，不联网，不读库内缓存。"""
import contextlib
import io
import json
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import audit
import evolve2
import note_vectors
import semantic_api
import semantic_layer as sl
import structure_api as api
from test_semantic_layer import REV, blobs, data_for
from test_structure_api import fixture as hierarchy_fixture
from unittest.mock import patch


def dated_fixture():
    """r0/c0 的笔记（1–4）集中在 2024 年，r0/c1 的笔记（5–7）集中在 2026 年；笔记 8、9 只有修改时间。"""
    d = hierarchy_fixture()
    d["ym"] = {1: (2024, 2), 2: (2024, 3), 3: (2024, 5), 4: (2024, 8), 5: (2026, 1), 6: (2026, 4), 7: (2026, 7), 8: (None, None), 9: (None, None)}
    return d


class LinkClusterRecencyTests(unittest.TestCase):
    def setUp(self):
        self.d = dated_fixture(); self.ref = lambda i: "a" * 64 + ":" + i

    def test_recency_uses_material_dates_only(self):
        r = api.recency(self.d, {1, 2, 3, 4, 8})
        self.assertEqual((r["dated"], r["undated"]), (4, 1))                     # 只有修改时间的笔记算日期不详
        self.assertEqual((r["first"], r["last"], r["median"]), ("2024-02", "2024-08", "2024-03"))
        self.assertEqual(r["recent_window"], ["2025Q4", "2026Q3"])                # 以全库最新材料所在季度为终点的四季
        self.assertEqual(r["recent_4q_share"], 0.0)
        self.assertEqual(r["library_recent_4q_share"], round(3 / 7, 3))
        self.assertEqual(api.recency(self.d, {8, 9}), {"dated": 0, "undated": 2})
        self.assertEqual(api.recency(hierarchy_fixture(), {1, 2}), {"dated": 0, "undated": 2})      # 旧快照没有 ym 也不报错

    def test_future_dated_filenames_do_not_move_the_window(self):
        self.d["ym"][9] = (2099, 1)
        self.assertEqual(api.recency(self.d, {5})["recent_window"], ["2025Q4", "2026Q3"])

    def test_cluster_lists_children_newest_first_and_ranks_member_concepts(self):
        out = api.dispatch("cluster", {"cluster_id": self.ref("r0"), "format": "json"}, self.d)
        self.assertEqual(out["recency"]["dated"], 7)
        self.assertEqual([c["cluster_id"] for c in out["children_by_recency"]], [self.ref("r0/c1"), self.ref("r0/c0")])
        newest = out["children_by_recency"][0]
        self.assertEqual((newest["median"], newest["recent_4q_share"]), ("2026-01", 0.75))          # 笔记 1 两个子簇共有
        ranked = api.concepts_by_recency(self.d, [("old", {1, 2, 3}), ("new", {5, 6, 7}), ("thin", {7})], min_dated=2, top=1)
        self.assertEqual(([x["concept"] for x in ranked["newest"]], [x["concept"] for x in ranked["oldest"]]), (["new"], ["old"]))
        self.assertEqual(ranked["ranked"], 2)                                       # 有日期的笔记不足 min_dated 的概念不排
        listing = api.dispatch("clusters", {"parent_id": self.ref("r0"), "format": "json"}, self.d)
        self.assertEqual([x["recency"]["median"] for x in listing["items"]], ["2024-03", "2026-01"])


class SemanticClusterRecencyTests(unittest.TestCase):
    def setUp(self):
        import relations
        self.saved = relations.MIN_LEAF_CONCEPTS; relations.MIN_LEAF_CONCEPTS = 2; relations._cache.clear()
        paths, vecs, truth = blobs()
        data = data_for(paths, truth)
        data["snapshot_id"] = "recency-test"
        data["ym"][1] = (None, None)                                                # 第一团里一篇只有修改时间
        sem = sl.build_semantic(data, note_vectors.knn_from_vectors(paths, vecs, k=20), None,
                                params={"sub_min_root": 50, "sub_min_size": 8, "k_cluster": 10, "k_layout": 15, "perplexity": 4}, log=lambda m: None)
        self.d = dict(data); self.d["g"] = dict(data["g"], semantic=sem)

    def tearDown(self):
        import relations
        relations.MIN_LEAF_CONCEPTS = self.saved; relations._cache.clear()

    def test_semantic_roots_carry_recency_and_text_names_it(self):
        listing = semantic_api.clusters(self.d, {"limit": 10})
        medians = sorted(x["recency"]["median"] for x in listing["items"])
        self.assertEqual(medians, ["2025-01", "2025-04", "2025-07"])               # 三团分别在 1、4、7 月
        self.assertEqual(sum(x["recency"]["undated"] for x in listing["items"]), 1)
        self.assertEqual(sum(x["recency"]["dated"] + x["recency"]["undated"] for x in listing["items"]), sum(x["size"] for x in listing["items"]))
        newest = max(listing["items"], key=lambda x: x["recency"]["median"])
        detail = semantic_api.cluster(self.d, {"cluster_id": newest["cluster_id"]})
        self.assertEqual(detail["recency"]["recent_4q_share"], 1.0)
        self.assertIn("concepts_by_recency", detail)
        if detail.get("children"):
            self.assertEqual(len(detail["children_by_recency"]), len(detail["children"]))
        text = semantic_api.dispatch("cluster", {"cluster_id": newest["cluster_id"]}, self.d)
        self.assertIn("材料日期  中位 2025-07", text); self.assertNotIn("时间跨度", text)
        self.assertIn("材料中位", semantic_api.dispatch("clusters", {}, self.d))


def axis_rows(values):
    """values: {期: {轴: (均值, 标准误)}} → evolve 的 periods 行。"""
    return [{"period": p, "axes": {a: {"n": 30, "value": v, "lo": v - 1.96 * se, "hi": v + 1.96 * se, "z_history": None} for a, (v, se) in ax.items()}}
            for p, ax in values.items()]


class AxisComovementTests(unittest.TestCase):
    def test_level_correlation_same_direction_and_divergence(self):
        rows = axis_rows({"2025Q1": {"tone": (0.0, .02), "supply": (0.0, .02)}, "2025Q2": {"tone": (0.2, .02), "supply": (0.3, .02)},
                          "2025Q3": {"tone": (0.4, .02), "supply": (0.5, .02)}, "2025Q4": {"tone": (0.6, .02), "supply": (0.2, .02)},
                          "2026Q1": {"tone": (0.61, .02), "supply": (0.25, .02)}})
        rows.insert(2, {"period": "2025Q2b", "axes": {"tone": {"n": 2, "value": None, "lo": None, "hi": None, "z_history": None}}})   # 样本不足的期跳过
        (c,) = evolve2.axis_comovement(rows, ["tone", "supply"], {"tone~supply": 0.31})
        self.assertEqual((c["a"], c["b"], c["periods"], c["moves"]), ("tone", "supply", 5, 4))
        self.assertEqual(c["same_direction"], 0.75)
        self.assertEqual([x["period"] for x in c["diverging"]], ["2025Q4"])           # 2026Q1 两条轴同向，不算背离
        self.assertEqual(c["diverging"][0]["delta"], {"tone": 0.2, "supply": -0.3})
        self.assertIsNotNone(c["level_r"]); self.assertEqual(c["library_r"], 0.31)

    def test_changes_inside_the_noise_are_not_divergence(self):
        rows = axis_rows({"2025Q1": {"tone": (0.0, .3), "supply": (0.0, .3)}, "2025Q2": {"tone": (0.2, .3), "supply": (-0.2, .3)}})
        (c,) = evolve2.axis_comovement(rows, ["tone", "supply"])
        self.assertEqual((c["diverging"], c["level_r"], c["same_direction"]), ([], None, 0.0))

    def test_render_has_dimension_table(self):
        rows = axis_rows({"2025Q1": {"tone": (0.0, .02), "supply": (0.0, .02)}, "2025Q2": {"tone": (0.2, .02), "supply": (-0.3, .02)}})
        r = {"kind": "concept", "target": "X", "notes": 60, "dated_notes": 60, "overall_share_pct": 1.0, "min_period_total": 1, "window": "quarter",
             "summary": {"first_period": "2025Q1", "last_period": "2025Q2", "peak_period": "2025Q2", "peak_n": 30, "stage": "平稳", "trend_ratio": None,
                         "trend_note": "", "sources": {}, "lens": {}, "sentiment": {}, "areas": {}, "undated": 0},
             "periods": [dict(p, n=30, total=100, share_pct=30, lift=1, burst_z=0, source={}, lens={}, sentiment={}, distinctive=[], entrants=[]) for p in rows],
             "axes": {"tone": {"pos_label": "乐观", "neg_label": "悲观"}, "supply": {"pos_label": "求大于供", "neg_label": "供大于求"}}}
        r["axis_comovement"] = evolve2.axis_comovement(r["periods"], ["tone", "supply"])
        text = evolve2.render(r)
        self.assertIn("**维度之间**", text); self.assertIn("2025Q2（+0.20 / -0.30）", text)


def hot_graph():
    names = ["Hot", "Big", "Cold", "Thin"]
    evo = {"0": {"2025Q2": [2], "2025Q3": [2], "2026Q2": [30], "2026Q3": [25]},             # 季均 27.5 对 1：升温
           "1": {q: [100] for q in ["2025Q2", "2025Q3", "2025Q4", "2026Q1", "2026Q2", "2026Q3"]},   # 一直很多：不算升温
           "2": {"2025Q2": [20], "2026Q2": [1]},
           "3": {"2026Q2": [3], "2026Q3": [2]}}                                                        # 最近两季不足 6 篇
    nodes = [{"id": "r0", "level": 1, "display_name": "热门方向"}, {"id": "r1", "level": 1, "display_name": "其他"}]
    return {"names": names, "evo": evo, "hierarchy": {"nodes": nodes, "node_paths": [["r0"], ["r1"], ["r1"], ["r1"]]}}


QS = ["2025Q1", "2025Q2", "2025Q3", "2025Q4", "2026Q1", "2026Q2", "2026Q3"]


class AuditHotTests(unittest.TestCase):
    def test_hot_matches_dashboard_rise_formula(self):
        r = audit.hot(hot_graph(), QS, "2026Q3")
        self.assertEqual((r["recent_quarters"], r["previous_quarters"]), (["2026Q2", "2026Q3"], ["2025Q2", "2025Q3", "2025Q4", "2026Q1"]))
        self.assertEqual([x["term"] for x in r["rows"]], ["Hot"])
        top = r["rows"][0]
        self.assertEqual((top["recent"], top["previous"], top["cluster"]), (55, 4, "热门方向"))
        self.assertEqual(top["ratio"], round((55 / 2 + .5) / (4 / 4 + .5), 2))
        self.assertIsNone(audit.hot(hot_graph(), QS[:4], "2025Q4"))                    # 不足六季时不给

    def test_hot_by_month_reads_monthly_counts(self):
        g = hot_graph()
        g["evo_m"] = {"0": [[202603, 1], [202604, 1], [202605, 1], [202606, 1], [202608, 20, 2, 0, 0], [202609, 18]],
                      "1": [[m, 30] for m in (202603, 202604, 202605, 202606, 202607, 202608, 202609)]}
        import time
        with patch.object(time, "localtime", lambda *a: time.struct_time((2026, 9, 23, 0, 0, 0, 2, 266, -1))):
            r = audit.hot(g, [], None, grain="month")
        self.assertEqual((r["grain"], r["recent_quarters"], r["previous_quarters"]), ("month", ["2026-08", "2026-09"], ["2026-04", "2026-05", "2026-06", "2026-07"]))
        self.assertEqual([(x["term"], x["recent"], x["previous"]) for x in r["rows"]], [("Hot", 38, 3)])     # Big 每月一样多，不算升温
        self.assertIsNone(audit.hot({"names": ["Hot"], "hierarchy": {}}, [], None, grain="month"))      # 旧代结构没有 evo_m 时不给

    def test_show_prints_hot_section_from_graph_file(self):
        with tempfile.TemporaryDirectory() as tmp:
            out, graph = Path(tmp) / "audit.json", Path(tmp) / "graph.json"
            out.write_text(json.dumps({"quarters": QS, "last": "2026Q3", "prev": "2026Q2"}), encoding="utf-8")
            graph.write_text(json.dumps(hot_graph()), encoding="utf-8")
            saved = audit.OUT, audit.GRAPH
            audit.OUT, audit.GRAPH = str(out), str(graph)
            try:
                buf = io.StringIO()
                with contextlib.redirect_stdout(buf): audit.show("hot")
                audit.GRAPH = None
                none = io.StringIO()
                with contextlib.redirect_stdout(none): audit.show("hot")
            finally:
                audit.OUT, audit.GRAPH = saved
        self.assertIn("升温", buf.getvalue()); self.assertIn("Hot", buf.getvalue()); self.assertIn("热门方向", buf.getvalue())
        self.assertNotIn("Big", buf.getvalue())
        self.assertEqual(none.getvalue(), "")                                           # 没有图文件时安静跳过


if __name__ == "__main__":
    unittest.main()
