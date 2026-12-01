"""Adapt Copilot chat recommendations to existing MetaLayer search/related APIs.

Runs on the laptop; the remote index and the independent Miyo API are unchanged.
Current draft has priority over chat history. File and text retrieval run in parallel.
"""
import math
import time
from concurrent.futures import ThreadPoolExecutor

MAX_TEXT = 8000
MAX_FILES = 4


def raw_cosine_scores(payload):
    """Expose model similarity to Copilot, never a per-batch ranking percentile.

    MetaLayer's native compatibility API also carries the original cosine in
    metadata. Keep the retrieval order and all evidence, changing presentation
    scores only. Reject missing/invalid provenance rather than display a legacy
    normalized score as cosine. Negative cosine displays as zero.
    """
    if not isinstance(payload, dict) or not isinstance(payload.get("results"), list):
        raise ValueError("Invalid recommendation response")
    results = []
    for item in payload["results"]:
        metadata = item.get("metadata") if isinstance(item, dict) else None
        cosine = metadata.get("cosine") if isinstance(metadata, dict) else None
        if (isinstance(cosine, bool) or not isinstance(cosine, (int, float))
                or not math.isfinite(cosine) or not -1.000001 <= cosine <= 1.000001):
            raise ValueError("Recommendation lacks finite raw cosine")
        results.append({**item, "score": max(0.0, min(1.0, float(cosine))),
                        "metadata": {**metadata, "score_kind": "cosine"}})
    return {**payload, "results": results}


def recommend(body, call, folder):
    """call(route, payload) returns (HTTP status, decoded JSON)."""
    start = time.monotonic()
    if not isinstance(body, dict):
        return 400, {"detail": "Expected a JSON object"}
    try:
        limit = max(1, min(50, int(body.get("limit") or 20)))
    except (ValueError, TypeError):
        return 400, {"detail": "limit must be an integer"}
    for key in ("messages", "excerpts", "file_paths"):
        if body.get(key) is not None and not isinstance(body[key], list):
            return 400, {"detail": key + " must be an array"}
    if body.get("draft") is not None and not isinstance(body["draft"], str):
        return 400, {"detail": "draft must be a string"}

    draft = (body.get("draft") or "").strip()
    messages = [m for m in (body.get("messages") or [])
                if isinstance(m, dict) and isinstance(m.get("content"), str)
                and m["content"].strip()]
    users = [m for m in messages if m.get("role") == "user"]
    text = draft or ((users or messages)[-1]["content"].strip() if messages else "")
    excerpts = [x.strip() for x in (body.get("excerpts") or []) if isinstance(x, str) and x.strip()]
    text = "\n\n".join([text] + excerpts).strip()
    truncated = len(text) > MAX_TEXT
    text = text[:MAX_TEXT]
    paths = body.get("file_paths") or ([body["file_path"]] if body.get("file_path") else [])
    paths = list(dict.fromkeys(p for p in paths if isinstance(p, str) and p.strip()))
    skipped = [{"path": p, "reason": "context_limit"} for p in paths[MAX_FILES:]]
    truncated = truncated or len(paths) > MAX_FILES

    def relative(path):
        return path[len(folder) + 1:] if path.startswith(folder + "/") else path

    excluded = {relative(p) for p in paths}
    jobs = []
    common = {"folder_name": body.get("folder_name") or folder, "limit": min(100, limit + len(paths))}
    if body.get("filters"):
        common["filters"] = body["filters"]
    if text:
        jobs.append(("/v0/search", {**common, "query": text}, 3.0, None))
    for path in paths[:MAX_FILES]:
        jobs.append(("/v0/recommend", {**common, "file_paths": [path]}, 1.0 / min(len(paths), MAX_FILES), path))
    empty = {"status": "no_usable_context", "results": [], "count": 0,
             "skipped_files": skipped, "context_truncated": truncated}
    if not jobs:
        return 200, {**empty, "execution_time_ms": 0}

    # Separate connections per task; do not serialize note lookups behind embeddings.
    with ThreadPoolExecutor(max_workers=len(jobs)) as pool:
        pending = [pool.submit(call, route, payload) for route, payload, _, _ in jobs]
        responses = [f.result() for f in pending]
    ranked = {}
    usable = False
    for (_, _, weight, source), (status, response) in zip(jobs, responses):
        if status != 200:
            # Preserve failures instead of inventing an empty successful recommendation.
            if source and status == 404:
                skipped.append({"path": source, "reason": "not_indexed"})
                continue
            return status, response
        if not isinstance(response, dict) or not isinstance(response.get("results"), list):
            return 502, {"detail": "Invalid MetaLayer recommendation response"}
        if response.get("status") == "no_usable_context":
            if source:
                skipped.append({"path": source, "reason": response.get("reason") or "not_indexed"})
            continue
        usable = True
        seen = set()
        for rank, item in enumerate(response["results"]):
            if not isinstance(item, dict):
                return 502, {"detail": "Invalid MetaLayer recommendation item"}
            path, score = item.get("path"), item.get("score")
            if not isinstance(path, str) or not isinstance(score, (int, float)) or not math.isfinite(score):
                continue
            rel = relative(path)
            if rel in excluded or rel in seen:
                continue
            seen.add(rel)
            entry = ranked.setdefault(rel, {"item": item, "rank": 0.0})
            entry["rank"] += weight / (60 + rank + 1)
    results = [x["item"] for x in sorted(ranked.values(), key=lambda x: x["rank"], reverse=True)[:limit]]
    return 200, {"status": "ok" if usable else "no_usable_context", "results": results,
                 "count": len(results), "skipped_files": skipped, "context_truncated": truncated,
                 "execution_time_ms": int((time.monotonic() - start) * 1000)}
