#!/usr/bin/env python3
"""语义层构建：全库笔记向量 → 近邻网 → 两级语义簇（Leiden，热启动）→ 描述与命名 → 稳定的二维地图 → 与链接簇对照 → 写入 graph.json["semantic"]。

  python semantic_layer.py --stage <stage 目录> --cache-root <运行缓存根> [--config <运行配置>] [--knn-jsonl <开发用近邻文件>]
                           [--relayout] [--no-labels] [--workers 4]

在 structure_build.prepare() 里于 audit 之后调用；读 stage 的 index.sqlite 与 graph.json，写回 graph.json 并给 audit.json 补语义栏目。
上一代（cache-root 当前 generation）的簇 ID 与坐标用于稳定：簇 ID 按成员 Jaccard 继承，旧笔记坐标不动，新笔记放在近邻旁边。
零模型分簇；命名与链接簇同一模型（semantic_labels）。缺少 leidenalg 时退回 networkx Louvain（无热启动）。
"""
import argparse
import collections
import json
import math
import os
import sys
import time
from pathlib import Path

import numpy as np

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE)); sys.path.insert(0, str(HERE.parent / "server"))
from sources import classify, SRC_CN

VERSION = "semantic-clusters-1.0"
PARAMS = {"k_cluster": 15, "k_layout": 45, "perplexity": 12, "sub_min_root": 200, "sub_min_size": 25, "resolution": 1.0,
          "hub_percentile": 99, "knn_keep": 10, "seed": 42, "inherit_jaccard": 0.3, "incremental_min_coverage": 0.8, "dup_sim": 0.93}


def log(msg):
    print(time.strftime("%H:%M:%S"), "semantic:", msg, flush=True)


def folder_of(path, depth=5):
    """目录键：只取目录部分的前 depth 段。层级浅的路径不能把文件名算进来，否则每篇笔记各成一个“目录”。"""
    return "/".join(path.split("/")[:-1][:depth])


def short_folder(f):
    return f


# ---------- 分簇 ----------
def _partition(n, edges, seed, resolution, initial=None):
    """返回 (membership list, algorithm)。edges: [(a, b, w)]。"""
    try:
        import igraph as ig
        import leidenalg as la
        g = ig.Graph(n=n, edges=[(a, b) for a, b, _ in edges], directed=False)
        g.es["weight"] = [float(w) for _, _, w in edges]
        part = la.find_partition(g, la.RBConfigurationVertexPartition, weights="weight", resolution_parameter=resolution,
                                 seed=seed, n_iterations=10, initial_membership=initial)
        return list(part.membership), "leiden"
    except ImportError:
        import networkx as nx
        G = nx.Graph(); G.add_nodes_from(range(n)); G.add_weighted_edges_from(edges)
        comms = nx.community.louvain_communities(G, weight="weight", seed=seed, resolution=resolution)
        lab = [0] * n
        for c, m in enumerate(comms):
            for i in m:
                lab[i] = c
        return lab, "louvain"


def _relabel_by_size(membership):
    sizes = collections.Counter(membership)
    order = {c: i for i, (c, _) in enumerate(sorted(sizes.items(), key=lambda x: (-x[1], x[0])))}
    return [order[c] for c in membership]


def _warm_start(prev_ids, knn_idx):
    """把上一代的簇 id（按笔记位置排好，None = 新笔记）变成 Leiden 的 initial_membership：新笔记跟最近的有标签近邻。"""
    labels = {}
    init = []
    for i, pid in enumerate(prev_ids):
        if pid is not None:
            init.append(labels.setdefault(pid, len(labels)))
        else:
            init.append(None)
    for i, v in enumerate(init):
        if v is None:
            for j in knn_idx[i]:
                if j >= 0 and init[j] is not None:
                    init[i] = init[j]; break
            if init[i] is None:
                init[i] = len(labels); labels[("new", i)] = init[i]
    return init


def _inherit_ids(members_by_new, prev_members_by_id, prefix, threshold, used):
    """新簇 → 旧簇 id：按成员 Jaccard 贪心匹配；匹配不上的分配新编号。返回 {new_label: id}。"""
    cand = []
    for new, members in members_by_new.items():
        for pid, pm in prev_members_by_id.items():
            inter = len(members & pm)
            if inter:
                cand.append((inter / len(members | pm), new, pid))
    cand.sort(reverse=True)
    out, taken = {}, set(used)
    for j, new, pid in cand:
        if j < threshold or new in out or pid in taken:
            continue
        out[new] = pid; taken.add(pid)
    nums = [int(x.rsplit("/", 1)[-1] if "/" in x else x[1:]) for x in taken if x.startswith(prefix) and x[len(prefix):].replace("/", "").isdigit()]
    nxt = max(nums, default=-1) + 1
    for new in sorted(members_by_new, key=lambda k: -len(members_by_new[k])):
        if new not in out:
            out[new] = f"{prefix}{nxt}"; nxt += 1
    return out


# ---------- 描述 ----------
def _distinctive(members, concepts, total, n, top=12):
    """簇内最有区分度的概念：簇内占比 × log(簇内占比 / 全库占比)；泛词、路径残留、笔记标题一类长串不算。"""
    try:
        from evolve2 import is_noise
    except Exception:
        is_noise = lambda w: False
    cnt = collections.Counter(x for i in members for x in concepts[i])
    m = max(len(members), 1)
    sc = {w: (v / m) * math.log((v / m + 1e-9) / (total[w] / n + 1e-9)) for w, v in cnt.items()
          if v >= 3 and v / m >= 0.04 and len(w) <= 40 and not is_noise(w)}
    return [(w, cnt[w]) for w, _ in sorted(sc.items(), key=lambda x: (-x[1], x[0]))[:top]]


def encode_members(concepts, names):
    """每篇笔记提到的入图概念：names 的下标升序后差分编码（首项是下标，其余是与前一项之差），与 paths 对齐。
    Dashboard 的“对照”页用它把概念图谱（点 = 概念）和语义地图（点 = 笔记）连起来。"""
    idx = {c: i for i, c in enumerate(names)}
    out = []
    for cs in concepts:
        ks = sorted(idx[c] for c in cs if c in idx)
        out.append([ks[0]] + [b - a for a, b in zip(ks, ks[1:])] if ks else [])
    return out


def build_semantic(data, knn, prev=None, relayout=False, params=None, log=log):
    P = {**PARAMS, **(params or {})}
    paths, knn_idx, knn_sim = knn["paths"], knn["idx"], knn["sim"]
    n, K = len(paths), knn_idx.shape[1]
    kc, kl = min(P["k_cluster"], K), min(P["k_layout"], K)
    notes = data["notes"]
    by_path = {v["path"]: k for k, v in notes.items()}
    nid_of = [by_path.get(p) for p in paths]
    per_note, ym = data["per_note"], data.get("ym") or {}
    concepts = [set(per_note.get(nid, ())) if nid is not None else set() for nid in nid_of]
    titles = [notes[nid]["title"] if nid is not None and notes[nid].get("title") else os.path.basename(p)[:-3] for nid, p in zip(nid_of, paths)]
    src = [notes[nid]["src"] if nid is not None else classify(p) for nid, p in zip(nid_of, paths)]
    years = [ym[nid][0] if nid is not None and nid in ym else None for nid in nid_of]
    quarters = [notes[nid]["q"] if nid is not None and notes[nid].get("q") and "2000" <= notes[nid]["q"][:4] <= "2100" else None for nid in nid_of]
    log(f"{n} 篇有向量；其中 {sum(1 for x in nid_of if x is not None)} 篇在结构库里，{sum(1 for c in concepts if c)} 篇有概念")

    # 链接视角：每篇的主链接叶簇（relations 的 idf 份额分组）
    link_of = [None] * n
    link_names = {}
    try:
        import relations
        G = relations.groups_for(data)
        names = data["g"]["names"]
        for i, nid in enumerate(nid_of):
            gs = G.note_groups.get(nid) if nid is not None else None
            if gs:
                link_of[i] = max(gs.items(), key=lambda x: (x[1], x[0]))[0]
        for leaf in G.leaves:
            node = G.nodes[leaf]
            link_names[leaf] = node.get("display_name") or " · ".join(names[j] for j in node["representatives"][:3])
    except Exception as exc:
        log(f"链接视角不可用（{exc}），对照栏目留空")
    link_ids = sorted({g for g in link_of if g})
    link_pos = {g: i for i, g in enumerate(link_ids)}

    # 近邻并集图（枢纽降权）
    indeg = collections.Counter(int(j) for i in range(n) for j in knn_idx[i, :kc] if j >= 0)
    p99 = float(np.percentile(list(indeg.values()), P["hub_percentile"])) if indeg else 0.0
    w = {}
    for i in range(n):
        for j, s in zip(knn_idx[i, :kc], knn_sim[i, :kc]):
            j = int(j)
            if j < 0 or j == i:
                continue
            damp = min(1.0, (p99 / indeg[j]) ** 0.5) if p99 and indeg.get(j, 0) > p99 else 1.0
            key = (min(i, j), max(i, j))
            w[key] = max(w.get(key, 0.0), float(max(s, 0.0)) * damp)
    edges = [(a, b, s) for (a, b), s in w.items()]
    log(f"分簇图 {len(edges)} 条边，枢纽入度 p99={p99:.0f}")

    # 大簇（热启动）与子簇
    prev_root = {}; prev_sub = {}; prev_xy = {}
    if prev and prev.get("version") == VERSION:
        proots, psubs = prev["roots"], prev["subs"]
        for p, row in zip(prev["paths"], prev["nodes"]):
            prev_xy[p] = (row[0], row[1])
            prev_root[p] = proots[row[2]]["id"]
            if row[3] >= 0:
                prev_sub[p] = psubs[row[3]]["id"]
    init = _warm_start([prev_root.get(p) for p in paths], knn_idx[:, :kc]) if prev_root else None
    membership, algo = _partition(n, edges, P["seed"], P["resolution"], init)
    if algo != "leiden" and init is not None:
        log("leidenalg 不可用，退回 Louvain（无热启动）")
    root_lab = _relabel_by_size(membership)
    n_root = max(root_lab) + 1
    members_root = collections.defaultdict(set)
    for i, r in enumerate(root_lab):
        members_root[r].add(paths[i])
    prev_root_members = collections.defaultdict(set)
    for p, rid in prev_root.items():
        prev_root_members[rid].add(p)
    root_id = _inherit_ids(members_root, prev_root_members, "s", P["inherit_jaccard"], set())
    log(f"大簇 {n_root} 个（{algo}），继承旧 id {sum(1 for v in root_id.values() if v in prev_root_members)} 个")

    adj = collections.defaultdict(list)
    for a, b, s in edges:
        adj[a].append((b, s)); adj[b].append((a, s))
    sub_lab = [-1] * n
    sub_id = {}
    sub_members = {}
    for r in range(n_root):
        members = [i for i in range(n) if root_lab[i] == r]
        if len(members) < P["sub_min_root"]:
            continue
        local = {i: k for k, i in enumerate(members)}
        sub_edges = [(local[a], local[b], s) for a in members for b, s in adj[a] if a < b and b in local]
        pinit = None
        if prev_sub:
            pinit = _warm_start([prev_sub.get(paths[i]) for i in members], np.array([[local.get(int(j), -1) for j in knn_idx[i, :kc]] for i in members]))
        lab, _ = _partition(len(members), sub_edges, P["seed"], P["resolution"], pinit)
        lab = _relabel_by_size(lab)
        groups = collections.defaultdict(set)
        for k, c in enumerate(lab):
            groups[c].add(members[k])
        kept = {c: g for c, g in groups.items() if len(g) >= P["sub_min_size"]}
        if len(kept) < 2:
            continue
        prev_members = collections.defaultdict(set)
        for i in members:
            sid = prev_sub.get(paths[i])
            if sid and sid.startswith(root_id[r] + "/"):
                prev_members[sid].add(paths[i])
        ids = _inherit_ids({c: {paths[i] for i in g} for c, g in kept.items()}, prev_members, root_id[r] + "/", P["inherit_jaccard"], set())
        for c, g in kept.items():
            sub_id[(r, c)] = ids[c]
            sub_members[ids[c]] = g
            for i in g:
                sub_lab[i] = ids[c]
    sub_ids = sorted(sub_members, key=lambda s: (-len(sub_members[s]), s))
    sub_pos = {s: k for k, s in enumerate(sub_ids)}
    log(f"子簇 {len(sub_ids)} 个")

    # 描述
    total = collections.Counter(c for cs in concepts for c in cs)
    try:
        from relations import is_scratch
    except Exception:
        is_scratch = lambda note: False
    low = [src[i] in ("update", "diary") or is_scratch({"path": paths[i], "title": titles[i]}) for i in range(n)]   # 代表笔记不选日更/草稿
    def describe(members, level, ident):
        mset = set(members)
        reps = sorted(members, key=lambda i: (low[i], -sum(float(knn_sim[i, k]) for k in range(kc) if int(knn_idx[i, k]) in mset)))[:5]
        lg = collections.Counter(link_of[i] for i in members if link_of[i])
        qs = collections.Counter(quarters[i] for i in members if quarters[i])
        return {"id": ident, "level": level, "size": len(members), "concept_counts": _distinctive(members, concepts, total, n),
                "reps": [{"path": paths[i], "title": titles[i][:80]} for i in reps], "rep_titles": [titles[i][:80] for i in reps],
                "quarters": dict(sorted(qs.items())), "span": [min(qs), max(qs)] if qs else None,
                "sources": dict(collections.Counter(SRC_CN.get(src[i], src[i]) for i in members).most_common(5)),
                "folders": [[short_folder(f), v] for f, v in collections.Counter(folder_of(paths[i]) for i in members).most_common(4)],
                "link_groups": [[g, v] for g, v in lg.most_common(3)],
                "link_purity": round(lg.most_common(1)[0][1] / max(sum(lg.values()), 1), 2) if lg else None}
    roots = []
    for r in range(n_root):
        members = [i for i in range(n) if root_lab[i] == r]
        d = describe(members, 1, root_id[r])
        d["subs"] = [sub_id[(r, c)] for (rr, c) in sub_id if rr == r]
        d["residual"] = sum(1 for i in members if sub_lab[i] == -1) if d["subs"] else 0
        roots.append(d)
    root_pos = {d["id"]: k for k, d in enumerate(roots)}
    subs = []
    for s in sub_ids:
        members = sorted(sub_members[s])
        d = describe(members, 2, s); d["root"] = s.split("/")[0]
        subs.append(d)

    # 布局：旧点不动，新点放近邻旁；覆盖不足或要求重排时做完整 t-SNE（以旧坐标为起点）
    Y = np.zeros((n, 2), np.float32)
    have = np.array([p in prev_xy for p in paths])
    coverage = float(have.mean()) if n else 0.0
    if prev_xy and coverage >= P["incremental_min_coverage"] and not relayout:
        layout_mode = "incremental"
        for i, p in enumerate(paths):
            if have[i]:
                Y[i] = prev_xy[p]
        spread = float(np.std(Y[have])) if have.any() else 100.0
        rng = np.random.default_rng(P["seed"])
        placed = 0
        for i in range(n):
            if have[i]:
                continue
            nb = [int(j) for j in knn_idx[i, :P["knn_keep"]] if j >= 0 and have[int(j)]]
            if nb:
                Y[i] = Y[nb].mean(0) + rng.normal(0, spread * 0.015, 2); placed += 1
            else:
                same = [j for j in range(n) if have[j] and root_lab[j] == root_lab[i]]
                Y[i] = (np.median(Y[same], 0) if same else Y[have].mean(0)) + rng.normal(0, spread * 0.05, 2); placed += 1
        log(f"布局：增量，旧点 {int(have.sum())} 不动，新放 {placed} 篇")
    else:
        layout_mode = "tsne_from_previous" if prev_xy else "tsne_spectral"
        Y = _tsne_layout(n, knn_idx, knn_sim, kl, P["perplexity"], P["seed"], prev_xy, paths, have, log)
    Y = np.nan_to_num(Y.astype(np.float32))

    def hull(pts):
        from scipy.spatial import ConvexHull
        if len(pts) < 4:
            return [[round(float(x), 1), round(float(y), 1)] for x, y in pts]
        c = np.median(pts, 0); r = np.linalg.norm(pts - c, axis=1); keep = pts[r <= np.percentile(r, 92)]
        if len(keep) < 4:
            keep = pts
        try:
            h = ConvexHull(keep)
            return [[round(float(keep[v, 0]), 1), round(float(keep[v, 1]), 1)] for v in h.vertices]
        except Exception:
            return [[round(float(x), 1), round(float(y), 1)] for x, y in keep[:8]]
    for d in roots:
        m = np.array([i for i in range(n) if root_id[root_lab[i]] == d["id"]])
        d["cx"], d["cy"] = [round(float(v), 1) for v in np.median(Y[m], 0)]; d["hull"] = hull(Y[m])
    for d in subs:
        m = np.array(sorted(sub_members[d["id"]]))
        d["cx"], d["cy"] = [round(float(v), 1) for v in np.median(Y[m], 0)]; d["hull"] = hull(Y[m])

    # 对照
    contrast = _contrast(n, paths, titles, src, root_lab, sub_lab, link_of, link_names, knn_idx, knn_sim, indeg, subs, sub_pos, roots, root_id, P)
    rels = {"roots": _relations([root_id[r] for r in root_lab], edges, titles, paths, {d["id"]: d for d in roots}),
            "subs": _relations(sub_lab, edges, titles, paths, {d["id"]: d for d in subs})}

    # 稳定性统计
    stability = None
    if prev_root:
        same_root = sum(1 for i, p in enumerate(paths) if prev_root.get(p) == root_id[root_lab[i]])
        common = sum(1 for p in paths if p in prev_root)
        same_sub = sum(1 for i, p in enumerate(paths) if p in prev_sub and prev_sub[p] == sub_lab[i])
        common_sub = sum(1 for i, p in enumerate(paths) if p in prev_sub)
        stability = {"common_notes": common, "same_root_share": round(same_root / max(common, 1), 4),
                     "same_sub_share": round(same_sub / max(common_sub, 1), 4), "new_notes": n - common, "layout_mode": layout_mode}
    src_list = sorted(set(src)); src_pos = {s: i for i, s in enumerate(src_list)}
    nodes = [[round(float(Y[i, 0]), 1), round(float(Y[i, 1]), 1), root_pos[root_id[root_lab[i]]], sub_pos.get(sub_lab[i], -1) if sub_lab[i] != -1 else -1,
              src_pos[src[i]], int(years[i] or 0), link_pos.get(link_of[i], -1) if link_of[i] else -1] for i in range(n)]
    return {"version": VERSION, "built": time.strftime("%Y-%m-%d %H:%M"), "params": P, "algorithm": algo, "layout_mode": layout_mode,
            "stats": {"notes": n, "roots": len(roots), "subs": len(subs), "edges": len(edges), "hub_p99": round(p99, 1), "with_concepts": sum(1 for c in concepts if c)},
            "stability": stability, "paths": paths, "titles": [t[:80] for t in titles], "nodes": nodes,
            "src_names": [SRC_CN.get(s, s) for s in src_list], "link_ids": link_ids, "link_names": [link_names.get(g, g) for g in link_ids],
            "roots": roots, "subs": subs, "knn": [[int(j) for j in knn_idx[i, :P["knn_keep"]] if j >= 0] for i in range(n)],
            "contrast": contrast, "relations": rels,
            "members": encode_members(concepts, (data.get("g") or {}).get("names") or []), "members_encoding": "delta"}


def _tsne_layout(n, knn_idx, knn_sim, kl, perplexity, seed, prev_xy, paths, have, log):
    from scipy import sparse
    from sklearn.manifold import TSNE, SpectralEmbedding
    from sklearn.neighbors import sort_graph_by_row_values
    rows, cols, vals = [], [], []
    for i in range(n):
        for j, s in zip(knn_idx[i, :kl], knn_sim[i, :kl]):
            if j >= 0 and j != i:
                rows.append(i); cols.append(int(j)); vals.append(float(max(s, 1e-3)))
    A = sparse.csr_matrix((vals, (rows, cols)), shape=(n, n)); A = A.maximum(A.T)
    if prev_xy and have.any():
        init = np.zeros((n, 2), np.float32)
        for i, p in enumerate(paths):
            if have[i]:
                init[i] = prev_xy[p]
        centre = init[have].mean(0)
        for i in range(n):
            if not have[i]:
                nb = [int(j) for j in knn_idx[i, :10] if j >= 0 and have[int(j)]]
                init[i] = init[nb].mean(0) if nb else centre
        init = (init - init.mean(0)) / (init.std() or 1.0) * 1e-4
        log("布局：完整 t-SNE，以旧坐标为起点")
    else:
        init = SpectralEmbedding(n_components=2, affinity="precomputed", random_state=0).fit_transform(A)
        init = (init - init.mean(0)) / (init.std(0) + 1e-9) * 1e-4
        log("布局：完整 t-SNE，谱嵌入起点")
    need = 3 * perplexity + 4
    nbrs = [dict() for _ in range(n)]
    for i, j, s in zip(rows, cols, vals):
        nbrs[i][j] = max(nbrs[i].get(j, 0.0), s); nbrs[j][i] = max(nbrs[j].get(i, 0.0), s)
    for i in range(n):
        if len(nbrs[i]) >= need:
            continue
        cand = {}
        for j, s1 in list(nbrs[i].items()):
            for k, s2 in nbrs[j].items():
                if k != i and k not in nbrs[i]:
                    cand[k] = max(cand.get(k, 0.0), s1 * s2)
        for k, s in sorted(cand.items(), key=lambda x: -x[1])[: need - len(nbrs[i])]:
            nbrs[i][k] = s
        if len(nbrs[i]) < need:                        # 极端孤立点：随机补到足够的邻居数，距离设为最远
            rng = np.random.default_rng(seed + i)
            for k in rng.choice(n, size=min(n - 1, need - len(nbrs[i]) + 1), replace=False):
                if int(k) != i and int(k) not in nbrs[i] and len(nbrs[i]) < need:
                    nbrs[i][int(k)] = 1e-3
    r2, c2, v2 = [], [], []
    for i in range(n):
        for j, s in nbrs[i].items():
            r2.append(i); c2.append(j); v2.append(1.0 - float(min(max(s, 1e-3), 0.999)))
    D = sort_graph_by_row_values(sparse.csr_matrix((np.array(v2, np.float32), (r2, c2)), shape=(n, n)), warn_when_not_sorted=False)
    t0 = time.time()
    Y = TSNE(n_components=2, metric="precomputed", init=init.astype(np.float32), perplexity=min(perplexity, max(2, (n - 1) // 3 - 1)),
             random_state=seed, learning_rate="auto", method="barnes_hut", n_jobs=4).fit_transform(D)
    log(f"t-SNE {time.time() - t0:.0f}s")
    return (Y - Y.mean(0)) / (Y.std() or 1.0) * 100


def _contrast(n, paths, titles, src, root_lab, sub_lab, link_of, link_names, knn_idx, knn_sim, indeg, subs, sub_pos, roots, root_id, P):
    out = {"ami": {}}
    try:
        from sklearn.metrics import adjusted_mutual_info_score as ami
        has = np.array([g is not None for g in link_of])
        y_link = np.array([hash(g) % 1000003 if g else -1 for g in link_of])
        fold = np.array([hash(folder_of(p)) % 1000003 for p in paths])
        y_root = np.array(root_lab); y_sub = np.array([sub_pos.get(s, -1) if s != -1 else -1 for s in sub_lab])
        if has.sum() > 10:
            out["ami"] = {"root_vs_link_leaf": round(float(ami(y_link[has], y_root[has])), 3),
                          "sub_vs_link_leaf": round(float(ami(y_link[has & (y_sub >= 0)], y_sub[has & (y_sub >= 0)])), 3) if (has & (y_sub >= 0)).sum() > 10 else None,
                          "root_vs_folder": round(float(ami(fold, y_root)), 3), "link_leaf_vs_folder": round(float(ami(fold[has], y_link[has])), 3)}
    except Exception:
        out["ami"] = {}
    out["cross_cutting_subs"] = [{"id": s["id"], "size": s["size"], "concepts": [c for c, _ in s["concept_counts"][:4]], "link_purity": s["link_purity"],
                                  "folders": s["folders"][:3]} for s in sorted(subs, key=lambda s: (s["link_purity"] if s["link_purity"] is not None else 1))
                                 if s["link_purity"] is not None and s["link_purity"] < 0.5 and len(s["folders"]) >= 3 and s["folders"][0][1] / s["size"] < 0.6][:12]
    split = collections.defaultdict(collections.Counter)
    for i in range(n):
        if link_of[i] and sub_lab[i] != -1:
            split[link_of[i]][sub_lab[i]] += 1
    out["split_link_groups"] = sorted([{"link_group": g, "name": link_names.get(g, g), "notes": sum(c.values()),
                                        "subclusters_10plus": sum(1 for v in c.values() if v >= 10), "largest_share": round(c.most_common(1)[0][1] / sum(c.values()), 2),
                                        "top_subs": [[s, v] for s, v in c.most_common(3)]}
                                       for g, c in split.items() if sum(c.values()) >= 80], key=lambda x: x["largest_share"])[:12]
    out["hubs"] = [{"path": paths[j], "title": titles[j][:70], "in_degree": c, "source": SRC_CN.get(src[j], src[j])} for j, c in indeg.most_common(20)]
    mis = []
    for i in range(n):
        ks = [int(j) for j in knn_idx[i, :10] if j >= 0]
        if len(ks) < 10 or knn_sim[i, 4] < 0.66:
            continue
        c = collections.Counter(folder_of(paths[j]) for j in ks); g, cnt = c.most_common(1)[0]
        own = folder_of(paths[i])
        if g != own and cnt >= 8 and own.split("/")[:4] != g.split("/")[:4]:      # g 已是目录键，不能再过一次 folder_of（会丢掉最后一段）
            mis.append({"path": paths[i], "title": titles[i][:70], "now": short_folder(own), "neighbors_in": short_folder(g),
                        "count": cnt, "sim5": round(float(knn_sim[i, 4]), 3)})
    out["misfiled_count"] = len(mis)
    out["misfiled"] = sorted(mis, key=lambda x: (-x["count"], -x["sim5"]))[:100]
    dups = {}
    for i in range(n):
        for j, s in zip(knn_idx[i, :5], knn_sim[i, :5]):
            j = int(j)
            if j >= 0 and s >= P["dup_sim"]:
                dups[(min(i, j), max(i, j))] = max(dups.get((min(i, j), max(i, j)), 0.0), float(s))
    out["near_duplicate_count"] = len(dups)
    out["near_duplicates"] = [{"a": paths[a], "b": paths[b], "score": round(s, 4)} for (a, b), s in sorted(dups.items(), key=lambda x: -x[1])[:200]]
    return out


def _relations(lab, edges, titles, paths, desc, min_edges=30, top=60):
    deg = collections.Counter(); cross = collections.Counter(); bridge = collections.defaultdict(collections.Counter)
    for a, b, s in edges:
        la, lb = lab[a], lab[b]
        if la == -1 or lb == -1:
            continue
        deg[la] += 1; deg[lb] += 1
        if la != lb:
            key = (min(la, lb), max(la, lb)); cross[key] += 1; bridge[key][a] += 1; bridge[key][b] += 1
    m2 = sum(deg.values()) or 1
    out = []
    for (a, b), c in cross.items():
        if c < min_edges:
            continue
        exp = deg[a] * deg[b] / m2
        out.append({"a": a, "b": b, "cross_edges": c, "lift": round(c / exp, 2), "share_of_a": round(c / deg[a], 3), "share_of_b": round(c / deg[b], 3),
                    "bridge_notes": [{"path": paths[i], "title": titles[i][:70]} for i, _ in bridge[(a, b)].most_common(3)]})
    out.sort(key=lambda r: -(math.log(r["lift"] + 1e-9) * math.sqrt(r["cross_edges"])))
    return out[:top]


# ---------- 审计栏目与写回 ----------
def audit_sections(sem, data):
    out = {"semantic_contrast": {"ami": sem["contrast"].get("ami"), "roots": sem["stats"]["roots"], "subs": sem["stats"]["subs"], "notes": sem["stats"]["notes"],
                                 "cross_cutting_subs": sem["contrast"]["cross_cutting_subs"], "split_link_groups": sem["contrast"]["split_link_groups"]},
           "misfiled": {"count": sem["contrast"]["misfiled_count"], "rows": sem["contrast"]["misfiled"][:40]},
           "hubs": sem["contrast"]["hubs"],
           "near_duplicates": {"count": sem["contrast"]["near_duplicate_count"], "rows": sem["contrast"]["near_duplicates"][:40]}}
    try:
        import relations
        out["rising_relations"] = relations.rising(data, limit=30)["items"]
    except Exception as exc:
        out["rising_relations"] = {"error": str(exc)}
    if isinstance(sem.get("axes"), dict):
        import semantic_axes
        out["semantic_axes"] = semantic_axes.describe(sem)
    return out


def _previous_semantic(cache_root):
    try:
        from structure_snapshot import load_paths
        paths = load_paths(Path(cache_root))
        if paths["graph"].is_file():
            return json.loads(paths["graph"].read_text(encoding="utf-8")).get("semantic")
    except Exception as exc:
        log(f"没有可用的上一代语义层（{exc}）")
    return None


def _load_data(stage):
    import brief
    return brief._load_paths({"index": Path(stage) / "index.sqlite", "graph": Path(stage) / "graph.json", "audit": None, "revision": None, "generation": None})


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--stage", default=os.environ.get("METALAYER_STRUCTURE_CACHE"))
    ap.add_argument("--cache-root", default=str(HERE.parent / ".cache"))
    ap.add_argument("--config", default=os.environ.get("METALAYER_CONFIG"))
    ap.add_argument("--knn-jsonl"); ap.add_argument("--relayout", action="store_true"); ap.add_argument("--no-labels", action="store_true")
    ap.add_argument("--workers", type=int, default=4); ap.add_argument("--k", type=int, default=50)
    ap.add_argument("--no-axes", action="store_true", help="不算语义维度轴（不调用 Voyage 取锚句向量）")
    ap.add_argument("--axes-config", help="语义维度轴的锚句文件，默认 scripts/semantic_axes.yaml")
    a = ap.parse_args(argv)
    if not a.stage:
        ap.error("--stage or METALAYER_STRUCTURE_CACHE is required")
    stage, cache_root = Path(a.stage).resolve(), Path(a.cache_root).expanduser().resolve()
    t0 = time.time()
    data = _load_data(stage)
    import note_vectors
    cfg = vec_paths = vecs = None
    if not a.knn_jsonl or a.config:                      # 开发模式同时给 --config 时，向量只用于语义维度轴（可以是子集）
        import yaml
        from storage import make_store
        from metalayer_server import load_env
        cfg = yaml.safe_load(open(a.config or str(HERE.parent / "server" / "config.yaml"), encoding="utf-8"))
        load_env(cfg.get("env_file", "~/.config/metalayer-oss/env"))
        store = make_store(cfg)
        vec_paths, vecs = note_vectors.refresh(str(cache_root), store, log)
    if a.knn_jsonl:
        knn = note_vectors.knn_from_jsonl(a.knn_jsonl, k=a.k); log(f"开发模式：近邻来自 {a.knn_jsonl}")
    else:
        knn = note_vectors.knn_from_vectors(vec_paths, vecs, k=a.k)
        log(f"精确近邻 {len(vec_paths)} × {a.k}")
    if len(knn["paths"]) < 50:
        raise SystemExit("semantic: 有向量的笔记不足 50 篇，不构建语义层")
    prev_sem = _previous_semantic(cache_root)
    sem = build_semantic(data, knn, prev_sem, relayout=a.relayout)
    if not a.no_labels:
        from semantic_labels import ensure_semantic_labels
        label_stats = {}
        sem = ensure_semantic_labels(sem, cache_path=cache_root / "cluster-labels.sqlite", workers=a.workers,
                                     previous=prev_sem, stats=label_stats,
                                     progress=lambda e: print(json.dumps({"semantic_labeling": e}, ensure_ascii=False), flush=True))
        sem["labeling_stats"] = label_stats          # 本次构建的命名来源计数与新调用 tokens，供构建汇总与日志
    if vecs is not None and not a.no_axes and os.environ.get("METALAYER_SEMANTIC_AXES", "1") != "0":
        import semantic_axes
        emb = cfg.get("embedding", {})
        model, dim = emb.get("model", "voyage-context-4"), int(emb.get("dimension", 1024))

        def embed(texts):                                # 懒创建客户端：锚句全部命中缓存时不需要 Voyage 凭据
            import voyageai
            return semantic_axes.voyage_embedder(voyageai.Client(), model, dim)(texts)
        sem["axes"] = semantic_axes.build(sem, vec_paths, vecs, data, embed, cache_root=cache_root, model=model, config=a.axes_config, log=log)
    graph = json.loads((stage / "graph.json").read_text(encoding="utf-8"))
    graph["semantic"] = sem
    (stage / "graph.json").write_text(json.dumps(graph, ensure_ascii=False, separators=(",", ":")), encoding="utf-8")
    audit_path = stage / "audit.json"
    audit = json.loads(audit_path.read_text(encoding="utf-8")) if audit_path.is_file() else {}
    audit.update(audit_sections(sem, data))
    audit_path.write_text(json.dumps(audit, ensure_ascii=False, separators=(",", ":")), encoding="utf-8")
    print(json.dumps({"semantic": {"notes": sem["stats"]["notes"], "roots": sem["stats"]["roots"], "subs": sem["stats"]["subs"], "layout": sem["layout_mode"],
                                   "algorithm": sem["algorithm"], "stability": sem["stability"], "labels": sem.get("labeling_version"), "label_stats": sem.get("labeling_stats"),
                                   "axes": {"status": (sem.get("axes") or {}).get("status", "skipped"),
                                            "ids": [x["id"] for x in (sem.get("axes") or {}).get("axes", [])],
                                            "tone_auc": next((x.get("validation", {}).get("auc") for x in (sem.get("axes") or {}).get("axes", []) if x["id"] == "tone"), None)},
                                   "seconds": round(time.time() - t0, 1)}}, ensure_ascii=False), flush=True)


if __name__ == "__main__":
    main()
