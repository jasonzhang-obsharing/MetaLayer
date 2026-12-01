"""timeline：时间桶的切法，以及每个被问到的时间段都出现在结果里、只嵌入一次查询、桶内按相关度取证、低于下限的时间段明确标出。内存向量库，不触网。"""
import sqlite3
import threading
import unittest
from types import SimpleNamespace
from unittest.mock import Mock

import numpy as np
from doc_date import parse_material_bounds, period_buckets
from retrieval import Retriever
from store import Store


class PeriodBuckets(unittest.TestCase):
    def test_default_range_ends_today_and_covers_eight_quarters(self):
        b = period_buckets("quarter", today="2026-09-18")
        self.assertEqual(len(b), 8)
        self.assertEqual(b[0], ("2024Q4", "2024-10-01", "2024-12-31"))
        self.assertEqual(b[-1], ("2026Q3", "2026-07-01", "2026-09-18"))
        self.assertEqual(len(period_buckets("month", today="2026-09-18")), 12)
        self.assertEqual([x[0] for x in period_buckets("year", today="2026-09-18")], ["2021", "2022", "2023", "2024", "2025", "2026"])

    def test_bounds_clip_first_and_last_bucket_and_stay_contiguous(self):
        lo, hi = parse_material_bounds("2025-02", "2025-08-15")
        b = period_buckets("quarter", lo, hi)
        self.assertEqual(b, [("2025Q1", "2025-02-01", "2025-03-31"), ("2025Q2", "2025-04-01", "2025-06-30"), ("2025Q3", "2025-07-01", "2025-08-15")])
        m = period_buckets("month", "2024-12-15", "2025-02-10")
        self.assertEqual(m, [("2024-12", "2024-12-15", "2024-12-31"), ("2025-01", "2025-01-01", "2025-01-31"), ("2025-02", "2025-02-01", "2025-02-10")])
        self.assertEqual(period_buckets("month", "2024-02-01", "2024-02-29")[0][2], "2024-02-29")

    def test_too_many_periods_and_bad_window_are_rejected(self):
        with self.assertRaises(ValueError): period_buckets("month", "2020-01-01", "2026-09-18")
        with self.assertRaises(ValueError): period_buckets("week")
        with self.assertRaises(ValueError): period_buckets("quarter", "2026-01-01", "2025-01-01")


class TimelineRetrieval(unittest.TestCase):
    def setUp(self):
        self.st = Store.__new__(Store)
        self.st.cx = sqlite3.connect(":memory:", check_same_thread=False)
        self.st.lock = threading.RLock(); self.st.dim = 8
        self.st.i8 = np.zeros((0, 8), dtype=np.int8); self.st.bin = np.zeros((0, 1), dtype=np.uint8); self.st.alive = np.zeros(0, dtype=bool)
        self.st.dirty = False
        self.st._schema()
        self.texts = {}
        cfg = {"vault_path": "/nonexistent-vault", "folder_name": "Vault",
               "search": {"keyword_backend": "none", "section_expand": False, "rerank": {"top_n": 10}},
               "index": {"exclude": []}, "embedding": {"model": "fake"}}
        self.query = np.array([1, 0, 0, 0, 0, 0, 0, 0], np.float32)
        self.ix = SimpleNamespace(embed_query=Mock(return_value=self.query), rerank=Mock())
        self.rt = Retriever(cfg, self.st, self.ix, log=lambda *a: None)
        self.rt.note_text = Mock(side_effect=lambda path: self.texts.get(path))
        # 相关度由向量第一维决定：on = 很相关，mid = 一般，off = 无关
        self.add("Co/Earnings/1Q25/Co 1Q25 Review.md", "2025-04-20", 0.95)
        self.add("Co/Earnings/1Q25/Co 1Q25 Call.md", "2025-04-21", 0.90)
        self.add("Co/Updates/2025/202505/2025-05-02.md", "2025-05-02", 0.88)
        self.add("Co/Updates/2025/202505/2025-05-09.md", "2025-05-09", 0.87)
        self.add("Co/Updates/2025/202506/2025-06-03.md", "2025-06-03", 0.86)
        self.add("Archive/2025Q3 unrelated.md", "2025-08-01", 0.10)
        self.add("Co/Earnings/4Q25/Co 4Q25 Review.md", "2026-01-25", 0.93)
        self.add("Co/no-date.md", None, 0.99)
        self.add("Co/Reorganized/moved.md", "2025-05-15", 0.99, src="mtime")     # 日期只来自修改时间：不进任何时间段

    def tearDown(self):
        self.rt.pool.shutdown(wait=True); self.st.cx.close()

    def add(self, path, doc_date, relevance, src=None):
        text = ("evidence about " + path + " ") * 30
        v = np.zeros((1, 8), np.float32); v[0, 0] = relevance; v[0, 1] = (1 - relevance ** 2) ** 0.5
        self.st.upsert_note(path, path.rsplit("/", 1)[-1][:-3], 100, len(text), text, 1, "t", [(0, len(text), None)], v,
                            doc_date=doc_date, doc_date_src=src or ("filename" if doc_date else None))
        self.texts[path] = text

    def test_every_period_is_reported_and_query_is_embedded_once(self):
        buckets = period_buckets("quarter", "2025-01-01", "2026-03-31")
        r = self.rt.timeline("what changed?", buckets, per_bucket=3)
        self.assertEqual([p["period"] for p in r["periods"]], ["2025Q1", "2025Q2", "2025Q3", "2025Q4", "2026Q1"])
        self.assertEqual(self.ix.embed_query.call_count, 1)
        by = {p["period"]: p for p in r["periods"]}
        self.assertEqual(by["2025Q1"]["items"], [])
        self.assertIn("没有已索引", by["2025Q1"]["note"])
        self.assertEqual([x["title"] for x in by["2025Q2"]["items"]][:2], ["Co 1Q25 Review", "Co 1Q25 Call"])
        self.assertEqual(by["2025Q3"]["items"], [])                      # 有笔记但相关度低于下限
        self.assertIn("没有足够相关", by["2025Q3"]["note"])
        self.assertEqual(by["2025Q3"]["closest"]["path"], "Vault/Archive/2025Q3 unrelated.md")
        self.assertEqual([x["title"] for x in by["2026Q1"]["items"]], ["Co 4Q25 Review"])
        self.assertTrue(all(x["period"] == p["period"] for p in r["periods"] for x in p["items"]))
        self.assertNotIn("Vault/Co/no-date.md", [x["path"] for p in r["periods"] for x in p["items"]])
        self.assertNotIn("Vault/Co/Reorganized/moved.md", [x["path"] for p in r["periods"] for x in p["items"]])
        self.assertEqual(len(r["covered_chunk_ids"]), sum(len(p["items"]) for p in r["periods"]))

    def test_same_directory_cap_treats_dated_update_folders_as_one(self):
        buckets = period_buckets("quarter", "2025-04-01", "2025-06-30")
        r = self.rt.timeline("what changed?", buckets, per_bucket=5, same_dir_cap=1)
        titles = [x["title"] for x in r["periods"][0]["items"]]
        self.assertEqual(titles, ["Co 1Q25 Review", "2025-05-02"])      # Earnings 目录 1 篇 + Updates 目录 1 篇
        r = self.rt.timeline("what changed?", buckets, per_bucket=5, same_dir_cap=0)
        self.assertEqual(len(r["periods"][0]["items"]), 5)

    def test_seen_chunks_are_skipped_and_scope_filters_apply(self):
        buckets = period_buckets("quarter", "2025-04-01", "2025-06-30")
        first = self.rt.timeline("what changed?", buckets, per_bucket=1)
        seen = first["covered_chunk_ids"]
        again = self.rt.timeline("what changed?", buckets, per_bucket=1, seen_chunk_ids=seen)
        self.assertNotEqual(first["periods"][0]["items"][0]["path"], again["periods"][0]["items"][0]["path"])
        scoped = self.rt.timeline("what changed?", buckets, per_bucket=5, path_prefix="Vault/Co/Updates", same_dir_cap=0)
        self.assertTrue(all("/Updates/" in x["path"] for x in scoped["periods"][0]["items"]))
        only = self.rt.timeline("what changed?", buckets, per_bucket=5, allowed_paths={"Co/Earnings/1Q25/Co 1Q25 Call.md"})
        self.assertEqual([x["title"] for x in only["periods"][0]["items"]], ["Co 1Q25 Call"])

    def test_invalid_arguments(self):
        b = period_buckets("quarter", "2025-04-01", "2025-06-30")
        for kwargs in ({"per_bucket": 0}, {"per_bucket": 9}, {"floor_ratio": 0}, {"granularity": "page"}, {"max_chars": 10}):
            with self.assertRaises(ValueError): self.rt.timeline("q", b, **kwargs)
        with self.assertRaises(ValueError): self.rt.timeline("  ", b)
        with self.assertRaises(ValueError): self.rt.timeline("q", [])


if __name__ == "__main__":
    unittest.main()
