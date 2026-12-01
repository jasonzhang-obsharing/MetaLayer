"""问句向量的缓存：同一句话只取一次，几个线程同时要同一句时也只取一次；搜索结果因此前后一致。不联网，不监听端口。"""
import os
import random
import tempfile
import threading
import time
import unittest
from pathlib import Path
from types import SimpleNamespace

import numpy as np
from indexer import QueryVectors
from retrieval import Retriever
from store import Store
from test_serial_connection import DIM, TOPICS, run_threads, topic_vector


class TwoVariants:
    """模仿 Voyage：同一句话交替返回两种略有不同的向量，每次调用都要花一点时间。"""
    def __init__(self, delay=0.01, fail_first=0):
        self.calls, self.delay, self.fail_first, self.lock = 0, delay, fail_first, threading.Lock()

    def __call__(self, q):
        with self.lock:
            self.calls += 1; n = self.calls
        time.sleep(self.delay)
        if n <= self.fail_first: raise RuntimeError("temporary failure")
        v = topic_vector(q).astype(np.float64)
        v[:len(TOPICS)] += 0.02 * np.cos(np.arange(len(TOPICS)) + len(q)) * (n % 2)        # 第奇数次调用给另一种向量
        return v


class QueryVectorsTests(unittest.TestCase):
    def test_same_sentence_is_fetched_once(self):
        src = TwoVariants(); qv = QueryVectors(src, size=8)
        a, b, c = qv.get("orders and pricing"), qv.get("orders and pricing"), qv.get("orders and pricing")
        self.assertEqual(src.calls, 1)
        self.assertTrue(np.array_equal(a, b) and np.array_equal(b, c))
        self.assertEqual(a.dtype, np.float32)
        self.assertEqual(qv.stats(), {"size": 1, "limit": 8, "hits": 2, "misses": 1})

    def test_without_the_cache_the_vector_changes(self):
        src = TwoVariants(); qv = QueryVectors(src, size=0)
        a, b = qv.get("orders and pricing"), qv.get("orders and pricing")
        self.assertEqual(src.calls, 2)
        self.assertFalse(np.array_equal(a, b))
        self.assertGreater(float(a @ b / (np.linalg.norm(a) * np.linalg.norm(b))), 0.99)
        self.assertEqual(qv.stats()["size"], 0)

    def test_the_vector_cannot_be_changed_by_a_caller(self):
        qv = QueryVectors(TwoVariants(), size=8)
        v = qv.get("margin outlook")
        with self.assertRaises(ValueError):
            v[0] = 1.0

    def test_oldest_entries_leave_first(self):
        src = TwoVariants(delay=0); qv = QueryVectors(src, size=3)
        for q in ("a orders", "b pricing", "c margin"): qv.get(q)
        qv.get("a orders")                                  # 刚用过的留下
        qv.get("d tariff")                                  # 挤掉最久没用的 b
        self.assertEqual(list(qv.rows), ["c margin", "a orders", "d tariff"])
        calls = src.calls
        qv.get("b pricing")
        self.assertEqual(src.calls, calls + 1)

    def test_many_threads_asking_the_same_sentence_fetch_once(self):
        src = TwoVariants(delay=0.2); qv = QueryVectors(src, size=8)
        got = []

        def work(k):
            got.append(qv.get("capacity and tariff"))
        self.assertEqual(run_threads(8, work), [])
        self.assertEqual(src.calls, 1)
        self.assertEqual(len(got), 8)
        self.assertTrue(all(np.array_equal(v, got[0]) for v in got))

    def test_different_sentences_do_not_wait_for_each_other(self):
        src = TwoVariants(delay=0.3); qv = QueryVectors(src, size=8)
        t0 = time.time()
        self.assertEqual(run_threads(6, lambda k: qv.get(f"question {k} about orders")), [])
        self.assertEqual(src.calls, 6)
        self.assertLess(time.time() - t0, 1.2)

    def test_a_failed_fetch_is_not_kept_and_waiters_try_again(self):
        src = TwoVariants(delay=0.1, fail_first=1); qv = QueryVectors(src, size=8)
        errors = run_threads(4, lambda k: qv.get("lawsuit risk"))
        self.assertEqual(len(errors), 1)                    # 只有去取的那个线程看到失败
        self.assertEqual(src.calls, 2)                      # 等它的线程里有一个重新去取，其余拿缓存
        self.assertEqual(qv.stats()["size"], 1)
        self.assertEqual(qv.waiting, {})


class ServerQueueTests(unittest.TestCase):
    def test_waiting_connections_are_not_capped_at_five(self):
        import httpd
        self.assertGreaterEqual(httpd.Server.request_queue_size, 64)
        self.assertTrue(httpd.Server.daemon_threads)


class RepeatableSearchTests(unittest.TestCase):
    """真实的 Store 与 Retriever；取向量的一端交替给两种向量。有缓存时同一个问题的结果不变，没有缓存时会变。"""
    QUESTIONS = ["How are customer orders changing?", "What happened to pricing and margin?", "Which lawsuit matters most?", "Is capacity expanding?",
                 "hiring plans and buyback", "tariff exposure and pricing", "margin outlook", "orders capacity margin"]

    def setUp(self):
        self.dir = tempfile.TemporaryDirectory(dir=os.environ.get("METALAYER_TEST_TMP") or None)
        root = Path(self.dir.name)
        self.vault = root / "vault"
        self.st = Store(str(root / "data"), DIM)
        rnd = random.Random(3)
        for n in range(120):
            parts = []
            for c in range(3):
                topics = rnd.sample(TOPICS, 3)
                parts.append(f"## Section {c} of note {n}\n\n" + " ".join(f"{t} detail {n}-{c}-{j}." for j in range(rnd.randrange(4, 12)) for t in topics))
            text = "\n\n".join(parts)
            path = self.vault / f"Core/{n % 6}/note {n}.md"
            path.parent.mkdir(parents=True, exist_ok=True); path.write_text(text, encoding="utf-8")
            spans, at = [], 0
            for p in parts:
                spans.append((at, at + len(p), None)); at += len(p) + 2
            self.st.upsert_note(f"Core/{n % 6}/note {n}.md", f"note {n}", 100.0, len(text), text, 1, "test", spans,
                                np.asarray([topic_vector(p) for p in parts], np.float32), doc_date="2026-01-15", doc_date_src="filename")
        self.st.flush()
        self.cfg = {"vault_path": str(self.vault), "folder_name": "Vault",
                    "search": {"keyword_backend": "none", "section_expand": True, "max_section_chars": 3000, "rerank": {"top_n": 10}},
                    "index": {"exclude": []}, "embedding": {"model": "fake"}}
        self.made = []

    def tearDown(self):
        for rt in self.made: rt.pool.shutdown(wait=True)
        self.st.cx.close()
        self.dir.cleanup()

    def retriever(self, size):
        qv = QueryVectors(TwoVariants(delay=0), size=size)
        rt = Retriever(self.cfg, self.st, SimpleNamespace(embed_query=qv.get, rerank=None), log=lambda *a: None)
        self.made.append(rt)
        return rt, qv

    @staticmethod
    def answer(rt, q):
        r = rt.search(q, limit=10, granularity="block", max_chars=100000)
        return [(x["path"], x["chunk_id"], x["cosine"]) for x in r["results"]]

    def test_repeated_questions_give_the_same_answer(self):
        rt, qv = self.retriever(64)
        first = {q: self.answer(rt, q) for q in self.QUESTIONS}
        wrong = []

        def work(k):
            rnd = random.Random(k)
            for _ in range(5):
                for q in rnd.sample(self.QUESTIONS, len(self.QUESTIONS)):
                    if self.answer(rt, q) != first[q]: wrong.append(q)
        self.assertEqual(run_threads(8, work), [])
        self.assertEqual(wrong, [])
        self.assertEqual(qv.stats()["misses"], len(self.QUESTIONS))

    def test_without_the_cache_answers_vary(self):
        rt, qv = self.retriever(0)
        seen = {q: {tuple(self.answer(rt, q)) for _ in range(4)} for q in self.QUESTIONS}
        self.assertTrue(any(len(v) > 1 for v in seen.values()))
        self.assertEqual(qv.stats()["misses"], 4 * len(self.QUESTIONS))


if __name__ == "__main__":
    unittest.main()
