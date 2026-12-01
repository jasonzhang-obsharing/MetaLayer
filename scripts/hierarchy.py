"""Conservative, deterministic parent/child communities over an existing concept graph.

This module is pure: it never opens a cache or changes an existing graph field.
The existing ``nd[*][1]`` communities are roots. A root with at least
``large_root_ensemble.min_concepts`` concepts first tries a multi-seed consensus
split validated on held-out seeds and node orders; otherwise, or when that
fails, Louvain runs within the root and a split survives only when two seeds
agree (or their consensus cores validate) and modularity is useful. A root no
method splits stays whole. Small candidate groups remain visible in an
explicitly labelled residual child.
"""
from __future__ import annotations

import collections
import copy
import hashlib
import json
import math
import random

import networkx as nx

import link_warm


VERSION = "cluster-hierarchy-1.0"
READABLE_VERSIONS = frozenset({"cluster-hierarchy-1.0"})
PARAMETERS = {
    "max_depth": 2,
    "eligible_concepts": 200,
    "min_child_concepts": 20,
    "min_substantive_children": 2,
    "min_modularity": 0.12,
    "min_seed_stability_ari": 0.70,
    "resolution": 1.0,
    "seeds": [42, 73],
    "representatives": 12,
    "representative_score": "internal_weighted_degree_times_internal_share",
    "small_groups": "explicit_residual_child",
    "consensus_fallback": {
        "method": "two_seed_intersection_cores",
        "min_core_coverage": 0.70,
        "min_modularity": 0.12,
        "validation_seed": 101,
        "min_validation_ari": 0.70,
    },
    # Every root with at least min_concepts tries the multi-seed consensus split first; the
    # two-seed split and its consensus cores are the fallback; a root no method splits stays whole.
    # Size, not rank: a rank-based rule moved the special split between the two largest roots
    # whenever their sizes crossed, re-partitioning both.
    # Children of a root that continues a previous root start from that root's previous children
    # (Leiden); used unless the fresh split beats it by more than max_modularity_gap.
    "warm_start": link_warm.PARAMETERS,
    "large_root_ensemble": {
        "scope": "every_root_at_or_above_min_concepts_first",
        "min_concepts": 200,
        "training_seeds": [42, 73, 101, 137, 211],
        "heldout_seeds": [307, 401, 503, 607, 709],
        "optimizer_seeds": [17, 29],
        "validation_optimizer_seed": 53,
        "coassignment_threshold": 0.60,
        "coassignment_weight_power": 2,
        "node_order_shuffle_seed": 991,
        "min_original_modularity": 0.12,
        "min_core_coverage": 0.70,
        "min_ari": 0.70,
        "local_overlap_reference": 0.80,
    },
}


def _digest(value):
    return hashlib.sha256(json.dumps(value, ensure_ascii=False, sort_keys=True,
                                    separators=(",", ":"), allow_nan=False).encode()).hexdigest()


def _semantic_input(graph):
    names, nd, ed = graph.get("names", []), graph.get("nd", []), graph.get("ed", [])
    if len(names) != len(nd) or len(set(names)) != len(names):
        raise ValueError("Hierarchy requires unique names and one nd row per concept")
    nodes = []
    roots = collections.defaultdict(list)
    for i, (name, row) in enumerate(zip(names, nd)):
        if not isinstance(name, str) or len(row) < 2:
            raise ValueError("Malformed hierarchy concept")
        root = row[1]
        if not isinstance(root, int) or isinstance(root, bool) or root < 0:
            raise ValueError("Root community IDs must be nonnegative integers")
        values = row[:3]
        if any(not isinstance(v, (int, float)) or not math.isfinite(v) for v in values):
            raise ValueError("Nonfinite concept statistics")
        nodes.append([name, *values, *row[5:]])
        roots[root].append(i)
    edges = []
    for edge in ed:
        if len(edge) < 3:
            raise ValueError("Malformed hierarchy edge")
        a, b, weight = edge[:3]
        if (not isinstance(a, int) or not isinstance(b, int) or
                not 0 <= a < len(names) or not 0 <= b < len(names)):
            raise ValueError("Edge concept index is out of range")
        if not isinstance(weight, (int, float)) or not math.isfinite(weight) or weight < 0:
            raise ValueError("Hierarchy edge weights must be finite and nonnegative")
        na, nb = sorted((names[a], names[b]))
        edges.append([na, nb, *edge[2:]])
    communities = []
    for c in graph.get("comms", []):
        record = copy.deepcopy(c)
        try:
            record["top"] = [names[i] for i in c.get("top", [])]
        except (IndexError, TypeError):
            raise ValueError("Community representative index is out of range") from None
        communities.append(record)
    semantic = {"nodes": sorted(nodes), "edges": sorted(edges),
                "communities": sorted(communities, key=lambda c: c.get("id", -1))}
    return _digest(semantic), roots


def _ari(partition_a, partition_b):
    """Adjusted Rand index without adding a scikit-learn dependency."""
    labels = {node: i for i, group in enumerate(partition_b) for node in group}
    rows, columns, cells = [], collections.Counter(), collections.Counter()
    for i, group in enumerate(partition_a):
        rows.append(len(group))
        for node in group:
            columns[labels[node]] += 1
            cells[i, labels[node]] += 1
    choose2 = lambda n: n * (n - 1) / 2
    total = choose2(sum(rows))
    if total == 0:
        return 1.0
    r = sum(choose2(x) for x in rows)
    c = sum(choose2(x) for x in columns.values())
    expected = r * c / total
    denominator = (r + c) / 2 - expected
    return 1.0 if denominator == 0 else (sum(choose2(x) for x in cells.values()) - expected) / denominator


def _partition_key(members, names):
    return (-len(members), tuple(sorted(names[i] for i in members)))


def _representatives(G, members, names):
    members = set(members)
    scored = []
    for i in members:
        internal = math.fsum(d["weight"] for j, d in G[i].items() if j in members)
        total = G.degree(i, weight="weight")
        score = internal * internal / total if total else 0.0
        scored.append((-score, names[i], i))
    return [i for _, _, i in sorted(scored)[:PARAMETERS["representatives"]]]


def _quality(G, members):
    chosen = set(members)
    internal = math.fsum(d["weight"] for a, b, d in G.subgraph(chosen).edges(data=True))
    boundary = math.fsum(d["weight"] for a in chosen for b, d in G[a].items() if b not in chosen)
    volume = 2 * internal + boundary
    return {"internal_edge_weight": round(internal, 9),
            "boundary_edge_weight": round(boundary, 9),
            "internal_weight_share": round(2 * internal / volume, 6) if volume else None}


def _consensus_fallback(sub, partitions, names):
    """Keep two-seed agreement cores, validate against a fresh third seed."""
    settings = PARAMETERS["consensus_fallback"]
    labels = {i: ci for ci, group in enumerate(partitions[1]) for i in group}
    intersections = collections.defaultdict(set)
    for ai, group in enumerate(partitions[0]):
        for i in group:
            intersections[ai, labels[i]].add(i)
    groups = [g for g in intersections.values() if len(g) >= PARAMETERS["min_child_concepts"]]
    groups.sort(key=lambda g: _partition_key(g, names))
    assigned = set().union(*groups)
    residual = set(sub) - assigned
    coverage = len(assigned) / len(sub)
    quality = {"method": settings["method"], "source_seeds": PARAMETERS["seeds"],
               "core_count": len(groups), "core_concepts": len(assigned),
               "core_coverage": round(coverage, 6), "residual_concepts": len(residual),
               "validation_seed": settings["validation_seed"]}
    if len(groups) < PARAMETERS["min_substantive_children"]:
        quality["stop_reason"] = "consensus_fewer_than_two_cores"
        return None, None, quality
    if coverage < settings["min_core_coverage"]:
        quality["stop_reason"] = "consensus_low_core_coverage"
        return None, None, quality
    final_partition = groups + ([residual] if residual else [])
    modularity = nx.community.modularity(sub, final_partition, weight="weight",
                                        resolution=PARAMETERS["resolution"])
    quality["modularity"] = round(modularity, 6)
    if modularity < settings["min_modularity"]:
        quality["stop_reason"] = "consensus_weak_modularity"
        return None, None, quality
    third = nx.community.louvain_communities(sub, weight="weight", resolution=PARAMETERS["resolution"],
                                           seed=settings["validation_seed"])
    third_on_cores = [set(g) & assigned for g in third if set(g) & assigned]
    stability = _ari(groups, third_on_cores)
    quality["validation_ari"] = round(stability, 6)
    if stability < settings["min_validation_ari"]:
        quality["stop_reason"] = "consensus_failed_third_seed_validation"
        return None, None, quality
    quality["stop_reason"] = None
    return groups, residual, quality


def _ensemble_partitions(graph, seeds):
    return [nx.community.louvain_communities(graph, weight="weight", resolution=PARAMETERS["resolution"], seed=seed)
            for seed in seeds]


def _coassignment_graph(graph, partitions):
    settings = PARAMETERS["large_root_ensemble"]
    mappings = [{i: ci for ci, group in enumerate(p) for i in group} for p in partitions]
    result = nx.Graph()
    result.add_nodes_from(graph)
    for a, b, d in graph.edges(data=True):
        frequency = sum(m[a] == m[b] for m in mappings) / len(mappings)
        if frequency >= settings["coassignment_threshold"]:
            result.add_edge(a, b, weight=d["weight"] * frequency ** settings["coassignment_weight_power"])
    return result


def _ensemble_cores(partition, names):
    groups = [set(g) for g in partition if len(g) >= PARAMETERS["min_child_concepts"]]
    groups.sort(key=lambda g: _partition_key(g, names))
    residual = set().union(*(g for g in partition if len(g) < PARAMETERS["min_child_concepts"]))
    return groups, residual


def _partition_on_nodes(partition, members):
    return [set(g) & members for g in partition if set(g) & members]


def _ensemble_validation(candidate_groups, original, names, order_label):
    settings = PARAMETERS["large_root_ensemble"]
    heldout = _ensemble_partitions(original, settings["heldout_seeds"])
    consensus_graph = _coassignment_graph(original, heldout)
    if consensus_graph.size(weight="weight") <= 0:
        return {"graph_order": order_label, "shared_core_coverage": 0.0, "shared_core_ari": 0.0,
                "group_checks": [], "stop_reason": "no_heldout_consensus_edges"}
    partition = _ensemble_partitions(consensus_graph, [settings["validation_optimizer_seed"]])[0]
    validation_groups, _ = _ensemble_cores(partition, names)
    assigned = set().union(*candidate_groups)
    common = assigned & set().union(*validation_groups)
    coverage = len(common) / len(original)
    ari = _ari(_partition_on_nodes(candidate_groups, common), _partition_on_nodes(validation_groups, common)) if common else 0.0
    checks = []
    for position, group in enumerate(candidate_groups):
        match = max(validation_groups, key=lambda other: len(group & other), default=set())
        shared = len(group & match)
        checks.append({"position": position, "retention": shared / len(group),
                       "precision": shared / len(match) if match else 0.0,
                       "matched_concepts": len(match)})
    return {"graph_order": order_label, "shared_core_coverage": coverage,
            "shared_core_ari": ari, "group_checks": checks,
            "original_single_seed_ari_on_cores": [
                _ari(candidate_groups, _partition_on_nodes(p, assigned)) for p in heldout]}


def _large_root_ensemble(G, members, names):
    """Consensus candidate for a root at or above the size threshold; validates untouched edges.

    Train and heldout seed batches construct separate coassignment graphs. The
    same heldout process is also run on the original filtered-view node order
    and a fixed shuffled order. Transformed weights never leave this function.
    """
    settings = PARAMETERS["large_root_ensemble"]
    original_view = G.subgraph(members)
    original = nx.Graph()
    original.add_nodes_from(sorted(members, key=lambda i: names[i]))
    edges = sorted(original_view.edges(data=True), key=lambda e: tuple(sorted((names[e[0]], names[e[1]]))))
    original.add_edges_from(edges)
    training = _ensemble_partitions(original, settings["training_seeds"])
    candidate_graph = _coassignment_graph(original, training)
    quality = {"method": "heldout_validated_five_seed_coassignment",
               "scope": settings["scope"], "source_seeds": settings["training_seeds"],
               "heldout_seeds": settings["heldout_seeds"],
               "weight_definition": "candidate_weight = original_weight * coassignment_frequency ** 2; retain frequency >= 0.60; original graph is unchanged",
               "validation_definition": "independent heldout seed batch builds its own consensus; compare core partition ARI under canonical, legacy filtered-view and fixed shuffled node orders",
               "candidate_edge_count": candidate_graph.number_of_edges(),
               "original_edge_count": original.number_of_edges()}
    if candidate_graph.size(weight="weight") <= 0:
        quality["stop_reason"] = "ensemble_no_consensus_edges"
        return None, None, quality
    candidates = _ensemble_partitions(candidate_graph, settings["optimizer_seeds"])
    selected = max(candidates, key=lambda p: nx.community.modularity(candidate_graph, p, weight="weight"))
    groups, residual = _ensemble_cores(selected, names)
    coverage = sum(map(len, groups)) / len(original)
    complete_partition = groups + ([residual] if residual else [])
    modularity = nx.community.modularity(original, complete_partition, weight="weight")
    stability = _ari(*candidates)
    quality.update({"core_count": len(groups), "core_concepts": sum(map(len, groups)),
                    "residual_concepts": len(residual), "core_coverage": coverage,
                    "original_modularity": modularity, "candidate_two_seed_ari": stability})
    if (len(groups) < PARAMETERS["min_substantive_children"] or coverage < settings["min_core_coverage"] or
            modularity < settings["min_original_modularity"] or stability < settings["min_ari"]):
        quality["stop_reason"] = "ensemble_failed_candidate_quality"
        return None, None, quality
    shuffled_nodes = list(original)
    random.Random(settings["node_order_shuffle_seed"]).shuffle(shuffled_nodes)
    shuffled = nx.Graph()
    shuffled.add_nodes_from(shuffled_nodes)
    shuffled.add_edges_from(original.edges(data=True))
    validations = [_ensemble_validation(groups, source, names, label) for label, source in (
        ("canonical_names", original), ("legacy_filtered_view", original_view),
        ("fixed_shuffle", shuffled))]
    quality["validation"] = validations
    if any(v["shared_core_coverage"] < settings["min_core_coverage"] or v["shared_core_ari"] < settings["min_ari"]
           for v in validations):
        quality["stop_reason"] = "ensemble_failed_heldout_or_order_validation"
        return None, None, quality
    local = []
    for position, _ in enumerate(groups):
        checks = [v["group_checks"][position] for v in validations]
        retention = min(c["retention"] for c in checks)
        precision = min(c["precision"] for c in checks)
        local.append({"position": position, "minimum_retention": retention,
                      "minimum_precision": precision,
                      "boundary_status": "consistent" if min(retention, precision) >= settings["local_overlap_reference"] else "merge_split_sensitive"})
    quality["local_boundaries"] = local
    quality["boundary_caveat"] = "global consensus stability does not imply every child boundary is fixed; merge_split_sensitive children are often merged or split in heldout partitions"
    quality["stop_reason"] = None
    return groups, residual, quality


def _partition_signature(nodes, names):
    return _digest(sorted([[n["id"], n["parent_id"], sorted(names[i] for i in n["members"])]
                           for n in nodes]))


def _revision(signature, index_signature, partition_signature, *, version=None, parameters=None):
    return _digest({"graph_signature": signature, "index_signature": index_signature,
                    "partition_signature": partition_signature,
                    "version": VERSION if version is None else version,
                    "parameters": PARAMETERS if parameters is None else parameters})


def _valid_cached(h, signature, graph, require_current=True):
    if not isinstance(h, dict):
        return False
    if (not isinstance(h.get("version"), str) or h.get("version") not in READABLE_VERSIONS or h.get("graph_signature") != signature or
            not isinstance(h.get("parameters"), dict)):
        return False
    if require_current and (h.get("version") != VERSION or h.get("parameters") != PARAMETERS):
        return False
    unsigned = {k: v for k, v in h.items() if k != "content_signature"}
    if h.get("content_signature") != _digest(unsigned):
        return False
    # Cached content is addressed by its graph, including its index mapping.
    if h.get("index_signature") != _digest(graph.get("names", [])):
        return False
    try:
        partition_signature = _partition_signature(h["nodes"], graph["names"])
    except (KeyError, IndexError, TypeError):
        return False
    if (h.get("partition_signature") != partition_signature or
            h.get("structure_revision") != _revision(signature, h["index_signature"], partition_signature,
                                                      version=h["version"], parameters=h["parameters"])):
        return False
    return True


def validate_hierarchy(graph, require_current=True):
    """Read-only validation for consumers; fail instead of building on a request.

    Validate hashes, reference scope, complete parent/child partitions and exact
    edge aggregation. Consumers can call this once when a graph file is loaded.
    Producers keep require_current=True. Snapshot readers can use False to read
    a supported schema produced with previous parameters: its revision is still
    checked against its own saved version and parameters, never the new defaults.
    """
    signature, roots = _semantic_input(graph)
    h = graph.get("hierarchy")
    if not _valid_cached(h, signature, graph, require_current=require_current):
        raise ValueError("Hierarchy is missing, stale or has invalid signatures")
    count = len(graph["names"])
    try:
        nodes = {n["id"]: n for n in h["nodes"]}
        expected_roots = [f"r{i}" for i in sorted(roots)]
        if len(nodes) != len(h["nodes"]) or h["roots"] != expected_roots:
            raise ValueError("Hierarchy has duplicate nodes or inconsistent roots")
        if len(h["node_paths"]) != count:
            raise ValueError("Hierarchy path coverage is incomplete")
        accounted = set()
        for root_id, members in roots.items():
            rid = f"r{root_id}"
            root = nodes[rid]
            if (root["level"] != 1 or root["parent_id"] is not None or root["root_id"] != root_id or
                    root["members"] != sorted(members) or root["concept_count"] != len(members)):
                raise ValueError("Hierarchy root membership differs from graph")
            accounted.add(rid)
            expected_paths = {i: [rid] for i in members}
            child_members = []
            if len(set(root["children"])) != len(root["children"]):
                raise ValueError("Hierarchy repeats a child")
            for cid in root["children"]:
                child = nodes[cid]
                if (child["parent_id"] != rid or child["root_id"] != root_id or child["level"] != 2 or
                        child["children"] or not cid.startswith(rid + "/c")):
                    raise ValueError("Hierarchy child has an invalid parent or level")
                child_members.extend(child["members"])
                accounted.add(cid)
                for i in child["members"]:
                    expected_paths[i] = [rid, cid]
            if root["children"] and sorted(child_members) != sorted(members):
                raise ValueError("Hierarchy children must partition their root exactly")
            if any(h["node_paths"][i] != path for i, path in expected_paths.items()):
                raise ValueError("Hierarchy concept path does not match membership")
        if accounted != set(nodes):
            raise ValueError("Hierarchy contains unreachable nodes")
        for n in nodes.values():
            members = n["members"]
            if (n["concept_count"] != len(members) or len(members) != len(set(members)) or
                    any(not isinstance(i, int) or not 0 <= i < count for i in members) or
                    len(n["representatives"]) != len(set(n["representatives"])) or
                    not set(n["representatives"]).issubset(members)):
                raise ValueError("Hierarchy node counts or representatives are invalid")
        sums = collections.defaultdict(list)
        for a, b, weight, *_ in graph.get("ed", []):
            if a == b or weight <= 0:
                continue
            for level, slot in ((1, 0), (2, -1)):
                x, y = sorted((h["node_paths"][a][slot], h["node_paths"][b][slot]))
                if x != y:
                    sums[level, x, y].append(weight)
        expected_edges = [{"source": a, "target": b, "level": level,
                           "weight": round(math.fsum(sorted(weights)), 9)}
                          for (level, a, b), weights in sorted(sums.items())]
        if h["edges"] != expected_edges:
            raise ValueError("Hierarchy edge weights differ from concept graph")
        stats = h["stats"]
        if (stats["concepts"] != count or stats["root_count"] != len(roots) or
                stats["child_count"] != sum(n["level"] == 2 for n in nodes.values())):
            raise ValueError("Hierarchy summary counts are invalid")
    except (KeyError, TypeError, IndexError) as error:
        raise ValueError("Malformed hierarchy payload") from error
    return h


def _previous_children(previous):
    """[(root concept names, [non-residual child concept name sets])] of a published graph, or []."""
    try:
        h, names = previous["hierarchy"], previous["names"]
        nodes = {n["id"]: n for n in h["nodes"]}
        return [({names[i] for i in n["members"]},
                 [{names[i] for i in nodes[c]["members"]} for c in n.get("children", []) if not nodes[c].get("is_residual")])
                for n in h["nodes"] if n["level"] == 1]
    except (KeyError, TypeError, IndexError):
        return []


def _warm_children(sub, members, names, previous_roots, fresh_partition):
    """Children started from the matching previous root's children, or (None, quality)."""
    mset = {names[i] for i in members}
    best, overlap = None, 0.0
    for prev_members, kids in previous_roots:
        common = len(mset & prev_members)
        j = common / len(mset | prev_members) if common else 0.0
        if j > overlap:
            best, overlap = kids, j
    quality = {"previous_root_overlap": round(overlap, 6)}
    if best is None or overlap < link_warm.MIN_ROOT_OVERLAP or len(best) < PARAMETERS["min_substantive_children"]:
        quality["stop_reason"] = "no_previous_split_root"
        return None, quality
    by_name = {name: k for k, kid in enumerate(best) for name in kid}
    initial = {i: by_name[names[i]] for i in members if names[i] in by_name}
    order = sorted(members, key=lambda i: names[i])
    partition = link_warm.leiden(order, ((a, b, d["weight"]) for a, b, d in sub.edges(data=True)), initial)
    groups = [set(p) for p in partition if len(p) >= PARAMETERS["min_child_concepts"]]
    small = set().union(*(p for p in partition if len(p) < PARAMETERS["min_child_concepts"]))
    mod_warm = nx.community.modularity(sub, partition, weight="weight", resolution=PARAMETERS["resolution"])
    quality.update({"modularity": round(mod_warm, 6), "child_count": len(groups)})
    if fresh_partition is not None:
        mod_fresh = nx.community.modularity(sub, fresh_partition, weight="weight", resolution=PARAMETERS["resolution"])
        quality["fresh_modularity"] = round(mod_fresh, 6)
        if mod_fresh - mod_warm > link_warm.MAX_MODULARITY_GAP:
            quality["stop_reason"] = "fresh_split_better"
            return None, quality
    if len(groups) < PARAMETERS["min_substantive_children"] or mod_warm < PARAMETERS["min_modularity"]:
        quality["stop_reason"] = "warm_split_weak"
        return None, quality
    quality["stop_reason"] = None
    return (groups, small), quality


def ensure_hierarchy(graph, force=False, previous=None):
    """Return a deep copy with a current, bounded hierarchy; never mutate graph.

    The structure revision is independent of time, coordinates and display data.
    It includes the semantic graph, fixed algorithm version and parameters.
    A changed semantic graph, reordered index mapping or damaged cached payload
    regenerates the hierarchy instead of returning stale concept references.
    previous: the last published graph; its children seed the split of the root
    that continues each previous root (see link_warm).
    """
    signature, roots = _semantic_input(graph)
    result = copy.deepcopy(graph)
    if not force and _valid_cached(graph.get("hierarchy"), signature, graph):
        return result
    names = graph.get("names", [])
    G = nx.Graph()
    G.add_nodes_from(sorted(range(len(names)), key=lambda i: names[i]))
    grouped_edges = collections.defaultdict(list)
    for a, b, weight, *_ in graph.get("ed", []):
        if a != b and weight > 0:
            pair = tuple(sorted((a, b), key=lambda i: names[i]))
            grouped_edges[pair].append(weight)
    for (a, b), weights in sorted(grouped_edges.items(), key=lambda x: (names[x[0][0]], names[x[0][1]])):
        G.add_edge(a, b, weight=math.fsum(sorted(weights)))

    previous_roots = _previous_children(previous) if previous is not None else []
    nodes, paths, stop_counts = [], [[] for _ in names], collections.Counter()
    split_roots = residual_concepts = substantive_children = 0
    for root_id, members in sorted(roots.items()):
        members = sorted(members)
        rid = f"r{root_id}"
        root = {"id": rid, "parent_id": None, "root_id": root_id, "level": 1,
                "concept_count": len(members), "members": members,
                "representatives": _representatives(G, members, names), "children": [],
                "is_residual": False, "quality": _quality(G, members)}
        nodes.append(root)
        for i in members:
            paths[i] = [rid]
        reason = None
        method = "two_seed_stable_louvain"
        if len(members) < PARAMETERS["eligible_concepts"]:
            reason = "below_size_threshold"
        sub = G.subgraph(members)
        if reason is None and sub.size(weight="weight") <= 0:
            reason = "no_internal_edges"
        if reason is None:
            # Preserve the legacy filtered-view ordering for existing accepted
            # roots. The targeted ensemble below constructs its own canonical
            # parent graph and explicitly validates other node orders.
            partitions = [nx.community.louvain_communities(sub, weight="weight",
                          resolution=PARAMETERS["resolution"], seed=seed)
                          for seed in PARAMETERS["seeds"]]
            modularities = [nx.community.modularity(sub, p, weight="weight",
                            resolution=PARAMETERS["resolution"]) for p in partitions]
            stability = _ari(*partitions)
            root["quality"].update({"modularity_by_seed": [round(q, 6) for q in modularities],
                                   "seed_stability_ari": round(stability, 6),
                                   "candidate_child_counts": [len(p) for p in partitions]})
            ensemble_groups = None
            if len(members) >= PARAMETERS["large_root_ensemble"]["min_concepts"]:
                ensemble_groups, ensemble_residual, quality = _large_root_ensemble(G, members, names)
                root["quality"]["ensemble"] = quality
            if ensemble_groups is not None:
                groups, small = ensemble_groups, ensemble_residual
                method = "validated_large_root_ensemble"
            else:
                best = max(range(len(partitions)), key=lambda i: (modularities[i], -i))
                partition = partitions[best]
                groups = [set(p) for p in partition if len(p) >= PARAMETERS["min_child_concepts"]]
                small = set().union(*(p for p in partition if len(p) < PARAMETERS["min_child_concepts"]))
                if len(groups) < PARAMETERS["min_substantive_children"]:
                    reason = "fewer_than_two_substantive_children"
                elif min(modularities) < PARAMETERS["min_modularity"]:
                    reason = "weak_modularity"
                elif stability < PARAMETERS["min_seed_stability_ari"]:
                    reason = "unstable_across_seeds"
                    consensus_groups, consensus_residual, quality = _consensus_fallback(sub, partitions, names)
                    root["quality"]["consensus"] = quality
                    if consensus_groups is not None:
                        groups, small = consensus_groups, consensus_residual
                        reason = None
                        method = "validated_consensus_cores"
            if previous_roots:
                fresh_partition = ([set(g) for g in groups] + ([set(small)] if small else [])) if reason is None else None
                warm, quality = _warm_children(sub, members, names, previous_roots, fresh_partition)
                root["quality"]["warm_start"] = quality
                if warm is not None:
                    groups, small = warm
                    reason = None
                    method = "warm_start_leiden"
            if reason is None:
                groups.sort(key=lambda m: _partition_key(m, names))
                if small:
                    groups.append(small)
                split_roots += 1
                substantive_children += len(groups) - bool(small)
                residual_concepts += len(small)
                for ci, group in enumerate(groups):
                    cid = f"{rid}/c{ci}"
                    is_residual = bool(small) and group is groups[-1]
                    child = {"id": cid, "parent_id": rid, "root_id": root_id, "level": 2,
                             "concept_count": len(group), "members": sorted(group),
                             "representatives": _representatives(G, group, names), "children": [],
                             "is_residual": is_residual,
                             "method": method,
                             "source_seeds": [link_warm.SEED] if method == "warm_start_leiden" else PARAMETERS["seeds"] + ([101] if method == "validated_consensus_cores" else []),
                             "split_reason": ("residual_ambiguous_or_small_groups" if method == "validated_consensus_cores" else "residual_small_groups") if is_residual else "stable_modular_substructure",
                             "stop_reason": "maximum_depth", "quality": _quality(G, group)}
                    if method == "validated_large_root_ensemble":
                        settings = PARAMETERS["large_root_ensemble"]
                        child["source_seeds"] = settings["training_seeds"] + settings["heldout_seeds"]
                        if not is_residual:
                            child["quality"]["ensemble_boundary"] = root["quality"]["ensemble"]["local_boundaries"][ci]
                    nodes.append(child)
                    root["children"].append(cid)
                    for i in group:
                        paths[i].append(cid)
        root["split_reason"] = "stable_modular_substructure" if reason is None else "not_split"
        root["stop_reason"] = reason
        root["method"] = method if reason is None else None
        root["source_seeds"] = list(PARAMETERS["seeds"]) if "seed_stability_ari" in root["quality"] else []
        if "validation_ari" in root["quality"].get("consensus", {}):
            root["source_seeds"].append(PARAMETERS["consensus_fallback"]["validation_seed"])
        if "ensemble" in root["quality"]:
            settings = PARAMETERS["large_root_ensemble"]
            root["source_seeds"] = list(dict.fromkeys(root["source_seeds"] + settings["training_seeds"] + settings["heldout_seeds"]))
        if reason:
            stop_counts[reason] += 1

    weights_by_level = collections.defaultdict(list)
    for a, b, weight, *_ in graph.get("ed", []):
        if a == b or weight <= 0:
            continue
        if paths[a][0] != paths[b][0]:
            x, y = sorted((paths[a][0], paths[b][0]))
            weights_by_level[1, x, y].append(weight)
        if paths[a][-1] != paths[b][-1]:
            x, y = sorted((paths[a][-1], paths[b][-1]))
            weights_by_level[2, x, y].append(weight)
    edges = [{"source": a, "target": b, "level": level, "weight": round(math.fsum(sorted(ws)), 9)}
             for (level, a, b), ws in sorted(weights_by_level.items())]
    index_signature = _digest(names)
    partition_signature = _partition_signature(nodes, names)
    hierarchy = {"version": VERSION,
                 "structure_revision": _revision(signature, index_signature, partition_signature),
                 "graph_signature": signature, "index_signature": index_signature,
                 "partition_signature": partition_signature,
                 "parameters": copy.deepcopy(PARAMETERS),
                 "edge_definitions": {
                     "1": "raw edge-weight sum between distinct root communities",
                     "2": "raw edge-weight sum between distinct terminal communities; a terminal is a child of a split root or an unsplit root; includes cross-root edges",
                 },
                 "roots": [f"r{i}" for i in sorted(roots)], "nodes": nodes,
                 "node_paths": paths, "edges": edges,
                 "stats": {"concepts": len(names), "root_count": len(roots),
                           "split_root_count": split_roots,
                           "child_count": sum(n["level"] == 2 for n in nodes),
                           "substantive_child_count": substantive_children,
                           "residual_concepts": residual_concepts,
                           "stop_reasons": dict(sorted(stop_counts.items()))}}
    hierarchy["content_signature"] = _digest(hierarchy)
    result["hierarchy"] = hierarchy
    return result
