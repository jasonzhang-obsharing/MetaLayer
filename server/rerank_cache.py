"""阅读清单的库外缓存（<data_dir>/company-reading.sqlite）：重排分、问句向量、算好的清单、每日用量、用来复核模型有没有变的样本。

- 重排分按（模型、版本标记、问句、证据文字）缓存。证据文字与问句无关，所以同一条材料换一个侧面不用重新取文字。
  换用别的重排模型后旧模型的分数仍留着，换回来不用重新打分。
- 每日用量按本地日期累计（各模型合计），供上限判断与 status 显示。
- 样本：每个模型每存 50 对留 1 对的原文（每个模型最多 500 对），定期重打一遍，分数有偏移就换这个模型的版本标记，
  它的旧分数随之作废。样本也是换算别的模型的门槛时用的材料。
- LEGACY_MODEL 的版本标记、样本与复核记录沿用 0.12.0 之前的键和表（meta 的 marker / probe_at / probe_shift 与 probe 表），
  其他模型用带模型名的键与 probe_m 表：回滚到旧版时旧代码读到的仍只有它自己的记录。
- 只读写运行目录里的这一个文件，不写库。
"""
import hashlib
import json
import os
import random
import sqlite3
import threading
import time

import numpy as np

SCHEMA = """
CREATE TABLE IF NOT EXISTS pair(key TEXT PRIMARY KEY, score REAL NOT NULL, at REAL NOT NULL) WITHOUT ROWID;
CREATE TABLE IF NOT EXISTS qvec(key TEXT PRIMARY KEY, dim INTEGER NOT NULL, vec BLOB NOT NULL) WITHOUT ROWID;
CREATE TABLE IF NOT EXISTS result(key TEXT PRIMARY KEY, day TEXT NOT NULL, body TEXT NOT NULL, at REAL NOT NULL) WITHOUT ROWID;
CREATE TABLE IF NOT EXISTS usage(day TEXT PRIMARY KEY, tokens INTEGER NOT NULL, pairs INTEGER NOT NULL, requests INTEGER NOT NULL, query_tokens INTEGER NOT NULL DEFAULT 0) WITHOUT ROWID;
CREATE TABLE IF NOT EXISTS probe(key TEXT PRIMARY KEY, question TEXT NOT NULL, doc TEXT NOT NULL, score REAL NOT NULL, at REAL NOT NULL) WITHOUT ROWID;
CREATE TABLE IF NOT EXISTS probe_m(key TEXT PRIMARY KEY, model TEXT NOT NULL, question TEXT NOT NULL, doc TEXT NOT NULL, score REAL NOT NULL, at REAL NOT NULL) WITHOUT ROWID;
CREATE TABLE IF NOT EXISTS meta(k TEXT PRIMARY KEY, v TEXT NOT NULL) WITHOUT ROWID;
"""
LEGACY_MODEL = "rerank-3"       # 0.12.0 之前这个文件只用过这一个模型
PROBE_EVERY = 50
PROBE_MAX = 500
PROBE_SAMPLE = 20
PROBE_DAYS = 7
PROBE_TOLERANCE = 0.03
RESULT_DAYS = 7


def _hash(*parts):
    return hashlib.blake2b("\0".join(parts).encode("utf-8"), digest_size=16).hexdigest()


class RerankCache:
    def __init__(self, path, model=LEGACY_MODEL, clock=time.time, seed=None):
        """model：调用时不指定模型就用它。"""
        self.path, self.model, self.clock = str(path), model, clock
        if self.path != ":memory:":
            os.makedirs(os.path.dirname(self.path) or ".", exist_ok=True)
        self.cx = sqlite3.connect(self.path, check_same_thread=False, timeout=30)
        self.lock = threading.RLock()
        self.rng = random.Random(seed)
        self._markers = {}
        with self.lock:
            if self.path != ":memory:":
                self.cx.execute("PRAGMA journal_mode=WAL")
            self.cx.executescript(SCHEMA)
            self.cx.commit()

    # ---------- 小工具 ----------
    def meta(self, key, value=None):
        with self.lock:
            if value is None:
                r = self.cx.execute("SELECT v FROM meta WHERE k=?", (key,)).fetchone()
                return r[0] if r else None
            self.cx.execute("INSERT INTO meta(k, v) VALUES(?, ?) ON CONFLICT(k) DO UPDATE SET v=excluded.v", (key, str(value)))
            self.cx.commit()
            return str(value)

    @staticmethod
    def mkey(name, model):
        """按模型区分的 meta 键；LEGACY_MODEL 用原来的键。"""
        return name if model == LEGACY_MODEL else f"{name}:{model}"

    def today(self):
        return time.strftime("%Y-%m-%d", time.localtime(self.clock()))

    def marker_for(self, model=None):
        m = model or self.model
        with self.lock:
            if m not in self._markers:
                self._markers[m] = self.meta(self.mkey("marker", m)) or "1"
            return self._markers[m]

    @property
    def marker(self):
        return self.marker_for(self.model)

    def key(self, question, doc, model=None):
        m = model or self.model
        return _hash(m, self.marker_for(m), question, doc)

    # ---------- 重排分 ----------
    def scores(self, question, docs, model=None):
        """返回与 docs 等长的列表，没有缓存的位置是 None。"""
        m = model or self.model
        mark = self.marker_for(m)
        keys = [_hash(m, mark, question, d) for d in docs]
        got = {}
        with self.lock:
            for i in range(0, len(keys), 400):
                part = keys[i:i + 400]
                for k, s in self.cx.execute(f"SELECT key, score FROM pair WHERE key IN ({','.join('?' * len(part))})", part):
                    got[k] = s
        return [got.get(k) for k in keys]

    def store(self, question, docs, scores, model=None):
        m = model or self.model
        now = self.clock()
        mark = self.marker_for(m)
        rows = [(_hash(m, mark, question, d), float(s), now) for d, s in zip(docs, scores)]
        with self.lock:
            self.cx.executemany("INSERT OR REPLACE INTO pair(key, score, at) VALUES(?, ?, ?)", rows)
            if self.probe_count(m) < PROBE_MAX:
                for (k, _, _), d, s in zip(rows, docs, scores):
                    if self.rng.random() < 1.0 / PROBE_EVERY:
                        if m == LEGACY_MODEL:
                            self.cx.execute("INSERT OR REPLACE INTO probe(key, question, doc, score, at) VALUES(?, ?, ?, ?, ?)", (k, question, d, float(s), now))
                        else:
                            self.cx.execute("INSERT OR REPLACE INTO probe_m(key, model, question, doc, score, at) VALUES(?, ?, ?, ?, ?, ?)",
                                            (k, m, question, d, float(s), now))
            self.cx.commit()

    # ---------- 用量 ----------
    def add_usage(self, tokens=0, pairs=0, requests=0, query_tokens=0):
        with self.lock:
            self.cx.execute("INSERT INTO usage(day, tokens, pairs, requests, query_tokens) VALUES(?, ?, ?, ?, ?) "
                            "ON CONFLICT(day) DO UPDATE SET tokens=tokens+excluded.tokens, pairs=pairs+excluded.pairs, "
                            "requests=requests+excluded.requests, query_tokens=query_tokens+excluded.query_tokens",
                            (self.today(), int(tokens), int(pairs), int(requests), int(query_tokens)))
            self.cx.commit()

    def usage(self, day=None):
        with self.lock:
            r = self.cx.execute("SELECT tokens, pairs, requests, query_tokens FROM usage WHERE day=?", (day or self.today(),)).fetchone()
            total = self.cx.execute("SELECT COALESCE(SUM(tokens), 0), COALESCE(SUM(pairs), 0), COALESCE(SUM(requests), 0) FROM usage").fetchone()
            cached = self.cx.execute("SELECT COUNT(*) FROM pair").fetchone()[0]
        t, p, q, v = r or (0, 0, 0, 0)
        return {"day": day or self.today(), "tokens": t, "pairs": p, "requests": q, "query_tokens": v,
                "total_tokens": total[0], "total_pairs": total[1], "total_requests": total[2], "cached_pairs": cached}

    # ---------- 问句向量 ----------
    def query_vectors(self, model, texts):
        keys = {t: _hash("q", model, t) for t in texts}
        out = {}
        with self.lock:
            for t, k in keys.items():
                r = self.cx.execute("SELECT dim, vec FROM qvec WHERE key=?", (k,)).fetchone()
                if r:
                    out[t] = np.frombuffer(r[1], dtype=np.float32, count=r[0]).copy()
        return out

    def store_query_vectors(self, model, vectors):
        with self.lock:
            for t, v in vectors.items():
                v = np.asarray(v, np.float32)
                self.cx.execute("INSERT OR REPLACE INTO qvec(key, dim, vec) VALUES(?, ?, ?)", (_hash("q", model, t), int(v.shape[0]), v.tobytes()))
            self.cx.commit()

    # ---------- 算好的清单 ----------
    def result(self, key):
        with self.lock:
            r = self.cx.execute("SELECT day, body FROM result WHERE key=?", (key,)).fetchone()
        if not r or r[0] != self.today():
            return None
        try:
            return json.loads(r[1])
        except ValueError:
            return None

    def store_result(self, key, body):
        now = self.clock()
        with self.lock:
            self.cx.execute("INSERT OR REPLACE INTO result(key, day, body, at) VALUES(?, ?, ?, ?)",
                            (key, self.today(), json.dumps(body, ensure_ascii=False, separators=(",", ":")), now))
            self.cx.execute("DELETE FROM result WHERE at < ?", (now - RESULT_DAYS * 86400,))
            self.cx.commit()

    def recent_results(self, days=RESULT_DAYS):
        """近几天算好的清单与回答，新的在前：[(时间, 内容)]。"""
        with self.lock:
            rows = self.cx.execute("SELECT at, body FROM result WHERE at >= ? ORDER BY at DESC", (self.clock() - days * 86400,)).fetchall()
        out = []
        for at, body in rows:
            try:
                out.append((at, json.loads(body)))
            except ValueError:
                continue
        return out

    # ---------- 复核模型有没有变 ----------
    def probe_count(self, model=None):
        m = model or self.model
        with self.lock:
            if m == LEGACY_MODEL:
                return self.cx.execute("SELECT COUNT(*) FROM probe").fetchone()[0]
            return self.cx.execute("SELECT COUNT(*) FROM probe_m WHERE model=?", (m,)).fetchone()[0]

    def probe_rows(self):
        """全部模型的样本：[(问句, 证据文字, 分数, 模型)]。"""
        with self.lock:
            rows = [(q, d, s, LEGACY_MODEL) for q, d, s in self.cx.execute("SELECT question, doc, score FROM probe ORDER BY key")]
            rows += list(self.cx.execute("SELECT question, doc, score, model FROM probe_m ORDER BY model, key"))
        return rows

    def probe_due(self, model=None):
        m = model or self.model
        last = self.meta(self.mkey("probe_at", m))
        return self.probe_count(m) >= PROBE_SAMPLE and (last is None or self.clock() - float(last) >= PROBE_DAYS * 86400)

    def probe_sample(self, model=None):
        m = model or self.model
        with self.lock:
            if m == LEGACY_MODEL:
                rows = self.cx.execute("SELECT question, doc, score FROM probe").fetchall()
            else:
                rows = self.cx.execute("SELECT question, doc, score FROM probe_m WHERE model=?", (m,)).fetchall()
        self.rng.shuffle(rows)
        return rows[:PROBE_SAMPLE]

    def probe_done(self, pairs, model=None):
        """pairs: [(旧分数, 新分数)]。平均相差超过容差就换这个模型的版本标记：以后按新标记取分，它的旧分数不再命中。
        返回 (平均相差, 是否换了标记)。"""
        m = model or self.model
        shift = float(np.mean([abs(a - b) for a, b in pairs])) if pairs else 0.0
        changed = shift > PROBE_TOLERANCE
        self.meta(self.mkey("probe_at", m), self.clock())
        self.meta(self.mkey("probe_shift", m), round(shift, 4))
        if changed:
            with self.lock:
                self._markers[m] = self.meta(self.mkey("marker", m), time.strftime("%Y%m%d%H%M", time.localtime(self.clock())))
                if m == LEGACY_MODEL:
                    self.cx.execute("DELETE FROM probe")
                else:
                    self.cx.execute("DELETE FROM probe_m WHERE model=?", (m,))
                self.cx.execute("DELETE FROM result")
                self.cx.commit()
        return shift, changed

    def close(self):
        with self.lock:
            self.cx.close()
