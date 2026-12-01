"""公司阅读清单：一家公司的某个侧面先读什么（基础材料、近期进展），在这家公司的材料里问一句，以及各侧面各季度有多少材料。

做法（对所有公司相同，差别只来自各家公司自己的材料）：
1. 取材范围：公司目录内的笔记、别处以它为主题的笔记，加上别处笔记里提到它的段落和日报“公司新闻”里点到它的条目。
2. 拆成条目：独立笔记按一至三级标题分节，日更按文章；正文太短和只有提问的模板不要。
3. 候选：归类（用各家公司主页里手工挂的链接当样例）取前若干条，加上每句问句的搜索结果，加上常备材料；
   候选笔记里与问句最相近的几节都参加打分。
4. 打分：每条候选对每句问句取重排分。问句有两类：研究提纲的分析题，和按主页各小节实际内容写的问句；
   需求与供给两个侧面另有一句点名的问句，名字取自主页这个小节已挂的材料。两类各取最高两句的平均，相关度取高的一类。
5. 排序：相关度过门槛才入选（日报里的一句话新闻门槛更高）；得分 = 相关度 × 来源 × 新旧 × 篇幅；同系列留最新，同一事件留一手的一条，
   同一场活动的材料两份清单合计最多两条，一年以前的最多一条；已经出了业绩的季度，业绩前瞻不再列。

全部只读库。检索存储原有的 sqlite 连接由服务里的各个线程共用，不能同时使用：阅读清单另开一个只读连接，搜索与取向量都排队进行。
重排分、问句向量、算好的清单存在运行目录的 company-reading.sqlite；每日重排用量有上限。
"""
import collections
import copy
import datetime
import hashlib
import json
import os
import re
import sqlite3
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor

import numpy as np

HERE = os.path.dirname(os.path.abspath(__file__))
SCRIPTS = os.path.join(os.path.dirname(HERE), "scripts")
for _p in (HERE, SCRIPTS):
    if _p not in sys.path:
        sys.path.insert(0, _p)
import company_layer as layer                     # noqa: E402
import company_units as units                     # noqa: E402
from note_relations import series_key             # noqa: E402
from rerank_cache import RerankCache              # noqa: E402
from excludes import Matcher, note_path
from rerank_models import configured_model        # noqa: E402

RULES = "reading-1.1"
SEARCH_TRIES = 3            # 取材或排序规则改了就升：算好的清单随之作废
EVIDENCE_CHARS = 1200            # 交给重排模型的正文长度
MIN_BODY = 150                   # 正文不足这么多字的条目不要
LONG_UNIT = 4000                 # 没有下级标题的长条目按取向量时的分段切开
TAU, TAU_RECENT = 0.50, 0.45     # 相关度门槛：基础材料、近期进展
TAU_NEWS = 0.60                  # 日报里的一句话新闻信息量小，相关度要更高才列
TRUST_P, TRUST_TAU, TRUST_TAU_RECENT = 0.8, 0.45, 0.38     # 本公司挂过的链接够多时，归类把握高的条目门槛放低
REFERENCE_RERANK = "rerank-3"    # 这几个门槛与下面的 RELMAX 按这个重排模型调定；换用别的模型时按过线比例换算（thresholds）
CALIBRATION_MIN, CALIBRATION_MAX = 100, 500     # 换算门槛用的样本对数：不足下限时暂用原值
TRY_LISTS = 3                    # 比较两个重排模型时重算近期的几份清单
TRUST_LINKS, TRUST_LINKS_ASPECT = 30, 5
FLOOR = 0.3                      # 新旧打折的下限
MIN_ITEMS = 3                    # 不足这么多条标为材料不足
SEARCH_LIMIT, CLASSIFY_TOP, PER_NOTE, FIN_TOP, PER_EVENT = 30, 60, 4, 60, 2
CAP, BATCH, KEEP, RELMAX = 150, 50, 8, 0.9
RECENT_DAYS, STANDING_DAYS, FIN_DAYS = 90, 400, 200
FIN_HALF_LIFE = 6
QUESTION_HALF_LIFE = 12
EVENT_ASPECTS = {"mna", "governance", "risk"}
MIN_LINKS, MIN_LINK_COMPANIES = 20, 3           # 一个侧面的手工链接够多、涉及的公司够多，才用归类
OWN_WEIGHT, SIMILARITY_POWER = 3.0, 4.0
TOKENS_PER_PAIR = 600            # 估算用量时每对按这么多 token
SOURCE_W = {"primary": 1.0, "expert": 1.0, "internal": 1.0, "sellside": 0.95, "indep": 0.9, "arxiv": 0.9, "update": 0.8, "unknown": 0.9, "diary": 0.6}
PRIMARY_RANK = {"primary": 3, "expert": 2, "internal": 2, "sellside": 2, "indep": 1, "arxiv": 1, "unknown": 1, "update": 0, "diary": 0}
SRC_CN = {"sellside": "卖方", "primary": "一手", "expert": "专家", "indep": "独立媒体", "internal": "内部", "update": "日更", "diary": "日记", "arxiv": "论文", "unknown": "未识别"}
WHERE_CN = {"folder": "目录内", "core": "别处以它为主题", "mention": "别处提到它的段落", "news": "日报的公司新闻"}
DEFAULT_EXCLUDE = ()

RE_HEAD = re.compile(r"^(#{1,3})[ \t]+(.*?)[ \t]*$", re.M)
RE_ANY_HEAD = re.compile(r"^(#{1,6})[ \t]+(.*?)[ \t]*$", re.M)
RE_CJK = re.compile(r"[一-鿿]")
RE_FIN_DIR = re.compile(r"/financial reports?/", re.I)
RE_ANNUAL = re.compile(r"10-?k|annual report|年报|年度报告", re.I)
RE_INVESTOR_DAY = re.compile(r"investor day|analyst day|capital markets day|\bcmd\b|投资者日|资本市场日", re.I)
RE_STANDING = re.compile(r"/(events?|investor day|analyst day|10-?k|annual reports?|agm)/|/financial reports?/official/", re.I)
RE_SELLSIDE_NAME = re.compile(r"sell[ -]?side", re.I)
RE_NEWS_HEAD = re.compile(r"^# Daily Company News[ \t]*$", re.M)
RE_NEWS_ITEM = re.compile(r"^- \*\*\[\[([^\]|]+)(?:\|([^\]]+))?\]\]\*\*")
RE_LINK = re.compile(r"\[\[([^\]|#]+)(?:#[^\]|]*)?(?:\|[^\]]*)?\]\]")
RE_PREVIEW = re.compile(r"preview|前瞻|预览", re.I)
RE_RESULTS = re.compile(r"earnings (release|review|call)|financial statements|sell[ -]?side review|业绩|财报", re.I)
RE_QUARTER = re.compile(r"(?<![A-Za-z0-9])F?([1-4]Q\d{2})(?![0-9])", re.I)
RE_SAFE_HARBOR = re.compile(r"forward-looking statements?|safe harbor|前瞻性陈述|前瞻性声明", re.I)
RE_TICKER = re.compile(r"^[A-Z]{1,5}(\.[A-Z]{1,2})?$|^\d{4,6}\.(TW|HK|T|SS|SZ|KS)$")


class ReadingError(ValueError):
    pass


# ---------- 文字 ----------
def body_chars(text):
    t = re.sub(r"^#{1,6}[ \t].*$", "", text, flags=re.M)
    t = re.sub(r"!\[\[[^\]]*\]\]|!\[[^\]]*\]\([^)]*\)", "", t)
    t = re.sub(r"\[\[([^\]|]*\|)?([^\]]*)\]\]", r"\2", t)
    t = re.sub(r"\[([^\]]*)\]\([^)]*\)", r"\1", t)
    return len(re.sub(r"\s+", "", t))


def question_share(text):
    lines = [l.strip() for l in text.splitlines() if len(l.strip()) > 8 and not l.lstrip().startswith("#")]
    if len(lines) < 4:
        return 0.0
    return sum(1 for l in lines if l.rstrip("*_ ").endswith(("?", "？"))) / len(lines)


def sections(text):
    """按一至三级标题分节；正文不足 MIN_BODY 字的节并进后一节，标题用后一节的。返回 [(标题或 None, 起, 止)]。"""
    body, offset = units.strip_frontmatter(text)
    heads = [(m.start() + offset, m.group(2).strip()) for m in RE_HEAD.finditer(body)]
    cuts = [(offset, None)] + heads if not heads or heads[0][0] > offset + 40 else heads
    raw = []
    for k, (start, head) in enumerate(cuts):
        end = cuts[k + 1][0] if k + 1 < len(cuts) else len(text)
        raw.append((head, start, end))
    out, pending = [], None
    for head, start, end in raw:
        begin = pending if pending is not None else start
        if body_chars(text[begin:end]) < MIN_BODY:
            pending = begin
            continue
        out.append([head, begin, end])
        pending = None
    if pending is not None and out:
        out[-1][2] = raw[-1][2]
    return [(h, a, b) for h, a, b in out]


def split_long(text, head, a, b, starts):
    """没有下级结构的长条目按取向量时的分段切开，小节名取最近的上级标题。返回 [(标题, 起, 止)]。"""
    if b - a <= LONG_UNIT:
        return [(head, a, b)]
    cuts = sorted({int(s) for s in starts if s is not None and a < s < b})
    if not cuts:
        return [(head, a, b)]
    parts, cur = [], a
    for e in cuts + [b]:
        if e - cur >= 1500 or e == b:
            parts.append((cur, e))
            cur = e
    if len(parts) >= 2 and parts[-1][1] - parts[-1][0] < 600:
        last = parts.pop()
        parts[-1] = (parts[-1][0], last[1])
    inner = [(m.start() + a, m.group(2).strip()) for m in RE_ANY_HEAD.finditer(text[a:b])]
    out = []
    for s, e in parts:
        near = [h for pos, h in inner if pos <= s + 200]
        out.append((near[-1] if near else head, s, e))
    return out


def evidence(u):
    """交给重排模型的文字：标题、所在小节、正文开头。与问句无关，所以分数可以缓存。"""
    head = units.heading_title(u["heading"]) if u["heading"] else ""
    body = u["text"]
    if u["heading"] and body.lstrip().startswith("#"):
        body = body.split("\n", 1)[1] if "\n" in body else ""
    body = re.sub(r"!\[\[[^\]]*\]\]|!\[[^\]]*\]\([^)]*\)", "", body)
    if RE_SAFE_HARBOR.search(body[:3000]):                       # 电话会开场的免责声明不是内容：整段去掉，从正文讲起
        parts = re.split(r"\n\s*\n|\n(?=[-*] )", body)
        kept = [x for x in parts if not RE_SAFE_HARBOR.search(x)]
        if kept and len("".join(kept)) >= MIN_BODY:
            body = "\n\n".join(kept)
    body = re.sub(r"\n{3,}", "\n\n", body).strip()
    title = u["note_title"] if not u["daily"] else (u["title"] or u["note_title"])
    lines = [f"标题：{title}"]
    if u.get("part"):
        lines.append(f"（这篇笔记较长，这是第 {u['part'][0]} 段，共 {u['part'][1]} 段）")
    if head and head != title:
        lines.append(f"小节：{head[:120]}")
    return "\n".join(lines) + "\n" + body[:EVIDENCE_CHARS]


def mentions(text, names):
    """文字里有没有提到这家公司：英文按整词且首字母大写（名字本身以小写开头的按原样），中文按子串。"""
    for a in names:
        a = (a or "").strip()
        if len(a) < 2:
            continue
        if RE_CJK.search(a):
            if a in text:
                return True
            continue
        for m in re.finditer(r"(?<![A-Za-z0-9])" + re.escape(a) + r"(?![A-Za-z0-9])", text, re.I):
            t = m.group(0)
            if t[:1].isupper() or t[:1].isdigit() or t == a:
                return True
    return False


def unit_vector(v):
    n = float(np.linalg.norm(v))
    return v / n if n > 0 else v


def span_vector(chunks, span=None):
    """条目向量：与条目范围重叠的分段向量按重叠字数加权平均；范围里没有分段时退回整篇的平均。"""
    vecs = chunks["vecs"]
    if not len(vecs):
        return None
    if span is None:
        return unit_vector(vecs.mean(axis=0))
    a, b = span
    w = np.zeros(len(vecs), np.float64)
    for i, (s, e) in enumerate(zip(chunks["starts"], chunks["ends"])):
        if s is None or s < 0:
            continue
        w[i] = max(0, min(b, e) - max(a, s))
    if w.sum() <= 0:
        return unit_vector(vecs.mean(axis=0))
    return unit_vector((vecs * (w / w.sum())[:, None]).sum(axis=0).astype(np.float32))


def day_of(u):
    return u["day"] or ((u["ym"] * 100 + 15) if u["ym"] else 0)


def as_date(day):
    """YYYYMMDD → 日期；只有年月（日为 00）或日子写错时，取当月里最接近的一天。"""
    y, m, d = day // 10000, min(12, max(1, day // 100 % 100)), day % 100
    last = (datetime.date(y + (m == 12), m % 12 + 1, 1) - datetime.timedelta(days=1)).day
    return datetime.date(y, m, min(last, max(1, d)))


def days_apart(a, b):
    """两个 YYYYMMDD 相差几天；有一个没有日期时返回 None。"""
    if not a or not b:
        return None
    return abs((as_date(a) - as_date(b)).days)


def recency(day, half_life, today, floor=FLOOR):
    if not day:
        return floor
    age = max(0.0, (today - as_date(day)).days / 30.44)
    return max(floor, 0.5 ** (age / half_life))


def depth(u):
    """篇幅的权重，按整篇笔记（日更按单篇文章）的长度：不足 1,000 字打六折，6,000 字以上不再加分。"""
    return 0.6 + 0.4 * min(1.0, max(0.0, (u["note_chars"] - 1000) / 5000))


def top_two(per_question):
    """一类问句的得分 = 这一类里最高两句的平均。per_question: [问句数, 条目数]。"""
    m = np.asarray(per_question, np.float64)
    if m.shape[0] >= 2:
        return np.sort(m, axis=0)[-2:].mean(axis=0)
    return m[0]


def combine(per_question, groups):
    """相关度 = 两类问句各自的得分里高的那一个。groups: 每句问句属于哪一类（0 研究提纲的分析题，1 按主页挂法写的问句）。"""
    m = np.asarray(per_question, np.float64)
    parts = [m[[k for k, g in enumerate(groups) if g == x]] for x in sorted(set(groups))]
    return np.max([top_two(p) for p in parts if len(p)], axis=0)


# ---------- 检索存储：阅读清单自己的只读连接 ----------
def private_view(store):
    """检索存储的副本：向量库的连接共用，sqlite 另开一个只读连接。存储不是建在文件上的（测试用的替身）返回 None，调用方直接用原来的存储。
    原有的连接由服务里的各个线程共用，几个线程同时用它会报错，或者取回残缺的记录。"""
    path = os.path.join(getattr(store, "dir", None) or "", "meta.sqlite")
    if not getattr(store, "dir", None) or not os.path.isfile(path):
        return None
    cx = sqlite3.connect(path, check_same_thread=False, timeout=30)
    cx.execute("PRAGMA query_only=ON")
    view = copy.copy(store)
    view.cx, view.lock = cx, threading.RLock()
    return view


def bind(retriever, view):
    """让检索器读这个副本：检索器本身是同一个对象的浅拷贝，算法与配置不变。"""
    rt = copy.copy(retriever)
    rt.store = view
    if hasattr(rt, "_text_cache"):
        rt._text_cache = {}
    return rt


# ---------- 向量：从检索存储取 ----------
def chunk_vectors(store, paths, workers=4):
    """多篇笔记的分段向量。返回 {路径: {"id", "hash", "idx", "starts", "ends", "vecs"}}；没有索引的笔记不在结果里。"""
    paths = list(dict.fromkeys(paths))
    notes = {}
    for i in range(0, len(paths), 400):
        part = paths[i:i + 400]
        for nid, path, h in store.cx.execute(f"SELECT id, path, content_hash FROM notes WHERE path IN ({','.join('?' * len(part))})", part):
            notes[nid] = (path, h)
    if not notes:
        return {}
    rows = collections.defaultdict(list)
    ids = list(notes)
    for i in range(0, len(ids), 400):
        part = ids[i:i + 400]
        for cid, nid, idx, start, end in store.cx.execute(
                f"SELECT id, note_id, idx, start, end FROM chunks WHERE note_id IN ({','.join('?' * len(part))}) ORDER BY note_id, idx", part):
            rows[nid].append((cid, idx, start, end))
    got = {}
    if hasattr(store, "q") and hasattr(store, "coll"):                     # Qdrant：按分段编号成批取
        all_ids = [r[0] for rs in rows.values() for r in rs]
        batches = [all_ids[i:i + 1000] for i in range(0, len(all_ids), 1000)]

        def fetch(batch):
            return [(int(p.id), p.vector) for p in store.q.retrieve(store.coll, ids=batch, with_vectors=True, with_payload=False)]
        if len(batches) > 1:
            with ThreadPoolExecutor(max_workers=workers) as pool:
                for part in pool.map(fetch, batches):
                    got.update(part)
        elif batches:
            got.update(fetch(batches[0]))
    else:
        for nid in ids:
            meta, mat = store.note_chunk_vectors(nid)
            for (cid, _, _, _), v in zip(meta, mat):
                got[int(cid)] = v
    out = {}
    for nid, rs in rows.items():
        rs = [r for r in rs if r[0] in got]
        if not rs:
            continue
        m = np.asarray([got[r[0]] for r in rs], np.float32)
        m /= np.maximum(np.linalg.norm(m, axis=1, keepdims=True), 1e-9)
        path, h = notes[nid]
        out[path] = {"id": nid, "hash": h, "idx": [r[1] for r in rs], "starts": [r[2] for r in rs], "ends": [r[3] for r in rs], "vecs": m}
    return out


def chunk_ids(path, chunks, span):
    """条目覆盖的分段编号，写法与 search 返回的 chunk_id 相同，可传给 search 的 seen_chunk_ids。"""
    prefix = hashlib.blake2b((path + "\0" + chunks["hash"]).encode(), digest_size=12).hexdigest()
    out = []
    for idx, s, e in zip(chunks["idx"], chunks["starts"], chunks["ends"]):
        if s is None:
            continue
        if span is None or max(0, min(span[1], e) - max(span[0], s)) / max(1, e - s) > 0.5:
            out.append(f"{prefix}:{idx}")
    return out


# ---------- 归类 ----------
def train(items, target, target_mean, means):
    """给目标公司训练归类器：全部公司的手工链接，按公司之间有多像加权，自己的链接加重。没有可用的样例或缺少依赖时返回 None。"""
    try:
        from sklearn.linear_model import LogisticRegression
    except Exception:
        return None
    sims = {c: float(unit_vector(m) @ unit_vector(target_mean)) for c, m in means.items() if m is not None}
    others = [s for c, s in sims.items() if c != target]
    lo, hi = (min(others), max(others)) if others else (0.0, 1.0)
    X, y, w = [], [], []
    for it in items:
        c = it["company"]
        if c != target and c not in sims:
            continue
        m = target_mean if c == target else means[c]
        weight = OWN_WEIGHT if c == target else 0.05 + ((sims[c] - lo) / (hi - lo + 1e-9)) ** SIMILARITY_POWER
        for a in it["aspects"]:
            X.append(unit_vector(it["vec"] - m)); y.append(a); w.append(weight)
    if len(set(y)) < 2:
        return None
    clf = LogisticRegression(C=0.3, max_iter=3000, class_weight="balanced")
    clf.fit(np.asarray(X) * 10.0, y, sample_weight=np.asarray(w))
    return clf


def probabilities(clf, V, mean):
    X = np.asarray([unit_vector(v - mean) for v in V]) * 10.0
    return list(clf.classes_), clf.predict_proba(X)


# ---------- 门槛与重排模型 ----------
def reference_values():
    """调定门槛的模型（REFERENCE_RERANK）用的各门槛。"""
    return {"tau": TAU, "tau_recent": TAU_RECENT, "tau_news": TAU_NEWS, "trust_tau": TRUST_TAU, "trust_tau_recent": TRUST_TAU_RECENT, "relmax": RELMAX}


def values_fp(values):
    return hashlib.sha256(json.dumps(sorted((k, round(float(v), 4)) for k, v in values.items())).encode()).hexdigest()[:12]


def map_threshold(ref, new, tau):
    """新模型的门槛：让同一批样本里过线的对数与参照模型在 tau 下相同。两组分数各自排序后按名次逐点对应，
    tau 落在参照分数的哪两个名次之间，就取新分数同样两个名次之间的同一位置（分数有空档时不会落进空档）。"""
    r, s = np.sort(np.asarray(ref, float)), np.sort(np.asarray(new, float))
    j = int(np.searchsorted(r, tau, side="left"))               # 参照分数低于 tau 的对数
    if j == 0:
        return float(tau + (s[0] - r[0]))
    if j >= len(r):
        return float(tau + (s[-1] - r[-1]))
    lo, hi = r[j - 1], r[j]
    w = 1.0 if hi == lo else (tau - lo) / (hi - lo)
    return float(s[j - 1] + w * (s[j] - s[j - 1]))


def order_agreement(pairs, a, b):
    """同一句问句下两条材料谁排前面，两组分数判断一致的比例；返回 (比例或 None, 比较了几对)。"""
    by_q = collections.defaultdict(list)
    for (q, _), x, y in zip(pairs, a, b):
        by_q[q].append((float(x), float(y)))
    agree = total = 0
    for rows in by_q.values():
        for i in range(len(rows)):
            for j in range(i + 1, len(rows)):
                dx, dy = rows[i][0] - rows[j][0], rows[i][1] - rows[j][1]
                if dx == 0 or dy == 0:
                    continue
                total += 1
                agree += (dx > 0) == (dy > 0)
    return (round(agree / total, 4) if total else None), total


def compare_scores(pairs, a, b, va, vb):
    """同一批样本上两组分数的差别。va / vb：两边各自的门槛。"""
    a, b = np.asarray(a, float), np.asarray(b, float)
    pa, pb_raw, pb = a >= va["tau"], b >= va["tau"], b >= vb["tau"]
    agree, n_order = order_agreement(pairs, a, b)
    return {"pairs": int(len(a)), "mean_diff": round(float(np.mean(np.abs(a - b))), 4), "mean_from": round(float(a.mean()), 4), "mean_to": round(float(b.mean()), 4),
            "pass_from": round(float(pa.mean()), 4), "pass_to_same_tau": round(float(pb_raw.mean()), 4), "pass_to": round(float(pb.mean()), 4),
            "flip_same_tau": round(float(np.mean(pa != pb_raw)), 4), "flip": round(float(np.mean(pa != pb)), 4),
            "order_agreement": agree, "order_pairs": n_order}


def list_diff(a_items, b_items):
    """两份清单的差别：相同几条、新进的与出去的（标题）。"""
    def key(x):
        return (x["path"], x.get("heading"))

    def title(x):
        return ((x.get("title") or "") + (f" · {x['section']}" if x.get("section") else ""))[:80]
    ka, kb = {key(x) for x in a_items}, {key(x) for x in b_items}
    return {"same": len(ka & kb), "from": len(a_items), "to": len(b_items),
            "entered": [title(x) for x in b_items if key(x) not in ka], "left": [title(x) for x in a_items if key(x) not in kb]}


def pct(x):
    return f"{x * 100:.1f}%"


# ---------- 服务 ----------
class ReadingService:
    def __init__(self, cfg, store, retriever, indexer, data_dir, axis=None, log=print, today=None, loader=None, models=None):
        self.cfg, self.store, self.rt, self.ix, self.axis, self.log = cfg, store, retriever, indexer, axis, log
        index_scope = cfg.get("index") or {}
        self.note_scope = Matcher(index_scope.get("include") or ["**/*.md"], index_scope.get("exclude"))
        self.vault = os.path.expanduser(cfg.get("vault_path") or "")
        c = cfg.get("company") or {}
        self.enabled = c.get("reading", True) is not False
        self.daily_tokens = int(c.get("rerank_daily_tokens", 5_000_000))
        self.wait_seconds = float(c.get("reading_wait_seconds", 45))
        self.models = models                                     # 在用的重排模型（rerank_models.RerankModels）；没有时用运行配置里的
        self._configured = configured_model(cfg)
        self.cache = RerankCache(os.path.join(os.path.expanduser(data_dir), "company-reading.sqlite"), model=self.model)
        self._today = today                                      # 测试时固定日期
        self._loader = loader                                    # 测试时注入结构快照
        self._lock = threading.RLock()
        self._jobs = {}
        self._units = collections.OrderedDict()                  # (公司, 快照) → 条目
        self._labels = None                                      # (快照, 样例)
        self._config = None
        self._pool = ThreadPoolExecutor(max_workers=4)
        self.last_error = None
        self._io = threading.RLock()                             # 读检索存储的操作排队：同一个连接不能同时使用
        view = private_view(store)
        self.view = view if view is not None else store
        self.search_rt = bind(retriever, view) if view is not None else retriever
        self._cal_lock = threading.RLock()                       # 同一时间只换算一个模型的门槛
        if models is not None:
            models.subscribe("switch", self.on_switch)
            models.subscribe("try", self.on_try)

    @property
    def model(self):
        """在用的重排模型。一次计算开头取一次并一路传下去，计算中途换了模型也不混用。"""
        return self.models.model() if self.models is not None else self._configured

    # ---------- 环境 ----------
    def today(self):
        return self._today or datetime.date.today()

    def data(self):
        if self._loader is not None:
            return self._loader()
        import brief
        return brief.load()

    def read(self, path):
        resolved = note_path(self.vault, path, self.note_scope)
        if resolved is None:
            raise FileNotFoundError("Note is unavailable in the configured scope")
        with open(resolved, encoding="utf-8", errors="ignore") as f:
            return f.read()

    def config(self):
        """侧面配置与公司配置；库内文件改了就重读。"""
        stamp = []
        for name in ("company_aspects", "companies"):
            for p in (os.path.join(self.vault, "MetaLayer", "config", f"{name}.yaml"), os.path.join(SCRIPTS, f"{name}.default.yaml")):
                try:
                    st = os.stat(p)
                    stamp.append((p, st.st_mtime_ns, st.st_size))
                except OSError:
                    stamp.append((p, None, None))
        with self._lock:
            if self._config is not None and self._config[0] == stamp:
                return self._config[1]
        raw, _, _ = layer.resolve_config("company_aspects", self.vault or None)
        aspects = []
        for a, src in zip(layer.aspects_of(raw), raw.get("aspects") or []):
            filed = [str(q) for q in src.get("questions_filed") or []]
            n = len(a["questions"]) + len(filed)
            search = [k for k in (src.get("search") or []) if type(k) is int and 0 <= k < n] or list(range(min(3, n)))
            aspects.append({**a, "questions_filed": filed, "search": search, "search_zh": src.get("search_zh"), "named": src.get("named")})
        companies, _, _ = layer.resolve_config("companies", self.vault or None, merge=True)
        exclude = tuple(str(x).rstrip("/") + "/" for x in (companies.get("material_exclude") if companies.get("material_exclude") is not None else DEFAULT_EXCLUDE))
        out = {"aspects": aspects, "exclude": exclude, "fingerprint": hashlib.sha256(json.dumps([stamp, RULES], default=str).encode()).hexdigest()[:16]}
        with self._lock:
            self._config = (stamp, out)
        return out

    # ---------- 公司 ----------
    def company(self, data, name):
        import company_api
        b = company_api._require(data)
        k, cand = company_api.resolve(data, name)
        if k is None:
            return None, company_api.not_found(data, b, name, cand)
        row = b["rows"][k]
        names = [row["name"]] + list(row.get("aliases") or []) + ([row["ticker"]] if row.get("ticker") else [])
        notes = data["notes"]
        tiers = {}
        for nid, tier in (data.get("company_notes") or {}).get(k, ()):
            if nid in notes:
                tiers[notes[nid]["path"]] = tier
        home = company_api.note_ref(data, row.get("home"))
        return {"k": k, "row": row, "name": row["name"], "names": names, "tiers": tiers, "home": home,
                "dirs": [d.rstrip("/") + "/" for d in (row.get("dirs") or [])], "b": b}, None

    def dates(self, data):
        """没有写在文件名里的材料日期：先用结构层认定的月份，再用同目录有日期的笔记的中位月份（跨度不超过一年才用）。"""
        key = ("dates", data.get("snapshot_id"))
        with self._lock:
            hit = getattr(self, "_dates", None)
            if hit is not None and hit[0] == key:
                return hit[1], hit[2]
        sem = (data.get("g") or {}).get("semantic") or {}
        paths, ym = sem.get("paths") or [], (sem.get("axes") or {}).get("ym") or []
        months = {p: int(m) for p, m in zip(paths, ym) if m}
        known = collections.defaultdict(list)
        all_paths = [n["path"] for n in data["notes"].values()]
        for p in all_paths:
            m = units.note_date(p)[1] or months.get(p)
            if m:
                known[os.path.dirname(p)].append(m)
        inferred = {}
        for p in all_paths:
            if p in months or units.note_date(p)[1]:
                continue
            ms = sorted(known.get(os.path.dirname(p)) or [])
            if len(ms) >= 2 and ms[-1] - ms[0] <= 100:
                inferred[p] = ms[len(ms) // 2]
        with self._lock:
            self._dates = (key, months, inferred)
        return months, inferred

    def pool(self, co, exclude):
        """公司的主题笔记：目录内的全部保留；别处以它为主题的，要求标题里的公司名首字母大写。"""
        out = []
        for p, tier in co["tiers"].items():
            if tier > 1 or p == co["home"] or p.startswith(exclude):
                continue
            if tier == 0 or any(p.startswith(d) for d in co["dirs"]) or mentions(os.path.basename(p)[:-3], co["names"]):
                out.append(p)
        return sorted(out)

    # ---------- 条目 ----------
    def note_units(self, path, chunks, co, months, inferred):
        try:
            text = self.read(path)
        except OSError:
            return []
        day, ym = units.note_date(path)
        if not day and not ym:
            ym = months.get(path) or inferred.get(path)
        base = os.path.basename(path)[:-3]
        folder = co["tiers"].get(path) == 0 or any(path.startswith(d) for d in co["dirs"])
        tier = "folder" if folder else "core"
        fin = bool(RE_FIN_DIR.search("/" + path)) and folder
        out = []
        if units.is_daily(path):
            for p in units.split_daily(text):
                if p["kind"] == "pointer":
                    continue
                span = None if p["kind"] == "whole" else (p["start"], p["end"])
                body = text[span[0]:span[1]] if span else units.strip_frontmatter(text)[0]
                if body_chars(body) < MIN_BODY or question_share(body) >= 0.5:
                    continue
                out.append({"path": path, "heading": p["heading"], "title": p["title"] or base, "note_title": base, "span": span, "vec": span_vector(chunks, span),
                            "day": day, "ym": ym, "source": units.classify_unit(path, p["heading"]), "tier": tier, "chars": len(body), "daily": True, "text": body,
                            "note_chars": len(body), "fin": False, "part": None, "chunk_ids": chunk_ids(path, chunks, span)})
            return out
        source = "sellside" if RE_SELLSIDE_NAME.search(base) else units.classify_unit(path)
        note_chars = len(units.strip_frontmatter(text)[0])
        for head, a, b in sections(text):
            pieces = split_long(text, head, a, b, chunks["starts"])
            for k, (h, s, e) in enumerate(pieces):
                body = text[s:e]
                if body_chars(body) < MIN_BODY or question_share(body) >= 0.5:
                    continue
                out.append({"path": path, "heading": h, "title": base, "note_title": base, "span": (s, e), "vec": span_vector(chunks, (s, e)), "day": day, "ym": ym,
                            "source": source, "tier": tier, "chars": e - s, "daily": False, "text": body, "note_chars": note_chars, "fin": fin,
                            "part": (k + 1, len(pieces)) if len(pieces) > 1 else None, "chunk_ids": chunk_ids(path, chunks, (s, e))})
        return out

    def company_units(self, data, co, exclude):
        key = (co["name"], data.get("snapshot_id"), exclude)
        with self._lock:
            if key in self._units:
                self._units.move_to_end(key)
                return self._units[key]
        months, inferred = self.dates(data)
        paths = self.pool(co, exclude)
        with self._io:
            chunks = chunk_vectors(self.view, paths)
        out = []
        for p in paths:
            if p in chunks:
                out += [u for u in self.note_units(p, chunks[p], co, months, inferred) if u["vec"] is not None]
        by_note = collections.defaultdict(list)
        for i, u in enumerate(out):
            by_note[u["path"]].append(i)
        V = np.asarray([u["vec"] for u in out], np.float32) if out else np.zeros((0, 0), np.float32)
        pack = {"units": out, "by_note": dict(by_note), "V": V, "paths": paths, "notes": len(chunks)}
        with self._lock:
            self._units[key] = pack
            while len(self._units) > 3:
                self._units.popitem(last=False)
        return pack

    def news_units(self, data, co, floor):
        """日报“公司新闻”一段里点到这家公司的条目，每条单独成一个条目。"""
        link_names = {n.strip().lower() for n in co["names"] if n and n.strip()}
        out = []
        for n in data["notes"].values():
            p = n["path"]
            if "daily" not in p.casefold().split("/")[:-1]:
                continue
            day, _ = units.note_date(p)
            if not day or day < floor:
                continue
            try:
                text = self.read(p)
            except OSError:
                continue
            m = RE_NEWS_HEAD.search(text)
            if not m:
                continue
            nxt = re.search(r"^# (?!Daily Company News)", text[m.end():], re.M)
            seg = text[m.end():m.end() + nxt.start()] if nxt else text[m.end():]
            group, lines, k = None, seg.splitlines(), 0
            while k < len(lines):
                line = lines[k]
                g = re.match(r"^##[ \t]+(.*?)[ \t]*$", line)
                if g:
                    group = g.group(1).strip()
                b = RE_NEWS_ITEM.match(line)
                if b and ({b.group(1).strip().lower(), (b.group(2) or "").strip().lower()} & link_names):
                    block = [line]
                    k += 1
                    while k < len(lines) and (lines[k].startswith("  ") or not lines[k].strip()):
                        if lines[k].strip():
                            block.append(lines[k])
                        k += 1
                    body = "\n".join(block)
                    first = re.sub(r"==|\*\*|\[\[([^\]|]+\|)?([^\]]+)\]\]", lambda x: x.group(2) or "", block[0]).lstrip("- ").strip()
                    out.append({"path": p, "heading": group, "title": first[:60], "note_title": os.path.basename(p)[:-3], "span": None, "vec": None,
                                "day": day, "ym": day // 100, "source": "primary" if re.search(r"official|company IR|公司公告", body, re.I) else "indep",
                                "tier": "news", "chars": len(body), "daily": True, "text": body, "note_chars": len(body), "fin": False, "part": None, "chunk_ids": []})
                    continue
                k += 1
        return out

    # ---------- 样例（主页里手工挂的链接） ----------
    def labels(self, data, exclude):
        key = (data.get("snapshot_id"), exclude)
        with self._lock:
            if self._labels is not None and self._labels[0] == key:
                return self._labels[1]
        import company_api
        b = company_api._require(data)
        aspects = self.config()["aspects"]
        all_paths = [n["path"] for n in data["notes"].values()]
        index = units.NoteIndex(all_paths)
        found = collections.OrderedDict()
        homes = {}
        for k, row in enumerate(b["rows"]):
            home = company_api.note_ref(data, row.get("home"))
            if not home:
                continue
            try:
                text = self.read(home)
            except OSError:
                continue
            homes[row["name"]] = home
            for s in units.parse_homepage(text, home, index)["sections"]:
                if not s["links"]:
                    continue
                aid, sub = layer.section_aspect(s["path"], aspects)
                if not aid:
                    continue
                for l in s["links"]:
                    if not l["path"] or l["path"].startswith(exclude):
                        continue
                    anchor = l["anchor"] if l["anchor"] and not l["anchor"].startswith("^") else None
                    key_ = (row["name"], l["path"], units.obsidian_anchor(anchor) if anchor and units.is_daily(l["path"]) else None)
                    it = found.setdefault(key_, {"company": row["name"], "path": l["path"], "anchor": key_[2], "aspects": set(), "subs": set()})
                    it["aspects"].add(aid)
                    if sub:
                        it["subs"].add((aid, sub.split(" > ")[0].strip()))
        with self._io:
            chunks = chunk_vectors(self.view, [it["path"] for it in found.values()])
        daily = {}
        items = []
        for it in found.values():
            c = chunks.get(it["path"])
            if c is None:
                continue
            span, heading = None, None
            if it["anchor"]:
                if it["path"] not in daily:
                    try:
                        daily[it["path"]] = {units.obsidian_anchor(x["heading"]): x for x in units.split_daily(self.read(it["path"])) if x["heading"]}
                    except OSError:
                        daily[it["path"]] = {}
                hit = daily[it["path"]].get(it["anchor"])
                if hit is not None and hit["kind"] != "pointer":
                    span, heading = (hit["start"], hit["end"]), hit["heading"]
            v = span_vector(c, span)
            if v is None:
                continue
            items.append({**it, "span": span, "heading": heading, "vec": v})
        by_aspect = collections.defaultdict(set)
        count = collections.Counter()
        for it in items:
            for a in it["aspects"]:
                by_aspect[a].add(it["company"]); count[a] += 1
        usable = {a for a in count if count[a] >= MIN_LINKS and len(by_aspect[a]) >= MIN_LINK_COMPANIES}
        out = {"items": items, "usable": usable, "homes": homes}
        with self._lock:
            self._labels = (key, out)
        return out

    def company_mean(self, data, name, exclude, fallback):
        """一家公司全部主题笔记的平均向量（用每篇笔记的平均向量）；取不到时用它挂过的材料的平均。"""
        if self.axis is not None:
            try:
                co, _ = self.company(data, name)
                if co is not None:
                    paths = self.pool(co, exclude)
                    hit, vecs = self.axis.lookup(paths)
                    if len(hit) >= 5:
                        return vecs.mean(axis=0)
            except Exception:
                pass
        return np.mean(fallback, axis=0) if len(fallback) else None

    def classifier(self, data, co, pack, exclude):
        lab = self.labels(data, exclude)
        items = [dict(it, aspects=[a for a in it["aspects"] if a in lab["usable"]]) for it in lab["items"]]
        items = [it for it in items if it["aspects"]]
        own = [it for it in lab["items"] if it["company"] == co["name"]]
        info = {"links": len(own), "by_aspect": dict(collections.Counter(a for it in own for a in it["aspects"])),
                "subs": collections.Counter(s for it in own for s in it["subs"]), "classes": [], "available": False, "own": own}
        if not len(pack["V"]) or not items:
            return None, None, info
        mean = pack["V"].mean(axis=0)
        key = ("clf", co["name"], data.get("snapshot_id"), exclude)
        with self._lock:
            hit = getattr(self, "_clf", None)
            if hit is not None and hit[0] == key:
                classes, P = hit[1]
                info.update(classes=classes, available=True)
                return classes, P, info
        by_company = collections.defaultdict(list)
        for it in items:
            by_company[it["company"]].append(it["vec"])
        means = {c: self.company_mean(data, c, exclude, vs) for c, vs in by_company.items() if c != co["name"]}
        clf = train(items, co["name"], mean, means)
        if clf is None:
            return None, None, info
        classes, P = probabilities(clf, pack["V"], mean)
        with self._lock:
            self._clf = (key, (classes, P))
        info.update(classes=classes, available=True)
        return classes, P, info

    # ---------- 问句 ----------
    def names_for(self, data, co, aspect, own, exclude):
        """点名用的名字：主页这个小节已挂的材料里反复出现的其他公司；不足 3 家时，供给侧用最常一起被讨论的公司。"""
        rows = co["b"]["rows"]
        roster = {}
        for r in rows:
            for nm in [r["name"]] + list(r.get("aliases") or []):
                if nm and len(nm.strip()) >= 2 and not RE_TICKER.match(nm.strip()):
                    roster.setdefault(nm.strip().lower(), r["name"])
        cnt = collections.Counter()
        for it in own:
            if aspect not in it["aspects"]:
                continue
            try:
                text = self.read(it["path"])
            except OSError:
                continue
            body = text[it["span"][0]:it["span"][1]] if it.get("span") else units.strip_frontmatter(text)[0]
            base = os.path.basename(it["path"])[:-3]
            shown = evidence({"heading": it.get("heading"), "text": body, "note_title": base, "daily": units.is_daily(it["path"]),
                              "title": units.heading_title(it["heading"]) if it.get("heading") else base})
            for e in {roster.get(m.group(1).strip().lower()) for m in RE_LINK.finditer(shown)}:
                if e and e != co["name"]:
                    cnt[e] += 1
        picked = [e for e, n in sorted(cnt.items(), key=lambda x: (-x[1], x[0]))[:6] if n >= 2]      # 次数相同的按名字排，每次结果相同
        if len(picked) < 3 and aspect == "competition":
            picked = [rows[j]["name"] for j, _ in (co["row"].get("peers") or []) if 0 <= j < len(rows)][:5]
        return picked if len(picked) >= 3 else []

    def questions(self, data, co, a, own, exclude):
        """返回 (打分用的问句, 每句属于哪一类, 搜索用的问句, 点到的公司)。"""
        fill = lambda q: q.replace("{company}", co["name"])
        first, filed = [fill(q) for q in a["questions"]], [fill(q) for q in a.get("questions_filed") or []]
        both = first + filed
        named, names = None, []
        if a.get("named"):
            names = self.names_for(data, co, a["id"], own, exclude)
            if names:
                named = fill(a["named"].replace("{names}", ", ".join(names)))
        score_q, groups = [], []
        for q, g in [(q, 0) for q in first] + [(q, 1) for q in filed + ([named] if named else [])]:
            if q not in score_q:
                score_q.append(q); groups.append(g)
        search_q = [both[k] for k in a["search"] if k < len(both)] + ([named] if named else [])
        if a.get("search_zh"):
            search_q.append(fill(a["search_zh"]))
        return score_q, groups, list(dict.fromkeys(search_q)), names

    def query_vectors(self, texts):
        model = self.ix.model
        got = self.cache.query_vectors(model, texts)
        todo = [t for t in texts if t not in got]
        if todo:
            r = self.ix.vo.contextualized_embed(inputs=[[t] for t in todo], model=model, input_type="query", output_dimension=self.ix.dim)
            new = {t: np.asarray(res.embeddings[0], np.float32) for t, res in zip(todo, r.results)}
            self.cache.store_query_vectors(model, new)
            self.cache.add_usage(query_tokens=int(getattr(r, "total_tokens", 0) or 0))
            got.update(new)
        return np.asarray([unit_vector(got[t]) for t in texts], np.float32)

    # ---------- 重排 ----------
    def rerank(self, question, docs, stats, model=None):
        """各文档的相关度；已有的取缓存，没有的去打分。今日用量到上限时抛 ReadingError("budget")。"""
        model = model or self.model
        scores = self.cache.scores(question, docs, model)
        todo = [i for i, s in enumerate(scores) if s is None]
        for s in range(0, len(todo), 100):
            part = todo[s:s + 100]
            used = self.cache.usage()["tokens"]
            if self.daily_tokens and used + len(part) * TOKENS_PER_PAIR > self.daily_tokens:
                raise ReadingError("budget")
            batch = [docs[i] for i in part]
            r = None
            for attempt in range(4):
                try:
                    r = self.ix.vo.rerank(question, batch, model=model, top_k=len(batch))
                    break
                except Exception as exc:                       # 限流或瞬时网络错误，退避重试
                    if attempt == 3:
                        raise ReadingError(f"rerank_failed: {type(exc).__name__}: {str(exc)[:120]}") from None
                    time.sleep(2 ** attempt + 1)
            got = {x.index: float(x.relevance_score) for x in r.results}
            if set(got) != set(range(len(batch))):
                raise ReadingError("rerank_failed: incomplete scores")
            self.cache.store(question, batch, [got[k] for k in range(len(batch))], model)
            tokens = int(getattr(r, "total_tokens", 0) or 0)
            self.cache.add_usage(tokens=tokens, pairs=len(batch), requests=1)
            stats["new_pairs"] += len(batch); stats["new_tokens"] += tokens; stats["requests"] += 1
            for k, i in enumerate(part):
                scores[i] = got[k]
        stats["pairs"] += len(docs)
        return scores

    def relevance(self, questions, groups, docs, stats, model=None):
        if not docs:
            return []
        model = model or self.model
        if len(questions) > 1:
            per_q = list(self._pool.map(lambda q: self.rerank(q, docs, stats, model), questions))
        else:
            per_q = [self.rerank(questions[0], docs, stats, model)]
        return [float(x) for x in combine(per_q, groups)]

    def probe(self, model=None):
        """隔一段时间把这个模型留存的样本重打一遍，看它的分数有没有变。"""
        model = model or self.model
        if not self.cache.probe_due(model):
            return None
        sample = self.cache.probe_sample(model)
        pairs = []
        try:
            by_q = collections.defaultdict(list)
            for q, d, s in sample:
                by_q[q].append((d, s))
            for q, rows in by_q.items():
                r = self.ix.vo.rerank(q, [d for d, _ in rows], model=model, top_k=len(rows))
                self.cache.add_usage(tokens=int(getattr(r, "total_tokens", 0) or 0), pairs=len(rows), requests=1)
                new = {x.index: float(x.relevance_score) for x in r.results}
                pairs += [(s, new[k]) for k, (_, s) in enumerate(rows) if k in new]
        except Exception as exc:
            self.log(f"reading: 复核重排分没有做成：{type(exc).__name__}: {str(exc)[:100]}")
            return None
        shift, changed = self.cache.probe_done(pairs, model)
        self.log(f"reading: 复核 {model} 的重排分 {len(pairs)} 对，平均相差 {shift:.3f}" + ("，已换版本标记，旧分数作废" if changed else ""))
        return shift, changed

    # ---------- 门槛：按模型换算 ----------
    def known_thresholds(self, model, retry_uncalibrated=False):
        """不用打分就能给出的门槛：调定门槛的模型用原值；别的模型用已存且仍有效的换算结果；都没有时返回 None。
        retry_uncalibrated：样本不够、暂用原值的记录，在样本已够时视为没有（让 thresholds 重新换算）。"""
        ref = reference_values()
        if model == REFERENCE_RERANK:
            return {"model": model, "reference": REFERENCE_RERANK, "basis": "reference", "calibrated": False, "values": ref,
                    "reference_values": ref, "fp": values_fp(ref)}
        raw = self.cache.meta(f"thresholds:{model}")
        try:
            rec = json.loads(raw) if raw else None
        except ValueError:
            rec = None
        if not rec or rec.get("reference_values") != ref or rec.get("marker") != self.cache.marker_for(model) \
                or rec.get("reference_marker") != self.cache.marker_for(REFERENCE_RERANK):
            return None
        if retry_uncalibrated and not rec.get("calibrated") and len(self.calibration_pairs()) >= CALIBRATION_MIN:
            return None                                          # 样本够了：再试着换算
        return rec

    def thresholds(self, model):
        """这个模型的门槛；需要时现场换算（会调用重排接口），换算结果存进缓存。"""
        rec = self.known_thresholds(model, retry_uncalibrated=True)
        if rec is not None:
            return rec
        with self._cal_lock:
            rec = self.known_thresholds(model, retry_uncalibrated=True)
            if rec is None:
                rec = self.calibrate(model)
                self.cache.meta(f"thresholds:{model}", json.dumps(rec, ensure_ascii=False))
                self.log(f"reading: {model} 的门槛" + (f"已按 {REFERENCE_RERANK} 的过线比例换算：主门槛 {rec['reference_values']['tau']:.2f}→{rec['values']['tau']:.3f}，"
                                                     f"近期 {rec['reference_values']['tau_recent']:.2f}→{rec['values']['tau_recent']:.3f}（样本 {rec['sample']} 对，用量 {rec.get('tokens', 0)} token）"
                                                     if rec["calibrated"] else f"暂用 {REFERENCE_RERANK} 的原值（{rec['reason']}）"))
            return rec

    def calibration_pairs(self):
        """换算门槛与比较模型用的样本（问句, 证据文字）：取各模型留存的样本，调定门槛的模型的在前，顺序固定，最多 CALIBRATION_MAX 对。"""
        rows = sorted(self.cache.probe_rows(), key=lambda r: (r[3] != REFERENCE_RERANK, hashlib.blake2b((r[0] + "\0" + r[1]).encode("utf-8"), digest_size=8).hexdigest()))
        out, seen = [], set()
        for q, d, _, _ in rows:
            if (q, d) in seen:
                continue
            seen.add((q, d))
            out.append((q, d))
            if len(out) >= CALIBRATION_MAX:
                break
        return out

    def score_pairs(self, model, pairs, stats):
        """一批（问句, 证据文字）在某个模型下的分数，与 pairs 同序；先取缓存，没有的去打分（计入每日用量）。"""
        by_q = collections.OrderedDict()
        for q, d in pairs:
            by_q.setdefault(q, []).append(d)
        got = {}
        for q, scores in zip(by_q, self._pool.map(lambda q: self.rerank(q, by_q[q], stats, model), list(by_q))):
            for d, x in zip(by_q[q], scores):
                got[(q, d)] = float(x)
        return [got[p] for p in pairs]

    def calibrate(self, model):
        """同一批样本由调定门槛的模型与这个模型各打一遍分，按“过线的比例不变”换算各门槛。"""
        ref_values = reference_values()
        pairs = self.calibration_pairs()
        base = {"model": model, "reference": REFERENCE_RERANK, "basis": "calibrated", "reference_values": ref_values, "at": time.time(),
                "marker": self.cache.marker_for(model), "reference_marker": self.cache.marker_for(REFERENCE_RERANK), "sample": len(pairs)}
        if len(pairs) < CALIBRATION_MIN:
            return {**base, "calibrated": False, "values": ref_values, "fp": values_fp(ref_values),
                    "reason": f"留存的样本只有 {len(pairs)} 对，少于 {CALIBRATION_MIN} 对"}
        stats = {"pairs": 0, "new_pairs": 0, "new_tokens": 0, "requests": 0}
        ref = np.asarray(self.score_pairs(REFERENCE_RERANK, pairs, stats))
        new = np.asarray(self.score_pairs(model, pairs, stats))
        values = {k: round(map_threshold(ref, new, v), 4) for k, v in ref_values.items()}
        return {**base, "calibrated": True, "values": values, "fp": values_fp(values), "tokens": stats["new_tokens"],
                "agreement": compare_scores(pairs, ref, new, ref_values, values)}

    def thresholds_status(self, model=None):
        """status 里的门槛：不触发换算。"""
        model = model or self.model
        rec = self.known_thresholds(model)
        if rec is None:
            raw = self.cache.meta(f"thresholds:{model}")
            return {"model": model, "reference": REFERENCE_RERANK, "basis": "pending", "calibrated": False,
                    "reason": "下一次算清单或换用时换算" + ("（已存的换算结果过期）" if raw else "")}
        return {k: rec.get(k) for k in ("model", "reference", "basis", "calibrated", "values", "reference_values", "sample", "at", "reason", "tokens", "agreement")
                if rec.get(k) is not None}

    def on_switch(self, old, new):
        """换用之后马上换算新模型的门槛，免得下一次算清单时等它。"""
        if not self.enabled:
            return
        try:
            self.thresholds(new)
        except Exception as exc:
            self.log(f"reading: {new} 的门槛没有换算成（{type(exc).__name__}: {str(exc)[:120]}），下一次算清单时再试")

    def recent_list_keys(self, n=TRY_LISTS):
        """近 7 天算过的清单（公司, 侧面 id），新的在前。"""
        out, seen = [], set()
        for _, body in self.cache.recent_results():
            if body.get("view") != "reading" or body.get("mode") or not body.get("name") or not body.get("aspect_id"):
                continue
            k = (body["name"], body["aspect_id"])
            if k not in seen:
                seen.add(k)
                out.append(k)
            if len(out) >= n:
                break
        return out

    def on_try(self, current, cand):
        """只比较、不换用：同一批样本两个模型各打一遍分（各用各的门槛），近期算过的几份清单各算一遍。返回给 status.rerank.trial。"""
        if not self.enabled:
            return {"summary": f"{cand} 可以调用；阅读清单没有启用，没有比较分数与清单。", "tokens": 0}
        t0, before = time.time(), self.cache.usage()["tokens"]
        notes, state, sample, lists = [], "done", None, []
        try:
            th_a, th_b = self.thresholds(current), self.thresholds(cand)
            pairs = self.calibration_pairs()
            if len(pairs) >= CALIBRATION_MIN:
                stats = {"pairs": 0, "new_pairs": 0, "new_tokens": 0, "requests": 0}
                a, b = self.score_pairs(current, pairs, stats), self.score_pairs(cand, pairs, stats)
                sample = compare_scores(pairs, a, b, th_a["values"], th_b["values"])
            else:
                notes.append(f"留存的样本只有 {len(pairs)} 对，没有比较分数")
            keys = self.recent_list_keys()
            if not keys:
                notes.append("近 7 天没有算过清单，没有比较清单")
            data, cfg = (self.data(), self.config()) if keys else (None, None)
            for name, aid in keys:
                co, _ = self.company(data, name)
                a_cfg = next((x for x in cfg["aspects"] if x["id"] == aid), None)
                if co is None or a_cfg is None:
                    continue
                try:
                    A = self.compute_lists(data, co, a_cfg, cfg, 5, model=current)
                    B = self.compute_lists(data, co, a_cfg, cfg, 5, model=cand)
                except ReadingError as exc:
                    if str(exc) == "budget":
                        raise
                    notes.append(f"{co['name']} {a_cfg['name']} 的清单没有算成（{str(exc)[:80]}）")
                    continue
                if "budget" in (A.get("status"), B.get("status")):
                    state = "partial"
                    notes.append("今日重排用量到了上限，余下的清单没有比较")
                    break
                lists.append({"company": co["name"], "aspect": a_cfg["name"], "foundation": list_diff(A["foundation"], B["foundation"]),
                              "recent": list_diff(A["recent"], B["recent"])})
        except ReadingError as exc:
            if str(exc) != "budget":
                raise
            state = "partial"
            notes.append("今日重排用量到了上限，比较没有做完")
        used = self.cache.usage()["tokens"] - before
        th_b = self.known_thresholds(cand)
        return {"state": state, "sample": sample, "thresholds_to": (th_b or {}).get("values"), "thresholds_to_calibrated": bool((th_b or {}).get("calibrated")),
                "lists": lists, "tokens": used, "seconds": round(time.time() - t0, 1), "notes": notes,
                "summary": self.try_summary(sample, lists, used, notes)}

    @staticmethod
    def try_summary(sample, lists, used, notes):
        parts = []
        if sample:
            parts.append(f"样本 {sample['pairs']} 对，分数平均差 {sample['mean_diff']:.3f}；按各自的门槛，过线判断不同的占 {pct(sample['flip'])}" +
                         (f"；同一问题下两条材料谁排前面，两个模型判断一致的占 {pct(sample['order_agreement'])}" if sample.get("order_agreement") is not None else "") + "。")
        if lists:
            f = [x["foundation"] for x in lists if x["foundation"]["from"]]
            r = [x["recent"] for x in lists if x["recent"]["from"]]
            text = f"重算 {len(lists)} 份清单"
            if f:
                text += f"：基础材料平均 {np.mean([x['same'] for x in f]):.1f} 条相同（每份 {max(x['from'] for x in f)} 条）"
            if r:
                text += f"，近期进展平均 {np.mean([x['same'] for x in r]):.1f} 条相同"
            parts.append(text + "。")
        parts += [n + "。" for n in notes]
        parts.append(f"用量 {used:,} token。")
        return "".join(parts)

    # ---------- 搜索 ----------
    def search(self, question, scope, date_after=None):
        """一次搜索。搜索排队进行；出错时隔一会儿再试，仍不成功才报错。"""
        for attempt in range(SEARCH_TRIES):
            try:
                with self._io:
                    r = self.search_rt.search(question, limit=SEARCH_LIMIT, per_note=1, granularity="block", rerank=False, max_chars=100000,
                                              allowed_paths=scope, date_after=date_after)
                return r.get("results") or []
            except Exception as exc:
                if attempt == SEARCH_TRIES - 1:
                    raise
                self.log(f"reading: 搜索出错，重试（{type(exc).__name__}: {str(exc)[:100]}）")
                time.sleep(0.3 * (attempt + 1))

    def strip_prefix(self, path):
        f = (self.cfg.get("folder_name") or "").rstrip("/") + "/"
        return path[len(f):] if f != "/" and path.lower().startswith(f.lower()) else path

    # ---------- 任务：同一份清单同时只算一次 ----------
    def run(self, key, fn, wait=None):
        with self._lock:
            job = self._jobs.get(key)
            if job is None:
                job = {"done": threading.Event(), "result": None, "error": None, "started": time.time()}
                self._jobs[key] = job

                def work():
                    try:
                        job["result"] = fn()
                    except Exception as exc:
                        job["error"] = exc
                        self.last_error = f"{type(exc).__name__}: {str(exc)[:200]}"
                        self.log(f"reading: {key[0]} {key[1]} 没有算成：{self.last_error}")
                    finally:
                        job["done"].set()
                        with self._lock:
                            self._jobs.pop(key, None)
                threading.Thread(target=work, daemon=True).start()
        if not job["done"].wait(self.wait_seconds if wait is None else wait):
            return {"view": "reading", "status": "computing", "seconds": round(time.time() - job["started"], 1)}
        if job["error"] is not None:
            raise job["error"]
        return job["result"]

    # ---------- 清单 ----------
    def lists(self, data, name, aspect_text, limit=5, wait=None):
        import company_api
        if not self.enabled:
            raise ReadingError("reading_disabled")
        if type(limit) is bool or not isinstance(limit, int) or not 1 <= limit <= 10:
            raise ReadingError("limit must be an integer 1..10")
        co, miss = self.company(data, name)
        if co is None:
            return miss
        cfg = self.config()
        a, sub = company_api.aspect_of(co["b"], aspect_text, co["k"])
        if a is None:
            return {"view": "aspect_unknown", "name": co["name"], "query": aspect_text, "aspects": [x["name"] for x in cfg["aspects"]]}
        a = next((x for x in cfg["aspects"] if x["id"] == a["id"]), None)
        if a is None:
            return {"view": "aspect_unknown", "name": co["name"], "query": aspect_text, "aspects": [x["name"] for x in cfg["aspects"]]}
        day = self.today().isoformat()
        model = self.model
        th = self.known_thresholds(model)
        if th is not None:
            hit = self.cache.result(self.result_key("lists", [co["name"], a["id"], limit, data.get("snapshot_id"), day, cfg["fingerprint"]], model, th))
            if hit is not None:
                hit["cached"] = True
                return self.with_sub(hit, sub)
        out = self.run((co["name"], a["id"], limit, day, model), lambda: self.compute_lists(data, co, a, cfg, limit, model=model), wait)
        return self.with_sub(out, sub) if out.get("status") != "computing" else {**out, "name": co["name"], "aspect": a["name"], "aspect_id": a["id"]}

    def result_key(self, kind, parts, model, th):
        """算好的清单与回答按（内容、重排模型、它的版本标记、门槛）存取：换了模型或门槛不会取到旧结果。"""
        return hashlib.sha256(json.dumps([kind, *parts, model, self.cache.marker_for(model), th["fp"]], ensure_ascii=False).encode()).hexdigest()[:32]

    @staticmethod
    def with_sub(result, sub):
        if sub:
            result = dict(result, sub=sub["name"])
        return result

    def compute_lists(self, data, co, a, cfg, limit, model=None):
        import company_api
        t0 = time.time()
        today = self.today()
        model = model or self.model
        th = self.thresholds(model)
        T = th["values"]
        key = self.result_key("lists", [co["name"], a["id"], limit, data.get("snapshot_id"), today.isoformat(), cfg["fingerprint"]], model, th)
        today_i = int(today.strftime("%Y%m%d"))
        year_ago = int((today - datetime.timedelta(days=365)).strftime("%Y%m%d"))
        recent_from = today - datetime.timedelta(days=RECENT_DAYS)
        recent_floor = int(recent_from.strftime("%Y%m%d"))
        exclude = cfg["exclude"]
        stats = {"pairs": 0, "new_pairs": 0, "new_tokens": 0, "requests": 0, "searches": 0, "search_errors": 0}
        notes = []
        self.probe(model)
        pack = self.company_units(data, co, exclude)
        us = list(pack["units"])
        n_pool = len(us)
        by_note, V = pack["by_note"], pack["V"]
        classes, P, info = self.classifier(data, co, pack, exclude)
        questions, groups, search_q, names = self.questions(data, co, a, info["own"], exclude)
        aid, half = a["id"], a["half_life_months"]
        j = classes.index(aid) if classes and aid in classes else None
        top2 = None
        if P is not None:
            order = np.argsort(-P, axis=1)[:, :2]
            top2 = [{classes[x] for x in row} for row in order]
        trust = info["links"] >= TRUST_LINKS and info["by_aspect"].get(aid, 0) >= TRUST_LINKS_ASPECT and j is not None
        if n_pool:
            Q = self.query_vectors(questions)
            sim = (V @ Q.T).max(axis=1)
            lo, hi = float(sim.min()), float(sim.max())
        else:
            sim, lo, hi = np.zeros(0), 0.0, 1.0
        scope = {p for p in company_api.paths_of(data, co["name"], "all") if not p.startswith(exclude) and p != co["home"]}

        def p_of(i):
            if i >= n_pool:
                return None
            if j is not None:
                return float(P[i, j])
            if aid == "financials":
                return 1.0 if us[i]["fin"] else 0.0
            return None

        def latest_of(rx):
            best = None
            for p in pack["paths"]:
                if rx.search(p) and p in by_note:
                    d = max((day_of(us[i]) for i in by_note[p]), default=0)
                    if best is None or d > best[0]:
                        best = (d, p)
            return best
        latest_annual, latest_iday = latest_of(RE_ANNUAL), latest_of(RE_INVESTOR_DAY)
        annual_floor = latest_annual[0] - 120 if latest_annual else 0            # 同一份年报常拆成几篇，日期相近的都算最新
        iday_floor = latest_iday[0] - 45 if latest_iday else 0

        reported = set()                                                       # 已经出了业绩的季度：这些季度的业绩前瞻不再列
        for p in pack["paths"]:
            base = os.path.basename(p)
            if RE_RESULTS.search(base) and not RE_PREVIEW.search(base):
                reported |= {m.group(1).upper() for m in RE_QUARTER.finditer(base)}

        def superseded(u):
            if u["daily"]:
                return False
            base = os.path.basename(u["path"])
            if RE_PREVIEW.search(base) and any(m.group(1).upper() in reported for m in RE_QUARTER.finditer(base)):
                return True
            return bool(RE_ANNUAL.search(u["path"]) and day_of(u) and day_of(u) < annual_floor and "/financial report" not in u["path"].lower())

        def is_latest_iday(u):
            return bool(latest_iday) and bool(RE_INVESTOR_DAY.search(u["path"])) and day_of(u) >= iday_floor

        def deep(u):
            if not u["daily"] or u["chars"] >= 2500:
                return True
            if aid in EVENT_ASPECTS and PRIMARY_RANK.get(u["source"], 1) >= 3:
                return True
            return u["source"] in ("sellside", "expert", "primary", "internal") and u["chars"] >= 1000

        def weight(i):
            u = us[i]
            h = min(half, FIN_HALF_LIFE) if u["fin"] else half
            rec = 1.0 if is_latest_iday(u) else recency(day_of(u) or None, h, today)
            return SOURCE_W.get(u["source"], 0.9) * rec * depth(u)

        def weight_recent(i):
            p = p_of(i)
            return (max(p if p is not None else 0.5, 0.05) ** 0.3) * SOURCE_W.get(us[i]["source"], 0.9)

        def pre(i):
            return 0.7 * P[i, j] + 0.3 * (sim[i] - lo) / (hi - lo + 1e-9)

        def event_key(u):
            for d in co["dirs"]:
                if u["path"].startswith(d):
                    return (d + u["path"][len(d):].split("/")[0], day_of(u))
            return (os.path.dirname(u["path"]), day_of(u))

        def tokens(u):
            t = re.sub(r"==|\*\*|\[\[|\]\]", "", u["text"][:400])
            words = {w.lower() for w in re.findall(r"[A-Z][A-Za-z]{3,}", t)} - {n.lower() for n in co["names"]}
            return words | set(re.findall(r"\d+(?:\.\d+)?", t))

        def same_event(u, o):
            gap = days_apart(day_of(u), day_of(o))
            if gap is None:
                return False
            if u["vec"] is None or o["vec"] is None:
                return gap <= 3 and len(tokens(u) & tokens(o)) >= 3
            s = float(u["vec"] @ o["vec"])
            if s >= 0.93 and gap <= 7:
                return True
            return os.path.dirname(u["path"]) == os.path.dirname(o["path"]) and s >= 0.85 and gap <= 45

        def key_of(u):
            return (u["path"], u["heading"], u["title"] if u["tier"] == "news" else None) if u["daily"] else (u["path"], None)

        def build(rows, cap, taken=(), before=()):
            """rows 已按得分降序。taken：另一份清单已收的笔记；before：另一份清单已收的条目（同一件事、同一场活动的名额一起算）。"""
            chosen = []
            for r in rows:
                u = us[r["uid"]]
                if not u["daily"] and u["path"] in taken:
                    continue
                if u["tier"] != "news" and (u["path"], u["heading"]) in taken:
                    continue
                if any(key_of(us[c["uid"]]) == key_of(u) for c in chosen):
                    continue
                if any(same_event(u, us[c["uid"]]) for c in before):
                    continue
                dup = next((k for k, c in enumerate(chosen) if same_event(u, us[c["uid"]])), None)
                if dup is not None:
                    o = us[chosen[dup]["uid"]]
                    if PRIMARY_RANK.get(u["source"], 1) > PRIMARY_RANK.get(o["source"], 1) and r["rel"] >= chosen[dup]["rel"] - 0.1:
                        chosen[dup] = r                           # 同一件事换成一手的那条
                    continue
                if aid != "financials" and not u["daily"]:
                    if sum(1 for c in list(before) + chosen if not us[c["uid"]]["daily"] and event_key(us[c["uid"]]) == event_key(u)) >= PER_EVENT:
                        continue
                chosen.append(r)
                if len(chosen) >= cap:
                    break
            return chosen

        def admitted(i, rel, floor, low):
            if us[i]["tier"] == "news":
                return rel >= T["tau_news"]
            if rel >= floor:
                return True
            p = p_of(i)
            return bool(trust and p is not None and p >= TRUST_P and rel >= low)

        def ranked_of(rel):
            rows = [{"uid": i, "rel": r, "score": r * weight(i)} for i, r in rel.items() if admitted(i, r, T["tau"], T["trust_tau"])]
            keep, best = set(), {}
            for x in rows:
                u = us[x["uid"]]
                if u["daily"] or u["vec"] is None:
                    keep.add(x["uid"])
                    continue
                k, d = series_key(u["path"]), day_of(u)
                if k not in best or d > best[k][0]:
                    best[k] = (d, u["path"])
            latest = {p for _, p in best.values()}
            rows = [x for x in rows if x["uid"] in keep or us[x["uid"]]["path"] in latest]
            rows.sort(key=lambda x: (-x["score"], us[x["uid"]]["path"]))
            return build(rows, 50)

        def recent_of(rel, taken, before):
            rows = [{"uid": i, "rel": r, "score": r * weight_recent(i)} for i, r in rel.items() if admitted(i, r, T["tau_recent"], T["trust_tau_recent"])]
            rows.sort(key=lambda x: (-x["score"], us[x["uid"]]["path"]))
            return build(rows, 50, taken, before)

        external = {}

        def add_external(h):
            path = self.strip_prefix(h.get("path") or "")
            if not path or path.startswith(exclude) or path == co["home"]:
                return None
            k = (path, h.get("start"))
            if k in external:
                return external[k]
            text = re.sub(r"^\s*NOTE TITLE:.*?NOTE BLOCK CONTENT:\s*", "", h.get("chunk_text") or "", flags=re.S)
            if body_chars(text) < MIN_BODY or question_share(text) >= 0.5:
                return None
            base = os.path.basename(path)[:-3]
            if not (mentions(text, co["names"]) or mentions(base, co["names"])):
                return None
            try:
                full = self.read(path)
            except OSError:
                full = ""
            if "daily" in path.casefold().split("/")[:-1] and h.get("start") is not None:      # 日报“公司新闻”一段已按单条新闻取
                m = RE_NEWS_HEAD.search(full)
                if m:
                    nxt = re.search(r"^# (?!Daily Company News)", full[m.end():], re.M)
                    end = m.end() + nxt.start() if nxt else len(full)
                    if m.start() - 200 <= h["start"] < end:
                        return None
            day, ym = units.note_date(path)
            if not day and not ym:
                months, inferred = self.dates(data)
                ym = months.get(path) or inferred.get(path)
            m = re.search(r"^#{1,6}[ \t]+(.*?)[ \t]*$", text, re.M)
            daily = units.is_daily(path)
            u = {"path": path, "heading": m.group(1).strip() if m else None, "title": base, "note_title": base, "span": (h.get("start"), h.get("end")), "vec": None,
                 "day": day, "ym": ym, "source": "sellside" if RE_SELLSIDE_NAME.search(base) else units.classify_unit(path), "tier": "mention", "chars": len(text),
                 "daily": daily, "text": text, "note_chars": len(text) if daily else (len(units.strip_frontmatter(full)[0]) or len(text)), "fin": False, "part": None,
                 "chunk_ids": [h["chunk_id"]] if h.get("chunk_id") else []}
            if daily:
                u["title"] = units.heading_title(u["heading"]) if u["heading"] else base
            us.append(u)
            external[k] = len(us) - 1
            return external[k]

        def unit_at(path, start):
            idx = by_note.get(path) or []
            for i in idx:
                sp = us[i]["span"]
                if sp and start is not None and sp[0] <= start < sp[1]:
                    return i
            return idx[0] if idx else None

        def from_hits(res):
            out, seen = [], set()
            for h in res:
                path = self.strip_prefix(h.get("path") or "")
                if path in seen:
                    continue
                seen.add(path)
                i = unit_at(path, h.get("start")) if path in by_note else add_external(h)
                if i is not None:
                    out.append(i)
            return out

        def searches(date_after=None):
            found = []
            for q in search_q:                                                 # 逐句搜：检索存储的连接不能同时使用
                try:
                    found += from_hits(self.search(q, scope, date_after))
                    stats["searches"] += 1
                except Exception as exc:
                    stats["search_errors"] += 1
                    self.log(f"reading: 搜索出错 {type(exc).__name__}: {str(exc)[:120]}")
            return list(dict.fromkeys(found))

        def score_in_batches(ids, weigh, ranked):
            order = sorted(ids, key=lambda i: (-weigh(i), i))
            rel, done, budget = {}, 0, False
            while done < len(order):
                part = order[done:done + BATCH]
                try:
                    got = self.relevance(questions, groups, [evidence(us[i]) for i in part], stats, model)
                except ReadingError as exc:
                    if str(exc) != "budget":
                        raise
                    budget = True
                    break
                rel.update(zip(part, got))
                done += len(part)
                if done < len(order):
                    now = ranked(rel)
                    if len(now) >= KEEP and weigh(order[done]) * T["relmax"] < now[KEEP - 1]["score"]:
                        break
            return rel, budget

        # 一、基础材料的候选
        if aid == "financials":
            fin = [i for i in range(n_pool) if us[i]["fin"]]
            last = max((day_of(us[i]) for i in fin), default=0)
            floor_fin = int((as_date(last) - datetime.timedelta(days=FIN_DAYS)).strftime("%Y%m%d")) if last else 0
            seeds = sorted((i for i in fin if day_of(us[i]) >= floor_fin), key=lambda i: -sim[i])[:FIN_TOP]
        elif j is not None:
            seeds = sorted((i for i in range(n_pool) if aid in top2[i] and deep(us[i]) and not superseded(us[i])), key=lambda i: -pre(i))[:CLASSIFY_TOP]
        else:
            seeds = sorted((i for i in range(n_pool) if deep(us[i]) and not superseded(us[i])), key=lambda i: -sim[i])[:CLASSIFY_TOP]
            if aid != "financials":
                notes.append("这个侧面在各公司主页上挂的链接太少，没有用归类，候选只来自问句的相近程度和搜索")
        found = searches()
        standing_floor = int((today - datetime.timedelta(days=STANDING_DAYS)).strftime("%Y%m%d"))
        for p in pack["paths"]:
            if RE_STANDING.search("/" + p) and not units.is_daily(p) and p in by_note:
                if max((day_of(us[i]) for i in by_note[p]), default=0) >= standing_floor:
                    found.append(max(by_note[p], key=lambda i: sim[i]))
        found = list(dict.fromkeys(found))
        per_note, cand = collections.OrderedDict(), []
        for i in seeds + found:
            per_note.setdefault(us[i]["path"], []).append(i)
        for path, first in per_note.items():
            chosen = list(dict.fromkeys(first))
            if path in by_note and not us[first[0]]["daily"]:
                chosen = list(dict.fromkeys(chosen + sorted(by_note[path], key=lambda i: -sim[i])[:PER_NOTE]))
            cand += chosen
        cand = [i for i in dict.fromkeys(cand) if deep(us[i]) and not superseded(us[i])]
        before_cap = len(cand)
        grouped, kept = collections.defaultdict(list), []
        for i in cand:
            if i >= n_pool or us[i]["daily"]:
                kept.append(i)
            else:
                grouped[us[i]["path"]].append(i)
        for xs in grouped.values():
            kept += sorted(xs, key=lambda i: -sim[i])[:PER_NOTE]
        fixed = [i for i in kept if i >= n_pool]
        rest = sorted((i for i in kept if i < n_pool), key=lambda i: (-(weight(i) * sim[i]), i))
        cand = fixed + rest[:max(0, CAP - len(fixed))]
        rel, budget = score_in_batches(cand, weight, ranked_of)
        ranked = ranked_of(rel)
        new = [x for x in ranked if day_of(us[x["uid"]]) >= year_ago or is_latest_iday(us[x["uid"]])]
        allow = limit if aid == "business" else max(1, limit - len(new))
        foundation, used = [], 0
        for x in ranked:
            u = us[x["uid"]]
            old = day_of(u) < year_ago and not is_latest_iday(u)
            if old and used >= allow:
                continue
            used += old
            foundation.append(x)
            if len(foundation) >= limit:
                break

        # 二、近期进展的候选
        if aid == "financials":
            recent = sorted((i for i in range(n_pool) if us[i]["fin"] and day_of(us[i]) >= recent_floor and not superseded(us[i])), key=lambda i: -sim[i])[:CLASSIFY_TOP]
        elif j is not None:
            recent = sorted((i for i in range(n_pool) if aid in top2[i] and day_of(us[i]) >= recent_floor and not superseded(us[i])), key=lambda i: -pre(i))[:CLASSIFY_TOP]
        else:
            recent = sorted((i for i in range(n_pool) if day_of(us[i]) >= recent_floor and not superseded(us[i])), key=lambda i: -sim[i])[:CLASSIFY_TOP]
        for i in searches(recent_from.isoformat()):
            if day_of(us[i]) >= recent_floor and i not in recent and not superseded(us[i]):
                recent.append(i)
        if aid != "financials":                                                # 财务表现只取财报目录里的材料
            for u in self.news_units(data, co, recent_floor):
                us.append(u)
                recent.append(len(us) - 1)
        recent = [i for i in dict.fromkeys(recent) if day_of(us[i]) <= today_i]
        taken = {us[x["uid"]]["path"] for x in foundation if not us[x["uid"]]["daily"]} | {(us[x["uid"]]["path"], us[x["uid"]]["heading"]) for x in foundation if us[x["uid"]]["daily"]}
        rel_n, budget_n = ({}, True) if budget else score_in_batches(recent, weight_recent, lambda r: recent_of(r, taken, foundation))
        latest = recent_of(rel_n, taken, foundation)[:limit]

        # 三、主页上的情况与输出
        linked = {(it["path"], it["anchor"]) for it in info["own"]}
        linked_paths = {p for p, anchor in linked if anchor is None}

        def item(no, x):
            u = us[x["uid"]]
            anchor = units.obsidian_anchor(u["heading"]) if u["daily"] and u["heading"] and u["tier"] != "news" else None
            in_home = (u["path"], anchor) in linked or (not u["daily"] and u["path"] in linked_paths)
            heading = u["heading"] if u["tier"] != "news" else None
            return {"no": no, "path": u["path"], "title": (u["title"] if u["daily"] else u["note_title"]) or u["note_title"],
                    "section": (units.heading_title(u["heading"]) if u["heading"] else None), "heading": heading,
                    "date": day_of(u) or None, "date_exact": bool(u["day"]), "source": u["source"], "where": u["tier"], "relevance": round(x["rel"], 3),
                    "in_homepage": bool(in_home), "span": list(u["span"]) if u["span"] and u["span"][0] is not None else None,
                    "anchor": "Daily Company News" if u["tier"] == "news" else (units.obsidian_anchor(u["heading"]) if u["heading"] else None),
                    "link_line": units.homepage_line(u["path"], heading if u["daily"] else None) if u["tier"] in ("folder", "core", "mention") else None,
                    "chunk_ids": u["chunk_ids"][:6]}

        F = [item(k, x) for k, x in enumerate(foundation, 1)]
        N = [item(k, x) for k, x in enumerate(latest, 1)]
        home = company_api._homepage(data, co["b"], co["k"], aspect=a)
        status = "budget" if (budget or budget_n) else ("ok" if len(F) >= MIN_ITEMS else "thin")
        if stats["search_errors"]:
            notes.append(f"有 {stats['search_errors']} 次搜索没有成功，候选可能不全")
        usage = self.cache.usage()
        out = {"view": "reading", "rules": RULES, "name": co["name"], "aspect": a["name"], "aspect_id": aid, "as_of": today.isoformat(), "status": status,
               "scope": {"notes": len(pack["paths"]), "with_vectors": pack["notes"], "units": n_pool, "mention_notes": len(scope)},
               "questions": questions, "named": names, "classifier": bool(j is not None), "own_links": info["links"], "own_links_aspect": info["by_aspect"].get(aid, 0),
               "foundation": F, "recent": N, "recent_days": RECENT_DAYS,
               "homepage": {"sections": [{"section": s["section"], "links": s["links"], "last": s.get("last")} for s in (home or {}).get("sections", [])],
                            "not_linked": sum(1 for x in F + N if not x["in_homepage"])},
               "stats": {"candidates": before_cap, "capped": len(cand), "scored": len(rel), "passed": len(ranked), "within_a_year": len(new),
                         "recent_candidates": len(recent), "recent_scored": len(rel_n), **stats, "seconds": round(time.time() - t0, 1),
                         "tokens_today": usage["tokens"], "daily_limit": self.daily_tokens},
               "covered_chunk_ids": list(dict.fromkeys(c for x in F + N for c in x["chunk_ids"]))[:40], "notes": notes, "cached": False,
               "rerank": {"model": model, "thresholds": T, "basis": th["basis"]}}
        if status != "budget" and not stats["search_errors"]:
            self.cache.store_result(key, out)
        return out

    # ---------- 在这家公司的材料里问一句 ----------
    def ask(self, data, name, question, aspect_text=None, limit=5, wait=None):
        import company_api
        if not self.enabled:
            raise ReadingError("reading_disabled")
        if not isinstance(question, str) or len(question.strip()) < 6:
            raise ReadingError("question must be a complete sentence")
        if type(limit) is bool or not isinstance(limit, int) or not 1 <= limit <= 10:
            raise ReadingError("limit must be an integer 1..10")
        co, miss = self.company(data, name)
        if co is None:
            return miss
        cfg = self.config()
        a = None
        if aspect_text:
            a, _ = company_api.aspect_of(co["b"], aspect_text, co["k"])
        half = a["half_life_months"] if a else QUESTION_HALF_LIFE
        q = question.strip()
        day = self.today().isoformat()
        model = self.model
        th = self.known_thresholds(model)
        if th is not None:
            hit = self.cache.result(self.result_key("ask", [co["name"], q, half, limit, data.get("snapshot_id"), day, cfg["fingerprint"]], model, th))
            if hit is not None:
                hit["cached"] = True
                return hit
        out = self.run((co["name"], "ask:" + q, limit, day, model), lambda: self.compute_answer(data, co, q, half, cfg, limit, model=model), wait)
        return out if out.get("status") != "computing" else {**out, "name": co["name"], "question": q}

    def compute_answer(self, data, co, question, half, cfg, limit, model=None):
        import company_api
        t0 = time.time()
        today = self.today()
        model = model or self.model
        th = self.thresholds(model)
        key = self.result_key("ask", [co["name"], question, half, limit, data.get("snapshot_id"), today.isoformat(), cfg["fingerprint"]], model, th)
        exclude = cfg["exclude"]
        stats = {"pairs": 0, "new_pairs": 0, "new_tokens": 0, "requests": 0, "searches": 0, "search_errors": 0}
        pack = self.company_units(data, co, exclude)
        us = list(pack["units"])
        n_pool, by_note, V = len(us), pack["by_note"], pack["V"]
        scope = {p for p in company_api.paths_of(data, co["name"], "all") if not p.startswith(exclude) and p != co["home"]}
        sim = (V @ self.query_vectors([question]).T).max(axis=1) if n_pool else np.zeros(0)
        try:
            hits = self.search(question, scope)
            stats["searches"] += 1
        except Exception as exc:
            raise ReadingError(f"search_failed: {type(exc).__name__}: {str(exc)[:120]}") from None
        cand, seen = [], set()
        for h in hits:
            path = self.strip_prefix(h.get("path") or "")
            if path in seen or path.startswith(exclude) or path == co["home"]:
                continue
            seen.add(path)
            if path in by_note:
                idx = by_note[path]
                at = next((i for i in idx if us[i]["span"] and h.get("start") is not None and us[i]["span"][0] <= h["start"] < us[i]["span"][1]), idx[0])
                more = [] if us[at]["daily"] else sorted(idx, key=lambda i: -sim[i])[:PER_NOTE]
                cand += list(dict.fromkeys([at] + more))
                continue
            text = re.sub(r"^\s*NOTE TITLE:.*?NOTE BLOCK CONTENT:\s*", "", h.get("chunk_text") or "", flags=re.S)
            base = os.path.basename(path)[:-3]
            if body_chars(text) < MIN_BODY or not (mentions(text, co["names"]) or mentions(base, co["names"])):
                continue
            d, ym = units.note_date(path)
            if not d and not ym:
                months, inferred = self.dates(data)
                ym = months.get(path) or inferred.get(path)
            m = re.search(r"^#{1,6}[ \t]+(.*?)[ \t]*$", text, re.M)
            us.append({"path": path, "heading": m.group(1).strip() if m else None, "title": base, "note_title": base, "span": (h.get("start"), h.get("end")), "vec": None,
                       "day": d, "ym": ym, "source": units.classify_unit(path), "tier": "mention", "chars": len(text), "daily": units.is_daily(path), "text": text,
                       "note_chars": len(text), "fin": False, "part": None, "chunk_ids": [h["chunk_id"]] if h.get("chunk_id") else []})
            cand.append(len(us) - 1)
        cand = list(dict.fromkeys(cand))[:CAP]
        try:
            got = self.relevance([question], [0], [evidence(us[i]) for i in cand], stats, model)
            budget = False
        except ReadingError as exc:
            if str(exc) != "budget":
                raise
            got, budget = [], True
        rows = []
        for i, r in zip(cand, got):
            if r < th["values"]["tau"]:
                continue
            u = us[i]
            rows.append({"uid": i, "rel": r, "score": r * SOURCE_W.get(u["source"], 0.9) * recency(day_of(u) or None, half, today) * depth(u)})
        rows.sort(key=lambda x: (-x["score"], us[x["uid"]]["path"]))
        picked, paths = [], set()
        for x in rows:
            u = us[x["uid"]]
            k = (u["path"], u["heading"]) if u["daily"] else u["path"]
            if k in paths:
                continue
            paths.add(k)
            picked.append(x)
            if len(picked) >= limit:
                break
        items = []
        for no, x in enumerate(picked, 1):
            u = us[x["uid"]]
            items.append({"no": no, "path": u["path"], "title": (u["title"] if u["daily"] else u["note_title"]) or u["note_title"],
                          "section": units.heading_title(u["heading"]) if u["heading"] else None, "heading": u["heading"], "date": day_of(u) or None, "date_exact": bool(u["day"]),
                          "source": u["source"], "where": u["tier"], "relevance": round(x["rel"], 3), "span": list(u["span"]) if u["span"] and u["span"][0] is not None else None,
                          "anchor": units.obsidian_anchor(u["heading"]) if u["heading"] else None, "chunk_ids": u["chunk_ids"][:6]})
        out = {"view": "reading", "mode": "question", "rules": RULES, "name": co["name"], "question": question, "as_of": today.isoformat(),
               "status": "budget" if budget else ("ok" if len(items) >= MIN_ITEMS else "thin"), "items": items,
               "scope": {"notes": len(pack["paths"]), "units": n_pool, "mention_notes": len(scope)},
               "stats": {"candidates": len(cand), "passed": len(rows), **stats, "seconds": round(time.time() - t0, 1)},
               "covered_chunk_ids": list(dict.fromkeys(c for x in items for c in x["chunk_ids"]))[:40], "cached": False,
               "rerank": {"model": model, "thresholds": th["values"], "basis": th["basis"]}}
        if not budget:
            self.cache.store_result(key, out)
        return out

    # ---------- 各侧面各季度有多少材料 ----------
    def coverage(self, data, name, quarters=8, wait=None):
        co, miss = self.company(data, name)
        if co is None:
            return miss
        if not self.enabled:
            raise ReadingError("reading_disabled")
        cfg = self.config()
        day = self.today().isoformat()
        out = self.run((co["name"], "coverage", quarters, day), lambda: self.compute_coverage(data, co, cfg, quarters), wait)
        return out if out.get("status") != "computing" else {**out, "view": "coverage", "name": co["name"]}

    def compute_coverage(self, data, co, cfg, quarters):
        today = self.today()
        exclude = cfg["exclude"]
        pack = self.company_units(data, co, exclude)
        us = pack["units"]
        classes, P, info = self.classifier(data, co, pack, exclude)
        q_of = lambda d: f"{d // 10000}Q{(d // 100 % 100 - 1) // 3 + 1}" if d else None
        cur = (today.year, (today.month - 1) // 3 + 1)
        labels = []
        for _ in range(quarters):
            labels.append(f"{cur[0]}Q{cur[1]}")
            cur = (cur[0], cur[1] - 1) if cur[1] > 1 else (cur[0] - 1, 4)
        labels.reverse()
        # 每篇笔记（日更按文章）归到最可能的一个侧面；财务表现按目录认定
        best = {}
        for i, u in enumerate(us):
            k = (u["path"], u["heading"]) if u["daily"] else u["path"]
            if u["fin"]:
                best[k] = ("financials", 1.0, day_of(u))
                continue
            if P is None:
                continue
            j = int(np.argmax(P[i]))
            p = float(P[i, j])
            if k not in best or (best[k][0] != "financials" and p > best[k][1]):
                best[k] = (classes[j], p, day_of(u))
        rows = []
        year_ago = int((today - datetime.timedelta(days=365)).strftime("%Y%m%d"))
        for a in cfg["aspects"]:
            mine = [(d, p) for aid, p, d in best.values() if aid == a["id"] and p >= 0.35]
            counts = collections.Counter(q_of(d) for d, _ in mine if d)
            last = max((d for d, _ in mine if d), default=None)
            judged = a["id"] == "financials" or (classes is not None and a["id"] in classes)
            rows.append({"id": a["id"], "name": a["name"], "group": a["group"], "judged": judged, "total": len(mine), "undated": sum(1 for d, _ in mine if not d),
                         "counts": [counts.get(q, 0) for q in labels], "last": last, "stale": bool(judged and (last is None or last < year_ago))})
        return {"view": "coverage", "rules": RULES, "name": co["name"], "as_of": today.isoformat(), "status": "ok" if len(us) >= 20 else "thin", "quarters": labels,
                "aspects": rows, "items": len(best), "scope": {"notes": len(pack["paths"]), "units": len(us)}, "classifier": P is not None,
                "own_links": info["links"]}

    # ---------- 状态 ----------
    def status(self):
        u = self.cache.usage()
        model = self.model
        return {"enabled": self.enabled, "rules": RULES, "model": model, "marker": self.cache.marker_for(model), "daily_limit": self.daily_tokens,
                "tokens_today": u["tokens"], "pairs_today": u["pairs"], "requests_today": u["requests"], "tokens_total": u["total_tokens"],
                "cached_pairs": u["cached_pairs"], "running": len(self._jobs), "last_error": self.last_error,
                "probe_shift": self.cache.meta(self.cache.mkey("probe_shift", model)), "samples": self.cache.probe_count(model)}


# ---------- 文字输出 ----------
def fmt_day(d, exact=True):
    if not d:
        return "日期不详"
    s = str(d)
    return f"{s[:4]}-{s[4:6]}-{s[6:]}" if exact and len(s) == 8 else f"{s[:4]}-{s[4:6]}"


def _item_lines(x, homepage=True):
    flag = ("主页已挂" if x.get("in_homepage") else "主页未挂") if homepage else None
    head = " · ".join(t for t in (fmt_day(x["date"], x.get("date_exact", True)), SRC_CN.get(x["source"], x["source"]), WHERE_CN.get(x["where"], x["where"]), flag,
                                  f"相关度 {x['relevance']:.2f}") if t)
    base = os.path.basename(x["path"])
    base = base[:-3] if base.endswith(".md") else base
    titled = x.get("title") and str(x["title"]) != base                      # 日更里的文章、日报里的新闻：标题不是文件名，单列一行
    where = x["path"] + (f" › {x['section'][:60]}" if x.get("section") and not titled and x["section"][:14] != str(x["title"])[:14] else "")
    lines = [f"[{x['no']}] {head}", f"    {str(x['title'])[:80]}" if titled else None, f"    {where}"]
    return [l for l in lines if l]


def render(r):
    v = r.get("view")
    if v == "coverage":
        return render_coverage(r)
    if v != "reading":
        import company_api
        return company_api.render(r)
    if r.get("status") == "computing":
        what = f"「{r['question']}」" if r.get("question") else (r.get("aspect") or "")
        return f"{r.get('name', '')} · {what} 正在计算（已用 {r.get('seconds', 0)} 秒）。第一次打开一家公司要取它全部材料的向量并打分，稍后用同样的参数再调用一次即可拿到结果。"
    if r.get("mode") == "question":
        L = [f"{r['name']} · 问：{r['question']} · 范围：目录内、别处以它为主题的笔记、别处提到它的段落（截至 {r['as_of']}）"]
        if not r["items"]:
            L.append("没有相关度过门槛的材料。")
        for x in r["items"]:
            L += _item_lines(x, homepage=False)
        if r["status"] == "thin":
            L.append(f"相关度过门槛的材料不足 {MIN_ITEMS} 条。")
        if r["status"] == "budget":
            L.append("今日重排用量已到上限，结果不完整，明天再试或调高 company.rerank_daily_tokens。")
        L.append(f"covered_chunk_ids={json.dumps(r['covered_chunk_ids'])}")
        L.append(f"下一步：read_file 读上面的原文；要更多候选或不同角度，用 search(query=<完整问句>, company=\"{r['name']}\", seen_chunk_ids=<上面的编号>)；"
                 f"各时期的说法用 timeline(query=…, company=\"{r['name']}\")。")
        return "\n".join(L)
    head = f"{r['name']} · {r['aspect']}" + (f" › {r['sub']}" if r.get("sub") else "")
    L = [f"{head} · 范围：目录内、别处以它为主题的笔记、别处提到它的段落、日报的公司新闻（截至 {r['as_of']}）"]
    L.append("基础材料" + ("" if r["foundation"] else "：没有相关度过门槛的材料"))
    for x in r["foundation"]:
        L += _item_lines(x)
    L.append(f"近期进展（近 {r['recent_days']} 天）" + ("" if r["recent"] else "：没有相关度过门槛的新材料"))
    for x in r["recent"]:
        L += _item_lines(x)
    if r["status"] == "thin":
        L.append(f"材料不足：基础材料只有 {len(r['foundation'])} 条相关度过门槛，没有凑数。")
    if r["status"] == "budget":
        L.append("今日重排用量已到上限，清单只含已打过分的候选，明天再试或调高 company.rerank_daily_tokens。")
    home = r.get("homepage") or {}
    for s in home.get("sections") or []:
        L.append(f"主页 {s['section']}：已挂 {s['links']} 条，最近 {fmt_day(s.get('last'))}")
    if not home.get("sections"):
        L.append("主页上这个侧面没有挂链接。")
    if home.get("not_linked"):
        L.append(f"上面有 {home['not_linked']} 条主页还没挂。")
    if r.get("named"):
        L.append("问句里点到的公司：" + "、".join(r["named"]))
    for n in r.get("notes") or []:
        L.append("说明：" + n)
    L.append(f"covered_chunk_ids={json.dumps(r['covered_chunk_ids'])}")
    L.append(f"下一步：read_file 读基础材料的原文，再读近期进展；具体问题用 company(name=\"{r['name']}\", question=<完整问句>)；"
             f"要更多候选用 search(query=<完整问句>, company=\"{r['name']}\", seen_chunk_ids=<上面的编号>)；各时期的说法用 timeline(query=…, company=\"{r['name']}\")。"
             "相关度由重排模型给出，只说明材料与这个侧面的问句有多贴近，结论回到原文核对。")
    return "\n".join(L)


def render_coverage(r):
    if r.get("status") == "computing":
        return f"{r.get('name', '')} · 材料分布正在计算（已用 {r.get('seconds', 0)} 秒），稍后用同样的参数再调用一次。"
    L = [f"{r['name']} · 各侧面各季度的材料量（以它为主题的笔记 {r['scope']['notes']} 篇，拆成 {r['items']} 条；截至 {r['as_of']}）",
         "侧面 | " + " | ".join(q[2:] for q in r["quarters"]) + " | 合计 | 最近一条"]
    for a in r["aspects"]:
        if not a["judged"]:
            L.append(f"{a['name']} | " + " | ".join("—" for _ in r["quarters"]) + " | — | 主页链接太少，无法归类")
            continue
        L.append(f"{a['name']} | " + " | ".join(str(c) for c in a["counts"]) + f" | {a['total']} | {fmt_day(a['last'])}" + ("（一年没有新材料）" if a["stale"] else ""))
    L.append("每篇笔记（日更按文章）归到最可能的一个侧面，财务表现按所在目录认定。归类按向量估计，逐条以原文为准。")
    L.append(f"下一步：company(name=\"{r['name']}\", aspect=<侧面>) 看这个侧面先读什么；标为一年没有新材料的侧面，用 search(query=…, company=\"{r['name']}\") 核实是否确实没有。")
    return "\n".join(L)
