"""语义维度的横截面排行：某一期（或全部时期）在一条轴上，哪些概念 / 链接簇 / 语义簇 / 视角 / 目录 / 单篇 / 日 / 周 / 月最靠两端。

只读 brief.load() 的结构快照与语义层逐篇分数，零模型调用。读数口径与 company_layer.axis_z、semantic_axes.series 相同：
每篇 (分数 − 全库均值) ÷ 全库标准差，另给扣来源基准的 adjusted，对象读数 = 当期成员的均值；相对自身历史的 z 与 company_layer.axis_series 相同。
自定义轴由服务端 axis_service 现算后传入（与 graph["semantic"]["axes"] 同形）。日与周的分桶需要到日的材料日期：
调用方给 day_of（路径 → YYYY-MM-DD），没给时从文件名解析（与 doc_date.material_date 的第一个八位日期一致）。
"""
import collections
import datetime as dt
import math
import re

import numpy as np

from audit import GENERIC, NOISE
from sources import SRC_CN, LENS_CN
import semantic_axes

KINDS = ("concept", "cluster", "semantic", "lens", "folder", "note", "day", "week", "month")
TIME_KINDS = ("day", "week", "month")
SORTS = ("value", "bound", "change", "z")
WINDOWS = ("quarter", "month")
MIN_N = {"concept": 10, "cluster": 5, "semantic": 5, "lens": 5, "folder": 5, "note": 1, "day": 1, "week": 2, "month": 3}
MAX_LIMIT, MAX_DEPTH, MIN_HISTORY, SCALE = 50, 6, 3, semantic_axes.SCALE
KIND_CN = {"concept": "概念", "cluster": "链接簇", "semantic": "语义簇", "lens": "视角", "folder": "目录", "note": "笔记", "day": "日", "week": "周", "month": "月"}
SORT_CN = {"value": "读数", "bound": "保守（按区间）", "change": "较上期变化", "z": "相对自身历史"}
RE_PERIOD = re.compile(r"^(fy|cy)?\s*\d{2,4}[ea]?$|^[1-4]q\s*(fy)?\d{0,4}[ea]?$|^q[1-4]\s*(fy)?\d{0,4}[ea]?$|^\d[qh]\d{2}$|^h[12]\s*(fy)?\d{0,4}$"
                       r"|^\d{1,2}月$|^20\d{2}年?$|^20\d{2}\s*q[1-4]$|^20\d{2}[-/.]\d{1,2}$|^第[一二三四]季度$", re.I)
RE_DAY = re.compile(r"(?<!\d)(20\d{2})[-_.]?(0[1-9]|1[0-2])[-_.]?(0[1-9]|[12]\d|3[01])(?!\d)")
RE_BOUND = re.compile(r"^(20\d{2})(?:Q([1-4])|-(\d{2})(?:-(\d{2}))?)?$", re.I)


class RankError(ValueError):
    pass


def is_noise(w):
    """不进排行宇宙的概念名：期别记号、图片与文件残留、泛词、单字符。1–3 个字母的实体（ABC / XYZ / XYW）保留。"""
    lw = w.lower().strip()
    return (len(lw) <= 1 or bool(RE_PERIOD.match(lw)) or bool(GENERIC.match(w)) or bool(NOISE.search(w))
            or lw.startswith("pasted image") or "img-" in lw or lw.endswith((".png", ".jpg", ".jpeg")))


# ---------- 快照准备 ----------
def _prep(data):
    sem = (data.get("g") or {}).get("semantic")
    if not isinstance(sem, dict) or not sem.get("paths"):
        raise RankError("semantic_unavailable: 当前结构快照没有语义层，等下一次夜间构建")
    memo = data.get("_rank_prep")
    if memo is not None and memo[0] is sem:
        return memo[1]
    paths = sem["paths"]
    nid_by_path = {v["path"]: k for k, v in data.get("notes", {}).items()}
    nid_of = [nid_by_path.get(p) for p in paths]
    ym = (sem.get("axes") or {}).get("ym")
    if not ym:
        known = data.get("ym") or {}
        ym = []
        for nid in nid_of:
            y, m = known.get(nid, (None, None)) if nid is not None else (None, None)
            ym.append(y * 100 + m if y and m else 0)
    P = {"sem": sem, "paths": paths, "pos": {p: i for i, p in enumerate(paths)}, "n": len(paths), "nid_of": nid_of,
         "sem_of_nid": {nid: i for i, nid in enumerate(nid_of) if nid is not None},
         "src_names": list(sem.get("src_names") or []), "src_idx": np.asarray([row[4] for row in sem["nodes"]], np.int64),
         "ym": np.asarray(ym, np.int64), "titles": sem.get("titles") or [p.rsplit("/", 1)[-1][:-3] for p in paths], "keys": {}}
    data["_rank_prep"] = (sem, P)
    return P


def axis_values(P, axis=None, custom=None):
    """(轴的说明, 绝对读数, 扣来源基准的读数)。绝对读数 = (分数 − 全库均值) ÷ 全库标准差，排行按它算；
    扣来源基准的读数 = (分数 − 该篇来源的基准，没有基准的来源用全库均值) ÷ 全库标准差，与 evolve、company 同口径，只随行附上供对照。缺向量的笔记为 nan。"""
    sem = P["sem"]
    if custom is not None and axis in (None, "custom", custom["axes"][0]["id"]):
        meta, raw = custom["axes"][0], custom["scores"][custom["axes"][0]["id"]]
    else:
        if not semantic_axes.available(sem):
            raise RankError("axis_unavailable: 本代结构没有语义维度轴；可用 custom_axis 给一组锚句")
        ids = [a["id"] for a in sem["axes"]["axes"]]
        axis = axis or ("certainty" if "certainty" in ids else ids[0])
        if axis not in ids:
            raise RankError("axis must be one of " + ", ".join(ids) + "（给了 custom_axis 时也可写 custom）")
        meta, raw = next(a for a in sem["axes"]["axes"] if a["id"] == axis), sem["axes"]["scores"][axis]
    z = np.asarray([np.nan if v is None else v / SCALE for v in raw], np.float64)
    mean, sd = (meta["mean"] if meta.get("mean") is not None else 0.0), (meta.get("std") or 1.0)
    base = np.full(P["n"], mean, np.float64)
    for k, name in enumerate(P["src_names"]):
        if name in (meta.get("baseline") or {}):
            base[P["src_idx"] == k] = meta["baseline"][name]
    return meta, (z - mean) / sd, (z - base) / sd


def period_keys(P, window):
    if window not in P["keys"]:
        ym = P["ym"]
        if window == "quarter":
            keys = [f"{v // 100}Q{(v % 100 - 1) // 3 + 1}" if v else "" for v in ym]
        else:
            keys = [f"{v // 100}-{v % 100:02d}" if v else "" for v in ym]
        P["keys"][window] = np.asarray(keys)
    return P["keys"][window]


def key_of(y, m, window):
    return f"{y}Q{(m - 1) // 3 + 1}" if window == "quarter" else f"{y}-{m:02d}"


def parse_bound(s, end=False):
    """2026 / 2026Q3 / 2026-09 / 2026-09-15 → date；end=True 时取该期最后一天。"""
    m = RE_BOUND.match(str(s).strip().upper())
    if not m:
        raise RankError("since / until must be like 2026, 2026Q3, 2026-09 or 2026-09-15")
    y = int(m.group(1))
    if m.group(2):
        q = int(m.group(2)); mo = (q - 1) * 3 + (3 if end else 1)
    elif m.group(3):
        mo = int(m.group(3))
        if not 1 <= mo <= 12:
            raise RankError("since / until month must be 01..12")
    else:
        mo = 12 if end else 1
    if m.group(4):
        return dt.date(y, mo, int(m.group(4)))
    if end:
        nxt = dt.date(y + (mo == 12), mo % 12 + 1, 1)
        return nxt - dt.timedelta(days=1)
    return dt.date(y, mo, 1)


def day_from_path(path):
    base = path.rsplit("/", 1)[-1]
    for m in RE_DAY.finditer(base):
        try:
            return dt.date(int(m.group(1)), int(m.group(2)), int(m.group(3)))
        except ValueError:
            continue
    return None


def day_array(P, day_of=None):
    """逐篇到日的材料日期（date 或 None）：优先调用方给的 day_of，其次文件名；年月要与语义层记录的一致。"""
    out = []
    for i, p in enumerate(P["paths"]):
        d = None
        iso = (day_of or {}).get(p)
        if iso:
            try:
                d = dt.date.fromisoformat(str(iso)[:10])
            except ValueError:
                d = None
        if d is None:
            d = day_from_path(p)
        if d is not None and P["ym"][i] and d.year * 100 + d.month != int(P["ym"][i]):
            d = None
        out.append(d)
    return out


# ---------- 对象枚举 ----------
def _resolve_within(data, P, within):
    """范围：目录前缀（可多个）与簇引用的并集。返回 (允许的下标集合或 None, 说明列表)。"""
    if within in (None, "", []):
        return None, [], []
    items = [within] if isinstance(within, str) else list(within)
    allowed, labels, folders = set(), [], []
    for w in items:
        w = str(w).strip()
        if not w:
            continue
        if ":" in w:
            import evolve2
            try:
                label, nids, extra = evolve2.resolve_target(data, "cluster", w)
            except Exception as exc:
                raise RankError(f"within 里的簇引用无效：{exc}") from None
            hit = {P["sem_of_nid"][n] for n in nids if n in P["sem_of_nid"]}
            allowed |= hit; labels.append(f"簇 {label}（{len(hit)} 篇）")
        else:
            prefix = w.strip("/")
            hit = {i for i, p in enumerate(P["paths"]) if p.startswith(prefix + "/")}
            if not hit:
                raise RankError(f"没有路径前缀为「{prefix}/」的笔记")
            allowed |= hit; labels.append(f"目录 {prefix}（{len(hit)} 篇）"); folders.append(prefix)
    return allowed, labels, folders


def _source_mask(P, exclude_sources):
    if not exclude_sources:
        return None, []
    names = [exclude_sources] if isinstance(exclude_sources, str) else list(exclude_sources)
    cn = {SRC_CN.get(x, x) for x in names}
    unknown = [x for x in cn if x not in P["src_names"]]
    if unknown:
        raise RankError("exclude_sources 里没有这种来源：" + "、".join(unknown) + "；可用：" + "、".join(P["src_names"]))
    drop = {k for k, name in enumerate(P["src_names"]) if name in cn}
    return np.asarray([k not in drop for k in P["src_idx"]], bool), sorted(cn)


def _folder_key(path, folders, depth):
    parts = path.split("/")[:-1]
    for f in folders:
        if path.startswith(f + "/"):
            rest = parts[len(f.split("/")):]
            return f + ("/" + "/".join(rest[:depth]) if rest[:depth] else "")
    rel = parts
    return "/".join(rel[:depth]) if rel else "根目录"


def objects_of(data, P, kind, universe, within_folders=(), depth=None, day_of=None):
    """返回 [{"id", "label", "members": 下标数组, "extra": {...}, "order": 时间类对象的排序键}]；members 已按范围与来源过滤。"""
    sem, keep = P["sem"], universe
    out = []

    def push(oid, label, idx, extra=None, order=None):
        idx = np.asarray(sorted(i for i in idx if keep is None or keep[i]), np.int64)
        if len(idx):
            out.append({"id": oid, "label": label, "members": idx, "extra": extra or {}, "order": order})

    if kind == "concept":
        s_of = P["sem_of_nid"]
        for c, nids in data["notes_of"].items():
            if is_noise(c):
                continue
            push(c, c, (s_of[n] for n in nids if n in s_of), {"df": len(nids)})
    elif kind == "semantic":
        import semantic_api
        ix = semantic_api._idx(data)
        for k, r in enumerate(sem["roots"]):
            push(semantic_api.ref(data, r["id"]), r.get("display_name") or r["id"], ix["root_members"][k], {"cluster_id": semantic_api.ref(data, r["id"]), "level": 1})
        for k, s in enumerate(sem.get("subs") or []):
            push(semantic_api.ref(data, s["id"]), s.get("display_name") or s["id"], ix["sub_members"][k], {"cluster_id": semantic_api.ref(data, s["id"]), "level": 2})
    elif kind == "cluster":
        import structure_api as api
        h, nodes = api._hierarchy(data)
        s_of, names = P["sem_of_nid"], data["g"]["names"]
        grouped = {}
        try:
            import relations
            G = relations.groups_for(data)
            leaf_nodes = collections.defaultdict(list)
            for node in h["nodes"]:
                for leaf in G.leaves_under(node):
                    leaf_nodes[leaf].append(node["id"])
            for nid, gs in G.note_groups.items():
                for g in gs:
                    for node_id in leaf_nodes.get(g, ()):
                        grouped.setdefault(node_id, set()).add(nid)
        except Exception:
            grouped = {}
        for node in h["nodes"]:
            nids = grouped.get(node["id"])
            basis = "grouped_notes"
            if not nids:
                basis, nids = "concept_union", set()
                for i in node["members"]:
                    nids.update(data["notes_of"].get(names[i], ()))
            label = node.get("display_name") or " · ".join(names[i] for i in node.get("representatives", [])[:3]) or node["id"]
            push(api._ref(h, node["id"]), label, (s_of[n] for n in nids if n in s_of), {"cluster_id": api._ref(h, node["id"]), "level": node["level"], "membership": basis})
    elif kind == "lens":
        s_of, by = P["sem_of_nid"], collections.defaultdict(set)
        for nid, ls in (data.get("lens") or {}).items():
            if nid in s_of:
                for l in ls:
                    by[LENS_CN.get(str(l).lower(), l)].add(s_of[nid])
        if not by:
            raise RankError("当前快照没有视角标签")
        for l, idx in by.items():
            push(l, l, idx)
    elif kind == "folder":
        d = depth if depth is not None else (1 if within_folders else 2)
        by = collections.defaultdict(list)
        for i, p in enumerate(P["paths"]):
            by[_folder_key(p, within_folders, d)].append(i)
        for f, idx in by.items():
            push(f, f, idx)
    elif kind == "note":
        for i, p in enumerate(P["paths"]):
            push(p, P["titles"][i], [i], {"path": p})
    else:
        days = day_array(P, day_of) if kind in ("day", "week") else None
        by, label_of = collections.defaultdict(list), {}
        for i in range(P["n"]):
            if kind == "month":
                v = int(P["ym"][i])
                if not v:
                    continue
                k = f"{v // 100}-{v % 100:02d}"; label_of[k] = k
            else:
                d = days[i]
                if d is None:
                    continue
                if kind == "day":
                    k = d.isoformat(); label_of[k] = k
                else:
                    start = d - dt.timedelta(days=d.weekday()); end = start + dt.timedelta(days=6)
                    iso = start.isocalendar()
                    k = start.isoformat()
                    label_of[k] = f"{iso[0]}-W{iso[1]:02d}（{start.month:02d}-{start.day:02d} ~ {end.month:02d}-{end.day:02d}）"
            by[k].append(i)
        for k in sorted(by):
            push(k, label_of[k], by[k], {"from": k}, order=k)
    return out


# ---------- 统计 ----------
def _stat(vals):
    n = len(vals)
    m = float(vals.mean())
    se = float(vals.std(ddof=1) / math.sqrt(n)) if n > 1 else None
    return {"n": n, "value": m, "lo": None if se is None else m - 1.96 * se, "hi": None if se is None else m + 1.96 * se, "se": se}


def _z_history(hist, m, se):
    if len(hist) < MIN_HISTORY:
        return None
    mu = sum(hist) / len(hist)
    sd = math.sqrt(sum((x - mu) ** 2 for x in hist) / len(hist))
    spread = max(sd, se or 0.0)
    return (m - mu) / spread if spread > 1e-9 else None


def _series(z, pk, members, min_n):
    """一个对象各期的读数：{期: {n, value, lo, hi, se, z_history, members}}（按期升序计算 z_history）。"""
    zz, pp = z[members], pk[members]
    ok = ~np.isnan(zz) & (pp != "")
    per = collections.defaultdict(list)
    for key, v, i in zip(pp[ok], zz[ok], members[ok]):
        per[key].append((float(v), int(i)))
    rows, hist = {}, []
    for p in sorted(per):
        vals = np.asarray([v for v, _ in per[p]], np.float64)
        if len(vals) < min_n:
            rows[p] = {"n": int(len(vals)), "value": None}
            continue
        row = _stat(vals)
        row["z_history"] = _z_history(hist, row["value"], row["se"])
        row["members"] = [i for _, i in per[p]]
        hist.append(row["value"])
        rows[p] = row
    return rows


def _sources(P, idx, top=2):
    cnt = collections.Counter(P["src_names"][k] if 0 <= k < len(P["src_names"]) else "未识别" for k in P["src_idx"][np.asarray(idx, np.int64)])
    return "/".join(f"{k}{v}" for k, v in cnt.most_common(top))


def _rnd(v, k=3):
    return None if v is None else round(float(v), k)


# ---------- 主入口 ----------
def rank(data, kind="concept", axis=None, custom_axis=None, period=None, window="quarter", since=None, until=None, sort="value",
         limit=10, min_n=None, within=None, depth=None, exclude_sources=None, day_of=None, today=None):
    if kind not in KINDS:
        raise RankError("kind must be one of " + ", ".join(KINDS))
    if sort not in SORTS:
        raise RankError("sort must be one of " + ", ".join(SORTS))
    if window not in WINDOWS:
        raise RankError("window must be quarter or month")
    if type(limit) is bool or not isinstance(limit, int) or not 1 <= limit <= MAX_LIMIT:
        raise RankError(f"limit must be an integer 1..{MAX_LIMIT}")
    min_n = MIN_N[kind] if min_n is None else min_n
    if type(min_n) is bool or not isinstance(min_n, int) or min_n < 1:
        raise RankError("min_n must be a positive integer")
    if depth is not None and (type(depth) is bool or not isinstance(depth, int) or not 1 <= depth <= MAX_DEPTH):
        raise RankError(f"depth must be an integer 1..{MAX_DEPTH}")
    if kind in TIME_KINDS and period not in (None, "", "all"):
        raise RankError("day / week / month 本身就是期：用 since / until 限定范围，不用 period")
    today = today or dt.date.today()
    P = _prep(data)
    meta, z, z_adj = axis_values(P, axis, custom_axis)
    allowed, within_labels, within_folders = (None, [], []) if within in (None, "", []) else _resolve_within(data, P, within)
    smask, excluded = _source_mask(P, exclude_sources)
    universe = None
    if allowed is not None or smask is not None:
        universe = np.ones(P["n"], bool) if allowed is None else np.asarray([i in allowed for i in range(P["n"])], bool)
        if smask is not None:
            universe &= smask
    objs = objects_of(data, P, kind, universe, within_folders, depth, day_of)
    lo_b = parse_bound(since) if since not in (None, "") else None
    hi_b = parse_bound(until, end=True) if until not in (None, "") else None
    if lo_b and hi_b and lo_b > hi_b:
        raise RankError("since must not be later than until")

    items, target, in_progress, before, available = [], None, False, None, []
    if kind in TIME_KINDS:
        keys = [o["order"] for o in objs]
        lo_k = None if lo_b is None else (lo_b.isoformat() if kind != "month" else f"{lo_b.year}-{lo_b.month:02d}")
        hi_k = None if hi_b is None else (hi_b.isoformat() if kind != "month" else f"{hi_b.year}-{hi_b.month:02d}")
        hist, prev = [], None
        for o in objs:
            v = z[o["members"]]; v = v[~np.isnan(v)]
            if len(v) < min_n:
                continue
            row = _stat(v)
            row["z_history"] = _z_history(hist, row["value"], row["se"])
            row["previous"] = None if prev is None else prev["value"]
            row["change"] = None if prev is None else row["value"] - prev["value"]
            row["contrib"] = [int(i) for i in o["members"][~np.isnan(z[o["members"]])]]
            hist.append(row["value"]); prev = row
            if (lo_k is None or o["order"] >= lo_k) and (hi_k is None or o["order"] <= hi_k):
                items.append((o, row))
        target = "all" if lo_k is None and hi_k is None else f"{lo_k or '…'} ~ {hi_k or '…'}"
    else:
        pk = period_keys(P, window)
        cur = key_of(today.year, today.month, window)
        lo_k = None if lo_b is None else key_of(lo_b.year, lo_b.month, window)
        hi_k = None if hi_b is None else key_of(hi_b.year, hi_b.month, window)
        if period is not None and str(period).strip().lower() == "all":
            sel = ~np.isnan(z)
            if lo_k is not None or hi_k is not None:
                sel &= pk != ""
                if lo_k is not None: sel &= pk >= lo_k
                if hi_k is not None: sel &= pk <= hi_k
            for o in objs:
                m = o["members"][sel[o["members"]]]
                if len(m) < min_n:
                    continue
                row = _stat(z[m]); row.update(z_history=None, previous=None, change=None, contrib=[int(i) for i in m])
                items.append((o, row))
            target = "all"
        else:
            series = {o["id"]: _series(z, pk, o["members"], min_n) for o in objs}
            counts = collections.Counter(p for s in series.values() for p, r in s.items() if r.get("value") is not None)
            all_periods = sorted(set(pk[pk != ""].tolist()))
            candidates = [p for p in all_periods if counts.get(p) and (lo_k is None or p >= lo_k) and (hi_k is None or p <= hi_k)]
            available = [(p, counts[p]) for p in candidates][-12:]
            if period is not None and str(period).strip():
                target = str(period).strip().upper() if window == "quarter" else str(period).strip()
                if target not in all_periods:
                    raise RankError(f"period must be one of {all_periods[0]} … {all_periods[-1]}（写法随 window），或 all")
                if not counts.get(target):
                    raise RankError(f"{target} 没有任何{KIND_CN[kind]}达到 min_n={min_n} 篇")
            else:
                finished = [p for p in candidates if p < cur]
                target = next((p for p in reversed(finished) if counts[p] >= 2 * limit), None) or (finished[-1] if finished else None) or (candidates[-1] if candidates else None)
                if target is None:
                    raise RankError(f"没有任何{KIND_CN[kind]}在任何一期达到 min_n={min_n} 篇")
            in_progress = target >= cur
            at = all_periods.index(target)
            before = all_periods[at - 1] if at else None
            for o in objs:
                r = series[o["id"]].get(target)
                if not r or r.get("value") is None:
                    continue
                prev = (series[o["id"]].get(before) or {}).get("value") if before else None
                row = dict(r); row.update(previous=prev, change=None if prev is None else r["value"] - prev, contrib=r["members"])
                items.append((o, row))

    # 排序键、同组合并、来源构成
    keyf = {"value": lambda r: r["value"], "bound": lambda r: r["value"], "change": lambda r: r["change"], "z": lambda r: r["z_history"]}[sort]
    items = [(o, r) for o, r in items if keyf(r) is not None]
    merged, seen = [], {}
    for o, r in items:
        sig = tuple(r["contrib"])
        if sig in seen:
            merged[seen[sig]]["names"].append(o["label"]); continue
        seen[sig] = len(merged)
        merged.append({"id": o["id"], "label": o["label"], "names": [o["label"]], "extra": o["extra"], "row": r})
    for m in merged:
        m["row"]["sources"] = _sources(P, m["row"]["contrib"])
        m["row"]["adjusted"] = float(np.nanmean(z_adj[np.asarray(m["row"]["contrib"], np.int64)])) if m["row"]["contrib"] else None
        if len(m["names"]) > 1 and kind not in TIME_KINDS:
            m["names"].sort(); m["label"] = m["names"][0]
    merged.sort(key=lambda m: (-keyf(m["row"]), m["label"]))
    total = len(merged)
    vals = np.asarray([keyf(m["row"]) for m in merged], np.float64)
    if sort == "bound":
        top = sorted(merged, key=lambda m: (-(m["row"]["lo"] if m["row"]["lo"] is not None else m["row"]["value"]), m["label"]))[:limit]
        bottom = sorted(merged, key=lambda m: ((m["row"]["hi"] if m["row"]["hi"] is not None else m["row"]["value"]), m["label"]))[:limit]
        rank_of = {id(m): j + 1 for j, m in enumerate(merged)}
    else:
        top, bottom = merged[:limit], merged[limit:][::-1][:limit]
        rank_of = {id(m): j + 1 for j, m in enumerate(merged)}

    def item(m):
        r = m["row"]
        out = {"rank": rank_of[id(m)], "id": m["id"], "label": m["label"], "names": m["names"], "value": _rnd(r["value"]), "lo": _rnd(r.get("lo")), "hi": _rnd(r.get("hi")),
               "n": r["n"], "sources": r["sources"], "previous": _rnd(r.get("previous")), "change": _rnd(r.get("change")), "z_history": _rnd(r.get("z_history"), 2),
               "adjusted": _rnd(r.get("adjusted"))}
        out.update({k: v for k, v in m["extra"].items() if k != "from"})
        return out

    return {"kind": kind, "axis": meta["id"], "axis_name": meta.get("name"), "pos_label": meta["pos_label"], "neg_label": meta["neg_label"],
            "window": window if kind not in TIME_KINDS else None, "period": target, "in_progress": bool(in_progress), "previous_period": before,
            "since": None if lo_b is None else lo_b.isoformat(), "until": None if hi_b is None else hi_b.isoformat(),
            "within": within_labels, "exclude_sources": excluded, "min_n": min_n, "sort": sort, "limit": limit, "objects": total,
            "median": _rnd(float(np.median(vals))) if total else None, "p25": _rnd(float(np.percentile(vals, 25))) if total else None,
            "p75": _rnd(float(np.percentile(vals, 75))) if total else None, "highest": [item(m) for m in top], "lowest": [item(m) for m in bottom],
            "periods": [{"period": p, "objects": c} for p, c in available],
            "unit": "全库标准差（不扣来源基准；adjusted 为扣来源基准的读数，与 evolve、company 同口径）",
            **({"membership": "grouped_notes 优先，取不到时概念并集"} if kind == "cluster" else {})}


# ---------- 文字输出 ----------
def _cell(v, k=2, sign=True):
    if v is None:
        return "—"
    return f"{v:+.{k}f}" if sign else f"{v:.{k}f}"


def render(r):
    kind_cn, pos_l, neg_l = KIND_CN[r["kind"]], r["pos_label"], r["neg_label"]
    scope = "；".join(r["within"]) if r["within"] else "全库"
    period = r["period"] + ("（进行中）" if r["in_progress"] else "")
    head = [f"### 排行 · {kind_cn} · {r['axis_name'] or r['axis']}（{pos_l} ↔ {neg_l}）· {'范围 ' + period if r['kind'] in TIME_KINDS else '期 ' + period} · 范围：{scope}"
            + (f" · 排除来源：{'、'.join(r['exclude_sources'])}" if r["exclude_sources"] else "")]
    if r["objects"]:
        head.append(f"有读数的{kind_cn} {r['objects']} 个（每个不少于 {r['min_n']} 篇）· 中位数 {_cell(r['median'])}，中间一半 {_cell(r['p25'])} ~ {_cell(r['p75'])} · 排序：{SORT_CN[r['sort']]}")
    else:
        head.append(f"没有{kind_cn}达到 min_n={r['min_n']} 篇，或按 {SORT_CN[r['sort']]} 排序时都没有可比的上一期 / 历史")
    name_col = {"concept": "概念", "cluster": "链接簇", "semantic": "语义簇", "lens": "视角", "folder": "目录", "note": "笔记", "day": "日", "week": "周", "month": "月"}[r["kind"]]
    prev_col = "较上一桶" if r["kind"] in TIME_KINDS else (f"较 {r['previous_period']}" if r.get("previous_period") else "较上期")
    cols = f"| 名次 | {name_col} | 读数 | 95% 区间 | 篇数 | 来源 | {prev_col} | 相对自身历史 z |"
    sep = "| --- | --- | --- | --- | --- | --- | --- | --- |"

    def line(x):
        name = "＝".join(x["names"])[:60]
        if r["kind"] == "note":
            name += f"（{x.get('path', '')}）"
        elif r["kind"] in ("semantic", "cluster"):
            name += f"（{x.get('cluster_id', '').split(':')[-1]}）"
        ci = "—" if x["lo"] is None else f"{x['lo']:+.2f} ~ {x['hi']:+.2f}"
        chg = "—" if x["change"] is None else f"{x['change']:+.2f}（上期 {x['previous']:+.2f}）"
        return f"| {x['rank']} | {name} | {_cell(x['value'])} | {ci} | {x['n']} | {x['sources']} | {chg} | {_cell(x['z_history'], 1)} |"

    titles = {"value": (f"最偏「{pos_l}」", f"最偏「{neg_l}」"), "bound": (f"最偏「{pos_l}」（按区间下界）", f"最偏「{neg_l}」（按区间上界）"),
              "change": (f"往「{pos_l}」移动最多", f"往「{neg_l}」移动最多"), "z": ("相对自身历史最高", "相对自身历史最低")}[r["sort"]]
    lines = head
    for title, rows in zip(titles, (r["highest"], r["lowest"])):
        if rows:
            lines += ["", title, cols, sep] + [line(x) for x in rows]
        elif r["highest"]:
            lines += ["", f"{title}：有读数的{kind_cn}不超过 limit={r['limit']} 个，已全部列在上表"]
    if r.get("periods") and r["kind"] not in TIME_KINDS:
        lines += ["", "可排的期（有读数的对象数）：" + "、".join(f"{p['period']}({p['objects']})" for p in r["periods"])]
    lines += ["", f"读数 = 该{kind_cn}在这条维度上成员笔记的平均位置，不扣来源基准，单位是全库标准差；公告、财报、日更一类材料天然偏“确定”“乐观”，访谈、播客、论文一类偏另一端，所以来源列是读数的一部分。"
              "读数量的是材料的措辞往哪边偏，不是立场或对错；两端常是小样本与某一类来源占多数的对象，看篇数、区间与来源列，回读原文再下结论。"
              "evolve 与 company 的读数扣了来源基准，不能与这里的读数直接相减；format=json 的每行另给 adjusted（扣来源基准的读数）供对照。"]
    nxt = {"concept": "evolve(concept=<名>) 看走势，brief(<名>) 取材", "semantic": "search(cluster_id=<引用>) 取材，evolve(kind=\"cluster\", target=<引用>) 看走势",
           "cluster": "cluster(<引用>) 看成员，evolve(kind=\"cluster\", target=<引用>) 看走势", "lens": "evolve(kind=\"lens\", target=<视角>) 看走势",
           "folder": "evolve(kind=\"folder\", target=<目录>) 看走势，search(path=<目录>) 取材", "note": "read_file(<路径>) 读原文",
           "day": "read_file 读那一天的笔记", "week": "search(date_after, date_before) 取那一周的材料", "month": "timeline 或 search(date_after, date_before) 取那个月的材料"}[r["kind"]]
    lines.append(f"下一步：{nxt}；period 可换别的期或 all，sort 可换 value / bound / change / z，within 限定目录或簇，custom_axis 换一条自定义维度。")
    return "\n".join(lines)
