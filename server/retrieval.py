"""检索：向量腿（Store 两段式）+ 关键词腿（ripgrep 现搜）→ 按篇 RRF 融合 → 命中段扩展到标题 section。"""
import os, re, subprocess, time, collections, shutil, logging, hashlib, math
from concurrent.futures import ThreadPoolExecutor
from doc_date import is_trusted
from rerank_models import DEFAULT_RERANK
from excludes import Matcher, note_path
import numpy as np

RE_FM = re.compile(r"\A---\r?\n.*?\r?\n---\r?\n?", re.S)


def find_rg(explicit=None):
    """launchd / 沙箱的 PATH 里通常没有 homebrew，按绝对路径兜底。"""
    cands = [explicit, shutil.which("rg"),
             "/opt/homebrew/bin/rg", "/usr/local/bin/rg", os.path.expanduser("~/.cargo/bin/rg")]
    for d in ("/opt/homebrew/bin", "/usr/local/bin", os.path.expanduser("~/.cargo/bin")):        # 补一次带 homebrew 的 PATH 再找
        cands.append(shutil.which("rg", path=d + os.pathsep + os.environ.get("PATH", "")))
    for c in cands:
        if c and os.path.exists(c) and os.access(c, os.X_OK): return c
    return None

RE_ASCII = re.compile(r"[A-Za-z0-9][A-Za-z0-9+\-./]{1,}")     # 保留含数字的完整词；纯数字在 extract_terms 里丢弃
RE_CJK = re.compile(r"[一-鿿]{2,}")
STOP = set("的 了 和 与 及 或 在 是 有 为 对 于 中 上 下 把 被 让 从 到 以 及其 怎么 怎样 什么 哪些 如何 为什么 是否 多少 最新 情况 影响 意味着 关于 相关 方面 问题 分析 一下 现在 目前 未来 可能 what how why which when the and for with from into about does is are was were will can".split())
HEAD = re.compile(r"^(#{1,6})\s", re.M)
RE_RECENT = re.compile(r"最新|最近|近期|本季|这季|latest|recent|newest|current|now\b|this quarter", re.I)


def extract_terms(query, max_terms=8):
    terms = []
    for m in RE_ASCII.finditer(query):
        t = m.group(0).strip(".-/")
        if len(t) >= 2 and t.lower() not in STOP and re.search(r"[A-Za-z]", t): terms.append(t)   # 纯数字（年份等）不作关键词
    cjk = RE_CJK.findall(query)
    if cjk:
        try:
            import jieba; jieba.setLogLevel(logging.ERROR)
            for run in cjk:
                for w in jieba.cut(run):
                    if len(w) >= 2 and w not in STOP: terms.append(w)
        except ImportError:
            for run in cjk:
                for i in range(len(run) - 1):
                    b = run[i:i + 2]
                    if b not in STOP: terms.append(b)
    seen, out = set(), []
    for t in terms:
        k = t.lower()
        if k not in seen: seen.add(k); out.append(t)
    out.sort(key=lambda t: -len(t))            # 长词更有区分度，先保留
    return out[:max_terms]


class Retriever:
    def __init__(self, cfg, store, indexer, log=print, models=None):
        self.cfg, self.store, self.ix, self.log = cfg, store, indexer, log
        self.models = models          # 在用的重排模型（rerank_models.RerankModels）；没有时用 search.rerank.model
        self.vault = os.path.expanduser(cfg["vault_path"]); self.folder = cfg["folder_name"]
        s = cfg["search"]; self.cands = s.get("candidates", 400); self.expand = s.get("section_expand", True)
        self.max_sec = s.get("max_section_chars", 6000); self.kw_backend = s.get("keyword_backend", "ripgrep")
        self.excl = cfg["index"]["exclude"]; self.model = cfg["embedding"]["model"]
        self.scope = Matcher(cfg["index"].get("include") or ["**/*.md"], self.excl)
        self._text_cache = {}
        self.pool = ThreadPoolExecutor(max_workers=4)
        self.gran = s.get("granularity", {}) or {}
        self.rr = s.get("rerank", {}) or {}
        self.rg = find_rg(s.get("rg_path")) if self.kw_backend == "ripgrep" else None
        if self.kw_backend == "ripgrep" and not self.rg:
            self.log("ripgrep 不可用，关键词腿关闭（可在 config search.rg_path 指定）"); self.kw_backend = "none"
        extract_terms("预热 warm up jieba 词典")        # jieba 首次分词在工作线程里初始化会拿到空词表，启动时先在主线程做一次
        self.graph_cfg = s.get("graph", {}) or {}
        self._graph = None

    def rerank_model(self):
        return self.models.model() if self.models is not None else (self.rr.get("model") or DEFAULT_RERANK)

    def normalize_path(self, path):
        """Accept vault-relative paths or the registered folder prefix; never escape the vault."""
        path = (path or "").replace("\\", "/")
        prefix = self.folder.rstrip("/") + "/"
        if path.casefold().startswith(prefix.casefold()): path = path[len(prefix):]
        elif path.casefold() == self.folder.casefold(): path = ""
        if os.path.isabs(path) or ".." in path.split("/"):
            raise ValueError("path must be relative to the vault")
        return path.removeprefix("./").rstrip("/")

    @staticmethod
    def chunk_key(ch):
        note = hashlib.blake2b((ch["path"] + "\0" + ch["hash"]).encode(), digest_size=12).hexdigest()
        return f"{note}:{ch['idx']}"

    def _allowed_notes(self, path_prefix, after, before, exclude_paths, date_after=None, date_before=None, allowed_paths=None):
        """One authoritative note set for vector, lexical and graph retrieval.

        date_after / date_before 是材料日期（ISO 字符串，两端都含）。设了日期过滤时，只有文件名或 frontmatter 给出的日期才算数：
        没有材料日期的旧记录、以及日期只来自修改时间（doc_date_src=mtime）的笔记都不入选，因为库内整理会批量改动文件时间。
        allowed_paths 是额外的白名单（例如按簇过滤），None 表示不限。"""
        excluded = {self.normalize_path(p) for p in (exclude_paths or [])}
        rows = self.store.cx.execute("SELECT id,path,mtime,content_hash,doc_date,doc_date_src FROM notes").fetchall()
        dated = date_after is not None or date_before is not None
        return {nid: (p, mt, h) for nid, p, mt, h, dd, src in rows
                if (not dated or is_trusted(src))
                and (not path_prefix or p.startswith(path_prefix + "/")) and p not in excluded
                and (allowed_paths is None or p in allowed_paths)
                and (after is None or mt >= after) and (before is None or mt < before)
                and (date_after is None or (dd is not None and dd >= date_after))
                and (date_before is None or (dd is not None and dd <= date_before))}

    # ---------- 文本 ----------
    def note_text(self, rel, expect_hash=None):
        rel = self.normalize_path(rel)
        path = note_path(self.vault, rel, self.scope)
        if path is None:
            return None
        c = self._text_cache.get(rel)
        try:
            st = os.stat(path)
        except OSError:
            return None
        if c and c[0] == st.st_mtime: return c[1]
        try:
            t = path.read_text(encoding="utf-8", errors="ignore")
        except OSError:
            return None
        if len(self._text_cache) > 512: self._text_cache.clear()
        self._text_cache[rel] = (st.st_mtime, t)
        return t

    def chunk_text(self, ch):
        """按偏移从库文件现读；文件已变或映射失败则用备份文本。"""
        if ch["start"] is None: return ch["text"] or ""
        t = self.note_text(ch["path"])
        if t is None: return ch["text"] or ""
        if self.store.hash_text(t) != ch["hash"]:
            return ch["text"] or t[ch["start"]:ch["end"]]
        return t[ch["start"]:ch["end"]]

    def section_of(self, rel, start, end):
        """把 [start,end) 扩到所在标题 section：往前找最近标题行，往后到同级或更高级标题。"""
        t = self.note_text(rel)
        if t is None or start is None: return None
        heads = [(m.start(), len(m.group(1))) for m in HEAD.finditer(t)]
        s_pos, level = 0, 0
        for pos, lv in heads:
            if pos <= start: s_pos, level = pos, lv
            else: break
        e_pos = len(t)
        for pos, lv in heads:
            if pos > start and lv <= (level or 6) and level: e_pos = pos; break
            if pos > start and not level: e_pos = pos; break
        e_pos = max(e_pos, end)
        seg = t[s_pos:e_pos]
        lines = [l for l in seg.splitlines() if l.strip()]
        if lines and sum(1 for l in lines if l.lstrip().startswith("|")) / len(lines) > 0.5:
            return t[start:end]                         # 表格主导的 section 不扩展，只给命中段
        if len(seg) > self.max_sec:                     # 太长就只保留命中段前后各一半预算
            a = max(s_pos, start - self.max_sec // 2); seg = t[a:a + self.max_sec]
        return seg

    @staticmethod
    def best_block(text, terms, min_chars=300, max_chars=1200):
        """在一个 chunk 里挑最贴题的 markdown 块（按标题/空行切），不够长就并入相邻块，并带上最近的标题行。"""
        parts = re.split(r"\n(?=#{1,6}\s)|\n\s*\n", text)
        blocks = [b.strip() for b in parts if b.strip()]
        if not blocks: return text
        low_terms = [t.lower() for t in terms]
        def score(b):
            bl = b.lower(); return sum(1 for t in low_terms if t in bl) + (0.5 if re.search(r"\d", b) else 0)
        best = max(range(len(blocks)), key=lambda i: (score(blocks[i]), -i))
        lo = hi = best; out = blocks[best]
        while len(out) < min_chars and (lo > 0 or hi < len(blocks) - 1):
            if hi < len(blocks) - 1: hi += 1
            elif lo > 0: lo -= 1
            out = "\n\n".join(blocks[lo:hi + 1])
        if not out.lstrip().startswith("#"):
            for i in range(lo - 1, -1, -1):
                if blocks[i].lstrip().startswith("#"): out = blocks[i].splitlines()[0] + "\n\n" + out; break
        return out[:max_chars]

    # ---------- 关键词腿 ----------
    def keyword_notes(self, query, path_prefix=None, allowed_paths=None):
        if self.kw_backend != "ripgrep": return {}
        terms = extract_terms(query)
        if not terms: return {}
        sub = path_prefix.strip("/") if path_prefix else ""
        if sub and not os.path.isdir(os.path.join(self.vault, sub)): return {}
        cmd = [self.rg, "-i", "-o", "-N", "--no-heading", "--with-filename", "--color", "never", "-m", "30", "-g", "*.md", "--no-messages"]
        for g in self.excl: cmd += ["--iglob", "!" + g]
        cmd.append("-F")
        for t in terms: cmd += ["-e", t]
        cmd.append(sub or ".")                                  # 必须显式给路径：不给时 rg 在非终端环境会改读 stdin，返回空
        # 以库根为 cwd、只传相对路径：rg 把带斜杠的 glob（Archive/**、Projects/Drafts/**）按 cwd 锚定，传绝对路径时这类排除会失效
        try:
            out = subprocess.run(cmd, capture_output=True, text=True, timeout=20, cwd=self.vault, stdin=subprocess.DEVNULL).stdout
        except Exception as e:
            self.log(f"rg failed: {e}"); return {}
        hits = collections.defaultdict(set)
        for line in out.splitlines():                           # 常见词能打出几十万行，这里只做字符串切分：join/relpath 曾占关键词腿一半以上时间
            rel, _, m = line.rpartition(":")                    # "rel/path.md:match"，match 里无冒号（词表已过滤），Obsidian 文件名也不允许冒号
            rel = rel[2:] if rel.startswith("./") else rel
            if rel and m and (allowed_paths is None or rel in allowed_paths): hits[rel].add(m.lower())
        import math
        n_scope = max(1, len(allowed_paths)) if allowed_paths is not None else (self.store.cx.execute("SELECT COUNT(*) FROM notes").fetchone()[0] or 1)
        dfc = collections.Counter()
        for ms in hits.values():
            for m in ms: dfc[m] += 1
        idf = {m: math.log(1 + n_scope / max(1, dfc[m])) for m in dfc}
        rare = {m for m in dfc if dfc[m] <= max(3, 0.05 * n_scope)}
        scored, rare_hit = {}, {}
        for rel, ms in hits.items():
            title = os.path.basename(rel).lower()
            score = sum(idf[m] for m in ms) + sum(2 * idf.get(t.lower(), 0.0) for t in terms if t.lower() in title)
            if len(ms) >= 2 or (ms & rare):             # 至少两个词，或命中一个稀有词
                scored[rel] = score; rare_hit[rel] = bool(ms & rare)
        return scored, terms, rare_hit

    # ---------- 主检索 ----------
    def search(self, query, limit=10, path_prefix=None, mtime_after=None, per_note=1,
               hybrid=True, granularity="section", rerank=False, mtime_before=None,
               variants=None, exclude_paths=None, seen_chunk_ids=None, graph=None, max_chars=None,
               date_after=None, date_before=None, allowed_paths=None):
        """Stateless multi-query retrieval. Stable IDs let callers continue without resending evidence.

        Date lower bound is inclusive; upper bound is exclusive (API converts whole dates).
        Material-date bounds (date_after / date_before, ISO strings) are both inclusive and only
        narrow the allowlist; ranking is unchanged. allowed_paths is an optional extra allowlist.
        Every branch uses the same metadata allowlist. Graph is opt-in until its A/B gate passes.
        """
        t0 = time.time()
        if not isinstance(query, str) or not query.strip(): raise ValueError("query must be non-empty")
        if not 1 <= limit <= 50 or not 1 <= per_note <= 5: raise ValueError("limit must be 1..50, per_note 1..5")
        if granularity not in ("block", "chunk", "section"): raise ValueError("invalid granularity")
        if variants is not None and (not isinstance(variants, list) or len(variants) > 2 or any(not isinstance(v, str) or not v.strip() for v in variants)):
            raise ValueError("variants must contain at most two non-empty questions")
        if mtime_after is not None and mtime_before is not None and mtime_after >= mtime_before:
            raise ValueError("mtime_after must precede mtime_before")
        for values, label in ((exclude_paths, "exclude_paths"), (seen_chunk_ids, "seen_chunk_ids")):
            if values is not None and (not isinstance(values, list) or len(values) > 1000 or any(not isinstance(v, str) for v in values)):
                raise ValueError(f"{label} must be a string list (maximum 1000)")
        max_chars = int(max_chars if max_chars is not None else self.cfg["search"].get("max_output_chars", 24000))
        if not 1000 <= max_chars <= 100000: raise ValueError("max_chars must be 1000..100000")
        for value, label in ((date_after, "date_after"), (date_before, "date_before")):
            if value is not None and (not isinstance(value, str) or not re.fullmatch(r"\d{4}-\d{2}-\d{2}", value)):
                raise ValueError(f"{label} must be an ISO date string")
        if date_after is not None and date_before is not None and date_after > date_before:
            raise ValueError("date_after must not be later than date_before")
        if allowed_paths is not None:
            allowed_paths = {self.normalize_path(p) for p in allowed_paths}
        path_prefix = self.normalize_path(path_prefix)
        queries = list(dict.fromkeys([query.strip()] + [v.strip() for v in (variants or [])]))
        allowed = self._allowed_notes(path_prefix, mtime_after, mtime_before, exclude_paths, date_after, date_before, allowed_paths)
        path2id = {v[0]: nid for nid, v in allowed.items()}
        seen = set(seen_chunk_ids or [])
        excluded_cids, seen_notes = set(), set()
        # Resolve stable IDs before vector recall, so already-seen chunks cannot crowd its top-k.
        seen_prefixes = {s.rpartition(":")[0] for s in seen}
        for nid, (p, mt, h) in allowed.items():
            prefix = hashlib.blake2b((p + "\0" + h).encode(), digest_size=12).hexdigest()
            if prefix not in seen_prefixes: continue
            rows = self.store.note_chunks(nid)
            previous = [(s, e) for cid, idx, s, e, vr in rows if f"{prefix}:{idx}" in seen and s is not None]
            for cid, idx, start, end, vr in rows:
                overlap = start is not None and any(max(0, min(end, b)-max(start, a)) / max(1, min(end-start, b-a)) > 0.5 for a, b in previous)
                if f"{prefix}:{idx}" in seen or overlap: excluded_cids.add(cid); seen_notes.add(nid)
        errors, terms, fused, by_note = [], [], collections.Counter(), collections.defaultdict(dict)
        routes, query_hits = collections.defaultdict(set), collections.defaultdict(set)
        timing = dict(embed=0.0, vector=0.0, keyword=0.0, rerank=0.0, graph=0.0)
        graph_info = {"enabled": bool(self.graph_cfg.get("enabled", False) if graph is None else graph), "status": "disabled", "paths": [], "concepts": []}
        if not allowed:
            return {"results": [], "terms": [], "query_count": 0, "queries": queries, "rerank_applied": False, "rerank_model": None,
                    "errors": [], "graph": graph_info, "timing": {**timing, "total": round(time.time() - t0, 3)}, "budget_exhausted": False}
        K = 60.0
        for qi, q in enumerate(queries):
            weight = 1.0 if qi == 0 else 0.7
            terms.extend(extract_terms(q))
            future = self.pool.submit(self.keyword_notes, q, path_prefix, path2id) if hybrid else None
            t = time.time(); qv = self.ix.embed_query(q); timing["embed"] += time.time() - t
            t = time.time()
            hits = self.store.search(qv, k=max(limit * 3, 30), candidates=self.cands,
                                     allowed_note_ids=set(allowed), exclude_chunk_ids=excluded_cids)
            timing["vector"] += time.time() - t
            ranked_notes = []
            for cid, nid, idx, score in hits:
                if nid not in allowed or cid in excluded_cids: continue
                if nid not in ranked_notes: ranked_notes.append(nid)
                by_note[nid][cid] = max(score, by_note[nid].get(cid, -1.0))
                routes[nid].add("vector"); query_hits[nid].add(qi)
            vrank = {nid: i for i, nid in enumerate(ranked_notes)}
            for nid, rank in vrank.items(): fused[nid] += weight / (K + rank)
            if future:
                t = time.time(); kw = future.result(); timing["keyword"] += time.time() - t
                if kw:
                    scores, _, rare = kw
                    ranked = sorted(((p, sc) for p, sc in scores.items() if p in path2id), key=lambda x: (-x[1], x[0]))
                    for rank, (p, sc) in enumerate(ranked):
                        nid = path2id[p]
                        if nid in vrank: fused[nid] += weight * 0.5 / (K + rank)
                        elif rare.get(p): fused[nid] += weight * 0.7 / (K + rank)
                        else: continue
                        routes[nid].add("keyword"); query_hits[nid].add(qi)
        terms = list(dict.fromkeys(terms))
        if RE_RECENT.search(query):
            for rank, nid in enumerate(sorted(fused, key=lambda n: (-allowed[n][1], allowed[n][0]))):
                fused[nid] += 0.35 / (K + rank)
        base_ids = sorted(fused, key=lambda n: (-fused[n], allowed[n][0]))
        graph_ids = []
        if graph_info["enabled"]:
            t = time.time()
            try:
                if self._graph is None:
                    from graph_retrieval import GraphCandidates
                    runtime_graph = os.path.join(os.path.dirname(os.path.dirname(__file__)), ".cache", "graph.json")
                    self._graph = GraphCandidates(self.vault, graph_path=self.graph_cfg.get("path") or (runtime_graph if os.path.exists(runtime_graph) else None))
                graph_info.update(self._graph.candidates(query, set(path2id), limit=int(self.graph_cfg.get("max_notes", 8))))
                for rank, p in enumerate(graph_info.get("paths", [])):
                    if p not in path2id: continue
                    nid = path2id[p]; graph_ids.append(nid); routes[nid].add("graph")
                    fused[nid] += 0.3 / (K + rank)
            except Exception as e:
                graph_info.update(status="unavailable", error=str(e)); errors.append({"stage": "graph", "error": str(e)})
            timing["graph"] += time.time() - t
        take = max(limit, int(self.rr.get("top_n", 30))) if rerank else limit
        # Keep the same candidate/rerank budget in A/B. Reserve only a bounded graph slice.
        additions = [nid for nid in graph_ids if nid not in base_ids[:take]]
        reserve = min(len(additions), max(1, take // 4)) if additions else 0
        selected = base_ids[:take - reserve] + additions[:reserve]
        if not selected: selected = graph_ids[:take]
        cands = []
        evidence_n = min(3, max(per_note, int(self.cfg["search"].get("evidence_chunks", 2)))) if rerank else per_note
        for nid in selected:
            # Score body chunks, not title occurrence. Include best semantic candidates and lexical evidence.
            chs = {cid: sc for cid, sc in by_note.get(nid, {}).items() if cid not in excluded_cids}
            body = self._evidence_chunks(nid, terms, exclude_ids=excluded_cids, limit=evidence_n)
            lexical_scores = {cid: sc for cid, sc in body}
            candidates = set(chs) | set(lexical_scores)
            sem_rank = {cid: i for i, cid in enumerate(sorted(chs, key=lambda c: (-chs[c], c)))}
            lex_rank = {cid: i for i, (cid, _) in enumerate(body)}
            def chunk_rank(cid):
                return (1.0 / (10 + sem_rank[cid]) if cid in sem_rank else 0.0) + (1.0 / (10 + lex_rank[cid]) if cid in lex_rank else 0.0)
            for cid in sorted(candidates, key=lambda c: (-chunk_rank(c), c))[:evidence_n]:
                ch = self.store.chunk(cid)
                if not ch or ch["note_id"] not in allowed or self.chunk_key(ch) in seen: continue
                raw = self.chunk_text(ch)
                evidence = self.best_block(raw, terms, min_chars=600, max_chars=3400)
                headings = self._heading_context(ch)
                cands.append(dict(nid=nid, ch=ch, text=raw, cosine=chs.get(cid, 0.0), score=chs.get(cid, 0.0),
                                  evidence=f"{ch['title']}\n{headings}\n{evidence}", fused=fused[nid]))
        applied, rerank_model = False, None
        if rerank and cands:
            t = time.time()
            rerank_model = self.rerank_model()
            try:
                # Rank all bounded candidates, then dedup by note/section; top_k=limit would underfill after dedup.
                order = self.ix.rerank(query, [c["evidence"] for c in cands], model=rerank_model, top_k=len(cands))
                if len(order) != len(cands) or {i for i, _ in order} != set(range(len(cands))) or any(not math.isfinite(float(s)) for _, s in order):
                    raise ValueError("reranker returned incomplete or invalid candidate scores")
                cands = [{**cands[i], "score": score} for i, score in order]; applied = True
            except Exception as e:
                self.log(f"rerank failed ({rerank_model}), fallback to fusion order: {e}"); errors.append({"stage": "rerank", "error": str(e), "model": rerank_model})
            timing["rerank"] += time.time() - t
        results, counts, fingerprints, spans = [], collections.Counter(), set(), collections.defaultdict(list)
        used, exhausted = 0, False
        for c in cands:
            ch, nid = c["ch"], c["nid"]
            if nid not in allowed or ch["id"] in excluded_cids or counts[nid] >= per_note: continue
            start, end = ch["start"], ch["end"]
            if start is not None and any(max(0, min(end, b)-max(start, a)) / max(1, min(end-start, b-a)) > 0.5 for a, b in spans[nid]): continue
            if granularity == "block": shown = self.best_block(c["text"], terms)
            elif granularity == "chunk" or not self.expand or nid in seen_notes: shown = c["text"]
            else: shown = self.section_of(ch["path"], start, end) or c["text"]
            fp = re.sub(r"\s+", "", shown).casefold()
            if fp in fingerprints: continue
            r = self._fmt(ch, shown, c["score"], c["fused"], "+".join(sorted(routes[nid])) + ("+rerank" if applied else ""))
            r.update(chunk_id=self.chunk_key(ch), start=start, end=end, cosine=round(float(c["cosine"]), 4),
                     rerank_applied=applied, matched_queries=sorted(query_hits[nid]), is_new=True)
            if used + len(r["chunk_text"]) > max_chars:
                # Do not split a Markdown table/equation mid-token just to exhaust the character allowance.
                compact = self.best_block(c["text"], terms, min_chars=300, max_chars=1200)
                r = {**r, **self._fmt(ch, compact, c["score"], c["fused"], r["how"]), "budget_compacted": True}
                if used + len(r["chunk_text"]) > max_chars: exhausted = True; continue
            r["covered_chunk_ids"] = [r["chunk_id"]]
            full = self.note_text(ch["path"]) or ""
            visible = r["chunk_text"].split("NOTE BLOCK CONTENT:\n\n", 1)[-1]
            pos = full.find(visible, max(0, (start or 0) - self.max_sec))
            if pos >= 0:
                for cid, idx, a, b, vr in self.store.note_chunks(nid):
                    if a is not None and max(0, min(pos+len(visible), b)-max(pos, a)) / max(1, b-a) > 0.5:
                        key = self.chunk_key({**ch, "idx": idx})
                        if key not in r["covered_chunk_ids"]: r["covered_chunk_ids"].append(key)
            used += len(r["chunk_text"]); results.append(r); counts[nid] += 1; fingerprints.add(fp)
            if start is not None: spans[nid].append((start, end))
            if len(results) >= limit: break
        timing["total"] = time.time() - t0
        return {"results": results, "terms": terms, "queries": queries, "query_count": len(queries),
                "rerank_applied": applied, "rerank_model": rerank_model if applied else None, "errors": errors, "graph": graph_info,
                "candidate_notes": len(selected), "candidate_chunks": len(cands), "output_chars": used,
                "candidate_paths": [allowed[nid][0] for nid in selected],
                "budget_exhausted": exhausted, "timing": {k: round(v, 3) for k, v in timing.items()}}

    def timeline(self, query, buckets, per_bucket=3, path_prefix=None, allowed_paths=None, exclude_paths=None,
                 seen_chunk_ids=None, same_dir_cap=2, floor_ratio=0.75, max_chars=None, granularity="block"):
        """按时间分桶取证。buckets: [(标签, 材料日期下限, 上限)]，ISO 字符串、两端都含、升序。

        查询只嵌入一次；每个桶各自做向量检索、在桶内按相关度取前 per_bucket 篇（一篇一段、同目录限额），
        桶与桶之间不比较分数，结果按时间排列。相关度低于“全局最好成绩 × floor_ratio”的候选不取：
        那个时间段就明确标为没有足够相关的材料，并给出最接近的一篇，不为了凑数塞进不相关的内容。
        """
        from semantic_web import dir_key
        t0 = time.time()
        if not isinstance(query, str) or not query.strip(): raise ValueError("query must be non-empty")
        if not buckets or len(buckets) > 36: raise ValueError("timeline needs 1..36 periods")
        if not 1 <= per_bucket <= 8: raise ValueError("per_period must be 1..8")
        if granularity not in ("block", "chunk", "section"): raise ValueError("invalid granularity")
        if not 0 < floor_ratio <= 1: raise ValueError("floor_ratio must be in (0, 1]")
        max_chars = int(max_chars if max_chars is not None else self.cfg["search"].get("max_output_chars", 24000))
        if not 1000 <= max_chars <= 100000: raise ValueError("max_chars must be 1000..100000")
        if allowed_paths is not None:
            allowed_paths = {self.normalize_path(p) for p in allowed_paths}
        path_prefix = self.normalize_path(path_prefix)
        allowed = self._allowed_notes(path_prefix, None, None, exclude_paths, buckets[0][1], buckets[-1][2], allowed_paths)
        dates = {nid: dd for nid, dd, src in self.store.cx.execute("SELECT id, doc_date, doc_date_src FROM notes WHERE doc_date IS NOT NULL") if nid in allowed and is_trusted(src)}
        seen = set(seen_chunk_ids or [])
        terms = extract_terms(query)
        t = time.time(); qv = self.ix.embed_query(query.strip()); embed_s = time.time() - t
        raw, vector_s = [], 0.0
        for label, lo, hi in buckets:
            ids = {nid for nid, dd in dates.items() if lo <= dd <= hi}
            t = time.time()
            hits = self.store.search(qv, k=max(per_bucket * 6, 24), candidates=self.cands, allowed_note_ids=ids) if ids else []
            vector_s += time.time() - t
            best = {}
            for cid, nid, idx, score in hits:
                if nid in ids and (nid not in best or score > best[nid][1]):
                    best[nid] = (cid, score)
            raw.append((label, lo, hi, len(ids), sorted(best.items(), key=lambda x: (-x[1][1], allowed[x[0]][0]))))
        top = max((c[0][1][1] for *_, c in raw if c), default=0.0)
        floor = top * floor_ratio
        budget = max(600, max_chars // max(1, len(buckets)))
        out, covered, used = [], [], 0
        for label, lo, hi, n_notes, cands in raw:
            items, dirs, used_here = [], collections.Counter(), 0
            for nid, (cid, score) in cands:
                if score < floor or len(items) >= per_bucket: break
                ch = self.store.chunk(cid)
                if not ch or self.chunk_key(ch) in seen: continue
                key = dir_key(ch["path"])
                if same_dir_cap and dirs[key] >= same_dir_cap: continue
                text = self.chunk_text(ch)
                if granularity == "block": shown = self.best_block(text, terms, min_chars=300, max_chars=min(1200, budget))
                elif granularity == "chunk" or not self.expand: shown = text
                else: shown = self.section_of(ch["path"], ch["start"], ch["end"]) or text
                if used_here + len(shown) > budget and items:
                    shown = self.best_block(text, terms, min_chars=200, max_chars=max(300, budget - used_here))
                r = self._fmt(ch, shown, score, 0.0, "vector")
                r.update(chunk_id=self.chunk_key(ch), start=ch["start"], end=ch["end"], cosine=round(float(score), 4), period=label)
                items.append(r); dirs[key] += 1; used_here += len(shown); covered.append(r["chunk_id"])
            row = {"period": label, "from": lo, "to": hi, "notes_in_period": n_notes, "above_floor": sum(1 for _, (_, s) in cands if s >= floor), "items": items}
            if not items:
                if not n_notes: row["note"] = "这个时间段没有已索引且带材料日期的笔记"
                elif not cands: row["note"] = "这个时间段的笔记里没有检索到候选"
                else:
                    ch = self.store.chunk(cands[0][1][0])
                    row["note"] = "这个时间段没有足够相关的材料"
                    row["closest"] = {"path": f"{self.folder}/{ch['path']}", "doc_date": ch.get("doc_date"), "cosine": round(float(cands[0][1][1]), 4)} if ch else None
            used += used_here; out.append(row)
        return {"query": query.strip(), "terms": terms, "periods": out, "best_cosine": round(float(top), 4), "floor": round(float(floor), 4),
                "floor_ratio": floor_ratio, "covered_chunk_ids": covered, "output_chars": used,
                "timing": {"embed": round(embed_s, 3), "vector": round(vector_s, 3), "total": round(time.time() - t0, 3)}}

    def _heading_context(self, ch):
        t = self.note_text(ch["path"]) or ""
        if ch["start"] is None: return ""
        stack = []
        for m in re.finditer(r"^(#{1,6})\s+([^\n]+)", t, re.M):
            if m.start() > ch["start"]: break
            level = len(m.group(1))
            stack = [(lv, title) for lv, title in stack if lv < level]
            stack.append((level, m.group(2)))
        return " > ".join(title for lv, title in stack)[-600:]

    def _evidence_chunks(self, nid, terms, exclude_ids=None, limit=2):
        """Rank candidate body slices by discriminative term coverage and proximity."""
        rows = self.store.cx.execute("SELECT c.id,c.start,c.end,c.text,n.path FROM chunks c JOIN notes n ON n.id=c.note_id WHERE c.note_id=? ORDER BY c.idx", (nid,)).fetchall()
        if not rows: return []
        full = self.note_text(rows[0][4]) or ""
        texts = []
        for cid, start, end, fallback, path in rows:
            if cid in (exclude_ids or set()): continue
            text = full[start:end] if start is not None else (fallback or "")
            texts.append((cid, RE_FM.sub("", text)))
        low_terms = [t.lower() for t in terms]
        df = {t: sum(t in s.lower() for cid, s in texts) for t in low_terms}
        ranked = []
        for cid, text in texts:
            # Heading-only/title matches should not beat body evidence with several query concepts.
            body = re.sub(r"^#{1,6}\s+.*$", "", text, flags=re.M).lower()
            matches = [(t, body.find(t)) for t in low_terms if t in body]
            score = sum(math.log(1 + len(texts) / max(1, df[t])) for t, _ in matches)
            if len(matches) >= 2:
                positions = [p for _, p in matches]
                score += len(matches) / (1 + (max(positions) - min(positions)) / 500)
            ranked.append((cid, score))
        return sorted(ranked, key=lambda x: (-x[1], x[0]))[:limit]

    def note_neighbors(self, note_id, k=30):
        """按篇的向量近邻：[(note_id, score)]，最多 k 篇，按相似度降序；笔记没有向量时返回 None。"""
        mv = self.store.note_vectors_mean(note_id)
        if mv is None: return None
        hits = self.store.search(mv, k=k * 3, candidates=max(self.cands, k * 6), exclude_note=note_id)
        seen, out = set(), []
        for cid, nid, idx, sc in hits:
            if nid == note_id or nid in seen: continue
            seen.add(nid); out.append((nid, float(sc)))
            if len(out) >= k: break
        return out

    def related(self, rel, limit=10):
        n = self.store.note_by_path(rel)
        if not n: return None
        mv = self.store.note_vectors_mean(n["id"])
        if mv is None: return None
        hits = self.store.search(mv, k=limit * 3, candidates=self.cands, exclude_note=n["id"])
        seen, out = set(), []
        for cid, nid, idx, sc in hits:
            if nid == n["id"] or nid in seen: continue
            seen.add(nid); ch = self.store.chunk(cid)
            if ch: out.append(self._fmt(ch, self.chunk_text(ch), sc, sc, "vector"))
            if len(out) >= limit: break
        return out

    def _fmt(self, ch, text, score, fused, how):
        text = RE_FM.sub("", text, count=1) if text.lstrip().startswith("---") else text
        return {"path": f"{self.folder}/{ch['path']}", "score": round(float(score), 4), "fused": round(float(fused), 5), "how": how,
                "title": ch["title"], "mtime": int(ch["mtime"] * 1000), "ctime": None, "file_name": os.path.basename(ch["path"]),
                "chunk_index": ch["idx"], "total_chunks": ch["total"], "metadata": None, "embedding_model": self.model,
                "tags": None, "extension": None, "created_at": None, "nchars": len(text),
                "doc_date": ch.get("doc_date"), "doc_date_src": ch.get("doc_date_src"),
                "chunk_text": f"\n\nNOTE TITLE: [[{ch['title']}]]\n\nNOTE BLOCK CONTENT:\n\n{text}",
                "snippet": re.sub(r"\s+", " ", text.strip())[:220]}
