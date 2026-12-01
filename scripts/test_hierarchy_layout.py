"""Complete-cloud and hierarchy geometry checks on independent small fixtures."""
import copy
import json
import unittest

import numpy as np

from dashboard_layout import apply_layout
from hierarchy_layout import VERSION, _pack_children, apply_hierarchy_layout


def fixture():
    nodes = [[10, 7, 2, float(x), float(y), "retained"]
             for x, y in [(-.2, 0), (0, .2), (.2, 0),
                          (-.2, .4), (0, .6), (.2, .4),
                          (.8, 0), (1, .2), (1.2, 0)]]
    nodes += [[5, 11, 1, 2., 0.], [4, 11, 1, 2.2, .1]]
    children = [{"id": f"r7/c{i}", "parent_id": "r7", "root_id": 7, "level": 2,
                 "members": list(range(i * 3, i * 3 + 3)), "children": [],
                 "concept_count": 3, "representatives": [i * 3], "is_residual": i == 2}
                for i in range(3)]
    roots = [{"id": "r7", "parent_id": None, "root_id": 7, "level": 1,
              "members": list(range(9)), "children": [row["id"] for row in children]},
             {"id": "r11", "parent_id": None, "root_id": 11, "level": 1,
              "members": [9, 10], "children": []}]
    return {"built": "frozen-source", "names": [f"concept-{i}" for i in range(11)],
            "nd": nodes, "ed": [[0, 3, 90, 100], [0, 6, 1, 8], [3, 6, 2, 7], [0, 9, 10, 50]],
            "stats": {"node_count": 11}, "comms": [{"id": 7}, {"id": 11}],
            "hierarchy": {"version": "cluster-hierarchy-1.0", "structure_revision": "fixture-revision",
                          "roots": ["r7", "r11"], "nodes": roots + children,
                          "node_paths": [["r7", f"r7/c{i // 3}"] if i < 9 else ["r11"]
                                         for i in range(11)], "edges": [], "stats": {}}}


def distance(a, b):
    return float(np.hypot(a["x"] - b["x"], a["y"] - b["y"]))


class HierarchyLayoutTests(unittest.TestCase):
    def assert_contained(self, output):
        parents = {row["id"]: row for row in output["layout"]["clusters"]}
        children = output["layout"]["subclusters"]
        hierarchy = {row["id"]: row for row in output["hierarchy"]["nodes"]}
        for child in children:
            parent = parents[child["root_id"]]
            self.assertLessEqual(distance(child, parent) + child["radius"], parent["radius"] + 1e-9)
            for index in hierarchy[child["id"]]["members"]:
                xy = output["nd"][index][3:5]
                self.assertLessEqual(np.linalg.norm(np.asarray(xy) - [child["x"], child["y"]]),
                                     child["radius"] + 1e-9)
        for i, child in enumerate(children):
            for other in children[i + 1:]:
                if child["parent_id"] == other["parent_id"]:
                    self.assertGreaterEqual(distance(child, other), child["radius"] + other["radius"] - 1e-7)

    def test_all_concepts_edges_and_noncoordinate_data_retained(self):
        source = fixture()
        before = copy.deepcopy(source)
        output = apply_hierarchy_layout(source)
        self.assertEqual(source, before)
        for key in source:
            if key != "nd":
                self.assertEqual(source[key], output[key])
        self.assertEqual(len(source["nd"]), len(output["nd"]))
        for original, transformed in zip(source["nd"], output["nd"]):
            self.assertEqual(original[:3], transformed[:3])
            self.assertEqual(original[5:], transformed[5:])
        self.assertEqual(output["layout"]["version"], VERSION)
        self.assertEqual(output["layout"]["structure_revision"], "fixture-revision")
        self.assertTrue(output["layout"]["subclusters"][2]["is_residual"])
        json.dumps(output, allow_nan=False)

    def test_parent_global_layout_and_unsplit_cloud_unchanged(self):
        source = fixture()
        baseline = apply_layout(source)
        output = apply_hierarchy_layout(source)
        for key in ["clusters", "edges", "components", "diagnostics"]:
            self.assertEqual(baseline["layout"][key], output["layout"][key])
        self.assertEqual(baseline["nd"][9:], output["nd"][9:])
        self.assertEqual(output["layout"]["parent_version"], baseline["layout"]["version"])
        for parent in output["layout"]["clusters"]:
            actual = np.mean([row[3:5] for row in output["nd"] if row[1] == parent["id"]], axis=0)
            np.testing.assert_allclose(actual, [parent["x"], parent["y"]], atol=1e-10)

    def test_complete_child_clouds_are_separated_and_contained(self):
        output = apply_hierarchy_layout(fixture())
        self.assert_contained(output)
        # The point clouds occupy actual area, instead of collapsing to one dot.
        for indices in [range(3), range(3, 6), range(6, 9)]:
            points = np.asarray([output["nd"][i][3:5] for i in indices])
            self.assertGreater(float(np.linalg.det(np.cov(points.T))), 0.)
        self.assertGreater(output["layout"]["hierarchy_diagnostics"][0]["area_fraction"], .4)

    def test_child_internal_shape_is_uniformly_scaled(self):
        source = fixture()
        output = apply_hierarchy_layout(source)
        for child in output["layout"]["subclusters"]:
            members = next(row["members"] for row in source["hierarchy"]["nodes"] if row["id"] == child["id"])
            original = np.array([source["nd"][i][3:5] for i in members])
            expected = (original - child["source_center"]) * child["scale"] + [child["x"], child["y"]]
            actual = np.array([output["nd"][i][3:5] for i in members])
            np.testing.assert_allclose(actual, expected, atol=1e-12)

    def test_raw_strong_sibling_relation_is_closer_than_weak_relation(self):
        output = apply_hierarchy_layout(fixture())
        a, b, c = output["layout"]["subclusters"]
        self.assertLess(distance(a, b), distance(a, c))

    def test_deterministic_output(self):
        self.assertEqual(apply_hierarchy_layout(fixture()), apply_hierarchy_layout(fixture()))

    def test_coincident_child_nodes_remain_distinct_and_inside_envelope(self):
        source = fixture()
        for row in source["nd"][:3]:
            row[3:5] = [0., 0.]
        output = apply_hierarchy_layout(source)
        self.assertEqual(len({tuple(row[3:5]) for row in output["nd"][:3]}), 3)
        self.assert_contained(output)

    def test_disconnected_siblings_with_unequal_sizes(self):
        counts = np.array([1200, 400, 70, 1])
        positions, radii, diagnostics = _pack_children(np.zeros((4, 4)), counts)
        self.assertTrue(np.isfinite(positions).all())
        np.testing.assert_allclose(np.average(positions, axis=0, weights=counts), [0, 0], atol=1e-10)
        self.assertEqual(diagnostics["components"], 4)
        self.assertTrue(np.all(np.linalg.norm(positions, axis=1) + radii <= 1 + 1e-9))
        for i in range(4):
            for j in range(i + 1, 4):
                self.assertGreaterEqual(np.linalg.norm(positions[i] - positions[j]), radii[i] + radii[j] - 1e-7)

    def test_missing_hierarchy_is_explicit_error(self):
        with self.assertRaisesRegex(ValueError, "ensure_hierarchy"):
            apply_hierarchy_layout({"nd": [], "ed": []})

    def test_missing_child_member_is_rejected(self):
        source = fixture()
        source["hierarchy"]["nodes"][2]["members"].pop()
        with self.assertRaisesRegex(ValueError, "exhaustive partition"):
            apply_hierarchy_layout(source)

    def test_duplicate_or_cross_parent_child_member_is_rejected(self):
        for replacement in [3, 9]:
            source = fixture()
            source["hierarchy"]["nodes"][2]["members"][0] = replacement
            with self.assertRaisesRegex(ValueError, "exhaustive partition"):
                apply_hierarchy_layout(source)

    def test_empty_valid_hierarchy_and_singleton_unsplit_root(self):
        source = {"nd": [], "ed": [], "hierarchy": {"version": "cluster-hierarchy-1.0", "nodes": [], "roots": []}}
        output = apply_hierarchy_layout(source)
        self.assertEqual(output["layout"]["subclusters"], [])
        self.assertEqual(output["nd"], [])
        source["nd"] = [[1, 5, 0, .2, .4]]
        source["hierarchy"]["nodes"] = [{"id": "r5", "root_id": 5, "children": [], "members": [0]}]
        source["hierarchy"]["roots"] = ["r5"]
        self.assertEqual(apply_hierarchy_layout(source)["nd"], apply_layout(source)["nd"])


if __name__ == "__main__":
    unittest.main()
