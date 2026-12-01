"""Link clusters that start from the previous generation instead of from scratch.

Roots (analyze.py) and children (hierarchy.py) run Leiden with the modularity
objective (RBConfiguration, resolution 1.0), initialised from the previous
generation's membership: known concepts start in their old group, new concepts
start alone. Leiden then moves concepts only where modularity improves, so a
small change in the notes changes the partition a little instead of reshuffling
it. The fresh partition is still computed every time: when it beats the warm one
by more than MAX_MODULARITY_GAP, or the last fresh clustering is FRESH_DAYS old,
the fresh partition is used and the clock restarts.
"""
from __future__ import annotations

import collections
import time

import networkx as nx

MAX_MODULARITY_GAP = 0.02   # fresh must beat warm by more than this to replace it
FRESH_DAYS = 30             # at most this long between from-scratch clusterings
MIN_ROOT_OVERLAP = 0.5      # a current root continues a previous root at this concept overlap
SEED = 42
PARAMETERS = {"method": "leiden_rbconfiguration_from_previous", "resolution": 1.0, "seed": SEED,
              "max_modularity_gap": MAX_MODULARITY_GAP, "fresh_days": FRESH_DAYS, "min_root_overlap": MIN_ROOT_OVERLAP}


def leiden(nodes, edges, initial=None, seed=SEED, resolution=1.0):
    """nodes: ordered list; edges: (a, b, weight); initial: {node: label}. Returns a list of sets."""
    import igraph as ig
    import leidenalg as la
    pos = {n: i for i, n in enumerate(nodes)}
    pairs = [(pos[a], pos[b], float(w)) for a, b, w in edges if a in pos and b in pos and a != b]
    g = ig.Graph(n=len(nodes), edges=[(a, b) for a, b, _ in pairs], directed=False)
    g.es["weight"] = [w for _, _, w in pairs]
    membership = None
    if initial:
        labels, membership = {}, []
        for n in nodes:
            key = ("old", initial[n]) if n in initial else ("new", n)
            membership.append(labels.setdefault(key, len(labels)))
    part = la.find_partition(g, la.RBConfigurationVertexPartition, weights="weight", resolution_parameter=resolution,
                             initial_membership=membership, seed=seed, n_iterations=-1)
    groups = collections.defaultdict(set)
    for i, m in enumerate(part.membership):
        groups[m].add(nodes[i])
    return list(groups.values())


def fresh_days_from_config(path):
    """Runtime config graph.link_fresh_days (whole days, at least 1); FRESH_DAYS when absent or invalid."""
    try:
        import yaml
        value = int(((yaml.safe_load(open(path, encoding="utf-8")) or {}).get("graph") or {}).get("link_fresh_days", FRESH_DAYS))
        return value if value >= 1 else FRESH_DAYS
    except Exception:
        return FRESH_DAYS


def modularity(G, partition):
    return nx.community.modularity(G, partition, weight="weight", resolution=1.0)


def previous_roots(previous):
    """{concept name: previous root id} from a published graph, or {}."""
    try:
        return {name: row[1] for name, row in zip(previous["names"], previous["nd"])}
    except (KeyError, TypeError, IndexError):
        return {}


def choose_roots(G, fresh, previous=None, now=None, force_fresh=False, fresh_days=FRESH_DAYS):
    """Pick warm or fresh root communities. Returns (communities sorted by size, info for graph.stats)."""
    now = time.time() if now is None else now
    mod_fresh = modularity(G, fresh)
    info = {"parameters": {**PARAMETERS, "fresh_days": fresh_days}, "modularity_fresh": round(mod_fresh, 6)}
    prev_info = ((previous or {}).get("stats") or {}).get("link_clusters") or {}
    fresh_at = prev_info.get("fresh_at")
    init = {n: r for n, r in previous_roots(previous).items() if n in G} if previous else {}
    reason = None
    if force_fresh:
        reason = "forced"
    elif not init:
        reason = "no_previous"
    elif not isinstance(fresh_at, (int, float)) or now - fresh_at >= fresh_days * 86400:
        reason = "periodic"
    if reason is None:
        nodes = sorted(G.nodes())
        warm = leiden(nodes, ((a, b, d["weight"]) for a, b, d in G.edges(data=True)), init)
        mod_warm = modularity(G, warm)
        info["modularity_warm"] = round(mod_warm, 6)
        if mod_fresh - mod_warm > MAX_MODULARITY_GAP:
            reason = "quality"
        else:
            info.update(method="warm", fresh_at=fresh_at)
            return sorted(warm, key=lambda c: (-len(c), min(c))), info
    info.update(method="fresh", fresh_reason=reason, fresh_at=now)
    return fresh, info
