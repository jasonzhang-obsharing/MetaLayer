"""Version-qualified navigation over a prebuilt concept hierarchy.

No graph construction or retrieval mutation occurs here. All per-call results
derive from one snapshot. Cursors bind the hierarchy revision, data snapshot and
query; a hierarchy revision alone does not identify SQLite or audit contents.
"""
import base64
import hashlib
import json
import re
import time

VERSION = "cluster-hierarchy-1.0"
SCOPES = ("all", "same_subcluster", "sibling_subclusters", "cross_root")
_REF = {"type": "string", "description": "完整结构引用：structure_revision:id；从本轮 clusters 返回值复制"}
_FORMAT = {"type": "string", "enum": ["text", "json"], "default": "text"}
_PAGE = {"limit": {"type": "integer", "minimum": 1, "maximum": 100, "default": 30},
         "cursor": {"type": "string", "description": "上页 next_cursor；其他参数须保持一致"}}
_VIEW = {"type": "string", "enum": ["link", "semantic"], "default": "link",
         "description": "link = 概念共现的链接簇（默认）；semantic = 笔记向量近邻分出的语义簇（引用形如 structure_revision:s3 或 s3/1）"}

TOOLS = [
    {"name": "clusters", "description": "主题大簇或子簇一览，返回方向名称与代表概念。format=json 列出全部大簇并分页，parent_id 返回直接子簇；默认文本保留大簇范围。引用绑定结构版本。view=semantic 列语义簇（笔记按向量相似度分出的簇，带代表笔记、区分度概念、目录与链接簇分布）。",
     "inputSchema": {"type": "object", "properties": {"parent_id": _REF, "view": _VIEW, "format": _FORMAT, **_PAGE}, "additionalProperties": False}},
    {"name": "cluster", "description": "读取大簇或子簇的方向名称、命名依据、父级路径、子簇及关联；代表概念保留。include_members=true 分页读取概念成员，笔记覆盖数按并集去重。传语义簇引用（sN 或 sN/M）或 view=semantic 时读语义簇：代表笔记、目录、来源、时间、链接簇分布与相邻语义簇。",
     "inputSchema": {"type": "object", "properties": {"cluster_id": _REF, "view": _VIEW, "include_members": {"type": "boolean", "default": False}, "format": _FORMAT, **_PAGE}, "required": ["cluster_id"], "additionalProperties": False}},
    {"name": "brief", "description": "概念研究脉络：规模、来源、时间演变、邻居和锚点笔记。include_hierarchy=true 附加同一快照的大簇到子簇路径，原 cluster 字段仍表示大簇。有语义层时附带该概念的笔记落在哪些语义簇。",
     "inputSchema": {"type": "object", "properties": {"concept": {"type": "string"}, "include_hierarchy": {"type": "boolean", "default": False}, "format": _FORMAT}, "required": ["concept"], "additionalProperties": False}},
    {"name": "neighbors", "description": "默认保持概念近邻文本；选择 scope 按同子簇、同大簇的其他子簇、跨大簇补查。或传 cluster_id 查询聚合边权的主题关联。概念与 cluster_id 二选一。语义簇引用（sN 或 sN/M）返回相邻语义簇（近邻边跨簇计数与 lift）。",
     "inputSchema": {"type": "object", "properties": {"concept": {"type": "string"}, "cluster_id": _REF, "view": _VIEW,
         "scope": {"type": "string", "enum": list(SCOPES), "default": "all"}, "format": _FORMAT, **_PAGE},
         "oneOf": [{"required": ["concept"], "not": {"required": ["cluster_id"]}}, {"required": ["cluster_id"], "not": {"required": ["concept"]}}], "additionalProperties": False}},
]


class StructureError(ValueError):
    pass


def _validate(name, args):
    if not isinstance(args, dict): raise StructureError("invalid_arguments: expected an object")
    schema = next(t["inputSchema"] for t in TOOLS if t["name"] == name)
    unknown = set(args) - set(schema["properties"])
    if unknown: raise StructureError("invalid_arguments: unknown fields " + ", ".join(sorted(unknown)))
    for key, value in args.items():
        spec = schema["properties"][key]
        typ = spec["type"]
        if typ == "string" and (not isinstance(value, str) or not value.strip()):
            raise StructureError(f"invalid_arguments: {key} must be a nonempty string")
        if typ == "boolean" and type(value) is not bool:
            raise StructureError(f"invalid_arguments: {key} must be a boolean")
        if typ == "integer" and (type(value) is not int or not spec["minimum"] <= value <= spec["maximum"]):
            raise StructureError(f"invalid_arguments: {key} must be an integer from 1 to 100")
        if "enum" in spec and value not in spec["enum"]:
            raise StructureError(f"invalid_arguments: {key} must be one of {spec['enum']}")
    for key in schema.get("required", []):
        if key not in args: raise StructureError(f"invalid_arguments: {key} is required")
    if name == "neighbors" and (("concept" in args) == ("cluster_id" in args)):
        raise StructureError("invalid_arguments: supply exactly one of concept and cluster_id")
    if name == "cluster" and ("limit" in args or "cursor" in args) and not args.get("include_members"):
        raise StructureError("invalid_arguments: member pagination requires include_members=true")


def _hierarchy(data):
    h = data["g"].get("hierarchy")
    if not h:
        raise StructureError("hierarchy_unavailable: current graph has no prebuilt hierarchy; legacy tools remain available")
    if h.get("version") != VERSION:
        raise StructureError("hierarchy_unavailable: unsupported prebuilt hierarchy version")
    revision = h.get("structure_revision", "")
    if not isinstance(revision, str) or not re.fullmatch(r"[0-9a-f]{64}", revision):
        raise StructureError("invalid_hierarchy: structure_revision must be a full SHA-256")
    if data.get("snapshot_revision") and data["snapshot_revision"] != revision:
        raise StructureError("invalid_hierarchy: published snapshot and hierarchy revisions differ")
    nodes = {n["id"]: n for n in h["nodes"]}
    return h, nodes


def _ref(h, node_id):
    return f"{h['structure_revision']}:{node_id}"


def _node(h, nodes, reference):
    if not isinstance(reference, str) or ":" not in reference:
        raise StructureError("invalid_cluster_ref: use the full structure_revision:id returned by clusters")
    revision, node_id = reference.split(":", 1)
    if revision != h["structure_revision"]:
        raise StructureError(f"stale_structure_ref: current structure_revision={h['structure_revision']}; restart navigation from clusters")
    if node_id not in nodes: raise StructureError("unknown_cluster: " + reference)
    return nodes[node_id]


def _reference(data):
    """全库材料日期（文件名或 frontmatter）的最新月份，不晚于当月；近四季窗口以它所在季度为终点。缓存在快照字典里。"""
    cached = data.get("_recency_ref")
    if cached is not None and cached[0] is data.get("ym"):
        return cached[1]
    now = time.localtime()
    cap = now.tm_year * 12 + now.tm_mon - 1
    months = [y * 12 + m - 1 for y, m in (data.get("ym") or {}).values() if y and m]
    past = [x for x in months if x <= cap]
    ref = None
    if past:
        end = max(past)
        start = end // 3 * 3 - 9
        ref = {"end": end, "start": start, "window": [_quarter(start), _quarter(end)],
               "share": round(sum(1 for x in months if x >= start) / len(months), 3)}
    data["_recency_ref"] = (data.get("ym"), ref)
    return ref


def _quarter(month):
    return f"{month // 12}Q{month % 12 // 3 + 1}"


def _ym(month):
    return f"{month // 12}-{month % 12 + 1:02d}"


def note_months(data, note_ids):
    ym = data.get("ym") or {}
    return sorted(y * 12 + m - 1 for y, m in (ym.get(n, (None, None)) for n in note_ids) if y and m)


def recency(data, note_ids):
    """一组笔记的材料新旧：只用文件名或 frontmatter 日期；日期不详的只计数。"""
    months = note_months(data, note_ids)
    out = {"dated": len(months), "undated": len(note_ids) - len(months)}
    if not months:
        return out
    k = len(months)
    out.update(first=_ym(months[0]), last=_ym(months[-1]), median=_ym(months[(k - 1) // 2]),
               middle_half=[_ym(months[(k - 1) // 4]), _ym(months[(3 * k - 1) // 4])])
    ref = _reference(data)
    if ref:
        out.update(recent_4q_share=round(sum(1 for x in months if x >= ref["start"]) / k, 3),
                   recent_window=ref["window"], library_recent_4q_share=ref["share"])
    return out


def by_recency(items):
    """按材料日期中位数由新到旧排；中位数相同再看近四季占比。没有日期的排最后。"""
    def key(x):
        r = x.get("recency") or {}
        return (r.get("dated", 0) > 0, r.get("median") or "", r.get("recent_4q_share") or 0)
    return sorted(items, key=key, reverse=True)


def recency_brief(item):
    r = item.get("recency") or {}
    return {"cluster_id": item.get("cluster_id"), "display_name": item.get("display_name"), "median": r.get("median"),
            "middle_half": r.get("middle_half"), "recent_4q_share": r.get("recent_4q_share"), "dated": r.get("dated", 0), "undated": r.get("undated", 0)}


def concepts_by_recency(data, groups, min_dated=5, top=5):
    """groups: [(概念, 笔记集合)]；按各自笔记的材料日期中位数排序，返回最新与最旧各 top 个。"""
    rows = []
    for concept, ids in groups:
        months = note_months(data, ids)
        if len(months) >= min_dated:
            rows.append({"concept": concept, "median": _ym(months[(len(months) - 1) // 2]), "dated": len(months)})
    rows.sort(key=lambda x: (x["median"], x["dated"]), reverse=True)
    newest = rows[:top]
    oldest = [r for r in reversed(rows[-top:]) if r not in newest]
    return {"newest": newest, "oldest": oldest, "ranked": len(rows), "min_dated": min_dated}


def _summary(data, h, node):
    names = data["g"]["names"]
    covered = set()
    for i in node["members"]: covered.update(data["notes_of"].get(names[i], ()))
    return {"id": node["id"], "cluster_id": _ref(h, node["id"]), "level": node["level"],
            "parent_id": _ref(h, node["parent_id"]) if node["parent_id"] else None,
            "root_id": node["root_id"], "concept_count": node["concept_count"],
            "note_count": len(covered), "child_count": len(node["children"]),
            "display_name": node.get("display_name"),
            "label_source": node.get("label_source"), "label_status": node.get("label_status"),
            "label_evidence": node.get("label_evidence", []),
            "representatives": [names[i] for i in node["representatives"][:8]],
            "is_residual": bool(node.get("is_residual", False)),
            "split_reason": node.get("split_reason"), "stop_reason": node.get("stop_reason"),
            "quality": node.get("quality", {}), "recency": recency(data, covered)}


def _envelope(h, data, **values):
    return {"structure_version": h["version"], "structure_revision": h["structure_revision"],
            "labeling_version": h.get("labeling_version"), "labeling_revision": h.get("labeling_revision"),
            "labeling_model": h.get("labeling_model"),
            "labeling_reasoning_effort": h.get("labeling_reasoning_effort"),
            "labeling_prompt_sha256": h.get("labeling_prompt_sha256"),
            "snapshot_id": data["snapshot_id"], **values}


def _page(items, h, name, args, data):
    limit = args.get("limit", 30)
    identity = {k: v for k, v in args.items() if k != "cursor"}
    signature = hashlib.sha256(json.dumps([name, identity], sort_keys=True, separators=(",", ":")).encode()).hexdigest()
    offset = 0
    if args.get("cursor"):
        try:
            raw = args["cursor"]
            if len(raw) > 2048: raise ValueError()
            token = json.loads(base64.urlsafe_b64decode(raw + "=" * (-len(raw) % 4)))
            if not isinstance(token, dict) or type(token.get("offset")) is not int or token["offset"] < 0: raise ValueError()
        except (ValueError, TypeError, UnicodeError):
            raise StructureError("invalid_cursor: restart this query without cursor") from None
        if token.get("revision") != h["structure_revision"]:
            raise StructureError("stale_cursor: structure changed; restart this query without cursor")
        if token.get("snapshot_id") != data["snapshot_id"]:
            raise StructureError("stale_cursor: data snapshot changed; restart this query without cursor")
        if token.get("query") != signature:
            raise StructureError("cursor_query_mismatch: retain the original arguments")
        offset = token["offset"]
        if offset > len(items): raise StructureError("invalid_cursor: offset is outside this result")
    end = min(len(items), offset + limit)
    next_cursor = None
    if end < len(items):
        token = {"revision": h["structure_revision"], "snapshot_id": data["snapshot_id"], "query": signature, "offset": end}
        next_cursor = base64.urlsafe_b64encode(json.dumps(token, separators=(",", ":")).encode()).decode().rstrip("=")
    return items[offset:end], {"total": len(items), "limit": limit, "next_cursor": next_cursor}


def _legacy_clusters(g):
    labels = {n["root_id"]: n.get("display_name") for n in g.get("hierarchy", {}).get("nodes", []) if n["level"] == 1}
    return "".join(f"[{c['id']:>2}] {c['size']:>5}  " + (labels[c["id"]] + " | " if labels.get(c["id"]) else "") + " · ".join(g["names"][i] for i in c["top"][:10]) + "\n"
                   for c in g["comms"] if c["size"] >= 6)


def _legacy_neighbors(b):
    if "error" in b: return b["error"]
    cn = b["cluster_names"]
    labels = b.get("cluster_display_names", {})
    lab = lambda i: f"[{i}] " + (labels[i] + " | " if labels.get(i) else "") + "/".join(cn.get(i, ["?"])[:3])
    return "\n".join([f"{b['concept']} 所属簇 {lab(b['cluster'])}",
        "簇内近邻: " + " · ".join(f"{o}({n})" for o, w, n in b["near_in"]),
        "跨簇近邻: " + " · ".join(f"{o}({n}) {lab(ci)}" for o, w, n, ci in b["near_cross"]),
        "结构双胞胎: " + " · ".join(f"{o}(共享{s}) {lab(ci)}" for o, s, ci, _ in b["twins"])])


def _path(data, h, nodes, index):
    return [_summary(data, h, nodes[n]) for n in h["node_paths"][index]]


def _scope_basis(nodes, path):
    if len(path) < 2: return "root_only"
    node = nodes[path[-1]]
    if node.get("is_residual", False): return "residual_group"
    if node.get("quality", {}).get("ensemble_boundary", {}).get("boundary_status") == "merge_split_sensitive":
        return "boundary_sensitive_subcluster"
    return "structural_subcluster"


def _cluster_neighbors(h, nodes, node, scope):
    if scope == "same_subcluster":
        raise StructureError("invalid_scope: same_subcluster applies to concept neighbors; use cluster to read members")
    if scope == "sibling_subclusters" and node["level"] != 2:
        raise StructureError("invalid_scope: sibling_subclusters requires a child cluster reference")
    level = node["level"]
    result = []
    for edge in h["edges"]:
        if edge["level"] != level: continue
        if edge["source"] == node["id"]: target = edge["target"]
        elif edge["target"] == node["id"]: target = edge["source"]
        else: continue
        other = nodes[target]
        if scope == "sibling_subclusters" and other["parent_id"] != node["parent_id"]: continue
        if scope == "cross_root" and other["root_id"] == node["root_id"]: continue
        result.append((other, edge["weight"]))
    return sorted(result, key=lambda x: (-x[1], x[0]["id"]))


def _render(result):
    # Keep revision-qualified references visible in text as well as JSON.
    return json.dumps(result, ensure_ascii=False, indent=1)


def dispatch(name, args, data=None):
    """Shared CLI/HTTP/stdio implementation; dictionaries map to MCP structuredContent."""
    import brief
    _validate(name, args)
    d = brief.load() if data is None else data
    if name == "clusters" and not any(k in args for k in ("parent_id", "limit", "cursor")) and args.get("format", "text") == "text":
        return _legacy_clusters(d["g"])
    if name == "brief":
        h, nodes = _hierarchy(d) if args.get("include_hierarchy") else (None, None)
        b = brief.concept_brief(args["concept"], d)
        if h and "error" not in b:
            index = {n: i for i, n in enumerate(d["g"]["names"])}.get(b["concept"])
            b.update(structure_version=h["version"], structure_revision=h["structure_revision"], snapshot_id=d["snapshot_id"],
                     labeling_version=h.get("labeling_version"), labeling_revision=h.get("labeling_revision"),
                     labeling_model=h.get("labeling_model"),
                     labeling_reasoning_effort=h.get("labeling_reasoning_effort"),
                     labeling_prompt_sha256=h.get("labeling_prompt_sha256"),
                     hierarchy_path=_path(d, h, nodes, index) if index is not None else [],
                     hierarchy_status="mapped" if index is not None else "concept_outside_graph")
        if args.get("format") == "json": return b
        text = brief.render(b)
        if h and "error" not in b: text += "\n── 层级\n" + _render({k: b[k] for k in ("structure_version", "structure_revision", "snapshot_id", "hierarchy_status", "hierarchy_path")})
        return text
    if name == "neighbors" and set(args) <= {"concept", "format"} and args.get("format", "text") == "text":
        return _legacy_neighbors(brief.concept_brief(args["concept"], d))
    h, nodes = _hierarchy(d)
    if name == "clusters":
        parent = _node(h, nodes, args["parent_id"]) if args.get("parent_id") else None
        ids = parent["children"] if parent else h["roots"]
        page, meta = _page(ids, h, name, args, d)
        result = _envelope(h, d, parent_id=_ref(h, parent["id"]) if parent else None,
                           items=[_summary(d, h, nodes[i]) for i in page], **meta,
                           total_root_count=len(h["roots"]), total_concept_count=len(d["g"]["names"]))
    elif name == "cluster":
        node = _node(h, nodes, args["cluster_id"])
        ancestors = []; current = node
        while current:
            ancestors.append(_summary(d, h, current))
            current = nodes[current["parent_id"]] if current["parent_id"] else None
        result = _envelope(h, d, **_summary(d, h, node), ancestry=list(reversed(ancestors)),
                           children=[_summary(d, h, nodes[i]) for i in node["children"][:100]],
                           children_truncated=len(node["children"]) > 100)
        neighbors = _cluster_neighbors(h, nodes, node, "all")
        result["related_clusters"] = [{**_summary(d, h, n), "weight": w} for n, w in neighbors[:10]]
        result["related_cluster_count"] = len(neighbors)
        result["children_by_recency"] = [recency_brief(c) for c in by_recency(result["children"])]
        names = d["g"]["names"]
        result["concepts_by_recency"] = concepts_by_recency(d, [(names[i], d["notes_of"].get(names[i], ())) for i in node["members"]])
        if args.get("include_members"):
            page, meta = _page(node["members"], h, name, args, d)
            result["members"] = [{"node_id": i, "concept": d["g"]["names"][i], "hierarchy_path": [_ref(h, n) for n in h["node_paths"][i]],
                                  "hierarchy_display_path": [nodes[n].get("display_name") for n in h["node_paths"][i]]} for i in page]
            result["member_page"] = meta
    else:
        scope = args.get("scope", "all")
        if args.get("cluster_id"):
            node = _node(h, nodes, args["cluster_id"])
            pairs = _cluster_neighbors(h, nodes, node, scope)
            page, meta = _page(pairs, h, name, args, d)
            result = _envelope(h, d, cluster_id=_ref(h, node["id"]), scope=scope,
                               items=[{**_summary(d, h, n), "weight": w} for n, w in page], **meta)
        else:
            concept = brief.resolve(args["concept"], d)
            if not isinstance(concept, str): raise StructureError("concept_unresolved: use an exact canonical concept name")
            indices = {n: i for i, n in enumerate(d["g"]["names"])}
            if concept not in indices: raise StructureError("concept_outside_graph: concept has no graph node")
            path = h["node_paths"][indices[concept]]
            pairs = []
            for other, (weight, count) in d["nb"].get(concept, {}).items():
                op = h["node_paths"][indices[other]]
                if scope == "same_subcluster" and not (len(path) == 2 and len(op) == 2 and path[-1] == op[-1]): continue
                if scope == "sibling_subclusters" and not (len(path) == 2 and len(op) == 2 and path[0] == op[0] and path[-1] != op[-1]): continue
                if scope == "cross_root" and path[0] == op[0]: continue
                pairs.append({"concept": other, "node_id": indices[other], "weight": weight, "cooccurrence_notes": count,
                              "hierarchy_path": [_ref(h, i) for i in op],
                              "hierarchy_display_path": [nodes[i].get("display_name") for i in op], "scope_basis": _scope_basis(nodes, op)})
            pairs.sort(key=lambda x: (-x["weight"], x["concept"]))
            page, meta = _page(pairs, h, name, args, d)
            result = _envelope(h, d, concept=concept, scope=scope, hierarchy_path=[_ref(h, i) for i in path],
                               hierarchy_display_path=[nodes[i].get("display_name") for i in path],
                               scope_available=len(path) == 2 or scope in ("all", "cross_root"),
                               scope_basis=_scope_basis(nodes, path), items=page, **meta)
    return result if args.get("format") == "json" else _render(result)


def status(cache_root=None):
    """Read-only feature identity; missing hierarchy does not disable legacy tools."""
    import brief
    paths = None
    try:
        paths = brief._paths(cache_root)
        with open(paths["graph"], encoding="utf-8") as f: graph = json.load(f)
        h, _ = _hierarchy({"g": graph, "snapshot_revision": paths.get("revision")})
        return {"available": True, "structure_version": h["version"], "structure_revision": h["structure_revision"],
                "labeling_available": bool(h.get("labeling_version")),
                "labeling_version": h.get("labeling_version"), "labeling_revision": h.get("labeling_revision"),
                "labeling_model": h.get("labeling_model"),
                "labeling_reasoning_effort": h.get("labeling_reasoning_effort"),
                "labeling_prompt_sha256": h.get("labeling_prompt_sha256"),
                "named_cluster_count": sum(bool(n.get("display_name")) for n in h["nodes"]),
                "labeling_reuse_policy": h.get("labeling_reuse_policy"),
                "link_clusters": {k: (graph.get("stats", {}).get("link_clusters") or {}).get(k)
                                  for k in ("method", "fresh_reason", "fresh_at", "modularity_fresh", "modularity_warm")},
                "reused_name_count": sum(bool(n.get("label_reused_from")) for n in h["nodes"]),
                "snapshot_id": brief.snapshot_id(paths),
                "generation": paths.get("generation"), "producer": paths.get("producer"),
                "root_count": len(h["roots"]), "subcluster_count": sum(n["level"] == 2 for n in h["nodes"]),
                "concept_count": len(graph["names"])}
    except (OSError, ValueError, KeyError) as exc:
        return {"available": False, "structure_version": None, "structure_revision": None, "snapshot_id": None,
                "generation": paths.get("generation") if paths else None,
                "producer": paths.get("producer") if paths else None, "reason": str(exc)}
