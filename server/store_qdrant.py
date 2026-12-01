"""存储层（Qdrant 版）：sqlite 存笔记与 chunk 元数据（偏移，不存正文副本），Qdrant 存向量。

与 store.py 同一套接口，retrieval / indexer / miyo_api 不用改。
Qdrant 侧：collection 一个，Cosine，HNSW，int8 标量量化常驻内存、原始向量放磁盘；
payload = note_id / idx / mtime / dirs（祖先目录列表，用来做 path 前缀过滤）。
"""
import os, sqlite3, time, hashlib, threading, collections
import numpy as np
from qdrant_client import QdrantClient, models as qm
from store import ensure_doc_date_columns, SerialConnection


def norm(v):
    v = np.asarray(v, dtype=np.float32)
    n = np.linalg.norm(v, axis=-1, keepdims=True); n[n == 0] = 1
    return v / n


def ancestors(rel):
    parts = rel.replace("\\", "/").split("/")[:-1]
    return ["/".join(parts[:i]) for i in range(1, len(parts) + 1)]


class Store:
    def __init__(self, data_dir, dim, qdrant_url="http://127.0.0.1:6333", collection="metalayer_public_chunks", api_key=None):
        self.dir = os.path.expanduser(data_dir); os.makedirs(self.dir, exist_ok=True)
        self.dim, self.coll = dim, collection
        self.cx = SerialConnection(sqlite3.connect(os.path.join(self.dir, "meta.sqlite"), check_same_thread=False))
        self.cx.execute("PRAGMA journal_mode=WAL")
        self.lock = threading.RLock(); self.dirty = False
        self.q = QdrantClient(url=qdrant_url, api_key=api_key, timeout=60)
        self._schema()
        for i in range(30):                    # launchd 里 Qdrant 可能比我们晚起来，等它最多 60 秒
            try: self._ensure_collection(); break
            except Exception as e:
                if i == 29: raise
                time.sleep(2)

    def _schema(self):
        self.cx.executescript("""
        CREATE TABLE IF NOT EXISTS notes(
          id INTEGER PRIMARY KEY, path TEXT UNIQUE, title TEXT, mtime REAL, size INT, nchars INT,
          tokens INT, chunk_count INT, content_hash TEXT, chunker_version TEXT, indexed_at REAL, status TEXT);
        CREATE TABLE IF NOT EXISTS chunks(
          id INTEGER PRIMARY KEY, note_id INT, idx INT, start INT, end INT, text TEXT, nchars INT, vec_row INT);
        CREATE INDEX IF NOT EXISTS ix_chunks_note ON chunks(note_id);
        CREATE TABLE IF NOT EXISTS meta(k TEXT PRIMARY KEY, v TEXT);
        """)
        ensure_doc_date_columns(self.cx)

    def _ensure_collection(self):
        if self.q.collection_exists(self.coll): return
        self.q.create_collection(
            self.coll,
            vectors_config=qm.VectorParams(size=self.dim, distance=qm.Distance.COSINE, on_disk=True),
            hnsw_config=qm.HnswConfigDiff(m=16, ef_construct=128, on_disk=False),
            quantization_config=qm.ScalarQuantization(scalar=qm.ScalarQuantizationConfig(type=qm.ScalarType.INT8, quantile=0.99, always_ram=True)),
            optimizers_config=qm.OptimizersConfigDiff(default_segment_number=2))
        for f, t in (("note_id", qm.PayloadSchemaType.INTEGER), ("dirs", qm.PayloadSchemaType.KEYWORD), ("mtime", qm.PayloadSchemaType.FLOAT)):
            self.q.create_payload_index(self.coll, field_name=f, field_schema=t)

    def flush(self):
        with self.lock:
            self.cx.commit(); self.dirty = False

    def compact(self):
        pass                                   # Qdrant 自己做 segment 优化

    # ---------- 笔记 CRUD ----------
    @staticmethod
    def hash_text(t): return hashlib.blake2b(t.encode("utf-8"), digest_size=16).hexdigest()

    def note_by_path(self, path):
        r = self.cx.execute("SELECT id, mtime, size, content_hash, chunk_count, status FROM notes WHERE path=?", (path,)).fetchone()
        return None if not r else dict(id=r[0], mtime=r[1], size=r[2], content_hash=r[3], chunk_count=r[4], status=r[5])

    def delete_note(self, path):
        with self.lock:
            r = self.cx.execute("SELECT id FROM notes WHERE path=?", (path,)).fetchone()
            if not r: return False
            self.q.delete(self.coll, points_selector=qm.FilterSelector(filter=qm.Filter(must=[qm.FieldCondition(key="note_id", match=qm.MatchValue(value=r[0]))])), wait=False)
            self.cx.execute("DELETE FROM chunks WHERE note_id=?", (r[0],)); self.cx.execute("DELETE FROM notes WHERE id=?", (r[0],))
            self.dirty = True
            return True

    def upsert_note(self, path, title, mtime, size, text, tokens, chunker_version, chunks, vecs, doc_date=None, doc_date_src=None):
        """chunks: [(start, end, fallback_text_or_None)]，vecs: float32[n, dim]"""
        with self.lock:
            self.delete_note(path)
            cur = self.cx.execute(
                "INSERT INTO notes(path,title,mtime,size,nchars,tokens,chunk_count,content_hash,chunker_version,indexed_at,status,doc_date,doc_date_src) "
                "VALUES(?,?,?,?,?,?,?,?,?,?,'ok',?,?)",
                (path, title, mtime, size, len(text), tokens, len(chunks), self.hash_text(text), chunker_version, time.time(), doc_date, doc_date_src))
            nid = cur.lastrowid
            ids = []
            for i, (s, e, t) in enumerate(chunks):
                c = self.cx.execute("INSERT INTO chunks(note_id,idx,start,end,text,nchars,vec_row) VALUES(?,?,?,?,?,?,?)",
                                    (nid, i, s, e, t, (e - s) if s is not None else len(t or ""), 0))
                ids.append(c.lastrowid)
            v = norm(np.asarray(vecs, np.float32)); dirs = ancestors(path)
            try:
                self.q.upsert(self.coll, points=[qm.PointStruct(id=cid, vector=v[i].tolist(),
                              payload={"note_id": nid, "idx": i, "mtime": float(mtime), "dirs": dirs}) for i, cid in enumerate(ids)], wait=True)
            except Exception:
                self.cx.rollback()             # Qdrant 没写进去就不能留下 sqlite 记录，否则该笔记会被当成已索引
                raise
            self.cx.commit(); self.dirty = False
            return nid

    def set_doc_date(self, note_id, doc_date, source):
        with self.lock:
            self.cx.execute("UPDATE notes SET doc_date=?, doc_date_src=? WHERE id=?", (doc_date, source, int(note_id))); self.dirty = True

    def note_meta(self, note_id):
        r = self.cx.execute("SELECT id,path,title,mtime,doc_date,doc_date_src FROM notes WHERE id=?", (int(note_id),)).fetchone()
        return None if not r else dict(zip(("id", "path", "title", "mtime", "doc_date", "doc_date_src"), r))

    def notes_meta(self, note_ids):
        ids = [int(i) for i in note_ids]; out = {}
        for i in range(0, len(ids), 500):
            chunk = ids[i:i + 500]
            for r in self.cx.execute(f"SELECT id,path,title,mtime,doc_date,doc_date_src FROM notes WHERE id IN ({','.join('?' * len(chunk))})", chunk):
                out[r[0]] = dict(zip(("id", "path", "title", "mtime", "doc_date", "doc_date_src"), r))
        return out

    def note_vectors_means(self, note_ids):
        """多篇笔记的均值向量（已归一）：{note_id: vec}。按 chunk id 批量 retrieve，每批 1000 个点。"""
        ids = [int(i) for i in note_ids]; out = {}
        for i in range(0, len(ids), 200):
            chunk = ids[i:i + 200]
            rows = self.cx.execute(f"SELECT id, note_id FROM chunks WHERE note_id IN ({','.join('?' * len(chunk))})", chunk).fetchall()
            if not rows: continue
            owner = {cid: nid for cid, nid in rows}; acc = collections.defaultdict(list)
            for j in range(0, len(rows), 1000):
                for p in self.q.retrieve(self.coll, ids=[cid for cid, _ in rows[j:j + 1000]], with_vectors=True, with_payload=False):
                    acc[owner[int(p.id)]].append(p.vector)
            for nid, vs in acc.items(): out[nid] = norm(np.mean(vs, axis=0))
        return out

    def verify(self, log=print):
        """启动自检：sqlite 里有 chunk 但 Qdrant 里没有对应点的笔记，删掉记录让它重新索引。返回修复的笔记数。"""
        rows = self.cx.execute("SELECT c.id, n.path FROM chunks c JOIN notes n ON n.id=c.note_id").fetchall()
        if not rows: return 0
        missing_paths = set()
        for i in range(0, len(rows), 1000):
            batch = rows[i:i + 1000]
            try:
                have = {p.id for p in self.q.retrieve(self.coll, ids=[r[0] for r in batch], with_vectors=False, with_payload=False)}
            except Exception as e:
                log(f"verify: qdrant retrieve failed: {e}"); return 0
            for cid, path in batch:
                if cid not in have: missing_paths.add(path)
        for path in missing_paths: self.delete_note(path)
        if missing_paths:
            self.cx.commit(); log(f"verify: {len(missing_paths)} 篇笔记在 Qdrant 缺向量，已清记录待重索引")
        return len(missing_paths)

    def stats(self):
        n = self.cx.execute("SELECT COUNT(*), COALESCE(SUM(chunk_count),0), COALESCE(SUM(tokens),0) FROM notes").fetchone()
        try: pts = self.q.count(self.coll, exact=False).count
        except Exception: pts = None
        return dict(notes=n[0], chunks=n[1], tokens=n[2], vec_rows=pts, dead_rows=0)

    # ---------- 检索 ----------
    def _filter(self, note_filter=None, path_prefix=None, mtime_after=None, exclude_note=None,
                mtime_before=None, allowed_note_ids=None, exclude_chunk_ids=None):
        must, must_not = [], []
        if path_prefix: must.append(qm.FieldCondition(key="dirs", match=qm.MatchValue(value=path_prefix.strip("/"))))
        if mtime_after is not None: must.append(qm.FieldCondition(key="mtime", range=qm.Range(gte=float(mtime_after))))
        if mtime_before is not None: must.append(qm.FieldCondition(key="mtime", range=qm.Range(lt=float(mtime_before))))
        if allowed_note_ids is not None: must.append(qm.FieldCondition(key="note_id", match=qm.MatchAny(any=list(allowed_note_ids))))
        if exclude_chunk_ids: must_not.append(qm.HasIdCondition(has_id=list(exclude_chunk_ids)))
        if note_filter is not None: must.append(qm.FieldCondition(key="note_id", match=qm.MatchAny(any=[int(x) for x in note_filter])))
        if exclude_note is not None: must_not.append(qm.FieldCondition(key="note_id", match=qm.MatchValue(value=int(exclude_note))))
        return qm.Filter(must=must or None, must_not=must_not or None) if (must or must_not) else None

    def search(self, qvec, k=10, candidates=400, note_filter=None, path_prefix=None, mtime_after=None, exclude_note=None,
               mtime_before=None, allowed_note_ids=None, exclude_chunk_ids=None):
        """返回 [(chunk_id, note_id, idx, score)]，score 为余弦相似度"""
        if allowed_note_ids is not None and not allowed_note_ids: return []
        q = norm(np.asarray(qvec, np.float32)).reshape(-1).tolist()
        res = self.q.query_points(self.coll, query=q, limit=k * 4, query_filter=self._filter(note_filter, path_prefix, mtime_after, exclude_note,
                                     mtime_before, allowed_note_ids, exclude_chunk_ids),
                                  with_payload=["note_id", "idx"], search_params=qm.SearchParams(hnsw_ef=max(128, k * 8), quantization=qm.QuantizationSearchParams(rescore=True))).points
        return [(int(p.id), int(p.payload["note_id"]), int(p.payload["idx"]), float(p.score)) for p in res]

    def rows_for_notes(self, note_ids):
        return set(note_ids)                    # 接口兼容：过滤直接用 note_id

    def chunk(self, chunk_id):
        r = self.cx.execute("SELECT c.id,c.note_id,c.idx,c.start,c.end,c.text,n.path,n.title,n.mtime,n.chunk_count,n.content_hash,n.doc_date,n.doc_date_src "
                            "FROM chunks c JOIN notes n ON n.id=c.note_id WHERE c.id=?", (chunk_id,)).fetchone()
        if not r: return None
        return dict(id=r[0], note_id=r[1], idx=r[2], start=r[3], end=r[4], text=r[5], path=r[6], title=r[7], mtime=r[8], total=r[9], hash=r[10],
                    doc_date=r[11], doc_date_src=r[12])

    def note_chunks(self, note_id):
        return self.cx.execute("SELECT id, idx, start, end, vec_row FROM chunks WHERE note_id=? ORDER BY idx", (note_id,)).fetchall()

    def note_vectors_mean(self, note_id):
        ids = [r[0] for r in self.note_chunks(note_id)]
        if not ids: return None
        pts = self.q.retrieve(self.coll, ids=ids, with_vectors=True, with_payload=False)
        if not pts: return None
        return norm(np.mean([p.vector for p in pts], axis=0))

    def note_chunk_vectors(self, note_id):
        """一篇笔记的逐段向量：([(chunk_id, idx, start, end)], float32 单位向量矩阵)。更新链的增量比较用。"""
        rows = self.note_chunks(note_id)
        if not rows: return [], np.zeros((0, self.dim), np.float32)
        got = {}
        for i in range(0, len(rows), 500):
            for p in self.q.retrieve(self.coll, ids=[r[0] for r in rows[i:i + 500]], with_vectors=True, with_payload=False):
                got[int(p.id)] = p.vector
        rows = [r for r in rows if r[0] in got]
        if not rows: return [], np.zeros((0, self.dim), np.float32)
        m = np.asarray([got[r[0]] for r in rows], np.float32)
        m /= np.maximum(np.linalg.norm(m, axis=1, keepdims=True), 1e-9)
        return [(r[0], r[1], r[2], r[3]) for r in rows], m
