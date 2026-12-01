"""存储的 sqlite 连接被几个线程同时使用时，结果必须与逐个使用时相同。不联网，不监听端口。"""
import hashlib
import os
import random
import sqlite3
import tempfile
import threading
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import numpy as np
from retrieval import Retriever
from store import Rows, SerialConnection, Store

DIM = 16
TOPICS = ["orders", "pricing", "capacity", "lawsuit", "margin", "hiring", "buyback", "tariff"]


def topic_vector(text):
    """一段文字的向量：提到哪个话题，那个话题的分量就大；再加一点由文字决定的小扰动，让每段的分数各不相同。"""
    v = np.zeros(DIM, np.float32)
    low = text.lower()
    for i, t in enumerate(TOPICS):
        v[i] = 3.0 * low.count(t)
    seed = int.from_bytes(hashlib.blake2b(text.encode("utf-8"), digest_size=4).digest(), "big")
    v[len(TOPICS):] = np.random.default_rng(seed).random(DIM - len(TOPICS)).astype(np.float32)
    return v


def run_threads(n, work):
    """n 个线程同时跑 work(k)，返回各线程抛出的异常。"""
    errors, start = [], threading.Barrier(n)

    def body(k):
        try:
            start.wait(timeout=30)
            work(k)
        except Exception as exc:
            errors.append(f"{type(exc).__name__}: {exc}")
    threads = [threading.Thread(target=body, args=(k,)) for k in range(n)]
    for t in threads: t.start()
    for t in threads: t.join(timeout=300)
    return errors


class RowsTests(unittest.TestCase):
    def test_rows_read_like_a_cursor(self):
        r = Rows([(1,), (2,), (3,), (4,)], description=(("n",),), lastrowid=9, rowcount=-1)
        self.assertEqual(r.fetchone(), (1,))
        self.assertEqual(r.fetchmany(2), [(2,), (3,)])
        self.assertEqual(list(r), [(4,)])
        self.assertIsNone(r.fetchone())
        self.assertEqual(r.fetchall(), [])
        self.assertEqual((r.lastrowid, r.rowcount), (9, -1))

    def test_iteration_and_fetchall_give_every_row(self):
        self.assertEqual([a for a, in Rows([(1,), (2,)])], [1, 2])
        self.assertEqual(Rows([(1,), (2,)]).fetchall(), [(1,), (2,)])
        self.assertEqual(dict(Rows([(1, "a"), (2, "b")])), {1: "a", 2: "b"})


class SerialConnectionTests(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory(dir=os.environ.get("METALAYER_TEST_TMP") or None)
        self.cx = SerialConnection(sqlite3.connect(os.path.join(self.dir.name, "t.sqlite"), check_same_thread=False))
        self.cx.execute("PRAGMA journal_mode=WAL")
        self.cx.executescript("CREATE TABLE item(id INTEGER PRIMARY KEY, grp INT, a TEXT, b TEXT, c TEXT, d TEXT);")
        self.cx.executemany("INSERT INTO item(id, grp, a, b, c, d) VALUES(?,?,?,?,?,?)",
                            [(i, i % 50, f"a{i}", f"b{i}", f"c{i}", f"d{i}") for i in range(1, 3001)])
        self.cx.commit()

    def tearDown(self):
        self.cx.close()
        self.dir.cleanup()

    def test_statement_results_and_counters(self):
        self.assertEqual(self.cx.execute("PRAGMA journal_mode").fetchone()[0], "wal")
        cur = self.cx.execute("INSERT INTO item(grp, a) VALUES(?, ?)", (7, "new"))
        self.assertEqual(cur.lastrowid, 3001)
        self.assertEqual(cur.rowcount, 1)
        self.assertEqual(cur.fetchall(), [])
        self.assertTrue(self.cx.in_transaction)
        self.cx.rollback()
        self.assertFalse(self.cx.in_transaction)
        self.assertEqual(self.cx.execute("SELECT COUNT(*) FROM item").fetchone()[0], 3000)
        self.assertEqual(self.cx.executemany("UPDATE item SET d=? WHERE id=?", [("x", 1), ("y", 2)]).rowcount, 2)
        self.cx.commit()

    def test_rows_stay_readable_after_the_connection_moves_on(self):
        rows = self.cx.execute("SELECT id FROM item ORDER BY id")
        self.cx.execute("DELETE FROM item WHERE id > 10")
        self.cx.commit()
        self.assertEqual(len(rows.fetchall()), 3000)
        self.assertEqual(self.cx.execute("SELECT COUNT(*) FROM item").fetchone()[0], 10)

    def test_with_block_commits_or_rolls_back(self):
        with self.cx:
            self.cx.execute("DELETE FROM item WHERE id = 1")
        self.assertFalse(self.cx.in_transaction)
        with self.assertRaises(ZeroDivisionError):
            with self.cx:
                self.cx.execute("DELETE FROM item WHERE id = 2")
                1 / 0
        self.assertEqual([r[0] for r in self.cx.execute("SELECT id FROM item WHERE id <= 3")], [2, 3])

    def test_cursor_is_refused(self):
        with self.assertRaises(RuntimeError):
            self.cx.cursor()

    def test_same_statement_from_many_threads(self):
        """八个线程同时执行同一句 SQL、各带各的参数：每个线程都要拿到自己那一组的全部行。"""
        wrong = []

        def work(k):
            rnd = random.Random(k)
            for _ in range(250):
                g = rnd.randrange(50)
                rows = self.cx.execute("SELECT id, grp, a, b, c FROM item WHERE grp=? ORDER BY id", (g,)).fetchall()
                if len(rows) != 60 or any(r[1] != g or r[2] != f"a{r[0]}" or r[4] != f"c{r[0]}" for r in rows):
                    wrong.append((g, len(rows)))
                one = self.cx.execute("SELECT id, grp, a, b, c FROM item WHERE id=?", (g + 1,)).fetchone()
                if one != (g + 1, (g + 1) % 50, f"a{g + 1}", f"b{g + 1}", f"c{g + 1}"):
                    wrong.append((g, one))
        self.assertEqual(run_threads(8, work), [])
        self.assertEqual(wrong, [])

    def test_readers_while_a_writer_commits(self):
        lock, wrong = threading.RLock(), []

        def work(k):
            if k == 0:
                for i in range(200):
                    with lock:
                        self.cx.execute("INSERT INTO item(grp, a, b, c, d) VALUES(?,?,?,?,?)", (99, "w", "w", "w", str(i)))
                        self.cx.execute("UPDATE item SET d=? WHERE id=?", (str(i), 1))
                        self.cx.commit()
                return
            for _ in range(200):
                rows = self.cx.execute("SELECT id, grp, a, b, c FROM item WHERE grp=? ORDER BY id", (k,)).fetchall()
                if len(rows) != 60 or any(r[1] != k for r in rows):
                    wrong.append((k, len(rows)))
        self.assertEqual(run_threads(6, work), [])
        self.assertEqual(wrong, [])
        self.assertEqual(self.cx.execute("SELECT COUNT(*) FROM item WHERE grp=99").fetchone()[0], 200)


class StoreConnectionTests(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory(dir=os.environ.get("METALAYER_TEST_TMP") or None)

    def tearDown(self):
        self.dir.cleanup()

    def test_numpy_store_queues_its_connection(self):
        st = Store(os.path.join(self.dir.name, "data"), DIM)
        self.assertIsInstance(st.cx, SerialConnection)
        st.cx.close()

    def test_qdrant_store_queues_its_connection(self):
        import store_qdrant

        class FakeQdrant:
            def __init__(self, **kw): pass
            def collection_exists(self, name): return True
        with patch.object(store_qdrant, "QdrantClient", FakeQdrant):
            st = store_qdrant.Store(os.path.join(self.dir.name, "data"), DIM, qdrant_url="http://127.0.0.1:1")
        self.assertIsInstance(st.cx, SerialConnection)
        self.assertEqual(st.stats()["notes"], 0)
        st.cx.close()


class ParallelSearchTests(unittest.TestCase):
    """真实的 Store 与 Retriever，笔记放在临时目录；取查询向量用假的应答。"""
    QUESTIONS = ["How are customer orders changing?", "What happened to pricing and margin?", "Which lawsuit matters most?",
                 "Is capacity expanding?", "hiring plans and buyback", "tariff exposure and pricing", "客户订单 orders 有什么变化？",
                 "产能 capacity 扩张与关税 tariff 的影响", "margin outlook", "buyback and capital return", "lawsuit and tariff risk", "orders capacity margin"]

    def setUp(self):
        self.dir = tempfile.TemporaryDirectory(dir=os.environ.get("METALAYER_TEST_TMP") or None)
        root = Path(self.dir.name)
        self.vault = root / "vault"
        self.st = Store(str(root / "data"), DIM)
        rnd = random.Random(7)
        for n in range(60):
            parts = []
            for c in range(4):
                topics = rnd.sample(TOPICS, 2)
                parts.append(f"## Section {c} of note {n}\n\n" + " ".join(f"{t} detail {n}-{c}-{j}." for j in range(12) for t in topics))
            self.write(f"Core/{n % 6}/note {n}.md", parts)
        for n in range(20):
            self.write(f"Noise/note {n}.md", [f"## Noise {n}\n\nunrelated filler text number {n} " * 8])
        self.st.flush()
        ix = SimpleNamespace(embed_query=topic_vector, rerank=None)
        cfg = {"vault_path": str(self.vault), "folder_name": "Vault",
               "search": {"keyword_backend": "none", "section_expand": True, "max_section_chars": 3000, "rerank": {"top_n": 10}},
               "index": {"exclude": []}, "embedding": {"model": "fake"}}
        self.rt = Retriever(cfg, self.st, ix, log=lambda *a: None)

    def tearDown(self):
        self.rt.pool.shutdown(wait=True)
        self.st.cx.close()
        self.dir.cleanup()

    def write(self, rel, parts, stamp=100.0):
        text = "\n\n".join(parts)
        path = self.vault / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
        spans, at = [], 0
        for p in parts:
            spans.append((at, at + len(p), None)); at += len(p) + 2
        vecs = np.asarray([topic_vector(p) for p in parts], np.float32)
        return self.st.upsert_note(rel, Path(rel).stem, stamp, len(text), text, 1, "test", spans, vecs, doc_date="2026-01-15", doc_date_src="filename")

    def answer(self, q):
        r = self.rt.search(q, limit=8, per_note=2, path_prefix="Vault/Core", granularity="section", max_chars=100000)
        return [(x["path"], x["chunk_id"], x["chunk_text"], tuple(x["covered_chunk_ids"])) for x in r["results"]]

    def test_parallel_searches_equal_sequential_ones(self):
        expected = {q: self.answer(q) for q in self.QUESTIONS}
        self.assertTrue(all(len(v) == 8 for v in expected.values()))
        self.assertGreater(len({tuple(a[1] for a in v) for v in expected.values()}), 6)      # 各问句的结果确实不同
        wrong = []

        def work(k):
            rnd = random.Random(k)
            for _ in range(6):
                for q in rnd.sample(self.QUESTIONS, len(self.QUESTIONS)):
                    if self.answer(q) != expected[q]:
                        wrong.append(q)
        self.assertEqual(run_threads(8, work), [])
        self.assertEqual(wrong, [])

    def test_searches_while_notes_are_being_indexed(self):
        """另一个线程不停地重写范围之外的笔记：范围之内的搜索结果不变，也不报错。"""
        expected = {q: self.answer(q) for q in self.QUESTIONS}
        wrong, done = [], threading.Event()

        def work(k):
            if k == 0:
                n = 0
                while not done.is_set() and n < 400:
                    self.write(f"Noise/note {n % 20}.md", [f"## Noise {n}\n\nrewritten filler {n} " * 8], stamp=200.0 + n)
                    if n % 5 == 0: self.st.flush()
                    n += 1
                return
            try:
                rnd = random.Random(k)
                for _ in range(4):
                    for q in rnd.sample(self.QUESTIONS, len(self.QUESTIONS)):
                        if self.answer(q) != expected[q]:
                            wrong.append(q)
            finally:
                if k == 1: done.set()
        self.assertEqual(run_threads(6, work), [])
        self.assertEqual(wrong, [])
        self.st.flush()
        self.assertEqual(self.st.cx.execute("SELECT COUNT(*) FROM notes").fetchone()[0], 80)


if __name__ == "__main__":
    unittest.main()
