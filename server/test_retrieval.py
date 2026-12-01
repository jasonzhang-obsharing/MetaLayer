"""Search correctness tests using in-memory metadata/vectors and fake cloud APIs."""
import sqlite3
import threading
import unittest
from types import SimpleNamespace
from unittest.mock import Mock

import numpy as np
from retrieval import Retriever
from store import Store


class RetrievalTests(unittest.TestCase):
    def setUp(self):
        self.st = Store.__new__(Store)
        self.st.cx = sqlite3.connect(":memory:", check_same_thread=False)
        self.st.lock = threading.RLock()
        self.st.dim = 8
        self.st.i8 = np.zeros((0, 8), dtype=np.int8)
        self.st.bin = np.zeros((0, 1), dtype=np.uint8)
        self.st.alive = np.zeros(0, dtype=bool)
        self.st.dirty = False
        self.st._schema()
        self.texts = {}
        self.ix = SimpleNamespace(embed_query=Mock(return_value=np.ones(8)), rerank=Mock())
        cfg = {"vault_path": "/nonexistent-vault", "folder_name": "Vault",
               "search": {"keyword_backend": "none", "section_expand": False, "rerank": {"top_n": 10}},
               "index": {"exclude": []}, "embedding": {"model": "fake"}}
        self.rt = Retriever(cfg, self.st, self.ix, log=lambda *a: None)
        self.rt.note_text = Mock(side_effect=lambda path: self.texts.get(path))
        self.rt.keyword_notes = Mock(return_value={})

    def tearDown(self):
        self.rt.pool.shutdown(wait=True)
        self.st.cx.close()

    def add(self, path, chunks, mtime=100):
        text = "\n\n".join(chunks)
        start, spans = 0, []
        for chunk in chunks:
            spans.append((start, start + len(chunk), None))
            start += len(chunk) + 2
        nid = self.st.upsert_note(path, path.rsplit("/", 1)[-1], mtime, len(text), text, 1, "test", spans,
                                  np.ones((len(chunks), 8)))
        self.texts[path] = text
        return nid, [r[0] for r in self.st.note_chunks(nid)]

    def paths(self, result): return {r["path"] for r in result["results"]}

    def test_keyword_and_vector_share_time_bounds_including_epoch_zero(self):
        self.add("A/old.md", ["alpha old evidence"], -1)
        self.add("A/zero.md", ["alpha zero evidence"], 0)
        self.add("A/end.md", ["alpha upper evidence"], 1)
        self.rt.keyword_notes.return_value = ({p: 1 for p in self.texts}, ["alpha"], {p: True for p in self.texts})
        self.assertEqual(self.paths(self.rt.search("alpha", mtime_after=0, mtime_before=1)), {"Vault/A/zero.md"})
        self.assertEqual(self.paths(self.rt.search("alpha", mtime_before=0)), {"Vault/A/old.md"})
        self.assertEqual(self.rt.search("alpha", mtime_after=999999)["results"], [])

    def test_literal_prefix_and_exact_exclusions(self):
        self.add("A_B/yes.md", ["alpha target evidence"])
        self.add("AXB/no.md", ["alpha wrong evidence"])
        self.add("A_B/exclude.md", ["alpha excluded evidence"])
        result = self.rt.search("alpha", path_prefix="Vault/A_B", exclude_paths=["Vault/A_B/exclude.md"])
        self.assertEqual(self.paths(result), {"Vault/A_B/yes.md"})
        with self.assertRaises(ValueError): self.rt.search("alpha", path_prefix="../outside")

    def test_store_direct_prefix_is_literal(self):
        nid, _ = self.add("A_B/yes.md", ["alpha evidence"])
        self.add("AXB/no.md", ["beta evidence"])
        hits = self.st.search(np.ones(8), path_prefix="A_B")
        self.assertEqual({h[1] for h in hits}, {nid})

    def test_store_direct_zero_lower_and_exclusive_upper(self):
        old, _ = self.add("old.md", ["old"], -1)
        zero, _ = self.add("zero.md", ["zero"], 0)
        self.add("one.md", ["one"], 1)
        self.assertEqual({h[1] for h in self.st.search(np.ones(8), mtime_after=0, mtime_before=1)}, {zero})
        self.assertEqual({h[1] for h in self.st.search(np.ones(8), mtime_before=0)}, {old})

    def test_qdrant_filter_uses_zero_bounds_and_exact_directory(self):
        from store_qdrant import Store as QdrantStore
        st = QdrantStore.__new__(QdrantStore)
        result = st._filter(path_prefix="A_B", mtime_after=0, mtime_before=1,
                            allowed_note_ids={7}, exclude_chunk_ids={9}).model_dump(exclude_none=True)
        fields = result["must"]
        self.assertTrue(any(x.get("key") == "dirs" and x["match"]["value"] == "A_B" for x in fields))
        self.assertTrue(any(x.get("key") == "mtime" and x.get("range", {}).get("gte") == 0 for x in fields))
        self.assertTrue(any(x.get("key") == "mtime" and x.get("range", {}).get("lt") == 1 for x in fields))
        self.assertEqual(result["must_not"], [{"has_id": [9]}])

    def test_qdrant_empty_allowlist_never_calls_backend(self):
        from store_qdrant import Store as QdrantStore
        st = QdrantStore.__new__(QdrantStore)
        st.q = Mock()
        self.assertEqual(st.search(np.ones(8), allowed_note_ids=set()), [])
        st.q.query_points.assert_not_called()

    def test_variants_add_new_evidence_and_deduplicate_identical_questions(self):
        n1, c1 = self.add("alpha.md", ["alpha evidence"])
        n2, c2 = self.add("beta.md", ["beta evidence"])
        self.ix.embed_query.side_effect = lambda query: query
        self.st.search = Mock(side_effect=lambda q, **kw: [(c1[0], n1, 0, .9)] if q == "alpha" else [(c2[0], n2, 0, .9)])
        result = self.rt.search("alpha", variants=["beta", "alpha"], hybrid=False)
        self.assertEqual(result["query_count"], 2)
        self.assertEqual(self.paths(result), {"Vault/alpha.md", "Vault/beta.md"})
        self.assertEqual(next(x for x in result["results"] if x["path"] == "Vault/beta.md")["matched_queries"], [1])

    def test_seen_chunk_ids_allow_other_evidence_from_same_note(self):
        self.add("alpha.md", ["alpha first proof", "alpha second evidence"])
        first = self.rt.search("alpha", limit=1, hybrid=False)
        seen = [first["results"][0]["chunk_id"]]
        second = self.rt.search("alpha", limit=1, hybrid=False, seen_chunk_ids=seen)
        self.assertEqual(len(second["results"]), 1)
        self.assertNotEqual(second["results"][0]["chunk_id"], seen[0])
        third = self.rt.search("alpha", limit=1, hybrid=False, seen_chunk_ids=seen + [second["results"][0]["chunk_id"]])
        self.assertEqual(third["results"], [])

    def test_keyword_selects_body_evidence_over_title_occurrence(self):
        self.add("alpha.md", ["# alpha beta\n\nIntroduction without evidence.", "alpha beta production evidence has 42 installed tools."])
        self.st.search = Mock(return_value=[])
        self.rt.keyword_notes.return_value = ({"alpha.md": 10}, ["alpha", "beta"], {"alpha.md": True})
        result = self.rt.search("alpha beta", limit=1, granularity="chunk")
        self.assertEqual(result["results"][0]["chunk_index"], 1)
        self.assertIn("42 installed", result["results"][0]["chunk_text"])

    def test_rerank_failure_is_reported_without_false_success_label(self):
        self.add("alpha.md", ["alpha evidence"])
        self.ix.rerank.side_effect = RuntimeError("test outage")
        result = self.rt.search("alpha", rerank=True)
        self.assertFalse(result["rerank_applied"])
        self.assertEqual(result["errors"][0]["stage"], "rerank")
        self.assertNotIn("rerank", result["results"][0]["how"])
        self.assertFalse(result["results"][0]["rerank_applied"])

    def test_empty_rerank_response_falls_back_instead_of_erasing_results(self):
        self.add("alpha.md", ["alpha evidence"])
        self.ix.rerank.return_value = []
        result = self.rt.search("alpha", rerank=True)
        self.assertEqual(len(result["results"]), 1)
        self.assertFalse(result["rerank_applied"])
        self.assertEqual(result["errors"][0]["stage"], "rerank")

    def test_duplicate_rerank_indices_fall_back_without_dropping_other_notes(self):
        self.add("alpha.md", ["alpha evidence"])
        self.add("beta.md", ["beta evidence"])
        self.ix.rerank.return_value = [(0, .9), (0, .8)]
        result = self.rt.search("alpha beta", limit=2, rerank=True)
        self.assertEqual(len(self.paths(result)), 2)
        self.assertFalse(result["rerank_applied"])

    def test_seen_ids_prevent_heavily_overlapping_chunk_return(self):
        nid, ids = self.add("alpha.md", ["alpha " + "A" * 100 + "B" * 100, "unused"])
        # Real auto-chunks may overlap: the second contains most of the first.
        self.st.cx.execute("UPDATE chunks SET start=10, end=206 WHERE id=?", (ids[1],))
        first = self.rt.search("alpha", limit=1, hybrid=False)
        result = self.rt.search("alpha", limit=1, hybrid=False, seen_chunk_ids=[first["results"][0]["chunk_id"]])
        self.assertEqual(result["results"], [])

    def test_section_expansion_deduplicates_identical_visible_sections(self):
        self.add("alpha.md", ["# Evidence\nalpha one proof", "alpha other proof"])
        self.rt.expand = True
        result = self.rt.search("alpha", limit=3, per_note=3, granularity="section")
        self.assertEqual(len(result["results"]), 1)

    def test_graph_candidates_cannot_bypass_scope_time_or_exclusion(self):
        self.add("A/good.md", ["alpha good graph proof"], 100)
        self.add("B/outside.md", ["alpha wrong scope proof"], 100)
        self.add("A/old.md", ["alpha outdated proof"], 0)
        self.add("A/excluded.md", ["alpha excluded proof"], 100)
        self.st.search = Mock(return_value=[])
        self.rt._graph = SimpleNamespace(candidates=Mock(return_value={"status": "ok", "paths": list(self.texts)}))
        result = self.rt.search("alpha", path_prefix="A", mtime_after=10, exclude_paths=["A/excluded.md"], graph=True)
        self.assertEqual(self.paths(result), {"Vault/A/good.md"})

    def test_per_note_limit_preserves_note_diversity(self):
        self.add("alpha.md", ["alpha proof A", "alpha proof B", "alpha proof C"])
        self.add("beta.md", ["alpha beta independent proof"])
        result = self.rt.search("alpha", limit=2, per_note=1)
        self.assertEqual(len(result["results"]), 2)
        self.assertEqual(len(self.paths(result)), 2)
        result = self.rt.search("alpha", limit=4, per_note=2)
        self.assertLessEqual(sum(x["path"] == "Vault/alpha.md" for x in result["results"]), 2)

    def test_output_budget_counts_headers_and_never_exceeds_limit(self):
        self.add("alpha.md", ["alpha " + "A" * 700])
        self.add("beta.md", ["beta " + "B" * 700])
        result = self.rt.search("alpha beta", max_chars=1000, granularity="chunk")
        chars = sum(len(x["chunk_text"]) for x in result["results"])
        self.assertEqual(chars, result["output_chars"])
        self.assertLessEqual(chars, 1000)
        self.assertTrue(result["budget_exhausted"])


if __name__ == "__main__": unittest.main()
