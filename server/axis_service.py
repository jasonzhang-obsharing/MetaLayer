"""服务进程里的笔记向量与自定义语义维度轴。

- 向量来自夜间语义层写的 <cache_root>/semantic/note_vectors.npz（每篇笔记一个均值向量）；文件换了就重读。
- 自定义轴：Dashboard 或 MCP 给两组锚句，现取查询向量（Voyage，几十句，可忽略的用量）→ 方向 → 全库分数。
  锚句向量按文本缓存；同一组锚句的结果按语义层构建时间缓存，重复请求不再计算。
- 公司页“别处提到它的句子”在自定义轴上的分数：向量来自结构构建写的 <cache_root>/company/pairs-<构建时间>.npy，
  只读内存映射；文件对不上当前这一代公司数据时不给这部分分数。
- 服务不写库；缓存文件在运行目录的 .cache/semantic/ 下。
"""
import collections
import os
import sys
import threading

import numpy as np

HERE = os.path.dirname(os.path.abspath(__file__))
SCRIPTS = os.path.join(os.path.dirname(HERE), "scripts")
if SCRIPTS not in sys.path:
    sys.path.insert(0, SCRIPTS)
import semantic_axes

CUSTOM_ANCHOR_CACHE = "axis_anchors_custom.json"
RESULT_CACHE = 16


class AxisUnavailable(RuntimeError):
    pass


class AxisService:
    def __init__(self, cache_root, indexer=None, log=print):
        self.cache_root, self.ix, self.log = str(cache_root), indexer, log
        self._lock = threading.Lock()
        self._stamp = None
        self._paths, self._pos, self._vecs = [], {}, np.zeros((0, 0), np.float32)
        self._results = collections.OrderedDict()

    # ---------- 向量 ----------
    def _load(self):
        path = os.path.join(self.cache_root, "semantic", "note_vectors.npz")
        try:
            st = os.stat(path)
        except OSError:
            raise AxisUnavailable("note vectors are not built yet; wait for the next structure build") from None
        stamp = (st.st_mtime_ns, st.st_size)
        with self._lock:
            if stamp != self._stamp:
                with np.load(path, allow_pickle=False) as z:
                    paths, vecs = [str(p) for p in z["paths"]], semantic_axes.unit(z["vecs"].astype(np.float32))
                self._paths, self._pos, self._vecs, self._stamp = paths, {p: i for i, p in enumerate(paths)}, vecs, stamp
                self._results.clear()
                self.log(f"axis: 载入笔记向量 {len(paths)} 篇 × {vecs.shape[1] if vecs.size else 0} 维")
            return self._pos, self._vecs

    def lookup(self, paths):
        """evolve 的向量信号用：返回 (输入里有向量的下标, 对应的单位向量矩阵)。"""
        pos, vecs = self._load()
        hit = [i for i, p in enumerate(paths) if p in pos]
        if not hit:
            return [], np.zeros((0, vecs.shape[1] if vecs.ndim == 2 else 0), np.float32)
        return hit, vecs[[pos[paths[i]] for i in hit]]

    def stats(self):
        try:
            pos, vecs = self._load()
            return {"notes": len(pos), "dim": int(vecs.shape[1]) if vecs.size else 0}
        except AxisUnavailable as exc:
            return {"notes": 0, "error": str(exc)}

    # ---------- 自定义轴 ----------
    def _passage(self, sem, companies, direction):
        """公司页的提及窗口在这个方向上的分数，顺序同 companies["passage"]["rows"]；没有对得上的向量文件时返回 None。"""
        P = (companies or {}).get("passage")
        if not isinstance(P, dict) or not P.get("rows") or not (P.get("stats") or {}).get("scored"):
            return None
        import company_windows
        notes = company_windows.pair_notes(P)
        mat = company_windows.load_vectors(self.cache_root, companies.get("built"), len(notes))
        if mat is None or mat.shape[1] != len(direction):
            return None
        raw = company_windows.project(mat, direction)
        scale = int(P.get("scale") or company_windows.SCORE_SCALE)
        return {**company_windows.distribution(raw, [sem["nodes"][i][4] for i in notes], sem.get("src_names") or []),
                "scale": scale, "pairs": len(notes), "scores": [int(round(float(v) * scale)) for v in raw]}

    def custom_axis(self, sem, spec, data=None, companies=None):
        """返回与 graph["semantic"]["axes"] 同形的字典（只含这一条轴），分数顺序同 sem["paths"]。
        companies：结构快照里的公司数据；给了就另算提及窗口的分数，放在 "passage" 里。"""
        if not isinstance(sem, dict) or not sem.get("paths"):
            raise AxisUnavailable("the current structure has no semantic layer")
        if self.ix is None:
            raise AxisUnavailable("embedding client is not available")
        axis = semantic_axes.validate_axis({**(spec or {}), "id": "custom"})
        model, dim = self.ix.model, self.ix.dim
        key = (semantic_axes.anchors_hash(axis, model), sem.get("built"), axis["name"], axis["pos_label"], axis["neg_label"],
               (companies or {}).get("built"))
        pos, vecs = self._load()
        with self._lock:
            if key in self._results:
                self._results.move_to_end(key)
                return self._results[key]
        cache = semantic_axes.AnchorCache(self.cache_root, model, name=CUSTOM_ANCHOR_CACHE, max_items=2000)
        embed = semantic_axes.voyage_embedder(self.ix.vo, model, dim)
        pv, fetched_p = cache.vectors(axis["pos"], embed)
        nv, fetched_n = cache.vectors(axis["neg"], embed) if axis["neg"] else (None, 0)
        d, pole_cos = semantic_axes.direction(pv, nv)
        rows = np.asarray([pos.get(p, -1) for p in sem["paths"]], np.int64)
        have = rows >= 0
        scores = np.full(len(rows), np.nan, np.float64)
        if have.any():
            scores[have] = vecs[rows[have]] @ d
        block = semantic_axes.score_block(axis, scores, sem, None)
        meta = {"id": "custom", "name": axis["name"], "pos_label": axis["pos_label"], "neg_label": axis["neg_label"],
                "anchors": [len(axis["pos"]), len(axis["neg"])], "anchors_hash": key[0],
                "pole_cosine": None if pole_cos is None else round(pole_cos, 4), **block}
        out = {"version": semantic_axes.VERSION, "status": "ok", "model": model, "built": sem.get("built"), "axes": [meta],
               "scores": {"custom": [None if np.isnan(s) else int(round(float(s) * semantic_axes.SCALE)) for s in scores]},
               "fetched_anchor_vectors": fetched_p + fetched_n}
        try:
            out["passage"] = self._passage(sem, companies, d)
        except Exception as exc:
            out["passage"] = None
            self.log(f"axis: 提及窗口没算成：{type(exc).__name__}: {str(exc)[:120]}")
        with self._lock:
            self._results[key] = out
            while len(self._results) > RESULT_CACHE:
                self._results.popitem(last=False)
        return out
