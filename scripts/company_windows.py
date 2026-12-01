"""别处提到一家公司的句子：取出来，单独取向量，在各条语义维度上打分。

一篇行业笔记顺带提到十家公司时，整篇的读数不能算给其中任何一家。这里只取正文里提到这家公司的条目或句子（提及窗口），
每个窗口单独取向量，一篇笔记里的几个窗口取均值，得到“这篇笔记谈到这家公司的那部分”的向量。

在结构构建里由 company_layer 调用。向量按（公司，笔记，窗口文字）缓存在运行目录，窗口没变就不再取；笔记文件和公司的写法都没变时
连笔记也不重读。取向量调用 Voyage，几个请求并行，取到一批就写一批缓存。调用失败、超出本次的 token 预算或时间预算时，
没取到的留到下一次构建，已取到的照常算读数，不影响构建。
"""
import hashlib
import json
import os
import re
import sqlite3
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import numpy as np

import company_units as units

VERSION = "company-passage-1.3"
MAX_WINDOWS = 6                # 一篇笔记最多取几个提及窗口
MAX_CHARS = 220                # 一个窗口最多多少字
MIN_CHARS = 30                 # 比这短的多半是小标题或图表标题，不成句；一个汉字按两个字符计
LONG_SENTENCE = 160            # 超过这个长度的句子只留提到公司的分句和它前后各一个分句
SCORE_SCALE = 1000             # 分数乘以这个数存成整数
BATCH = 96
SETTLE_EVERY = 20              # 每取这么多批，把已经取全的（公司，笔记）写进缓存
WORKERS = 4                    # 同时发几个取向量的请求
MAX_SECONDS = 1200             # 一次构建里取向量最多花多久；公司层这一步的总时限是 30 分钟
MAX_FAILURES = 3
MIN_SOURCE = 50                # 一个来源的提及窗口不少于这么多，才给它单独的基准
KEPT_VECTOR_FILES = 2          # 运行目录里保留最近几代的向量文件（回滚到上一代结构时还对得上）
RE_EMBED = re.compile(r"!\[\[[^\]]*\]\]|!\[[^\]]*\]\([^)]*\)")          # 嵌入的图片与文件：文件名不是正文
RE_LINK = re.compile(r"\[\[([^\]|]+\|)?([^\]]+)\]\]")
RE_MD = re.compile(r"!?\[([^\]]*)\]\((?:https?:)?[^)\s]*\)")
RE_HEAD = re.compile(r"^(#{1,6})\s+(.*)$")
RE_SENT = re.compile(r"(?<=[。！？；;!?])\s*|(?<=\.)\s+(?=[A-Z一-鿿])")
RE_CLAUSE = re.compile(r"(?<=[，,：:])")
SHORT_WINDOW = 60              # 提到公司的分句短于这个长度时，才往两边各多带一个分句
GENERIC_HEADS = {"key logic", "summary", "toc", "摘要", "要点", "核心逻辑", "核心观点", "other important information", "others", "+++ others", "overview", "正文"}


def is_tag_line(line):
    """一行全是标签（#a #b #c）。按空白切开逐个看，不用嵌套量词的正则。"""
    parts = line.split()
    return len(parts) >= 2 and all(x.startswith("#") and len(x) > 1 and not x.startswith("##") for x in parts)


def weight(text):
    """文字的长度，一个汉字（或其他非 ASCII 字符）按两个字符计。"""
    return sum(1 if c.isascii() else 2 for c in text)


def clean(line):
    t = RE_EMBED.sub(" ", line)
    t = RE_LINK.sub(lambda m: m.group(2), t)
    t = RE_MD.sub(lambda m: m.group(1), t)
    t = re.sub(r"==|\*\*|`|^>\s*|<[^>]+>", "", t)
    t = re.sub(r"(?<![\w/])#[\w/\-一-鿿&]+", "", t)                  # 行内的标签不是正文
    return re.sub(r"\s+", " ", t).strip(" -*\t|")


def lowercase_spellings(aliases):
    """本来就以小写字母或数字开头的写法（eBay、d-Matrix、3M）。其余英文写法在正文里要首字母大写才算提到公司，
    这样 target price、coherent optics、block 这类普通词不会被当成公司。"""
    return frozenset(a.strip().lower() for a in aliases if a.strip()[:1].islower() or a.strip()[:1].isdigit())


def position(text, rx, lower_ok=frozenset()):
    """这段文字里第一次提到公司的位置；没有提到返回 -1。rx 对小写文字匹配；英文写法另外要求原文里首字母大写。"""
    for m in rx.finditer(text.lower()):
        first = text[m.start()]
        if not first.isascii() or first.isupper() or first.isdigit() or m.group(0) in lower_ok:
            return m.start()
    return -1


def named(text, rx, lower_ok=frozenset()):
    return position(text, rx, lower_ok) >= 0


def clip(text, rx, lower_ok=frozenset(), size=MAX_CHARS):
    """太长的文字只留提到公司的那一段：公司名之前留三分之一，之后留三分之二。"""
    if len(text) <= size:
        return text
    at = max(0, position(text, rx, lower_ok))
    start = max(0, min(at - size // 3, len(text) - size))
    return text[start:start + size]


def around(sentence, rx, lower_ok=frozenset()):
    """长句里只留提到公司的分句；这个分句太短时，才往两边各多带一个分句，直到够长。
    旁边的分句多半在说别的事，带得越少，读数越贴近“提到这家公司时是怎么说的”。"""
    parts = [p for p in RE_CLAUSE.split(sentence) if p]
    hits = [j for j, p in enumerate(parts) if named(p, rx, lower_ok)]
    if not hits:
        return sentence[:MAX_CHARS]
    for reach in (0, 1, 2, 3):
        keep = {j + d for j in hits for d in range(-reach, reach + 1)}
        text = "".join(p for j, p in enumerate(parts) if j in keep)
        if len(text) >= SHORT_WINDOW or len(keep & set(range(len(parts)))) == len(parts):
            break
    return text


def windows(text, rx, max_windows=MAX_WINDOWS, lower_ok=frozenset()):
    """一篇笔记里提到这家公司的窗口。返回 (窗口文字列表, 找到的窗口总数)；窗口前面带上最近的小标题。
    rx 是公司各种写法的正则，对小写文字匹配；lower_ok 见 lowercase_spellings。"""
    body, _ = units.strip_frontmatter(text)
    lines = body.splitlines()
    head, out, seen = "", [], set()
    for i, raw in enumerate(lines):
        if not raw.strip():
            continue
        m = RE_HEAD.match(raw)
        if m:
            head = clean(m.group(2))[:50]
            if head.lower() in GENERIC_HEADS or units.RE_FILING.search(head):
                head = ""
        if is_tag_line(raw.strip()):
            continue
        line = clean(raw if not m else m.group(2))
        if not line or not named(line, rx, lower_ok):
            continue
        if len(line) > LONG_SENTENCE:
            sents = [s for s in RE_SENT.split(line) if s and s.strip()]
            kept = []
            for s in sents:
                if named(s, rx, lower_ok):
                    kept.append(around(s, rx, lower_ok) if len(s) > LONG_SENTENCE else s)
            line = " ".join(dict.fromkeys(x.strip() for x in kept))
        elif len(line) < 60 and not m:                 # 很短的条目：带上紧跟着的下一级条目
            indent, extra = len(raw) - len(raw.lstrip()), []
            for nxt in lines[i + 1:i + 3]:
                if not nxt.strip() or RE_HEAD.match(nxt) or is_tag_line(nxt.strip()):
                    break
                if len(nxt) - len(nxt.lstrip()) <= indent:
                    break
                extra.append(clean(nxt))
            line = (line + " " + " ".join(extra)).strip()
        line = clip(line, rx, lower_ok).strip()
        if weight(line) < MIN_CHARS or line in seen:
            continue
        seen.add(line)
        prefix = head if head and not m and head.lower() not in line.lower() else ""
        out.append((prefix + "：" + line) if prefix else line)
    return out[:max_windows], len(out)


def signature(model, texts):
    return hashlib.blake2b(("\0".join([model, *texts])).encode("utf-8"), digest_size=12).hexdigest()


class PairStore:
    """（公司，笔记）→ 提及窗口的均值向量。sqlite 一张表，向量存成 float16。
    sig 是窗口文字的指纹；src 是笔记文件与公司写法的指纹，用来判断要不要重读笔记；found 是这篇笔记里一共找到几处提及。"""
    def __init__(self, cache_root, dim):
        self.dim = dim
        self.path = Path(cache_root) / "company" / "passages.sqlite"
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.cx = sqlite3.connect(self.path)
        self.cx.execute("CREATE TABLE IF NOT EXISTS pairs(company TEXT NOT NULL, path TEXT NOT NULL, sig TEXT NOT NULL, n INTEGER NOT NULL, "
                        "vec BLOB NOT NULL, at REAL NOT NULL, src TEXT, found INTEGER, PRIMARY KEY(company, path)) WITHOUT ROWID")
        have = {r[1] for r in self.cx.execute("PRAGMA table_info(pairs)")}
        for name, kind in (("src", "TEXT"), ("found", "INTEGER")):
            if name not in have:
                self.cx.execute(f"ALTER TABLE pairs ADD COLUMN {name} {kind}")
        self.cx.commit()

    def load(self, company):
        return {p: (sig, n, vec, src, found) for p, sig, n, vec, src, found in
                self.cx.execute("SELECT path,sig,n,vec,src,found FROM pairs WHERE company=?", (company,))}

    def put(self, rows):
        now = time.time()
        self.cx.executemany("INSERT OR REPLACE INTO pairs(company,path,sig,n,vec,at,src,found) VALUES (?,?,?,?,?,?,?,?)",
                            [(c, p, sig, n, np.asarray(v, np.float16).tobytes(), now, src, found) for c, p, sig, n, v, src, found in rows])
        self.cx.commit()

    def mark(self, rows):
        """窗口文字没变、只是笔记文件或公司写法的指纹变了：把新指纹记下，下次不再重读。rows: [(src, found, 公司, 路径)]"""
        if rows:
            self.cx.executemany("UPDATE pairs SET src=?, found=? WHERE company=? AND path=?", rows)
            self.cx.commit()

    def prune(self, keep):
        """keep: {公司: 路径集合}。名册里已经没有的公司、范围里已经没有的笔记都删掉。"""
        gone = 0
        for c, in self.cx.execute("SELECT DISTINCT company FROM pairs").fetchall():
            if c not in keep:
                gone += self.cx.execute("DELETE FROM pairs WHERE company=?", (c,)).rowcount
                continue
            have = [p for p, in self.cx.execute("SELECT path FROM pairs WHERE company=?", (c,))]
            drop = [(c, p) for p in have if p not in keep[c]]
            if drop:
                self.cx.executemany("DELETE FROM pairs WHERE company=? AND path=?", drop)
                gone += len(drop)
        self.cx.commit()
        return gone

    def vector(self, blob):
        return np.frombuffer(blob, np.float16).astype(np.float32)

    def close(self):
        self.cx.close()


def unit(x):
    x = np.asarray(x, np.float32)
    n = np.linalg.norm(x, axis=-1, keepdims=True)
    return x / np.maximum(n, 1e-9)


def voyage_windows(client, model, dim):
    """返回 embed(texts) -> (float32[n, dim], tokens)。每个窗口单独成文，input_type=document。"""
    def embed(texts):
        r = client.contextualized_embed(inputs=[[t] for t in texts], model=model, input_type="document", output_dimension=dim)
        return np.asarray([x.embeddings[0] for x in r.results], np.float32), int(getattr(r, "total_tokens", 0) or 0)
    return embed


def compute(roster, data, vault, cache_root, months, directions, embed=None, model="voyage-context-4", dim=1024, max_tokens=30_000_000,
            max_seconds=MAX_SECONDS, workers=WORKERS, exclude=(), log=print):
    """给每家公司“顺带提到”这一层的笔记取提及窗口的向量并打分。

    roster: company_layer.build_roster 的结果；directions: {轴 id: 单位方向向量}；embed: voyage_windows(...) 或测试里的假函数，None 时只用缓存。
    max_tokens / max_seconds：这一次构建取向量的预算，用完就停；workers：同时发几个请求；
    exclude：这些目录下的笔记不取提及窗口（路径前缀，例如记录每日操作的日志）。
    返回 (passage, vectors)：passage 写进 companies["passage"]；vectors = (float16[N, dim], [(公司行号, 语义层下标)]) 给服务进程算自定义维度用。
    """
    import company_layer as layer
    t0 = time.time()
    sem = data["g"].get("semantic") or {}
    sem_pos = {p: i for i, p in enumerate(sem.get("paths") or [])}
    ym = (sem.get("axes") or {}).get("ym") or []
    window = set(months)
    store = PairStore(cache_root, dim)
    texts, stats = {}, {"pairs": 0, "cached": 0, "unread": 0, "embedded": 0, "pending": 0, "no_window": 0, "excluded": 0, "windows": 0, "requests": 0, "tokens": 0, "failed": 0}
    skip_dirs = tuple(str(x).rstrip("/") + "/" for x in exclude or () if str(x).strip("/"))

    def read(path):
        if path not in texts:
            try:
                texts[path] = Path(vault, path).read_text(encoding="utf-8", errors="ignore")
            except OSError:
                texts[path] = ""
        return texts[path]

    files = {}

    def stamp(path, spelling):
        """笔记文件与公司写法的指纹：两者都没变时，窗口也不会变。"""
        if path not in files:
            try:
                st = os.stat(Path(vault, path))
                files[path] = f"{st.st_mtime_ns}:{st.st_size}"
            except OSError:
                files[path] = "gone"
        return f"{VERSION}:{model}:{spelling}:{files[path]}"

    plan, jobs, keep, marks = [], [], {}, []
    for k, e in enumerate(roster):
        rx = layer._alias_regex([e["name"], *e["aliases"]] + ([e["ticker"]] if e.get("ticker") else []))
        have = store.load(e["key"])
        keep[e["key"]] = set()
        rows = []
        if rx is not None:
            names = [e["name"], *e["aliases"]] + ([e["ticker"]] if e.get("ticker") else [])
            lower_ok = lowercase_spellings(names)
            spelling = hashlib.blake2b((rx.pattern + "\0" + "\0".join(sorted(lower_ok))).encode("utf-8"), digest_size=8).hexdigest()
            core = e["sets"]["core"]
            for nid in sorted(e["sets"]["all"] - core):
                path = data["notes"][nid]["path"]
                i = sem_pos.get(path)
                if i is None or i >= len(ym) or ym[i] not in window:
                    continue
                if any(path.startswith(x) for x in skip_dirs):
                    stats["excluded"] += 1
                    continue
                stats["pairs"] += 1
                old, src = have.get(path), stamp(path, spelling)
                if old is not None and old[3] == src and old[4]:
                    keep[e["key"]].add(path)
                    rows.append((i, min(old[4], 99), store.vector(old[2])))
                    stats["cached"] += 1
                    stats["unread"] += 1
                    continue
                ws, found = windows(read(path), rx, lower_ok=lower_ok)
                if not ws:
                    stats["no_window"] += 1
                    continue
                keep[e["key"]].add(path)
                sig = signature(model, ws)
                if old is not None and old[0] == sig:
                    rows.append((i, min(found, 99), store.vector(old[2])))
                    marks.append((src, found, e["key"], path))
                    stats["cached"] += 1
                else:
                    rows.append((i, min(found, 99), None))
                    jobs.append((k, len(rows) - 1, e["key"], path, sig, ws, src, found))
        plan.append(rows)
    store.mark(marks)
    stats["windows"] = sum(len(j[5]) for j in jobs)
    log(f"提及窗口：{stats['pairs']} 对（公司，笔记），缓存 {stats['cached']}（其中笔记没变、不用重读 {stats['unread']}），待取 {len(jobs)} 对 / {stats['windows']} 个窗口，正文里没找到写法 {stats['no_window']}，不取的目录 {stats['excluded']}")

    if embed is not None and jobs:
        flat = [(j, w) for j, job in enumerate(jobs) for w in job[5]]
        got, settled = {}, 0

        def settle(upto):
            """upto 之前的任务不会再有新窗口：窗口取全的写进缓存并记入结果，没取全的留到下一次构建。"""
            nonlocal settled
            done = []
            for j in range(settled, upto):
                job, vs = jobs[j], got.pop(j, None)
                if vs is None or len(vs) < len(job[5]):
                    continue
                mean = np.asarray(unit(np.mean(vs, axis=0)), np.float16).astype(np.float32)      # 与缓存里存的精度一致：读缓存和现取算出的分数相同
                k, r = job[0], job[1]
                plan[k][r] = (plan[k][r][0], plan[k][r][1], mean)
                done.append((job[2], job[3], job[4], len(job[5]), mean, job[6], job[7]))
            settled = max(settled, upto)
            if done:
                store.put(done)
                stats["embedded"] += len(done)

        def call(part):
            try:
                return embed([w for _, w in part])
            except Exception as exc:
                return exc

        parts = [flat[s:s + BATCH] for s in range(0, len(flat), BATCH)]
        step = max(1, int(workers))
        started, settled_at, said = time.time(), 0, 0
        with ThreadPoolExecutor(step) as pool:
            for r in range(0, len(parts), step):
                if stats["tokens"] >= max_tokens:
                    stats["stopped"] = "budget"
                    break
                if time.time() - started >= max_seconds:
                    stats["stopped"] = "time"
                    break
                batch = parts[r:r + step]                                                # 预算在两轮之间核对，最多超出一轮的用量
                results = list(pool.map(call, batch)) if len(batch) > 1 else [call(batch[0])]
                for part, res in zip(batch, results):
                    stats["requests"] += 1
                    if isinstance(res, Exception):
                        stats["failed"] += 1
                        log(f"提及窗口取向量失败：{type(res).__name__}: {str(res)[:120]}")
                        continue
                    vecs, tokens = res
                    stats["tokens"] += tokens
                    for (j, _), v in zip(part, unit(vecs)):
                        got.setdefault(j, []).append(v)
                if stats["failed"] >= MAX_FAILURES:
                    stats["stopped"] = "errors"
                    break
                if stats["requests"] - settled_at >= SETTLE_EVERY:
                    settle(batch[-1][-1][0]); settled_at = stats["requests"]
                if stats["requests"] - said >= 100:
                    said = stats["requests"]
                    log(f"  提及窗口 {min((r + step) * BATCH, len(flat))}/{len(flat)}，累计 {stats['tokens']:,} tokens，{time.time() - t0:.0f}s")
        settle(len(jobs))
    stats["pending"] = sum(1 for rows in plan for r in rows if r[2] is None)
    stats["pruned"] = store.prune(keep)
    store.close()

    # 分数与全部提及窗口的分布（均值、标准差、来源基准）
    axes = list(directions)
    order, mats = [], []
    for k, rows in enumerate(plan):
        for i, n, v in rows:
            if v is not None:
                order.append((k, i, n))
                mats.append(v)
    M = np.asarray(mats, np.float32) if mats else np.zeros((0, dim), np.float32)
    raw = {a: (M @ np.asarray(directions[a], np.float32)).astype(np.float64) if len(M) else np.zeros(0) for a in axes}
    sources = [sem["nodes"][i][4] for _, i, _ in order]
    meta = {a: distribution(raw[a], sources, sem.get("src_names") or []) for a in axes}
    rows_out = [None] * len(roster)
    by_company = {}
    for j, (k, i, n) in enumerate(order):
        by_company.setdefault(k, []).append((i, n, j))
    for k in range(len(roster)):
        items = sorted(by_company.get(k, []))
        row = {"i": layer.encode_indices([i for i, _, _ in items]), "w": [n for _, n, _ in items]}
        for a in axes:
            row[a] = [int(round(float(raw[a][j]) * SCORE_SCALE)) for _, _, j in items]
        rows_out[k] = row
    final = [(k, i) for k in range(len(roster)) for i, _, _ in sorted(by_company.get(k, []))]
    pos = {(k, i): j for j, (k, i, _) in enumerate(order)}
    vectors = (M[[pos[x] for x in final]].astype(np.float16) if final else np.zeros((0, dim), np.float16), final)
    stats["scored"] = len(final)
    stats["seconds"] = round(time.time() - t0, 1)
    passage = {"version": VERSION, "model": model, "scale": SCORE_SCALE, "max_windows": MAX_WINDOWS, "axes": meta, "rows": rows_out, "stats": stats}
    return passage, vectors


def distribution(values, sources, src_names, min_source=MIN_SOURCE):
    """一组提及窗口分数的均值、标准差与各来源的基准。sources：每个分数所在笔记的来源编号（语义层 nodes 的第 5 项）。"""
    v = np.asarray(values, np.float64)
    out = {"mean": round(float(v.mean()), 5) if len(v) else None, "std": round(float(v.std()), 5) if len(v) else None, "baseline": {}}
    if len(v):
        src = np.asarray(sources, np.int64)
        for s, name in enumerate(src_names):
            hit = src == s
            if hit.sum() >= min_source:
                out["baseline"][name] = round(float(v[hit].mean()), 5)
    return out


def pair_notes(passage):
    """全部（公司，笔记）按 passage["rows"] 的顺序排成一列时，每一对的笔记在语义层路径表里的下标。"""
    import company_layer as layer
    return [i for row in passage["rows"] for i in layer.decode_indices(row["i"])]


def vector_file(cache_root, built):
    """一代结构的提及窗口向量放在哪个文件：文件名带这一代公司数据的构建时间。"""
    stamp = re.sub(r"\D", "", str(built))
    return Path(cache_root) / "company" / f"pairs-{stamp}.npy"


def save_vectors(cache_root, vectors, built):
    """服务进程算自定义维度用：全部（公司，笔记）的向量按 companies["passage"]["rows"] 的顺序存成一个文件。
    只保留最近几代的文件。"""
    mat, order = vectors
    path = vector_file(cache_root, built)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.stem + ".tmp.npy")
    np.save(tmp, np.asarray(mat, np.float16))
    os.replace(tmp, path)
    meta = path.with_suffix(".json")
    part = meta.with_name(meta.stem + ".tmp.json")
    part.write_text(json.dumps({"version": VERSION, "built": built, "pairs": len(order)}), encoding="utf-8")
    os.replace(part, meta)
    for old in sorted(path.parent.glob("pairs-*.npy"), reverse=True)[KEPT_VECTOR_FILES:]:
        old.unlink(missing_ok=True)
        old.with_suffix(".json").unlink(missing_ok=True)
    return path


def load_vectors(cache_root, built, pairs):
    """读一代结构的提及窗口向量（只读内存映射，float16）。文件不在、或条数对不上这一代的公司数据时返回 None。"""
    path = vector_file(cache_root, built)
    try:
        meta = json.loads(path.with_suffix(".json").read_text(encoding="utf-8"))
        if meta.get("version") != VERSION or meta.get("built") != built or meta.get("pairs") != pairs:
            return None
        mat = np.load(path, mmap_mode="r")
    except (OSError, ValueError):
        return None
    return mat if mat.ndim == 2 and mat.shape[0] == pairs else None


def project(mat, direction, chunk=8192):
    """提及窗口的向量在一个方向上的投影。分块读，不把整个文件转成 float32 放进内存。"""
    d = np.asarray(direction, np.float32)
    out = np.empty(mat.shape[0], np.float64)
    for s in range(0, mat.shape[0], chunk):
        out[s:s + chunk] = np.asarray(mat[s:s + chunk], np.float32) @ d
    return out
