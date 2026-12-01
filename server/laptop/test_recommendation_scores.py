"""Score presentation contract; no live index or model calls."""
import copy
import math
import unittest

from recommend_adapter import raw_cosine_scores


class RawCosineTests(unittest.TestCase):
    def payload(self, scores):
        return {"status": "ok", "count": len(scores), "skipped_files": [],
                "results": [{"path": f"{i}.md", "score": 1.0,
                             "metadata": {"cosine": s, "how": "vector"},
                             "chunk_text": "evidence"} for i, s in enumerate(scores)]}

    def test_example_preserves_evidence_and_order(self):
        original = self.payload([.75, .65, .55])
        snapshot = copy.deepcopy(original)
        actual = raw_cosine_scores(original)
        self.assertEqual([r["score"] for r in actual["results"]], [.75, .65, .55])
        self.assertEqual([r["path"] for r in actual["results"]], ["0.md", "1.md", "2.md"])
        self.assertTrue(all(r["chunk_text"] == "evidence" for r in actual["results"]))
        self.assertEqual(original, snapshot)
        self.assertTrue(all(r["metadata"]["score_kind"] == "cosine" for r in actual["results"]))

    def test_single_result_is_not_forced_to_one(self):
        self.assertEqual(raw_cosine_scores(self.payload([.41]))["results"][0]["score"], .41)

    def test_equal_scores_remain_equal_without_inflation(self):
        self.assertEqual([r["score"] for r in raw_cosine_scores(self.payload([.4, .4]))["results"]], [.4, .4])

    def test_score_does_not_depend_on_other_results(self):
        short = raw_cosine_scores(self.payload([.75]))
        long = raw_cosine_scores(self.payload([.75, .6, .05]))
        self.assertEqual(short["results"][0]["score"], long["results"][0]["score"])

    def test_fused_order_is_not_resorted_by_cosine(self):
        self.assertEqual([r["score"] for r in raw_cosine_scores(self.payload([.4, .8]))["results"]], [.4, .8])

    def test_ui_bounds_preserve_original_metadata(self):
        rows = raw_cosine_scores(self.payload([-.2, 1.0000001]))["results"]
        self.assertEqual([r["score"] for r in rows], [0.0, 1.0])
        self.assertEqual(rows[0]["metadata"]["cosine"], -.2)

    def test_bad_or_missing_cosine_is_not_replaced_with_scaled_score(self):
        for value in [None, "0.8", True, math.nan, math.inf, 1.2, -1.2]:
            with self.subTest(value=value), self.assertRaises(ValueError):
                raw_cosine_scores(self.payload([value]))
        with self.assertRaises(ValueError):
            raw_cosine_scores({"results": [{"score": 1.0}]})

    def test_empty_response_is_preserved(self):
        original = {"status": "no_usable_context", "results": [], "skipped_files": []}
        self.assertEqual(raw_cosine_scores(original), original)


if __name__ == "__main__":
    unittest.main()
