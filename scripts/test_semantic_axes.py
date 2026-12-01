"""语义维度轴：锚句定方向、逐篇打分、来源基准、相对自身历史的 z、锚句缓存、库内锚句文件优先、取向量失败不让构建失败；以及中心漂移等向量信号。不触网。"""
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parent))
import semantic_axes as sa

DIM = 8
CONFIG = """version: 1
axes:
  - id: tone
    name: 乐观—悲观
    pos_label: 乐观
    neg_label: 悲观
    pos: [tone+1, tone+2, tone+3]
    neg: [tone-1, tone-2, tone-3]
  - id: supply
    name: 紧缺—过剩
    pos_label: 紧缺
    neg_label: 过剩
    pos: [supply+1, supply+2]
    neg: [supply-1, supply-2]
"""


def fake_embed(texts):
    """锚句文本形如 tone+1 / supply-2：第一条轴落在第 0 维，第二条落在第 1 维，正负号决定方向，再加一点公共分量。"""
    out = []
    for t in texts:
        axis, sign = (0 if t.startswith("tone") else 1), (1.0 if "+" in t else -1.0)
        v = np.full(DIM, 0.3, np.float32); v[axis] += sign
        out.append(v)
    return np.asarray(out, np.float32)


def fixture(n=60):
    rng = np.random.default_rng(5)
    paths, vecs, nodes, notes, sent, ym = [], [], [], {}, {}, {}
    for i in range(n):
        src = i % 2                                       # 0 = 卖方（整体偏乐观），1 = 日更
        tone = (0.6 if src == 0 else 0.0) + (0.8 if i % 3 == 0 else -0.8 if i % 3 == 1 else 0.0)
        v = rng.normal(0, 0.05, DIM).astype(np.float32); v[0] += tone; v[1] += 0.5 if i < n // 2 else -0.5; v[2:] += 0.3
        p = f"Co/note-{i:03d}.md"
        paths.append(p); vecs.append(v / np.linalg.norm(v)); nodes.append([0.0, 0.0, 0, -1, src, 2025, -1])
        notes[i] = {"path": p, "title": f"note {i}", "src": "sellside" if src == 0 else "update"}
        sent[i] = "pos" if i % 3 == 0 else "neg" if i % 3 == 1 else "neu"
        ym[i] = (2024 + (i // 12) // 4, ((i // 12) % 4) * 3 + 1)
    sem = {"paths": paths, "titles": [f"note {i}" for i in range(n)], "nodes": nodes, "src_names": ["卖方", "日更"]}
    return sem, paths, np.vstack(vecs), {"notes": notes, "sent": sent, "ym": ym}


class AxesBuild(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.cfg = Path(self.dir.name) / "axes.yaml"
        self.cfg.write_text(CONFIG, encoding="utf-8")
        self.sem, self.paths, self.vecs, self.data = fixture()

    def tearDown(self):
        self.dir.cleanup()

    def build(self, embed=fake_embed, **kw):
        return sa.build(self.sem, self.paths, self.vecs, self.data, embed, cache_root=self.dir.name, model="fake", config=str(self.cfg), log=lambda m: None, **kw)

    def test_scores_validation_baseline_and_shape(self):
        ax = self.build()
        self.assertEqual((ax["status"], ax["version"], ax["config_source"]), ("ok", sa.VERSION, "explicit"))
        self.assertEqual([a["id"] for a in ax["axes"]], ["tone", "supply"])
        tone = ax["axes"][0]
        self.assertEqual(tone["anchors"], [3, 3])
        self.assertEqual(tone["covered"], 60)
        self.assertEqual(tone["validation"]["auc"], 1.0)                       # 正面标签的笔记在轴上全部高于负面
        self.assertGreater(tone["validation"]["mean_pos"], tone["validation"]["mean_neu"])
        self.assertGreater(tone["validation"]["mean_neu"], tone["validation"]["mean_neg"])
        self.assertGreater(tone["baseline"]["卖方"], tone["baseline"]["日更"])     # 来源基准：卖方整体更乐观
        self.assertNotIn("validation", ax["axes"][1])
        s = ax["scores"]["supply"]
        self.assertTrue(all(isinstance(v, int) for v in s))
        self.assertGreater(np.mean(s[:30]), np.mean(s[30:]))
        self.assertEqual(len(ax["ym"]), 60)
        self.assertEqual(ax["ym"][0], 202401)
        self.assertIn("tone~supply", ax["correlation"])
        top = tone["top"][0][0]
        self.assertEqual(self.data["sent"][top], "pos")

    def test_notes_without_vectors_get_null_and_are_not_counted(self):
        ax = sa.build(self.sem, self.paths[:40], self.vecs[:40], self.data, fake_embed, cache_root=self.dir.name, model="fake", config=str(self.cfg), log=lambda m: None)
        self.assertEqual(ax["axes"][0]["covered"], 40)
        self.assertTrue(all(v is None for v in ax["scores"]["tone"][40:]))

    def test_anchor_vectors_are_cached_by_text(self):
        embed = Mock(side_effect=fake_embed)
        self.build(embed)
        calls = embed.call_count
        self.build(embed)
        self.assertEqual(embed.call_count, calls)
        self.cfg.write_text(CONFIG.replace("tone+3", "tone+9"), encoding="utf-8")
        self.build(embed)
        self.assertEqual(embed.call_args[0][0], ["tone+9"])                     # 只为改过的那一句再取向量

    def test_embedding_failure_does_not_raise(self):
        def broken(texts): raise RuntimeError("quota")
        ax = sa.build(self.sem, self.paths, self.vecs, self.data, broken, cache_root=None, model="fake", config=str(self.cfg), log=lambda m: None)
        self.assertEqual(ax["status"], "unavailable")
        self.assertFalse(sa.available({"axes": ax}))
        self.assertEqual(sa.describe({"axes": ax})["axes"], [])

    def test_series_subtracts_source_baseline_and_needs_history(self):
        sem = {**self.sem, "axes": self.build()}
        sell_pos = [i for i in range(60) if i % 2 == 0 and i % 3 == 0]
        sell_neg = [i for i in range(60) if i % 2 == 0 and i % 3 == 1]
        periods = [("2024Q1", sell_neg[:5]), ("2024Q2", sell_neg[5:10]), ("2024Q3", sell_pos[:3]), ("2024Q4", sell_neg[:5] + sell_pos[:1]),
                   ("2025Q1", sell_pos[:6])]
        s = sa.series(sem, "tone", periods)
        rows = {r["period"]: r for r in s["rows"]}
        self.assertLess(rows["2024Q1"]["value"], 0)
        self.assertIsNone(rows["2024Q3"]["value"])                              # 少于 5 篇不给均值
        self.assertIsNone(rows["2024Q4"]["z_history"])                          # 此前有效期不足 3 个
        self.assertGreater(rows["2025Q1"]["value"], 0)
        self.assertGreater(rows["2025Q1"]["z_history"], 2)
        self.assertLessEqual(rows["2025Q1"]["lo"], rows["2025Q1"]["value"])
        self.assertEqual(s["pos_label"], "乐观")

    def test_vault_file_wins_and_broken_vault_file_falls_back(self):
        vault = Path(self.dir.name) / "vault"
        (vault / "MetaLayer" / "scripts").mkdir(parents=True)
        target = vault / "MetaLayer" / "scripts" / "semantic_axes.yaml"
        target.write_text(CONFIG, encoding="utf-8")
        with patch.dict(os.environ, {"METALAYER_VAULT": str(vault)}):
            cfg, source, error = sa.resolve_config(None, log=lambda m: None)
            self.assertEqual((source, error, [a["id"] for a in cfg["axes"]]), ("vault", None, ["tone", "supply"]))
            target.write_text("axes:\n  - id: bad id!\n    pos: [x]\n", encoding="utf-8")
            cfg, source, error = sa.resolve_config(None, log=lambda m: None)
            self.assertEqual(source, "bundled")
            self.assertIn("axis id", error)
            self.assertEqual([a["id"] for a in cfg["axes"]], ["tone", "supply_demand", "certainty"])

    def test_bundled_anchor_file_and_limits(self):
        cfg = sa.load_config()
        self.assertEqual([a["id"] for a in cfg["axes"]], ["tone", "supply_demand", "certainty"])
        self.assertTrue(all(len(a["pos"]) == 3 and len(a["neg"]) == 3 for a in cfg["axes"]))
        with self.assertRaises(ValueError): sa.validate_axis({"id": "x", "pos": []})
        with self.assertRaises(ValueError): sa.validate_axis({"id": "x", "pos": [f"句子 {i}" for i in range(25)]})
        with self.assertRaises(ValueError): sa.validate_axis({"id": "x", "pos": ["a" * 301]})
        single = sa.validate_axis({"pos": "第一句\n第二句\n\n"}, require_id=False)
        self.assertEqual((single["id"], single["pos"], single["neg"], single["neg_label"]), ("custom", ["第一句", "第二句"], [], "无"))
        d, cos = sa.direction(fake_embed(["tone+1"]))
        self.assertIsNone(cos)
        self.assertAlmostEqual(float(np.linalg.norm(d)), 1.0, places=5)


class DriftSignals(unittest.TestCase):
    def setUp(self):
        rng = np.random.default_rng(11)
        self.vec = {}
        def batch(prefix, n, center):
            out = []
            for i in range(n):
                v = rng.normal(0, 0.15, DIM).astype(np.float32) + np.asarray(center, np.float32)
                self.vec[f"{prefix}-{i}.md"] = v / np.linalg.norm(v); out.append(f"{prefix}-{i}.md")
            return out
        a, b = [1, 0, 0, 0, 0, 0, 0, 0], [0, 1, 0, 0, 0, 0, 0, 0]
        self.periods = [("2025Q1", batch("q1", 30, a)), ("2025Q2", batch("q2", 30, a)), ("2025Q3", batch("q3", 30, b)), ("2025Q4", batch("q4", 8, b))]

    def lookup(self, paths):
        hit = [i for i, p in enumerate(paths) if p in self.vec]
        return hit, np.asarray([self.vec[paths[i]] for i in hit], np.float32)

    def test_real_shift_is_flagged_and_stable_period_is_not(self):
        rows = {r["period"]: r for r in sa.drift_series(self.periods, self.lookup)}
        self.assertIsNone(rows["2025Q1"]["drift"])
        self.assertFalse(rows["2025Q2"]["significant"])
        self.assertTrue(rows["2025Q3"]["significant"])
        self.assertGreater(rows["2025Q3"]["ratio"], 5)
        self.assertGreater(rows["2025Q3"]["novel_share"], 0.9)
        self.assertLess(rows["2025Q2"]["novel_share"], 0.2)
        self.assertEqual(len(rows["2025Q3"]["movers"]), 3)
        self.assertIsNone(rows["2025Q4"]["dispersion"])                        # 少于 20 篇不给
        again = {r["period"]: r for r in sa.drift_series(self.periods, self.lookup)}
        self.assertEqual(rows["2025Q3"]["noise_p95"], again["2025Q3"]["noise_p95"])   # 固定随机种子，结果可复现


if __name__ == "__main__":
    unittest.main()
