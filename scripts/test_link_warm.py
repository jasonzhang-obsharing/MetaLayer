"""链接簇以上一代为起点：大簇与子簇从上一代的划分出发，质量明显不如从零重分或到期时改用从零重分。不联网。"""
import copy
import os
import tempfile
import unittest
from unittest.mock import patch

import networkx as nx

import hierarchy as H
import link_warm as W


def cliques(sizes, offset=0, prefix="c", bridge=0.02):
    G = nx.Graph()
    start = offset
    starts = []
    for n in sizes:
        members = [f"{prefix}{i:04d}" for i in range(start, start + n)]
        starts.append(members[0])
        G.add_nodes_from(members)
        G.add_edges_from((a, b, {"weight": 1.0}) for k, a in enumerate(members) for b in members[k + 1:])
        start += n
    for a, b in zip(starts, starts[1:]):
        G.add_edge(a, b, weight=bridge)
    return G


def graph_json(G, partition):
    names = sorted(G.nodes())
    idx = {n: i for i, n in enumerate(names)}
    root = {n: r for r, group in enumerate(partition) for n in group}
    return {"names": names, "nd": [[10, root[n], 1.0, 0.0, 0.0] for n in names],
            "ed": [[idx[a], idx[b], d["weight"], 5] for a, b, d in G.edges(data=True)],
            "comms": [{"id": r, "size": len(g)} for r, g in enumerate(partition)]}


class RootTests(unittest.TestCase):
    def setUp(self):
        self.G = cliques((30, 30, 30))
        self.fresh = sorted(nx.community.louvain_communities(self.G, weight="weight", seed=42), key=len, reverse=True)

    def test_warm_start_keeps_previous_membership(self):
        previous = graph_json(self.G, self.fresh)
        previous["stats"] = {"link_clusters": {"fresh_at": 1000.0}}
        comms, info = W.choose_roots(self.G, self.fresh, previous, now=2000.0)
        self.assertEqual(info["method"], "warm")
        self.assertEqual(info["fresh_at"], 1000.0)                               # 起点延续时不重置从零重分的时钟
        self.assertEqual(sorted(map(sorted, comms)), sorted(map(sorted, self.fresh)))
        self.assertGreaterEqual(info["modularity_warm"], info["modularity_fresh"] - W.MAX_MODULARITY_GAP)

    def test_new_concepts_join_or_form_groups(self):
        previous = graph_json(self.G, self.fresh)
        previous["stats"] = {"link_clusters": {"fresh_at": 1000.0}}
        grown = cliques((30, 30, 30, 12))
        fresh = sorted(nx.community.louvain_communities(grown, weight="weight", seed=42), key=len, reverse=True)
        comms, info = W.choose_roots(grown, fresh, previous, now=2000.0)
        self.assertEqual(info["method"], "warm")
        self.assertEqual(sum(map(len, comms)), grown.number_of_nodes())
        self.assertIn(12, sorted(map(len, comms)))

    def test_fresh_when_no_previous_forced_or_due(self):
        _, info = W.choose_roots(self.G, self.fresh, None, now=2000.0)
        self.assertEqual((info["method"], info["fresh_reason"], info["fresh_at"]), ("fresh", "no_previous", 2000.0))
        previous = graph_json(self.G, self.fresh)
        previous["stats"] = {"link_clusters": {"fresh_at": 1000.0}}
        _, info = W.choose_roots(self.G, self.fresh, previous, now=2000.0, force_fresh=True)
        self.assertEqual(info["fresh_reason"], "forced")
        _, info = W.choose_roots(self.G, self.fresh, previous, now=1000.0 + W.FRESH_DAYS * 86400)
        self.assertEqual(info["fresh_reason"], "periodic")
        _, info = W.choose_roots(self.G, self.fresh, previous, now=1000.0 + 3 * 86400, fresh_days=2)
        self.assertEqual(info["fresh_reason"], "periodic")
        del previous["stats"]
        _, info = W.choose_roots(self.G, self.fresh, previous, now=2000.0)          # 旧版生成的上一代：没有时钟，先从零重分一次
        self.assertEqual(info["fresh_reason"], "periodic")

    def test_fresh_when_it_is_clearly_better(self):
        previous = graph_json(self.G, self.fresh)
        previous["stats"] = {"link_clusters": {"fresh_at": 1000.0}}
        bad = [set(self.G.nodes())]
        with patch.object(W, "leiden", return_value=bad):
            comms, info = W.choose_roots(self.G, self.fresh, previous, now=2000.0)
        self.assertEqual((info["method"], info["fresh_reason"]), ("fresh", "quality"))
        self.assertEqual(comms, self.fresh)

    def test_fresh_days_from_runtime_config(self):
        with tempfile.NamedTemporaryFile("w", suffix=".yaml", delete=False, dir=os.environ.get("METALAYER_TEST_TMP")) as f:
            f.write("graph:\n  link_fresh_days: 14\n")
        try:
            self.assertEqual(W.fresh_days_from_config(f.name), 14)
        finally:
            os.unlink(f.name)
        self.assertEqual(W.fresh_days_from_config("/nonexistent.yaml"), W.FRESH_DAYS)


class ChildTests(unittest.TestCase):
    """子簇：延续上一代大簇的，从上一代的子簇出发。"""
    def graph(self, sizes=(80, 80, 80), extra=0):
        G = cliques(sizes + ((extra,) if extra else ()))
        g = graph_json(G, [set(G.nodes())])
        return H.ensure_hierarchy(g, force=True)

    def test_children_start_from_previous_children(self):
        previous = self.graph()
        current = copy.deepcopy(previous)
        current["nd"][0][0] += 3
        del current["hierarchy"]
        out = H.ensure_hierarchy(current, previous=previous)
        root = next(n for n in out["hierarchy"]["nodes"] if n["id"] == "r0")
        self.assertEqual(root["method"], "warm_start_leiden")
        self.assertIsNone(root["quality"]["warm_start"]["stop_reason"])
        kids = lambda g: sorted(sorted(g["names"][i] for i in n["members"]) for n in g["hierarchy"]["nodes"] if n["level"] == 2)
        self.assertEqual(kids(out), kids(previous))
        H.validate_hierarchy(out)

    def test_without_matching_split_root_the_fresh_rule_applies(self):
        previous = self.graph()
        other = H.ensure_hierarchy(graph_json(cliques((90, 90, 90), prefix="z"), [set(cliques((90, 90, 90), prefix="z").nodes())]), force=True)
        out = H.ensure_hierarchy(other, force=True, previous=previous)
        root = next(n for n in out["hierarchy"]["nodes"] if n["id"] == "r0")
        self.assertNotEqual(root["method"], "warm_start_leiden")
        self.assertEqual(root["quality"]["warm_start"]["stop_reason"], "no_previous_split_root")

    def test_fresh_split_wins_when_clearly_better(self):
        previous = self.graph()
        current = copy.deepcopy(previous)
        del current["hierarchy"]
        worse = lambda nodes, edges, initial=None, **kw: [set(nodes[:len(nodes) // 2]), set(nodes[len(nodes) // 2:])]
        with patch.object(H.link_warm, "leiden", side_effect=worse):
            out = H.ensure_hierarchy(current, previous=previous)
        root = next(n for n in out["hierarchy"]["nodes"] if n["id"] == "r0")
        self.assertNotEqual(root["method"], "warm_start_leiden")
        self.assertEqual(root["quality"]["warm_start"]["stop_reason"], "fresh_split_better")

    def test_parameters_record_the_warm_start_rule(self):
        self.assertEqual(self.graph()["hierarchy"]["parameters"]["warm_start"]["method"], "leiden_rbconfiguration_from_previous")


if __name__ == "__main__":
    unittest.main()
