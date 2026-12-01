"""笔记均值向量缓存与全库精确近邻。

生产：从检索存储（Qdrant）按笔记增量取回 chunk 向量取均值，缓存到 <cache_root>/semantic/note_vectors.npz
（按 path + content_hash 判断是否需要重取；只在夜间结构构建里跑，不调用 Voyage）。
开发：`knn_from_jsonl` 读生产 related 接口取回的近邻列表（POC 数据），跳过向量。
"""
import json
import os
import time

import numpy as np

CACHE_NAME = "note_vectors.npz"


def _norm(v):
    v = np.asarray(v, np.float32)
    n = np.linalg.norm(v, axis=-1, keepdims=True)
    n[n == 0] = 1
    return v / n


def load_cache(cache_root):
    path = os.path.join(cache_root, "semantic", CACHE_NAME)
    if not os.path.exists(path):
        return {}, {}, np.zeros((0, 0), np.float16)
    with np.load(path, allow_pickle=False) as z:
        paths, hashes, vecs = list(z["paths"]), list(z["hashes"]), z["vecs"]
    return {p: i for i, p in enumerate(paths)}, {p: h for p, h in zip(paths, hashes)}, vecs


def save_cache(cache_root, paths, hashes, vecs):
    d = os.path.join(cache_root, "semantic")
    os.makedirs(d, exist_ok=True)
    tmp = os.path.join(d, CACHE_NAME + ".tmp")
    with open(tmp, "wb") as f:
        np.savez(f, paths=np.asarray(paths, dtype=str), hashes=np.asarray(hashes, dtype=str), vecs=vecs.astype(np.float16))
    os.replace(tmp, os.path.join(d, CACHE_NAME))


def refresh(cache_root, store, log=print, batch=200):
    """让缓存与检索存储的 notes 表一致：新增/改动的重取均值，删除的丢弃。返回 (paths, vecs float32 已归一)。"""
    rows = store.cx.execute("SELECT id, path, content_hash FROM notes ORDER BY path").fetchall()
    pos, old_hash, old_vecs = load_cache(cache_root)
    keep = [(nid, p, h) for nid, p, h in rows if p in pos and old_hash.get(p) == h]
    todo = [(nid, p, h) for nid, p, h in rows if not (p in pos and old_hash.get(p) == h)]
    log(f"note_vectors: 缓存 {len(pos)} 篇，复用 {len(keep)}，需取回 {len(todo)}，删除 {len(pos) - len(keep)}")
    dim = old_vecs.shape[1] if old_vecs.size else store.dim
    out_paths, out_hashes, out_vecs = [], [], []
    for nid, p, h in keep:
        out_paths.append(p); out_hashes.append(h); out_vecs.append(old_vecs[pos[p]].astype(np.float32))
    t0, done = time.time(), 0
    for i in range(0, len(todo), batch):
        chunk = todo[i:i + batch]
        means = store.note_vectors_means([nid for nid, _, _ in chunk])
        for nid, p, h in chunk:
            v = means.get(nid)
            if v is None:
                continue                       # 没有向量的笔记（太短或尚未索引）不进语义层
            out_paths.append(p); out_hashes.append(h); out_vecs.append(np.asarray(v, np.float32))
        done += len(chunk)
        if done % 2000 < batch:
            log(f"note_vectors: 取回 {done}/{len(todo)}（{time.time() - t0:.0f}s）")
    vecs = _norm(np.vstack(out_vecs)) if out_vecs else np.zeros((0, dim), np.float32)
    order = np.argsort(np.asarray(out_paths, dtype=object).astype(str))
    out_paths = [out_paths[i] for i in order]; out_hashes = [out_hashes[i] for i in order]; vecs = vecs[order]
    save_cache(cache_root, out_paths, out_hashes, vecs)
    log(f"note_vectors: 缓存 {len(out_paths)} 篇 × {vecs.shape[1] if vecs.size else dim} 维，{time.time() - t0:.0f}s")
    return out_paths, vecs


def knn_from_vectors(paths, vecs, k=50, block=2048):
    """精确余弦近邻（分块矩阵乘），返回 {"paths", "idx": int32[n,k], "sim": float32[n,k]}；不足 k 的位置为 -1 / 0。"""
    n = len(paths)
    k = min(k, max(n - 1, 0))
    idx = np.full((n, k), -1, np.int32); sim = np.zeros((n, k), np.float32)
    if n < 2 or k == 0:
        return {"paths": list(paths), "idx": idx, "sim": sim}
    V = np.asarray(vecs, np.float32)
    for s in range(0, n, block):
        e = min(n, s + block)
        S = V[s:e] @ V.T
        for r in range(e - s):
            S[r, s + r] = -2.0                       # 排除自己
        part = np.argpartition(-S, k - 1, axis=1)[:, :k]
        ps = np.take_along_axis(S, part, axis=1)
        order = np.argsort(-ps, axis=1)
        idx[s:e] = np.take_along_axis(part, order, axis=1)
        sim[s:e] = np.take_along_axis(ps, order, axis=1)
    return {"paths": list(paths), "idx": idx, "sim": sim}


def knn_from_jsonl(path, k=50):
    """开发用：每行 {"path", "nb": [[score, path], ...]}（生产 related 接口取回）。只保留目标也在集合内的近邻。"""
    nb = {}
    with open(path, encoding="utf-8") as f:
        for line in f:
            d = json.loads(line)
            if isinstance(d.get("nb"), list) and d["nb"]:
                nb[d["path"]] = [(float(s), q) for s, q in d["nb"]]
    paths = sorted(nb)
    pos = {p: i for i, p in enumerate(paths)}
    idx = np.full((len(paths), k), -1, np.int32); sim = np.zeros((len(paths), k), np.float32)
    for i, p in enumerate(paths):
        j = 0
        for s, q in nb[p]:
            if q in pos and q != p and j < k:
                idx[i, j] = pos[q]; sim[i, j] = s; j += 1
    return {"paths": paths, "idx": idx, "sim": sim}
