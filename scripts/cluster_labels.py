"""OpenRouter-generated names for fixed hierarchy nodes; no API calls on reads.

A node whose exact naming input was named before reuses that result. With the
previous published generation supplied, a node also keeps its predecessor's
name while its members still overlap at least REUSE_MIN_JACCARD with the
members at the time the name was generated (the anchor), the name's evidence
terms are still members and, for parents, the child names equal those the
parent was named with. Anchors older than REUSE_MAX_AGE_DAYS are renamed, at
most REUSE_REFRESH_PER_BUILD per labeler and build, oldest first.
"""
from __future__ import annotations

import collections
import concurrent.futures
import copy
import hashlib
import json
import os
from pathlib import Path
import re
import sqlite3
import threading
import time
import unicodedata
import urllib.error
import urllib.request

from hierarchy import _digest, validate_hierarchy

VERSION = "cluster-labels-2.0"
READABLE_VERSIONS = frozenset({VERSION})
SPEC_VERSION = "cluster-label-output-1.0"
MODEL = "deepseek/deepseek-v4.1-flash"
CANONICAL_MODEL = "deepseek/deepseek-v4.1-flash-20260910"
EFFORT = "high"
ENDPOINT = "https://openrouter.ai/api/v1/chat/completions"
APP_TITLE = "MetaLayer"
APP_REFERER = "https://metalayer.local/"
PROMPT_PATH = Path(__file__).with_name("cluster_label_prompt.txt")
MAX_NAME_CHARS = 24
MAX_EVIDENCE = 8
REUSE_POLICY = "label-reuse-1.0"
# Compare current members with the set used to generate the cached label.
REUSE_MIN_JACCARD = 0.7
PREDECESSOR_MIN_JACCARD = 0.5      # which previous link cluster is "the same cluster"
REUSE_MAX_AGE_DAYS = 30
REUSE_REFRESH_PER_BUILD = 10       # expired anchors renamed per labeler and build; the rest wait
HEX64 = re.compile(r"[0-9a-f]{64}")
STATUSES = frozenset({"supported", "mixed", "needs_review", "residual"})
LABEL_FIELDS = ("display_name", "label_source", "label_status", "label_evidence",
                "label_member_signature", "label_family", "label_input_signature",
                "label_request_signature", "label_model", "label_reasoning_effort",
                "label_prompt_sha256", "label_spec_version", "label_request_id",
                "label_usage", "label_latency_ms", "label_response_model")
GLOBAL_FIELDS = ("labeling_version", "labeling_provider", "labeling_model",
                 "labeling_reasoning_effort", "labeling_prompt_sha256",
                 "labeling_spec_version", "labeling_max_name_chars")
SAFE_ERRORS = frozenset({
    "OPENROUTER_API_KEY_missing", "label_provider_error", "label_provider_json_invalid",
    "label_provider_content_empty", "label_provider_identity_invalid",
    "label_provider_unfinished", "label_provider_reported_error",
    "label_provider_transport_or_json_error", "label_output_fields_invalid",
    "label_output_name_invalid", "label_output_status_invalid", "label_output_evidence_invalid",
})

class LabelingError(ValueError):
    """Safe error code: provider text, reasoning and credentials are never exposed."""

def _valid_text(value, limit=160):
    return (isinstance(value, str) and bool(value.strip()) and len(value) <= limit and
            not any(unicodedata.category(char) == "Cc" for char in value))

def _json(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False)

def _load_prompt():
    raw = PROMPT_PATH.read_bytes()
    return raw.decode("utf-8"), hashlib.sha256(raw).hexdigest()

def _config(prompt_sha):
    return {"labeling_version": VERSION, "labeling_provider": "openrouter",
            "labeling_model": MODEL, "labeling_reasoning_effort": EFFORT,
            "labeling_prompt_sha256": prompt_sha, "labeling_spec_version": SPEC_VERSION,
            "labeling_max_name_chars": MAX_NAME_CHARS}

def _response_models(requested_model):
    accepted = {requested_model}
    if requested_model == "deepseek/deepseek-v4.1-flash":
        accepted.add(CANONICAL_MODEL)
    return accepted

def _node_input(graph, node, nodes):
    names = graph["names"]
    parent = nodes.get(node["parent_id"])
    return {"level": node["level"], "concept_count": node["concept_count"],
            "members": sorted([{"name": names[i], "df": graph["nd"][i][0]}
                               for i in node["members"]], key=lambda x: x["name"]),
            "representatives": [names[i] for i in node["representatives"]],
            "parent_context": None if parent is None else {
                "concept_count": parent["concept_count"],
                "representatives": [names[i] for i in parent["representatives"]]},
            "children": sorted([{"display_name": nodes[c]["display_name"],
                                 "label_status": nodes[c]["label_status"],
                                 "concept_count": nodes[c]["concept_count"],
                                 "member_signature": nodes[c]["label_member_signature"],
                                 "label_evidence": nodes[c]["label_evidence"]}
                                for c in node["children"]], key=lambda c: c["member_signature"])}

def _request_signature(input_data, config):
    return _digest({"input": input_data, "policy": config})

def _validate_output(value, members):
    if not isinstance(value, dict) or set(value) != {"display_name", "label_status", "label_evidence"}:
        raise LabelingError("label_output_fields_invalid")
    title = value["display_name"]
    if (not _valid_text(title, MAX_NAME_CHARS) or title != title.strip() or
            any(token in title for token in ("[[", "]]", chr(96), "\u2028", "\u2029")) or
            re.search(r"</?[A-Za-z][^>]*>|(\*\*|__|~~).+?\1|\[[^\]]+\]\([^)]+\)", title) or
            re.search(r"(?<!\*)\*(?=\S)[^*]+(?<=\S)\*(?!\*)", title) or
            re.match(r"^(?:#{1,6}|[-+*]|[0-9]+\.)\s+", title) or
            title == "未细分成员"):
        raise LabelingError("label_output_name_invalid")
    if value["label_status"] not in STATUSES - {"residual"}:
        raise LabelingError("label_output_status_invalid")
    evidence = value["label_evidence"]
    if (not isinstance(evidence, list) or not 1 <= len(evidence) <= MAX_EVIDENCE or
            not all(isinstance(term, str) and term in members for term in evidence) or
            len(evidence) != len(set(evidence))):
        raise LabelingError("label_output_evidence_invalid")
    return copy.deepcopy(value)

def _provider_response(response, members):
    try:
        if not isinstance(response, dict):
            raise LabelingError("label_provider_json_invalid")
        if response.get("error") is not None:
            raise LabelingError("label_provider_reported_error")
        if response.get("model") not in _response_models(MODEL):
            raise LabelingError("label_provider_identity_invalid")
        choice = response["choices"][0]
        if choice.get("finish_reason") != "stop":
            raise LabelingError("label_provider_unfinished")
        content = choice["message"]["content"]
        if not isinstance(content, str) or not content.strip():
            raise LabelingError("label_provider_content_empty")
        result = _validate_output(json.loads(content), members)
    except (KeyError, TypeError, IndexError, json.JSONDecodeError):
        raise LabelingError("label_provider_json_invalid") from None
    request_id = response.get("id")
    if request_id is not None and not _valid_text(request_id):
        request_id = None
    usage = response.get("usage", {})
    result.update(request_id=request_id, response_model=response["model"],
                  usage={key: usage[key] for key in ("prompt_tokens", "completion_tokens", "total_tokens")
                         if isinstance(usage, dict) and type(usage.get(key)) is int and usage[key] >= 0})
    return result

def _openrouter(body):
    key = os.environ.get("OPENROUTER_API_KEY")
    if not key:
        raise LabelingError("OPENROUTER_API_KEY_missing")
    # X-Title / HTTP-Referer only label the caller in OpenRouter's activity page; they do not change routing.
    request = urllib.request.Request(ENDPOINT, data=_json(body).encode("utf-8"),
                                     headers={"Authorization": "Bearer " + key,
                                              "Content-Type": "application/json",
                                              "X-Title": APP_TITLE, "HTTP-Referer": APP_REFERER}, method="POST")
    try:
        with urllib.request.urlopen(request, timeout=180) as response:
            return json.loads(response.read())
    except urllib.error.HTTPError as error:
        raise LabelingError(f"label_provider_http_{error.code}") from None
    except Exception:
        raise LabelingError("label_provider_transport_or_json_error") from None

def _safe_code(error):
    code = str(error)
    return code if code in SAFE_ERRORS or re.fullmatch(r"label_provider_http_[0-9]{3}", code) else "label_provider_error"

def _generate(input_data, prompt, request_fn):
    messages = [{"role": "system", "content": prompt}, {"role": "user", "content": _json(input_data)}]
    members = {m["name"] for m in input_data["members"]}
    started = time.monotonic()
    last_error = "label_provider_error"
    for attempt in range(2):
        body = {"model": MODEL, "reasoning": {"effort": EFFORT}, "messages": copy.deepcopy(messages)}
        if attempt:
            body["messages"].append({"role": "user", "content":
                "The previous response failed validation (" + last_error + "). "
                "Return only the required JSON object; recheck name length, fields and exact member evidence."})
        try:
            result = _provider_response(request_fn(body), members)
            result["latency_ms"] = max(0, round((time.monotonic() - started) * 1000))
            return result
        except Exception as error:
            last_error = _safe_code(error) if isinstance(error, LabelingError) else "label_provider_error"
    raise LabelingError(last_error + "_after_2_attempts") from None

def _validate_request_metadata(request_id, usage, latency, actual_model, requested_model):
    if request_id is not None and not _valid_text(request_id):
        raise LabelingError("label_request_metadata_invalid")
    if (not isinstance(usage, dict) or not set(usage) <= {"prompt_tokens", "completion_tokens", "total_tokens"} or
            not all(type(v) is int and v >= 0 for v in usage.values()) or type(latency) is not int or latency < 0 or
            actual_model not in _response_models(requested_model)):
        raise LabelingError("label_request_metadata_invalid")

def _validate_cached_result(result, members, config):
    if not isinstance(result, dict) or set(result) != {"display_name", "label_status", "label_evidence",
                                                       "request_id", "usage", "latency_ms", "response_model"}:
        raise LabelingError("label_cache_result_invalid")
    _validate_output({k: result[k] for k in ("display_name", "label_status", "label_evidence")}, members)
    _validate_request_metadata(result["request_id"], result["usage"], result["latency_ms"],
                               result["response_model"], config["labeling_model"])

class _Cache:
    def __init__(self, path):
        self.memory, self.anchors, self.db = {}, {}, None
        if path is not None:
            try:
                self.db = sqlite3.connect(str(path))
                self.db.execute("CREATE TABLE IF NOT EXISTS cluster_labels_v2 (cache_key TEXT PRIMARY KEY, input_json TEXT NOT NULL, policy_json TEXT NOT NULL, result_json TEXT NOT NULL, result_sha TEXT NOT NULL)")
                self.db.execute("CREATE TABLE IF NOT EXISTS label_anchors (anchor_key TEXT PRIMARY KEY, kind TEXT NOT NULL, members_json TEXT NOT NULL, created REAL NOT NULL)")
                self.db.commit()
            except sqlite3.Error:
                if self.db is not None:
                    self.db.close()
                raise LabelingError("label_cache_invalid") from None

    def get(self, key, input_data, config):
        try:
            row = (self.db.execute("SELECT input_json,policy_json,result_json,result_sha FROM cluster_labels_v2 WHERE cache_key=?", (key,)).fetchone()
                   if self.db else self.memory.get(key))
            if row is None:
                return None
            if row[0] != _json(input_data) or row[1] != _json(config):
                raise LabelingError("label_cache_input_signature_invalid")
            result = json.loads(row[2])
            if _digest(result) != row[3]:
                raise LabelingError("label_cache_result_signature_invalid")
            _validate_cached_result(result, {m["name"] for m in input_data["members"]}, config)
            return result
        except (sqlite3.Error, json.JSONDecodeError, TypeError, KeyError):
            raise LabelingError("label_cache_invalid") from None

    def put(self, key, input_data, config, result):
        row = (_json(input_data), _json(config), _json(result), _digest(result))
        try:
            if self.db:
                self.db.execute("INSERT OR REPLACE INTO cluster_labels_v2 VALUES(?,?,?,?,?)", (key, *row))
                self.db.commit()
            else:
                self.memory[key] = row
        except sqlite3.Error:
            raise LabelingError("label_cache_write_failed") from None

    def anchor_result(self, key, config):
        """(stored input, result) of a real model call, or None; never raises, a miss only costs a call."""
        try:
            row = (self.db.execute("SELECT input_json,policy_json,result_json,result_sha FROM cluster_labels_v2 WHERE cache_key=?", (key,)).fetchone()
                   if self.db else self.memory.get(key))
            if row is None or row[1] != _json(config):
                return None
            result = json.loads(row[2])
            if _digest(result) != row[3]:
                return None
            input_data = json.loads(row[0])
            _validate_cached_result(result, {m["name"] for m in input_data["members"]}, config)
            return input_data, result
        except Exception:
            return None

    def anchor_get(self, key):
        try:
            row = (self.db.execute("SELECT members_json,created FROM label_anchors WHERE anchor_key=?", (key,)).fetchone()
                   if self.db else self.anchors.get(key))
            return None if row is None else (json.loads(row[0]), float(row[1]))
        except (sqlite3.Error, json.JSONDecodeError, TypeError, ValueError):
            return None

    def anchor_put(self, key, kind, members, created, replace=False):
        row = (key, kind, _json(sorted(members)), float(created))
        try:
            if self.db:
                self.db.execute(("INSERT OR REPLACE" if replace else "INSERT OR IGNORE") + " INTO label_anchors VALUES(?,?,?,?)", row)
                self.db.commit()
            elif replace or key not in self.anchors:
                self.anchors[key] = row[2:]
        except sqlite3.Error:
            raise LabelingError("label_cache_write_failed") from None

    def close(self):
        if self.db:
            self.db.close()


def _jaccard(a, b):
    a, b = set(a), set(b)
    return len(a & b) / len(a | b) if a or b else 1.0


def match_predecessors(current, previous, threshold=PREDECESSOR_MIN_JACCARD):
    """current / previous: {id: member set}. One-to-one, greedy by overlap; returns {current id: previous id}."""
    cand = sorted(((_jaccard(m, pm), cid, pid) for cid, m in current.items() for pid, pm in previous.items()
                   if m & pm), key=lambda x: (-x[0], x[1], x[2]))
    out, taken = {}, set()
    for j, cid, pid in cand:
        if j < threshold:
            break
        if cid not in out and pid not in taken:
            out[cid] = pid
            taken.add(pid)
    return out


def plan_reuse(cache, config, entry, kind, members, evidence_pool, children, now):
    """Decide whether a node may keep its predecessor's name without a model call.

    entry: the predecessor's anchor key, members, child names and embedded result.
    Returns None (call the model) or {"status": "reuse"|"expired", "result", "anchor", "created", "jaccard"}.
    """
    anchor_key = entry.get("anchor")
    if not isinstance(anchor_key, str) or not HEX64.fullmatch(anchor_key):
        return None
    stored = cache.anchor_result(anchor_key, config)
    if stored is not None:
        anchor_input, result = stored
        anchor_children = sorted(c["display_name"] for c in anchor_input.get("children", []))
    else:
        anchor_input, result, anchor_children = None, entry.get("result"), sorted(entry.get("children", []))
    if not isinstance(result, dict):
        return None
    anchor = cache.anchor_get(anchor_key)
    if anchor is None:                        # first sight of a name generated before anchors existed
        base = ([m["name"] for m in anchor_input["members"]] if kind == "link" and anchor_input is not None
                else sorted(entry.get("members", ())))
        if not base:
            return None
        cache.anchor_put(anchor_key, kind, base, now)
        anchor = (base, now)
    base, created = anchor
    j = _jaccard(members, base)
    if j < REUSE_MIN_JACCARD:
        return None
    try:
        _validate_output({k: result[k] for k in ("display_name", "label_status", "label_evidence")}, evidence_pool)
        _validate_request_metadata(result.get("request_id"), result.get("usage"), result.get("latency_ms"),
                                   result.get("response_model"), config["labeling_model"])
    except (LabelingError, KeyError, TypeError):
        return None
    if sorted(children) != anchor_children:
        return None
    return {"status": "expired" if now - created >= REUSE_MAX_AGE_DAYS * 86400 else "reuse",
            "result": {k: copy.deepcopy(result[k]) for k in ("display_name", "label_status", "label_evidence",
                                                             "request_id", "usage", "latency_ms", "response_model")},
            "anchor": anchor_key, "created": created, "jaccard": round(j, 4)}


def reuse_enabled(flag=True):
    return bool(flag) and os.environ.get("METALAYER_LABEL_REUSE", "1").strip().lower() not in ("0", "false", "off", "no")


def _previous_entries(previous, config):
    """Labeled, non-residual nodes of the previous generation, per level, if it was named under the same policy."""
    try:
        h = previous["hierarchy"]
        if {k: h.get(k) for k in GLOBAL_FIELDS} != config:
            return {}
        names = previous["names"]
        nodes = {n["id"]: n for n in h["nodes"]}
        out = collections.defaultdict(dict)
        for n in nodes.values():
            if n.get("is_residual") or not str(n.get("label_source", "")).startswith("openrouter:"):
                continue
            out[n["level"]][n["id"]] = {
                "anchor": n.get("label_reused_from") or n.get("label_request_signature"),
                "members": {names[i] for i in n["members"]},
                "children": [nodes[c]["display_name"] for c in n.get("children", []) if "display_name" in nodes[c]],
                "result": {"display_name": n["display_name"], "label_status": n["label_status"],
                           "label_evidence": n["label_evidence"], "request_id": n["label_request_id"],
                           "usage": n["label_usage"], "latency_ms": n["label_latency_ms"],
                           "response_model": n["label_response_model"]}}
        return out
    except (KeyError, TypeError, IndexError):
        return {}

def _apply_result(node, input_data, config, result, reused_from=None):
    residual = bool(node.get("is_residual"))
    node.update({"display_name": result["display_name"], "label_status": result["label_status"],
                 "label_evidence": copy.deepcopy(result["label_evidence"]),
                 "label_source": "hierarchy_residual" if residual else "openrouter:" + config["labeling_model"],
                 "label_family": "residual" if residual else "model_generated",
                 "label_member_signature": _digest(sorted(m["name"] for m in input_data["members"])),
                 "label_input_signature": _digest(input_data),
                 "label_request_signature": _request_signature(input_data, config),
                 "label_model": config["labeling_model"], "label_reasoning_effort": config["labeling_reasoning_effort"],
                 "label_prompt_sha256": config["labeling_prompt_sha256"], "label_spec_version": config["labeling_spec_version"],
                 "label_request_id": result["request_id"], "label_usage": copy.deepcopy(result["usage"]),
                 "label_latency_ms": result["latency_ms"], "label_response_model": result["response_model"]})
    if reused_from and reused_from != node["label_request_signature"]:
        node["label_reused_from"] = reused_from      # the model call whose name this node keeps
    else:
        node.pop("label_reused_from", None)

def _label_view(n):
    # The reuse provenance is metadata and does not contribute to the revision.
    return {"id": n["id"], **{k: n[k] for k in LABEL_FIELDS}}

def _labels_revision(h):
    return _digest({"policy": {k: h[k] for k in GLOBAL_FIELDS}, "structure_revision": h["structure_revision"],
                    "labels": sorted([_label_view(n) for n in h["nodes"]], key=lambda n: n["id"])})

def _new_stats():
    return {"nodes": 0, "residual": 0, "cache": 0, "reused": 0, "model": 0, "refreshed": 0, "requests": 0, "tokens": 0}


def counting(transport, counts):
    """Wrap a transport so every HTTP request (retries included) is counted."""
    lock = threading.Lock()

    def call(body):
        with lock:
            counts["requests"] += 1
        return transport(body)
    return call

def ensure_labels(graph, *, cache_path=None, request_fn=None, progress=None, workers=4,
                  previous=None, now=None, stats=None, reuse=True):
    """Build names; only provider calls run concurrently, all SQLite I/O is local.

    request_fn(body) injects a test transport returning full OpenRouter JSON.
    Real calls use only OPENROUTER_API_KEY from the environment. Each successful
    request commits immediately. A failed build raises without mutating graph.
    Parents wait for the child level to finish. No regrouping or graph writes.
    previous: the published graph of the last generation; enables name reuse.
    stats: optional dict filled with per-source counts and new model tokens.
    """
    validate_hierarchy(graph, require_current=False)
    if type(workers) is not int or not 1 <= workers <= 32:
        raise LabelingError("label_workers_invalid")
    prompt, prompt_sha = _load_prompt()
    config = _config(prompt_sha)
    now = time.time() if now is None else float(now)
    result = copy.deepcopy(graph)
    h, names = result["hierarchy"], result["names"]
    nodes = {n["id"]: n for n in h["nodes"]}
    cache = _Cache(cache_path)
    completed, total = 0, len(nodes)
    counts = _new_stats()
    transport = counting(request_fn or _openrouter, counts)
    refresh_left = REUSE_REFRESH_PER_BUILD
    embedded_valid = False
    try:
        embedded_valid = bool(validate_labels(graph).get("labeling_version"))
    except ValueError:
        pass
    prev = _previous_entries(previous, config) if previous is not None and reuse_enabled(reuse) else {}

    def members_of(node):
        return {names[i] for i in node["members"]}

    def finish(node, input_data, generated, source, reused_from=None):
        nonlocal completed
        _apply_result(node, input_data, config, generated, reused_from)
        completed += 1
        counts["nodes"] += 1
        counts[source] += 1
        if source == "model":
            counts["tokens"] += int((generated.get("usage") or {}).get("total_tokens", 0))
        if progress:
            progress({"completed": completed, "total": total, "cluster_id": node["id"],
                      "cached": source != "model", "source": source, "residual": bool(node.get("is_residual")),
                      "display_name": node["display_name"], "label_status": node["label_status"],
                      "request_id": node["label_request_id"], "response_model": node["label_response_model"],
                      "usage": node["label_usage"], "latency_ms": node["label_latency_ms"]})
    try:
        for level in sorted({n["level"] for n in nodes.values()}, reverse=True):
            level_nodes = sorted((n for n in nodes.values() if n["level"] == level), key=lambda n: n["id"])
            prev_level = prev.get(level, {})
            matches = match_predecessors({n["id"]: members_of(n) for n in level_nodes if not n.get("is_residual")},
                                         {pid: e["members"] for pid, e in prev_level.items()}) if prev_level else {}
            pending, expired = [], []
            for node in level_nodes:
                input_data = _node_input(result, node, nodes)
                key = _request_signature(input_data, config)
                if node.get("is_residual"):
                    finish(node, input_data, {"display_name": "未细分成员", "label_status": "residual",
                        "label_evidence": [names[i] for i in node["representatives"][:MAX_EVIDENCE]],
                        "request_id": None, "usage": {}, "latency_ms": 0, "response_model": None}, "residual")
                    continue
                generated = cache.get(key, input_data, config)
                if generated is None and embedded_valid and node.get("label_request_signature") == key:
                    generated = {"display_name": node["display_name"], "label_status": node["label_status"],
                        "label_evidence": node["label_evidence"], "request_id": node["label_request_id"],
                        "usage": node["label_usage"], "latency_ms": node["label_latency_ms"],
                        "response_model": node["label_response_model"]}
                    if node.get("label_reused_from"):
                        finish(node, input_data, generated, "reused", node["label_reused_from"])
                        continue
                    cache.put(key, input_data, config, generated)
                if generated is not None:
                    cache.anchor_put(key, "link", members_of(node), now)
                    finish(node, input_data, generated, "cache")
                    continue
                plan = None
                if node["id"] in matches:
                    children = [nodes[c]["display_name"] for c in node.get("children", [])]
                    members = members_of(node)
                    plan = plan_reuse(cache, config, prev_level[matches[node["id"]]], "link", members, members, children, now)
                if plan is None:
                    pending.append((node, input_data, key))
                elif plan["status"] == "reuse":
                    finish(node, input_data, plan["result"], "reused", plan["anchor"])
                else:
                    expired.append((plan["created"], node["id"], node, input_data, key, plan))
            for _, _, node, input_data, key, plan in sorted(expired, key=lambda x: (x[0], x[1])):
                if refresh_left > 0:
                    refresh_left -= 1
                    counts["refreshed"] += 1
                    pending.append((node, input_data, key))
                else:
                    finish(node, input_data, plan["result"], "reused", plan["anchor"])
            failure = None
            with concurrent.futures.ThreadPoolExecutor(max_workers=workers) as pool:
                futures = {pool.submit(_generate, input_data, prompt, transport): (node, input_data, key)
                           for node, input_data, key in pending}
                for future in concurrent.futures.as_completed(futures):
                    node, input_data, key = futures[future]
                    if future.cancelled():
                        continue
                    try:
                        generated = future.result()
                        cache.put(key, input_data, config, generated)
                        cache.anchor_put(key, "link", members_of(node), now, replace=True)
                        finish(node, input_data, generated, "model")
                    except Exception as error:
                        if failure is None:
                            failure = error if isinstance(error, LabelingError) else LabelingError("label_build_failed")
                            for other in futures:
                                other.cancel()
            if failure is not None:
                raise failure from None
        for key in list(h):
            if key.startswith("labeling_"):
                del h[key]
        h.update(config)
        h["labeling_reuse_policy"] = REUSE_POLICY
        h["labeling_revision"] = _labels_revision(h)
        h["content_signature"] = _digest({k: v for k, v in h.items() if k != "content_signature"})
        validate_labels(result)
        if stats is not None:
            stats.update(counts)
        return result
    finally:
        cache.close()

def validate_labels(graph, require_current=True):
    """Read-only validation; a completely unlabeled legacy hierarchy is allowed.

    Partial/damaged labeling fails. False accepts the supported output schema
    with another saved model/prompt, validating against that generation's policy.
    """
    h = validate_hierarchy(graph, require_current=False)
    if not any(k.startswith("labeling_") for k in h) and not any(
            any(k in node for k in LABEL_FIELDS) for node in h["nodes"]):
        return h
    try:
        if h.get("labeling_version") not in READABLE_VERSIONS or h.get("labeling_spec_version") != SPEC_VERSION:
            raise LabelingError("label_schema_unsupported")
        config = {k: h[k] for k in GLOBAL_FIELDS}
        if (h["labeling_provider"] != "openrouter" or h["labeling_max_name_chars"] != MAX_NAME_CHARS or
                not _valid_text(h["labeling_model"]) or not _valid_text(h["labeling_reasoning_effort"]) or
                not re.fullmatch(r"[0-9a-f]{64}", h["labeling_prompt_sha256"])):
            raise LabelingError("label_policy_invalid")
        if require_current and config != _config(_load_prompt()[1]):
            raise LabelingError("label_policy_not_current")
        nodes = {n["id"]: n for n in h["nodes"]}
        for node in nodes.values():
            input_data = _node_input(graph, node, nodes)
            members = {m["name"] for m in input_data["members"]}
            if node.get("is_residual"):
                if (node["display_name"] != "未细分成员" or node["label_status"] != "residual" or
                        node["label_source"] != "hierarchy_residual" or node["label_family"] != "residual" or
                        node["label_request_id"] is not None or node["label_usage"] != {} or
                        node["label_latency_ms"] != 0 or node["label_response_model"] is not None):
                    raise LabelingError("label_residual_invalid")
                if (not isinstance(node["label_evidence"], list) or len(node["label_evidence"]) > MAX_EVIDENCE or
                        not all(isinstance(v, str) and v in members for v in node["label_evidence"]) or
                        len(node["label_evidence"]) != len(set(node["label_evidence"]))):
                    raise LabelingError("label_residual_evidence_invalid")
            else:
                _validate_output({k: node[k] for k in ("display_name", "label_status", "label_evidence")}, members)
                if node["label_source"] != "openrouter:" + h["labeling_model"] or node["label_family"] != "model_generated":
                    raise LabelingError("label_source_invalid")
                _validate_request_metadata(node["label_request_id"], node["label_usage"], node["label_latency_ms"],
                                           node["label_response_model"], h["labeling_model"])
            if (node["label_member_signature"] != _digest(sorted(members)) or
                    node["label_input_signature"] != _digest(input_data) or
                    node["label_request_signature"] != _request_signature(input_data, config)):
                raise LabelingError("label_input_binding_invalid")
            if "label_reused_from" in node:
                reused = node["label_reused_from"]
                if (node.get("is_residual") or not isinstance(reused, str) or not HEX64.fullmatch(reused) or
                        reused == node["label_request_signature"]):
                    raise LabelingError("label_reuse_invalid")
            for nk, hk in (("label_model", "labeling_model"), ("label_reasoning_effort", "labeling_reasoning_effort"),
                           ("label_prompt_sha256", "labeling_prompt_sha256"), ("label_spec_version", "labeling_spec_version")):
                if node[nk] != h[hk]:
                    raise LabelingError("label_node_policy_invalid")
        if h["labeling_revision"] != _labels_revision(h):
            raise LabelingError("label_revision_invalid")
    except (KeyError, TypeError, IndexError):
        raise LabelingError("label_payload_malformed") from None
    return h
