"""Behavioral checks for display layout, independent of the retrieval index."""
import copy
import json
import unittest

import numpy as np

from dashboard_layout import VERSION, apply_layout
from evaluate_dashboard_layout import _validate_cloud_geometry, evaluate


def graph():
    return {"built": "snapshot-time", "stats": {"notes": 123},
            "nd": [[9, 0, 2, -.1, 0], [8, 0, 1, .1, 0],
                   [7, 1, 2, .9, 0], [6, 1, 1, 1.1, 0],
                   [5, 2, 2, -.1, 1], [4, 2, 1, .1, 1]],
            "ed": [[0, 2, 10, 30], [0, 4, 1, 8]],
            "comms": [{"id": 0}], "names": ["a", "b", "c", "d", "e", "f"]}


def distance(a, b):
    return float(np.hypot(a["x"] - b["x"], a["y"] - b["y"]))


class DashboardLayoutTests(unittest.TestCase):
    def assert_separated(self, out):
        clusters = out["layout"]["clusters"]
        for i, a in enumerate(clusters):
            for b in clusters[i + 1:]:
                self.assertGreaterEqual(distance(a, b), a["radius"] + b["radius"] - 1e-6)

    def test_strong_connection_is_closer_than_weak(self):
        out = apply_layout(graph())
        a, b, c = out["layout"]["clusters"]
        self.assertLess(distance(a, b), distance(a, c))
        self.assert_separated(out)

    def test_input_and_noncoordinate_fields_unchanged(self):
        src = graph()
        original = copy.deepcopy(src)
        out = apply_layout(src)
        self.assertEqual(src, original)
        for key in src:
            if key != "nd":
                self.assertEqual(src[key], out[key])
        for before, after in zip(src["nd"], out["nd"]):
            self.assertEqual(before[:3], after[:3])
            self.assertEqual(before[5:], after[5:])
        self.assertTrue(_validate_cloud_geometry(src, out)["uniform_positive_scale_and_translation"])
        self.assertEqual(out["layout"]["version"], VERSION)
        out["nd"][0][3] = 999
        self.assertEqual(src, original)
        json.dumps(out, allow_nan=False)

    def test_deterministic(self):
        self.assertEqual(apply_layout(graph()), apply_layout(graph()))

    def test_isolated_cluster_stays_finite_and_separated(self):
        src = graph()
        src["nd"].append([3, 99, 1, 0, 0])
        out = apply_layout(src)
        self.assert_separated(out)
        self.assertEqual(out["layout"]["clusters"][-1]["id"], 99)
        json.dumps(out, allow_nan=False)

    def test_zero_weights_and_coincident_centers(self):
        src = {"nd": [[1, 0, 1, 0, 0], [1, 1, 1, 0, 0], [1, 2, 1, 0, 0]],
               "ed": [[0, 1, 0], [1, 2, 0]]}
        out = apply_layout(src)
        self.assert_separated(out)
        self.assertEqual(out["layout"]["edges"], [])

    def test_large_overlapping_circles(self):
        src = graph()
        for row in src["nd"]:
            row[3] = -1 if row[0] % 2 else 1
            row[4] = 0
        out = apply_layout(src)
        self.assert_separated(out)
        self.assertTrue(_validate_cloud_geometry(src, out)["complete_cloud_extents_contained"])
        self.assertTrue(all(c["radius"] <= .255 + 1e-12 for c in out["layout"]["clusters"]))

    def test_affinity_uses_volume_and_density_is_auxiliary(self):
        src = {"nd": [[1, 10, 1, 0, 0] for _ in range(100)] +
                     [[1, 20, 1, 0, 0], [1, 30, 1, 0, 0]],
               "ed": [[0, 100, 10], [100, 101, 2]]}
        out = apply_layout(src)
        edges = out["layout"]["edges"]
        self.assertEqual(edges[0]["affinity"], 1)
        self.assertEqual(edges[1]["affinity"], .2)
        self.assertLess(edges[0]["density"], edges[1]["density"])
        clusters = {row["id"]: row for row in out["layout"]["clusters"]}
        self.assertLess(distance(clusters[20], clusters[10]), distance(clusters[20], clusters[30]))

    def test_disconnected_cluster_does_not_enter_connected_core(self):
        src = graph()
        src["nd"].append([1, 99, 1, .5, .5])
        out = apply_layout(src)
        clusters = out["layout"]["clusters"]
        by_id = {row["id"]: row for row in clusters}
        self.assertTrue(by_id[99]["isolated"])
        for i in [0, 1, 2]:
            self.assertNotEqual(by_id[i]["component"], by_id[99]["component"])
        self.assertGreater(min(distance(by_id[99], by_id[i]) for i in [0, 1, 2]), .5)

    def test_cluster_centers_ignore_original_cloud_orientation(self):
        src = graph()
        other = copy.deepcopy(src)
        for i, row in enumerate(other["nd"]):
            row[3:5] = [float(i * 100), -1000.]
        a, b = apply_layout(src), apply_layout(other)
        for ca, cb in zip(a["layout"]["clusters"], b["layout"]["clusters"]):
            for key in ["id", "x", "y", "radius", "component", "isolated"]:
                self.assertEqual(ca[key], cb[key])
        self.assertTrue(_validate_cloud_geometry(src, a)["uniform_positive_scale_and_translation"])
        self.assertTrue(_validate_cloud_geometry(other, b)["uniform_positive_scale_and_translation"])

    def test_top_neighbors_are_nearer_than_weak_connected_satellites(self):
        # Four mutually strong clusters and a weak leaf; this checks a generic
        # dense core instead of any production cluster IDs or company names.
        src = {"nd": [[1, c, 1, 0, 0] for c in [8, 13, 21, 34, 55]],
               "ed": [[i, j, 100] for i in range(4) for j in range(i + 1, 4)] + [[0, 4, 1]]}
        out = apply_layout(src)
        clusters = out["layout"]["clusters"]
        for i in range(4):
            self.assertGreater(distance(clusters[i], clusters[4]),
                               max(distance(clusters[i], clusters[j]) for j in range(4) if i != j))
        self.assert_separated(out)

    def test_empty_and_single_cluster(self):
        self.assertEqual(apply_layout({"nd": [], "ed": []})["layout"]["clusters"], [])
        src = {"nd": [[1, 9, 1, .2, .3]], "ed": []}
        out = apply_layout(src)
        self.assertEqual(out["nd"][0][:3], src["nd"][0][:3])
        self.assertTrue(_validate_cloud_geometry(src, out)["uniform_positive_scale_and_translation"])

    def test_evaluation_rejects_different_snapshot(self):
        src = graph()
        changed = copy.deepcopy(src)
        changed["ed"][0][2] += 1
        with self.assertRaisesRegex(ValueError, "mismatch in ed"):
            evaluate(src, changed)

    def test_evaluation_legacy_baseline_and_full_graph_immutability(self):
        src = graph()
        before = copy.deepcopy(src)
        report = evaluate(src)
        self.assertEqual(src, before)
        self.assertEqual(report["baseline"]["version"], "legacy-graph-coordinates")
        self.assertTrue(report["source_graph_unchanged"])
        self.assertTrue(report["non_coordinate_graph_fields_unchanged"])
        self.assertTrue(report["cloud_geometry"]["uniform_positive_scale_and_translation"])
        self.assertEqual(report["candidate"]["metrics"]["overlapping_pairs"], 0)
        json.dumps(report, allow_nan=False)

    def test_evaluation_matching_full_cloud_baseline(self):
        src = graph()
        baseline = apply_layout(src)
        report = evaluate(src, baseline)
        self.assertEqual(report["baseline"]["version"], VERSION)
        for value in report["delta_candidate_minus_baseline"].values():
            if value is not None:
                self.assertAlmostEqual(value, 0)

    def test_geometry_validation_rejects_internal_distortion(self):
        src = graph()
        out = apply_layout(src)
        out["nd"][0][3] += .01
        with self.assertRaisesRegex(AssertionError, "geometry"):
            _validate_cloud_geometry(src, out)

    def test_geometry_validation_rejects_missing_node(self):
        src = graph()
        out = apply_layout(src)
        out["nd"].pop()
        with self.assertRaisesRegex(ValueError, "membership"):
            _validate_cloud_geometry(src, out)


if __name__ == "__main__":
    unittest.main()
