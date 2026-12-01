"""Compare full concept-cloud display coordinates without modifying source files.

Read a complete graph JSON. Optionally use a previously generated Dashboard HTML
from the same graph as baseline; otherwise use original graph cluster centroids.
Write one explicitly named JSON report; never overwrite an existing report.
"""
import argparse
import copy
import hashlib
import json
from pathlib import Path
import re
import time

import numpy as np

from dashboard_layout import VERSION, _metrics, apply_layout


def _sha(raw):
    return hashlib.sha256(raw).hexdigest()


def _html_data(raw):
    match = re.search(r'<script\b(?=[^>]*\bid=["\']DATA["\'])(?=[^>]*\btype=["\']application/json["\'])[^>]*>(.*?)</script>',
                      raw.decode("utf-8"), re.S)
    if not match:
        raise ValueError("Baseline HTML does not contain the DATA JSON script")
    return json.loads(match.group(1))


def _same_graph(graph, baseline):
    # Coordinates and layout/audit are display-only; all semantic graph fields
    # must be identical. A newer graph cannot be scored against an older HTML.
    for key in ["built", "stats", "names", "ed", "comms", "bridges", "evo", "folders"]:
        if graph.get(key) != baseline.get(key):
            raise ValueError(f"Baseline graph mismatch in {key}; use matching snapshot or omit --baseline-html")
    old_nd, new_nd = baseline.get("nd", []), graph.get("nd", [])
    if len(old_nd) != len(new_nd) or any(a[:3] != b[:3] or a[5:] != b[5:]
                                       for a, b in zip(old_nd, new_nd)):
        raise ValueError("Baseline cluster membership or concept metadata differs")


def _centroids(data, ids):
    nodes = data["nd"]
    clusters = []
    for cid in ids:
        points = np.array([row[3:5] for row in nodes if row[1] == cid], dtype=float)
        center = points.mean(axis=0)
        radius = float(np.linalg.norm(points - center, axis=1).max())
        clusters.append({"id": cid, "x": float(center[0]), "y": float(center[1]), "radius": radius})
    return clusters


def _coordinates(clusters, ids):
    lookup = {row["id"]: row for row in clusters}
    if set(lookup) != set(ids) or len(clusters) != len(ids):
        raise ValueError("Baseline layout IDs do not match graph clusters")
    positions = np.array([[lookup[cid]["x"], lookup[cid]["y"]] for cid in ids], dtype=float)
    radii = np.array([lookup[cid]["radius"] for cid in ids], dtype=float)
    if not np.all(np.isfinite(positions)) or not np.all(np.isfinite(radii)) or np.any(radii < 0):
        raise ValueError("Baseline layout has non-finite coordinates or invalid radii")
    return positions, radii


def _validate_cloud_geometry(graph, result):
    """Verify all original concepts survived one uniform scale and translation."""
    _same_graph(graph, result)
    if any(result[key] != value for key, value in graph.items() if key not in {"nd", "layout"}):
        raise AssertionError("Layout changed non-coordinate graph data")
    maximum_affine_error, maximum_centroid_error, maximum_extent_excess = 0., 0., 0.
    scales = []
    for cluster in result["layout"]["clusters"]:
        cid = cluster["id"]
        source = np.array([row[3:5] for row in graph["nd"] if row[1] == cid], dtype=float)
        transformed = np.array([row[3:5] for row in result["nd"] if row[1] == cid], dtype=float)
        scale = float(cluster["scale"])
        if not np.isfinite(scale) or scale <= 0:
            raise AssertionError("Cluster scale must be finite and positive")
        center = np.array([cluster["x"], cluster["y"]])
        source_center = source.mean(axis=0)
        if not np.allclose(source_center, cluster["source_center"], rtol=0, atol=1e-9):
            raise AssertionError("Source centroid metadata differs from original concepts")
        expected = (source - source_center) * scale + center
        affine_error = float(np.max(np.abs(transformed - expected)))
        centroid_error = float(np.max(np.abs(transformed.mean(axis=0) - center)))
        extent_excess = float(np.linalg.norm(transformed - center, axis=1).max() - cluster["radius"])
        if affine_error > 1e-9 or centroid_error > 1e-9 or extent_excess > 1e-9:
            raise AssertionError("Cloud geometry, center or complete extent was not preserved")
        maximum_affine_error = max(maximum_affine_error, affine_error)
        maximum_centroid_error = max(maximum_centroid_error, centroid_error)
        maximum_extent_excess = max(maximum_extent_excess, extent_excess)
        scales.append(scale)
    return {"concepts_preserved": len(result["nd"]),
            "non_coordinate_graph_fields_unchanged": True,
            "uniform_positive_scale_and_translation": True,
            "complete_cloud_extents_contained": True,
            "maximum_affine_error": maximum_affine_error,
            "maximum_centroid_error": maximum_centroid_error,
            "maximum_extent_excess": maximum_extent_excess,
            "minimum_scale": min(scales), "maximum_scale": max(scales)}


def evaluate(graph, baseline=None):
    """Return a JSON-compatible report from decoded inputs."""
    if baseline is not None:
        _same_graph(graph, baseline)
    input_before = copy.deepcopy(graph)
    started = time.monotonic()
    result = apply_layout(graph)
    elapsed = time.monotonic() - started
    if graph != input_before:
        raise AssertionError("Layout modified source graph object")
    layout = result["layout"]
    ids = [row["id"] for row in layout["clusters"]]
    if not ids:
        raise ValueError("Graph has no cluster nodes to evaluate")
    geometry = _validate_cloud_geometry(graph, result)
    ix = {cid: i for i, cid in enumerate(ids)}
    weights = np.zeros((len(ids), len(ids)))
    for edge in layout["edges"]:
        a, b = ix[edge["source"]], ix[edge["target"]]
        weights[a, b] = weights[b, a] = edge["weight"]
    if baseline is not None and baseline.get("layout", {}).get("clusters"):
        old_clusters = baseline["layout"]["clusters"]
        baseline_version = baseline["layout"].get("version", "unversioned-html-layout")
        baseline_kind = "matching_dashboard_layout"
    else:
        old_clusters = _centroids(baseline if baseline is not None else graph, ids)
        baseline_version = "legacy-graph-coordinates"
        baseline_kind = "concept_cluster_centroids"
    old_pos, old_radii = _coordinates(old_clusters, ids)
    layout_pos, new_radii = _coordinates(layout["clusters"], ids)
    new_pos, actual_radii = _coordinates(_centroids(result, ids), ids)
    if not np.allclose(new_pos, layout_pos, rtol=0, atol=1e-9) or np.any(actual_radii > new_radii + 1e-9):
        raise AssertionError("Actual displayed concepts exceed declared cloud envelopes")
    old_metrics = _metrics(weights, old_pos, old_radii)
    new_metrics = _metrics(weights, new_pos, new_radii)
    dist_old = np.linalg.norm(old_pos[:, None] - old_pos[None, :], axis=2)
    dist_new = np.linalg.norm(new_pos[:, None] - new_pos[None, :], axis=2)
    details = []
    for i, cid in enumerate(ids):
        strong = [int(j) for j in np.argsort(-weights[i], kind="stable")
                  if j != i and weights[i, j] > 0][:3]
        old_order = [int(j) for j in np.argsort(dist_old[i], kind="stable") if j != i]
        new_order = [int(j) for j in np.argsort(dist_new[i], kind="stable") if j != i]
        details.append({"cluster": cid, "strongest_neighbors": [ids[j] for j in strong],
                        "baseline_nearest3": [ids[j] for j in old_order[:3]],
                        "candidate_nearest3": [ids[j] for j in new_order[:3]],
                        "strongest_neighbor_distances": [
                            {"cluster": ids[j], "weight": float(weights[i, j]),
                             "baseline_distance": float(dist_old[i, j]),
                             "candidate_distance": float(dist_new[i, j]),
                             "baseline_spatial_rank": old_order.index(j) + 1,
                             "candidate_spatial_rank": new_order.index(j) + 1} for j in strong]})
    return {"graph_built": graph.get("built"),
            "graph_counts": {"nodes": len(graph["nd"]), "edges": len(graph.get("ed", [])),
                             "clusters": len(ids), "cross_cluster_pairs": len(layout["edges"])},
            "baseline": {"version": baseline_version, "kind": baseline_kind, "metrics": old_metrics},
            "candidate": {"version": VERSION, "metrics": new_metrics,
                          "layout_compute_seconds": elapsed},
            "delta_candidate_minus_baseline": {key: new_metrics[key] - old_metrics[key]
                                               if old_metrics[key] is not None and new_metrics[key] is not None else None
                                               for key in new_metrics},
            "source_graph_unchanged": True,
            "non_coordinate_graph_fields_unchanged": True,
            "cloud_geometry": geometry, "per_cluster": details,
            "candidate_layout": layout,
            "interpretation": [
                "top3 uses positive-weight neighbors; spatial candidates include every other cluster",
                "weighted inversion compares each top3 neighbor with all lower-weight clusters, including absent edges",
                "positive_neighbor_weighted_inversion_rate excludes absent-edge comparisons",
                "negative weight-distance Spearman means stronger positive edges tend to be shorter",
                "candidate distances use the actual displayed concept centroids, verified against layout metadata",
                "clouds receive positive uniform per-cluster scaling and translation; every original concept and edge remains",
                "baseline and candidate full-cloud envelopes have different radii; distances are layout coordinates",
                "disconnected-component relative position does not express relationship strength",
                "two-dimensional layout cannot satisfy every neighbor ordering, especially shared hub neighbors"]}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--graph", required=True, type=Path)
    parser.add_argument("--baseline-html", type=Path)
    parser.add_argument("--output", required=True, type=Path)
    args = parser.parse_args()
    protected = {args.graph.resolve(), Path(__file__).resolve()}
    if args.baseline_html:
        protected.add(args.baseline_html.resolve())
    if args.output.resolve() in protected or args.output.exists():
        parser.error("--output must be a new report path, not an input or existing file")
    if not args.output.parent.is_dir():
        parser.error("--output parent must already exist")
    graph_raw = args.graph.read_bytes()
    baseline_raw = args.baseline_html.read_bytes() if args.baseline_html else None
    report = evaluate(json.loads(graph_raw), _html_data(baseline_raw) if baseline_raw else None)
    if args.graph.read_bytes() != graph_raw or (args.baseline_html and args.baseline_html.read_bytes() != baseline_raw):
        raise RuntimeError("Input changed during evaluation; repeat after the graph build finishes")
    report["inputs"] = {"graph_path": str(args.graph), "graph_sha256": _sha(graph_raw),
                        "baseline_html_path": str(args.baseline_html) if args.baseline_html else None,
                        "baseline_html_sha256": _sha(baseline_raw) if baseline_raw else None,
                        "layout_source_sha256": _sha(Path(__file__).with_name("dashboard_layout.py").read_bytes())}
    with args.output.open("x", encoding="utf-8") as handle:
        json.dump(report, handle, ensure_ascii=False, indent=2, allow_nan=False)
        handle.write("\n")
    print(json.dumps({"output": str(args.output), "graph_counts": report["graph_counts"],
                      "baseline": report["baseline"], "candidate": report["candidate"]}, ensure_ascii=False))


if __name__ == "__main__":
    main()
