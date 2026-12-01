"""Deterministic full-concept cloud layout using cross-cluster relations."""
import copy
from collections import Counter

import numpy as np
from scipy.optimize import minimize
from scipy.sparse.csgraph import connected_components
from scipy.stats import spearmanr

VERSION = "cluster-cloud-3.0"
SEED = 7


def _distances(positions):
    return np.linalg.norm(positions[:, None, :] - positions[None, :, :], axis=2)


def _metrics(weights, positions, radii):
    """Top-3 recall and weighted strong/weak inversions across all clusters.

    Compare a cluster's top-3 positive neighbors with every lower-weight
    neighbor, including absent edges. Equal weights impose no distance order.
    """
    n = len(weights)
    d = _distances(positions)
    hits, wanted, hit_weight, total_weight = 0, 0, 0., 0.
    inverted, comparisons = 0., 0.
    positive_inverted, positive_comparisons = 0., 0.
    for i in range(n):
        ordered = [j for j in np.argsort(-weights[i], kind="stable")
                   if j != i and weights[i, j] > 0][:3]
        if not ordered:
            continue
        closest = set([j for j in np.argsort(d[i], kind="stable") if j != i][:len(ordered)])
        for j in ordered:
            wanted += 1
            hits += j in closest
            total_weight += weights[i, j]
            hit_weight += weights[i, j] * (j in closest)
            for k in range(n):
                if k == i or weights[i, k] >= weights[i, j]:
                    continue
                significance = weights[i, j] - weights[i, k]
                comparisons += significance
                inverted += significance * (d[i, j] > d[i, k] + 1e-9)
                if weights[i, k] > 0:
                    positive_comparisons += significance
                    positive_inverted += significance * (d[i, j] > d[i, k] + 1e-9)
    a, b = np.triu_indices(n, 1)
    positive = weights[a, b] > 0
    corr = None
    if np.count_nonzero(positive) > 2 and np.ptp(weights[a, b][positive]) > 0:
        corr = float(spearmanr(weights[a, b][positive], d[a, b][positive]).statistic)
        if not np.isfinite(corr):
            corr = None
    clearance = d[a, b] - radii[a] - radii[b]
    return {"top3_hits": int(hits), "top3_total": int(wanted),
            "top3_hit_rate": float(hits / wanted) if wanted else None,
            "top3_weighted_hit_rate": float(hit_weight / total_weight) if total_weight else None,
            "weighted_inversion_rate": float(inverted / comparisons) if comparisons else None,
            "positive_neighbor_weighted_inversion_rate":
                float(positive_inverted / positive_comparisons) if positive_comparisons else None,
            "positive_edge_weight_distance_spearman": corr,
            "overlapping_pairs": int(np.count_nonzero(clearance < -1e-6)),
            "minimum_clearance": float(clearance.min()) if len(clearance) else None}


def _component_layout(weights, radii):
    """Optimize weight-derived stress and explicit top-neighbor ordering.

    All three deterministic starts use identical loss/parameters; smallest final
    loss wins. No cluster IDs, names, colors or selected examples enter the loss.
    """
    n = len(weights)
    if n == 1:
        return np.zeros((1, 2))
    a, b = np.triu_indices(n, 1)
    strength = np.log1p(weights) / np.log1p(weights.max())
    target = .32 + 1.35 * (1 - strength[a, b]) ** 1.2
    # Connection volume weights stress; a small background prevents absent-edge
    # pairs collapsing without letting their large count dominate strong links.
    springs = .002 + weights[a, b] / weights.max()
    springs /= springs.sum()
    minimum = radii[a] + radii[b] + .035

    anchors, strong, weak, margins, ranking_weights = [], [], [], [], []
    for i in range(n):
        best = [j for j in np.argsort(-weights[i], kind="stable")
                if j != i and weights[i, j] > 0][:3]
        rows = []
        for j in best:
            for k in range(n):
                if k == i or weights[i, k] >= weights[i, j]:
                    continue
                difference = strength[i, j] - strength[i, k]
                rows.append((i, j, k, .035 + .14 * difference,
                             difference / max(strength[i, j], 1e-12)))
        total = sum(row[4] for row in rows)
        for i_, j, k, margin, weight in rows:
            anchors.append(i_); strong.append(j); weak.append(k)
            margins.append(margin)
            # Normalize triplet count per anchor, then weight by observed
            # connection volume. Numerous tiny satellites must not collectively
            # push the strongly connected core apart to satisfy weak links.
            ranking_weights.append(weight / total * weights[i].sum() / weights.sum())
    ii, jj, kk = (np.array(rows, dtype=int) for rows in (anchors, strong, weak))
    margin = np.array(margins)
    ranking_weights = np.array(ranking_weights)

    def objective(flat):
        p = flat.reshape(n, 2)
        delta = p[a] - p[b]
        distance = np.maximum(np.linalg.norm(delta, axis=1), 1e-12)
        residual = distance - target
        grad = np.zeros_like(p)
        force = (2 * springs * residual / distance)[:, None] * delta
        np.add.at(grad, a, force); np.add.at(grad, b, -force)
        loss = float(np.sum(springs * residual ** 2))
        if len(ii):
            ds, dw = p[ii] - p[jj], p[ii] - p[kk]
            ls = np.maximum(np.linalg.norm(ds, axis=1), 1e-12)
            lw = np.maximum(np.linalg.norm(dw, axis=1), 1e-12)
            violation = np.maximum(ls + margin - lw, 0)
            coefficient = 12 * ranking_weights * violation
            fs = coefficient[:, None] * ds / ls[:, None]
            fw = coefficient[:, None] * dw / lw[:, None]
            np.add.at(grad, ii, fs - fw)
            np.add.at(grad, jj, -fs); np.add.at(grad, kk, fw)
            loss += float(6 * np.sum(ranking_weights * violation ** 2))
        center = p.mean(axis=0)
        loss += .01 * float(center @ center)
        grad += .02 * center / n
        return loss, grad.ravel()

    def constraint(flat):
        p = flat.reshape(n, 2)
        return np.sum((p[a] - p[b]) ** 2, axis=1) - minimum ** 2

    def constraint_jac(flat):
        p = flat.reshape(n, 2)
        delta = 2 * (p[a] - p[b])
        jac = np.zeros((len(a), n, 2))
        rows = np.arange(len(a))
        jac[rows, a] = delta; jac[rows, b] = -delta
        return jac.reshape(len(a), -1)

    # Classical distance scaling gives a relation-derived initial placement.
    targets = np.zeros((n, n)); targets[a, b] = targets[b, a] = target
    centering = np.eye(n) - np.ones((n, n)) / n
    eigvals, eigvecs = np.linalg.eigh(-.5 * centering @ targets ** 2 @ centering)
    order = np.argsort(eigvals)[::-1][:2]
    mds = eigvecs[:, order] * np.sqrt(np.maximum(eigvals[order], 1e-8))
    rng = np.random.default_rng(SEED)
    angle = np.arange(n) * 2 * np.pi / n
    starts = [mds, np.column_stack((np.cos(angle), np.sin(angle))),
              rng.normal(0, .65, (n, 2))]
    results = []
    for start in starts:
        result = minimize(objective, (start + rng.normal(0, 1e-5, (n, 2))).ravel(),
                          jac=True, method="SLSQP",
                          constraints={"type": "ineq", "fun": constraint, "jac": constraint_jac},
                          options={"maxiter": 900, "ftol": 1e-10})
        if result.success and np.all(np.isfinite(result.x)) and np.min(constraint(result.x)) >= -1e-7:
            results.append((objective(result.x)[0], result.x.reshape(n, 2)))
    if not results:
        raise RuntimeError("Cluster cloud layout could not find separated finite coordinates")
    positions = min(results, key=lambda item: item[0])[1]
    positions -= positions.mean(axis=0)
    # Canonical orientation follows weighted degree, not old cloud coordinates.
    importance = np.argsort(-weights.sum(axis=1), kind="stable")
    pivot = next((int(i) for i in importance if np.linalg.norm(positions[i]) > 1e-8), 0)
    theta = -np.pi / 2 - np.arctan2(positions[pivot, 1], positions[pivot, 0])
    rot = np.array([[np.cos(theta), -np.sin(theta)], [np.sin(theta), np.cos(theta)]])
    positions = positions @ rot.T
    side = next((int(i) for i in importance if abs(positions[i, 0]) > 1e-8), 0)
    if positions[side, 0] < 0:
        positions[:, 0] *= -1
    return positions


def apply_layout(data):
    """Return display coordinates for every concept without modifying the input.

    Each original cluster cloud receives one positive uniform scale and translation;
    internal geometry, all concepts, edges and non-coordinate metadata are retained.
    Full cloud envelopes constrain the relation-driven cluster-center optimization.
    Affinity uses raw cross-cluster weight; density is auxiliary metadata only.
    """
    out = copy.deepcopy(data)
    nodes = data.get("nd", [])
    ids = sorted({row[1] for row in nodes})
    if not ids:
        out["layout"] = {"version": VERSION, "clusters": [], "edges": [], "components": []}
        return out
    ix = {cid: i for i, cid in enumerate(ids)}
    sizes = Counter(row[1] for row in nodes)
    counts = np.array([sizes[cid] for cid in ids])
    # A capped square-root size rule preserves more area for dense clusters.
    # This radius encloses the full cloud, never a quantile or clipped subset.
    radii = .055 + .20 * np.sqrt(counts / counts.max())
    original = np.array([row[3:5] for row in nodes], dtype=float)
    member_indices = [np.array([i for i, row in enumerate(nodes) if row[1] == cid]) for cid in ids]
    original_centers = np.array([original[rows].mean(axis=0) for rows in member_indices])
    original_radii = np.array([np.linalg.norm(original[rows] - original_centers[i], axis=1).max()
                               for i, rows in enumerate(member_indices)])
    scales = np.divide(radii, original_radii, out=np.ones_like(radii), where=original_radii > 1e-12)
    weights = np.zeros((len(ids), len(ids)))
    for edge in data.get("ed", []):
        a, b, weight = edge[:3]
        ca, cb = ix[nodes[a][1]], ix[nodes[b][1]]
        if ca != cb and np.isfinite(weight) and weight > 0:
            weights[ca, cb] += float(weight)
            weights[cb, ca] += float(weight)
    peak = max(float(weights.max()), 1e-12)
    edges = [{"source": ids[a], "target": ids[b], "weight": float(weights[a, b]),
              "affinity": float(weights[a, b] / peak),
              "density": float(weights[a, b] / np.sqrt(counts[a] * counts[b]))}
             for a, b in zip(*np.triu_indices(len(ids), 1)) if weights[a, b] > 0]
    total_components, labels = connected_components(weights > 0, directed=False)
    groups = [np.flatnonzero(labels == label) for label in range(total_components)]
    groups.sort(key=lambda rows: (-int(counts[rows].sum()), int(rows[0])))
    positions = np.zeros((len(ids), 2))
    component_ids = np.zeros(len(ids), dtype=int)
    components, next_x = [], 0.
    # Disconnected components are separate packs; distance across packs has no
    # semantic interpretation. Isolates never fill the connected core's gaps.
    singleton_groups = []
    for rows in groups:
        if len(rows) == 1:
            singleton_groups.append(rows)
            continue
        local = _component_layout(weights[np.ix_(rows, rows)], radii[rows])
        xmin = float(np.min(local[:, 0] - radii[rows]))
        local[:, 0] += next_x - xmin
        positions[rows] = local
        cid = len(components)
        component_ids[rows] = cid
        components.append({"id": cid, "clusters": [ids[i] for i in rows], "isolated": False})
        next_x = float(np.max(local[:, 0] + radii[rows])) + .65
    if singleton_groups:
        step = max(.25, float(radii.max()) * 2 + .06)
        columns = max(1, int(np.ceil(np.sqrt(len(singleton_groups)))))
        for index, rows in enumerate(singleton_groups):
            row = int(rows[0])
            positions[row] = [next_x + (index % columns) * step,
                              (index // columns) * step - (int(np.ceil(len(singleton_groups) / columns)) - 1) * step / 2]
            cid = len(components)
            component_ids[row] = cid
            components.append({"id": cid, "clusters": [ids[row]], "isolated": True})
    positions -= (positions.min(axis=0) + positions.max(axis=0)) / 2
    for i, rows in enumerate(member_indices):
        transformed = (original[rows] - original_centers[i]) * scales[i] + positions[i]
        for j, xy in zip(rows, transformed):
            out["nd"][int(j)][3:5] = xy.tolist()
    out["layout"] = {"version": VERSION, "seed": SEED,
                     "radius_model": "0.055 + 0.20 * sqrt(member_count / maximum_member_count)",
                     "node_geometry": "uniform_positive_scale_and_translation_per_cluster",
                     "optimizer": "successful feasible SLSQP; minimum loss of three deterministic starts",
                     "weight_transform": "log1p(raw_cross_cluster_weight)",
                     "affinity_definition": "raw_cross_cluster_weight / maximum_pair_weight",
                     "distance_scope": "within_connected_component",
                     "clusters": [{"id": cid, "x": float(positions[i, 0]),
                                   "y": float(positions[i, 1]), "radius": float(radii[i]),
                                   "scale": float(scales[i]), "source_radius": float(original_radii[i]),
                                   "source_center": original_centers[i].tolist(),
                                   "component": int(component_ids[i]),
                                   "isolated": bool(weights[i].sum() == 0)}
                                  for i, cid in enumerate(ids)],
                     "edges": edges, "components": components,
                     "diagnostics": _metrics(weights, positions, radii)}
    return out
