"""簇间定量关系：把每篇笔记按其概念分到若干叶子簇，同时落在两个簇里的笔记就是这两个簇的桥接证据。

分组规则：笔记里出现的概念按 idf 加权，落到某个叶子簇的权重占比 ≥ MIN_SHARE 且该簇至少 MIN_GROUP_CONCEPTS 个概念时，
笔记属于该簇；概念太少（<3）或太多（>MAX_CONCEPTS，索引页）的笔记不参与。叶子簇 = 层级里没有子簇、概念数 ≥ MIN_LEAF_CONCEPTS
且不是“未细分成员”容器的节点。给出桥接篇数、lift、双向占比、首次接触期、近四期走势与证据笔记；零模型。
"""
import collections
import math
import re
import threading

import structure_api as api
from sources import SRC_CN

MIN_LEAF_CONCEPTS, MIN_SHARE, MIN_GROUP_CONCEPTS, MAX_CONCEPTS, MIN_PAIR = 25, 0.2, 2, 150, 3
# 研究项目的草稿文件（round_x、notes_*、research_state…）什么概念都沾，作证据时排到最后，并在结果里单独计数
SCRATCH = re.compile(r"^(r\d+_\w*|notes?_.*|round_.*|research_state|image_manifest|full|comps_data|.*_info|.*_plan|.*_state|.*_gap-\d+)$", re.I)
_cache, _lock = {}, threading.RLock()


def is_scratch(note):
    return "Drafts/" in note.get("path", "") or bool(SCRATCH.match(note.get("title") or ""))


class Groups:
    def __init__(self, data):
        self.h, self.nodes = api._hierarchy(data)
        names = data["g"]["names"]
        has_children = {n["id"]: bool(n.get("children")) for n in self.h["nodes"]}
        self.leaves = {n["id"] for n in self.h["nodes"] if not has_children[n["id"]] and not n.get("is_residual")
                       and n["concept_count"] >= MIN_LEAF_CONCEPTS}
        self.root_of = {n["id"]: (n["parent_id"] or n["id"]) for n in self.h["nodes"]}
        self.concept_leaf = {names[i]: n["id"] for n in self.h["nodes"] if n["id"] in self.leaves for i in n["members"]}
        n_total, df = max(1, len(data["notes"])), data.get("df", {})
        self.note_groups = {}
        for nid, cs in data["per_note"].items():
            cs = [c for c in cs if c in self.concept_leaf]
            if len(cs) < 3 or len(cs) > MAX_CONCEPTS:
                continue
            w, cnt = collections.Counter(), collections.Counter()
            for c in cs:
                g = self.concept_leaf[c]
                w[g] += math.log(n_total / max(df.get(c, 1), 1)) + 1e-6
                cnt[g] += 1
            tot = sum(w.values())
            keep = {g: round(v / tot, 3) for g, v in w.items() if v / tot >= MIN_SHARE and cnt[g] >= MIN_GROUP_CONCEPTS}
            if keep:
                self.note_groups[nid] = keep
        self.size = collections.Counter(g for gs in self.note_groups.values() for g in gs)
        self.period = {nid: data["notes"][nid].get("q") for nid in self.note_groups}
        # 期的序列取自全库笔记（不只是分了组的），近 4 期 / 前 4 期按库里实际有材料的季度数
        self.periods = sorted({n.get("q") for n in data["notes"].values() if n.get("q") and "2000" <= n["q"][:4] <= "2100"})
        self.recent, self.earlier = self.periods[-4:], self.periods[-8:-4]

    def leaves_under(self, node):
        if node["id"] in self.leaves:
            return {node["id"]}
        return {c for c in node.get("children", []) if c in self.leaves}


def groups_for(data):
    key = (data.get("snapshot_id"), data.get("snapshot_revision"))
    with _lock:
        g = _cache.get(key)
        if g is None:
            g = Groups(data)
            _cache.clear()
            _cache[key] = g
        return g


def _brief(data, G, node_id):
    node = G.nodes[node_id]
    names = data["g"]["names"]
    return {"cluster_id": api._ref(G.h, node["id"]), "level": node["level"], "display_name": node.get("display_name"),
            "representatives": [names[i] for i in node["representatives"][:4]], "concept_count": node["concept_count"]}


def _evidence(data, G, notes_map, own_share, limit):
    """证据笔记：先排除日更/日记（它们什么都沾），再按两边份额的较小值（越平衡越像“桥”）、再按期新旧。"""
    rows = []
    for nid, (so, st) in notes_map.items():
        n = data["notes"][nid]
        rows.append({"path": n["path"], "title": n.get("title") or n["path"].rsplit("/", 1)[-1][:-3], "period": G.period.get(nid),
                     "source": SRC_CN.get(n.get("src"), n.get("src")), "share_own": so, "share_other": st, "balance": round(min(so, st), 3),
                     "_low": n.get("src") in ("update", "diary") or is_scratch(n)})
    rows.sort(key=lambda r: (r["_low"], -r["balance"], r["period"] or "", r["path"]))
    return [{k: v for k, v in r.items() if k != "_low"} for r in rows[:limit]]


def _strength(item):
    """排序用：桥接篇数乘以 lift（封顶 3），避免最大的簇霸占每张榜单。"""
    return item["bridge_notes"] * min(item["lift"], 3.0)


def relations_for(data, ref, other=None, limit=20, evidence=5):
    """一个簇与其他簇的关系。输入是叶子簇时对方按叶子簇计；输入是大簇时对方按大簇聚合。"""
    G = groups_for(data)
    node = api._node(G.h, G.nodes, ref)
    own = G.leaves_under(node)
    if not own:
        raise api.StructureError("cluster_has_no_leaf_groups: 该簇太小或只是未细分容器，没有可比较的分组")
    aggregate = node["id"] not in G.leaves
    other_node = api._node(G.h, G.nodes, other) if other else None
    other_leaves = G.leaves_under(other_node) if other_node else None
    if other_node is not None and not other_leaves:
        raise api.StructureError("cluster_has_no_leaf_groups: 对方簇没有可比较的分组")
    own_notes = {nid for nid, gs in G.note_groups.items() if any(g in own for g in gs)}
    targets = collections.defaultdict(dict)
    for nid in own_notes:
        gs = G.note_groups[nid]
        so = max(v for g, v in gs.items() if g in own)
        for g, v in gs.items():
            if g in own:
                continue
            if other_leaves is not None:
                if g not in other_leaves:
                    continue
                key = other_node["id"]
            else:
                key = G.root_of[g] if aggregate else g
                if aggregate and key == node["id"]:
                    continue
            prev = targets[key].get(nid)
            if prev is None or v > prev[1]:
                targets[key][nid] = (so, v)
    size_key = collections.Counter()
    for nid, gs in G.note_groups.items():
        keys = set()
        for g in gs:
            if other_leaves is not None:
                if g in other_leaves:
                    keys.add(other_node["id"])
            else:
                keys.add(G.root_of[g] if aggregate else g)
        size_key.update(keys)
    N = max(1, len(G.note_groups))
    items = []
    for key, notes_map in targets.items():
        n = len(notes_map)
        if n < MIN_PAIR and other_leaves is None:
            continue
        by_p = collections.Counter(G.period.get(nid) for nid in notes_map)
        known = sorted(p for p in by_p if p in G.periods)
        recent, earlier = sum(by_p[p] for p in G.recent), sum(by_p[p] for p in G.earlier)
        items.append({"other": _brief(data, G, key), "bridge_notes": n, "scratch_notes": sum(1 for nid in notes_map if is_scratch(data["notes"][nid])),
                      "lift": round(n * N / (len(own_notes) * max(size_key[key], 1)), 2),
                      "share_own": round(n / len(own_notes), 3), "share_other": round(n / max(size_key[key], 1), 3),
                      "first_period": known[0] if known else None, "last_period": known[-1] if known else None,
                      "recent_4": recent, "previous_4": earlier,
                      "trend_ratio": round(recent / earlier, 2) if earlier else None,
                      "by_period": {p: by_p[p] for p in known[-8:]},
                      "evidence": _evidence(data, G, notes_map, None, evidence)})
    items.sort(key=lambda x: (-_strength(x), -x["bridge_notes"], x["other"]["cluster_id"]))
    result = api._envelope(G.h, data, cluster=_brief(data, G, node["id"]), aggregated_by="root" if aggregate else "leaf",
                           note_count=len(own_notes), grouped_notes_total=N, recent_periods=G.recent, previous_periods=G.earlier,
                           total=len(items), items=items[:limit], min_bridge_notes=MIN_PAIR if other_leaves is None else 0,
                           method="桥接笔记 = 同时按概念分到两个簇的笔记；lift = 桥接篇数 ÷ 独立时的期望篇数；排序 = 篇数 × min(lift, 3)；走势 = 近 4 季 ÷ 前 4 季")
    return result


def rising(data, limit=30, min_recent=5, min_ratio=2.0, evidence=3):
    """全库正在变强的叶子簇关系：近 4 季桥接 ≥ min_recent 篇，且是前 4 季的 min_ratio 倍以上（前 4 季为 0 也算）。"""
    G = groups_for(data)
    pairs = collections.defaultdict(dict)
    for nid, gs in G.note_groups.items():
        ks = sorted(gs)
        for i in range(len(ks)):
            for j in range(i + 1, len(ks)):
                pairs[(ks[i], ks[j])][nid] = (gs[ks[i]], gs[ks[j]])
    N = max(1, len(G.note_groups))
    items = []
    for (a, b), notes_map in pairs.items():
        by_p = collections.Counter(G.period.get(nid) for nid in notes_map)
        recent, earlier = sum(by_p[p] for p in G.recent), sum(by_p[p] for p in G.earlier)
        if recent < min_recent or (earlier and recent / earlier < min_ratio):
            continue
        known = sorted(p for p in by_p if p in G.periods)
        items.append({"a": _brief(data, G, a), "b": _brief(data, G, b), "bridge_notes": len(notes_map),
                      "scratch_notes": sum(1 for nid in notes_map if is_scratch(data["notes"][nid])),
                      "lift": round(len(notes_map) * N / (G.size[a] * G.size[b]), 2),
                      "first_period": known[0] if known else None, "recent_4": recent, "previous_4": earlier,
                      "trend_ratio": round(recent / earlier, 2) if earlier else None,
                      "evidence": _evidence(data, G, notes_map, None, evidence)})
    items.sort(key=lambda x: (-x["recent_4"], -(x["trend_ratio"] or 99), x["a"]["cluster_id"]))
    return api._envelope(G.h, data, recent_periods=G.recent, previous_periods=G.earlier, min_recent=min_recent, min_ratio=min_ratio,
                         grouped_notes_total=N, total=len(items), items=items[:limit])


def top_pairs(data, limit=150, min_notes=None, evidence=10, concepts=6, min_lift=0.0):
    """全库最强的叶子簇对（排序 = 桥接篇数 × min(lift, 3)），给模型概括和 Dashboard 用。
    每对附：两边在桥接笔记里最常出现的概念（各自一侧）、证据笔记标题。草稿占三成以上的簇对不要。"""
    G = groups_for(data)
    min_notes = MIN_PAIR if min_notes is None else min_notes
    pairs = collections.defaultdict(dict)
    for nid, gs in G.note_groups.items():
        ks = sorted(gs)
        for i in range(len(ks)):
            for j in range(i + 1, len(ks)):
                pairs[(ks[i], ks[j])][nid] = (gs[ks[i]], gs[ks[j]])
    N = max(1, len(G.note_groups))
    items = []
    for (a, b), notes_map in pairs.items():
        n = len(notes_map)
        if n < min_notes:
            continue
        scratch = sum(1 for nid in notes_map if is_scratch(data["notes"][nid]))
        if scratch / n >= 0.3 or n * N / (G.size[a] * G.size[b]) < min_lift:
            continue
        by_p = collections.Counter(G.period.get(nid) for nid in notes_map)
        known = sorted(p for p in by_p if p in G.periods)
        recent, earlier = sum(by_p[p] for p in G.recent), sum(by_p[p] for p in G.earlier)
        side = {a: collections.Counter(), b: collections.Counter()}
        for nid in notes_map:
            for c in data["per_note"].get(nid, ()):
                g = G.concept_leaf.get(c)
                if g in side:
                    side[g][c] += 1
        items.append({"a": _brief(data, G, a), "b": _brief(data, G, b), "bridge_notes": n, "scratch_notes": scratch,
                      "lift": round(n * N / (G.size[a] * G.size[b]), 2), "share_a": round(n / max(G.size[a], 1), 3), "share_b": round(n / max(G.size[b], 1), 3),
                      "first_period": known[0] if known else None, "last_period": known[-1] if known else None,
                      "recent_4": recent, "previous_4": earlier, "trend_ratio": round(recent / earlier, 2) if earlier else None,
                      "concepts_a": [c for c, _ in side[a].most_common(concepts)], "concepts_b": [c for c, _ in side[b].most_common(concepts)],
                      "evidence": _evidence(data, G, notes_map, None, evidence),
                      "_titles": {(data["notes"][nid].get("title") or data["notes"][nid]["path"].rsplit("/", 1)[-1][:-3])[:120]: data["notes"][nid]["path"] for nid in notes_map}})
    items.sort(key=lambda x: (-_strength(x), -x["bridge_notes"], x["a"]["cluster_id"], x["b"]["cluster_id"]))
    return api._envelope(G.h, data, grouped_notes_total=N, total=len(items), items=items[:limit], recent_periods=G.recent, previous_periods=G.earlier)


def pair_key(a_ref, b_ref):
    """簇对的稳定键：两个簇引用去掉版本前缀后按字典序拼接。"""
    x, y = sorted((a_ref.split(":", 1)[-1], b_ref.split(":", 1)[-1]))
    return f"{x}|{y}"


def _name(b):
    return (b.get("display_name") or " · ".join(b["representatives"][:3])) + f" [{b['cluster_id'].split(':', 1)[1]}]"


def _scratch_note(it):
    n, s = it["bridge_notes"], it.get("scratch_notes", 0)
    return f"（{s} 篇是研究项目草稿）" if n and s / n >= 0.3 else ""


def attach_summaries(data, result):
    """把夜间构建写好的模型概括挂到簇对上（只有叶子簇对才有；没有就不挂）。"""
    try:
        import relation_summaries
    except Exception:
        return result
    own = (result.get("cluster") or {}).get("cluster_id")
    for it in result.get("items", []):
        a, b = (own, it["other"]["cluster_id"]) if own else (it["a"]["cluster_id"], it["b"]["cluster_id"])
        hit = relation_summaries.lookup(data.get("g"), a, b)
        if hit:
            it["model_summary"] = {k: hit[k] for k in ("relation_type", "summary", "confidence", "evidence")}
    return result


def summaries(data, relation_type=None, limit=30):
    """夜间构建写好的簇对概括清单（按关系强度排序）。"""
    ps = (data.get("g") or {}).get("pair_summaries")
    if not isinstance(ps, dict) or not ps.get("items"):
        raise api.StructureError("pair_summaries_unavailable: 当前结构快照没有簇对概括（等下一次夜间构建，或该步骤被关闭/失败）")
    h, _ = api._hierarchy(data)
    rows = [r for r in ps["items"] if r.get("summary") and (not relation_type or r["relation_type"] == relation_type)]
    types = collections.Counter(r["relation_type"] for r in ps["items"] if r.get("summary"))
    return api._envelope(h, data, pair_summaries_version=ps.get("version"), model=ps.get("model"), built=ps.get("built"),
                         total=len(rows), relation_types=dict(types.most_common()), items=rows[:limit],
                         note="模型只看簇名、概念和桥接笔记标题写的一句话，不是事实核验；关系性质回正文核对。")


def render_summaries(result):
    L = [f"簇对关系的模型概括（{result['model']}，{result['built']}；共 {result['total']} 对；类型分布 " +
         "、".join(f"{k} {v}" for k, v in result["relation_types"].items()) + "）"]
    for i, r in enumerate(result["items"], 1):
        trend = f"{r['trend_ratio']}×" if r.get("trend_ratio") is not None else "—"
        L.append(f"{i:>2}. {r['a']['name']} [{r['a']['cluster_id'].split(':', 1)[1]}]  ⇄  {r['b']['name']} [{r['b']['cluster_id'].split(':', 1)[1]}]  桥接 {r['bridge_notes']} 篇  lift {r['lift']}  近 4 期走势 {trend}")
        L.append(f"      【{r['relation_type']}·{r['confidence']}】{r['summary']}")
        for e in r.get("evidence", []):
            L.append(f"      依据：{e['title'][:80]}")
    L.append(result["note"])
    return "\n".join(L)


def _summary_lines(it):
    m = it.get("model_summary")
    if not m:
        return []
    return [f"      模型概括【{m['relation_type']}·{m['confidence']}】{m['summary']}（依据：{'；'.join(e['title'][:40] for e in m['evidence']) or '无'}）"]


def render(result):
    L = []
    if "cluster" in result:
        c = result["cluster"]
        L.append(f"簇 {_name(c)}（{result['note_count']} 篇按概念分到此簇；对方按{'大簇' if result['aggregated_by'] == 'root' else '叶子簇'}计）"
                 f"　近 4 期 {'/'.join(result['recent_periods'])} vs 前 4 期 {'/'.join(result['previous_periods']) or '—'}")
        for i, it in enumerate(result["items"], 1):
            trend = f"{it['trend_ratio']}×" if it["trend_ratio"] is not None else ("前 4 期为 0" if it["recent_4"] else "—")
            L.append(f"{i:>2}. {_name(it['other'])}  桥接 {it['bridge_notes']} 篇{_scratch_note(it)}  lift {it['lift']}  占本簇 {it['share_own']:.0%} / 占对方 {it['share_other']:.0%}"
                     f"  首次 {it['first_period'] or '—'}  近 4 期 {it['recent_4']} vs 前 4 期 {it['previous_4']}（{trend}）")
            L.extend(_summary_lines(it))
            for e in it["evidence"]:
                L.append(f"      {e['period'] or '——'} [{e['source']}] {e['title'][:70]}")
        if not result["items"]:
            L.append("  没有达到门槛的关系（桥接笔记 < 3 篇）")
    else:
        L.append(f"正在变强的簇间关系（近 4 期 {'/'.join(result['recent_periods'])} 桥接 ≥ {result['min_recent']} 篇，且 ≥ 前 4 期的 {result['min_ratio']} 倍；共 {result['total']}）")
        for i, it in enumerate(result["items"], 1):
            trend = f"{it['trend_ratio']}×" if it["trend_ratio"] is not None else "前 4 期为 0"
            L.append(f"{i:>2}. {_name(it['a'])}  ⇄  {_name(it['b'])}  近 4 期 {it['recent_4']} vs 前 4 期 {it['previous_4']}（{trend}）"
                     f"  累计 {it['bridge_notes']} 篇{_scratch_note(it)}  lift {it['lift']}  首次 {it['first_period'] or '—'}")
            L.extend(_summary_lines(it))
            for e in it["evidence"]:
                L.append(f"      {e['period'] or '——'} [{e['source']}] {e['title'][:70]}")
    L.append(f"structure_revision {result['structure_revision'][:12]}… · snapshot {result['snapshot_id']}；簇引用从 clusters 复制。桥接只说明同篇材料同时涉及两簇，关系性质回正文核对。")
    return "\n".join(L)
