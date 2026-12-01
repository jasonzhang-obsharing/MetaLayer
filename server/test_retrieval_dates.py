"""材料日期过滤与路径白名单只收窄候选集，不改排序；按篇近邻排除自身。内存向量库，不触网。"""
import sqlite3
import threading
import unittest
from types import SimpleNamespace
from unittest.mock import Mock

import numpy as np
from retrieval import Retriever
from store import Store


class RetrievalDateTests(unittest.TestCase):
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
        self.rt = Retriever(cfg, self.st, SimpleNamespace(embed_query=Mock(return_value=np.ones(8)), rerank=Mock()), log=lambda *a: None)
        self.rt.note_text = Mock(side_effect=lambda path: self.texts.get(path))
        self.rt.keyword_notes = Mock(return_value={})
        self.add("A/a.md", "2025-06-01", "filename"); self.add("A/b.md", "2025-06-30", "filename")
        self.add("A/c.md", "2025-07-01", "mtime"); self.add("A/old.md")

    def tearDown(self):
        self.rt.pool.shutdown(wait=True); self.st.cx.close()

    def add(self, path, doc_date=None, src=None):
        text = "alpha evidence " + path
        nid = self.st.upsert_note(path, path.rsplit("/", 1)[-1], 100, len(text), text, 1, "t", [(0, len(text), None)], np.ones((1, 8)),
                                  doc_date=doc_date, doc_date_src=src)
        self.texts[path] = text
        return nid

    def paths(self, result): return {r["path"] for r in result["results"]}

    def test_material_date_bounds_are_inclusive_and_skip_missing_dates(self):
        r = self.rt.search("alpha", date_after="2025-06-01", date_before="2025-06-30")
        self.assertEqual(self.paths(r), {"Vault/A/a.md", "Vault/A/b.md"})
        self.assertEqual({x["doc_date"] for x in r["results"]}, {"2025-06-01", "2025-06-30"})
        # c.md 的日期只来自修改时间：设了日期区间就不入选（库内整理会批量改动文件时间）
        self.assertEqual(self.paths(self.rt.search("alpha", date_after="2025-07-01")), set())
        self.assertEqual(self.paths(self.rt.search("alpha", date_after="2025-06-01")), {"Vault/A/a.md", "Vault/A/b.md"})
        self.assertEqual(self.paths(self.rt.search("alpha", date_before="2025-06-01")), {"Vault/A/a.md"})
        self.assertEqual(len(self.paths(self.rt.search("alpha"))), 4)
        self.assertIsNone([x for x in self.rt.search("alpha")["results"] if x["path"].endswith("old.md")][0]["doc_date"])

    def test_invalid_material_dates_are_rejected_before_retrieval(self):
        for kwargs in ({"date_after": "2025-6-1"}, {"date_after": "2025-07-01", "date_before": "2025-06-01"}, {"date_before": 20250601}):
            with self.assertRaises(ValueError): self.rt.search("alpha", **kwargs)

    def test_allowed_paths_restricts_and_accepts_folder_prefix(self):
        r = self.rt.search("alpha", allowed_paths={"Vault/A/a.md", "A/c.md"})
        self.assertEqual(self.paths(r), {"Vault/A/a.md", "Vault/A/c.md"})
        self.assertEqual(self.rt.search("alpha", allowed_paths=set())["results"], [])
        r = self.rt.search("alpha", allowed_paths={"A/a.md"}, date_after="2025-07-01")
        self.assertEqual(r["results"], [])

    def test_note_neighbors_exclude_self(self):
        nid = self.st.note_by_path("A/a.md")["id"]
        nb = self.rt.note_neighbors(nid, 10)
        self.assertEqual(len(nb), 3)
        self.assertNotIn(nid, [n for n, s in nb])
        self.assertIsNone(self.rt.note_neighbors(999, 10))
        means = self.st.note_vectors_means([nid, 999])
        self.assertEqual(set(means), {nid}); self.assertAlmostEqual(float(np.linalg.norm(means[nid])), 1.0, places=5)
        meta = self.st.notes_meta([nid])[nid]
        self.assertEqual((meta["path"], meta["doc_date"], meta["doc_date_src"]), ("A/a.md", "2025-06-01", "filename"))
        self.st.set_doc_date(nid, "2024-01-01", "frontmatter")
        self.assertEqual(self.st.note_meta(nid)["doc_date"], "2024-01-01")


if __name__ == "__main__": unittest.main()
