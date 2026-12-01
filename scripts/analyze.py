"""图计算：共现、主题簇、跨簇桥接、时间演变、情绪演变。全程零 LLM。

产物写进 data/graph.json，供 CLI 查询与 Dashboard 渲染。
"""
import os, sqlite3, json, math, collections, itertools, random, sys
import networkx as nx
from hierarchy import ensure_hierarchy
from link_warm import choose_roots, fresh_days_from_config, FRESH_DAYS
from sources import date_known, quarter_of

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
CACHE = os.environ.get("METALAYER_STRUCTURE_CACHE") or os.path.join(ROOT, ".cache")
DB = os.path.join(CACHE, "index.sqlite")
OUT = os.path.join(CACHE, "graph.json")
PREVIOUS = os.environ.get("METALAYER_PREVIOUS_GRAPH")          # 上一代已发布的图：链接簇以它的划分为起点
FORCE_FRESH = os.environ.get("METALAYER_LINK_FRESH", "").strip().lower() in ("1", "true", "yes", "on")

MIN_DF        = 10     # 概念至少出现在这么多篇笔记里
MAX_PER_NOTE  = 150    # 超过这么多概念的笔记视为索引页，不参与共现
MIN_COOC      = 5      # 两个概念至少同现这么多次
MIN_JACCARD   = 0.02   # Jaccard 下限，压制 hub 的泛连接
EVO_MIN_DF    = 30     # 预计算时间演变的概念门槛
EVO_CO_TOP    = 10     # 每季度保留的同现概念数
BRIDGE_TOP2   = 0.65   # 桥接判据：重心落在两个簇上的权重之和（卡住撒向所有簇的 hub）
BRIDGE_SECOND = 0.25   # 桥接判据：第二个簇的最小占比


def load(cx):
    canon = dict(cx.execute("SELECT term, canon FROM terms WHERE kind='concept'").fetchall())
    kind = dict(cx.execute("SELECT term, kind FROM terms").fetchall())
    has_src = "date_src" in {r[1] for r in cx.execute("PRAGMA table_info(notes)")}
    notes = {r[0]: r[1:] for r in cx.execute(
        "SELECT id, path, title, folder, top, year, month, " + ("date_src" if has_src else "NULL") + " FROM notes")}
    per_note = collections.defaultdict(set)
    sent = collections.defaultdict(collections.Counter)
    lens = collections.defaultdict(set)
    for nid, term, k in cx.execute("SELECT note_id, term, kind FROM mentions"):
        if k in ("link", "tag"):
            c = canon.get(term)
            if c:
                per_note[nid].add(c)
        elif k == "sent":
            sent[nid][term] += 1
        elif k == "lens":
            lens[nid].add(term)
    return canon, kind, notes, per_note, sent, lens


def month_counts(notes, per_note, sent, terms):
    """按月的篇数与情绪（只存计数，不存同现）：{概念: {YYYYMM: [篇数, 正面, 中性, 负面]}}。
    只算文件名或 frontmatter 给出年月的笔记；一篇有多个情绪标签时取多数，与按季的统计相同。"""
    out = {t: collections.defaultdict(lambda: [0, 0, 0, 0]) for t in terms}
    for nid, cs in per_note.items():
        row = notes.get(nid)
        if not row:
            continue
        y, m, dsrc = row[4], row[5], row[6]
        if not date_known(y, m, dsrc):
            continue
        hit = cs & terms
        if not hit:
            continue
        s = sent.get(nid)
        sv = max(s.items(), key=lambda x: x[1])[0] if s else None
        for t in hit:
            cell = out[t][y * 100 + m]
            cell[0] += 1
            if sv in ("pos", "neu", "neg"):
                cell[("pos", "neu", "neg").index(sv) + 1] += 1
    return out


def encode_months(counts, idx):
    """页面与 graph.json 里的紧凑写法：{概念下标: [[YYYYMM, 篇数(, 正面, 中性, 负面)]]}；没有情绪标签的月只存篇数。"""
    return {str(idx[t]): [[mo, *c] if any(c[1:]) else [mo, c[0]] for mo, c in sorted(v.items())] for t, v in counts.items() if t in idx and v}


def build():
    cx = sqlite3.connect(DB)
    canon, kind, notes, per_note, sent, lens = load(cx)
    df = collections.Counter()
    for nid, cs in per_note.items():
        for c in cs:
            df[c] += 1
    vocab = {c for c, v in df.items() if v >= MIN_DF}
    print(f"笔记 {len(notes)} | 归一后概念 {len(df)} | df>={MIN_DF} 的 {len(vocab)}")

    cooc = collections.Counter()
    skipped = 0
    for nid, cs in per_note.items():
        cs = sorted(cs & vocab)
        if len(cs) < 2:
            continue
        if len(cs) > MAX_PER_NOTE:
            skipped += 1
            continue
        for a, b in itertools.combinations(cs, 2):
            cooc[(a, b)] += 1
    print(f"共现对 {len(cooc)} | 跳过索引型笔记 {skipped}")

    G = nx.Graph()
    for (a, b), n in cooc.items():
        if n < MIN_COOC:
            continue
        j = n / (df[a] + df[b] - n)
        if j >= MIN_JACCARD:
            G.add_edge(a, b, weight=j, n=n)
    print(f"图 {G.number_of_nodes()} 节点 / {G.number_of_edges()} 边")

    fresh = sorted(nx.community.louvain_communities(G, weight="weight", seed=42), key=len, reverse=True)
    previous = None
    if PREVIOUS and os.path.isfile(PREVIOUS) and not FORCE_FRESH:
        try:
            previous = json.load(open(PREVIOUS, encoding="utf-8"))
        except (OSError, ValueError):
            previous = None
    config = os.environ.get("METALAYER_CONFIG")
    fresh_days = fresh_days_from_config(config) if config else FRESH_DAYS
    comms, link_info = choose_roots(G, fresh, previous, force_fresh=FORCE_FRESH, fresh_days=fresh_days)
    print(f"主题簇划分：{'以上一代为起点' if link_info['method'] == 'warm' else '从零重分（' + link_info['fresh_reason'] + '）'}，"
          f"模块度 从零 {link_info['modularity_fresh']}" + (f" / 起点 {link_info['modularity_warm']}" if "modularity_warm" in link_info else ""))
    node2c = {n: i for i, c in enumerate(comms) for n in c}
    pr = nx.pagerank(G, weight="weight")
    print(f"主题簇 {len(comms)}，其中 >=15 节点的 {sum(1 for c in comms if len(c) >= 15)}")

    # 跨簇桥接：重心恰好落在两个簇之间，而不是均匀撒向十几个簇
    bridges = []
    for n in G:
        if df[n] < 20 or kind.get(n) != "concept":
            continue
        w = collections.Counter()
        for nb in G[n]:
            w[node2c[nb]] += G[n][nb]["weight"]
        tot = sum(w.values())
        top = w.most_common(2)
        if tot <= 0 or len(top) < 2:
            continue
        p1, p2 = top[0][1] / tot, top[1][1] / tot
        if p1 + p2 >= BRIDGE_TOP2 and p2 >= BRIDGE_SECOND:
            bridges.append({"term": n, "df": df[n], "c1": top[0][0], "c2": top[1][0],
                            "p1": round(p1, 3), "p2": round(p2, 3)})
    # 排序兼顾“桥得多正”和“这概念本身有多重”，否则前排全是只出现二十来篇的边角词
    for b in bridges:
        b["score"] = round(b["p2"] * (1 + math.log10(max(b["df"], 10)) / 3), 4)
    bridges.sort(key=lambda x: -x["score"])
    print(f"跨簇桥接概念 {len(bridges)}")

    # 两级布局：先把簇当成节点铺开，再在各簇内部铺开，避免 7000 节点挤成一团
    meta = nx.Graph()
    for a, b, d in G.edges(data=True):
        ca, cb = node2c[a], node2c[b]
        if ca != cb:
            meta.add_edge(ca, cb, weight=meta.get_edge_data(ca, cb, {"weight": 0})["weight"] + d["weight"])
    for i in range(len(comms)):
        meta.add_node(i)
    mpos = nx.spring_layout(meta, weight="weight", seed=7, iterations=200, k=2.4)
    # 簇半径按成员数给，再迭代推开重叠：spring 布局本身会把大簇压在中心
    rad = {i: 0.055 + 0.30 * math.sqrt(len(c)) / math.sqrt(2000) for i, c in enumerate(comms)}
    P = {i: [mpos[i][0] * 2.2, mpos[i][1] * 2.2] for i in range(len(comms))}
    order_c = sorted(range(len(comms)), key=lambda i: -len(comms[i]))
    for _ in range(260):
        moved = 0.0
        for ii in range(len(order_c)):
            for jj in range(ii + 1, len(order_c)):
                a, b = order_c[ii], order_c[jj]
                dx, dy = P[b][0] - P[a][0], P[b][1] - P[a][1]
                d = math.hypot(dx, dy) or 1e-6
                need = (rad[a] + rad[b]) * 1.08
                if d < need:
                    push = (need - d) / 2
                    ux, uy = dx / d, dy / d
                    wa = len(comms[b]) / (len(comms[a]) + len(comms[b]))
                    P[a][0] -= ux * push * 2 * wa; P[a][1] -= uy * push * 2 * wa
                    P[b][0] += ux * push * 2 * (1 - wa); P[b][1] += uy * push * 2 * (1 - wa)
                    moved += push
        if moved < 1e-4:
            break

    pos = {}
    for i, members in enumerate(comms):
        sub = G.subgraph(members)
        if len(members) > 2:
            sp = nx.spring_layout(sub, weight="weight", seed=11, iterations=70, k=0.9)
            mx = max((abs(v[0]) for v in sp.values()), default=1) or 1
            my = max((abs(v[1]) for v in sp.values()), default=1) or 1
            m = max(mx, my)
            sp = {n: (v[0] / m, v[1] / m) for n, v in sp.items()}
        else:
            rng = random.Random(i)
            sp = {m_: (rng.uniform(-1, 1), rng.uniform(-1, 1)) for m_ in members}
        cx0, cy0 = P[i]
        for m_, (x, y) in sp.items():
            pos[m_] = (cx0 + x * rad[i] * 0.94, cy0 + y * rad[i] * 0.94)

    # 时间与情绪演变：只为够分量的概念预计算，其余由 CLI 现算
    evo_terms = [t for t in vocab if df[t] >= EVO_MIN_DF and kind.get(t) == "concept"]
    evo = {}
    for t in evo_terms:
        evo[t] = {}
    note_q = {}
    for nid, (path, title, folder, top, y, m, dsrc) in notes.items():
        q = quarter_of(y, m, dsrc)                          # 只靠修改时间定日期的笔记不进时间演变
        if q:
            note_q[nid] = q
    tset = set(evo_terms)
    for nid, cs in per_note.items():
        q = note_q.get(nid)
        if not q:
            continue
        hit = cs & tset
        if not hit:
            continue
        s = sent.get(nid)
        sv = None
        if s:
            sv = max(s.items(), key=lambda x: x[1])[0]
        for t in hit:
            d = evo[t].setdefault(q, {"n": 0, "co": collections.Counter(), "pos": 0, "neu": 0, "neg": 0})
            d["n"] += 1
            if sv:
                d[sv] += 1
            for o in cs & vocab:
                if o != t:
                    d["co"][o] += 1
    for t in evo:
        for q, d in evo[t].items():
            d["co"] = [[k, v] for k, v in d["co"].most_common(EVO_CO_TOP)]
    evo_m = month_counts(notes, per_note, sent, tset)
    print(f"预计算演变的概念 {len(evo)}")

    folders = collections.Counter(v[3] for v in notes.values() if v[3])

    # 字典化：所有概念名只存一次，其余位置用整数下标
    names = list(G.nodes())
    idx = {n: i for i, n in enumerate(names)}
    for t in list(evo):
        if t not in idx:
            del evo[t]

    out = {
        "built": __import__("time").strftime("%Y-%m-%d %H:%M"),
        "stats": {"notes": len(notes), "concepts": len(df), "vocab": len(vocab),
                  "nodes": G.number_of_nodes(), "edges": G.number_of_edges(),
                  "comms": len(comms), "bridges": len(bridges),
                  "sent_notes": len(sent), "lens_notes": len(lens), "link_clusters": link_info},
        "names": names,
        "nd": [[df[n], node2c[n], round(pr[n] * 1e5, 1), round(pos[n][0], 3), round(pos[n][1], 3)]
               for n in names],
        "ed": [[idx[a], idx[b], round(d["weight"], 3), d["n"]] for a, b, d in G.edges(data=True)],
        "comms": [{"id": i, "size": len(c),
                   "top": [idx[x] for x in sorted(c, key=lambda x: pr[x], reverse=True)[:16]]}
                  for i, c in enumerate(comms)],
        "bridges": [{"i": idx[b["term"]], "df": b["df"], "c1": b["c1"], "c2": b["c2"],
                     "p1": b["p1"], "p2": b["p2"]} for b in bridges[:400] if b["term"] in idx],
        "evo": {str(idx[t]): {q: [d["n"], d["pos"], d["neu"], d["neg"],
                                  [[idx[c], v] for c, v in d["co"] if c in idx]]
                              for q, d in sorted(v.items())} for t, v in evo.items()},
        "folders": folders.most_common(40),
        "evo_m": encode_months(evo_m, idx),          # 按月的篇数与情绪，供 Dashboard 时间粒度“月”与 audit(section="hot", arg="month")
    }
    out = ensure_hierarchy(out, previous=previous if link_info["method"] == "warm" else None)
    json.dump(out, open(OUT, "w", encoding="utf-8"), ensure_ascii=False, separators=(",", ":"))
    print(f"写入 {os.path.relpath(OUT, ROOT)}  {os.path.getsize(OUT)/1e6:.1f} MB")
    cx.close()


if __name__ == "__main__":
    build()
