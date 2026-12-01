"""索引器：把笔记送 Voyage context-4 做 auto-chunk 与 contextualized embedding，写入 Store。"""
import os, re, time, json, threading, collections
from concurrent.futures import ThreadPoolExecutor
import numpy as np
import voyageai
from excludes import Matcher, note_path
from doc_date import material_date

RE_FM = re.compile(r"\A---\r?\n.*?\r?\n---\r?\n?", re.S)
RE_H = re.compile(r"^(#{1,2})\s", re.M)


class TokenBucket:
    """滑动 60 秒窗口限流 + 可选的每日预算。daily 为 0/None 表示不设日上限。
    设了日上限时它只约束增量（watcher）嵌入；全量/补齐扫描传 unlimited=True 绕过。多线程共用一个实例。"""
    def __init__(self, tpm, daily=0):
        self.tpm, self.daily = tpm, (daily or 0); self.win = collections.deque(); self.day = time.strftime("%Y-%m-%d"); self.used = 0
        self.lock = threading.Lock()
    def acquire(self, n, unlimited=False):
        with self.lock:
            today = time.strftime("%Y-%m-%d")
            if today != self.day: self.day, self.used = today, 0
            if self.daily and not unlimited and self.used + n > self.daily:
                raise RuntimeError(f"daily token budget exceeded ({self.used}+{n} > {self.daily})")
            while True:
                now = time.time()
                while self.win and self.win[0][0] < now - 60: self.win.popleft()
                if sum(t for _, t in self.win) + n <= self.tpm: break
                time.sleep(1.0)
            self.win.append((time.time(), n)); self.used += n


class QueryVectors:
    """问句向量的进程内缓存：同一句话只向 Voyage 取一次，之后的请求拿到同一个向量。

    Voyage 对同一句话会交替返回两种略有不同的向量（两者余弦约 0.998），请求同时到达时更常见。
    不缓存的话，同一个问题前后两次的结果会在名次接近的地方差一两条。
    几个线程同时要同一句时只有一个去取，其余等它取回。size 为 0 时不缓存。"""
    def __init__(self, fetch, size=2048):
        self.fetch, self.size = fetch, max(0, int(size or 0))
        self.rows, self.waiting, self.lock = collections.OrderedDict(), {}, threading.Lock()
        self.hits = self.misses = 0

    def get(self, q):
        if not self.size:
            with self.lock: self.misses += 1
            return np.asarray(self.fetch(q), np.float32)
        while True:
            with self.lock:
                v = self.rows.get(q)
                if v is not None:
                    self.rows.move_to_end(q); self.hits += 1
                    return v
                gate = self.waiting.get(q); mine = gate is None
                if mine: gate = self.waiting[q] = threading.Event()
            if not mine:
                gate.wait(timeout=60)                   # 别的线程正在取同一句，等它取回再看缓存
                continue
            try:
                v = np.asarray(self.fetch(q), np.float32); v.setflags(write=False)
                with self.lock:
                    self.misses += 1; self.rows[q] = v
                    while len(self.rows) > self.size: self.rows.popitem(last=False)
                return v
            finally:
                with self.lock: self.waiting.pop(q, None)
                gate.set()

    def stats(self):
        with self.lock:
            return {"size": len(self.rows), "limit": self.size, "hits": self.hits, "misses": self.misses}


class Indexer:
    def __init__(self, cfg, store, log=print):
        e = cfg["embedding"]; self.cfg = cfg; self.store = store; self.log = log
        self.model, self.dim = e["model"], e["dimension"]
        self.chunk_size, self.overlap = e["chunk_size"], e["chunk_overlap"]
        self.batch_docs, self.batch_tokens = e["batch_docs"], e["batch_tokens"]
        self.bucket = TokenBucket(e["tpm_limit"], e.get("daily_token_budget") or 0)
        self.parallel = max(1, int(e.get("parallel_requests", 4)))     # 同时在 Voyage 排队的请求数
        self.vault = os.path.expanduser(cfg["vault_path"])
        self.match = Matcher(cfg["index"]["include"], cfg["index"]["exclude"])
        self.min_chars = cfg["index"].get("min_chars", 40)
        self.vo = voyageai.Client()
        self.tokens_total = 0; self._tlock = threading.Lock()
        self.qvec = QueryVectors(self.fetch_query_vector, (cfg.get("search") or {}).get("query_cache", 2048))

    # ---------- 文件枚举 ----------
    def iter_paths(self):
        for root, dirs, files in os.walk(self.vault):
            rel_root = os.path.relpath(root, self.vault).replace(os.sep, "/")
            rel_root = "" if rel_root == "." else rel_root + "/"
            # 一个目录下任何 .md 都不可能通过时整枝剪掉（用假文件名探测）
            dirs[:] = [d for d in dirs if self.match.allowed(f"{rel_root}{d}/probe.md")
                       or self.match.allowed(f"{rel_root}{d}/sub/probe.md")]
            for f in files:
                rel = rel_root + f
                if self.match.allowed(rel): yield rel

    @staticmethod
    def est_tokens(text): return int(len(text) / 2.2) + 1     # 中英混排保守估计

    def read_note(self, rel):
        ap = note_path(self.vault, rel, self.match)
        if ap is None:
            return None
        try:
            raw = ap.read_text(encoding="utf-8", errors="ignore")
        except OSError:
            return None
        st = os.stat(ap)
        title = os.path.basename(rel)[:-3] if rel.endswith(".md") else os.path.basename(rel)
        doc_date, doc_src = material_date(rel, raw[:4096], st.st_mtime)
        return dict(rel=rel, title=title, text=raw, mtime=st.st_mtime, size=st.st_size, doc_date=doc_date, doc_date_src=doc_src)

    def seg_cap(self): return int(self.batch_tokens * 0.9)

    def segments(self, text):
        """超过单请求上限的笔记按一二级标题切段：逐节贪心合并，加上这一节会超限就先收掉当前段；
        单节仍超限的按字符硬切。每段各自作为一篇文档嵌入。返回 [(base_offset, seg_text)]"""
        cap = self.seg_cap()
        if self.est_tokens(text) <= cap: return [(0, text)]
        cuts = [0] + [m.start() for m in RE_H.finditer(text) if m.start() > 0] + [len(text)]
        segs, start = [], 0
        for a, b in zip(cuts, cuts[1:]):
            if b > a and start < a and self.est_tokens(text[start:b]) > cap:
                segs.append((start, text[start:a])); start = a
        if start < len(text): segs.append((start, text[start:]))
        out, step = [], int(cap * 2.2)               # 硬切按字符，与 est_tokens 口径一致
        for base, seg in segs:
            for i in range(0, len(seg), step): out.append((base + i, seg[i:i + step]))
        return out

    # ---------- 嵌入 ----------
    def embed_docs(self, docs, unlimited=False):
        """docs: [str] → (results: [ (chunk_texts, embeddings) ], total_tokens, chunker_version)。可在工作线程里并发调用。"""
        est = sum(self.est_tokens(d) for d in docs)
        self.bucket.acquire(est, unlimited=unlimited)
        for attempt in range(6):
            try:
                r = self.vo.contextualized_embed(inputs=docs, model=self.model, input_type="document",
                                                 enable_auto_chunking=True, chunk_size=self.chunk_size,
                                                 chunk_overlap=self.overlap, output_dimension=self.dim)
                with self._tlock: self.tokens_total += r.total_tokens
                cv = getattr(r, "chunker_version", None)
                return [(res.chunk_texts, res.embeddings) for res in r.results], r.total_tokens, cv
            except voyageai.error.RateLimitError:
                self.log(f"  Voyage 限流(429)，{2 ** attempt + 1}s 后重试"); time.sleep(2 ** attempt + 1)
            except voyageai.error.InvalidRequestError as e:
                if len(docs) > 1:                    # 超限就对半拆
                    h = len(docs) // 2
                    a, ta, cva = self.embed_docs(docs[:h], unlimited); b, tb, cvb = self.embed_docs(docs[h:], unlimited)
                    return a + b, ta + tb, cva or cvb
                raise
            except Exception as e:
                if attempt == 5: raise
                time.sleep(2 ** attempt + 1)
        raise RuntimeError("embed failed")

    def rerank(self, query, docs, model, top_k=10):
        """返回 [(原下标, 相关度)]，按相关度降序。失败抛异常由调用方回退。model 由调用方给出（在用的模型见 rerank_models）。"""
        for attempt in range(3):
            try:
                r = self.vo.rerank(query, docs, model=model, top_k=top_k)
                return [(x.index, float(x.relevance_score)) for x in r.results]
            except voyageai.error.RateLimitError:
                time.sleep(2 ** attempt + 1)
        raise RuntimeError("rerank failed")

    def fetch_query_vector(self, q):
        r = self.vo.contextualized_embed(inputs=[q], model=self.model, input_type="query", output_dimension=self.dim)
        return np.asarray(r.results[0].embeddings[0], np.float32)

    def embed_query(self, q):
        """问句的向量。同一句话在进程存活期间只取一次，返回的数组只读。"""
        return self.qvec.get(q)

    # ---------- 写入 ----------
    @staticmethod
    def map_offsets(full, base, chunk_texts):
        """把 chunk 文本定位回原文，返回 [(start, end, fallback_text)]；找不到就存备份文本。"""
        out, cursor = [], 0
        for t in chunk_texts:
            i = full.find(t, max(0, cursor - 64))
            if i < 0: i = full.find(t)
            if i < 0:
                out.append((None, None, t))
            else:
                out.append((base + i, base + i + len(t), None)); cursor = i + max(1, len(t) - 400)
        return out

    def index_notes(self, notes, unlimited=False):
        """notes: [read_note dict]。按 token 预算分批，最多 parallel_requests 个请求同时在 Voyage 排队；
        写入始终在调用线程按批次顺序进行（sqlite / Qdrant 不并发写）。一篇笔记切成多段时，等所有段都回来再一次写入，
        避免后一段覆盖前一段。unlimited=True 时不受每日预算约束（全量/补齐扫描）。"""
        jobs, nseg = [], {}                          # (note, base_offset, seg_text)；每篇笔记的段数
        for n in notes:
            body = n["text"]
            if len(body.strip()) < self.min_chars: continue
            segs = self.segments(body); nseg[n["rel"]] = len(segs)
            for base, seg in segs: jobs.append((n, base, seg))
        batches, i = [], 0
        while i < len(jobs):
            batch, tok = [], 0
            while i < len(jobs) and len(batch) < self.batch_docs and tok + self.est_tokens(jobs[i][2]) <= self.batch_tokens:
                batch.append(jobs[i]); tok += self.est_tokens(jobs[i][2]); i += 1
            if not batch: batch.append(jobs[i]); i += 1
            batches.append(batch)
        if len(batches) > 1: self.log(f"  {len(jobs)} 段 / {len(batches)} 批，{self.parallel} 路并发")
        partial = collections.defaultdict(list)      # rel -> [(base, texts, embs, tokens, chunker_version)]，凑齐全部段才写
        done, k = 0, 0
        pool = ThreadPoolExecutor(max_workers=self.parallel); pending = collections.deque()
        try:
            while k < len(batches) or pending:
                while k < len(batches) and len(pending) < self.parallel * 2:     # 最多预提交两倍并发数，内存有界
                    b = batches[k]; pending.append((b, pool.submit(self.embed_docs, [j[2] for j in b], unlimited))); k += 1
                batch, fut = pending.popleft()
                results, total, cv = fut.result()    # 某批最终失败即抛出：未开始的批取消，已写入的笔记保留，下次按哈希续跑
                blen = max(1, sum(len(j[2]) for j in batch))
                for (n, base, seg), (texts, embs) in zip(batch, results):
                    rel = n["rel"]; partial[rel].append((base, texts, embs, total * len(seg) / blen, cv))
                    if len(partial[rel]) < nseg[rel]: continue
                    parts = sorted(partial.pop(rel), key=lambda x: x[0]); chunks, vecs = [], []
                    for base_, texts_, embs_, _, _ in parts:
                        chunks += self.map_offsets(n["text"], base_, texts_); vecs += list(embs_)
                    tok_note = int(sum(p[3] for p in parts)); cvn = next((p[4] for p in parts if p[4]), None)
                    self.store.upsert_note(rel, n["title"], n["mtime"], n["size"], n["text"], tok_note, cvn, chunks, np.asarray(vecs, np.float32),
                                           doc_date=n.get("doc_date"), doc_date_src=n.get("doc_date_src"))
                    done += 1
                self.store.flush()
                self.log(f"  batch {len(batch)} docs / {total} tokens → 累计 {self.tokens_total:,} tokens, {done} notes")
        finally:
            pool.shutdown(wait=True, cancel_futures=True)
        return done

    def needs_index(self, n):
        cur = self.store.note_by_path(n["rel"])
        return cur is None or cur["content_hash"] != self.store.hash_text(n["text"])

    def full_index(self, limit=None, only_prefix=None):
        todo = []
        for rel in self.iter_paths():
            if only_prefix and not rel.startswith(only_prefix): continue
            n = self.read_note(rel)
            if n and self.needs_index(n): todo.append(n)
            if limit and len(todo) >= limit: break
        self.log(f"待索引 {len(todo)} 篇")
        t0 = time.time(); done = self.index_notes(todo, unlimited=True)     # 全量/补齐扫描不受日上限约束
        self.log(f"完成 {done} 篇，{time.time()-t0:.0f}s，{self.tokens_total:,} tokens")
        return done

    def remove_missing(self):
        present = set(self.iter_paths()); gone = 0
        for (p,) in self.store.cx.execute("SELECT path FROM notes").fetchall():
            if p not in present: self.store.delete_note(p); gone += 1
        self.store.flush(); return gone

    def backfill_doc_dates(self, limit=None):
        """给 2026-09-18 之前索引、没有材料日期的笔记补 doc_date：读文件头看文件名与 frontmatter，文件不在了就退回索引里的 mtime。
        只写 sqlite 两列，不动向量，不调 Voyage。返回补齐篇数。"""
        q = "SELECT id, path, mtime FROM notes WHERE doc_date IS NULL ORDER BY id"
        rows = self.store.cx.execute(q + (f" LIMIT {int(limit)}" if limit else "")).fetchall()
        done = 0
        for nid, rel, mtime in rows:
            head = ""
            try:
                with open(os.path.join(self.vault, rel), encoding="utf-8", errors="ignore") as f: head = f.read(4096)
            except OSError:
                pass
            dd, src = material_date(rel, head, mtime)
            self.store.set_doc_date(nid, dd, src); done += 1
            if done % 2000 == 0: self.store.flush()
        self.store.flush()
        return done

    def migrate_segments(self):
        """一次性修复（2026-09-13 之前的版本）：超长笔记分段送嵌入时，后一段的写入覆盖了前一段，库里只剩最后一段的向量。
        删掉这些笔记的记录，让随后的补齐扫描按哈希重做。用 data_dir 里的标记文件保证只跑一次。返回清掉的笔记数。"""
        marker = os.path.join(self.store.dir, "migrated_segments")
        if os.path.exists(marker): return 0
        cap_chars = int((self.seg_cap() - 1) * 2.2)          # 与 segments() 的分段阈值一致（略偏保守）
        rows = self.store.cx.execute("SELECT path FROM notes WHERE nchars > ?", (cap_chars,)).fetchall()
        for (p,) in rows: self.store.delete_note(p)
        self.store.cx.commit(); self.store.flush()
        open(marker, "w").write(time.strftime("%Y-%m-%d %H:%M"))
        return len(rows)
