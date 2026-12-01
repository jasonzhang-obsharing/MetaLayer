"""rank 工具的 MCP 接线：工具定义与参数、范围前缀的去除、日与周分桶读索引里到日的材料日期、自定义轴缺向量时的报错、文字与 JSON 两种输出。
用 test_axis_rank 的内存快照，不读磁盘、不联网、不监听端口。"""
import os
import re
import sqlite3
import sys
import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "scripts"))
from mcp_http import McpTools
from test_axis_rank import fixture
from store import SerialConnection


class McpRankTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        import relations
        cls.saved = relations.MIN_LEAF_CONCEPTS; relations.MIN_LEAF_CONCEPTS = 2; relations._cache.clear()

    @classmethod
    def tearDownClass(cls):
        import relations
        relations.MIN_LEAF_CONCEPTS = cls.saved; relations._cache.clear()

    def setUp(self):
        self.data = fixture()
        cx = sqlite3.connect(":memory:", check_same_thread=False)
        cx.execute("CREATE TABLE notes(id INTEGER PRIMARY KEY, path TEXT, title TEXT, mtime REAL, doc_date TEXT, doc_date_src TEXT)")
        cx.executemany("INSERT INTO notes(path,title,mtime,doc_date,doc_date_src) VALUES (?,?,?,?,?)", [
            ("Journal/2026/weekly summary.md", "weekly summary", 0.0, "2026-09-20", "frontmatter"),
            ("Journal/2026/2026-09-03.md", "2026-09-03", 0.0, "2026-09-03", "filename"),
            ("Collection/Topics/AI/AI piece - 20250110.md", "x", 0.0, "2025-01-31", "mtime")])
        self.cx = SerialConnection(cx)
        self.ctx = {"cfg": {"folder_name": "Vault", "vault_path": "/vault", "embedding": {"model": "fake"}},
                    "retriever": SimpleNamespace(search=Mock(), note_text=Mock(return_value="x"), related=Mock(return_value=[])),
                    "store": SimpleNamespace(cx=self.cx), "indexer": None, "status_fn": lambda: {}, "axis": None}
        self.mcp = McpTools(self.ctx)
        self.load = patch("brief.load", return_value=self.data); self.load.start()

    def tearDown(self):
        self.load.stop()
        self.cx.close()

    def test_tool_is_listed_with_its_parameters(self):
        from mcp_http import TOOLS
        tool = next(t for t in TOOLS if t["name"] == "rank")
        props = tool["inputSchema"]["properties"]
        for key in ("kind", "axis", "custom_axis", "period", "window", "since", "until", "sort", "limit", "min_n", "within", "depth", "exclude_sources", "format"):
            self.assertIn(key, props)
        self.assertEqual(props["kind"]["enum"], ["concept", "cluster", "semantic", "lens", "folder", "note", "day", "week", "month"])
        self.assertEqual(props["sort"]["enum"], ["value", "bound", "change", "z"])
        self.assertIsNone(re.search(r"v\d\b|\d+\.\d+\.\d+|新增|升级后|旧版", tool["description"]))

    def test_concept_ranking_text_and_json(self):
        text = self.mcp.call("rank", {"kind": "concept", "min_n": 3, "limit": 2})
        self.assertIn("### 排行 · 概念 · 确定性—不确定性", text); self.assertIn("最偏「确定性高」", text); self.assertIn("下一步", text)
        r = self.mcp.call("rank", {"kind": "concept", "min_n": 3, "limit": 2, "format": "json"})
        self.assertEqual(r["kind"], "concept"); self.assertEqual(r["axis"], "certainty")
        self.assertRegex(r["period"], r"^20\d{2}Q[1-4]$"); self.assertEqual(len(r["highest"]), 2); self.assertEqual(len(r["lowest"]), 2)
        self.assertEqual(r["highest"][0]["rank"], 1); self.assertTrue(all(x["value"] is not None for x in r["highest"] + r["lowest"]))
        r = self.mcp.call("rank", {"kind": "concept", "period": "all", "min_n": 3, "format": "json", "sort": "bound"})
        self.assertEqual(r["period"], "all"); self.assertEqual(r["sort"], "bound")

    def test_within_strips_vault_prefix_and_accepts_cluster_refs(self):
        r = self.mcp.call("rank", {"kind": "concept", "within": ["Vault/Journal"], "min_n": 3, "format": "json"})
        self.assertEqual(r["within"], ["目录 Journal（18 篇）"])
        r = self.mcp.call("rank", {"kind": "concept", "within": ["Journal", "a" * 64 + ":r1"], "min_n": 3, "format": "json"})
        self.assertEqual(len(r["within"]), 2); self.assertTrue(r["within"][1].startswith("簇 "))
        with self.assertRaises(ValueError): self.mcp.call("rank", {"kind": "concept", "within": ["Vault/Nowhere"]})

    def test_day_buckets_use_index_dates_and_ignore_mtime(self):
        r = self.mcp.call("rank", {"kind": "day", "within": ["Journal"], "format": "json"})
        self.assertEqual(r["objects"], 18)                                             # 文件名 17 天 + frontmatter 给的 9 月 20 日；mtime 那行不算
        labels = {x["label"] for x in r["highest"] + r["lowest"]}
        self.assertIn("2026-09-20", labels)
        text = self.mcp.call("rank", {"kind": "week", "within": ["Journal"], "min_n": 2})
        self.assertIn("| 名次 | 周 |", text); self.assertIn("2026-W38", text)
        self.ctx["store"] = SimpleNamespace(cx=None)
        r = self.mcp.call("rank", {"kind": "day", "within": ["Journal"], "format": "json"})
        self.assertEqual(r["objects"], 17)                                             # 索引不可用时退回文件名

    def test_month_buckets_and_sources(self):
        r = self.mcp.call("rank", {"kind": "month", "within": ["Journal"], "format": "json"})
        self.assertEqual([x["label"] for x in r["highest"]], ["2026-10", "2026-09"])
        r = self.mcp.call("rank", {"kind": "concept", "min_n": 3, "exclude_sources": ["日记"], "format": "json"})
        self.assertEqual(r["exclude_sources"], ["日记"])

    def test_custom_axis_requires_note_vectors_and_bad_args_are_rejected(self):
        with self.assertRaises(ValueError) as cm:
            self.mcp.call("rank", {"kind": "concept", "custom_axis": {"name": "x", "pos": ["a"]}})
        self.assertIn("axis_unavailable", str(cm.exception))
        with self.assertRaises(ValueError): self.mcp.call("rank", {"kind": "concept", "bogus": 1})
        with self.assertRaises(ValueError): self.mcp.call("rank", {"kind": "concept", "format": "xml"})
        with self.assertRaises(ValueError): self.mcp.call("rank", {"kind": "day", "period": "2026Q3"})
        with self.assertRaises(ValueError): self.mcp.call("rank", {"kind": "concept", "sort": "random"})


if __name__ == "__main__":
    unittest.main()
