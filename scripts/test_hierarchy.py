"""Hierarchy data contracts and conservative split decisions."""
import copy
import unittest
from unittest.mock import patch

import networkx as nx

from hierarchy import ensure_hierarchy, validate_hierarchy, _ari, _digest, _revision, _large_root_ensemble


def fixture(groups=(70, 70, 70), isolated=1, same_root=True):
    size = sum(groups) + isolated
    graph = {"names": [f"concept-{i:04d}" for i in range(size)],
             "nd": [[30 + i % 7, 0 if i < sum(groups) or same_root else 3, 1.2, i * .01, -.2]
                    for i in range(size)],
             "ed": [], "comms": [{"id": 0, "size": sum(groups)}],
             "built": "fixture", "stats": {"nodes": size}, "evo": {"0": {"x": [1]}}}
    offset = 0
    starts = []
    for n in groups:
        starts.append(offset)
        # Clique modules have unambiguous structure but sparse intermodule links.
        for a in range(offset, offset + n):
            for b in range(a + 1, offset + n):
                graph["ed"].append([a, b, 1.0, 10])
        offset += n
    for a, b in zip(starts, starts[1:]):
        graph["ed"].append([a, b, .025, 5])
    return graph


class HierarchyTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.source = fixture()
        cls.result = ensure_hierarchy(cls.source)

    def test_preserves_every_existing_field_and_input(self):
        before = copy.deepcopy(self.source)
        output = ensure_hierarchy(self.source)
        self.assertEqual(before, self.source)
        self.assertEqual({k: v for k, v in output.items() if k != "hierarchy"}, before)
        output["nd"][0][3] = 99
        self.assertEqual(self.source, before)

    def test_stable_subgroups_and_complete_partition(self):
        h = self.result["hierarchy"]
        root = next(n for n in h["nodes"] if n["id"] == "r0")
        children = [n for n in h["nodes"] if n["parent_id"] == "r0"]
        self.assertEqual(h["stats"]["split_root_count"], 1)
        self.assertEqual(sorted(n["concept_count"] for n in children), [1, 70, 70, 70])
        joined = [i for n in children for i in n["members"]]
        self.assertEqual(sorted(joined), root["members"])
        self.assertEqual(len(joined), len(set(joined)))
        residual = [n for n in children if n["is_residual"]]
        self.assertEqual(residual[0]["members"], [210])
        self.assertTrue(all(len(p) == 2 for p in h["node_paths"]))
        for n in children:
            self.assertTrue(set(n["representatives"]).issubset(n["members"]))

    def test_deterministic_and_cache_reuse(self):
        self.assertEqual(ensure_hierarchy(self.source), self.result)
        self.assertEqual(ensure_hierarchy(self.result), self.result)
        self.assertEqual(ensure_hierarchy(self.result, force=True), self.result)
        self.assertEqual(validate_hierarchy(self.result), self.result["hierarchy"])

    def test_validation_rejects_damaged_partitions_without_regenerating(self):
        g = copy.deepcopy(self.result)
        g["hierarchy"]["node_paths"][0] = ["r0", "r0/absent"]
        h = g["hierarchy"]
        h["content_signature"] = _digest({k: v for k, v in h.items() if k != "content_signature"})
        with self.assertRaisesRegex(ValueError, "path"):
            validate_hierarchy(g)

    def test_old_parameters_readable_but_producer_regenerates(self):
        old = copy.deepcopy(self.result)
        h = old["hierarchy"]
        h["parameters"]["eligible_concepts"] = 180
        h["structure_revision"] = _revision(
            h["graph_signature"], h["index_signature"], h["partition_signature"],
            version=h["version"], parameters=h["parameters"])
        h["content_signature"] = _digest({k: v for k, v in h.items() if k != "content_signature"})
        self.assertEqual(validate_hierarchy(old, require_current=False), h)
        with self.assertRaises(ValueError):
            validate_hierarchy(old)
        self.assertEqual(ensure_hierarchy(old), self.result)
        self.assertEqual(h["parameters"]["eligible_concepts"], 180)
        damaged = copy.deepcopy(old)
        damaged["hierarchy"]["node_paths"][0] = ["r0", "r0/absent"]
        dh = damaged["hierarchy"]
        dh["content_signature"] = _digest({k: v for k, v in dh.items() if k != "content_signature"})
        with self.assertRaisesRegex(ValueError, "path"):
            validate_hierarchy(damaged, require_current=False)
        h["version"] = "cluster-hierarchy-unsupported"
        with self.assertRaises(ValueError):
            validate_hierarchy(old, require_current=False)

    def test_consensus_cores_cover_residual_and_require_third_seed(self):
        graph = fixture(groups=(100, 100, 100), isolated=0)
        a = [set(range(s, s + 100)) for s in (0, 100, 200)]
        b = [set(range(s, s + 85)) | set(range((s + 100) % 300 + 85, (s + 100) % 300 + 100))
             for s in (0, 100, 200)]
        failure = (None, None, {"stop_reason": "fixture_validation_failure"})
        with patch("hierarchy.nx.community.louvain_communities", side_effect=[a, b, a]) as run, \
                patch("hierarchy._large_root_ensemble", return_value=failure):
            output = ensure_hierarchy(graph)
        h = validate_hierarchy(output)
        root = h["nodes"][0]
        self.assertEqual(run.call_count, 3)
        self.assertEqual(root["method"], "validated_consensus_cores")
        self.assertEqual(root["quality"]["consensus"]["core_coverage"], .85)
        children = [n for n in h["nodes"] if n["level"] == 2]
        self.assertEqual(sorted(n["concept_count"] for n in children), [45, 85, 85, 85])
        self.assertEqual(sum(n["concept_count"] for n in children), 300)
        self.assertEqual(sum(n["concept_count"] for n in children if n["is_residual"]), 45)
        mixed = [set(range(j, 300, 3)) for j in range(3)]
        with patch("hierarchy.nx.community.louvain_communities", side_effect=[a, b, mixed]), \
                patch("hierarchy._large_root_ensemble", return_value=(None, None, {"stop_reason": "fixture_validation_failure"})):
            failed = ensure_hierarchy(graph)["hierarchy"]["nodes"][0]
        self.assertEqual(failed["children"], [])
        self.assertEqual(failed["quality"]["consensus"]["stop_reason"], "consensus_failed_third_seed_validation")

    def test_ensemble_first_for_every_root_at_or_above_size_threshold(self):
        """规则按规模不按名次：够大的大簇都先试多种子共识拆法；失败再用两种子拆法与共识核心；都不行就不拆。"""
        graph = {"names": [], "nd": [], "ed": []}
        by_root = {}
        for rid, n in enumerate((100, 80, 70)):
            f = fixture(groups=(n, n, n), isolated=0)
            offset = len(graph["names"])
            graph["names"].extend(f"root-{rid}-{name}" for name in f["names"])
            graph["nd"].extend([[row[0], rid, *row[2:]] for row in f["nd"]])
            graph["ed"].extend([[a + offset, b + offset, *rest] for a, b, *rest in f["ed"]])
            by_root[rid] = [set(range(offset + j*n, offset + (j+1)*n)) for j in range(3)]
        root_of = lambda members: graph["nd"][next(iter(members))][1]

        def partitions(g, seed, **kwargs):
            rid = root_of(g)
            groups = by_root[rid]
            if rid != 2 and seed == 73:
                portions = [set(sorted(p)[:int(len(p)*.15)]) for p in groups]
                return [(group - portions[j]) | portions[(j+1) % 3] for j, group in enumerate(groups)]
            return groups

        failure = (None, None, {"stop_reason": "fixture_validation_failure"})
        quality = {"local_boundaries": [{"position": i, "boundary_status": "consistent"} for i in range(3)]}
        def only_root0(G, members, names):
            return (by_root[0], set(), quality) if root_of(members) == 0 else failure
        with patch("hierarchy.nx.community.louvain_communities", side_effect=partitions), \
                patch("hierarchy._consensus_fallback", return_value=failure), \
                patch("hierarchy._large_root_ensemble", return_value=failure):
            baseline = ensure_hierarchy(graph)
        with patch("hierarchy.nx.community.louvain_communities", side_effect=partitions), \
                patch("hierarchy._consensus_fallback", return_value=failure), \
                patch("hierarchy._large_root_ensemble", side_effect=only_root0) as ensemble:
            result = ensure_hierarchy(graph)
        self.assertEqual(ensemble.call_count, 3)                                  # 三个大簇都 ≥200 个概念，都先试
        nodes = {n["id"]: n for n in result["hierarchy"]["nodes"]}
        self.assertEqual(nodes["r0"]["method"], "validated_large_root_ensemble")
        self.assertEqual(nodes["r1"]["children"], [])                            # 共识拆法失败、两种子不稳定：不拆
        self.assertEqual(nodes["r1"]["stop_reason"], "unstable_across_seeds")
        self.assertEqual([n for n in baseline["hierarchy"]["nodes"] if n["root_id"] == 2],
                         [n for n in result["hierarchy"]["nodes"] if n["root_id"] == 2])   # 共识拆法失败时退回两种子拆法
        self.assertEqual(nodes["r2"]["method"], "two_seed_stable_louvain")
        self.assertEqual(graph["nd"], result["nd"])
        self.assertEqual(graph["ed"], result["ed"])
        with patch.dict("hierarchy.PARAMETERS", {"large_root_ensemble": {**__import__("hierarchy").PARAMETERS["large_root_ensemble"], "min_concepts": 250}}), \
                patch("hierarchy.nx.community.louvain_communities", side_effect=partitions), \
                patch("hierarchy._consensus_fallback", return_value=failure), \
                patch("hierarchy._large_root_ensemble", side_effect=only_root0) as ensemble:
            ensure_hierarchy(graph)
        self.assertEqual(ensemble.call_count, 1)                                  # 只有 300 个概念的那个达到门槛
        self.assertEqual(root_of(ensemble.call_args.args[1]), 0)

    def test_ensemble_choice_does_not_depend_on_rank(self):
        """两个大簇规模交叉、名次互换时，各自用的拆法不变。"""
        def graph_with(sizes):
            graph = {"names": [], "nd": [], "ed": []}
            for rid, n in enumerate(sizes):
                f = fixture(groups=(n, n, n), isolated=0)
                offset = len(graph["names"])
                graph["names"].extend(f"root-{rid}-{name}" for name in f["names"])
                graph["nd"].extend([[row[0], rid, *row[2:]] for row in f["nd"]])
                graph["ed"].extend([[a + offset, b + offset, *rest] for a, b, *rest in f["ed"]])
            return graph
        methods = []
        for sizes in ((90, 80), (80, 90)):
            h = ensure_hierarchy(graph_with(sizes))["hierarchy"]
            methods.append(sorted(n["method"] for n in h["nodes"] if n["level"] == 1))
        self.assertEqual(methods[0], methods[1])

    def test_ensemble_validates_heldout_and_does_not_mutate_edges(self):
        f = fixture(groups=(70, 70, 70), isolated=0)
        g = nx.Graph()
        g.add_nodes_from(range(len(f["names"])))
        g.add_weighted_edges_from((a, b, w) for a, b, w, *_ in f["ed"])
        before = list(g.edges(data=True))
        groups, residual, quality = _large_root_ensemble(g, set(g), f["names"])
        self.assertEqual(sorted(map(len, groups)), [70, 70, 70])
        self.assertEqual(residual, set())
        self.assertEqual(quality["stop_reason"], None)
        self.assertEqual(before, list(g.edges(data=True)))
        reordered = nx.Graph()
        reordered.add_nodes_from(reversed(list(g)))
        reordered.add_edges_from(reversed(before))
        again = _large_root_ensemble(reordered, set(g), f["names"])
        self.assertEqual(groups, again[0])
        self.assertEqual(residual, again[1])
        with patch("hierarchy._ensemble_validation", return_value={"shared_core_coverage": 1, "shared_core_ari": .1}):
            failed = _large_root_ensemble(g, set(g), f["names"])
        self.assertEqual(failed[:2], (None, None))
        self.assertEqual(failed[2]["stop_reason"], "ensemble_failed_heldout_or_order_validation")

    def test_no_forced_split_in_homogeneous_graph(self):
        g = fixture(groups=(200,), isolated=0)
        h = ensure_hierarchy(g)["hierarchy"]
        self.assertEqual(h["stats"]["child_count"], 0)
        self.assertEqual(h["nodes"][0]["stop_reason"], "fewer_than_two_substantive_children")

    def test_small_and_isolated_roots_are_preserved(self):
        g = fixture(groups=(2, 2), isolated=1, same_root=False)
        h = ensure_hierarchy(g)["hierarchy"]
        self.assertEqual(h["roots"], ["r0", "r3"])
        self.assertEqual(h["node_paths"][-1], ["r3"])
        self.assertEqual(next(n for n in h["nodes"] if n["id"] == "r3")["members"], [4])

    def test_stale_semantics_rebuild_and_change_revision(self):
        g = copy.deepcopy(self.result)
        old = g["hierarchy"]["structure_revision"]
        g["ed"][0][2] += .1
        out = ensure_hierarchy(g)
        self.assertNotEqual(out["hierarchy"]["structure_revision"], old)
        self.assertEqual(g["hierarchy"]["structure_revision"], old)
        broken = copy.deepcopy(self.result)
        broken["hierarchy"]["nodes"][0]["members"] = []
        self.assertEqual(ensure_hierarchy(broken), self.result)

    def test_layout_and_time_do_not_change_revision(self):
        g = copy.deepcopy(self.result)
        g["built"] = "tomorrow"
        g["nd"][0][3:5] = [999, 999]
        g["layout"] = {"anything": True}
        g["audit"] = {"anything": "else"}
        self.assertEqual(ensure_hierarchy(g)["hierarchy"], self.result["hierarchy"])

    def test_reordered_edges_deterministic_and_index_mapping_versioned(self):
        g = copy.deepcopy(self.source)
        g["ed"].reverse()
        self.assertEqual(ensure_hierarchy(g)["hierarchy"], self.result["hierarchy"])
        size = len(g["names"])
        g["names"].reverse()
        g["nd"].reverse()
        g["ed"] = [[size - 1 - a, size - 1 - b, *rest] for a, b, *rest in g["ed"]]
        h = ensure_hierarchy(g)["hierarchy"]
        self.assertEqual(h["graph_signature"], self.result["hierarchy"]["graph_signature"])
        self.assertNotEqual(h["structure_revision"], self.result["hierarchy"]["structure_revision"])

    def test_mixed_terminal_edges_preserve_unsplit_root_connections(self):
        g = fixture(isolated=1, same_root=False)
        g["ed"].append([0, 210, .25, 5])
        h = ensure_hierarchy(g)["hierarchy"]
        r3_edges = [e for e in h["edges"] if e["level"] == 2 and "r3" in (e["source"], e["target"])]
        self.assertEqual(len(r3_edges), 1)
        self.assertEqual(r3_edges[0]["weight"], .25)
        self.assertTrue(any(e["source"] == "r0" and e["target"] == "r3" and e["level"] == 1 for e in h["edges"]))

    def test_ari_known_values_and_invalid_inputs(self):
        self.assertEqual(_ari([{1, 2}, {3, 4}], [{3, 4}, {1, 2}]), 1)
        self.assertAlmostEqual(_ari([{1, 2}, {3, 4}], [{1, 3}, {2, 4}]), -.5)
        g = copy.deepcopy(self.source)
        g["ed"][0][2] = float("nan")
        with self.assertRaises(ValueError):
            ensure_hierarchy(g)


if __name__ == "__main__":
    unittest.main()
