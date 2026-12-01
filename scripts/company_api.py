"""公司工具的查询与文字输出。读结构快照里的 companies（company_layer 在结构构建时写入），不调用生成模型、不写库。

语义维度的读数由笔记正文的向量算出：每篇笔记在一条轴上的位置 = 它的向量在这条轴方向上的投影，扣来源基准后除以全库标准差。
页面与本模块用同一份逐篇分数、同一套算式，读数逐位相等。
"""
import collections

import company_layer as layer
from sources import SRC_CN

VIEWS = ("overview", "new", "trend", "rank", "compare", "correlates", "concepts", "peers", "homepage", "nearby", "coverage")
SCOPES = layer.SCOPES                                  # 读数的取材范围：folder / core / mention / all
PATH_SCOPES = ("folder", "core", "all")                # search / timeline 收窄候选用的笔记范围
SORTS = ("attention", "tone", "recent", "size")
TIER_CN = {"focus": "重点覆盖", "watch": "观察池", "other": "其他目录", "none": "无文件夹"}
SCOPE_CN = {"folder": "目录内", "core": "以它为主题", "mention": "别处提到它的句子", "all": "以它为主题的笔记加上别处提到它的句子"}
KIND_CN = {"call": "电话会", "review": "财报解读", "annual": "年报", "investor_day": "投资者日", "expert": "专家访谈", "own": "自产研究"}
TYPE_CN = {"company": "公司", "product": "产品与技术", "person": "人物", "institution": "机构", "place": "地区", "source": "来源", "": "主题"}
SENT_CN = {"pos": "正面", "neu": "中性", "neg": "负面"}
MIN_TREND_NOTES = 20
MIN_ATTENTION_NOTES = 6          # 最近两期合计少于这么多篇时，关注度变化不参与排序
RISING_RATIO = 1.3
MAX_LIMIT = 50
EVIDENCE = 3                      # 查看某一期的依据时，读数最高与最低的各列几条
MAX_EVIDENCE = 10
SENTENCES = 3                     # 一条提及窗口的依据最多给几句原文
STANDING_CN = {"solid": "较可靠", "doubt": "存疑", "chance": "接近偶然"}
NEARBY_MIN_VOTES = 2
MIN_CORRELATION_PERIODS = 8       # 两家公司并排时，至少有这么多个共同的期才算相关
MIN_SHARED_MONTHS = 12            # 同涨同跌只按月算：共同的月份不少于这么多，且不少于这家公司有读数的月数的一半
MIN_CONCEPT_NOTES = 40            # 统计窗口里有读数的笔记不到这么多篇的概念，不参与相关
HUB_NOTES = 1500                  # 全库到处都出现的概念不参与相关
MIN_CROSS_COMPANIES = 5
ARGS = {"name", "aspect", "question", "view", "scope", "since", "limit", "sort", "format", "window", "tier", "sector", "all",
        "axis", "period", "vector_signals", "with"}


class CompanyError(ValueError):
    pass


def block(data):
    b = (data.get("g") or {}).get("companies")
    return b if isinstance(b, dict) and b.get("version") == layer.VERSION and b.get("rows") else None


def _require(data):
    b = block(data)
    if b is None:
        raise CompanyError("company_unavailable: 当前结构快照里没有公司数据，等下一次结构重建")
    return b


# ---------- 名字 ----------
def _index(data, b):
    cache = data.get("_company_index")
    if cache is not None and cache[0] is b:
        return cache[1]
    by = collections.defaultdict(list)
    for k, r in enumerate(b["rows"]):
        keys = [r["name"], *(r.get("aliases") or [])]
        if r.get("ticker"):
            keys.append(r["ticker"])
        for a in keys:
            if a and k not in by[a.lower()]:
                by[a.lower()].append(k)
    data["_company_index"] = (b, by)
    return by


def resolve(data, name):
    """返回 (行号或 None, 候选行号列表)。先按名字、别名、代码精确匹配（不分大小写），再经别名表归一，最后按子串列候选。"""
    b = _require(data)
    by = _index(data, b)
    low = (name or "").strip().lower()
    if not low:
        raise CompanyError("name is empty")
    hits = by.get(low, [])
    if len(hits) == 1:
        return hits[0], hits
    if len(hits) > 1:
        return None, hits
    canon = (data.get("canon") or {}).get(name.strip())
    if canon is None:
        canon = next((c for t, c in (data.get("canon") or {}).items() if t.lower() == low), None)
    if canon and by.get(canon.lower()):
        h = by[canon.lower()]
        return (h[0], h) if len(h) == 1 else (None, h)
    cand = sorted({k for a, ks in by.items() if low in a for k in ks}, key=lambda k: -b["rows"][k]["n"][2])[:8]
    return None, cand


def note_ref(data, ref):
    """页面与本模块引用一篇笔记：语义层路径表的下标，或路径。返回库内路径。"""
    if type(ref) is int:
        paths = ((data.get("g") or {}).get("semantic") or {}).get("paths") or []
        return paths[ref] if 0 <= ref < len(paths) else None
    return ref if isinstance(ref, str) else None


def fmt_day(d):
    if not d:
        return "—"
    s = str(d)
    if len(s) == 8 and s[6:] != "00":
        return f"{s[:4]}-{s[4:6]}-{s[6:]}"
    return f"{s[:4]}-{s[4:6]}"


def aspect_of(b, text, k=None):
    """把调用方写的侧面（英文 id、中文名或主页小节名）对到一个侧面。k 是公司行号，用来认这家公司主页里自定义的小节名。
    返回 (侧面, 子侧面)；子侧面是 {"name", "sections"} 或 None；对不上返回 (None, None)。"""
    low = (text or "").strip().lower()
    if not low:
        return None, None
    aspects = b.get("aspects") or []
    for a in aspects:                                   # 侧面自己的名字最优先：某公司主页的 Risk 下有个 Demand 小节，写 demand 指的仍是需求这个侧面
        if low in (a["id"].lower(), a["name"].lower()):
            return a, None
    if k is not None and b["homepage"][k]:              # 其次是公司自己的小节名，例如某公司的 Hardware、Chips
        for s in b["homepage"][k]["sections"]:
            if s.get("aspect") and any(low == part.strip().lower() for part in s["path"]):
                found = next((a for a in aspects if a["id"] == s["aspect"]), None)
                generic = found is not None and low in (found["id"].lower(), found["name"].lower(), *found.get("sections", ()))
                if found is not None and not generic:
                    return found, {"name": text.strip(), "sections": [low]}
    for a in aspects:
        if low in (a["id"].lower(), a["name"].lower()):
            return a, None
        for sub in a.get("subaspects") or []:
            if low in (sub["id"].lower(), sub["name"].lower(), *sub.get("sections", ())):
                return a, {"name": sub["name"], "sections": list(sub.get("sections") or [])}
    aid, _ = layer.section_aspect([text], aspects)
    found = next((a for a in aspects if a["id"] == aid), None)
    if found is None:
        return None, None
    if low in ("risk", "risks") or (low in (found.get("sections") or []) and found["id"] != "risk"):
        return found, None
    return found, {"name": text.strip(), "sections": [low]}


# ---------- 公司的笔记范围（给 search / timeline 的 company 参数用） ----------
def paths_of(data, name, scope="all"):
    """一家公司的材料范围，返回库内路径集合。名册里的公司读结构库里的三层范围；不在名册的名字按概念提及取。"""
    if scope not in PATH_SCOPES:
        raise CompanyError("scope must be folder, core or all")
    notes = data["notes"]
    b = block(data)
    k, cand = resolve(data, name) if b is not None else (None, [])
    if k is not None and data.get("company_notes"):
        top = PATH_SCOPES.index(scope)
        return {notes[nid]["path"] for nid, tier in data["company_notes"].get(k, ()) if tier <= top and nid in notes}
    if k is None and cand:
        raise CompanyError("company_ambiguous: 「" + name + "」对应多家：" + " / ".join(b["rows"][i]["name"] for i in cand))
    import brief
    c = brief.resolve(name, data)
    if not isinstance(c, str):
        raise CompanyError(f"company_not_found: 名册和概念里都没有「{name}」")
    return {notes[n]["path"] for n in data["notes_of"][c] if n in notes}


def scope_of(data, name, scope="all"):
    """search / timeline 的 company 参数：返回 {"name", "scope", "paths"}；name 是名册里的规范名（不在名册时是概念名）。"""
    paths = paths_of(data, name, scope)
    b = block(data)
    k = resolve(data, name)[0] if b is not None else None
    if k is not None:
        return {"name": b["rows"][k]["name"], "scope": scope, "in_roster": True, "paths": paths}
    import brief
    return {"name": brief.resolve(name, data), "scope": "all", "in_roster": False, "paths": paths}


# ---------- 读数：由逐篇的向量分数现算 ----------
def _sem(data):
    return (data.get("g") or {}).get("semantic") or {}


def _memo(data, key, anchor):
    cache = data.get(key)
    if cache is None or cache[0] is not anchor:
        cache = data[key] = (anchor, {})
    return cache[1]


def note_months(data):
    """语义层每篇笔记的材料年月（YYYYMM，日期不可信的为 0），顺序同路径表。"""
    sem = _sem(data)
    ym = (sem.get("axes") or {}).get("ym")
    if ym:
        return ym
    memo = _memo(data, "_company_ym", sem)
    if "ym" not in memo:
        by_path = {v["path"]: k for k, v in data["notes"].items()}
        known = data.get("ym") or {}
        out = []
        for p in sem.get("paths") or []:
            y, m = known.get(by_path.get(p), (None, None))
            out.append(y * 100 + m if y else 0)
        memo["ym"] = out
    return memo["ym"]


def axis_values(data, axis_id, custom=None):
    """(轴的说明, 每篇笔记的读数)。custom 是服务端按锚句现算的自定义轴，与语义层的 axes 同形。"""
    sem = _sem(data)
    if custom is not None and axis_id == custom["axes"][0]["id"]:
        meta = custom["axes"][0]
        return meta, layer.axis_z(sem, meta, custom["scores"][meta["id"]])
    memo = _memo(data, "_company_z", sem)
    if axis_id not in memo:
        meta = next((x for x in (sem.get("axes") or {}).get("axes") or [] if x["id"] == axis_id), None)
        if meta is None:
            raise CompanyError("axis must be one of " + ", ".join(x["id"] for x in (sem.get("axes") or {}).get("axes") or []))
        memo[axis_id] = (meta, layer.axis_z(sem, meta, sem["axes"]["scores"][axis_id]))
    return memo[axis_id]


def members(data, b, k, scope):
    """一家公司某一层范围内有向量的笔记，语义层路径表的下标，升序。scope：folder / core / all。"""
    memo = _memo(data, "_company_members", b)
    if (k, scope) not in memo:
        memo[(k, scope)] = layer.scope_indices(b["notes"][k], scope)
    return memo[(k, scope)]


def passage(b):
    """提及窗口（别处提到公司的句子）的数据；这一代结构没有算出来、或一句向量都没取到时返回 None。"""
    p = b.get("passage")
    return p if isinstance(p, dict) and p.get("rows") and (p.get("stats") or {}).get("scored") else None


def window_values(data, b, k, axis_id, custom=None):
    """一家公司的提及窗口在一条维度上的读数，顺序同 passage["rows"][k]；没有数据时返回 None。"""
    P = passage(b)
    if P is None:
        return None
    sem = _sem(data)
    row = P["rows"][k]
    memo = _memo(data, "_company_windows", P)
    if custom is not None and axis_id == custom["axes"][0]["id"]:
        extra = custom.get("passage")
        if not extra:
            return None
        if "offsets" not in memo:
            memo["offsets"] = layer.passage_offsets(P)
        at = memo["offsets"][k]
        return layer.passage_z(sem, extra, extra["scores"][at:at + len(row["w"])], layer.decode_indices(row["i"]), extra.get("scale", P["scale"]))
    if axis_id not in P["axes"] or axis_id not in row:
        return None
    if (k, axis_id) not in memo:
        memo[(k, axis_id)] = layer.passage_z(sem, P["axes"][axis_id], row[axis_id], layer.decode_indices(row["i"]), P["scale"])
    return memo[(k, axis_id)]


def scope_available(b, scope, custom=None):
    if scope in ("folder", "core"):
        return True
    return passage(b) is not None and (custom is None or bool(custom.get("passage")))


def units(data, b, k, scope, axis_id, custom=None):
    """一家公司在某个范围里参与读数的单位：[(语义层下标, 读数, 1 = 提及窗口 / 0 = 整篇)]。"""
    _, z = axis_values(data, axis_id, custom)
    P = passage(b)
    windows = window_values(data, b, k, axis_id, custom) if scope in ("mention", "all") else None
    return layer.scope_units(b["notes"][k], P["rows"][k] if P is not None and windows is not None else None, scope, z, windows)


def axis_rows(data, b, k, scope, axis_id, grain, custom=None):
    memo = _memo(data, "_company_series", b) if custom is None else {}
    key = (k, scope, axis_id, grain)
    if key not in memo:
        memo[key] = layer.axis_series(layer.axis_sparse(units(data, b, k, scope, axis_id, custom), note_months(data), b["months"]), b["months"], grain)
    return memo[key]


def cross(data, b, scope, axis_id, grain, custom=None):
    """同一期里各家公司的读数：{期: {"n", "median", "p25", "p75", "ranked"}}。"""
    memo = _memo(data, "_company_cross", b) if custom is None else {}
    key = (scope, axis_id, grain)
    if key not in memo:
        memo[key] = layer.cross_section([axis_rows(data, b, k, scope, axis_id, grain, custom) for k in range(len(b["rows"]))])
    return memo[key]


def _periods(b, grain):
    seen, out = set(), []
    for ym in b["months"]:
        p = layer.quarter_of(ym) if grain == "quarter" else f"{ym // 100}-{ym % 100:02d}"
        if p not in seen:
            seen.add(p)
            out.append(p)
    return out


def tone_now(data, b, k, grain="quarter", scope="core", axis="tone"):
    """最近一个有读数的期：读数、较此前的变化，以及它在全部公司里排第几。"""
    if not any(x["id"] == axis for x in b.get("axes") or []):
        return None
    memo = _memo(data, "_company_tone", b)
    if (k, grain, scope, axis) not in memo:
        t = layer.tone_shift(axis_rows(data, b, k, scope, axis, grain))
        if t is not None:
            cell = cross(data, b, scope, axis, grain).get(t["period"]) or {"n": 0, "ranked": []}
            t = {**t, "rank": layer.rank_in(cell, k), "of": cell["n"], "median": cell.get("median")}
        memo[(k, grain, scope, axis)] = t
    return memo[(k, grain, scope, axis)]


def summary_row(data, b, k, grain="quarter"):
    r = b["rows"][k]
    return {"name": r["name"], "ticker": r.get("ticker"), "tier": r["tier"], "sector": r.get("sector"), "group": r.get("group"),
            "unlisted": bool(r.get("unlisted")), "notes": {"folder": r["n"][0], "core": r["n"][1], "all": r["n"][2]},
            "last": r.get("last"), "recent": b["recent"][k]["n"],
            "attention": layer.attention(b["series"][k]["count"], b["months"], "all", grain),
            "tone": tone_now(data, b, k, grain), "default": bool(r.get("default"))}


def listing(data, sort="attention", limit=20, tier=None, sector=None, grain="quarter", include_all=False):
    b = _require(data)
    if sort not in SORTS:
        raise CompanyError("sort must be one of " + ", ".join(SORTS))
    if tier and tier not in TIER_CN:
        raise CompanyError("tier must be one of " + ", ".join(TIER_CN))
    rows = []
    for k, r in enumerate(b["rows"]):
        if not include_all and not r.get("default"):
            continue
        if tier and r["tier"] != tier:
            continue
        if sector and (r.get("sector") or "").lower() != sector.lower():
            continue
        rows.append(summary_row(data, b, k, grain))

    def day(x):
        d = x["last"] or 0
        return d if d > 999999 else d * 100

    key = {"attention": lambda x: -(x["attention"]["ratio"] if x["attention"] and x["attention"]["recent"] >= MIN_ATTENTION_NOTES else -1),
           "tone": lambda x: -(abs(x["tone"]["shift"]) if x["tone"] and x["tone"]["shift"] is not None else -1),
           "recent": lambda x: -day(x), "size": lambda x: -x["notes"]["all"]}[sort]
    rows.sort(key=lambda x: (key(x), x["name"]))
    return {"view": "list", "sort": sort, "grain": grain, "total": len(rows), "roster": len(b["rows"]),
            "default": sum(1 for r in b["rows"] if r.get("default")), "as_of": b["params"].get("as_of"),
            "thresholds": {k: b["params"].get(k) for k in ("folder_notes", "mentions")}, "items": rows[:limit]}


STANDING_SHOWN = {"call": 2, "review": 1, "annual": 1, "investor_day": 1, "expert": 2, "own": 2}


def _standing(data, b, k, shown=None):
    out, used = [], collections.Counter()
    for kind, ref, stamp in b["standing"][k]:
        path = note_ref(data, ref)
        if not path or (shown is not None and used[kind] >= shown.get(kind, 1)):
            continue
        used[kind] += 1
        out.append({"kind": kind, "path": path, "date": stamp})
    return out


def _recent(data, b, k, limit):
    rec = b["recent"][k]
    items = []
    for ref, day, linked, src, in_folder in rec["items"][:limit]:
        path = note_ref(data, ref)
        if path:
            items.append({"date": day, "source": src, "path": path, "in_homepage": bool(linked), "in_folder": bool(in_folder)})
    return {"days": b["params"].get("recent_days", 30), "n": rec["n"], "not_in_homepage": rec["unlinked"], "items": items}


def _homepage(data, b, k, aspect=None, sub=None):
    h = b["homepage"][k]
    if not h:
        return None
    names = {a["id"]: a["name"] for a in b.get("aspects") or []}
    out = []
    for s in h["sections"]:
        if aspect is not None and s["aspect"] != aspect["id"]:
            continue
        if sub and not any(p in (" > ".join(s["path"]) + " > " + (s.get("sub") or "")).lower() for p in sub["sections"]):
            continue
        item = {"section": " > ".join(s["path"]), "aspect": names.get(s["aspect"]), "sub": s.get("sub"), "links": s["n"], "last": s.get("last")}
        if aspect is not None:
            item["latest"] = [{"date": day, "title": title, "path": note_ref(data, ref), "heading": anchor}
                              for ref, title, day, anchor in s["links"]]
        out.append(item)
    return {"links": h["links"], "sections": out}


def _concepts(data, b, k, limit=20):
    c = b["concepts"][k]
    names = (data.get("g") or {}).get("names") or []
    months = b["months"][c["first"]:c["first"] + len(c["counts"][0])] if c["counts"] else []
    rows = []
    for i, cid in enumerate(c["ids"]):
        arr = c["counts"][i]
        rec, prv = sum(arr[-2:]), sum(arr[-6:-2])
        rows.append({"concept": names[cid] if cid < len(names) else str(cid), "type": c["types"][i], "heat": c["heat"][i],
                     "last_12m": sum(arr[-12:]), "recent_2m": rec, "previous_4m": prv,
                     "ratio": layer.rnd((rec / 2 + .5) / (prv / 4 + .5), 2), "monthly": arr[-12:]})
    rows.sort(key=lambda x: (-x["heat"], x["concept"]))
    return {"scope": c["scope"], "months": [f"{m // 100}-{m % 100:02d}" for m in months[-12:]], "items": rows[:limit]}


def _themes(data, b, k):
    sem = (data.get("g") or {}).get("semantic") or {}
    out = []
    for kind, i, total, rec, prv in b["themes"][k]:
        pool = sem.get("subs") if kind == "s" else sem.get("roots")
        if not pool or not 0 <= i < len(pool):
            continue
        node = pool[i]
        name = node.get("display_name") or " · ".join(x for x, _ in (node.get("concept_counts") or [])[:3]) or node.get("id")
        out.append({"cluster": name, "id": node.get("id"), "notes": total, "recent_4q": rec, "previous_4q": prv})
    return out


def _peers(data, b, k, grain):
    out = []
    for j, w in b["rows"][k].get("peers") or []:
        s = summary_row(data, b, j, grain)
        out.append({"name": s["name"], "weight": w, "attention": s["attention"], "tone": s["tone"], "notes": s["notes"]})
    return out


def overview(data, k, grain="quarter", limit=3):
    b = _require(data)
    r = b["rows"][k]
    s = summary_row(data, b, k, grain)
    rising = sorted((c for c in _concepts(data, b, k, 20)["items"] if c["recent_2m"] >= 3 and c["ratio"] >= RISING_RATIO),
                    key=lambda c: -c["ratio"])[:5]
    return {"view": "overview", **s, "aliases": r.get("aliases") or [], "dirs": r.get("dirs") or [], "typed_by": r.get("typed_by"),
            "home": note_ref(data, r.get("home")), "sources": r.get("src") or {}, "mentions": r.get("mentions"), "units": r.get("units") or [],
            "recent_materials": _recent(data, b, k, limit), "standing": _standing(data, b, k, STANDING_SHOWN), "homepage": _homepage(data, b, k),
            "rising_concepts": [{"concept": c["concept"], "ratio": c["ratio"], "recent_2m": c["recent_2m"]} for c in rising],
            "peers": [p["name"] for p in _peers(data, b, k, grain)], "news_latest": (b["series"][k].get("news_latest") or [])[:2],
            "grain": grain, "as_of": b["params"].get("as_of")}


def _note(data, i):
    sem = _sem(data)
    return {"path": sem["paths"][i], "title": (sem.get("titles") or [])[i] if i < len(sem.get("titles") or []) else sem["paths"][i].rsplit("/", 1)[-1]}


def _axis_id(b, axis, custom=None):
    ids = [a["id"] for a in b.get("axes") or []] + ([custom["axes"][0]["id"]] if custom is not None else [])
    target = axis or ("custom" if custom is not None else (ids[0] if ids else None))
    if target is None:
        raise CompanyError("axis_unavailable: 本代结构没有语义维度")
    if target not in ids:
        raise CompanyError("axis must be one of " + ", ".join(ids))
    return target


def _scope(b, scope, custom=None):
    if scope not in SCOPES:
        raise CompanyError("scope must be one of " + ", ".join(SCOPES))
    if not scope_available(b, scope, custom):
        raise CompanyError("passage_unavailable: 这一代结构还没有“别处提到它的句子”的读数，scope 先用 core 或 folder")
    return scope


def _axis_meta(b, axis_id, custom=None):
    if custom is not None and axis_id == custom["axes"][0]["id"]:
        return custom["axes"][0]
    return next(a for a in b["axes"] if a["id"] == axis_id)


def _snippets(row, path, vault, limit=SENTENCES):
    """提及窗口的原文：从笔记里重新取出提到这家公司的句子（与算读数时取的是同一批）。取不到就不给。"""
    if not vault:
        return []
    try:
        import company_windows
        names = [row["name"], *(row.get("aliases") or [])] + ([row["ticker"]] if row.get("ticker") else [])
        rx = layer._alias_regex(names)
        with open(f"{str(vault).rstrip('/')}/{path}", encoding="utf-8", errors="ignore") as f:
            found, _ = company_windows.windows(f.read(), rx, lower_ok=company_windows.lowercase_spellings(names))
        return [w.replace("\\$", "$") for w in found[:limit]]          # 笔记里为了不触发公式而转义的美元符号，给人看时还原
    except Exception:
        return []


def window_counts(data, b, k):
    """一家公司每篇“顺带提到”的笔记里找到了几处提及：{语义层下标: 处数}。"""
    P = passage(b)
    if P is None:
        return {}
    memo = _memo(data, "_company_window_counts", P)
    if k not in memo:
        row = P["rows"][k]
        memo[k] = dict(zip(layer.decode_indices(row["i"]), row["w"]))
    return memo[k]


def evidence(data, b, k, scope, axis_id, grain, period, custom=None, top=EVIDENCE, vault=None):
    """某一期的读数是哪些材料撑起来的：读数最高与最低的各几条，两份名单不重复。
    整篇笔记给路径；提及窗口另给这篇笔记里提到公司的句子，和一共找到几处提及。"""
    meta = _axis_meta(b, axis_id, custom)
    rows = layer.period_notes(units(data, b, k, scope, axis_id, custom), note_months(data), b["months"], grain, period)
    counts = window_counts(data, b, k)

    def pick(xs):
        out = []
        for i, v, w in xs:
            item = {**_note(data, i), "value": layer.rnd(v, 2), "unit": "window" if w else "note"}
            if w:
                item["mentions"] = counts.get(i)
                item["sentences"] = _snippets(b["rows"][k], item["path"], vault)
            out.append(item)
        return out
    return {"period": period, "axis": axis_id, "pos_label": meta["pos_label"], "neg_label": meta["neg_label"], "n": len(rows),
            "windows": sum(1 for x in rows if x[2]), "highest": pick(rows[:top]), "lowest": pick(rows[top:][::-1][:top])}


def level_of(rows, ref):
    """一家公司各期读数的长期水平，对照同期全部公司的中位数。rows 来自 axis_rows，ref 来自 cross。"""
    cells = [(r["value"], ref[r["period"]]["median"]) for r in rows
             if r["value"] is not None and r["period"] in ref and ref[r["period"]]["median"] is not None]
    return layer.level(cells)


def drift(data, b, k, scope, grain, vectors, min_n=None):
    """内容漂移等向量信号：这家公司的材料每期讨论的内容离上一期有多远。vectors 是 lookup(paths) -> (命中下标, 单位向量矩阵)。
    用整篇笔记的向量；scope 为 mention / all 时按这家公司的全部材料算。"""
    import semantic_axes
    min_n = semantic_axes.MIN_DRIFT_N if min_n is None else min_n
    sem, ym, window = _sem(data), note_months(data), set(b["months"])
    by = collections.OrderedDict((p, []) for p in _periods(b, grain))
    for i in members(data, b, k, scope if scope in ("folder", "core") else "all"):
        if ym[i] in window:
            by[layer.quarter_of(ym[i]) if grain == "quarter" else f"{ym[i] // 100}-{ym[i] % 100:02d}"].append(sem["paths"][i])
    titles = dict(zip(sem["paths"], sem.get("titles") or []))
    return {r["period"]: {x: r[x] for x in ("n", "drift", "noise_p95", "ratio", "significant", "dispersion", "novel_share", "movers")}
            for r in semantic_axes.drift_series([(p, v) for p, v in by.items() if v], vectors, titles, min_n=min_n)}


def _count_scope(scope):
    return {"folder": "folder", "core": "core", "mention": "all", "all": "all"}[scope]


def trend(data, k, scope="core", grain="quarter", since=None, custom=None, vectors=None, axis=None, period=None, vault=None, top=EVIDENCE):
    b = _require(data)
    scope = _scope(b, scope, custom)
    s, months = b["series"][k], b["months"]
    periods = _periods(b, grain)
    counts = dict(layer.aggregate(s["count"], months, grain, keys=PATH_SCOPES))
    sent = dict(layer.aggregate(s["sent"], months, grain, keys=("pos", "neu", "neg")))
    news = dict(layer.aggregate(s["news"], months, grain, keys=("pos", "neu", "neg")))
    totals = collections.Counter()
    for i, ym in enumerate(months):
        totals[layer.quarter_of(ym) if grain == "quarter" else f"{ym // 100}-{ym % 100:02d}"] += b["totals"][i]
    metas = [dict(a) for a in b.get("axes") or []]
    if custom is not None:
        m = custom["axes"][0]
        metas.append({"id": m["id"], "name": m["name"], "pos_label": m["pos_label"], "neg_label": m["neg_label"], "custom": True,
                      "pole_cosine": m.get("pole_cosine"), "covered": m.get("covered")})
    axes = {a["id"]: {r["period"]: r for r in axis_rows(data, b, k, scope, a["id"], grain, custom)} for a in metas}
    refs = {a["id"]: cross(data, b, scope, a["id"], grain, custom) for a in metas}
    moves = drift(data, b, k, scope, grain, vectors) if vectors is not None else None

    def count(p):
        c = counts.get(p, {})
        return c.get("all", 0) - c.get("core", 0) if scope == "mention" else c.get(_count_scope(scope), 0)
    first = next((p for p in periods if count(p)), None)
    rows = []
    for p in periods:
        if first is None or p < first or (since and p < str(since)):
            continue
        n = count(p)
        cells = {}
        for aid, v in axes.items():
            if p not in v:
                continue
            cell = {x: v[p][x] for x in ("n", "value", "lo", "hi", "z_history")}
            ref = refs[aid].get(p)
            if ref is not None:
                cell.update(companies=ref["n"], median=ref["median"], p25=ref["p25"], p75=ref["p75"], rank=layer.rank_in(ref, k))
            cells[aid] = cell
        row = {"period": p, "n": n, "share_pct": layer.rnd(100 * n / totals[p], 2) if totals[p] else None,
               "all_mentions": counts.get(p, {}).get("all", 0), "axes": cells, "tags": sent.get(p), "news": news.get(p)}
        if moves is not None:
            row["vector"] = moves.get(p)
        rows.append(row)
    pos = sum((x["tags"] or {}).get("pos", 0) for x in rows)
    neg = sum((x["tags"] or {}).get("neg", 0) for x in rows)
    r = b["rows"][k]
    total = r["n"][2] - r["n"][1] if scope == "mention" else r["n"][PATH_SCOPES.index(_count_scope(scope))]
    undated = s["undated"][2] - s["undated"][1] if scope == "mention" else s["undated"][PATH_SCOPES.index(_count_scope(scope))]
    scored = units(data, b, k, scope, metas[0]["id"], None) if metas else []
    for a in metas:
        a["level"] = level_of(axis_rows(data, b, k, scope, a["id"], grain, custom), refs[a["id"]])
    out = {"view": "trend", "name": r["name"], "scope": scope, "grain": grain, "notes_in_scope": total, "undated": undated,
           "with_vectors": len(scored), "windows": sum(1 for x in scored if x[2]), "passage": passage(b) is not None,
           "passage_pending": ((b.get("passage") or {}).get("stats") or {}).get("pending", 0),
           "attention": layer.attention(s["count"], months, "all", grain), "axes": metas, "periods": rows,
           "tags_total": {"pos": pos, "neg": neg, "positive_share": layer.rnd(pos / (pos + neg), 2) if pos + neg else None},
           "enough": total >= MIN_TREND_NOTES, "window_months": len(months), "vector_signals": moves is not None}
    if period:
        target = _axis_id(b, axis, custom)
        if str(period) not in periods:
            raise CompanyError(f"period must be one of {periods[0]} … {periods[-1]}（写法随 window）")
        out["evidence"] = evidence(data, b, k, scope, target, grain, str(period), custom, top=top, vault=vault)
    return out


def _latest_period(ref, periods, minimum=MIN_CROSS_COMPANIES):
    """最近一个有足够多家公司有读数的期。"""
    for p in reversed(periods):
        if p in ref and ref[p]["n"] >= minimum:
            return p
    return None


def rank(data, axis=None, grain="quarter", scope="core", period=None, limit=10, custom=None, tier=None, sector=None):
    """同一期里各家公司在一条维度上的读数排行：最高的几家与最低的几家。"""
    b = _require(data)
    scope = _scope(b, scope, custom)
    axis_id = _axis_id(b, axis, custom)
    meta = _axis_meta(b, axis_id, custom)
    ref, periods = cross(data, b, scope, axis_id, grain, custom), _periods(b, grain)
    target = str(period) if period else (_latest_period(ref, periods, 2 * limit) or _latest_period(ref, periods))
    if target is None or target not in periods:
        raise CompanyError(f"period must be one of {periods[0]} … {periods[-1]}（写法随 window）")
    cell = ref.get(target) or {"n": 0, "median": None, "p25": None, "p75": None, "ranked": []}
    at = periods.index(target)
    before = periods[at - 1] if at else None

    def item(j, k, v):
        r = b["rows"][k]
        rows = {x["period"]: x for x in axis_rows(data, b, k, scope, axis_id, grain, custom)}
        prev = rows.get(before, {}).get("value") if before else None
        return {"rank": j + 1, "name": r["name"], "tier": r["tier"], "sector": r.get("sector"), "value": v, "n": rows[target]["n"],
                "z_history": rows[target]["z_history"], "previous": prev, "change": layer.rnd(v - prev, 3) if prev is not None else None}
    ranked = [(j, k, v) for j, (k, v) in enumerate(cell["ranked"])
              if (not tier or b["rows"][k]["tier"] == tier) and (not sector or (b["rows"][k].get("sector") or "").lower() == sector.lower())]
    top = [item(*x) for x in ranked[:limit]]
    bottom = [item(*x) for x in ranked[limit:][::-1][:limit]]          # 两份名单不重复；名次是在全部有读数的公司里的名次
    return {"view": "rank", "axis": axis_id, "axis_name": meta["name"], "pos_label": meta["pos_label"], "neg_label": meta["neg_label"], "scope": scope, "grain": grain,
            "period": target, "previous_period": before, "companies": cell["n"], "listed": len(ranked), "median": cell["median"], "p25": cell["p25"], "p75": cell["p75"],
            "highest": top, "lowest": bottom, "periods": [p for p in periods if p in ref and ref[p]["n"] >= MIN_CROSS_COMPANIES]}


def compare(data, k, names, axis=None, grain="quarter", scope="core", since=None, custom=None):
    """把几家公司在同一条维度上的读数并排：每期各家的读数，以及全部公司的中位数。"""
    b = _require(data)
    scope = _scope(b, scope, custom)
    axis_id = _axis_id(b, axis, custom)
    meta = _axis_meta(b, axis_id, custom)
    picked, missing = [k], []
    for name in names or []:
        j, cand = resolve(data, name)
        if j is None:
            missing.append(name)
        elif j not in picked:
            picked.append(j)
    if len(picked) == 1:
        picked += [j for j, _ in (b["rows"][k].get("peers") or [])[:3]]
    picked = picked[:6]
    ref = cross(data, b, scope, axis_id, grain, custom)
    series = {j: {r["period"]: r for r in axis_rows(data, b, j, scope, axis_id, grain, custom)} for j in picked}
    rows = []
    for p in _periods(b, grain):
        if since and p < str(since):
            continue
        cells = [series[j].get(p) for j in picked]
        if not any(c and c["value"] is not None for c in cells):
            continue
        cell = ref.get(p) or {}
        rows.append({"period": p, "median": cell.get("median"), "companies": cell.get("n", 0),
                     "values": [None if not c or c["value"] is None else {"value": c["value"], "n": c["n"], "rank": layer.rank_in(ref[p], j)} for j, c in zip(picked, cells)]})
    middle = {p: cell["median"] for p, cell in ref.items()}
    base = layer.relative(axis_rows(data, b, k, scope, axis_id, grain, custom), middle)
    pairs = []
    for j in picked[1:]:
        r, n = layer.correlate(base, layer.relative(axis_rows(data, b, j, scope, axis_id, grain, custom), middle), MIN_CORRELATION_PERIODS)
        pairs.append({"name": b["rows"][j]["name"], "r": r, "periods": n})
    levels = [{"name": b["rows"][j]["name"], "level": level_of(axis_rows(data, b, j, scope, axis_id, grain, custom), ref)} for j in picked]
    return {"view": "compare", "name": b["rows"][k]["name"], "names": [b["rows"][j]["name"] for j in picked], "not_found": missing, "axis": axis_id,
            "pos_label": meta["pos_label"], "neg_label": meta["neg_label"], "scope": scope, "grain": grain, "periods": rows, "correlation": pairs,
            "levels": levels}


def concept_series(data, b, axis_id, grain, custom=None):
    """各概念在一条维度上的读数序列：提到这个概念的笔记，整篇的读数。只算统计窗口里读数够多、又不是到处都出现的概念。"""
    memo = _memo(data, "_company_concepts", b) if custom is None else {}
    key = (axis_id, grain)
    if key not in memo:
        sem, names = _sem(data), (data.get("g") or {}).get("names") or []
        _, z = axis_values(data, axis_id, custom)
        ym, window = note_months(data), set(b["months"])
        mm = _memo(data, "_company_concept_members", sem)
        if "members" not in mm:
            mm["members"] = layer.concept_members(sem, len(names))
        out = {}
        for c, notes in enumerate(mm["members"]):
            if len(notes) >= HUB_NOTES:
                continue
            if sum(1 for i in notes if z[i] is not None and ym[i] in window) < MIN_CONCEPT_NOTES:
                continue
            out[c] = layer.axis_series(layer.axis_sparse([(i, z[i], 0) for i in notes], ym, b["months"]), b["months"], grain)
        memo[key] = out
    return memo[key]


def concept_medians(data, b, axis_id, grain, custom=None):
    """各概念的读数在每一期的中位数。"""
    memo = _memo(data, "_company_concept_medians", b) if custom is None else {}
    key = (axis_id, grain)
    if key not in memo:
        memo[key] = layer.medians(concept_series(data, b, axis_id, grain, custom).values())
    return memo[key]


def correlates(data, k, axis=None, grain="month", scope="core", limit=8, custom=None):
    """这家公司在一条维度上的读数，和哪些公司、哪些概念的读数同涨同跌。只按月算。
    先扣掉大家共同的起伏：公司的读数减去当月全部公司的中位数，概念的读数减去当月全部概念的中位数，再算相关。"""
    b = _require(data)
    if grain != "month":
        raise CompanyError("correlates 只按月算：按季的期数太少，相关系数不可信。window 留空或写 month")
    scope = _scope(b, scope, custom)
    axis_id = _axis_id(b, axis, custom)
    meta = _axis_meta(b, axis_id, custom)
    middle = {p: cell["median"] for p, cell in cross(data, b, scope, axis_id, grain, custom).items()}
    base = layer.relative(axis_rows(data, b, k, scope, axis_id, grain, custom), middle)
    valid = sum(1 for r in base if r["value"] is not None)
    needed = layer.shared_periods(valid, MIN_SHARED_MONTHS)
    companies, concepts = [], []
    if valid >= MIN_SHARED_MONTHS:
        for j in range(len(b["rows"])):
            if j == k:
                continue
            r, n = layer.correlate(base, layer.relative(axis_rows(data, b, j, scope, axis_id, grain, custom), middle), needed)
            if r is not None:
                companies.append({"name": b["rows"][j]["name"], "r": r, "periods": n})
        names = (data.get("g") or {}).get("names") or []
        own = {b["rows"][k].get("concept")}
        every = concept_series(data, b, axis_id, grain, custom)
        usual = concept_medians(data, b, axis_id, grain, custom)
        for c, rows in every.items():
            if c in own:
                continue
            r, n = layer.correlate(base, layer.relative(rows, usual), needed)
            if r is not None:
                concepts.append({"concept": names[c], "r": r, "periods": n})
    return {"view": "correlates", "name": b["rows"][k]["name"], "axis": axis_id, "pos_label": meta["pos_label"], "neg_label": meta["neg_label"], "scope": scope, "grain": grain,
            "own_periods": valid, "min_periods": MIN_SHARED_MONTHS, "shared_periods": needed,
            "companies": _both_ends(companies, "name", limit), "concepts": _both_ends(concepts, "concept", limit)}


def _both_ends(found, key, limit):
    """相关最高与最低的各几个。每一行另给：候选里预计有几个会碰巧相关到这个程度，以及名单排到这一行时大致可不可信。"""
    counts = [x["periods"] for x in found]

    def judged(xs):
        out = []
        for j, x in enumerate(xs):
            expected = layer.by_chance(x["r"], counts)
            out.append({**x, "by_chance": expected, "standing": layer.standing(j + 1, expected)})
        return out
    up = sorted((x for x in found if x["r"] > 0), key=lambda x: (-x["r"], x[key]))
    down = sorted((x for x in found if x["r"] < 0), key=lambda x: (x["r"], x[key]))
    return {"compared": len(found), "together": judged(up[:limit]), "opposite": judged(down[:max(3, limit // 2)])}


def nearby(data, k, limit=10):
    """语义上和这家公司的材料最接近、却没有提到它的笔记：数一数有几篇以它为主题的笔记，把这篇列在自己最相近的笔记里。"""
    b = _require(data)
    sem = _sem(data)
    ym = note_months(data)
    core = members(data, b, k, "core")
    rows = layer.nearby_votes(core, members(data, b, k, "all"), sem.get("knn") or [], ym, NEARBY_MIN_VOTES)
    return {"view": "nearby", "name": b["rows"][k]["name"], "core_with_vectors": len(core), "candidates": len(rows),
            "items": [{**_note(data, j), "votes": v, "month": ym[j] or None, "closest_to": _note(data, f)["title"]} for j, v, f in rows[:limit]]}


def aspect_view(data, b, k, text, question=None):
    """按侧面取材的简版：主页上这个侧面已挂的链接，和可以直接拿去搜的问句。阅读清单由服务进程现算（server/company_reading.py），
    服务里没有开阅读清单、或不经服务调用（命令行）时用这个简版。"""
    name = b["rows"][k]["name"]
    a, sub = aspect_of(b, text, k) if text else (None, None)
    if text and a is None:
        return {"view": "aspect_unknown", "name": name, "query": text, "aspects": [x["name"] for x in b.get("aspects") or []]}
    out = {"view": "aspect", "name": name, "aspect": a["name"] if a else None, "aspect_id": a["id"] if a else None,
           "sub": sub["name"] if sub else None,
           "question": question,
           "questions": [q.replace("{company}", name) for q in (a["questions"] if a else [])]}
    if a is not None:
        home = _homepage(data, b, k, aspect=a, sub=sub)
        out["homepage"] = home if home and home["sections"] else None
    return out


def view(data, args, custom_axis=None, vectors=None, vault=None):
    """MCP 的入口。返回字典；文字输出用 render。
    custom_axis 与 vectors 由服务进程给：按锚句现算的自定义轴、笔记向量的查找函数；vault 是库的位置，用来取提及窗口的原文。"""
    b = _require(data)
    name = (args.get("name") or "").strip()
    grain = args.get("window") or "quarter"
    if grain not in ("quarter", "month"):
        raise CompanyError("window must be quarter or month")
    which = args.get("view")
    if which is not None and which not in VIEWS:
        raise CompanyError("view must be one of " + ", ".join(VIEWS))
    limit = args.get("limit", 10 if which == "rank" else 5 if name else 20)
    if type(limit) is bool or not isinstance(limit, int) or not 1 <= limit <= MAX_LIMIT:
        raise CompanyError(f"limit must be an integer 1..{MAX_LIMIT}")
    top = min(limit, MAX_EVIDENCE) if "limit" in args else EVIDENCE
    others = args.get("with")
    if others is not None and (not isinstance(others, list) or not all(isinstance(x, str) for x in others)):
        raise CompanyError("with must be a list of company names")
    scope = args.get("scope") or "core"
    if which == "rank":
        return rank(data, axis=args.get("axis"), grain=grain, scope=scope, period=args.get("period"), limit=limit, custom=custom_axis,
                    tier=args.get("tier"), sector=args.get("sector"))
    if not name:
        return listing(data, sort=args.get("sort") or "attention", limit=limit, tier=args.get("tier"), sector=args.get("sector"),
                       grain=grain, include_all=bool(args.get("all")))
    if which is None and others:
        which = "compare"
    if which is None and (custom_axis is not None or args.get("period") or args.get("axis")):
        which = "trend"
    k, cand = resolve(data, name)
    if k is None:
        return not_found(data, b, name, cand)
    r = b["rows"][k]
    if which == "homepage":
        a, sub = aspect_of(b, args.get("aspect"), k) if args.get("aspect") else (None, None)
        if args.get("aspect") and a is None:
            return {"view": "aspect_unknown", "name": r["name"], "query": args["aspect"], "aspects": [x["name"] for x in b.get("aspects") or []]}
        return {"view": "homepage", "name": r["name"], "home": note_ref(data, r.get("home")), "aspect": a["name"] if a else None,
                "homepage": _homepage(data, b, k, aspect=a, sub=sub)}
    if which is None and (args.get("aspect") or args.get("question")):
        return aspect_view(data, b, k, args.get("aspect"), args.get("question"))
    which = which or "overview"
    if which == "coverage":
        return {"view": "coverage_unavailable", "name": r["name"]}
    if which == "overview":
        return overview(data, k, grain, min(limit, 3))
    if which == "trend":
        return trend(data, k, scope=scope, grain=grain, since=args.get("since"), custom=custom_axis,
                     vectors=vectors if args.get("vector_signals", True) else None, axis=args.get("axis"), period=args.get("period"), vault=vault, top=top)
    if which == "compare":
        return compare(data, k, others, axis=args.get("axis"), grain=grain, scope=scope, since=args.get("since"), custom=custom_axis)
    if which == "correlates":
        return correlates(data, k, axis=args.get("axis"), grain=args.get("window") or "month", scope=scope, limit=max(limit, 5), custom=custom_axis)
    if which == "new":
        return {"view": "new", "name": r["name"], **_recent(data, b, k, limit), "as_of": b["params"].get("as_of")}
    if which == "concepts":
        return {"view": "concepts", "name": r["name"], **_concepts(data, b, k, max(limit, 10)), "themes": _themes(data, b, k)}
    if which == "nearby":
        return nearby(data, k, limit=max(limit, 10))
    return {"view": "peers", "name": r["name"], "grain": grain, "items": _peers(data, b, k, grain)}


def not_found(data, b, name, cand):
    if cand:
        return {"view": "ambiguous", "query": name,
                "candidates": [{"name": b["rows"][i]["name"], "tier": b["rows"][i]["tier"], "notes": b["rows"][i]["n"][2]} for i in cand]}
    mentions, concept = 0, None
    try:
        import brief
        c = brief.resolve(name, data)
        if isinstance(c, str):
            concept, mentions = c, len(data["notes_of"][c])
    except Exception:
        pass
    return {"view": "not_found", "query": name, "concept": concept, "mentions": mentions}


# ---------- 文字输出 ----------
def _sig(v, digits=2):
    """带正负号的读数；先按页面的进位规则取整，两边显示的数字才一样。"""
    return "—" if v is None else f"{layer.rnd(v, digits):+.{digits}f}"


def _att(a):
    return "—" if not a else f"{a['ratio']}×"


def _tone(t):
    if not t:
        return "材料少"
    rank = f"，第 {t['rank']}/{t['of']}" if t.get("rank") else ""
    return _sig(t["value"]) + ("" if t.get("shift") is None and not rank else "（" + ("" if t.get("shift") is None else f"较此前 {_sig(t['shift'])}") + rank.lstrip("，" if t.get("shift") is None else "") + "）")


def _unit(grain):
    return "季" if grain == "quarter" else "月"


def _span(grain, count):
    """_span("quarter", "两") → 两季；_span("month", "两") → 两个月。"""
    return f"{count}季" if grain == "quarter" else f"{count}个月"


TONE_NOTE = "语气 = 最近{one}以它为主题的笔记，正文向量在乐观↔悲观方向上的平均位置（已扣来源基准，单位是全库标准差），括号里是它减去此前最多{four}的平均，以及它在当{u}有读数的公司里排第几（1 = 最乐观）；当{u}少于 5 篇写“材料少”。"


def render(r):
    v = r.get("view")
    if v == "list":
        u = _unit(r["grain"])
        L = [f"公司清单 · 默认清单 {r['default']} 家（名册共 {r['roster']} 家）· 本次列 {len(r['items'])} / {r['total']} 家 · 排序 {r['sort']}",
             "公司 | 层级 | 目录内/以它为主题/全部提及 | 最近材料 | 近30天 | 关注度 | 语气"]
        for x in r["items"]:
            n = x["notes"]
            L.append(f"{x['name']} | {TIER_CN.get(x['tier'], x['tier'])} | {n['folder']}/{n['core']}/{n['all']} | {fmt_day(x['last'])} | {x['recent']} | {_att(x['attention'])} | {_tone(x['tone'])}")
        g = r["grain"]
        L.append(f"关注度 = 最近{_span(g, '两')}的{u}均篇数 ÷ 之前{_span(g, '四')}的{u}均篇数（按全部提及）。" + TONE_NOTE.format(u=u, one=_span(g, "一"), four=_span(g, "四")) + "读数只说明材料的措辞往哪边移动。")
        L.append("下一步：company(name=…) 看一家；view=\"rank\" 看某一期各家公司在一条维度上的排行；sort 可选 attention / tone / recent / size；tier 可选 focus / watch / other / none；清单外的公司也能按名字查。")
        return "\n".join(L)
    if v == "ambiguous":
        return "「" + r["query"] + "」对应多家公司：" + "；".join(f"{c['name']}（{TIER_CN.get(c['tier'], c['tier'])}，{c['notes']} 篇）" for c in r["candidates"]) + "。请用完整名字再查。"
    if v == "not_found":
        if r.get("concept"):
            return (f"「{r['query']}」不在公司名册里。库里有 {r['mentions']} 篇笔记提到概念「{r['concept']}」。\n"
                    f"下一步：brief(concept=\"{r['concept']}\") 看概况；search(query=…, company=\"{r['concept']}\") 只在提到它的笔记里搜；"
                    "要让它进入名册，在 MetaLayer/config/companies.yaml 的 include 里加上这个名字。")
        return f"名册和概念里都没有「{r['query']}」。先试别名或代码，再用 search 并行 Grep 查找。"
    if v == "aspect_unknown":
        return f"{r['name']} · 没有叫「{r['query']}」的侧面。可用的侧面：" + "、".join(r["aspects"]) + "；也可以写主页里的小节名。"
    if v == "aspect":
        return _render_aspect(r)
    if v == "coverage_unavailable":
        return f"{r['name']} · 各侧面各季度的材料量由服务进程现算，这里没有。经 MCP 调用 company(name=\"{r['name']}\", view=\"coverage\")。"
    if v == "overview":
        return _render_overview(r)
    if v == "trend":
        return _render_trend(r)
    if v == "new":
        L = [f"{r['name']} · 近 {r['days']} 天的新材料 {r['n']} 条，其中主页未收录 {r['not_in_homepage']} 条（截至 {fmt_day(r.get('as_of'))}）"]
        L += _recent_lines(r["items"])
        if r["n"] > len(r["items"]):
            L.append(f"只列了最近 {len(r['items'])} 条；limit 最大 12。")
        L.append("下一步：read_file 读原文；要整理进主页时，独立笔记的写法是 #### [[笔记名]]。")
        return "\n".join(L)
    if v == "concepts":
        return _render_concepts(r)
    if v == "peers":
        u = _unit(r["grain"])
        L = [f"{r['name']} · 最常一起被讨论的公司（按共同出现的强度）", "公司 | 共同出现强度 | 全部提及 | 关注度 | 语气"]
        for p in r["items"]:
            L.append(f"{p['name']} | {p['weight']} | {p['notes']['all']} | {_att(p['attention'])} | {_tone(p['tone'])}")
        L.append(f"关注度与语气按{u}计，各家只和自己的过去比，不能跨公司比较绝对高低。共同出现不等于业务关系，回正文核对。")
        L.append("下一步：company(name=<同业>) 看其中一家；search(query=…, company=<其中一家>) 找两家同时出现的材料。")
        return "\n".join(L)
    if v == "homepage":
        return _render_homepage(r)
    if v == "nearby":
        return _render_nearby(r)
    if v == "rank":
        return _render_rank(r)
    if v == "compare":
        return _render_compare(r)
    if v == "correlates":
        return _render_correlates(r)
    return str(r)


def _recent_lines(items):
    L = []
    for i, x in enumerate(items, 1):
        flag = "主页已收录" if x["in_homepage"] else "主页未收录"
        L.append(f"[{i}] {fmt_day(x['date'])} · {SRC_CN.get(x['source'], x['source'])} · {'目录内' if x['in_folder'] else '别处'} · {flag}\n    {x['path']}")
    return L


def _render_overview(r):
    n = r["notes"]
    head = r["name"]
    extra = list((r.get("aliases") or [])[:3])
    if r.get("ticker") and r["ticker"] not in extra:
        extra.append(r["ticker"])
    if extra:
        head += "（" + " · ".join(extra) + "）"
    head += " · " + TIER_CN.get(r["tier"], r["tier"]) + (" · 未上市" if r.get("unlisted") else "")
    if r.get("sector"):
        head += " · " + r["sector"]
    L = [head]
    if r.get("dirs"):
        L.append("目录  " + r["dirs"][0] + (f"（另有 {len(r['dirs']) - 1} 个同名目录）" if len(r["dirs"]) > 1 else ""))
    L.append(f"材料  目录内 {n['folder']} · 以它为主题 {n['core']} · 全部提及 {n['all']}（三层逐层包含）· 最近 {fmt_day(r.get('last'))}")
    if n["core"] < 3:
        L.append("提示  以它为主题的笔记不足 3 篇，材料主要是别处提到它的段落")
    if r.get("sources"):
        L.append("来源（以它为主题的笔记）  " + " · ".join(f"{SRC_CN.get(k, k)} {v}" for k, v in r["sources"].items()))
    rm = r["recent_materials"]
    L.append(f"近 {rm['days']} 天  新材料 {rm['n']} 条，主页未收录 {rm['not_in_homepage']} 条" + ("；最近几条：" if rm["items"] else ""))
    L += _recent_lines(rm["items"])
    if r.get("standing"):
        L.append("常备材料")
        for x in r["standing"]:
            L.append(f"  {KIND_CN.get(x['kind'], x['kind'])} · {fmt_day(x['date'])}\n    {x['path']}")
    home = r.get("homepage")
    if home and home["links"]:
        by = collections.OrderedDict()
        for s in home["sections"]:
            key = s["aspect"] or s["section"]
            by[key] = by.get(key, 0) + s["links"]
        L.append(f"主页  {r.get('home')}\n    手工挂了 {home['links']} 条链接：" + " · ".join(f"{k} {v}" for k, v in by.items()))
    u = _unit(r["grain"])
    t = r.get("tone")
    g = r["grain"]
    tone = "材料少，不给读数" if not t else f"{t['period']} 读数 {_sig(t['value'])}（{t['n']} 篇）" + ("" if t.get("shift") is None else f"，较此前{_span(g, '四')}平均 {_sig(t['shift'])}")
    L.append(f"走势  关注度 {_att(r.get('attention'))}（最近{_span(g, '两')}比之前{_span(g, '四')}，按全部提及）；语气（由笔记向量算出）{tone}")
    if r.get("rising_concepts"):
        L.append("升温的概念  " + " · ".join(f"{c['concept']} {c['ratio']}×（近两月 {c['recent_2m']} 篇）" for c in r["rising_concepts"]))
    if r.get("peers"):
        L.append("常一起被讨论  " + " · ".join(r["peers"]))
    if r.get("news_latest"):
        L.append("日报新闻分组（定时任务的判断）  " + "；".join(f"{fmt_day(d)} {SENT_CN.get(g, g)}：{t[:50]}" for d, g, t in r["news_latest"]))
    L.append(f"下一步：先读常备材料；aspect=\"需求\" 这类写法看某个侧面先读什么，question=<完整问句> 在它的材料里问一句，view=\"coverage\" 看各侧面各季度的材料量；view=\"trend\" 看分{u}的语义维度走势，\"concepts\" 看概念热度，\"homepage\" 看主页各小节，\"new\" 看全部新材料，\"nearby\" 看语义相近却没提到它的笔记；"
             f"具体问题用 search(query=<完整问句>, company=\"{r['name']}\")。")
    return "\n".join(L)


def _render_aspect(r):
    head = f"{r['name']} · " + (r["aspect"] or "自由问句") + (f" › {r['sub']}" if r.get("sub") else "")
    L = [head]
    home = r.get("homepage")
    if home:
        for s in home["sections"]:
            L.append(f"主页 {s['section']}：已挂 {s['links']} 条，最近 {fmt_day(s.get('last'))}")
            for x in s.get("latest") or []:
                L.append(f"  {fmt_day(x['date'])} · {x['title']}" + (f"\n    {x['path']}" if x.get("path") else ""))
    elif r.get("aspect"):
        L.append("主页上这个侧面没有挂链接。")
    if r.get("question"):
        L.append(f"下一步：search(query=\"{r['question']}\", company=\"{r['name']}\")；看各时期的说法用 timeline(query=…, company=\"{r['name']}\")。")
    elif r.get("questions"):
        L.append("下一步：先读上面列出的原文；再用下面的问句在这家公司的材料里搜，每句一次，并行 Grep 公司别名：")
        for q in r["questions"][:3]:
            L.append(f"  search(query=\"{q}\", company=\"{r['name']}\")")
    return "\n".join(L)


SCOPE_HOW = {"folder": "公司目录内的笔记，用整篇的向量", "core": "以它为主题的笔记（目录内，加上别处标题写着它的），用整篇的向量",
             "mention": "别处顺带提到它的笔记，只取提到它的那几句单独取向量", "all": "以它为主题的笔记用整篇的向量，别处顺带提到的只取提到它的那几句"}


def _render_trend(r):
    u = _unit(r["grain"])
    axes = r["axes"]
    L = [f"{r['name']} · 语义维度与关注度 · 范围：{SCOPE_CN[r['scope']]}（{r['notes_in_scope']} 篇，其中有读数的 {r['with_vectors']} 篇"
         + (f"、提及窗口 {r['windows']} 篇" if r["windows"] else "") + f"，日期不详 {r['undated']} 篇不进任何一期）· 按{u} · 关注度 {_att(r.get('attention'))}"]
    if not r["enough"]:
        L.append(f"提示  这个范围内的材料少于 {MIN_TREND_NOTES} 篇，读数不稳，只看篇数。")
    if r.get("passage_pending") and r["scope"] in ("mention", "all"):
        L.append(f"提示  这一代还有 {r['passage_pending']} 篇笔记的提及句没取到向量，下一次结构构建后补齐，届时读数会有小幅变化。")
    for a in axes:
        if a.get("custom"):
            L.append(f"自定义维度「{a['name']}」：{a['pos_label']}↔{a['neg_label']}，全库 {a.get('covered')} 篇有分数，两组锚句的余弦 {a.get('pole_cosine')}（越接近 1 两组越像，这条维度越不可靠）。")
    for a in axes:
        lv = a.get("level")
        if lv:
            L.append(f"长期水平 · {a['pos_label']}↔{a['neg_label']}：它自己 {lv['periods']} 个有读数的{u}平均 {_sig(lv['own'])}，同期全部公司的中位数平均 {_sig(lv['median'])}，"
                     f"相差 {_sig(lv['gap'])}；其中 {lv['above']} 个{u}高于中位数。")
    head = "期 | 篇数 | 占全库 | 全部提及 | " + " | ".join(f"{a['pos_label']}↔{a['neg_label']}" for a in axes) + " | 手打标签 正/中/负 | 日报新闻 正/中/负"
    L += [head, "--- | " * head.count("|") + "---"]
    for p in r["periods"]:
        cells = []
        for a in axes:
            x = (p["axes"] or {}).get(a["id"])
            if not x or x["value"] is None:
                cells.append(f"样本不足（{x['n'] if x else 0}）")
            else:
                place = f"，第 {x['rank']}/{x['companies']}，中位 {_sig(x['median'])}" if x.get("rank") and x.get("median") is not None else ""
                cells.append(f"{_sig(x['value'])}（z {_sig(x['z_history'], 1)}，n={x['n']}{place}）")
        tg, nw = p.get("tags") or {}, p.get("news") or {}
        tags = f"{tg.get('pos', 0)}/{tg.get('neu', 0)}/{tg.get('neg', 0)}" if tg else "—"
        news = f"{nw.get('pos', 0)}/{nw.get('neu', 0)}/{nw.get('neg', 0)}" if nw else "—"
        share = "—" if p["share_pct"] is None else f"{p['share_pct']}%"
        L.append(f"{p['period']} | {p['n']} | {share} | {p['all_mentions']} | " + " | ".join(cells) + f" | {tags} | {news}")
    tt = r["tags_total"]
    if tt["positive_share"] is not None:
        L.append(f"手打标签累计：正面 {tt['pos']}、负面 {tt['neg']}，正面占比 {tt['positive_share']:.0%}（中性多为模板默认值，不计入）。")
    moved = [p for p in r["periods"] if (p.get("vector") or {}).get("drift") is not None]
    if moved:
        L.append(f"内容漂移（每{u}材料的向量中心离上一个有效期有多远；达到噪声线 2 倍才算明显移动）")
        L += ["期 | 漂移 | 噪声线 | 倍数 | 离散度 | 新内容占比 | 往哪里移动（代表笔记）", "--- | --- | --- | --- | --- | --- | ---"]
        for p in moved:
            v = p["vector"]
            novel = "—" if v.get("novel_share") is None else f"{v['novel_share']:.0%}"
            L.append(f"{p['period']} | {v['drift']} | {v['noise_p95']} | {v['ratio']}{'（明显）' if v.get('significant') else ''} | {v.get('dispersion')} | {novel} | " + "；".join(v.get("movers") or []))
    ev = r.get("evidence")
    if ev:
        L.append(f"{ev['period']} 的读数由 {ev['n']} 条材料算出（其中提及窗口 {ev['windows']} 条；维度：{ev['pos_label']}↔{ev['neg_label']}）")
        for label, rows in ((f"最偏{ev['pos_label']}", ev["highest"]), (f"最偏{ev['neg_label']}", ev["lowest"])):
            for x in rows:
                kind = "整篇" if x["unit"] != "window" else "提到它的句子" + (f"（这篇里共 {x['mentions']} 处）" if x.get("mentions") else "")
                L.append(f"  {label} {_sig(x['value'])} · {kind} · {x['path']}")
                for sent in x.get("sentences") or []:
                    L.append(f"      「{sent[:160]}」")
    L.append(f"读数怎么来的：{SCOPE_HOW[r['scope']]}。向量投影到这条维度的方向上（方向由两组锚句的向量定出），扣来源基准，单位是标准差；每{u}的读数是当{u}这些材料的平均。"
             f"z 是相对自身此前各期的偏离（此前至少 3 个有效期，每期不少于 5 条；历史很平时改用当期的标准误作尺子）。括号里的“第几 / 几家”是同一{u}有读数的公司里的排名（1 = 最偏{axes[0]['pos_label'] if axes else '正极'}），中位是这些公司的中位数。"
             f"统计只覆盖最近 {r['window_months']} 个月。读数量的是这段文字的措辞，不是对这家公司的利好利空判断；日报新闻分组是定时任务的判断，不是手打标签。回读原文再下结论。")
    nxt = f"下一步：period=\"{r['periods'][-1]['period']}\" 看某一期的读数由哪些材料撑起来（axis 选维度，limit 定列几条）；custom_axis 给两组锚句现算一条维度；" if r["periods"] else "下一步："
    L.append(nxt + f"view=\"compare\" 与别的公司并排，\"correlates\" 看和谁同涨同跌，\"rank\" 看全部公司的排行；scope 可换 folder / core / mention / all，window 可换 month。")
    return "\n".join(L)


def _render_rank(r):
    u = _unit(r["grain"])
    L = [f"公司排行 · {r['pos_label']}↔{r['neg_label']} · {r['period']} · 范围：{SCOPE_CN[r['scope']]} · 当{u}有读数的公司 {r['companies']} 家"
         + (f"（本次筛选后 {r['listed']} 家）" if r["listed"] != r["companies"] else "")
         + (f" · 中位数 {_sig(r['median'])}，中间一半在 {_sig(r['p25'])} ~ {_sig(r['p75'])}" if r["median"] is not None else "")]
    for title, rows in ((f"最偏{r['pos_label']}", r["highest"]), (f"最偏{r['neg_label']}", r["lowest"])):
        L += [title, f"名次 | 公司 | 层级 | 读数 | 当{u}篇数 | 相对自身历史 z | 上一{u} | 变化", "--- | --- | --- | --- | --- | --- | --- | ---"]
        for x in rows:
            L.append(f"{x['rank']} | {x['name']} | {TIER_CN.get(x['tier'], x['tier'])} | {_sig(x['value'])} | {x['n']} | {_sig(x['z_history'], 1)} | {_sig(x['previous'])} | {_sig(x['change'])}")
    L.append(f"读数 = 当{u}这家公司的材料在这条维度上的平均位置，由向量算出，已扣来源基准，单位是标准差；当{u}不少于 5 篇才有读数。读数量的是措辞，行业不同的公司措辞习惯也不同，排行只作线索，回读原文再下结论。")
    L.append(f"下一步：company(name=<公司>, view=\"trend\", period=\"{r['period']}\") 看这家公司这一{u}的读数由哪些材料撑起来；period 可换别的期，axis 可换 tone / supply_demand / certainty，tier、sector 可筛选。")
    return "\n".join(L)


def _render_compare(r):
    u = _unit(r["grain"])
    L = [f"{r['name']} 与 {'、'.join(r['names'][1:])} · {r['pos_label']}↔{r['neg_label']} · 范围：{SCOPE_CN[r['scope']]} · 按{u}"]
    if r["not_found"]:
        L.append("名册里没有：" + "、".join(r["not_found"]))
    head = "期 | " + " | ".join(r["names"]) + " | 全部公司中位数"
    L += [head, "--- | " * head.count("|") + "---"]
    for p in r["periods"]:
        cells = ["样本不足" if v is None else f"{_sig(v['value'])}（n={v['n']}，第 {v['rank']}/{p['companies']}）" for v in p["values"]]
        L.append(f"{p['period']} | " + " | ".join(cells) + f" | {_sig(p['median'])}")
    if r["correlation"]:
        L.append(f"与 {r['name']} 的相关（各自先减去当期全部公司的中位数；共同有读数的期不少于 {MIN_CORRELATION_PERIODS} 个才算）：" + "；".join(f"{x['name']} {'—' if x['r'] is None else format(x['r'], '+.2f')}（{x['periods']} 期）" for x in r["correlation"]))
    known = [x for x in r.get("levels") or [] if x["level"]]
    if known:
        L.append("长期水平（各期读数的平均，括号里是减去同期全部公司中位数之后）：" + "；".join(f"{x['name']} {_sig(x['level']['own'])}（{_sig(x['level']['gap'])}，{x['level']['periods']} 期）" for x in known))
    L.append(f"各家的读数都已扣来源基准，单位相同，可以并排看；行业不同的公司措辞习惯不同，差距只作线索。")
    L.append(f"下一步：with 换别的公司（最多 5 家）；company(name=<公司>, view=\"trend\", period=<期>) 看某一家某一期的依据。")
    return "\n".join(L)


def _render_correlates(r):
    L = [f"{r['name']} · {r['pos_label']}↔{r['neg_label']} 和谁同涨同跌 · 范围：{SCOPE_CN[r['scope']]} · 按月 · 它自己有读数的月 {r['own_periods']} 个"]
    if r["own_periods"] < r["min_periods"]:
        L.append(f"有读数的月不足 {r['min_periods']} 个，算不出相关。把 scope 换成 all 再试。")
        return "\n".join(L)
    for title, key, field in (("公司", "companies", "name"), ("概念", "concepts", "concept")):
        g = r[key]
        L.append(f"{title}（比了 {g['compared']} 个）")
        for side, rows in (("同向", g["together"]), ("反向", g["opposite"])):
            L.append(f"  {side}：" + ("" if rows else "无"))
            for j, x in enumerate(rows, 1):
                L.append(f"    [{j}] {x[field]} {x['r']:+.2f}（{x['periods']} 个月）· 碰巧也会有 {x['by_chance']} 个 · {STANDING_CN[x['standing']]}")
    L.append(f"算法：先扣掉大家共同的起伏（公司的读数减去当月全部公司的中位数，概念的读数减去当月全部概念的中位数），再算两条序列在共同有读数的月份上的相关系数；"
             f"共同的月份不少于 {r['shared_periods']} 个才算（这家公司有读数的月数的一半，且不少于 {r['min_periods']} 个）。概念的读数取提到它的笔记整篇的向量。"
             "“碰巧也会有几个” = 假如候选都和这家公司无关，这么多候选里预计有几个会相关到这一行的程度；名单排到第几行，就拿它和行号比："
             "不到行号的两成标“较可靠”，不到一半标“存疑”，其余标“接近偶然”。读数前后期相连时这个估计偏乐观。同涨同跌不等于有业务关系，回正文核对。")
    L.append(f"下一步：company(name=\"{r['name']}\", with=[<公司>]) 把两家并排看；evolve(concept=<概念>) 看概念自己的走势。")
    return "\n".join(L)


def _render_nearby(r):
    if not r["items"]:
        return (f"{r['name']} · 没有找到语义相近却没提到它的笔记（以它为主题且有向量的笔记 {r['core_with_vectors']} 篇）。\n"
                f"下一步：company(name=\"{r['name']}\") 看常备材料与最近新材料。")
    L = [f"{r['name']} · 语义相近却没有提到它的笔记 {r['candidates']} 篇，列前 {len(r['items'])} 篇（以它为主题且有向量的笔记 {r['core_with_vectors']} 篇）",
         "相近票数 = 有几篇以它为主题的笔记，把这篇列在自己最相近的 10 篇里。"]
    for i, x in enumerate(r["items"], 1):
        month = "日期不详" if not x["month"] else f"{x['month'] // 100}-{x['month'] % 100:02d}"
        L.append(f"[{i}] {x['votes']} 票 · {month} · 最接近：{x['closest_to'][:40]}\n    {x['path']}")
    L.append("由笔记向量的近邻算出，没有看链接与标签。相近不等于在谈这家公司，读原文判断是否补链接。")
    L.append(f"下一步：read_file 读列出的原文；related(path=<其中一篇>) 从它再向外扩展。")
    return "\n".join(L)


def _render_concepts(r):
    L = [f"{r['name']} · 概念热度（范围：{SCOPE_CN.get(r['scope'], r['scope'])}；热度 = 每月篇数按半衰期一个月衰减后累加）",
         "概念 | 类型 | 当前热度 | 近 12 个月篇数 | 近两月 / 之前四月 | 逐月（旧→新）"]
    for c in r["items"]:
        arrow = "升" if c["ratio"] >= RISING_RATIO and c["recent_2m"] >= 3 else "降" if c["ratio"] <= 0.7 and c["previous_4m"] >= 4 else "平"
        L.append(f"{c['concept']} | {TYPE_CN.get(c['type'], c['type'])} | {c['heat']} | {c['last_12m']} | {c['recent_2m']} / {c['previous_4m']}（{arrow}）| " + " ".join(str(x) for x in c["monthly"]))
    if r.get("themes"):
        L.append("材料落在哪些语义簇  " + " · ".join(f"{t['cluster']} {t['notes']} 篇（近四季 {t['recent_4q']}，之前四季 {t['previous_4q']}）" for t in r["themes"]))
    L.append("已排除公司自己的名字、全库通用词与卖方名称。一起出现不等于业务关系，回正文核对。")
    L.append(f"下一步：brief(concept=<概念>) 看某个概念；search(query=…, company=\"{r['name']}\") 找两者同时出现的材料。")
    return "\n".join(L)


def _render_homepage(r):
    h = r.get("homepage")
    if not h or not h["links"]:
        return f"{r['name']} 没有公司主页笔记，或主页里没有手工挂的链接。\n下一步：company(name=\"{r['name']}\") 看常备材料与最近新材料。"
    L = [f"{r['name']} · 主页 {r.get('home')} · 手工挂了 {h['links']} 条链接" + (f" · 只看侧面：{r['aspect']}" if r.get("aspect") else "")]
    for s in h["sections"]:
        tag = s["aspect"] or "未归类"
        if s.get("sub"):
            tag += " › " + s["sub"]
        L.append(f"{s['section']}（{tag}）：{s['links']} 条，最近 {fmt_day(s.get('last'))}")
        for x in s.get("latest") or []:
            L.append(f"  {fmt_day(x['date'])} · {x['title']}" + (f"\n    {x['path']}" if x.get("path") else ""))
    if r.get("aspect"):
        L.append("每个小节列最近 3 条。链接指向笔记里的某个标题时，读那一节即可。")
        L.append(f"下一步：read_file 读列出的原文；company(name=\"{r['name']}\", view=\"new\") 看主页还没收录的新材料。")
    else:
        L.append(f"下一步：加 aspect 看某个侧面下最近挂的链接，例如 company(name=\"{r['name']}\", view=\"homepage\", aspect=\"风险\")。")
    return "\n".join(L)


def dispatch(args, data=None, custom_axis=None, vectors=None, vault=None):
    if data is None:
        import brief
        data = brief.load()
    fmt = args.get("format", "text")
    if fmt not in ("text", "json"):
        raise CompanyError("format must be text or json")
    extra = set(args) - ARGS
    if extra:
        raise CompanyError("unknown argument: " + ", ".join(sorted(extra)))
    result = view(data, args, custom_axis, vectors, vault)
    return result if fmt == "json" else render(result)
