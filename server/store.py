"""存储层：sqlite 存笔记与 chunk 元数据（偏移，不存正文副本），numpy 存向量。

向量两份：int8（精排）与二值（粗筛 Hamming）。全部常驻内存，落盘为 .npy。
chunk 正文按 (path, start, end) 从库文件现读；文件内容哈希变了则退回存储的备份文本。
"""
import os, sqlite3, json, time, hashlib, threading, collections
import numpy as np

POP = np.array([bin(i).count("1") for i in range(256)], dtype=np.uint8)   # popcount 查表


def norm(v):
    v = np.asarray(v, dtype=np.float32)
    n = np.linalg.norm(v, axis=-1, keepdims=True); n[n == 0] = 1
    return v / n


def to_i8(v):  return np.clip(np.round(norm(v) * 127), -127, 127).astype(np.int8)
def to_bin(v): return np.packbits((np.asarray(v) > 0).astype(np.uint8), axis=-1)


class Rows:
    """已经取完的查询结果，用法与 sqlite 游标相同。"""
    def __init__(self, rows, description=None, lastrowid=None, rowcount=-1):
        self.rows, self.at, self.description, self.lastrowid, self.rowcount = rows, 0, description, lastrowid, rowcount

    def fetchone(self):
        if self.at >= len(self.rows): return None
        self.at += 1
        return self.rows[self.at - 1]

    def fetchmany(self, size=1):
        out = self.rows[self.at:self.at + size]; self.at += len(out)
        return out

    def fetchall(self):
        out = self.rows[self.at:]; self.at = len(self.rows)
        return out

    def __iter__(self): return self

    def __next__(self):
        r = self.fetchone()
        if r is None: raise StopIteration
        return r

    def close(self): pass


class SerialConnection:
    """几个线程共用的 sqlite 连接：每次调用排队进行，查询结果在排队期间全部取出。

    sqlite3 的连接不能同时被几个线程使用：两个线程同时执行同一句 SQL 会拿到同一个已编译的语句，
    互相改掉对方绑定的参数和读到一半的结果，表现为偶发报错或少返回几行。服务按请求开线程，
    索引与监听各有线程，所以存储的连接一律经过这一层。写入的先后仍由 Store.lock 管。"""
    def __init__(self, cx):
        self.raw, self.gate = cx, threading.RLock()

    def execute(self, sql, parameters=()):
        with self.gate:
            cur = self.raw.execute(sql, parameters)
            return Rows(cur.fetchall() if cur.description is not None else [], cur.description, cur.lastrowid, cur.rowcount)

    def executemany(self, sql, rows):
        with self.gate:
            cur = self.raw.executemany(sql, rows)
            return Rows([], None, cur.lastrowid, cur.rowcount)

    def executescript(self, script):
        with self.gate:
            self.raw.executescript(script)
            return Rows([])

    def commit(self):
        with self.gate: self.raw.commit()

    def rollback(self):
        with self.gate: self.raw.rollback()

    def close(self):
        with self.gate: self.raw.close()

    def cursor(self):
        raise RuntimeError("这个连接不提供游标：游标会绕过排队，用 execute")

    def __enter__(self): return self

    def __exit__(self, kind, value, trace):
        with self.gate:
            if kind is None: self.raw.commit()
            else: self.raw.rollback()
        return False

    @property
    def in_transaction(self): return self.raw.in_transaction

    @property
    def total_changes(self): return self.raw.total_changes


def ensure_doc_date_columns(cx):
    """材料日期两列（2026-09-18 起）：旧库启动时补列，值由索引器回填。"""
    cols = {r[1] for r in cx.execute("PRAGMA table_info(notes)")}
    for col in ("doc_date", "doc_date_src"):
        if col not in cols: cx.execute(f"ALTER TABLE notes ADD COLUMN {col} TEXT")
    cx.execute("CREATE INDEX IF NOT EXISTS ix_notes_doc_date ON notes(doc_date)")
    cx.commit()


class Store:
    def __init__(self, data_dir, dim):
        self.dir = os.path.expanduser(data_dir); os.makedirs(self.dir, exist_ok=True)
        self.dim = dim
        self.cx = SerialConnection(sqlite3.connect(os.path.join(self.dir, "meta.sqlite"), check_same_thread=False))
        self.cx.execute("PRAGMA journal_mode=WAL")
        self.lock = threading.RLock()
        self._schema()
        self._load_vectors()

    def _schema(self):
        self.cx.executescript("""
        CREATE TABLE IF NOT EXISTS notes(
          id INTEGER PRIMARY KEY, path TEXT UNIQUE, title TEXT, mtime REAL, size INT, nchars INT,
          tokens INT, chunk_count INT, content_hash TEXT, chunker_version TEXT, indexed_at REAL, status TEXT);
        CREATE TABLE IF NOT EXISTS chunks(
          id INTEGER PRIMARY KEY, note_id INT, idx INT, start INT, end INT, text TEXT, nchars INT, vec_row INT);
        CREATE INDEX IF NOT EXISTS ix_chunks_note ON chunks(note_id);
        CREATE INDEX IF NOT EXISTS ix_chunks_row ON chunks(vec_row);
        CREATE TABLE IF NOT EXISTS meta(k TEXT PRIMARY KEY, v TEXT);
        """)
        ensure_doc_date_columns(self.cx)

    # ---------- 向量数组 ----------
    def _load_vectors(self):
        p8, pb, pm = (os.path.join(self.dir, f) for f in ("vec_i8.npy", "vec_bin.npy", "alive.npy"))
        if os.path.exists(p8):
            self.i8 = np.load(p8); self.bin = np.load(pb); self.alive = np.load(pm)
        else:
            self.i8 = np.zeros((0, self.dim), np.int8); self.bin = np.zeros((0, self.dim // 8), np.uint8)
            self.alive = np.zeros((0,), bool)
        self.dirty = False

    def flush(self):
        with self.lock:
            if not self.dirty: return
            for name, arr in (("vec_i8.npy", self.i8), ("vec_bin.npy", self.bin), ("alive.npy", self.alive)):
                tmp = os.path.join(self.dir, name + ".tmp")
                with open(tmp, "wb") as f: np.save(f, arr)      # 传文件对象，np.save 才不会自己追加 .npy 后缀
                os.replace(tmp, os.path.join(self.dir, name))
            self.cx.commit(); self.dirty = False

    def _append(self, vecs):
        vecs = np.asarray(vecs, np.float32)
        i8, b = to_i8(vecs), to_bin(norm(vecs))
        base = self.i8.shape[0]
        self.i8 = np.concatenate([self.i8, i8]); self.bin = np.concatenate([self.bin, b])
        self.alive = np.concatenate([self.alive, np.ones(len(vecs), bool)])
        self.dirty = True
        return list(range(base, base + len(vecs)))

    def compact(self):
        """死行超过两成时重排数组，回写 vec_row。"""
        with self.lock:
            dead = (~self.alive).sum()
            if dead == 0 or dead < 0.2 * len(self.alive): return
            keep = np.nonzero(self.alive)[0]; remap = {int(o): n for n, o in enumerate(keep)}
            self.i8, self.bin, self.alive = self.i8[keep], self.bin[keep], np.ones(len(keep), bool)
            rows = self.cx.execute("SELECT id, vec_row FROM chunks").fetchall()
            self.cx.executemany("UPDATE chunks SET vec_row=? WHERE id=?", [(remap[r], i) for i, r in rows if r in remap])
            self.dirty = True; self.flush()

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
            rows = [x[0] for x in self.cx.execute("SELECT vec_row FROM chunks WHERE note_id=?", (r[0],))]
            if rows: self.alive[rows] = False; self.dirty = True
            self.cx.execute("DELETE FROM chunks WHERE note_id=?", (r[0],)); self.cx.execute("DELETE FROM notes WHERE id=?", (r[0],))
            return True

    def upsert_note(self, path, title, mtime, size, text, tokens, chunker_version, chunks, vecs, doc_date=None, doc_date_src=None):
        """chunks: [(start, end, fallback_text_or_None)]，vecs: float32[n, dim]"""
        with self.lock:
            self.delete_note(path)
            rows = self._append(vecs)
            cur = self.cx.execute(
                "INSERT INTO notes(path,title,mtime,size,nchars,tokens,chunk_count,content_hash,chunker_version,indexed_at,status,doc_date,doc_date_src) "
                "VALUES(?,?,?,?,?,?,?,?,?,?,'ok',?,?)",
                (path, title, mtime, size, len(text), tokens, len(chunks), self.hash_text(text), chunker_version, time.time(), doc_date, doc_date_src))
            nid = cur.lastrowid
            self.cx.executemany("INSERT INTO chunks(note_id,idx,start,end,text,nchars,vec_row) VALUES(?,?,?,?,?,?,?)",
                                [(nid, i, s, e, t, (e - s) if s is not None else len(t or ""), rows[i]) for i, (s, e, t) in enumerate(chunks)])
            self.dirty = True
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
        """多篇笔记的均值向量（已归一）：{note_id: vec}，没有向量的笔记不出现。"""
        ids = [int(i) for i in note_ids]; out = {}
        for i in range(0, len(ids), 500):
            chunk = ids[i:i + 500]
            by = collections.defaultdict(list)
            for nid, vr in self.cx.execute(f"SELECT note_id, vec_row FROM chunks WHERE note_id IN ({','.join('?' * len(chunk))})", chunk):
                by[nid].append(vr)
            with self.lock:
                for nid, vrs in by.items(): out[nid] = norm(self.i8[vrs].astype(np.float32).mean(axis=0))
        return out

    def verify(self, log=print):
        return 0

    def stats(self):
        n = self.cx.execute("SELECT COUNT(*), COALESCE(SUM(chunk_count),0), COALESCE(SUM(tokens),0) FROM notes").fetchone()
        return dict(notes=n[0], chunks=n[1], tokens=n[2], vec_rows=int(self.alive.sum()), dead_rows=int((~self.alive).sum()))

    # ---------- 检索 ----------
    def search(self, qvec, k=10, candidates=400, note_filter=None, path_prefix=None, mtime_after=None, exclude_note=None,
               mtime_before=None, allowed_note_ids=None, exclude_chunk_ids=None):
        """两段式：二值 Hamming 粗筛 candidates 个，再 int8 点积精排。返回 [(chunk_id, note_id, idx, score)]"""
        if path_prefix or mtime_after is not None or mtime_before is not None or exclude_note is not None or allowed_note_ids is not None:
            q = "SELECT id FROM notes WHERE 1=1"; args = []
            if path_prefix:
                prefix = path_prefix.rstrip("/") + "/"
                q += " AND substr(path,1,?) = ?"; args.extend((len(prefix), prefix))
            if mtime_after is not None: q += " AND mtime >= ?"; args.append(mtime_after)
            if mtime_before is not None: q += " AND mtime < ?"; args.append(mtime_before)
            if exclude_note is not None: q += " AND id != ?"; args.append(int(exclude_note))
            ids = {r[0] for r in self.cx.execute(q, args)}
            if allowed_note_ids is not None: ids.intersection_update(allowed_note_ids)
            allowed_rows = self.rows_for_notes(ids)
            note_filter = allowed_rows if note_filter is None else set(note_filter) & allowed_rows
            if not note_filter: return []
        if exclude_chunk_ids:
            marks = ','.join('?' for _ in exclude_chunk_ids)
            excluded = {r[0] for r in self.cx.execute(f"SELECT vec_row FROM chunks WHERE id IN ({marks})", list(exclude_chunk_ids))}
            if note_filter is None: note_filter = set(np.nonzero(self.alive)[0])
            note_filter = set(note_filter) - excluded
            if not note_filter: return []
        with self.lock:
            if self.i8.shape[0] == 0: return []
            q = norm(qvec); qb = to_bin(q)[0] if q.ndim == 2 else to_bin(q); qi = to_i8(q).reshape(-1)
            ham = POP[np.bitwise_xor(self.bin, qb)].sum(axis=1).astype(np.int32)
            ham[~self.alive] = 1 << 30
            if note_filter is not None:
                mask = np.ones(len(ham), bool); mask[list(note_filter)] = False; ham[mask] = 1 << 30
            c = min(candidates, int(self.alive.sum()))
            cand = np.argpartition(ham, c - 1)[:c] if c < len(ham) else np.arange(len(ham))
            cand = cand[ham[cand] < (1 << 30)]
            if len(cand) == 0: return []
            dots = (self.i8[cand].astype(np.int32) @ qi.astype(np.int32)).astype(np.float32) / (127.0 * 127.0)
            order = cand[np.argsort(-dots)][:k * 4]
            score = {int(r): float(d) for r, d in zip(cand, dots)}
            rows = self.cx.execute(f"SELECT id, note_id, idx, vec_row FROM chunks WHERE vec_row IN ({','.join('?'*len(order))})",
                                   [int(x) for x in order]).fetchall()
            out = sorted(((cid, nid, idx, score[vr]) for cid, nid, idx, vr in rows), key=lambda x: -x[3])
            return out[:k * 4]

    def rows_for_notes(self, note_ids):
        if not note_ids: return set()
        q = f"SELECT vec_row FROM chunks WHERE note_id IN ({','.join('?'*len(note_ids))})"
        return {r[0] for r in self.cx.execute(q, list(note_ids))}

    def chunk(self, chunk_id):
        r = self.cx.execute("SELECT c.id,c.note_id,c.idx,c.start,c.end,c.text,n.path,n.title,n.mtime,n.chunk_count,n.content_hash,n.doc_date,n.doc_date_src "
                            "FROM chunks c JOIN notes n ON n.id=c.note_id WHERE c.id=?", (chunk_id,)).fetchone()
        if not r: return None
        return dict(id=r[0], note_id=r[1], idx=r[2], start=r[3], end=r[4], text=r[5], path=r[6], title=r[7],
                    mtime=r[8], total=r[9], hash=r[10], doc_date=r[11], doc_date_src=r[12])

    def note_chunks(self, note_id):
        return self.cx.execute("SELECT id, idx, start, end, vec_row FROM chunks WHERE note_id=? ORDER BY idx", (note_id,)).fetchall()

    def note_vectors_mean(self, note_id):
        rows = [r[4] for r in self.note_chunks(note_id)]
        if not rows: return None
        return norm(self.i8[rows].astype(np.float32).mean(axis=0))

    def note_chunk_vectors(self, note_id):
        """一篇笔记的逐段向量：([(chunk_id, idx, start, end)], float32 单位向量矩阵)。更新链的增量比较用。"""
        rows = self.note_chunks(note_id)
        if not rows: return [], np.zeros((0, self.dim), np.float32)
        with self.lock:
            m = self.i8[[r[4] for r in rows]].astype(np.float32)
        m /= np.maximum(np.linalg.norm(m, axis=1, keepdims=True), 1e-9)
        return [(r[0], r[1], r[2], r[3]) for r in rows], m
