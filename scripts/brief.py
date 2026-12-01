"""研究脉络：对一个概念（或一个文件夹）给出 top-down 定向。

回答的是「我要研究 X 了，库里关于 X 有什么、怎么演变的、和什么连着、从哪篇开始读」。
bottom-up 的做法是把提到 X 的几百篇读完；这里用统计在几秒内给出同样的骨架。
"""
import sqlite3, collections, json, os, re, sys, math, threading, hashlib, time
from pathlib import Path
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from sources import classify, LENS_CN, date_known, quarter_of

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DB = os.path.join(ROOT, ".cache", "index.sqlite")
GJ = os.path.join(ROOT, ".cache", "graph.json")
HUB_DF = 1500          # 全库出现超过这个数的词不进同现列表，否则每个季度都是它们
INDEX_LIKE = re.compile(r'(Index|指数|Composite|Average|S&P|Russell|NASDAQ|Nikkei|TOPIX|STOXX|Hang Seng|Dow Jones|'
                        r'US_Equities|North America|Treasuries|WTI|Brent|Gold|Banks|^20\d\d年?$|^FY|^Q[1-4])', re.I)
SRC_CN = {"sellside": "卖方", "indep": "独立媒体", "primary": "官方", "expert": "专家", "arxiv": "论文",
          "internal": "自产", "update": "每日更新", "diary": "日记", "unknown": "未标"}

_cache = {}
_cache_stamp = None
_cache_lock = threading.RLock()

def _stamp(path):
    if path is None: return None
    try:
        s = os.stat(path)
        return (str(path), s.st_dev, s.st_ino, s.st_size, s.st_mtime_ns, s.st_ctime_ns)
    except FileNotFoundError:
        return (str(path), None)

def _paths(cache_root=None):
    from structure_snapshot import load_paths
    if cache_root is None: cache_root = os.environ.get("METALAYER_STRUCTURE_CACHE") or Path(ROOT) / ".cache"
    return load_paths(Path(cache_root))

def _source_stamp(paths):
    return (paths.get("revision"), _stamp(paths["graph"]), _stamp(paths["index"]),
            _stamp(str(paths["index"]) + "-wal"), _stamp(paths.get("audit")))

def snapshot_id(paths):
    """Identify the data generation separately from the hierarchy partition.

    Published generations already have an opaque identity. Flat staging/legacy
    caches use hashed source paths and file stamps, never exposing local paths.
    """
    if paths.get("generation"): return paths["generation"]
    raw = json.dumps(_source_stamp(paths), separators=(",", ":"), ensure_ascii=False)
    return "legacy:" + hashlib.sha256(raw.encode()).hexdigest()

def load(cache_root=None):
    """Return one coherent, immutable-in-use structural snapshot per request.

    A published generation is selected once. Legacy files are re-read if either
    graph or SQLite/WAL changes; an in-progress legacy rebuild is never cached.
    Existing callers retain their old dictionary while new requests refresh.
    """
    global _cache, _cache_stamp
    with _cache_lock:
        paths = _paths(cache_root)
        before = _source_stamp(paths)
        if _cache and before == _cache_stamp: return _cache
        result = _load_paths(paths)
        if before != _source_stamp(paths):
            raise RuntimeError("structure_snapshot_changed: retry after the structural build finishes")
        _cache, _cache_stamp = result, before
        return result

def _load_paths(paths):
    cx = sqlite3.connect(Path(paths["index"]).resolve().as_uri() + "?mode=ro", uri=True)
    notes, ym, date_src = {}, {}, {}
    lens, sent_counts = collections.defaultdict(set), collections.defaultdict(collections.Counter)
    try:
        cx.execute("BEGIN")
        has_src = "date_src" in {r[1] for r in cx.execute("PRAGMA table_info(notes)")}
        for nid, path, folder, y, m, title, dsrc in cx.execute("SELECT id,path,folder,year,month,title," + ("date_src" if has_src else "NULL") + " FROM notes"):
            notes[nid] = dict(path=path, folder=folder or "", q=quarter_of(y, m, dsrc), title=title, src=classify(path))
            ym[nid] = (y, m) if date_known(y, m, dsrc) else (None, None); date_src[nid] = dsrc
        canon = dict(cx.execute("SELECT term,canon FROM terms WHERE kind='concept'"))
        per_note = collections.defaultdict(set); notes_of = collections.defaultdict(set)
        for nid, term, kind in cx.execute("SELECT note_id,term,kind FROM mentions"):
            if kind in ("link", "tag"):
                c = canon.get(term)
                if c: per_note[nid].add(c); notes_of[c].add(nid)
            elif kind == "lens": lens[nid].add(LENS_CN.get(term.lower(), term))
            elif kind == "sent": sent_counts[nid][term] += 1
        company_notes = collections.defaultdict(list)       # 公司层的三层笔记范围：名册行号 → [(笔记编号, tier)]；旧快照没有这张表
        if cx.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='company_notes'").fetchone():
            for k, nid, tier in cx.execute("SELECT company,note_id,tier FROM company_notes"):
                company_notes[k].append((nid, tier))
    finally:
        cx.close()
    sent = {nid: max(c.items(), key=lambda x: (x[1], x[0]))[0] for nid, c in sent_counts.items()}    # 一篇多个情绪标签取多数，平手取字母序靠后（pos > neu > neg）
    with open(paths["graph"], encoding="utf-8") as f: g = json.load(f)
    if g.get("hierarchy"):
        from cluster_labels import validate_labels
        validate_labels(g, require_current=False)
    idx = {n: i for i, n in enumerate(g["names"])}
    comm = {n: g["nd"][i][1] for n, i in idx.items()}
    nb = collections.defaultdict(dict)
    for a, b, w, n in g["ed"]:
        na, nb_ = g["names"][a], g["names"][b]
        nb[na][nb_] = (w, n); nb[nb_][na] = (w, n)
    return dict(notes=notes, canon=canon, per_note=per_note, notes_of=notes_of, g=g, comm=comm, nb=nb,
                df={c: len(v) for c, v in notes_of.items()}, snapshot_revision=paths.get("revision"),
                snapshot_id=snapshot_id(paths), ym=ym, date_src=date_src, lens=dict(lens), sent=sent,
                company_notes=dict(company_notes))


def resolve(name, data=None):
    d = load() if data is None else data
    if name in d["notes_of"]: return name
    c = d["canon"].get(name)
    if c and c in d["notes_of"]: return c
    low = name.lower()
    for t, c in d["canon"].items():
        if t.lower() == low and c in d["notes_of"]: return c
    hits = sorted((c for c in d["notes_of"] if low in c.lower()), key=lambda c: -d["df"][c])[:8]
    return None if not hits else hits


def concept_brief(name, data=None):
    d = load() if data is None else data
    notes, per_note, notes_of, df, comm, nb, g = (d[k] for k in ("notes", "per_note", "notes_of", "df", "comm", "nb", "g"))
    c = resolve(name, d)
    if c is None: return {"error": f"库里没有「{name}」"}
    if isinstance(c, list): return {"error": f"「{name}」不唯一，相近的：" + " / ".join(c)}
    ids = notes_of[c]
    aliases = {t.lower() for t, cc in d["canon"].items() if cc == c} | {c.lower()}
    def is_core(n):
        t = notes[n]["title"].lower(); f = notes[n]["folder"].lower()
        return any(a in t or f"/{a}/" in f + "/" or f.endswith("/" + a) for a in aliases if len(a) >= 3)
    core = {n for n in ids if is_core(n)}
    passing = ids - core
    out = {"concept": c, "notes": len(ids), "core": len(core), "passing": len(passing)}

    # 规模 · 时间 · 住处 · 来源
    byq = collections.Counter(notes[n]["q"] for n in ids if notes[n]["q"])
    qs = sorted(q for q in byq if "2019" <= q[:4] <= time.strftime("%Y"))       # 文件名里写错的未来年份不进时间跨度
    out["span"] = (qs[0], qs[-1]) if qs else None
    out["peak"] = max(byq.items(), key=lambda x: x[1]) if byq else None
    fold = collections.Counter(notes[n]["folder"].rsplit("/", 1)[0] if "/" in notes[n]["folder"] else notes[n]["folder"] for n in ids)
    fold2 = collections.Counter()
    for n in ids:
        f = notes[n]["folder"]
        fold2["/".join(f.split("/")[:3])] += 1
    out["folders"] = fold2.most_common(8)
    src = collections.Counter(notes[n]["src"] for n in core)
    out["sources"] = src.most_common()
    houses = collections.Counter()
    for n in core:
        if notes[n]["src"] == "sellside":
            fn = notes[n]["path"].rsplit("/", 1)[-1]
            if " - " in fn: houses[fn.split(" - ", 1)[0].strip()] += 1
    out["houses"] = houses.most_common(6)
    out["own"] = [notes[n]["path"].rsplit("/", 1)[-1][:-3] for n in core if notes[n]["src"] == "internal"][:8]
    out["folder_share"] = round(len([n for n in ids if any(f"/{a}/" in notes[n]["folder"].lower() + "/" for a in aliases if len(a) >= 3)]) / max(1, len(ids)), 2)

    # 时间脉络：每季度的主题（去掉全库 hub，否则每季都是 AI/GPU）
    timeline = []
    for q in qs:
        co = collections.Counter(); nq = 0
        for n in ids:
            if notes[n]["q"] != q or notes[n]["src"] == "diary": continue
            nq += 1
            for o in per_note[n]:
                if o != c and df.get(o, 0) < HUB_DF and df.get(o, 0) >= 5: co[o] += 1
        if nq >= 5:
            timeline.append((q, nq, [k for k, v in co.most_common(7) if v >= 2]))
    out["timeline"] = timeline
    # 换血：前三分之一季度 vs 后三分之一季度的主题差异
    if len(qs) >= 4:
        k = max(1, len(qs) // 3)
        early = collections.Counter(); late = collections.Counter()
        for q, n, co in timeline[:k]:
            for t in co: early[t] += 1
        for q, n, co in timeline[-k:]:
            for t in co: late[t] += 1
        out["faded"] = [t for t, _ in early.most_common(12) if t not in late][:8]
        out["emerged"] = [t for t, _ in late.most_common(12) if t not in early][:8]

    # 结构：所属簇、簇内近邻、跨簇近邻
    ci = comm.get(c)
    out["cluster"] = ci
    out["cluster_label"] = [g["names"][i] for i in g["comms"][ci]["top"][:6]] if ci is not None else []
    nbs = sorted(nb.get(c, {}).items(), key=lambda x: -x[1][0])
    out["near_in"] = [(o, w, n) for o, (w, n) in nbs if comm.get(o) == ci][:12]
    cross = [(o, w, n, comm.get(o)) for o, (w, n) in nbs if comm.get(o) != ci]
    out["near_cross"] = cross[:10]

    # 结构双胞胎：和 X 共享很多邻居、却很少直接同现的概念。这是「你没从这个角度想过」的候选。
    # 共享度按两边 Jaccard 的乘积累加，而不是数个数：通过日报 hub 建立的弱连接会被自然压低。
    mine = dict(nb.get(c, {}))
    twins = collections.Counter(); cnt = collections.Counter()
    for o, (w1, _) in sorted(mine.items(), key=lambda x: -x[1][0])[:150]:
        for oo, (w2, _) in nb.get(o, {}).items():
            if oo == c or oo in mine or INDEX_LIKE.search(oo) or df.get(oo, 0) >= HUB_DF or df.get(oo, 0) < 20: continue
            twins[oo] += w1 * w2; cnt[oo] += 1
    out["twins"] = [(o, cnt[o], comm.get(o), round(v, 3)) for o, v in twins.most_common(40) if cnt[o] >= 5][:10]

    # 锚点笔记：覆盖 X 邻域最广的笔记，从这里开始读
    top_nb = {o for o, _ in nbs[:40]}
    anchors = []
    for n in (core or ids):
        if notes[n]["src"] == "diary": continue
        cov = len(per_note[n] & top_nb)
        anchors.append((cov, notes[n]["q"], notes[n]["src"], notes[n]["path"].rsplit("/", 1)[-1][:-3]))
    anchors.sort(reverse=True)
    out["anchors"] = anchors[:8]
    out["cluster_names"] = {i: [g["names"][j] for j in cm["top"][:3]] for i, cm in enumerate(g["comms"]) if cm["size"] >= 6}
    out["cluster_display_names"] = {n["root_id"]: n["display_name"] for n in g.get("hierarchy", {}).get("nodes", [])
                                    if n["level"] == 1 and n.get("display_name")}
    out["cluster_display_name"] = out["cluster_display_names"].get(ci)
    return out


def render(b):
    if "error" in b: return b["error"]
    L = []
    c = b["concept"]
    L.append(f"{'=' * 88}\n{c} · 研究脉络\n{'=' * 88}")
    L.append(f"规模  {b['notes']} 篇（以它为主题 {b['core']}，顺带提到 {b['passing']}）| 跨度 {b['span'][0]} → {b['span'][1]} | 峰值 {b['peak'][0]}（{b['peak'][1]} 篇）")
    L.append(f"住处  只有 {b['folder_share']:.0%} 在它自己的文件夹里 | " + " | ".join(f"{f} {n}" for f, n in b["folders"][:5]))
    L.append("来源  （只算主题笔记）" + " | ".join(f"{SRC_CN.get(s, s)} {n}" for s, n in b["sources"]))
    if b["houses"]: L.append("卖方  " + " · ".join(f"{h} {n}" for h, n in b["houses"]))
    if b["own"]: L.append("自产  " + " · ".join(b["own"][:4]))
    L.append(f"\n── 时间脉络（每季度篇数 · 当季主题，已去掉 AI/GPU 这类全库 hub）")
    for q, n, co in b["timeline"]:
        if n >= 3: L.append(f"  {q}  {n:>4}  " + " · ".join(co))
    if b.get("faded") or b.get("emerged"):
        L.append(f"  早期有、后期不在前列 → " + (" · ".join(b["faded"]) or "无"))
        L.append(f"  后期新进入前列     → " + (" · ".join(b["emerged"]) or "无"))
    cn = b["cluster_names"]
    labels = b.get("cluster_display_names", {})
    lab = lambda i: f"[{i}] " + (labels[i] + " | " if labels.get(i) else "") + "/".join(cn.get(i, ["?"])[:3])
    L.append(f"\n── 结构")
    L.append(f"  所属簇  {lab(b['cluster'])}")
    L.append("  簇内近邻  " + " · ".join(f"{o}({n})" for o, w, n in b["near_in"]))
    L.append("  跨簇近邻  " + " · ".join(f"{o}({n}) {lab(ci)}" for o, w, n, ci in b["near_cross"][:6]))
    if b["twins"]:
        L.append("  结构双胞胎（共享邻居多、直接同现少，是「没从这个角度想过」的候选）")
        L.append("    " + " · ".join(f"{o}(共享{s}) {lab(ci)}" for o, s, ci, _ in b["twins"][:8]))
    L.append(f"\n── 锚点笔记（覆盖 {c} 邻域最广，从这里开始读）")
    for cov, q, s, p in b["anchors"]:
        L.append(f"  {cov:>2} 个相关概念  {q}  [{SRC_CN.get(s, s)}]  {p[:80]}")
    return "\n".join(L)


if __name__ == "__main__":
    if len(sys.argv) < 2: sys.exit("用法：brief.py <概念> [--json]")
    b = concept_brief(sys.argv[1])
    print(json.dumps(b, ensure_ascii=False, indent=1) if "--json" in sys.argv else render(b))
