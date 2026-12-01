"""演变 v2：对概念、视角标签、文件夹或簇，按季度或月份给出份额、突发、来源/视角/情绪/领域分面、本期独有的同现概念与首次同现。

零模型调用；只读 brief.load() 返回的当前结构快照。份额按当期有概念标注的笔记数归一化，突发 z 以全期平均份额为期望
（Poisson 近似）；“本期独有的同现概念”用带信息先验的对数几率比（Monroe 等 2008）挑出本期比其他各期更常一起出现的概念。
"""
import collections
import math
import re

from audit import GENERIC, NOISE, SELL_JARGON
from sources import LENS_CN, SRC_CN

SENT_CN = {"pos": "看多", "neu": "中性", "neg": "看空"}
GENERIC_WORDS = {"summary", "overview", "analysis", "outlook", "impact", "year", "month", "data", "market", "growth"}
RE_PERIOD = re.compile(r"^(fy)?\d{2,4}[ea]?$|^[1-4]q\d{0,2}$|^\d[qh]\d{2}$|^q[1-4]$|^h[12]$|^\d{1,2}月$|^20\d{2}年?$|^第[一二三四]季度$|^[a-z]{1,3}$", re.I)


def is_noise(w):
    """不进“本期独有同现 / 首次同现”列表的词：泛词、卖方套话、期别记号、图片与文件残留、太短的 token。"""
    lw = w.lower().strip()
    return (len(lw) <= 2 or lw in GENERIC_WORDS or bool(RE_PERIOD.match(lw)) or bool(GENERIC.match(w)) or bool(NOISE.search(w))
            or bool(SELL_JARGON.match(w)) or lw.startswith("pasted image") or "img-" in lw or lw.endswith((".png", ".jpg", ".jpeg")))
KINDS = ("concept", "lens", "folder", "cluster")
WINDOWS = {"quarter": 30, "month": 12, "year": 100}      # 当期有概念标注的笔记少于此数时不计入（份额不稳）
MAX_PERIODS = {"quarter": 24, "month": 36, "year": 12}
HUB_DF = 1500                                            # 全库 hub不进同现列表
ALPHA0 = 500.0


def period_of(y, m, window):
    if window == "quarter":
        return f"{y}Q{(m - 1) // 3 + 1}"
    if window == "month":
        return f"{y}-{m:02d}"
    return str(y)


def normalize_since(since, window):
    """接受 2024、2024Q1、2024-03 三种写法，换算成当前窗口的期标识。"""
    if since is None or since == "":
        return None
    s = str(since).strip().upper()
    m = re.fullmatch(r"(20\d{2})(?:Q([1-4])|-(\d{1,2}))?", s)
    if not m:
        raise ValueError("since must be like 2024, 2024Q1 or 2024-03")
    y = int(m.group(1))
    if m.group(2):
        month = (int(m.group(2)) - 1) * 3 + 1
    elif m.group(3):
        month = int(m.group(3))
        if not 1 <= month <= 12:
            raise ValueError("since month must be 01..12")
    else:
        month = 1
    return period_of(y, month, window)


def note_ym(data, nid):
    ym = data.get("ym")
    if ym and nid in ym:
        return ym[nid]
    m = re.fullmatch(r"(\d{4})Q([1-4])", data["notes"][nid].get("q") or "")
    return (int(m.group(1)), (int(m.group(2)) - 1) * 3 + 1) if m else (None, None)


def area_of(path):
    p = path
    parts = p.split("/")
    if len(parts) <= 1:
        return "根目录"
    return "/".join(parts[:2]) if len(parts) > 2 else parts[0]


def log_odds(target, rest, prior, alpha0=ALPHA0):
    """带信息先验的对数几率比 z 分数：本期同现分布 vs 其他各期，先验为全期同现分布。"""
    nt, nr, n0 = sum(target.values()), sum(rest.values()), max(sum(prior.values()), 1)
    out = {}
    for w, yt in target.items():
        a = alpha0 * prior.get(w, 0) / n0 + 0.01
        yr = rest.get(w, 0)
        d = math.log((yt + a) / max(nt + alpha0 - yt - a, 1e-9)) - math.log((yr + a) / max(nr + alpha0 - yr - a, 1e-9))
        var = 1.0 / (yt + a) + 1.0 / (yr + a)
        out[w] = d / math.sqrt(var)
    return out


def resolve_target(data, kind, name):
    """返回 (label, note_id 集合, 附加信息)。"""
    if kind not in KINDS:
        raise ValueError("kind must be one of " + ", ".join(KINDS))
    if not isinstance(name, str) or not name.strip():
        raise ValueError("target name is required")
    name = name.strip()
    if kind == "concept":
        import brief
        c = brief.resolve(name, data)
        if c is None:
            raise ValueError(f"库里没有「{name}」")
        if isinstance(c, list):
            raise ValueError(f"「{name}」不唯一，相近的：" + " / ".join(c))
        return c, set(data["notes_of"][c]), {"concept": c}
    if kind == "lens":
        want = LENS_CN.get(name.lower(), name)
        lens = data.get("lens") or {}
        ids = {nid for nid, s in lens.items() if want in s}
        if not ids:
            known = sorted({x for s in lens.values() for x in s})
            raise ValueError(f"没有视角标签「{name}」" + ("；可用：" + " / ".join(known[:25]) if known else "；当前快照没有视角标签"))
        return want, ids, {"lens": want}
    if kind == "folder":
        prefix = name.strip("/") + "/"
        ids = {nid for nid, n in data["notes"].items() if n["path"].startswith(prefix)}
        if not ids:
            raise ValueError(f"没有路径前缀为「{prefix}」的笔记")
        return prefix.rstrip("/"), ids, {"folder": prefix.rstrip("/")}
    import structure_api as api
    import semantic_api
    if semantic_api.is_semantic_ref(name):
        node = semantic_api.resolve(data, name)
        label = node.get("display_name") or " · ".join(c for c, _ in node.get("concept_counts", [])[:3]) or node["id"]
        return label, semantic_api.note_ids_of(data, node), {"cluster_id": name, "concept_count": len(node.get("concept_counts", [])),
                                                             "level": node["level"], "membership": "semantic_cluster"}
    h, nodes = api._hierarchy(data)
    node = api._node(h, nodes, name)
    names = data["g"]["names"]
    # 优先用 relations 的按篇分组（idf 加权份额 ≥ 0.2），避免因高频词重叠而误计篇数
    ids, basis = set(), "grouped_notes"
    try:
        import relations
        G = relations.groups_for(data)
        leaves = G.leaves_under(node)
        if leaves:
            ids = {nid for nid, gs in G.note_groups.items() if any(g in leaves for g in gs)}
    except Exception:
        ids = set()
    if not ids:
        basis = "concept_union"
        for i in node["members"]:
            ids.update(data["notes_of"].get(names[i], ()))
    label = node.get("display_name") or " · ".join(names[i] for i in node["representatives"][:3])
    return label, ids, {"cluster_id": api._ref(h, node["id"]), "concept_count": node["concept_count"], "level": node["level"], "membership": basis}


def _stage(rows, first_index):
    """rows: 全期行（含 0）。返回 (阶段, 近 4 期 vs 前 4 期的份额比)。"""
    if not rows:
        return "无数据", None
    n_last3 = sum(r["n"] for r in rows[-3:])
    total = sum(r["n"] for r in rows)
    ratio = None
    if len(rows) >= 8:
        last4 = sum(r["share"] for r in rows[-4:]) / 4
        prev4 = sum(r["share"] for r in rows[-8:-4]) / 4
        ratio = round(last4 / prev4, 2) if prev4 > 0 else (None if last4 == 0 else float("inf"))
    if n_last3 == 0 and total >= 10:
        return "沉寂", ratio
    if first_index is not None and first_index >= max(0, len(rows) - 4):
        return "新进入", ratio
    if ratio is None:
        return "样本不足", None
    if ratio == float("inf") or ratio >= 1.25:
        return "上升", ratio
    if ratio <= 0.8:
        return "退潮", ratio
    return "平稳", ratio


def _semantic_signals(data, ids, periods_all, window, vectors=None, custom_axis=None):
    """语义维度轴与向量类信号。成员 = 对象里有日期的全部笔记（不要求有概念标注）。没有语义层或轴不可用时返回空。"""
    import semantic_axes
    sem = (data.get("g") or {}).get("semantic")
    if not isinstance(sem, dict) or not sem.get("paths"):
        return {}, {}, None
    pos = data.get("_sem_pos")
    if pos is None or pos[0] is not sem:
        pos = data["_sem_pos"] = (sem, {p: i for i, p in enumerate(sem["paths"])})
    pos = pos[1]
    notes, by_period = data["notes"], collections.defaultdict(list)
    for nid in ids:
        if nid not in notes:
            continue
        y, m = note_ym(data, nid)
        if y:
            by_period[period_of(y, m, window)].append(notes[nid]["path"])
    order = [p for p in periods_all if p in by_period] if periods_all else sorted(by_period)
    axes_rows, meta = {}, {}
    views = []
    if semantic_axes.available(sem):
        views += [(sem, a["id"]) for a in sem["axes"]["axes"]]
    if custom_axis:
        views.append(({**sem, "axes": custom_axis}, custom_axis["axes"][0]["id"]))
    for view, axis_id in views:
        s = semantic_axes.series(view, axis_id, [(p, [pos[x] for x in by_period[p] if x in pos]) for p in order])
        meta[axis_id] = {k: s[k] for k in ("name", "pos_label", "neg_label", "unit")}
        for r in s["rows"]:
            axes_rows.setdefault(r["period"], {})[axis_id] = {k: r[k] for k in ("n", "value", "lo", "hi", "z_history")}
    drift = None
    if vectors is not None:
        titles = {v["path"]: v["title"] for v in notes.values()}
        drift = {r["period"]: r for r in semantic_axes.drift_series([(p, by_period[p]) for p in order], vectors, titles)}
    return axes_rows, meta, drift


def axis_comovement(rows, ids, library=None):
    """同一对象上两两语义维度的共同走势（只用列出的期）。
    level_r：各期数值的相关（至少 4 个有效期）；same_direction：相邻有效期之间两条轴变化同向的比例；
    diverging：两条轴变化方向相反、且各自变化都超过一个标准误（由两期 95% 区间合成）的期。"""
    def se(x):
        return (x["hi"] - x["lo"]) / 3.92 if x.get("hi") is not None and x.get("lo") is not None else 0.0
    out = []
    for i, a in enumerate(ids):
        for b in ids[i + 1:]:
            pts = [(r["period"], r["axes"][a], r["axes"][b]) for r in rows
                   if ((r.get("axes") or {}).get(a) or {}).get("value") is not None and ((r.get("axes") or {}).get(b) or {}).get("value") is not None]
            item = {"a": a, "b": b, "periods": len(pts), "level_r": None, "moves": 0, "same_direction": None, "diverging": [],
                    "library_r": (library or {}).get(f"{a}~{b}", (library or {}).get(f"{b}~{a}"))}
            if len(pts) >= 4:
                xs, ys = [x["value"] for _, x, _ in pts], [y["value"] for _, _, y in pts]
                mx, my = sum(xs) / len(xs), sum(ys) / len(ys)
                sx = math.sqrt(sum((x - mx) ** 2 for x in xs)); sy = math.sqrt(sum((y - my) ** 2 for y in ys))
                if sx > 1e-12 and sy > 1e-12:
                    item["level_r"] = round(sum((x - mx) * (y - my) for x, y in zip(xs, ys)) / (sx * sy), 2)
            same = 0
            for (p0, a0, b0), (p1, a1, b1) in zip(pts, pts[1:]):
                da, db = a1["value"] - a0["value"], b1["value"] - b0["value"]
                if da == 0 or db == 0:
                    continue
                item["moves"] += 1
                same += (da > 0) == (db > 0)
                if (da > 0) != (db > 0) and abs(da) >= math.hypot(se(a0), se(a1)) and abs(db) >= math.hypot(se(b0), se(b1)):
                    item["diverging"].append({"period": p1, "previous": p0, "delta": {a: round(da, 3), b: round(db, 3)}})
            if item["moves"]:
                item["same_direction"] = round(same / item["moves"], 2)
            out.append(item)
    return out


def evolve(data, kind="concept", name=None, window="quarter", since=None, min_period_n=5, top=8, min_total=None, z_min=1.96,
           vectors=None, custom_axis=None):
    """min_total：当期有概念标注的笔记数低于此值的期不列（默认按 WINDOWS）；z_min：本期独有同现的对数几率 z 门槛。
    vectors：可选的 lookup(paths) -> (命中下标, 单位向量矩阵)，给了才算中心漂移等向量信号；custom_axis：服务端现算的自定义轴。"""
    if window not in WINDOWS:
        raise ValueError("window must be quarter, month or year")
    min_total = WINDOWS[window] if min_total is None else int(min_total)
    label, ids, extra = resolve_target(data, kind, name)
    notes, per_note, df = data["notes"], data["per_note"], data.get("df", {})
    lens_of, sent_of = data.get("lens") or {}, data.get("sent") or {}
    since_p = normalize_since(since, window)

    # 全库各期总数：有概念标注且有日期的笔记，作为份额的分母
    total, pkey = collections.Counter(), {}
    for nid in per_note:
        if nid not in notes:
            continue
        y, m = note_ym(data, nid)
        if not y:
            continue
        p = period_of(y, m, window)
        pkey[nid] = p
        total[p] += 1
    periods_all = sorted(p for p, t in total.items() if t >= min_total)
    hits = [nid for nid in ids if nid in pkey]
    overall_share = len(hits) / max(sum(total[p] for p in periods_all), 1)
    by_p = collections.defaultdict(list)
    for nid in hits:
        by_p[pkey[nid]].append(nid)

    co_all, co_p = collections.Counter(), {}
    target_concept = extra.get("concept")
    for p, members in by_p.items():
        c = collections.Counter()
        for nid in members:
            c.update(x for x in per_note.get(nid, ()) if x != target_concept)
        co_p[p] = c
        co_all.update(c)
    first_seen = {}
    for p in sorted(co_p):
        for w in co_p[p]:
            first_seen.setdefault(w, p)

    first_p = min((p for p in by_p if p in periods_all), default=None)
    axes_rows, axes_meta, drift = _semantic_signals(data, ids, periods_all, window, vectors, custom_axis)
    rows = []
    for p in periods_all:
        members = by_p.get(p, [])
        n, tot = len(members), total[p]
        expected = overall_share * tot
        z = (n - expected) / math.sqrt(max(expected, 1e-9))
        row = {"period": p, "n": n, "total": tot, "share": round(n / tot, 4), "share_pct": round(100 * n / tot, 2),
               "lift": round(n / tot / overall_share, 2) if overall_share else None, "burst_z": round(z, 1),
               "source": dict(collections.Counter(SRC_CN.get(notes[i]["src"], notes[i]["src"]) for i in members).most_common()),
               "lens": dict(collections.Counter(x for i in members for x in lens_of.get(i, ())).most_common(5)),
               "sentiment": dict(collections.Counter(sent_of[i] for i in members if i in sent_of)),
               "area": dict(collections.Counter(area_of(notes[i]["path"]) for i in members).most_common(4)),
               "distinctive": [], "entrants": []}
        if n >= min_period_n:
            rest = co_all - co_p[p]
            zs = log_odds(co_p[p], rest, co_all, alpha0=min(ALPHA0, 0.1 * sum(co_all.values())))   # 先验强度随语料规模，小对象不被先验压平
            row["distinctive"] = [w for w, s in sorted(zs.items(), key=lambda x: (-x[1], x[0]))
                                  if co_p[p][w] >= 3 and s > z_min and df.get(w, 0) < HUB_DF and not is_noise(w)][:top]
            row["entrants"] = [w for w, v in co_p[p].most_common() if first_seen[w] == p and v >= 3 and df.get(w, 0) < HUB_DF and not is_noise(w)][:top]
        if axes_meta:
            row["axes"] = axes_rows.get(p, {})
        if drift is not None:
            row["vector"] = {k: v for k, v in (drift.get(p) or {}).items() if k != "period"}
        rows.append(row)

    # 阶段与走势看全部期（含目标出现前的 0 期）；输出只列首次出现以后、since 以后、最近 MAX_PERIODS 期
    first_index = next((i for i, r in enumerate(rows) if r["n"] > 0), None)
    stage, ratio = _stage(rows, first_index)
    peak = max(rows, key=lambda r: r["n"]) if rows else None          # 并列取最早达到峰值的期
    rows = [r for r in rows if (first_p is None or r["period"] >= first_p) and (since_p is None or r["period"] >= since_p)][-MAX_PERIODS[window]:]
    summary = {"first_period": first_p, "last_period": max((p for p in by_p if p in periods_all), default=None),
               "peak_period": peak["period"] if peak and peak["n"] else None, "peak_n": peak["n"] if peak else 0,
               "stage": stage, "trend_ratio": (None if ratio in (None, float("inf")) else ratio),
               "trend_note": "近 4 期平均份额 ÷ 前 4 期平均份额" + ("；前 4 期为 0" if ratio == float("inf") else ""),
               "sources": dict(collections.Counter(SRC_CN.get(notes[i]["src"], notes[i]["src"]) for i in hits).most_common(6)),
               "lens": dict(collections.Counter(x for i in hits for x in lens_of.get(i, ())).most_common(6)),
               "sentiment": dict(collections.Counter(sent_of[i] for i in hits if i in sent_of)),
               "areas": dict(collections.Counter(area_of(notes[i]["path"]) for i in hits).most_common(6)),
               "undated": len(ids) - len(hits)}
    out = {"kind": kind, "target": label, "window": window, "notes": len(ids), "dated_notes": len(hits),
           "overall_share_pct": round(100 * overall_share, 2), "min_period_total": min_total,
           "periods": rows, "summary": summary, **extra}
    if axes_meta:
        out["axes"] = axes_meta
        if len(axes_meta) >= 2:
            sem_axes = ((data.get("g") or {}).get("semantic") or {}).get("axes") or {}
            out["axis_comovement"] = axis_comovement(rows, list(axes_meta), sem_axes.get("correlation") if isinstance(sem_axes, dict) else None)
    if drift is not None:
        out["vector_signals"] = True
    return out


def _fmt(d, k=3, sep="·"):
    return sep.join(f"{a}{b}" for a, b in list(d.items())[:k]) or "—"


def render(r):
    s = r["summary"]
    kind_cn = {"concept": "概念", "lens": "视角", "folder": "文件夹", "cluster": "簇"}[r["kind"]]
    head = [f"### {r['target']}（{kind_cn}）　共 {r['notes']} 篇，有日期与概念标注的 {r['dated_notes']} 篇，占全库 {r['overall_share_pct']}%"]
    span = f"{s['first_period']} → {s['last_period']}" if s["first_period"] else "—"
    trend = f"{s['trend_ratio']}×" if s["trend_ratio"] is not None else ("前 4 期为 0" if "为 0" in s["trend_note"] else "—")
    head.append(f"跨度 {span}｜峰值 {s['peak_period'] or '—'}（{s['peak_n']} 篇）｜阶段 **{s['stage']}**（近 4 期 vs 前 4 期份额 {trend}）")
    sent = s["sentiment"]
    head.append(f"来源 {_fmt(s['sources'], 5)}｜视角 {_fmt(s['lens'], 5)}｜情绪 +{sent.get('pos', 0)}/={sent.get('neu', 0)}/-{sent.get('neg', 0)}｜领域 {_fmt(s['areas'], 4)}")
    if r["kind"] == "cluster":
        basis = {"grouped_notes": "概念份额分组", "concept_union": "概念并集", "semantic_cluster": "语义簇成员"}.get(r.get("membership"), "概念并集")
        head.append(f"簇引用 {r['cluster_id']}（{r['concept_count']} 个概念；笔记按{basis}计）")
    lines = head + ["", "| 期 | 篇数 | 占当期 | 相对强度 | 突发 z | 来源 | 视角 | 情绪 | 本期独有的同现概念 | 本期首次同现 |",
                    "| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |"]
    for p in r["periods"]:
        burst = f"**{p['burst_z']}**" if p["burst_z"] >= 3 else str(p["burst_z"])
        st = p["sentiment"]
        sent_s = f"+{st.get('pos', 0)}/={st.get('neu', 0)}/-{st.get('neg', 0)}" if st else "—"
        lines.append(f"| {p['period']} | {p['n']} | {p['share_pct']}% | {p['lift']}× | {burst} | {_fmt(p['source'])} | {_fmt(p['lens'])} | "
                     f"{sent_s} | {'、'.join(p['distinctive']) or '—'} | {'、'.join(p['entrants'][:5]) or '—'} |")
    lines.append("")
    lines.append(f"份额分母 = 当期有概念标注且有日期的笔记数（少于 {r['min_period_total']} 篇的期不列）；突发 z ≥ 3 加粗；"
                 f"日期来自文件名，其次 frontmatter；两者都没有的 {(r.get('summary') or {}).get('undated', 0)} 篇不进任何一期（不用修改时间，库内整理会批量改动它）。同现不等于因果，结论回正文核对。")
    axes = r.get("axes") or {}
    if axes:
        ids = list(axes)
        lines += ["", "**语义维度**：每格 = 当期笔记在该方向上的平均位置（已扣来源基准，单位为全库标准差；正值偏向前一极），括号内是相对自身历史的 z 与篇数。",
                  "", "| 期 | " + " | ".join(f"{axes[a]['pos_label']} ↔ {axes[a]['neg_label']}" for a in ids) + " |", "| --- |" + " --- |" * len(ids)]
        for p in r["periods"]:
            cells = []
            for a in ids:
                x = (p.get("axes") or {}).get(a)
                if not x or x["value"] is None:
                    cells.append(f"样本不足（{x['n'] if x else 0}）")
                else:
                    z = x["z_history"]
                    zs = "—" if z is None else (f"**{z:+.1f}**" if abs(z) >= 2 else f"{z:+.1f}")
                    cells.append(f"{x['value']:+.2f}（z {zs}，n={x['n']}）")
            lines.append(f"| {p['period']} | " + " | ".join(cells) + " |")
        lines.append("")
        lines.append("z 需要此前至少 3 个有效期；|z| ≥ 2 加粗。轴由锚句定义，绝对值没有含义，看同一对象前后的变化；三条轴之间有相关性，见 audit(section=\"axes\")。")
        co = r.get("axis_comovement") or []
        if co:
            short = lambda a: f"{axes[a]['pos_label']}↔{axes[a]['neg_label']}"
            lines += ["", "**维度之间**：水平相关 = 上表各期数值的相关（至少 4 个有效期）；同向 = 相邻有效期之间两条轴一起升或一起降的比例；"
                      "背离 = 两条轴当期变化方向相反，且各自变化都超过一个标准误。全库相关是逐篇笔记算的，作参照。",
                      "", "| 两条轴 | 有效期 | 水平相关 | 同向 | 背离的期（两条轴的变化） | 全库相关 |", "| --- | --- | --- | --- | --- | --- |"]
            for c in co:
                div = "；".join(f"{d['period']}（{d['delta'][c['a']]:+.2f} / {d['delta'][c['b']]:+.2f}）" for d in c["diverging"]) or "—"
                same = f"{c['same_direction']:.0%}（{c['moves']} 次变化）" if c["same_direction"] is not None else "—"
                lines.append(f"| {short(c['a'])} × {short(c['b'])} | {c['periods']} | {'—' if c['level_r'] is None else format(c['level_r'], '+.2f')} | {same} | {div} | "
                             f"{'—' if c['library_r'] is None else format(c['library_r'], '+.2f')} |")
    if r.get("vector_signals"):
        lines += ["", "**向量信号**（每期不少于 20 篇才给）：中心漂移 = 本期笔记的中心相对上一期移动了多少；倍数 = 漂移 ÷ 随机重分两期笔记得到的噪声线，"
                  "达到 2 倍加粗。新内容占比 = 与此前全部笔记最高相似度低于 0.65 的比例。",
                  "", "| 期 | 篇数 | 中心漂移 | 相对噪声线 | 离散度 | 新内容占比 | 沿移动方向的代表笔记 |", "| --- | --- | --- | --- | --- | --- | --- |"]
        for p in r["periods"]:
            v = p.get("vector") or {}
            if v.get("dispersion") is None:
                lines.append(f"| {p['period']} | {v.get('n', 0)} | 样本不足 | — | — | — | — |"); continue
            d = "—" if v["drift"] is None else f"{v['drift']:.3f}"
            ratio = "—" if v.get("ratio") is None else (f"**{v['ratio']:.1f}×**" if v["significant"] else f"{v['ratio']:.1f}×")
            lines.append(f"| {p['period']} | {v['n']} | {d} | {ratio} | {v['dispersion']:.3f} | "
                         f"{'—' if v['novel_share'] is None else format(100 * v['novel_share'], '.0f') + '%'} | {'；'.join(v['movers']) or '—'} |")
    return "\n".join(lines)
