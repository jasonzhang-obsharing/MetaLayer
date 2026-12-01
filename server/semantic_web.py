"""语义扩散网与语义路径。

从一篇笔记出发逐跳取向量近邻：第一跳取最像的 limit 篇，之后每篇再取 fanout 篇新笔记；同一目录最多 same_dir_cap 篇，
名额让给别的目录（借鉴 Vault Curate 的 sameFolderCap）；第二跳起相似度不低于第一跳最弱者减 floor_margin。
两篇笔记之间的语义路径 = 两端各自扩展后的并集图上的最宽路径（沿途最小相似度最大）。可输出 JSON Canvas 文本，由调用方保存。
只读向量索引，不调用模型，服务端不写库。
"""
import collections
import heapq
import math
import os
import re
import time

CARD_W, CARD_H, RING = 300, 120, 640
FETCH = 30                       # 每篇取回的近邻数；逐跳选择在这个池子里做
RE_DATE_SEG = re.compile(r"^(\d{4}|\d{6}|\d{8}|\d{4}-\d{2}(-\d{2})?|20\d{2}Q[1-4]|[1-4]Q\d{2}|\d[QH]\d{2})$", re.I)


def dir_key(path):
    """目录键：去掉文件名和日期类路径段（2026、202605、2026-05-21、3Q25），让按日期分层的 Updates 树算同一个目录。
    否则每篇日更各占一个日期目录，同目录限额管不住它们。"""
    return "/".join(p for p in path.split("/")[:-1] if not RE_DATE_SEG.match(p))
SRC_COLOR = {"sellside": "5", "primary": "4", "expert": "3", "indep": "6", "internal": "1", "arxiv": "2"}
SRC_CN = {"sellside": "卖方", "primary": "一手", "expert": "专家", "indep": "独立媒体", "internal": "内部", "update": "日更",
          "diary": "日记", "arxiv": "论文", "unknown": "未识别"}


def capped(items, cap, k):
    """items: [(nid, path, score)] 已按相似度降序。同一目录（按 dir_key）最多 cap 篇（None 不限），最多取 k 篇。"""
    out, per = [], {}
    for nid, path, score in items:
        d = dir_key(path)
        if cap is not None and per.get(d, 0) >= cap:
            continue
        per[d] = per.get(d, 0) + 1
        out.append((nid, path, score))
        if len(out) >= k:
            break
    return out


def _side(dx, dy):
    if abs(dx) >= abs(dy):
        return ("right", "left") if dx > 0 else ("left", "right")
    return ("bottom", "top") if dy > 0 else ("top", "bottom")


class SemanticWeb:
    def __init__(self, retriever, store, classify=None, concepts_of=None):
        self.rt, self.st = retriever, store
        self.classify = classify or (lambda p: "unknown")
        self.concepts_of = concepts_of           # callable(rel_path) -> set | None；标注“语义近但链接层无交集”的边
        self._nb, self._meta, self.calls = {}, {}, 0

    def neighbors(self, nid):
        if nid not in self._nb:
            self._nb[nid] = self.rt.note_neighbors(nid, FETCH) or []
            self.calls += 1
        return self._nb[nid]

    def meta(self, nid):
        m = self._meta.get(nid)
        if m is None:
            m = dict(self.st.note_meta(nid) or {"id": nid, "path": "?", "title": "?", "doc_date": None, "doc_date_src": None})
            m["source"] = self.classify(m["path"])
            self._meta[nid] = m
        return m

    def _sim(self, p, q):
        return max((s for x, s in self.neighbors(p) if x == q), default=0.0) or max((s for x, s in self.neighbors(q) if x == p), default=0.0)

    def expand(self, seed_rel, hops=2, limit=8, fanout=3, same_dir_cap=3, max_nodes=40, floor_margin=0.04, mutual_top=10, min_score=0.0):
        """返回 None 表示种子未索引。"""
        t0 = time.time()
        seed = self.st.note_by_path(seed_rel)
        if not seed:
            return None
        sid = seed["id"]
        if not self.neighbors(sid):
            return None
        nodes = {sid: {"hop": 0, "via": None, "score": None}}
        order, edges, frontier, floor = [sid], [], [sid], float(min_score or 0.0)
        for hop in range(1, hops + 1):
            nxt, hop_scores = [], []
            take = limit if hop == 1 else fanout
            for p in frontier:
                if len(nodes) >= max_nodes:
                    break
                cands = [(q, self.meta(q)["path"], s) for q, s in self.neighbors(p) if q not in nodes and s >= floor]
                for q, path, s in capped(cands, same_dir_cap, min(take, max_nodes - len(nodes))):
                    nodes[q] = {"hop": hop, "via": p, "score": s}
                    order.append(q)
                    nxt.append(q)
                    hop_scores.append(s)
                    edges.append({"a": p, "b": q, "score": round(float(s), 4), "kind": "tree"})
            if hop == 1 and hop_scores:
                floor = max(floor, min(hop_scores) - floor_margin)
            frontier = nxt
            if not frontier:
                break
        # 互为近邻的额外连线：两篇都在图内且互在对方前 mutual_top 名，每篇最多 2 条
        top = {p: [q for q, s in self.neighbors(p)[:mutual_top]] for p in order}
        tree = {frozenset((e["a"], e["b"])) for e in edges}
        extra = sorted(((self._sim(p, q), p, q) for p in order for q in top[p]
                        if q in nodes and p in top.get(q, ()) and p < q and frozenset((p, q)) not in tree), reverse=True)
        per = collections.Counter()
        for s, p, q in extra:
            if per[p] >= 2 or per[q] >= 2:
                continue
            per[p] += 1
            per[q] += 1
            edges.append({"a": p, "b": q, "score": round(float(s), 4), "kind": "mutual"})
        return self._result(sid, order, nodes, edges, floor, time.time() - t0, {"hops": hops, "limit": limit, "fanout": fanout,
                                                                                "same_dir_cap": same_dir_cap, "max_nodes": max_nodes})

    def _node_out(self, nid, info, seed_dir):
        m = self.meta(nid)
        return {"id": nid, "path": m["path"], "title": m.get("title"), "source": m["source"], "doc_date": m.get("doc_date"),
                "doc_date_src": m.get("doc_date_src"), "hop": info["hop"], "via": self.meta(info["via"])["path"] if info["via"] is not None else None,
                "score": round(float(info["score"]), 4) if info["score"] is not None else None,
                "same_dir_as_seed": dir_key(m["path"]) == seed_dir}

    def _result(self, sid, order, nodes, edges, floor, elapsed, params):
        seed_dir = dir_key(self.meta(sid)["path"])
        out_nodes = [self._node_out(n, nodes[n], seed_dir) for n in order]
        out_edges = []
        for e in edges:
            pa, pb = self.meta(e["a"])["path"], self.meta(e["b"])["path"]
            ce = {**e, "a_path": pa, "b_path": pb, "cross_dir": dir_key(pa) != dir_key(pb)}
            if self.concepts_of is not None:
                ca, cb = self.concepts_of(pa), self.concepts_of(pb)
                ce["shared_concepts"] = len(ca & cb) if ca is not None and cb is not None else None
            out_edges.append(ce)
        hops = collections.Counter(n["hop"] for n in out_nodes)
        return {"seed": out_nodes[0], "nodes": out_nodes, "edges": out_edges, "params": params,
                "stats": {"nodes": len(out_nodes), "edges": len(out_edges), "per_hop": {str(h): hops[h] for h in sorted(hops) if h},
                          "cross_dir_nodes": sum(1 for n in out_nodes[1:] if not n["same_dir_as_seed"]),
                          "mutual_edges": sum(1 for e in out_edges if e["kind"] == "mutual"),
                          "hop2_floor": round(float(floor), 4), "index_calls": self.calls, "seconds": round(elapsed, 2)}}

    def path(self, a_rel, b_rel, hops=2, limit=8, fanout=4, same_dir_cap=3, max_nodes=60):
        """两篇笔记之间的最宽路径；返回 None 表示某一端未索引。"""
        t0 = time.time()
        ra = self.expand(a_rel, hops, limit, fanout, same_dir_cap, max(max_nodes // 2, 8))
        rb = self.expand(b_rel, hops, limit, fanout, same_dir_cap, max(max_nodes // 2, 8))
        if ra is None or rb is None:
            return None
        sa, sb = ra["seed"]["id"], rb["seed"]["id"]
        ids = {n["id"] for n in ra["nodes"]} | {n["id"] for n in rb["nodes"]}
        adj = collections.defaultdict(dict)
        for p in ids:
            for q, s in self.neighbors(p):
                if q in ids and q != p:
                    adj[p][q] = max(adj[p].get(q, 0.0), float(s))
                    adj[q][p] = max(adj[q].get(p, 0.0), float(s))
        best, prev, heap = {sa: 1.0}, {}, [(-1.0, sa)]
        while heap:
            nb, u = heapq.heappop(heap)
            b = -nb
            if b < best.get(u, 0.0):
                continue
            if u == sb:
                break
            for v, s in adj[u].items():
                w = min(b, s)
                if w > best.get(v, 0.0):
                    best[v] = w
                    prev[v] = u
                    heapq.heappush(heap, (-w, v))
        base = {"a": ra["seed"], "b": rb["seed"], "explored": len(ids), "index_calls": self.calls, "seconds": round(time.time() - t0, 2)}
        if sa == sb:
            return {**base, "connected": True, "bottleneck": 1.0, "steps": [], "nodes": [ra["seed"]]}
        if sb not in best:
            return {**base, "connected": False, "bottleneck": None, "steps": [], "nodes": [],
                    "hint": "两端各扩两跳后的笔记里没有相连的边；可加大 hops、limit 或 max_nodes 再试"}
        chain = [sb]
        while chain[-1] != sa:
            chain.append(prev[chain[-1]])
        chain.reverse()
        seed_dir = dir_key(self.meta(sa)["path"])
        nodes = [self._node_out(n, {"hop": i, "via": chain[i - 1] if i else None, "score": adj[chain[i - 1]][n] if i else None}, seed_dir)
                 for i, n in enumerate(chain)]
        steps = [{"from": nodes[i]["path"], "to": nodes[i + 1]["path"], "score": round(adj[chain[i]][chain[i + 1]], 4)} for i in range(len(chain) - 1)]
        return {**base, "connected": True, "bottleneck": round(best[sb], 4), "steps": steps, "nodes": nodes}

    # ---------- 输出 ----------
    @staticmethod
    def canvas(result, title=None):
        """把 expand() 或 path() 的结果转成 JSON Canvas 1.0：file 节点（引用库内笔记，不含正文）+ 带相似度标签的边。"""
        nodes = result.get("nodes", [])
        if not nodes:
            return {"nodes": [], "edges": []}
        pos = {}
        if "steps" in result:
            for i, n in enumerate(nodes):
                pos[n["id"]] = (i * (CARD_W + 180), 0.0)
        else:
            by_via = collections.defaultdict(list)
            for n in nodes[1:]:
                by_via[n["via"]].append(n)
            pos[nodes[0]["id"]] = (0.0, 0.0)
            hop1 = [n for n in nodes if n["hop"] == 1]
            angle = {}
            for i, n in enumerate(hop1):
                angle[n["id"]] = 2 * math.pi * i / max(len(hop1), 1) - math.pi / 2
                pos[n["id"]] = (RING * math.cos(angle[n["id"]]), RING * math.sin(angle[n["id"]]))
            for hop in range(2, max((n["hop"] for n in nodes), default=0) + 1):
                parents = [n for n in nodes if n["hop"] == hop - 1]
                for pn in parents:
                    kids = [n for n in nodes if n["hop"] == hop and n["via"] == pn["path"]]
                    base = angle.get(pn["id"], 0.0)
                    spread = (2 * math.pi / max(len(hop1), 1)) / max(len(kids), 3) * 1.05
                    r = RING * hop * (1.0 if hop == 2 else 0.92)
                    for j, k in enumerate(kids):
                        a = base + (j - (len(kids) - 1) / 2) * spread
                        angle[k["id"]] = a
                        pos[k["id"]] = (r * 1.15 * math.cos(a), r * math.sin(a))
        ids = {n["id"]: f"n{i}" for i, n in enumerate(nodes)}
        out_nodes = []
        for n in nodes:
            x, y = pos.get(n["id"], (0.0, 0.0))
            node = {"id": ids[n["id"]], "type": "file", "file": n["path"], "x": int(x - CARD_W / 2), "y": int(y - CARD_H / 2),
                    "width": CARD_W, "height": CARD_H}
            color = "1" if n["hop"] == 0 else SRC_COLOR.get(n["source"])
            if color:
                node["color"] = color
            out_nodes.append(node)
        edges = result.get("edges") or [{"a": nodes[i]["id"], "b": nodes[i + 1]["id"], "score": s["score"], "kind": "path", "cross_dir": False}
                                        for i, s in enumerate(result.get("steps", []))]
        out_edges = []
        for i, e in enumerate(edges):
            (ax, ay), (bx, by) = pos[e["a"]], pos[e["b"]]
            fs, ts = _side(bx - ax, by - ay)
            edge = {"id": f"e{i}", "fromNode": ids[e["a"]], "fromSide": fs, "toNode": ids[e["b"]], "toSide": ts, "toEnd": "none",
                    "label": f"{e['score']:.2f}" if e.get("score") is not None else ""}
            if e.get("kind") == "mutual":
                edge["color"] = "2"
            elif e.get("cross_dir") and e.get("shared_concepts") == 0:
                edge["color"] = "6"
            out_edges.append(edge)
        seed = nodes[0]
        legend = (f"## {title or '语义扩散网'}\n起点：{os.path.basename(seed['path'])[:-3] if seed['path'].endswith('.md') else seed['path']}\n\n"
                  f"- 边上的数字是两篇笔记的余弦相似度（向量索引）\n- 橙色边：扩展之外，两篇互为近邻\n- 紫色边：跨目录且链接层没有共同概念（只有语义相近）\n"
                  f"- 卡片颜色：红=起点，青=卖方，绿=一手，黄=专家，紫=独立媒体，橙=论文\n- 生成于 {time.strftime('%Y-%m-%d %H:%M')}，由 MetaLayer related 输出")
        xs = [n["x"] for n in out_nodes]
        ys = [n["y"] for n in out_nodes]
        out_nodes.append({"id": "legend", "type": "text", "text": legend, "x": int(min(xs) - 560), "y": int(min(ys) - 40), "width": 520, "height": 260})
        return {"nodes": out_nodes, "edges": out_edges}

    @staticmethod
    def render(result, display=lambda p: p):
        """expand() 的文本形式。"""
        s = result["seed"]
        L = [f"起点  {display(s['path'])}  [{SRC_CN.get(s['source'], s['source'])}] {s['doc_date'] or ''}"]
        by_hop = collections.defaultdict(list)
        for n in result["nodes"][1:]:
            by_hop[n["hop"]].append(n)
        for hop in sorted(by_hop):
            note = f"（相似度门槛 ≥ {result['stats']['hop2_floor']}）" if hop == 2 else ""
            L.append(f"第 {hop} 跳（{len(by_hop[hop])} 篇）{note}：")
            for n in by_hop[hop]:
                via = "" if hop == 1 else f"  ← 经 {os.path.basename(n['via'])[:-3] if n['via'] else ''}"
                where = "同目录" if n["same_dir_as_seed"] else "跨目录"
                L.append(f"  {n['score']:.3f}  {display(n['path'])}  [{SRC_CN.get(n['source'], n['source'])}] {n['doc_date'] or ''}  {where}{via}")
        mutual = [e for e in result["edges"] if e["kind"] == "mutual"]
        if mutual:
            L.append(f"互为近邻的额外连线（{len(mutual)}）：")
            for e in mutual:
                L.append(f"  {e['score']:.3f}  {os.path.basename(e['a_path'])[:-3]}  ↔  {os.path.basename(e['b_path'])[:-3]}")
        hidden = [e for e in result["edges"] if e.get("cross_dir") and e.get("shared_concepts") == 0]
        if hidden:
            L.append(f"跨目录且链接层无共同概念的连线（{len(hidden)}）：" + "；".join(f"{os.path.basename(e['a_path'])[:-3]} ↔ {os.path.basename(e['b_path'])[:-3]}" for e in hidden[:6]))
        st = result["stats"]
        L.append(f"共 {st['nodes']} 篇 / {st['edges']} 条边，跨目录 {st['cross_dir_nodes']} 篇，索引调用 {st['index_calls']} 次，{st['seconds']}s。"
                 f"相似不等于互相支持，读正文再判断；format=canvas 可输出可打开的 Canvas。")
        return "\n".join(L)

    @staticmethod
    def render_path(result, display=lambda p: p):
        a, b = result["a"], result["b"]
        if not result["connected"]:
            return f"{display(a['path'])}  与  {display(b['path'])}  在探索的 {result['explored']} 篇范围内没有连通。{result.get('hint', '')}"
        L = [f"语义路径  瓶颈相似度 {result['bottleneck']}（沿途最小相似度）  探索 {result['explored']} 篇，{result['seconds']}s"]
        for i, n in enumerate(result["nodes"]):
            arrow = "" if i == 0 else f"  ← {n['score']:.3f}"
            L.append(f"  {i}. {display(n['path'])}  [{SRC_CN.get(n['source'], n['source'])}] {n['doc_date'] or ''}{arrow}")
        return "\n".join(L)
