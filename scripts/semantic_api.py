"""语义视角的查询：读 graph["semantic"]（semantic_layer 的产物），供 MCP 的 clusters / cluster / neighbors（view=semantic）、
brief 的语义分布、search / evolve / relations 的语义簇引用解析使用。引用格式与链接簇相同：structure_revision:sN 或 structure_revision:sN/M。
"""
import collections
import math
import re
import threading

from structure_api import StructureError, _hierarchy, by_recency, concepts_by_recency, recency, recency_brief

RE_SID = re.compile(r"^s\d+(/\d+)?$")
_index, _lock = {}, threading.RLock()


def available(data):
    return isinstance(data.get("g", {}).get("semantic"), dict) and data["g"]["semantic"].get("version") == "semantic-clusters-1.0"


def is_semantic_ref(reference):
    return isinstance(reference, str) and ":" in reference and bool(RE_SID.match(reference.split(":", 1)[1]))


def _sem(data):
    if not available(data):
        raise StructureError("semantic_unavailable: 当前结构快照没有语义层（等下一次夜间构建，或该代构建时语义层被关闭）")
    return data["g"]["semantic"]


def _idx(data):
    """按快照缓存：path→位置、簇→成员位置。"""
    key = data.get("snapshot_id")
    with _lock:
        if key in _index:
            return _index[key]
        sem = _sem(data)
        by_path = {p: i for i, p in enumerate(sem["paths"])}
        root_members, sub_members = collections.defaultdict(list), collections.defaultdict(list)
        for i, row in enumerate(sem["nodes"]):
            root_members[row[2]].append(i)
            if row[3] >= 0:
                sub_members[row[3]].append(i)
        nodes = {r["id"]: r for r in sem["roots"]}
        nodes.update({s["id"]: s for s in sem["subs"]})
        root_pos = {r["id"]: k for k, r in enumerate(sem["roots"])}
        sub_pos = {s["id"]: k for k, s in enumerate(sem["subs"])}
        nid_by_path = {v["path"]: k for k, v in data.get("notes", {}).items()}
        nid_of = [nid_by_path.get(p) for p in sem["paths"]]
        _index.clear()
        _index[key] = {"by_path": by_path, "root_members": root_members, "sub_members": sub_members, "nodes": nodes, "root_pos": root_pos, "sub_pos": sub_pos,
                       "nid_of": nid_of, "recency": {}}
        return _index[key]


def ref(data, sid):
    h, _ = _hierarchy(data)
    return f"{h['structure_revision']}:{sid}"


def resolve(data, reference):
    h, _ = _hierarchy(data)
    if not is_semantic_ref(reference):
        raise StructureError("invalid_cluster_ref: 语义簇引用形如 structure_revision:s3 或 s3/1，从 clusters(view=semantic) 复制")
    revision, sid = reference.split(":", 1)
    if revision != h["structure_revision"]:
        raise StructureError(f"stale_structure_ref: current structure_revision={h['structure_revision']}; restart navigation from clusters")
    node = _idx(data)["nodes"].get(sid)
    if node is None:
        raise StructureError("unknown_cluster: " + reference)
    return node


def member_positions(data, node):
    ix = _idx(data)
    return ix["root_members"][ix["root_pos"][node["id"]]] if node["level"] == 1 else ix["sub_members"][ix["sub_pos"][node["id"]]]


def paths_of(data, node):
    sem = _sem(data)
    return {sem["paths"][i] for i in member_positions(data, node)}


def note_ids_of(data, node):
    nid_of = _idx(data)["nid_of"]
    return {nid_of[i] for i in member_positions(data, node) if nid_of[i] is not None}


def node_recency(data, node):
    """簇内笔记的材料新旧（按快照缓存）。不在结构库里的向量笔记算日期不详。"""
    ix = _idx(data)
    if node["id"] not in ix["recency"]:
        r = recency(data, note_ids_of(data, node))
        r["undated"] += sum(1 for i in member_positions(data, node) if ix["nid_of"][i] is None)
        ix["recency"][node["id"]] = r
    return ix["recency"][node["id"]]


def _concept_recency(data, node, top=30):
    ids = note_ids_of(data, node)
    per_note = data.get("per_note") or {}
    groups = [(c, {n for n in ids if c in per_note.get(n, ())}) for c, _ in node.get("concept_counts", [])[:top]]
    return concepts_by_recency(data, groups, min_dated=3)


def summary(data, node, evidence=True):
    sem = _sem(data)
    names = dict(zip(sem["link_ids"], sem["link_names"]))
    out = {"cluster_id": ref(data, node["id"]), "id": node["id"], "level": node["level"], "size": node["size"],
           "display_name": node.get("display_name"), "label_status": node.get("label_status"),
           "concepts": [c for c, _ in node.get("concept_counts", [])[:8]], "representatives": [r["title"] for r in node.get("reps", [])[:5]],
           "folders": node.get("folders", [])[:4], "sources": node.get("sources", {}), "span": node.get("span"),
           "link_purity": node.get("link_purity"), "link_groups": [[names.get(g, g), v] for g, v in node.get("link_groups", [])[:3]],
           "child_count": len(node.get("subs", [])) if node["level"] == 1 else 0, "parent_id": ref(data, node["root"]) if node["level"] == 2 else None,
           "recency": node_recency(data, node)}
    if evidence:
        out["label_evidence"] = node.get("label_evidence", [])
        out["representative_paths"] = [r["path"] for r in node.get("reps", [])[:5]]
    return out


def envelope(data, **values):
    sem = _sem(data)
    h, _ = _hierarchy(data)
    return {"view": "semantic", "semantic_version": sem["version"], "structure_revision": h["structure_revision"], "snapshot_id": data["snapshot_id"],
            "labeling_version": sem.get("labeling_version"), "labeling_revision": sem.get("labeling_revision"), "built": sem.get("built"), **values}


def clusters(data, args):
    sem = _sem(data)
    limit = int(args.get("limit", 30))
    if args.get("parent_id"):
        parent = resolve(data, args["parent_id"])
        if parent["level"] != 1:
            raise StructureError("invalid_arguments: parent_id must be a semantic root cluster")
        items = [_idx(data)["nodes"][s] for s in parent["subs"]]
        residual = parent.get("residual", 0)
        result = envelope(data, parent_id=args["parent_id"], items=[summary(data, s, False) for s in items[:limit]], total=len(items), residual_notes=residual)
    else:
        roots = sorted(sem["roots"], key=lambda r: -r["size"])
        result = envelope(data, parent_id=None, items=[summary(data, r, False) for r in roots[:limit]], total=len(roots), note_count=sem["stats"]["notes"],
                          stability=sem.get("stability"), layout_mode=sem.get("layout_mode"))
    return result


def cluster(data, args):
    node = resolve(data, args["cluster_id"])
    out = envelope(data, **summary(data, node))
    if node["level"] == 1:
        out["children"] = [summary(data, _idx(data)["nodes"][s], False) for s in node.get("subs", [])]
        out["residual_notes"] = node.get("residual", 0)
    else:
        out["ancestry"] = [summary(data, _idx(data)["nodes"][node["root"]], False)]
    out["quarters"] = node.get("quarters", {})
    if out.get("children"):
        out["children_by_recency"] = [recency_brief(c) for c in by_recency(out["children"])]
    out["concepts_by_recency"] = _concept_recency(data, node)
    out["related_clusters"] = _relations_for(data, node, 8)
    return out


def _relations_for(data, node, limit):
    sem = _sem(data)
    rows = sem["relations"]["roots" if node["level"] == 1 else "subs"]
    nodes = _idx(data)["nodes"]
    out = []
    for r in rows:
        if node["id"] not in (r["a"], r["b"]):
            continue
        other = nodes.get(r["b"] if r["a"] == node["id"] else r["a"])
        if other is None:
            continue
        mine = r["share_of_a"] if r["a"] == node["id"] else r["share_of_b"]
        theirs = r["share_of_b"] if r["a"] == node["id"] else r["share_of_a"]
        out.append({**summary(data, other, False), "cross_edges": r["cross_edges"], "lift": r["lift"], "share_own": mine, "share_other": theirs,
                    "bridge_notes": r["bridge_notes"]})
    out.sort(key=lambda x: -(x["cross_edges"] * min(x["lift"], 3.0)))
    return out[:limit]


def neighbors(data, args):
    node = resolve(data, args["cluster_id"])
    items = _relations_for(data, node, int(args.get("limit", 30)))
    return envelope(data, cluster_id=args["cluster_id"], scope="semantic_edges", items=items, total=len(items),
                    method="跨簇近邻边数 ÷ 随机预期 = lift；share_own 是这些边占本簇对外连接的比例")


def relations(data, args):
    return neighbors(data, args)


def distribution(data, note_ids, top=5):
    """一组笔记（例如某概念的笔记）落在哪些语义簇：[(summary-lite, count, share)]。"""
    if not available(data):
        return None
    sem = _sem(data)
    ix = _idx(data)
    pos = [ix["by_path"].get(data["notes"][nid]["path"]) for nid in note_ids]
    pos = [p for p in pos if p is not None]
    if not pos:
        return {"covered": 0, "roots": [], "subs": []}
    rc = collections.Counter(sem["nodes"][p][2] for p in pos)
    sc = collections.Counter(sem["nodes"][p][3] for p in pos if sem["nodes"][p][3] >= 0)
    lite = lambda node, c: {"cluster_id": ref(data, node["id"]), "display_name": node.get("display_name"), "concepts": [x for x, _ in node.get("concept_counts", [])[:4]],
                            "size": node["size"], "notes": c, "share": round(c / len(pos), 3)}
    # 相当于均匀分布在几个语义大簇里（熵的指数）：接近 1 = 只在一类内容里出现；≥4 = 横跨几类内容，宜分别取证
    effective = math.exp(-sum(c / len(pos) * math.log(c / len(pos)) for c in rc.values()))
    return {"covered": len(pos), "effective_roots": round(effective, 1), "top_root_share": round(rc.most_common(1)[0][1] / len(pos), 3),
            "roots": [lite(sem["roots"][k], c) for k, c in rc.most_common(top)], "subs": [lite(sem["subs"][k], c) for k, c in sc.most_common(top)]}


def render_distribution(dist):
    if not dist:
        return ""
    if not dist["covered"]:
        return "\n── 语义视角\n  这些笔记没有向量（未索引或太短）"
    name = lambda x: (x["display_name"] or " · ".join(x["concepts"][:3])) + f" [{x['cluster_id'].split(':', 1)[1]}]"
    L = [f"\n── 语义视角（{dist['covered']} 篇有向量）"]
    if dist.get("effective_roots") is not None:
        e = dist["effective_roots"]
        reading = "横跨几类内容，宜按下列大簇分别取证" if e >= 4 else "基本只在一类内容里出现" if e <= 1.6 else "集中在两三类内容"
        L.append(f"  内容分布  最大的大簇占 {dist['top_root_share']:.0%}，相当于均匀分布在 {e:.1f} 个大簇里：{reading}")
    L.append("  大簇  " + " · ".join(f"{name(x)} {x['notes']}篇({x['share']:.0%})" for x in dist["roots"]))
    if dist["subs"]:
        L.append("  子簇  " + " · ".join(f"{name(x)} {x['notes']}篇" for x in dist["subs"]))
    return "\n".join(L)


def render_recency(r):
    """材料日期的一行说明；r 来自 structure_api.recency。"""
    if not r or not r.get("dated"):
        return f"没有可用的材料日期（日期不详 {(r or {}).get('undated', 0)} 篇）"
    text = f"中位 {r['median']}，中间一半 {r['middle_half'][0]} → {r['middle_half'][1]}"
    if r.get("recent_4q_share") is not None:
        text += f"，近四季（{r['recent_window'][0]}–{r['recent_window'][1]}）占 {r['recent_4q_share']:.0%}（全库 {r['library_recent_4q_share']:.0%}）"
    return text + f"；最早 {r['first']}，最新 {r['last']}；日期不详 {r['undated']} 篇"


def render_concept_recency(c):
    if not c or not c.get("newest"):
        return ""
    fmt = lambda xs: " · ".join(f"{x['concept']} {x['median']}" for x in xs)
    return f"较新 {fmt(c['newest'])}" + (f"｜较旧 {fmt(c['oldest'])}" if c.get("oldest") else "")


def _name(s):
    return (s.get("display_name") or " · ".join(s["concepts"][:3]) or s["id"]) + f" [{s['id']}]"


def render(name, result):
    if name == "clusters":
        L = [f"语义簇（{'子簇' if result.get('parent_id') else '大簇'}，共 {result['total']}；引用 = structure_revision:id，从本结果复制）"]
        if result.get("stability"):
            st = result["stability"]
            L.append(f"  与上一代相比：{st['common_notes']} 篇共有，{st['same_root_share']:.1%} 仍在同一大簇，{st['same_sub_share']:.1%} 仍在同一子簇，新增 {st['new_notes']} 篇；布局 {st['layout_mode']}")
        for it in result["items"]:
            rc = it.get("recency") or {}
            L.append(f"  {it['size']:>5}  {_name(it)}  {it.get('label_status') or ''}  代表概念 {' · '.join(it['concepts'][:4])}  目录 {it['folders'][0][0][:40] if it['folders'] else '—'}"
                     + (f"  材料中位 {rc['median']}" if rc.get("median") else "") + (f"  近四季 {rc['recent_4q_share']:.0%}" if rc.get("recent_4q_share") is not None else "")
                     + (f"  子簇 {it['child_count']}" if it["child_count"] else ""))
        return "\n".join(L)
    if name == "cluster":
        r = result
        L = [f"{'语义大簇' if r['level'] == 1 else '语义子簇'} {_name(r)}  {r['size']} 篇  {r.get('label_status') or ''}",
             f"  区分度最高的概念  {' · '.join(r['concepts'])}", f"  代表笔记  " + "；".join(r["representatives"]),
             f"  目录  " + " · ".join(f"{f} {v}" for f, v in r["folders"]), f"  来源  " + " · ".join(f"{k} {v}" for k, v in r["sources"].items()),
             "  材料日期  " + render_recency(r.get("recency")),
             f"  链接簇分布  " + " · ".join(f"{g} {v}" for g, v in r["link_groups"]) + f"（最大一块占 {r['link_purity']:.0%}）" if r["link_groups"] else "  链接簇分布  —"]
        if r.get("children"):
            L.append("  子簇  " + "；".join(f"{_name(c)} {c['size']}篇" for c in r["children"]) + (f"；未细分 {r['residual_notes']} 篇" if r.get("residual_notes") else ""))
        if r.get("children_by_recency"):
            L.append("  子簇新旧（按材料日期中位数由新到旧）  " + "；".join(
                f"{c['display_name'] or c['cluster_id'].split(':', 1)[1]} [{c['cluster_id'].split(':', 1)[1]}] " + (f"中位 {c['median']}" if c["median"] else "无日期")
                + (f"，近四季 {c['recent_4q_share']:.0%}" if c.get("recent_4q_share") is not None else "") for c in r["children_by_recency"]))
        if render_concept_recency(r.get("concepts_by_recency")):
            L.append("  区分度概念的新旧（簇内提到它的笔记的日期中位数）  " + render_concept_recency(r["concepts_by_recency"]))
        if r.get("related_clusters"):
            L.append("  相邻语义簇  " + "；".join(f"{_name(c)} 跨簇边 {c['cross_edges']} lift {c['lift']}" for c in r["related_clusters"][:6]))
        return "\n".join(L)
    if name in ("neighbors", "relations"):
        L = [f"语义簇 {result['cluster_id'].split(':', 1)[1]} 的相邻簇（近邻边跨簇计数；lift = 相对随机预期）"]
        for it in result["items"]:
            L.append(f"  {_name(it)}  跨簇边 {it['cross_edges']}  lift {it['lift']}  占本簇 {it['share_own']:.0%} / 占对方 {it['share_other']:.0%}  桥接：" + "；".join(b["title"][:40] for b in it["bridge_notes"]))
        return "\n".join(L)
    return str(result)


def dispatch(name, args, data):
    fn = {"clusters": clusters, "cluster": cluster, "neighbors": neighbors, "relations": relations}[name]
    result = fn(data, args)
    return result if args.get("format") == "json" else render(name, result)
