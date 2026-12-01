"""公司层：公司名册与各公司的按月统计，写进结构快照 graph.json 的 "companies"。

在结构构建里运行（簇对概括之后、页面生成之前）。统计全部确定性计算；唯一的模型调用是给还没有类型的
高频概念判断类型，结果按名字永久缓存，调用失败时只用目录与登记，不影响构建。
"""
import argparse
import collections
import datetime
import json
import math
import os
import re
import sqlite3
import sys
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

import company_units as units
from normalize import SOURCES as NORMALIZE_SOURCES, fold
from sources import EXPERT, INDEP, SELLSIDE, SRC_CN, classify, date_known

VERSION = "companies-1.2"
TYPING_VERSION = "company-typing-1.0"
TYPING_BATCH = 50
BUNDLED_TYPES = HERE / "company_types.default.json"    # 随代码下发的类型表；新出现的名字才调用模型
MONTHS_KEPT = 36              # 按月统计保留的月数
HEAT_MONTHS = 15              # 概念热度保留的月数
HEAT_TOP = 20
HUB_DF = 1500                 # 全库通用词不进概念热度
THEMES_TOP = 6
RECENT_DAYS = 30
RECENT_TOP = 12
HOME_LINKS = 3                # 主页每个小节保留最近几条链接
NEWS_TOP = 3
PEERS_TOP = 5
MIN_ALIAS_ASCII, MIN_ALIAS_CJK = 3, 2
TYPES = ("company", "unit", "product", "source", "investor", "person", "institution", "place", "other", "ambiguous")
CONTAINERS = {"fundamentals", "fundamental", "f", "business model"}
RE_CJK = re.compile(r"[一-鿿]")
RE_TICKER = re.compile(r"^[A-Z]{2,5}(\.[A-Z]{1,2})?$|^\d{4,6}\.(TW|HK|T|SS|SZ|KS)$")
RE_EXCHANGE = re.compile(r"\d{4,6}\.(TW|HK|T|SS|SZ|KS)|[A-Z]{1,5}\.(O|N|OQ|US)")      # 带交易所后缀的代码
RE_NOT_COMPANY_FILE = re.compile(r"^\d+\.|overview|comparison|coverage", re.I)
RE_QUARTER_DIR = re.compile(r"^([1-4])Q(\d{2})$|^(\d{2})Q([1-4])$|^FY?(\d{2,4})$", re.I)
NEWS_HEAD = re.compile(r"^#\s*Daily Company News\s*$", re.M | re.I)
NEWS_GROUP = re.compile(r"^##\s*(Positive|Neutral|Negative)\b", re.M | re.I)
NEWS_ITEM = re.compile(r"^- \*\*\[\[([^\]|]+)(?:\|[^\]]*)?\]\]\*\*\s*[—–-]+\s*(.+)$", re.M)
TYPING_PROMPT = """You classify named entities that appear in an equity analyst's research notes.
For each input item decide its type:
- "company": an operating business that an analyst could research as an investment target, listed or private. AI labs, startups, banks and listed asset managers count.
- "unit": a business unit, subsidiary, brand, platform or service line of a larger company. Put the parent company's common English name in "parent".
- "product": a product, model, chip, technology, standard, protocol or software tool.
- "source": a consultancy, news outlet, research publisher or data vendor that mainly appears as a source of research or news.
- "investor": a venture capital firm or investment fund that mainly appears as an investor in other companies.
- "person", "institution" (government body, regulator, central bank, university, stock index), "place", "other".
- "ambiguous": the name could refer to several different things, for example a ticker that is also a common word.
"listed" is true for a publicly traded company, false for a private one, null otherwise.
Return JSON only, with exactly one output item per input item and the input name copied verbatim:
{"items":[{"name":"...","type":"...","parent":"","listed":null}]}"""


def log(msg):
    print(f"company: {msg}", flush=True)


# ---------- 配置 ----------
def _load_yaml(path):
    import yaml
    raw = yaml.safe_load(Path(path).read_text(encoding="utf-8")) or {}
    if not isinstance(raw, dict):
        raise ValueError("top level must be a mapping")
    return raw


def overlay(base, extra, replace=()):
    """库内配置叠加在自带的默认值上：映射按键合并，列表取并集（保持顺序），其余以库内为准。
    replace 里列出的键不合并，整项以库内为准（用来删掉默认值里的条目）。"""
    out = dict(base)
    for key, value in extra.items():
        old = out.get(key)
        if key in replace and value is not None:
            out[key] = value
        elif isinstance(old, dict) and isinstance(value, dict):
            out[key] = overlay(old, value)
        elif isinstance(old, list) and isinstance(value, list):
            seen, merged = set(), []
            for item in old + value:
                mark = json.dumps(item, ensure_ascii=False, sort_keys=True)
                if mark not in seen:
                    seen.add(mark)
                    merged.append(item)
            out[key] = merged
        elif value is not None:
            out[key] = value
    return out


def resolve_config(name, vault=None, explicit=None, merge=False):
    """取用顺序：显式指定 → 库内 MetaLayer/config/<name>.yaml → 自带的 <name>.default.yaml。库内文件写坏时退回自带的。
    merge=True 时库内文件只需写改动，叠加在自带的默认值上。返回 (配置, 来源, 错误或 None)。"""
    if explicit:
        return _load_yaml(explicit), "explicit", None
    error = None
    bundled = _load_yaml(HERE / f"{name}.default.yaml")
    vault = vault or os.environ.get("METALAYER_VAULT")
    if vault:
        candidate = Path(vault).expanduser() / "MetaLayer" / "config" / f"{name}.yaml"
        if candidate.is_file():
            try:
                mine = _load_yaml(candidate)
                swap = mine.pop("replace", None) or ()
                if not isinstance(swap, (list, tuple)) or not all(isinstance(x, str) for x in swap):
                    raise ValueError("replace must be a list of keys")
                return (overlay(bundled, mine, set(swap)) if merge else mine), "vault", None
            except Exception as exc:
                error = f"{type(exc).__name__}: {exc}"[:200]
                log(f"库内 {name}.yaml 无效，改用自带的（{error}）")
    return bundled, "bundled", error


def aspects_of(cfg):
    out = []
    for a in cfg.get("aspects") or []:
        out.append({"id": a["id"], "name": a["name"], "group": a.get("group", "other"),
                    "half_life_months": int(a.get("half_life_months", 12)),
                    "sections": [s.lower() for s in a.get("sections") or []],
                    "questions": [str(q) for q in a.get("questions") or []],
                    "subaspects": [{"id": s["id"], "name": s["name"], "sections": [x.lower() for x in s.get("sections") or []]}
                                   for s in a.get("subaspects") or []]})
    return out


def section_aspect(path, aspects):
    """主页小节路径 → (侧面 id, 子侧面名或 None)。Risk 下的小节一律留在风险；其余从最深一层往上找；
    容器标题（Fundamentals、Business Model）只在它就是最后一层时参与匹配。"""
    parts = [p.strip() for p in path if p and p.strip()]
    if not parts:
        return None, None
    kept = [p for i, p in enumerate(parts) if p.lower() not in CONTAINERS or i == len(parts) - 1]

    def best(text):
        low, hit = text.lower(), (None, 0)
        for a in aspects:
            for pat in a["sections"]:
                if pat in low and len(pat) > hit[1]:
                    hit = (a, len(pat))
        return hit[0]

    risk = next((a for a in aspects if a["id"] == "risk"), None)
    for i, p in enumerate(kept):
        if risk is not None and p.lower().strip() in ("risk", "risks"):
            return "risk", (" > ".join(kept[i + 1:]) or None)
    for i in range(len(kept) - 1, -1, -1):
        a = best(kept[i])
        if a is not None:
            return a["id"], (" > ".join(kept[i + 1:]) or None)
    return None, " > ".join(kept)


# ---------- 数据 ----------
def load_data(stage):
    """结构库与图。与 brief._load_paths 同一份数据，另外带上被归为信息来源的词（kind=source），因为其中有你建了公司笔记的公司。"""
    stage = Path(stage)
    cx = sqlite3.connect(stage.joinpath("index.sqlite").resolve().as_uri() + "?mode=ro", uri=True)
    try:
        has_src = "date_src" in {r[1] for r in cx.execute("PRAGMA table_info(notes)")}
        notes = {}
        for nid, path, folder, title, y, m, dsrc in cx.execute(
                "SELECT id,path,folder,title,year,month," + ("date_src" if has_src else "NULL") + " FROM notes"):
            notes[nid] = {"path": path, "folder": folder or "", "title": title or "", "src": classify(path),
                          "ym": (y * 100 + m) if date_known(y, m, dsrc) else None}
        canon, kind, term_df = {}, {}, {}
        for term, c, k, df in cx.execute("SELECT term,canon,kind,df FROM terms WHERE kind IN ('concept','source')"):
            canon[term] = c
            kind.setdefault(c, k)
            term_df[term] = df or 0
        mentions = collections.defaultdict(set)
        term_notes = collections.defaultdict(set)
        per_note = collections.defaultdict(set)
        sent_counts = collections.defaultdict(collections.Counter)
        for nid, term, k in cx.execute("SELECT note_id,term,kind FROM mentions"):
            if k in ("link", "tag"):
                c = canon.get(term)
                if c:
                    mentions[c].add(nid)
                    term_notes[term].add(nid)
                    if kind.get(c) == "concept":
                        per_note[nid].add(c)
            elif k == "sent":
                sent_counts[nid][term] += 1
    finally:
        cx.close()
    sent = {nid: max(c.items(), key=lambda x: (x[1], x[0]))[0] for nid, c in sent_counts.items()}
    graph = json.loads(stage.joinpath("graph.json").read_text(encoding="utf-8"))
    by_fold = {}
    for term, c in canon.items():
        f = fold(term)
        if f and (f not in by_fold or term_df[term] > by_fold[f][1]):
            by_fold[f] = (c, term_df[term])
    terms_of = collections.defaultdict(list)
    for term, c in canon.items():
        terms_of[c].append(term)
    for c in terms_of:
        terms_of[c].sort(key=lambda t: (-term_df[t], t))
    return {"notes": notes, "canon": canon, "kind": kind, "term_df": term_df, "mentions": mentions, "term_notes": term_notes,
            "per_note": per_note, "sent": sent, "g": graph, "by_fold": by_fold, "terms_of": terms_of,
            "by_path": {n["path"]: nid for nid, n in notes.items()}}


def canon_of_name(data, name):
    if not name:
        return None
    if name in data["canon"]:
        return data["canon"][name]
    hit = data["by_fold"].get(fold(name))
    return hit[0] if hit else None


# ---------- 名册 ----------
def directory_candidates(data, cfg):
    """公司目录与板块层的单篇公司笔记。返回 (dirs, singles)：
    dirs: {目录路径: {"name", "tier", "sector", "group"}}；singles: {笔记路径: {"name", "tier", "sector"}}。"""
    generic = {g.lower() for g in cfg.get("generic_dirs") or []}
    groups = {g.lower() for g in cfg.get("groups") or []}
    dirs, singles = {}, {}
    for n in data["notes"].values():
        p = n["path"]
        for root in cfg.get("roots") or []:
            prefix = root["path"].rstrip("/") + "/"
            if not p.startswith(prefix):
                continue
            rest = p[len(prefix):].split("/")
            if len(rest) < 2:
                break
            sector = rest[0]
            if "attach" in sector.lower():
                break
            if len(rest) == 2:
                name = rest[1][:-3] if rest[1].endswith(".md") else rest[1]
                if name.lower() != sector.lower() and not RE_NOT_COMPANY_FILE.search(name):
                    singles[p] = {"name": name, "tier": root.get("tier", "watch"), "sector": sector}
                break
            x = rest[1]
            if x.lower() in generic or "attach" in x.lower():
                break
            if x.lower() in groups or "coverage" in x.lower():
                if len(rest) >= 4 and rest[2].lower() not in generic and "attach" not in rest[2].lower():
                    dirs.setdefault(prefix + sector + "/" + x + "/" + rest[2],
                                    {"name": rest[2], "tier": root.get("tier", "watch"), "sector": sector, "group": x})
                break
            dirs.setdefault(prefix + sector + "/" + x, {"name": x, "tier": root.get("tier", "watch"), "sector": sector, "group": None})
            break
    return dirs, singles


def frontmatter_aliases(vault, path):
    try:
        text = Path(vault, path).read_text(encoding="utf-8", errors="ignore")[:4000]
    except OSError:
        return [], {}
    m = units.RE_FM.match(text)
    if not m:
        return [], {}
    fm = m.group(1)
    out = []
    a = re.search(r"^aliases\s*:\s*(.*?)(?=^\S|\Z)", fm, re.M | re.S)
    if a:
        block = a.group(1)
        inline = re.match(r"\s*\[(.*?)\]", block)
        items = inline.group(1).split(",") if inline else re.findall(r"^\s*-\s*(.+)$", block, re.M)
        out = [x.strip().strip("'\"") for x in items if x.strip().strip("'\"")]
    flags = {}
    h = re.search(r"^holding\s*:\s*(\w+)", fm, re.M)
    if h:
        flags["holding"] = h.group(1).lower() in ("yes", "true")
    t = re.search(r"^ticker\s*:\s*['\"]?([\w.\- ]+?)['\"]?\s*$", fm, re.M)
    if t:
        flags["ticker"] = t.group(1).strip()
    return out, flags


SOURCE_FOLDS = frozenset(fold(s) for s in (NORMALIZE_SOURCES | SELLSIDE | INDEP | EXPERT))


def source_like(data, name, aliases):
    """在库里主要充当信息来源的名字：归一规则里的来源词，或卖方、媒体、专家网络的名单。
    按折叠后的写法比较，AcmeTools 与 Acme Tools 算同一个。"""
    if data["kind"].get(name) == "source":
        return True
    return any(fold(a) in SOURCE_FOLDS for a in (name, *aliases))


def short_name(name):
    """一两个字母的名字（C、MA、GM）指向不明，只认目录、登记与手工名单，不交给模型。"""
    return name.isascii() and len(name.strip()) <= 2


class Typer:
    """给还没有类型的高频名字判断类型。结果按（名字，规则版本）缓存在 <cache_root>/company/entity_types.json。"""
    def __init__(self, cache_root, request_fn=None, enabled=True, workers=4, bundled=BUNDLED_TYPES):
        self.path = Path(cache_root) / "company" / "entity_types.json" if cache_root else None
        self.request_fn, self.enabled, self.workers = request_fn, enabled, workers
        self.stats = {"names": 0, "cache": 0, "model": 0, "failed": 0, "requests": 0, "tokens": 0}
        self.data = {}
        for source in (bundled, self.path):              # 自带的类型表在先，运行目录里的缓存在后（同名时以缓存为准）
            if not source or not Path(source).is_file():
                continue
            try:
                raw = json.loads(Path(source).read_text(encoding="utf-8"))
                if raw.get("version") == TYPING_VERSION:
                    self.data.update(raw.get("items") or {})
            except (ValueError, OSError):
                continue

    def save(self):
        if not self.path:
            return
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_name(self.path.name + ".tmp")
        tmp.write_text(json.dumps({"version": TYPING_VERSION, "items": self.data}, ensure_ascii=False, separators=(",", ":")), encoding="utf-8")
        os.replace(tmp, self.path)

    def _transport(self):
        if self.request_fn is not None:
            return self.request_fn
        from cluster_labels import _openrouter
        return _openrouter

    def classify(self, items):
        """items: [{"name", "aliases", "notes", "often_with"}]。返回 {名字: {"type", "parent", "listed"}}，只含判断出来的。"""
        self.stats["names"] = len(items)
        todo = [x for x in items if x["name"] not in self.data]
        self.stats["cache"] = len(items) - len(todo)
        if todo and self.enabled:
            from cluster_labels import EFFORT, MODEL
            import concurrent.futures
            import threading
            send, lock = self._transport(), threading.Lock()
            batches = [todo[i:i + TYPING_BATCH] for i in range(0, len(todo), TYPING_BATCH)]

            def run(job):
                number, batch = job
                body = {"model": MODEL, "reasoning": {"effort": EFFORT},
                        "messages": [{"role": "system", "content": TYPING_PROMPT},
                                     {"role": "user", "content": json.dumps({"items": batch}, ensure_ascii=False)}]}
                for attempt in range(2):
                    with lock:
                        self.stats["requests"] += 1
                    try:
                        resp = send(body)
                        got = self._parse(resp, batch)
                        with lock:
                            self.stats["tokens"] += int(((resp.get("usage") or {}).get("total_tokens")) or 0)
                        return batch, got
                    except Exception as exc:
                        log(f"类型判断第 {number} 批第 {attempt + 1} 次失败：{type(exc).__name__}: {str(exc)[:120]}")
                return batch, None

            with concurrent.futures.ThreadPoolExecutor(max_workers=self.workers) as pool:
                for batch, got in pool.map(run, enumerate(batches, 1)):
                    if got is None:
                        self.stats["failed"] += len(batch)
                        continue
                    now = time.strftime("%Y-%m-%d")
                    for name, v in got.items():
                        self.data[name] = {**v, "at": now}
                    self.stats["model"] += len(got)
                    self.save()
        return {x["name"]: self.data[x["name"]] for x in items if x["name"] in self.data}

    @staticmethod
    def _parse(resp, batch):
        text = (resp["choices"][0]["message"].get("content") or "").strip()
        if not text:
            raise ValueError("empty response")
        if text.startswith("```"):
            text = re.sub(r"^```[a-z]*\s*|\s*```$", "", text)
        raw = json.loads(text)
        want = {x["name"] for x in batch}
        out = {}
        for it in raw.get("items") or []:
            name, typ = it.get("name"), it.get("type")
            if name in want and typ in TYPES:
                listed = it.get("listed")
                out[name] = {"type": typ, "parent": str(it.get("parent") or "").strip()[:80],
                             "listed": listed if isinstance(listed, bool) else None}
        if len(out) < 0.8 * len(batch):
            raise ValueError(f"only {len(out)} of {len(batch)} items were usable")
        return out


def _alias_ok(a):
    a = a.strip()
    if RE_CJK.search(a):
        return len(a) >= MIN_ALIAS_CJK
    return len(a) >= MIN_ALIAS_ASCII


TITLE_MIN_HITS, TITLE_MIN_SHARE = 5, 0.85


def title_matches(titles, aliases, evidence):
    """标题里出现公司名的笔记。一个写法在标题里命中不少于 5 篇、且其中 85% 以上本来就在这家公司的材料里时，
    命中即算；代码、两个字以内的中文写法和其余写法，要求笔记同时在这家公司的目录内或提到它。
    这样可以跳过普通词与公司名称相同的情况。
    titles 的每项是 (笔记编号, 小写标题) 或 (笔记编号, 小写标题, 原标题)：给了原标题时，英文写法要求原文首字母大写
    （名字本身以小写开头的公司按原样比对）。"""
    rx = _alias_regex(aliases)
    if rx is None:
        return set()
    weak = {a.strip().lower() for a in aliases if RE_TICKER.match(a.strip()) or (RE_CJK.search(a) and len(a.strip()) <= 2)}
    exact = {a.strip() for a in aliases if a and a.strip()}
    hits = collections.defaultdict(set)
    for row in titles:
        nid, title = row[0], row[1]
        original = row[2] if len(row) > 2 and len(row[2]) == len(title) else None
        for m in rx.finditer(title):
            if original is not None:
                seen = original[m.start():m.end()]
                if not (RE_CJK.search(seen) or seen[:1].isupper() or seen[:1].isdigit() or seen in exact):
                    continue
            hits[m.group(0)].add(nid)
    out = set()
    for alias, found in hits.items():
        inside = found & evidence
        reliable = alias not in weak and len(found) >= TITLE_MIN_HITS and len(inside) >= TITLE_MIN_SHARE * len(found)
        out |= found if reliable else inside
    return out


def _alias_regex(aliases):
    """标题里出现公司名的判断：英文按整词（前后不是字母数字），中文按子串。"""
    ascii_, cjk = [], []
    for a in aliases:
        a = a.strip().lower()
        if not _alias_ok(a):
            continue
        (cjk if RE_CJK.search(a) else ascii_).append(re.escape(a))
    parts = []
    if ascii_:
        parts.append(r"(?<![a-z0-9])(?:" + "|".join(sorted(set(ascii_), key=lambda x: (-len(x), x))) + r")(?![a-z0-9])")      # 长的在前；同样长的按字母，写法固定
    if cjk:
        parts.append("(?:" + "|".join(sorted(set(cjk), key=lambda x: (-len(x), x))) + ")")
    return re.compile("|".join(parts)) if parts else None


def build_roster(data, cfg, vault, typer=None):
    """返回公司条目列表。每条含规范名、别名、目录、类型来源、三层笔记编号集合。"""
    notes, mentions = data["notes"], data["mentions"]
    th = cfg.get("thresholds") or {}
    folder_min, mention_min = int(th.get("folder_notes", 10)), int(th.get("mentions", 100))
    manual_in = {canon_of_name(data, x) or x for x in cfg.get("include") or []}
    manual_out = {canon_of_name(data, x) or x for x in cfg.get("exclude") or []}
    extra_alias = {(canon_of_name(data, k) or k): list(v or []) for k, v in (cfg.get("aliases") or {}).items()}
    unit_map = {(canon_of_name(data, k) or k): [canon_of_name(data, u) or u for u in (v or [])] for k, v in (cfg.get("units") or {}).items()}
    unlisted_cfg = {canon_of_name(data, x) or x for x in cfg.get("unlisted") or []}
    ignored = {(canon_of_name(data, k) or k): {str(t) for t in (v or [])} for k, v in (cfg.get("ignore_aliases") or {}).items()}
    context = {(canon_of_name(data, k) or k): [str(t).lower() for t in (v or []) if str(t).strip()] for k, v in (cfg.get("require_context") or {}).items()}
    found_notes, texts = {}, {}

    def in_context(c, nids):
        """名字也指别的东西的公司：笔记正文里出现配置给的任何一个词，才算提到这家公司。"""
        terms = context.get(c)
        if not terms or not vault:
            return nids
        keep = set()
        for nid in nids:
            if nid not in texts:
                try:
                    texts[nid] = Path(vault, notes[nid]["path"]).read_text(encoding="utf-8", errors="ignore").lower()
                except OSError:
                    texts[nid] = ""
            if any(t in texts[nid] for t in terms):
                keep.add(nid)
        return keep

    def mention_notes(c):
        """提到这个概念的笔记；配置里标为忽略的写法不算，名字有歧义的公司另看正文里有没有相关的词。"""
        if c not in found_notes:
            skip = ignored.get(c)
            if not skip:
                out = mentions.get(c, set())
            else:
                out = set()
                for t in data["terms_of"].get(c, []):
                    if t not in skip:
                        out |= data["term_notes"].get(t, set())
            found_notes[c] = in_context(c, out)
        return found_notes[c]

    dirs, singles = directory_candidates(data, cfg)
    entries = {}                                       # 键：规范概念名；没有对应概念时用目录名

    def entry(key, name):
        if key not in entries:
            entries[key] = {"key": key, "name": name, "concept": key if key in mentions or data["kind"].get(key) else None,
                            "dirs": [], "home": None, "tier": "none", "sector": None, "group": None, "typed_by": None,
                            "aliases": [], "ticker": None, "unlisted": False, "holding": None, "parent": None}
        return entries[key]

    # 1 目录
    folder_counts = collections.Counter()
    dir_list = sorted(dirs)
    for n in notes.values():
        p = n["path"]
        for d in dir_list:
            if p.startswith(d + "/"):
                folder_counts[d] += 1
    for d, info in sorted(dirs.items()):
        key = canon_of_name(data, info["name"])
        if key is None:                                 # 名字对不上任何概念：看目录里的笔记最常提到、又最专属于这个目录的概念
            inside = [nid for nid, n in notes.items() if n["path"].startswith(d + "/")]
            cnt = collections.Counter(c for nid in inside for c in data["per_note"].get(nid, ()))
            best = [(c, v) for c, v in cnt.most_common(5) if v >= max(3, 0.5 * len(inside)) and v / max(1, len(mention_notes(c))) >= 0.3]
            key = best[0][0] if best else None
        e = entry(key or info["name"], info["name"] if key is None else key)
        e["dirs"].append(d)
        e["typed_by"] = "folder"
        rank = {"focus": 0, "watch": 1, "none": 2}
        if rank[info["tier"]] < rank[e["tier"]]:
            e["tier"] = info["tier"]
        if info["sector"].lower() in {s.lower() for s in cfg.get("sector_like") or []}:
            e.setdefault("sector_like", info["sector"])
            if info["sector"].lower() == "private company":
                e["unlisted"] = True
        elif e["sector"] is None:
            e["sector"] = info["sector"]
        e["group"] = e["group"] or info["group"]
        home = d + "/" + info["name"] + ".md"
        if home in data["by_path"] and e["home"] is None:
            e["home"] = home
    for p, info in sorted(singles.items()):
        key = canon_of_name(data, info["name"])
        e = entry(key or info["name"], key or info["name"])
        if e["typed_by"] is None:
            e["typed_by"], e["tier"], e["sector"] = "folder", info["tier"], info["sector"]
        e.setdefault("single", p)
        if e["home"] is None:
            e["home"] = p

    # 2 登记与其他类型的登记
    registry = (cfg.get("registry") or "").rstrip("/")
    other_types = {}
    for folder, typ in (cfg.get("concept_types") or {}).items():
        for n in notes.values():
            if n["folder"] == folder.rstrip("/") or n["folder"].startswith(folder.rstrip("/") + "/"):
                c = canon_of_name(data, n["title"])
                if c:
                    other_types.setdefault(c, typ)
    registered = {}
    if registry:
        for n in notes.values():
            if n["folder"] == registry:
                c = canon_of_name(data, n["title"])
                if c:
                    registered[c] = n["path"]

    def aliases_for(key):
        out = [t for t in data["terms_of"].get(key, []) if t not in ignored.get(key, ())]
        out += extra_alias.get(key, [])
        for src in (entries.get(key, {}).get("home"), registered.get(key)):
            if src:
                extra, flags = frontmatter_aliases(vault, src)
                out += extra
                if key in entries:
                    if flags.get("ticker") and not entries[key]["ticker"]:
                        entries[key]["ticker"] = flags["ticker"]
                    if "holding" in flags and entries[key]["holding"] is None:
                        entries[key]["holding"] = flags["holding"]
        seen, uniq = set(), []
        for a in [key] + out:
            if a and a.lower() not in seen:
                seen.add(a.lower())
                uniq.append(a)
        return uniq

    # 3 其余高频名字：确定性规则先行，再交给模型
    df_all = {c: len(mention_notes(c)) if c in ignored or c in context else len(v) for c, v in mentions.items()}
    names = data["g"].get("names") or []
    idx = {n: i for i, n in enumerate(names)}
    nbrs = collections.defaultdict(list)
    for a, b, w, _ in data["g"].get("ed") or []:
        nbrs[a].append((w, b))
        nbrs[b].append((w, a))
    pending = []
    for c, df in df_all.items():
        if df < mention_min or c in entries or c in manual_out:
            continue
        al = data["terms_of"].get(c, [])
        if c in other_types and c not in registered:
            continue
        if source_like(data, c, al) or (short_name(c) and c not in registered):
            continue
        often = [names[j] for _, j in sorted(nbrs.get(idx.get(c, -1), []), reverse=True)[:5]] if c in idx else []
        pending.append({"name": c, "aliases": [a for a in al if a != c][:4], "notes": df, "often_with": often})
    typed = typer.classify(sorted(pending, key=lambda x: -x["notes"])) if typer is not None else {}
    for item in pending:
        c = item["name"]
        t = typed.get(c)
        al = data["terms_of"].get(c, [])
        if t is not None and t["type"] in ("unit", "product") and t.get("parent") and canon_of_name(data, t["parent"]) == c:
            t = {**t, "type": "company"}                # 规范名是产品名、别名里有公司名（Cursor 与 Anysphere）
        if t is not None:
            if t["type"] != "company":
                if t["type"] == "unit" and t.get("parent"):
                    parent = canon_of_name(data, t["parent"])
                    if parent:
                        unit_map.setdefault(parent, [])
                        other_types[c] = "unit:" + parent
                else:
                    other_types.setdefault(c, t["type"])
                continue
            e = entry(c, c)
            e["typed_by"] = "registry" if c in registered else "model"
            e["unlisted"] = e["unlisted"] or t.get("listed") is False
        elif c in registered or any(RE_EXCHANGE.fullmatch(a) for a in al):
            e = entry(c, c)
            e["typed_by"] = "registry" if c in registered else "alias"
    for c in manual_in:
        e = entry(c, c)
        e["typed_by"] = "manual"
    for c in manual_out:
        entries.pop(c, None)

    # 4 别名、代码、三层笔记
    roster = []
    dir_names = collections.defaultdict(set)           # 目录名（小写）→ 公司键：任何位置上名字是公司别名的目录都算它的目录
    for key, e in entries.items():
        e["aliases"] = aliases_for(key)
        if RE_CJK.search(e["name"]) and e["dirs"] and not RE_CJK.search(os.path.basename(e["dirs"][0])):
            e["name"] = os.path.basename(e["dirs"][0])
            e["aliases"] = [e["name"]] + [a for a in e["aliases"] if a != e["name"]]
        if not e["ticker"]:
            e["ticker"] = next((a for a in e["aliases"] if RE_TICKER.match(a) and a.lower() != e["name"].lower()), None)
        e["unlisted"] = e["unlisted"] or key in unlisted_cfg
        for a in e["aliases"] + [os.path.basename(d) for d in e["dirs"]]:
            if _alias_ok(a) and not RE_TICKER.match(a):
                dir_names[a.lower()].add(key)
    generic = {g.lower() for g in cfg.get("generic_dirs") or []}
    folder_notes = collections.defaultdict(set)
    extra_dirs = collections.defaultdict(set)
    for nid, n in notes.items():
        parts = n["path"].split("/")[:-1]
        for i, part in enumerate(parts):
            low = part.lower()
            if low in generic:
                continue
            for key in dir_names.get(low, ()):
                folder_notes[key].add(nid)
                extra_dirs[key].add("/".join(parts[:i + 1]))
    for key, e in entries.items():
        for d in e["dirs"]:
            for nid, n in notes.items():
                if n["path"].startswith(d + "/"):
                    folder_notes[key].add(nid)
        if e.get("single") and e["single"] in data["by_path"]:
            folder_notes[key].add(data["by_path"][e["single"]])
    titles = [(nid, n["title"].lower(), n["title"]) for nid, n in notes.items()]
    excluded = tuple(str(x).strip("/") + "/" for x in (cfg.get("material_exclude") or ()) if str(x).strip("/"))
    outside = {nid for nid, n in notes.items() if n["path"].startswith(excluded)} if excluded else set()      # 不算公司材料的目录
    for key, e in entries.items():
        concept_keys = [key] + [u for u in unit_map.get(key, []) if u in mentions]
        mention_set = set()
        for c in concept_keys:
            mention_set |= mention_notes(c)
        folder = folder_notes.get(key, set())
        core = folder | title_matches(titles, e["aliases"], folder | mention_set)
        allset = core | mention_set
        if outside:                                         # 默认清单的门槛照旧按全部提及计，材料范围里去掉这些目录
            folder, core, allset = folder - outside, core - outside, allset - outside
        e["sets"] = {"folder": folder, "core": core, "all": allset}
        e["dirs"] = sorted(set(e["dirs"]) | {d for d in extra_dirs.get(key, ()) if not any(d.startswith(x + "/") for x in e["dirs"])})
        e["units"] = [u for u in unit_map.get(key, []) if u in mentions]
        e["mention_n"] = len(mention_set)
        e["source_like"] = source_like(data, key, e["aliases"])
        counted = 0 if e["source_like"] else len(mention_set)      # 主要充当信息来源的名字，被提到的次数不计入门槛
        e["default"] = (key in manual_in or len(folder) > folder_min or counted >= mention_min)
        roster.append(e)
    roster = [e for e in roster if e["typed_by"] == "folder" or e["default"]]
    roster.sort(key=lambda e: (-len(e["sets"]["all"]), e["name"]))
    return roster, {"other_types": other_types, "registered": registered, "folder_min": folder_min, "mention_min": mention_min,
                    "pending": len(pending)}


# ---------- 按月统计 ----------
def month_axis(data, keep=MONTHS_KEPT):
    yms = sorted({n["ym"] for n in data["notes"].values() if n["ym"]})
    today = datetime.date.today()
    cap = today.year * 100 + today.month
    yms = [m for m in yms if m <= cap]
    return yms[-keep:]


def _sparse(months_index, counter_by_month, keys):
    """{月: {键: 值}} → {"m": [月下标...], 键: [值...]}，只保留有数的月。"""
    ms = sorted(m for m in counter_by_month if m in months_index)
    out = {"m": [months_index[m] for m in ms]}
    for k in keys:
        out[k] = [counter_by_month[m].get(k, 0) for m in ms]
    return out


def axes_meta(data):
    """本代语义层有哪些维度轴：[{"id", "name", "pos_label", "neg_label"}]；没有语义层或轴不可用时为空。"""
    sem = data["g"].get("semantic") or {}
    try:
        import semantic_axes
        if not semantic_axes.available(sem):
            return []
        return [{"id": a["id"], "name": a["name"], "pos_label": a["pos_label"], "neg_label": a["neg_label"]} for a in sem["axes"]["axes"]]
    except Exception as exc:
        log(f"语义维度不可用：{type(exc).__name__}: {str(exc)[:120]}")
        return []


def encode_indices(values):
    """升序下标的差分写法：第一个数照写，之后每个数写它与前一个的差。"""
    out, prev = [], 0
    for j, v in enumerate(sorted(values)):
        out.append(v if j == 0 else v - prev)
        prev = v
    return out


def decode_indices(deltas):
    out, v = [], 0
    for j, d in enumerate(deltas):
        v = d if j == 0 else v + d
        out.append(v)
    return out


def note_sets(e, data, sem_pos):
    """一家公司三层范围里有向量的笔记，写成语义层路径表的下标：[目录内, 别处以它为主题, 顺带提到]，三层互不重叠。"""
    tiers = ([], [], [])
    folder, core = e["sets"]["folder"], e["sets"]["core"]
    for nid in e["sets"]["all"]:
        i = sem_pos.get(data["notes"][nid]["path"])
        if i is not None:
            tiers[0 if nid in folder else 1 if nid in core else 2].append(i)
    return [encode_indices(t) for t in tiers]


def company_series(data, e, months_index):
    notes = data["notes"]
    count = collections.defaultdict(collections.Counter)
    sent = collections.defaultdict(collections.Counter)
    undated = collections.Counter()
    for scope in ("folder", "core", "all"):
        for nid in e["sets"][scope]:
            ym = notes[nid]["ym"]
            if not ym:
                undated[scope] += 1
                continue
            if ym not in months_index:
                continue
            count[ym][scope] += 1
            if scope == "core" and nid in data["sent"]:
                sent[ym][data["sent"][nid]] += 1
    return {"count": _sparse(months_index, count, ("folder", "core", "all")),
            "sent": _sparse(months_index, sent, ("pos", "neu", "neg")),
            "undated": [undated["folder"], undated["core"], undated["all"]]}


# 下面几个函数在页面脚本里有一份逐式相同的实现（tpl/app.js 的 CoMath）。为了两边读数逐位相等：
# 求和按顺序逐个相加，不用内置 sum（它对浮点数做补偿求和）；平方写成相乘；四舍五入用 rnd（0.5 一律进位）。
def rnd(value, digits):
    k = 10 ** digits
    return math.floor(value * k + 0.5) / k


def total(values):
    t = 0.0
    for v in values:
        t += v
    return t


def quarter_of(ym):
    return f"{ym // 100}Q{(ym % 100 - 1) // 3 + 1}"


SCORE_SCALE = 10000            # 语义层把逐篇分数乘以这个数存成整数


def axis_z(sem, meta, raw):
    """一条语义维度轴上每篇笔记的读数：分数扣来源基准（没有基准的来源扣全库均值），再除以全库标准差。
    分数来自笔记正文的向量在这条轴方向上的投影。返回与语义层路径表等长的列表，没有向量的笔记为 None。"""
    src = sem.get("src_names") or []
    nodes = sem["nodes"]
    base = meta.get("baseline") or {}
    mean = meta["mean"] if meta.get("mean") is not None else 0.0
    sd = meta.get("std") or 1.0
    out = []
    for i, v in enumerate(raw):
        if v is None:
            out.append(None)
            continue
        k = nodes[i][4]
        b = base.get(src[k]) if 0 <= k < len(src) else None
        out.append((v / SCORE_SCALE - (mean if b is None else b)) / sd)
    return out


SCOPES = ("folder", "core", "mention", "all")     # 目录内 / 以它为主题 / 别处提到它的句子 / 两者合并


def scope_indices(sets, scope):
    """一家公司某一层范围里有向量的笔记下标（升序）。sets 是 companies["notes"] 里这家公司的三段差分；
    scope：folder 目录内、core 加上别处以它为主题的、all 再加上顺带提到的。"""
    out = []
    for tier in sets[:("folder", "core", "all").index(scope) + 1]:
        out.extend(decode_indices(tier))
    out.sort()
    return out


def passage_offsets(passage):
    """全部提及窗口排成一列时，每家公司从第几个开始。自定义维度的分数按这个顺序给。"""
    out, at = [], 0
    for row in passage["rows"]:
        out.append(at)
        at += len(row["w"])
    return out


def passage_z(sem, meta, raw, indices, scale):
    """提及窗口在一条维度上的读数：分数扣来源基准（取自全部提及窗口），再除以全部提及窗口的标准差。
    raw 与 indices 等长：一家公司各篇笔记的窗口分数，和这些笔记在语义层路径表里的下标。"""
    src = sem.get("src_names") or []
    nodes = sem["nodes"]
    base = meta.get("baseline") or {}
    mean = meta["mean"] if meta.get("mean") is not None else 0.0
    sd = meta.get("std") or 1.0
    out = []
    for j, i in enumerate(indices):
        v = raw[j]
        if v is None:
            out.append(None)
            continue
        k = nodes[i][4]
        b = base.get(src[k]) if 0 <= k < len(src) else None
        out.append((v / scale - (mean if b is None else b)) / sd)
    return out


def scope_units(sets, passage_row, scope, z_note, z_window):
    """一家公司在某个范围里参与读数的单位：[(语义层下标, 读数, 1 = 提及窗口 / 0 = 整篇)]。
    folder / core：整篇笔记的读数。mention：别处提到它的句子的读数。all：以它为主题的整篇，加上别处提到它的句子。
    顺序固定（先整篇、后窗口，各自按下标升序），页面脚本按同样的顺序相加。"""
    if scope in ("folder", "core"):
        return [(i, z_note[i], 0) for i in scope_indices(sets, scope)]
    windows = []
    if passage_row is not None and z_window is not None:
        windows = [(i, z_window[j], 1) for j, i in enumerate(decode_indices(passage_row["i"]))]
    if scope == "mention":
        return windows
    return [(i, z_note[i], 0) for i in scope_indices(sets, "core")] + windows


def axis_sparse(units, ym, months):
    """一批单位在一条轴上按月的 n、Σ、Σ²：只数有读数、材料日期可信、落在统计窗口里的。units 来自 scope_units。"""
    index = {m: i for i, m in enumerate(months)}
    acc = {}
    for i, v, _ in units:
        m = ym[i]
        if v is None or m not in index:
            continue
        cell = acc.get(m)
        if cell is None:
            cell = acc[m] = [0, 0.0, 0.0]
        cell[0] += 1
        cell[1] += v
        cell[2] += v * v
    ms = sorted(acc)
    return {"m": [index[m] for m in ms], "n": [acc[m][0] for m in ms], "s": [acc[m][1] for m in ms], "q": [acc[m][2] for m in ms]}


def period_notes(units, ym, months, grain, period):
    """某一期里有读数的单位：[(下标, 读数, 是否提及窗口)]，按读数从高到低。"""
    index = set(months)
    rows = [(i, v, w) for i, v, w in units if v is not None and ym[i] in index and
            (quarter_of(ym[i]) if grain == "quarter" else f"{ym[i] // 100}-{ym[i] % 100:02d}") == period]
    rows.sort(key=lambda x: (-x[1], x[0], x[2]))
    return rows


def quantile(ordered, q):
    """升序数列的分位数，线性插值。"""
    n = len(ordered)
    if n == 1:
        return ordered[0]
    pos = q * (n - 1)
    lo = math.floor(pos)
    hi = min(n - 1, lo + 1)
    return ordered[lo] + (ordered[hi] - ordered[lo]) * (pos - lo)


def cross_section(series):
    """同一期里各家公司的读数放在一起看。series：每家公司一条 axis_series 的结果（顺序同名册）。
    返回 {期: {"n": 有读数的公司数, "median", "p25", "p75", "ranked": [(公司行号, 读数)] 从高到低}}；不足 5 家有读数的期不给分位数。"""
    by = {}
    for k, rows in enumerate(series):
        for r in rows:
            if r["value"] is not None:
                by.setdefault(r["period"], []).append((k, r["value"]))
    out = {}
    for p, items in by.items():
        items.sort(key=lambda x: (-x[1], x[0]))
        cell = {"n": len(items), "median": None, "p25": None, "p75": None, "ranked": items}
        if len(items) >= 5:
            ordered = sorted(v for _, v in items)
            cell.update(median=rnd(quantile(ordered, 0.5), 3), p25=rnd(quantile(ordered, 0.25), 3), p75=rnd(quantile(ordered, 0.75), 3))
        out[p] = cell
    return out


def rank_in(cell, k):
    """一家公司在某一期里排第几（1 = 读数最高）；没有读数返回 None。"""
    for j, (kk, _) in enumerate(cell["ranked"]):
        if kk == k:
            return j + 1
    return None


def pearson(xs, ys):
    n = len(xs)
    if n < 3:
        return None
    mx, my = total(xs) / n, total(ys) / n
    sxx = total((x - mx) * (x - mx) for x in xs)
    syy = total((y - my) * (y - my) for y in ys)
    sxy = total((x - mx) * (y - my) for x, y in zip(xs, ys))
    if sxx <= 1e-12 or syy <= 1e-12:
        return None
    return rnd(sxy / math.sqrt(sxx * syy), 2)


def correlate(mine, other, min_periods=8):
    """两条读数序列在共同有读数的期上的相关：返回 (相关系数, 共同的期数)；共同的期不足时返回 (None, 期数)。"""
    theirs = {r["period"]: r["value"] for r in other if r["value"] is not None}
    xs, ys = [], []
    for r in mine:
        if r["value"] is not None and r["period"] in theirs:
            xs.append(r["value"])
            ys.append(theirs[r["period"]])
    if len(xs) < min_periods:
        return None, len(xs)
    return pearson(xs, ys), len(xs)


def level(cells):
    """一家公司各期读数的长期水平，对照同期全部公司的中位数。cells：[(读数, 当期全部公司的中位数)]，只含两者都有的期。
    返回 {"periods", "own" 它自己各期的平均, "median" 同期中位数的平均, "gap" 两者之差, "above" 有几期高于中位数}；不足 3 期返回 None。"""
    n = len(cells)
    if n < 3:
        return None
    own = total(v for v, _ in cells) / n
    ref = total(m for _, m in cells) / n
    return {"periods": n, "own": rnd(own, 3), "median": rnd(ref, 3), "gap": rnd(own - ref, 3), "above": sum(1 for v, m in cells if v > m)}


def chance(r, n):
    """两条其实无关的序列，在 n 个共同的期上碰巧相关到 |r| 以上的概率（单侧）。
    用 Fisher 变换的正态近似；正态尾部用 Abramowitz–Stegun 7.1.26 的多项式，误差在 1.5e-7 以内。"""
    if r is None or n < 4:
        return None
    a = min(abs(r), 0.999999)
    x = 0.5 * math.log((1 + a) / (1 - a)) * math.sqrt(n - 3) / math.sqrt(2)
    t = 1 / (1 + 0.3275911 * x)
    poly = t * (0.254829592 + t * (-0.284496736 + t * (1.421413741 + t * (-1.453152027 + t * 1.061405429))))
    return 0.5 * poly * math.exp(-x * x)


def by_chance(r, counts):
    """候选里预计有几个会碰巧相关到 |r| 以上。counts：每个候选与这家公司共同的期数。"""
    return rnd(total(chance(r, n) or 0.0 for n in counts), 1)


CHANCE_SOLID, CHANCE_DOUBT = 0.2, 0.5


def standing(position, expected):
    """名单排到第 position 位时，预计其中有 expected 个是碰巧：占比不超过两成算 solid，不超过一半算 doubt，其余算 chance。"""
    share = expected / position
    return "solid" if share <= CHANCE_SOLID else "doubt" if share <= CHANCE_DOUBT else "chance"


def shared_periods(own, floor=12):
    """看同涨同跌时，两条序列至少要有多少个共同的期：这家公司有读数的期数的一半（向上取整），且不少于 floor。
    共同的期太少时，一两个月的巧合就能算出很高的相关。"""
    return max(floor, (own + 1) // 2)


def medians(series, minimum=5):
    """若干条读数序列在每一期的中位数：{期: 中位数}；有读数的不足 minimum 条的期不给。"""
    by = {}
    for rows in series:
        for r in rows:
            if r["value"] is not None:
                by.setdefault(r["period"], []).append(r["value"])
    return {p: rnd(quantile(sorted(v), 0.5), 3) for p, v in by.items() if len(v) >= minimum}


def relative(rows, reference):
    """每期读数减去当期的参照值；没有参照值的期不给读数。reference：{期: 参照值}，通常是同类序列的当期中位数。
    大家一起起伏的部分先扣掉，剩下的才是这一条序列自己的起伏。"""
    out = []
    for r in rows:
        ref = reference.get(r["period"])
        out.append({**r, "value": None if r["value"] is None or ref is None else r["value"] - ref})
    return out


def concept_members(sem, size):
    """概念 → 提到它的笔记（语义层下标，升序）。取自语义层的“笔记 → 概念”表。"""
    out = [[] for _ in range(size)]
    for i, deltas in enumerate(sem.get("members") or []):
        v = 0
        for j, d in enumerate(deltas):
            v = d if j == 0 else v + d
            if v < size:
                out[v].append(i)
    return out


def nearby_votes(core, known, knn, ym, min_votes=2):
    """语义相近却没有提到这家公司的笔记：[(下标, 票数, 最先把它列为相近的那篇)]。
    票数 = 有几篇以它为主题的笔记，把这篇列在自己最相近的笔记里；按票数、材料年月从新到旧排。"""
    inside, votes, first = set(known), {}, {}
    for i in core:
        for j in knn[i] if i < len(knn) else ():
            if j not in inside:
                votes[j] = votes.get(j, 0) + 1
                first.setdefault(j, i)
    rows = [(j, v, first[j]) for j, v in votes.items() if v >= min_votes]
    rows.sort(key=lambda x: (-x[1], -(ym[x[0]] or 0), x[0]))
    return rows


def aggregate(sparse, months, grain="quarter", keys=("n", "s", "q")):
    """把按月的稀疏序列并成季，或保持按月：返回 [(期, {键: 合计})]，按时间先后。"""
    acc = {}
    for j, mi in enumerate(sparse.get("m") or []):
        ym = months[mi]
        p = quarter_of(ym) if grain == "quarter" else f"{ym // 100}-{ym % 100:02d}"
        cell = acc.get(p)
        if cell is None:
            cell = acc[p] = {k: 0 for k in keys}
        for k in keys:
            cell[k] += sparse[k][j]
    return list(acc.items())


def axis_series(sparse, months, grain="quarter", min_n=5, min_history=3):
    """每期的均值、95% 区间、相对自身此前各期的 z，输入是按月的 n、Σ、Σ²。
    z 的分母取此前各期读数的标准差与当期均值的标准误两者中较大的一个：历史很平、期数又少时，z 不会被放得很大。"""
    rows, hist = [], []
    for p, c in aggregate(sparse, months, grain):
        n = c["n"]
        row = {"period": p, "n": int(n), "value": None, "lo": None, "hi": None, "z_history": None}
        if n >= min_n:
            m = c["s"] / n
            var = max(0.0, (c["q"] - n * m * m) / (n - 1)) if n > 1 else 0.0
            se = math.sqrt(var / n)
            row.update(value=rnd(m, 3), lo=rnd(m - 1.96 * se, 3), hi=rnd(m + 1.96 * se, 3))
            if len(hist) >= min_history:
                mu = total(hist) / len(hist)
                sd = math.sqrt(total((x - mu) * (x - mu) for x in hist) / len(hist))
                spread = sd if sd > se else se
                row["z_history"] = rnd((m - mu) / spread, 2) if spread > 1e-9 else None
            hist.append(m)
        rows.append(row)
    return rows


def tone_shift(rows, lookback=4, min_history=2):
    """语气的变化：最近一个有读数的期，减去它之前最多四个有读数的期的平均。rows 来自 axis_series。
    相对自身历史的 z 在历史很平的公司上会被放得很大，清单和同业表用这个差值。"""
    valid = [r for r in rows if r["value"] is not None]
    if not valid:
        return None
    last, before = valid[-1], valid[:-1][-lookback:]
    out = {"period": last["period"], "value": last["value"], "n": last["n"], "base": None, "shift": None}
    if len(before) >= min_history:
        base = total(r["value"] for r in before) / len(before)
        out.update(base=rnd(base, 3), shift=rnd(last["value"] - base, 3))
    return out


def attention(count_sparse, months, scope="all", grain="quarter"):
    """关注度变化：最近两期的期均篇数 ÷ 之前四期的期均篇数（各加 0.5 防止除零），与图谱页“升温”同一算法。"""
    rows = aggregate(count_sparse, months, grain, keys=(scope,))
    periods = []
    seen = set()
    for ym in months:
        p = quarter_of(ym) if grain == "quarter" else f"{ym // 100}-{ym % 100:02d}"
        if p not in seen:
            seen.add(p)
            periods.append(p)
    if len(periods) < 6:
        return None
    by = dict(rows)
    rec = sum(by.get(p, {}).get(scope, 0) for p in periods[-2:])
    prv = sum(by.get(p, {}).get(scope, 0) for p in periods[-6:-2])
    return {"recent": rec, "previous": prv, "ratio": rnd((rec / 2 + .5) / (prv / 4 + .5), 2)}


# ---------- 概念热度、主题、同业 ----------
def concept_heat(data, e, months, exclude, idx, types, top=HEAT_TOP):
    from evolve2 import is_noise
    scope = "core" if len(e["sets"]["core"]) >= 20 else "all"
    window = months[-HEAT_MONTHS:]
    win_index = {m: i for i, m in enumerate(window)}
    counts = collections.defaultdict(lambda: [0] * len(window))
    for nid in e["sets"][scope]:
        ym = data["notes"][nid]["ym"]
        if ym not in win_index:
            continue
        for c in data["per_note"].get(nid, ()):
            if c in exclude or c not in idx:
                continue
            counts[c][win_index[ym]] += 1
    rows = []
    for c, arr in counts.items():
        n_total = sum(arr)
        if n_total < 3 or len(data["mentions"].get(c, ())) >= HUB_DF or is_noise(c):
            continue
        heat = 0.0
        for v in arr:
            heat = heat * 0.5 + v                       # 半衰期一个月，相当于模板的 30 天
        rows.append((heat, n_total, c, arr))
    rows.sort(key=lambda r: (-r[1], -r[0], r[2]))
    rows = rows[:top]
    return {"scope": scope, "first": months.index(window[0]) if window else 0,
            "ids": [idx[c] for _, _, c, _ in rows], "heat": [round(h, 2) for h, _, _, _ in rows],
            "counts": [arr for _, _, _, arr in rows],
            "types": [types.get(c, "") for _, _, c, _ in rows]}


def themes(data, e, sem_pos, months):
    sem = data["g"].get("semantic") or {}
    nodes = sem.get("nodes")
    if not nodes or not months:
        return []
    scope = "core" if len(e["sets"]["core"]) >= 20 else "all"
    periods = []
    for ym in months:
        q = quarter_of(ym)
        if q not in periods:
            periods.append(q)
    recent, prev = set(periods[-4:]), set(periods[-8:-4])
    tot, rec, prv = collections.Counter(), collections.Counter(), collections.Counter()
    for nid in e["sets"][scope]:
        n = data["notes"][nid]
        i = sem_pos.get(n["path"])
        if i is None:
            continue
        row = nodes[i]
        key = ("s", row[3]) if row[3] >= 0 else ("r", row[2])
        tot[key] += 1
        if n["ym"]:
            q = quarter_of(n["ym"])
            if q in recent:
                rec[key] += 1
            elif q in prev:
                prv[key] += 1
    return [[k[0], k[1], v, rec[k], prv[k]] for k, v in tot.most_common(THEMES_TOP)]


def peers(roster, data, manual):
    names = data["g"].get("names") or []
    idx = {n: i for i, n in enumerate(names)}
    by_concept = {idx[e["key"]]: k for k, e in enumerate(roster) if e["key"] in idx}
    weight = collections.defaultdict(dict)
    for a, b, w, _ in data["g"].get("ed") or []:
        if a in by_concept and b in by_concept:
            weight[by_concept[a]][by_concept[b]] = w
            weight[by_concept[b]][by_concept[a]] = w
    key_index = {e["key"]: k for k, e in enumerate(roster)}
    out = []
    for k, e in enumerate(roster):
        fixed = [key_index[c] for c in (canon_of_name(data, x) or x for x in manual.get(e["key"], [])) if c in key_index and key_index[c] != k]
        scored = []
        for j, w in weight.get(k, {}).items():
            bonus = 0.02 if e["sector"] and roster[j]["sector"] == e["sector"] else 0.0
            scored.append((round(w + bonus, 3), j))
        scored.sort(key=lambda x: (-x[0], x[1]))
        merged = [[j, 1.0] for j in fixed] + [[j, s] for s, j in scored if j not in fixed]
        out.append(merged[:PEERS_TOP])
    return out


# ---------- 主页、最近新材料、常备材料、日报新闻分组 ----------
def ref_of(path, sem_pos):
    """页面里引用一篇笔记：在语义层路径表里的用下标，否则用路径。"""
    i = sem_pos.get(path)
    return i if i is not None else path


def link_title(vault, link, cache):
    """主页里一条链接的显示标题。链接自带文字别名时用别名；指向某个标题时取那篇文章的标题
    （标题是网址或文件编号时用 Key Logic 的首句）；指向整篇时取文件名。"""
    alias = link["alias"]
    if alias and not re.fullmatch(r"[\d\-/. ]+", alias):
        return alias
    anchor = link["anchor"]
    if not anchor or anchor.startswith("^"):
        return os.path.basename(link["path"])[:-3]
    rows = cache.get(link["path"])
    if rows is None:
        try:
            text = Path(vault, link["path"]).read_text(encoding="utf-8", errors="ignore")
            rows = {units.obsidian_anchor(x["heading"]): x["title"] for x in units.split_daily(text) if x["heading"]}
        except OSError:
            rows = {}
        cache[link["path"]] = rows
    return rows.get(units.obsidian_anchor(anchor)) or units.anchor_title(anchor)


def homepage_block(data, e, vault, index, aspects, sem_pos, titles=None):
    titles = {} if titles is None else titles
    if not e["home"]:
        return None, set()
    try:
        text = Path(vault, e["home"]).read_text(encoding="utf-8", errors="ignore")
    except OSError:
        return None, set()
    parsed = units.parse_homepage(text, e["home"], index)
    linked, sections = set(), []
    for s in parsed["sections"]:
        if not s["links"]:
            continue
        aid, sub = section_aspect(s["path"], aspects)
        rows = []
        for l in s["links"]:
            if not l["path"]:
                continue
            linked.add((l["path"], units.obsidian_anchor(l["anchor"]) if l["anchor"] else None))
            day, ym = units.note_date(l["path"])
            rows.append((day or (ym or 0) * 100, l))
        rows.sort(key=lambda x: -x[0])
        latest = []
        for d, l in rows[:HOME_LINKS]:
            latest.append([ref_of(l["path"], sem_pos), link_title(vault, l, titles)[:70], d, l["anchor"][:160] if l["anchor"] else None])
        sections.append({"path": s["path"][-3:], "aspect": aid, "sub": sub, "n": len(s["links"]),
                         "resolved": len(rows), "last": rows[0][0] if rows else None, "links": latest})
    return {"links": parsed["links"], "sections": sections}, linked


def recent_block(data, e, sem_pos, linked, today):
    floor = int((today - datetime.timedelta(days=RECENT_DAYS)).strftime("%Y%m%d"))
    linked_paths = {p for p, _ in linked}
    rows = []
    for nid in e["sets"]["core"]:
        n = data["notes"][nid]
        if n["path"] == e["home"]:
            continue
        day, _ = units.note_date(n["path"])
        if day and floor <= day <= int(today.strftime("%Y%m%d")):
            rows.append((day, n["path"], n))
    rows.sort(key=lambda x: (-x[0], x[1]))
    items = [[ref_of(p, sem_pos), d, 1 if p in linked_paths else 0, units.classify_unit(p), nid_in_folder]
             for d, p, n in rows[:RECENT_TOP] for nid_in_folder in [1 if data["by_path"][p] in e["sets"]["folder"] else 0]]
    return {"n": len(rows), "unlinked": sum(1 for _, p, _ in rows if p not in linked_paths), "items": items}


def _quarter_key(name):
    m = RE_QUARTER_DIR.match(name)
    if not m:
        return None
    if m.group(1):
        return (int(m.group(2)), int(m.group(1)))
    if m.group(3):
        return (int(m.group(3)), int(m.group(4)))
    return (int(m.group(5)) % 100, 0)


def standing_block(data, e, sem_pos):
    """常备材料：最新一季的电话会与纪要、最新年报、投资者日、专家访谈、自产研究。按目录规则取，不调用模型。"""
    notes = data["notes"]
    calls, reviews, annual, investor, experts, own = [], [], [], [], [], []
    for nid in e["sets"]["folder"]:
        n = notes[nid]
        p, low = n["path"], n["path"].lower()
        parts = p.split("/")
        q = next((k for k in (_quarter_key(x) for x in parts) if k), None)
        day, ym = units.note_date(p)
        stamp = day or (ym or 0) * 100 or (n["ym"] or 0) * 100
        if "/financial report" in low and q:
            if "/official/" in low and re.search(r"earnings call|management comment|q&a|transcript", low):
                calls.append((q, stamp, p))
            elif re.search(r"earnings review|earnings call review|review summary|sell side review", low):
                reviews.append((q, stamp, p))
        if re.search(r"/(10-k|20-f|annual reports?)/", low):
            annual.append((stamp, p))
        if re.search(r"/(investor day|cmd|\d{4} cmd|capital markets day)[^/]*/", low):
            investor.append((stamp, p))
        if re.search(r"/experts? ?(say|says|calls?)/|/expert ?calls?/", low):
            experts.append((stamp, p))
    for nid in e["sets"]["core"]:
        n = notes[nid]
        if n["src"] == "internal":
            day, ym = units.note_date(n["path"])
            own.append((day or (ym or 0) * 100 or (n["ym"] or 0) * 100, n["path"]))
    out = []

    def take(kind, rows, k):
        for row in sorted(rows, reverse=True)[:k]:
            out.append([kind, ref_of(row[-1], sem_pos), row[-2] if len(row) == 3 else row[0]])

    if calls:
        latest = max(q for q, _, _ in calls)
        take("call", [r for r in calls if r[0] == latest], 2)
    if reviews:
        latest = max(q for q, _, _ in reviews)
        take("review", [r for r in reviews if r[0] == latest], 2)
    take("annual", annual, 1)
    take("investor_day", investor, 1)
    take("expert", experts, 3)
    take("own", own, 3)
    return out


def news_groups(data, vault, roster, months_index):
    """日报里 Daily Company News 的正面、中性、负面分组：按公司按月计数，另留每家最近几条。这是定时任务的判断，不是手打标签。"""
    key_index = {e["key"]: k for k, e in enumerate(roster)}
    counts = collections.defaultdict(lambda: collections.defaultdict(collections.Counter))
    latest = collections.defaultdict(list)
    files = 0
    for n in data["notes"].values():
        p = n["path"]
        if "daily" not in p.casefold().split("/")[:-1]:
            continue
        day, ym = units.note_date(p)
        if not day or ym not in months_index:
            continue
        try:
            text = Path(vault, p).read_text(encoding="utf-8", errors="ignore")
        except OSError:
            continue
        m = NEWS_HEAD.search(text)
        if not m:
            continue
        files += 1
        nxt = re.search(r"^# (?!#)", text[m.end():], re.M)
        section = text[m.end():m.end() + nxt.start()] if nxt else text[m.end():]
        marks = [(g.start(), g.group(1).lower()[:3]) for g in NEWS_GROUP.finditer(section)]
        others = [h.start() for h in re.finditer(r"^## ", section, re.M)]
        for i, (start, group) in enumerate(marks):
            end = min([o for o in others if o > start] or [len(section)])
            for it in NEWS_ITEM.finditer(section[start:end]):
                key = canon_of_name(data, it.group(1).strip())
                k = key_index.get(key)
                if k is None:
                    continue
                counts[k][ym][group] += 1
                body = re.sub(r"==|\*\*|\[\[([^\]|]+\|)?([^\]]+)\]\]", lambda x: x.group(2) or "", it.group(2)).strip()
                latest[k].append([day, group, body[:80]])
    out = []
    for k in range(len(roster)):
        sparse = _sparse(months_index, counts.get(k, {}), ("pos", "neu", "neg"))
        rows = sorted(latest.get(k, []), key=lambda x: -x[0])[:NEWS_TOP]
        out.append({"series": sparse, "latest": rows})
    return out, files


# ---------- 写出 ----------
def write_note_sets(stage, roster):
    """三层笔记范围写进结构库的 company_notes 表，供 company 工具和 search / timeline 的 company 参数读取。
    company = 名册行号；tier 0 目录内、1 别处以它为主题、2 顺带提到。"""
    cx = sqlite3.connect(str(Path(stage) / "index.sqlite"))
    try:
        cx.execute("DROP TABLE IF EXISTS company_notes")
        cx.execute("CREATE TABLE company_notes(company INTEGER NOT NULL, note_id INTEGER NOT NULL, tier INTEGER NOT NULL, "
                   "PRIMARY KEY(company, note_id)) WITHOUT ROWID")
        rows = []
        for k, e in enumerate(roster):
            folder, core = e["sets"]["folder"], e["sets"]["core"]
            rows.extend((k, nid, 0 if nid in folder else 1 if nid in core else 2) for nid in e["sets"]["all"])
        cx.executemany("INSERT INTO company_notes VALUES (?,?,?)", rows)
        cx.commit()
        return len(rows)
    finally:
        cx.close()


def drop_note_sets(stage):
    path = Path(stage) / "index.sqlite"
    if not path.is_file():
        return
    cx = sqlite3.connect(str(path))
    try:
        cx.execute("DROP TABLE IF EXISTS company_notes")
        cx.commit()
    finally:
        cx.close()


def review_text(roster, info, data):
    """待确认公司.txt：模型判断出来的公司、可并入母公司的业务单元、登记过但被判断为不是公司的名字。"""
    df = lambda c: len(data["mentions"].get(c, ()))
    L = ["# 公司名册里需要你过目的项。要改动，写进库内 MetaLayer/config/companies.yaml（只需写改动），下一次结构重建生效。",
         "",
         "# 一、没有目录也没有登记、由模型判断为公司并进入默认清单的名字。不认可的写进 exclude。",
         "# 列：名字 | 提到它的笔记数 | 是否上市"]
    for e in sorted((e for e in roster if e["typed_by"] == "model"), key=lambda e: -e["mention_n"]):
        L.append(f"{e['name']} | {e['mention_n']} | {'未上市' if e['unlisted'] else '上市或未知'}")
    L += ["", "# 二、被判断为业务单元的名字。要把它的材料并入母公司，写进 units，例如 Alphabet: [Google Cloud]。",
          "# 列：业务单元 | 提到它的笔记数 | 母公司"]
    units_found = sorted(((c, t.split(":", 1)[1]) for c, t in info["other_types"].items() if t.startswith("unit:")), key=lambda x: -df(x[0]))
    for c, parent in units_found:
        L.append(f"{c} | {df(c)} | {parent}")
    L += ["", "# 三、在你的公司登记目录里、但被判断为不是公司的名字。要保留为公司，写进 include。",
          "# 列：名字 | 提到它的笔记数 | 判断结果"]
    cn = {"product": "产品或技术", "source": "信息来源", "investor": "投资机构", "person": "人物", "institution": "机构",
          "place": "地区", "other": "其他", "ambiguous": "指向不明", "unit": "业务单元", "policy": "政策"}
    in_roster = {e["key"] for e in roster}
    for c in sorted((c for c in info["registered"] if c in info["other_types"] and c not in in_roster and df(c) >= info["mention_min"]), key=lambda c: -df(c)):
        t = info["other_types"][c].split(":", 1)[0]
        L.append(f"{c} | {df(c)} | {cn.get(t, t)}")
    return "\n".join(L) + "\n"


# ---------- 组装 ----------
def _empty(v):
    return v is None or v is False or v == "" or (isinstance(v, (list, dict)) and not v)


def axis_directions(data, cache_root, model, embed=None):
    """内置语义维度的方向向量：{轴 id: 单位向量}。锚句向量读语义层留下的缓存，缺的才用 embed 取；取不到就没有这条轴。"""
    import semantic_axes
    sem = data["g"].get("semantic") or {}
    if not semantic_axes.available(sem):
        return {}
    wanted = {a["id"] for a in sem["axes"]["axes"]}
    cfg, _, _ = semantic_axes.resolve_config(None, log)
    cache = semantic_axes.AnchorCache(cache_root, model)

    def missing(texts):
        if embed is None:
            raise RuntimeError("anchor vectors are not cached")
        return embed(texts)
    out = {}
    for a in cfg["axes"]:
        if a["id"] not in wanted:
            continue
        try:
            pv, _ = cache.vectors(a["pos"], missing)
            nv = cache.vectors(a["neg"], missing)[0] if a["neg"] else None
            out[a["id"]] = semantic_axes.direction(pv, nv)[0]
        except Exception as exc:
            log(f"维度 {a['id']} 的方向取不到：{type(exc).__name__}: {str(exc)[:100]}")
    return out


def build(stage, cache_root=None, vault=None, typer=None, typing=True, today=None, companies_config=None, aspects_config=None, passages=None):
    """返回 (写进图的 companies, 名册, 结构数据, {"info", "vectors"})。
    passages：{"model", "dim", "embed_windows", "embed_anchors", "max_tokens", "max_seconds", "workers"}；None 时不算提及窗口（“别处提到它的句子”没有读数）。"""
    t0 = time.time()
    vault = vault or os.environ.get("METALAYER_VAULT")
    if not vault:
        raise RuntimeError("METALAYER_VAULT is required to read homepages and company notes")
    cfg, cfg_src, cfg_err = resolve_config("companies", vault, companies_config, merge=True)
    acfg, acfg_src, acfg_err = resolve_config("company_aspects", vault, aspects_config)
    aspects = aspects_of(acfg)
    data = load_data(stage)
    if typer is None:
        typer = Typer(cache_root, enabled=typing)
    roster, info = build_roster(data, cfg, vault, typer)
    months = month_axis(data)
    months_index = {m: i for i, m in enumerate(months)}
    sem_pos = {p: i for i, p in enumerate((data["g"].get("semantic") or {}).get("paths") or [])}
    names = data["g"].get("names") or []
    idx = {n: i for i, n in enumerate(names)}
    type_cn = {"product": "product", "person": "person", "institution": "institution", "investor": "institution",
               "place": "place", "policy": "institution", "source": "source"}
    types = {c: type_cn.get(t.split(":")[0], "") for c, t in info["other_types"].items()}
    for e in roster:
        types[e["key"]] = "company"
    for c in info["registered"]:
        types.setdefault(c, "company")
    index = units.NoteIndex([n["path"] for n in data["notes"].values()])
    today = today or datetime.date.today()
    last_day = max((units.note_date(n["path"])[0] or 0 for n in data["notes"].values()), default=0)
    if last_day and last_day <= int(today.strftime("%Y%m%d")):
        today = datetime.date(last_day // 10000, last_day // 100 % 100, last_day % 100)
    news, news_files = news_groups(data, vault, roster, months_index)
    manual_peers = {(canon_of_name(data, k) or k): v for k, v in (cfg.get("peers") or {}).items()}
    peer_rows = peers(roster, data, manual_peers)
    library = collections.Counter(n["ym"] for nid, n in data["notes"].items() if n["ym"] in months_index and data["per_note"].get(nid))
    rows, series, heat, theme_rows, home_rows, recent_rows, standing_rows, note_rows = [], [], [], [], [], [], [], []
    title_cache = {}
    for k, e in enumerate(roster):
        s = company_series(data, e, months_index)
        note_rows.append(note_sets(e, data, sem_pos))
        s["news"] = news[k]["series"]
        s["news_latest"] = news[k]["latest"]
        series.append(s)
        exclude = {e["key"], *e["units"]}
        heat.append(concept_heat(data, e, months, exclude, idx, types, HEAT_TOP if e["default"] else HEAT_TOP // 2))
        theme_rows.append(themes(data, e, sem_pos, months))
        home, linked = homepage_block(data, e, vault, index, aspects, sem_pos, title_cache)
        home_rows.append(home)
        recent_rows.append(recent_block(data, e, sem_pos, linked, today))
        standing_rows.append(standing_block(data, e, sem_pos))
        days = [units.note_date(data["notes"][nid]["path"])[0] for nid in e["sets"]["core"]]
        days = [d for d in days if d and d <= int(today.strftime("%Y%m%d"))]
        yms = [data["notes"][nid]["ym"] for nid in e["sets"]["all"] if data["notes"][nid]["ym"]]
        tier = e["tier"] if e["tier"] != "none" else ("other" if e["sets"]["folder"] else "none")
        row = {"name": e["name"], "concept": idx.get(e["key"]),
               "aliases": [a for a in e["aliases"] if a != e["name"]][:12], "ticker": e["ticker"],
               "sector": e["sector"], "tier": tier, "group": e["group"], "unlisted": bool(e["unlisted"]),
               "typed_by": e["typed_by"], "default": bool(e["default"]), "dirs": e["dirs"][:8], "single": e.get("single"),
               "src": dict(collections.Counter(data["notes"][nid]["src"] for nid in e["sets"]["core"]).most_common(6)),
               "home": ref_of(e["home"], sem_pos) if e["home"] else None,
               "n": [len(e["sets"]["folder"]), len(e["sets"]["core"]), len(e["sets"]["all"])],
               "mentions": e["mention_n"], "last": max(days) if days else (max(yms) if yms else None),
               "units": e["units"], "peers": peer_rows[k]}
        rows.append({key: v for key, v in row.items() if key in ("name", "n", "tier") or not _empty(v)})
    out = {"version": VERSION, "built": time.strftime("%Y-%m-%d %H:%M"),
           "params": {"folder_notes": info["folder_min"], "mentions": info["mention_min"], "recent_days": RECENT_DAYS,
                      "heat_half_life_months": 1, "as_of": int(today.strftime("%Y%m%d"))},
           "config": {"companies": {"source": cfg_src, "error": cfg_err}, "aspects": {"source": acfg_src, "error": acfg_err}},
           "aspects": [{"id": a["id"], "name": a["name"], "group": a["group"], "half_life_months": a["half_life_months"],
                        "sections": a["sections"], "questions": a["questions"],
                        "subaspects": [{"id": x["id"], "name": x["name"], "sections": x["sections"]} for x in a["subaspects"]]}
                       for a in aspects],
           "aspect_groups": acfg.get("groups") or [],
           "axes": axes_meta(data), "months": months, "totals": [library.get(m, 0) for m in months],
           "rows": rows, "series": series, "notes": note_rows, "concepts": heat, "themes": theme_rows, "homepage": home_rows,
           "recent": recent_rows, "standing": standing_rows,
           "stats": {"companies": len(rows), "default": sum(1 for r in rows if r.get("default")),
                     "by_type": dict(collections.Counter(r.get("typed_by") for r in rows)),
                     "news_files": news_files, "typing": typer.stats, "seconds": round(time.time() - t0, 1)}}
    out["passage"], vectors = None, None
    if passages is not None and out["axes"]:
        try:
            import company_windows
            directions = axis_directions(data, cache_root, passages.get("model", "voyage-context-4"), passages.get("embed_anchors"))
            if directions:
                out["passage"], vectors = company_windows.compute(
                    roster, data, vault, cache_root, months, directions, embed=passages.get("embed_windows"), model=passages.get("model", "voyage-context-4"),
                    exclude=cfg.get("passage_exclude") or (),
                    dim=int(passages.get("dim", 1024)), max_tokens=int(passages.get("max_tokens", 30_000_000)),
                    max_seconds=float(passages.get("max_seconds", company_windows.MAX_SECONDS)), workers=int(passages.get("workers", company_windows.WORKERS)), log=log)
                out["stats"]["passage"] = out["passage"]["stats"]
        except Exception as exc:                          # 提及窗口是增强项：算不出来时名册与其余统计照常
            log(f"提及窗口没有算出来：{type(exc).__name__}: {str(exc)[:160]}")
            out["passage"], vectors = None, None
    out["stats"]["seconds"] = round(time.time() - t0, 1)
    return out, roster, data, {"info": info, "vectors": vectors}


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--stage", default=os.environ.get("METALAYER_STRUCTURE_CACHE"))
    ap.add_argument("--cache-root", default=str(HERE.parent / ".cache"))
    ap.add_argument("--vault", default=os.environ.get("METALAYER_VAULT"))
    ap.add_argument("--config", default=os.environ.get("METALAYER_CONFIG"))
    ap.add_argument("--no-typing", action="store_true", help="不调用模型判断类型，只用目录、登记与已有缓存")
    ap.add_argument("--no-passages", action="store_true", help="不算提及窗口（别处提到公司的句子）")
    ap.add_argument("--passages-cached", action="store_true", help="提及窗口只用已有缓存，不调用 Voyage")
    ap.add_argument("--dry-run", action="store_true", help="只打印统计，不写 graph.json")
    a = ap.parse_args(argv)
    if not a.stage:
        ap.error("--stage or METALAYER_STRUCTURE_CACHE is required")
    typing = not a.no_typing and os.environ.get("METALAYER_COMPANY_TYPING", "1") != "0"
    passages = None if a.no_passages or os.environ.get("METALAYER_COMPANY_PASSAGES", "1") == "0" else {"model": "voyage-context-4", "dim": 1024}
    runtime = {}
    if a.config and Path(a.config).is_file():
        try:
            import yaml
            runtime = yaml.safe_load(Path(a.config).read_text(encoding="utf-8")) or {}
            company = runtime.get("company") or {}
            if company.get("enabled") is False:
                print(json.dumps({"company": {"status": "disabled"}}, ensure_ascii=False), flush=True)
                return
            if company.get("typing") is False:
                typing = False
            if company.get("passages") is False:
                passages = None
            elif passages is not None:
                emb = runtime.get("embedding") or {}
                passages.update(model=emb.get("model", "voyage-context-4"), dim=int(emb.get("dimension", 1024)),
                                max_tokens=int(company.get("passage_tokens_per_build", 30_000_000)))
                for key, name in (("max_seconds", "passage_seconds_per_build"), ("workers", "passage_workers")):
                    if company.get(name) is not None:
                        passages[key] = company[name]
        except Exception as exc:
            log(f"读取运行配置失败，按缺省值继续：{type(exc).__name__}")
    if passages is not None and not a.passages_cached:
        if not os.environ.get("VOYAGE_API_KEY"):
            try:
                sys.path.insert(0, str(HERE.parent / "server"))
                from metalayer_server import load_env
                load_env(runtime.get("env_file", "~/.config/metalayer-oss/env"))
            except Exception as exc:
                log(f"没有读到取向量的凭据：{type(exc).__name__}")
        holder = {}

        def client():                                      # 懒创建：全部命中缓存时不需要凭据
            if "vo" not in holder:
                import voyageai
                holder["vo"] = voyageai.Client()
            return holder["vo"]

        def embed_windows(texts):
            import company_windows
            return company_windows.voyage_windows(client(), passages["model"], passages["dim"])(texts)

        def embed_anchors(texts):
            import semantic_axes
            return semantic_axes.voyage_embedder(client(), passages["model"], passages["dim"])(texts)
        passages.update(embed_windows=embed_windows, embed_anchors=embed_anchors)
    stage = Path(a.stage).resolve()
    cache_root = Path(a.cache_root).expanduser().resolve()
    block, roster, data, extra = build(stage, cache_root, a.vault, typing=typing, passages=passages)
    info, vectors = extra["info"], extra["vectors"]
    size = len(json.dumps(block, ensure_ascii=False, separators=(",", ":")).encode("utf-8"))
    summary = {"status": "ok", **block["stats"], "bytes": size, "months": len(block["months"])}
    if not a.dry_run:
        if vectors is not None:
            import company_windows
            company_windows.save_vectors(cache_root, vectors, block["built"])
        summary["note_rows"] = write_note_sets(stage, roster)          # 先写笔记范围，再写图：图里有 companies 才会去读这张表
        path = stage / "graph.json"
        graph = json.loads(path.read_text(encoding="utf-8"))
        graph["companies"] = block
        tmp = path.with_name("graph.json.company-tmp")
        tmp.write_text(json.dumps(graph, ensure_ascii=False, separators=(",", ":")), encoding="utf-8")
        os.replace(tmp, path)
        try:
            out = Path(os.environ.get("METALAYER_STRUCTURE_DATA") or stage)
            out.mkdir(parents=True, exist_ok=True)
            (out / "待确认公司.txt").write_text(review_text(roster, info, data), encoding="utf-8")
        except OSError as exc:
            log(f"待确认清单没有写出：{type(exc).__name__}")
    print(json.dumps({"company": summary}, ensure_ascii=False), flush=True)


if __name__ == "__main__":
    main()
