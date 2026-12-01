"""语义簇的模型命名：复用 cluster_labels 的 OpenRouter 调用、输出校验与持久缓存，只换固定 prompt 与输入形状。

节点输入 = 簇内最有区分度的概念（作 members，供证据校验）+ 代表笔记标题 + 目录 + 来源 + 规模；先子簇后大簇。
相同输入、model 与 prompt 的结果从 cluster-labels.sqlite 复用；失败抛 LabelingError，调用方不发布新 generation。
传入上一代语义层（previous）时按 cluster_labels 的沿用规则保留旧名称：成员（笔记）与名称生成时重合 ≥ REUSE_MIN_JACCARD、
证据词仍在本簇的区分度概念里、大簇的子簇名称与命名时一致；满 REUSE_MAX_AGE_DAYS 的分批重写。
"""
from __future__ import annotations

import collections
import concurrent.futures
import copy
import hashlib
import time
from pathlib import Path

from cluster_labels import (LabelingError, MODEL, EFFORT, SPEC_VERSION, MAX_NAME_CHARS, MAX_EVIDENCE, HEX64, REUSE_POLICY,
                            REUSE_REFRESH_PER_BUILD, _Cache, _generate, _json, _new_stats, _openrouter, counting, _request_signature,
                            _validate_cached_result, _validate_output, match_predecessors, plan_reuse, reuse_enabled)
from hierarchy import _digest

VERSION = "semantic-labels-1.0"
PROMPT_PATH = Path(__file__).with_name("semantic_label_prompt.txt")
LABEL_FIELDS = ("display_name", "label_source", "label_status", "label_evidence", "label_input_signature", "label_request_signature",
                "label_model", "label_reasoning_effort", "label_prompt_sha256", "label_spec_version", "label_request_id", "label_usage",
                "label_latency_ms", "label_response_model")
GLOBAL_FIELDS = ("labeling_version", "labeling_provider", "labeling_model", "labeling_reasoning_effort", "labeling_prompt_sha256",
                 "labeling_spec_version", "labeling_max_name_chars")


def _load_prompt():
    raw = PROMPT_PATH.read_bytes()
    return raw.decode("utf-8"), hashlib.sha256(raw).hexdigest()


def _config(prompt_sha):
    return {"labeling_version": VERSION, "labeling_provider": "openrouter", "labeling_model": MODEL, "labeling_reasoning_effort": EFFORT,
            "labeling_prompt_sha256": prompt_sha, "labeling_spec_version": SPEC_VERSION, "labeling_max_name_chars": MAX_NAME_CHARS}


def node_input(node, parent=None, children=()):
    members = [{"name": c, "df": int(n)} for c, n in node.get("concept_counts", [])][:16]
    if not members:                                   # 没有概念的簇（全是无链接笔记）用标题当证据候选
        members = [{"name": t[:60], "df": 1} for t in node.get("rep_titles", [])[:5]] or [{"name": "未识别主题", "df": 0}]
    data = {"level": node["level"], "size": node["size"], "members": members,
            "representatives": [t[:80] for t in node.get("rep_titles", [])[:6]],
            "folders": [f for f, _ in node.get("folders", [])[:3]], "sources": dict(list(node.get("sources", {}).items())[:4]),
            "parent_context": None if parent is None else {"size": parent["size"], "display_name": parent.get("display_name"),
                                                          "concepts": [c for c, _ in parent.get("concept_counts", [])[:6]]},
            "children": [{"size": c["size"], "display_name": c.get("display_name"), "label_status": c.get("label_status"),
                          "label_evidence": c.get("label_evidence", [])} for c in children if c.get("display_name")]}
    return data


def _apply(node, input_data, config, result, reused_from=None):
    node.update({"display_name": result["display_name"], "label_status": result["label_status"],
                 "label_evidence": copy.deepcopy(result["label_evidence"]), "label_source": "openrouter:" + config["labeling_model"],
                 "label_input_signature": _digest(input_data), "label_request_signature": _request_signature(input_data, config),
                 "label_model": config["labeling_model"], "label_reasoning_effort": config["labeling_reasoning_effort"],
                 "label_prompt_sha256": config["labeling_prompt_sha256"], "label_spec_version": config["labeling_spec_version"],
                 "label_request_id": result["request_id"], "label_usage": copy.deepcopy(result["usage"]),
                 "label_latency_ms": result["latency_ms"], "label_response_model": result["response_model"]})
    if reused_from and reused_from != node["label_request_signature"]:
        node["label_reused_from"] = reused_from
    else:
        node.pop("label_reused_from", None)


def _view(n):
    # 名称复用的来源属于元数据，不计入修订号。
    return {"id": n["id"], **{k: n.get(k) for k in LABEL_FIELDS}}


def labels_revision(sem):
    nodes = sem["roots"] + sem["subs"]
    return _digest({"policy": {k: sem[k] for k in GLOBAL_FIELDS}, "labels": sorted([_view(n) for n in nodes], key=lambda n: n["id"])})


def member_key(path):
    """笔记在锚点成员里的记法：路径的短摘要，只用于算重合度。"""
    return hashlib.sha1(path.encode("utf-8")).hexdigest()[:12]


def node_members(sem):
    """{"roots": {位置: 成员集合}, "subs": {位置: 成员集合}}；nodes 行 = [x, y, 大簇位置, 子簇位置, ...]。"""
    roots, subs = collections.defaultdict(set), collections.defaultdict(set)
    for path, row in zip(sem.get("paths", []), sem.get("nodes", [])):
        k = member_key(path)
        roots[row[2]].add(k)
        if row[3] >= 0:
            subs[row[3]].add(k)
    return roots, subs


def _previous_entries(previous, config):
    """上一代已命名的语义簇，按层级分组；命名口径不同的上一代不参与沿用。"""
    try:
        if not previous or {k: previous.get(k) for k in GLOBAL_FIELDS} != config:
            return {}
        roots_m, subs_m = node_members(previous)
        out = {1: {}, 2: {}}
        for level, nodes, mem in ((1, previous["roots"], roots_m), (2, previous["subs"], subs_m)):
            for pos, n in enumerate(nodes):
                if not str(n.get("label_source", "")).startswith("openrouter:") or not mem.get(pos):
                    continue
                children = [s["display_name"] for s in previous["subs"] if s.get("root") == n["id"] and s.get("display_name")] if level == 1 else []
                out[level][n["id"]] = {"anchor": n.get("label_reused_from") or n.get("label_request_signature"), "members": mem[pos],
                                       "children": children,
                                       "result": {"display_name": n["display_name"], "label_status": n["label_status"],
                                                  "label_evidence": n["label_evidence"], "request_id": n["label_request_id"],
                                                  "usage": n["label_usage"], "latency_ms": n["label_latency_ms"],
                                                  "response_model": n["label_response_model"]}}
        return out
    except (KeyError, TypeError, IndexError):
        return {}


def ensure_semantic_labels(sem, *, cache_path=None, request_fn=None, progress=None, workers=4,
                           previous=None, now=None, stats=None, reuse=True):
    """给 sem["roots"] / sem["subs"] 填名称；先子簇后大簇；只有模型调用并发。失败抛 LabelingError，sem 不改。
    previous：上一代语义层，用于沿用名称；stats：可选字典，写入按来源的计数与新调用的 tokens。"""
    if type(workers) is not int or not 1 <= workers <= 32:
        raise LabelingError("label_workers_invalid")
    prompt, prompt_sha = _load_prompt()
    config = _config(prompt_sha)
    now = time.time() if now is None else float(now)
    result = copy.deepcopy(sem)
    roots = {r["id"]: r for r in result["roots"]}
    cache = _Cache(cache_path)
    completed, total = 0, len(result["roots"]) + len(result["subs"])
    counts = _new_stats()
    transport = counting(request_fn or _openrouter, counts)
    refresh_left = REUSE_REFRESH_PER_BUILD
    prev = _previous_entries(previous, config) if previous is not None and reuse_enabled(reuse) else {}
    roots_m, subs_m = node_members(result)
    members = {}
    for level, nodes, mem in ((1, result["roots"], roots_m), (2, result["subs"], subs_m)):
        for pos, n in enumerate(nodes):
            members[(level, n["id"])] = mem.get(pos, set())

    def finish(node, input_data, generated, source, reused_from=None):
        nonlocal completed
        _apply(node, input_data, config, generated, reused_from)
        completed += 1
        counts["nodes"] += 1
        counts[source] += 1
        if source == "model":
            counts["tokens"] += int((generated.get("usage") or {}).get("total_tokens", 0))
        if progress:
            progress({"completed": completed, "total": total, "cluster_id": node["id"], "cached": source != "model", "source": source,
                      "display_name": node["display_name"], "label_status": node["label_status"], "usage": node["label_usage"]})

    try:
        for level in (2, 1):
            nodes = result["subs"] if level == 2 else result["roots"]
            prev_level = prev.get(level, {})
            matches = match_predecessors({n["id"]: members[(level, n["id"])] for n in nodes if members.get((level, n["id"]))},
                                         {pid: e["members"] for pid, e in prev_level.items()}) if prev_level else {}
            pending, expired = [], []
            for node in sorted(nodes, key=lambda n: n["id"]):
                parent = roots.get(node.get("root")) if level == 2 else None
                children = [s for s in result["subs"] if s.get("root") == node["id"]] if level == 1 else ()
                input_data = node_input(node, parent, children)
                key = _request_signature(input_data, config)
                generated = cache.get(key, input_data, config)
                if generated is not None:
                    if members[(level, node["id"])]:
                        cache.anchor_put(key, "semantic", members[(level, node["id"])], now)
                    finish(node, input_data, generated, "cache")
                    continue
                plan = None
                if node["id"] in matches:
                    plan = plan_reuse(cache, config, prev_level[matches[node["id"]]], "semantic", members[(level, node["id"])],
                                      {m["name"] for m in input_data["members"]}, [c["display_name"] for c in input_data["children"]], now)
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
                futures = {pool.submit(_generate, input_data, prompt, transport): (node, input_data, key) for node, input_data, key in pending}
                for future in concurrent.futures.as_completed(futures):
                    node, input_data, key = futures[future]
                    if future.cancelled():
                        continue
                    try:
                        generated = future.result()
                        cache.put(key, input_data, config, generated)
                        if members[(level, node["id"])]:
                            cache.anchor_put(key, "semantic", members[(level, node["id"])], now, replace=True)
                        finish(node, input_data, generated, "model")
                    except Exception as error:
                        if failure is None:
                            failure = error if isinstance(error, LabelingError) else LabelingError("label_build_failed")
                            for other in futures:
                                other.cancel()
            if failure is not None:
                raise failure from None
        for key in list(result):
            if key.startswith("labeling_"):
                del result[key]
        result.update(config)
        result["labeling_reuse_policy"] = REUSE_POLICY
        result["labeling_revision"] = labels_revision(result)
        if stats is not None:
            stats.update(counts)
        return result
    finally:
        cache.close()


def validate_semantic_labels(sem):
    """只读校验：要么全无名称，要么全部节点有完整、可核对的名称字段。"""
    nodes = sem.get("roots", []) + sem.get("subs", [])
    named = [n for n in nodes if "display_name" in n]
    if not named:
        return {}
    if len(named) != len(nodes) or any(k not in sem for k in GLOBAL_FIELDS):
        raise ValueError("semantic_labels_incomplete")
    config = {k: sem[k] for k in GLOBAL_FIELDS}
    for n in nodes:
        if any(k not in n for k in LABEL_FIELDS):
            raise ValueError("semantic_label_fields_missing:" + n["id"])
        members = {c for c, _ in n.get("concept_counts", [])[:16]} or {t[:60] for t in n.get("rep_titles", [])[:5]} or {"未识别主题"}
        _validate_output({k: n[k] for k in ("display_name", "label_status", "label_evidence")}, members)
        if "label_reused_from" in n and (not isinstance(n["label_reused_from"], str) or not HEX64.fullmatch(n["label_reused_from"])
                                         or n["label_reused_from"] == n["label_request_signature"]):
            raise ValueError("semantic_label_reuse_invalid:" + n["id"])
    if sem.get("labeling_revision") != labels_revision(sem):
        raise ValueError("semantic_labels_revision_mismatch")
    return {"labeling_version": sem["labeling_version"], "labeling_revision": sem["labeling_revision"]}
