"""Display a complete concept cloud inside each accepted hierarchy branch.

Parent envelopes and their cross-parent relations are supplied by the existing
full-cloud layout. This module only packs exhaustive child clouds within those
envelopes. It never writes graph caches or reduces the concept/edge population.
"""
import copy

import numpy as np
from scipy.optimize import minimize
from scipy.sparse.csgraph import connected_components
from scipy.stats import spearmanr

from dashboard_layout import SEED, _metrics, apply_layout


VERSION = "cluster-hierarchy-layout-1.0"
HIERARCHY_VERSION = "cluster-hierarchy-1.0"
PARENT_FILL = .96


def _ring_start(radii, phase=0.):
    """A finite separated starting point, including disconnected siblings."""
    n = len(radii)
    angles = np.arange(n) * 2 * np.pi / n + phase
    points = np.column_stack((np.cos(angles), np.sin(angles)))
    a, b = np.triu_indices(n, 1)
    unit_distances = np.linalg.norm(points[a] - points[b], axis=1)
    scale = float(np.max((radii[a] + radii[b] + .025) / unit_distances))
    return points * scale


def _pack_children(weights, counts):
    """Pack size-aware clouds, using actual sibling edges to order neighbors.

The only optimization variables are sibling centers and the enclosing radius.
Concept-level coordinates are never subjected to an all-pairs force simulation.
All child envelopes fit the unit parent circle after a single common scale.
"""
    n = len(counts)
    if n == 1:
        return np.zeros((1, 2)), np.array([PARENT_FILL]), {
            "optimizer": "single-child", "fallback": False, "area_fraction": PARENT_FILL ** 2}
    radii = np.maximum(np.sqrt(counts / counts.sum()), .025)
    fractions = counts / counts.sum()
    a, b = np.triu_indices(n, 1)
    peak = float(weights.max())
    strength = np.log1p(weights) / np.log1p(peak) if peak > 0 else np.zeros_like(weights)
    component_count, component_labels = connected_components(weights > 0, directed=False)
    # Separate disconnected sibling components by an additional visible margin.
    gap = np.where(component_labels[a] == component_labels[b], .025, .065)
    minimum = radii[a] + radii[b] + gap
    target = minimum + .38 * (1 - strength[a, b])
    springs = .01 + (weights[a, b] / peak if peak > 0 else np.zeros(len(a)))
    springs /= springs.sum()

    anchors, strong, weak, significance = [], [], [], []
    for i in range(n):
        best = [j for j in np.argsort(-weights[i], kind="stable")
                if j != i and weights[i, j] > 0][:3]
        for j in best:
            for k in range(n):
                if k == i or weights[i, k] >= weights[i, j]:
                    continue
                anchors.append(i); strong.append(j); weak.append(k)
                significance.append((weights[i, j] - weights[i, k]) / max(peak, 1e-12))
    ii, jj, kk = [np.asarray(values, dtype=int) for values in (anchors, strong, weak)]
    significance = np.asarray(significance, dtype=float)
    if len(significance):
        significance /= significance.sum()

    def objective(flat):
        p, outer = flat[:-1].reshape(n, 2), flat[-1]
        delta = p[a] - p[b]
        distance = np.maximum(np.linalg.norm(delta, axis=1), 1e-12)
        residual = distance - target
        grad = np.zeros_like(p)
        force = (1.4 * springs * residual / distance)[:, None] * delta
        np.add.at(grad, a, force); np.add.at(grad, b, -force)
        loss = outer ** 2 + .7 * np.sum(springs * residual ** 2)
        if len(ii):
            ds, dw = p[ii] - p[jj], p[ii] - p[kk]
            ls = np.maximum(np.linalg.norm(ds, axis=1), 1e-12)
            lw = np.maximum(np.linalg.norm(dw, axis=1), 1e-12)
            # Compare center order: size differences remain a physical limit.
            violation = np.maximum(ls + .035 - lw, 0.)
            coefficient = 8 * significance * violation
            fs, fw = coefficient[:, None] * ds / ls[:, None], coefficient[:, None] * dw / lw[:, None]
            np.add.at(grad, ii, fs - fw)
            np.add.at(grad, jj, -fs); np.add.at(grad, kk, fw)
            loss += 4 * np.sum(significance * violation ** 2)
        return float(loss), np.append(grad.ravel(), 2 * outer)

    def constraint(flat):
        p, outer = flat[:-1].reshape(n, 2), flat[-1]
        return np.concatenate((np.sum((p[a] - p[b]) ** 2, axis=1) - minimum ** 2,
                               outer - radii - np.linalg.norm(p, axis=1)))

    def constraint_jac(flat):
        p = flat[:-1].reshape(n, 2)
        jac = np.zeros((len(a) + n, 2 * n + 1))
        delta = 2 * (p[a] - p[b])
        rows = np.arange(len(a))
        for axis in range(2):
            jac[rows, 2 * a + axis] = delta[:, axis]
            jac[rows, 2 * b + axis] = -delta[:, axis]
            jac[len(a) + np.arange(n), 2 * np.arange(n) + axis] = (
                -p[:, axis] / np.maximum(np.linalg.norm(p, axis=1), 1e-12))
        jac[len(a):, -1] = 1
        return jac

    def center_constraint(flat):
        return np.sum(flat[:-1].reshape(n, 2) * fractions[:, None], axis=0)

    center_jac = np.zeros((2, 2 * n + 1))
    center_jac[0, 0:-1:2] = fractions
    center_jac[1, 1:-1:2] = fractions

    targets = np.zeros((n, n)); targets[a, b] = targets[b, a] = target
    centering = np.eye(n) - np.ones((n, n)) / n
    values, vectors = np.linalg.eigh(-.5 * centering @ targets ** 2 @ centering)
    order = np.argsort(values)[::-1][:2]
    mds = vectors[:, order] * np.sqrt(np.maximum(values[order], 1e-8))
    rng = np.random.default_rng(SEED)
    starts = [mds, _ring_start(radii), rng.normal(0, .7, (n, 2))]
    candidates = []
    for start in starts:
        start = start + rng.normal(0, 1e-6, (n, 2))
        start -= np.sum(start * fractions[:, None], axis=0)
        distances = np.maximum(np.linalg.norm(start[a] - start[b], axis=1), 1e-12)
        start *= max(1., float(np.max(minimum / distances)) * 1.001)
        outer = float(np.max(np.linalg.norm(start, axis=1) + radii)) + .001
        result = minimize(objective, np.append(start.ravel(), outer), jac=True, method="SLSQP",
                          constraints=[{"type": "ineq", "fun": constraint, "jac": constraint_jac},
                                       {"type": "eq", "fun": center_constraint,
                                        "jac": lambda flat: center_jac}],
                          bounds=[(None, None)] * (2 * n) + [(float(radii.max()), None)],
                          options={"maxiter": 500, "ftol": 1e-10})
        if (result.success and np.isfinite(result.x).all()
                and float(np.min(constraint(result.x))) >= -1e-7
                and float(np.linalg.norm(center_constraint(result.x))) <= 1e-7):
            candidates.append((objective(result.x)[0], result.x))
    fallback = not candidates
    if fallback:
        positions = _ring_start(radii)
        # The fallback obeys the stronger disconnected-component margin too.
        distances = np.linalg.norm(positions[a] - positions[b], axis=1)
        positions *= max(1., float(np.max(minimum / distances)))
        positions -= np.sum(positions * fractions[:, None], axis=0)
        outer = float(np.max(np.linalg.norm(positions, axis=1) + radii))
    else:
        flat = min(candidates, key=lambda item: item[0])[1]
        positions, outer = flat[:-1].reshape(n, 2), float(flat[-1])
    # Keep the actual concept centroid at its existing parent center too.
    positions -= np.sum(positions * fractions[:, None], axis=0)
    # Never depend on optimizer tolerance for the final enclosing circle.
    outer = max(outer, float(np.max(np.linalg.norm(positions, axis=1) + radii)))
    scale = PARENT_FILL / outer
    positions, radii = positions * scale, radii * scale
    metrics = _metrics(weights, positions, radii)
    positive = weights[a, b] > 0
    gap_correlation = None
    if np.count_nonzero(positive) > 2 and np.ptp(weights[a, b][positive]) > 0:
        gaps = np.linalg.norm(positions[a] - positions[b], axis=1) - radii[a] - radii[b]
        correlation = float(spearmanr(weights[a, b][positive], gaps[positive]).statistic)
        if np.isfinite(correlation):
            gap_correlation = correlation
    metrics["positive_edge_weight_gap_spearman"] = gap_correlation
    return positions, radii, {
        "optimizer": "separated-ring-fallback" if fallback else "compact constrained sibling packing",
        "fallback": fallback, "components": int(component_count),
        "area_fraction": float(np.sum(radii ** 2)),
        "metrics": metrics}


def _shape(coordinates):
    """Keep every original child-relative coordinate; resolve coincident data."""
    center = coordinates.mean(axis=0)
    shape = coordinates - center
    radius = float(np.linalg.norm(shape, axis=1).max())
    if len(coordinates) > 1 and radius <= 1e-12:
        # Coincident input otherwise renders many concepts as one visible dot.
        ordinal = np.arange(len(coordinates))
        angles = ordinal * np.pi * (3 - np.sqrt(5))
        radial = np.sqrt((ordinal + .5) / len(coordinates))
        shape = np.column_stack((radial * np.cos(angles), radial * np.sin(angles)))
        shape -= shape.mean(axis=0)
        radius = float(np.linalg.norm(shape, axis=1).max())
        return shape, center, radius, "deterministic_disk_for_coincident_source"
    return shape, center, radius, "uniform_positive_scale_and_translation_within_child"


def apply_hierarchy_layout(data):
    """Return a complete, immutable-source hierarchy display layout.

Call ``ensure_hierarchy`` before this function. Child members must exhaustively
partition their existing root; malformed hierarchy is rejected instead of
silently dropping concepts or giving them an ambiguous visible parent.
"""
    hierarchy = data.get("hierarchy")
    if not isinstance(hierarchy, dict) or hierarchy.get("version") != HIERARCHY_VERSION:
        raise ValueError("Expected cluster-hierarchy-1.0; run ensure_hierarchy before layout")
    out = apply_layout(data)
    layout = out["layout"]
    layout["parent_version"], layout["version"] = layout["version"], VERSION
    layout["structure_revision"] = hierarchy.get("structure_revision")
    layout["subclusters"], layout["hierarchy_diagnostics"] = [], []
    layout["node_geometry"] = "complete_parent_clouds_with_exhaustive_separated_child_clouds"
    layout["child_radius_model"] = "sqrt(child_members / parent_members), compact packed inside 0.96 parent radius"
    nodes = data.get("nd", [])
    tree = {row["id"]: row for row in hierarchy.get("nodes", [])}
    if len(tree) != len(hierarchy.get("nodes", [])):
        raise ValueError("Duplicate hierarchy node IDs")
    parents = {row["id"]: row for row in layout["clusters"]}
    for root_id in hierarchy.get("roots", []):
        root = tree[root_id]
        child_ids = root.get("children", [])
        if not child_ids:
            continue
        parent_id = root["root_id"]
        parent = parents[parent_id]
        children = [tree[child_id] for child_id in child_ids]
        members = [child["members"] for child in children]
        flattened = [index for group in members for index in group]
        actual_members = {i for i, row in enumerate(nodes) if row[1] == parent_id}
        if (not all(members) or len(flattened) != len(set(flattened))
                or set(flattened) != actual_members
                or set(root["members"]) != actual_members
                or any(child.get("parent_id") != root_id or child.get("root_id") != parent_id
                       for child in children)):
            raise ValueError("Hierarchy children must be a nonempty exhaustive partition of their parent")
        membership = {index: i for i, group in enumerate(members) for index in group}
        weights = np.zeros((len(children), len(children)))
        for edge in data.get("ed", []):
            a, b, weight = edge[:3]
            if a not in membership or b not in membership or not np.isfinite(weight) or weight <= 0:
                continue
            ca, cb = membership[a], membership[b]
            if ca != cb:
                weights[ca, cb] += float(weight); weights[cb, ca] += float(weight)
        positions, radii, diagnostics = _pack_children(weights, np.array([len(group) for group in members]))
        parent_center = np.array([parent["x"], parent["y"]])
        positions = positions * parent["radius"] + parent_center
        radii = radii * parent["radius"]
        for i, child in enumerate(children):
            indices = members[i]
            source = np.asarray([nodes[index][3:5] for index in indices], dtype=float)
            if not np.isfinite(source).all():
                raise ValueError("Non-finite source coordinates in hierarchy child")
            shape, center, source_radius, geometry = _shape(source)
            scale = float(radii[i] / source_radius) if source_radius > 1e-12 else 1.
            transformed = shape * scale + positions[i]
            for index, xy in zip(indices, transformed):
                out["nd"][index][3:5] = xy.tolist()
            layout["subclusters"].append({
                "id": child["id"], "parent_id": root_id, "root_id": parent_id, "level": 2,
                "x": float(positions[i, 0]), "y": float(positions[i, 1]), "radius": float(radii[i]),
                "concept_count": len(indices), "representatives": copy.deepcopy(child.get("representatives", [])),
                "is_residual": bool(child.get("is_residual", False)), "source_center": center.tolist(),
                "source_radius": source_radius, "scale": scale, "node_geometry": geometry})
        layout["hierarchy_diagnostics"].append({"parent_id": root_id, "root_id": parent_id,
                                                 "children": len(children), **diagnostics})
    return out
