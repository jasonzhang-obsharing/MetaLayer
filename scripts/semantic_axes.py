"""语义维度轴：用一组锚句在向量空间里定一个方向，把每篇笔记的均值向量投影上去得到分数。

- 构建期（semantic_layer.main 调用 build）：取锚句的查询向量（Voyage，按文本缓存）→ 方向 → 全库分数，写进 graph["semantic"]["axes"]。
- 查询期（evolve、Dashboard、MCP）：只读写好的分数；series() 按期汇总，先减来源基准，再与对象自己的历史比较。
- 自定义锚句由服务端 axis_service 现算，方向与打分用同一套函数。

分数的绝对值没有含义（卖方与公司材料天然偏乐观）；有含义的是同一对象相对自身历史的变化，以及扣除来源基准后的差值。
"""
import hashlib
import json
import math
import os
from pathlib import Path

import numpy as np

HERE = Path(__file__).resolve().parent
VERSION = "semantic-axes-1.0"
CONFIG = HERE / "semantic_axes.yaml"
ANCHOR_CACHE = "axis_anchors.json"
SCALE = 10000                      # 分数以整数 ×10000 存，缺向量的笔记为 null
MIN_ANCHORS, MAX_ANCHORS, MAX_ANCHOR_CHARS = 1, 24, 300
MAX_AXES = 12
MIN_PERIOD_N = 5                   # 一期少于这么多篇有分数的笔记，不给均值
MIN_HISTORY = 3                    # 至少这么多个此前的有效期，才给相对自身历史的 z


def unit(x):
    x = np.asarray(x, np.float32)
    n = np.linalg.norm(x, axis=-1, keepdims=True)
    return x / np.maximum(n, 1e-9)


def load_config(path=None):
    import yaml
    raw = yaml.safe_load(Path(path or CONFIG).read_text(encoding="utf-8")) or {}
    axes = []
    for a in raw.get("axes") or []:
        axes.append(validate_axis(a))
    ids = [a["id"] for a in axes]
    if len(set(ids)) != len(ids):
        raise ValueError("semantic_axes: duplicate axis id")
    if len(axes) > MAX_AXES:
        raise ValueError(f"semantic_axes: at most {MAX_AXES} axes (each adds about 100KB to the Dashboard)")
    return {"version": raw.get("version", 1), "axes": axes}


def resolve_config(explicit=None, log=print):
    """锚句文件的取用顺序：显式指定 → 库内 MetaLayer/scripts/semantic_axes.yaml（如有修改，
    下一次夜间构建生效，不需要发布）→ 运行副本自带的那份。库内文件写坏了就退回自带的，并把原因记在结果里。
    返回 (配置, 来源, 错误或 None)。"""
    if explicit:
        return load_config(explicit), "explicit", None
    error = None
    vault = os.environ.get("METALAYER_VAULT")
    if vault:
        candidate = Path(vault).expanduser() / "MetaLayer" / "scripts" / "semantic_axes.yaml"
        if candidate.is_file():
            try:
                return load_config(candidate), "vault", None
            except Exception as exc:
                error = f"{type(exc).__name__}: {exc}"[:200]
                log(f"axes: 库内锚句文件无效，改用运行副本自带的（{error}）")
    return load_config(CONFIG), "bundled", error


def validate_axis(a, require_id=True):
    if not isinstance(a, dict):
        raise ValueError("axis must be an object")
    aid = str(a.get("id") or "").strip()
    if require_id and not (aid and aid.replace("_", "").isalnum() and len(aid) <= 32):
        raise ValueError("axis id must be 1–32 letters, digits or underscores")
    out = {"id": aid or "custom", "name": str(a.get("name") or aid or "自定义")[:40]}
    for pole in ("pos", "neg"):
        items = a.get(pole) or []
        if isinstance(items, str):
            items = [x for x in items.splitlines()]
        items = list(dict.fromkeys(str(x).strip() for x in items if str(x).strip()))
        if len(items) > MAX_ANCHORS or any(len(x) > MAX_ANCHOR_CHARS for x in items):
            raise ValueError(f"each pole allows at most {MAX_ANCHORS} anchors of {MAX_ANCHOR_CHARS} characters")
        out[pole] = items
    if len(out["pos"]) < MIN_ANCHORS:
        raise ValueError("the positive pole needs at least one anchor sentence")
    out["pos_label"] = str(a.get("pos_label") or "正极")[:20]
    out["neg_label"] = str(a.get("neg_label") or ("负极" if out["neg"] else "无"))[:20]
    return out


def anchors_hash(axis, model):
    body = json.dumps({"model": model, "pos": axis["pos"], "neg": axis["neg"]}, ensure_ascii=False, sort_keys=True)
    return hashlib.sha256(body.encode("utf-8")).hexdigest()[:16]


def voyage_embedder(client, model, dim):
    """返回 embed(texts) -> float32[n, dim]。与搜索的查询向量同一种取法：每句单独成文、input_type=query。"""
    def embed(texts):
        out = []
        for i in range(0, len(texts), 64):
            r = client.contextualized_embed(inputs=[[t] for t in texts[i:i + 64]], model=model, input_type="query", output_dimension=dim)
            out.extend(x.embeddings[0] for x in r.results)
        return np.asarray(out, np.float32)
    return embed


class AnchorCache:
    """锚句向量按 (模型, 文本) 缓存在 <cache_root>/semantic/axis_anchors.json；锚句没改就不再调用 Voyage。"""
    def __init__(self, cache_root, model, name=ANCHOR_CACHE, max_items=None):
        self.path = Path(cache_root) / "semantic" / name if cache_root else None
        self.model = model
        self.data = {}
        if self.path and self.path.is_file():
            try:
                raw = json.loads(self.path.read_text(encoding="utf-8"))
                if raw.get("model") == model:
                    self.data = raw.get("vectors", {})
            except (ValueError, OSError):
                self.data = {}
        if max_items is not None and len(self.data) > max_items:      # 只是省重复调用的缓存，超限就清空重来
            self.data = {}

    @staticmethod
    def key(text):
        return hashlib.sha256(text.encode("utf-8")).hexdigest()[:24]

    def vectors(self, texts, embed):
        missing = [t for t in dict.fromkeys(texts) if self.key(t) not in self.data]
        if missing:
            got = embed(missing)
            if len(got) != len(missing):
                raise RuntimeError("anchor embedding returned a different number of vectors")
            for t, v in zip(missing, got):
                self.data[self.key(t)] = [round(float(x), 6) for x in v]
            self.save()
        return np.asarray([self.data[self.key(t)] for t in texts], np.float32), len(missing)

    def save(self):
        if not self.path:
            return
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_name(self.path.name + ".tmp")
        tmp.write_text(json.dumps({"model": self.model, "vectors": self.data}, separators=(",", ":")), encoding="utf-8")
        os.replace(tmp, self.path)


def direction(pos_vecs, neg_vecs=None):
    """方向 = 正极均值 − 负极均值（各自先归一）；只有正极时退化为“与这组句子的相似度”。返回 (unit 方向, 两极均值的余弦或 None)。"""
    p = unit(unit(pos_vecs).mean(axis=0))
    if neg_vecs is None or len(neg_vecs) == 0:
        return p, None
    n = unit(unit(neg_vecs).mean(axis=0))
    return unit(p - n), float(p @ n)


def auc(pos, neg):
    """正类分数高于负类分数的概率（并列算一半）。用秩和计算。"""
    pos, neg = np.asarray(pos, np.float64), np.asarray(neg, np.float64)
    if not len(pos) or not len(neg):
        return None
    allv = np.concatenate([pos, neg])
    order = allv.argsort(kind="mergesort")
    ranks = np.empty(len(allv), np.float64)
    ranks[order] = np.arange(1, len(allv) + 1)
    sorted_v = allv[order]
    i = 0
    while i < len(sorted_v):                                  # 并列取平均秩
        j = i
        while j + 1 < len(sorted_v) and sorted_v[j + 1] == sorted_v[i]:
            j += 1
        if j > i:
            ranks[order[i:j + 1]] = (i + j) / 2 + 1
        i = j + 1
    return float((ranks[:len(pos)].sum() - len(pos) * (len(pos) + 1) / 2) / (len(pos) * len(neg)))


def score_block(axis, scores, sem, data=None, top=10):
    """一条轴的全库统计：均值、标准差、来源基准、两端的笔记，tone 轴另给对情绪标签的区分度。scores: float 数组，缺失为 nan。"""
    have = ~np.isnan(scores)
    vals = scores[have]
    out = {"covered": int(have.sum()), "mean": round(float(vals.mean()), 5) if len(vals) else None,
           "std": round(float(vals.std()), 5) if len(vals) else None, "baseline": {}, "top": [], "bottom": []}
    if not len(vals):
        return out
    src_names = sem.get("src_names") or []
    src_idx = np.asarray([row[4] for row in sem["nodes"]], np.int64)
    for k, name in enumerate(src_names):
        m = have & (src_idx == k)
        if m.sum() >= 20:
            out["baseline"][name] = round(float(scores[m].mean()), 5)
    order = np.argsort(np.where(have, scores, -np.inf))
    out["top"] = [[int(i), int(round(float(scores[i]) * SCALE))] for i in order[::-1][:top] if have[i]]
    order_low = np.argsort(np.where(have, scores, np.inf))
    out["bottom"] = [[int(i), int(round(float(scores[i]) * SCALE))] for i in order_low[:top] if have[i]]
    if data is not None and axis["id"] == "tone":
        by_path = {v["path"]: k for k, v in data["notes"].items()}
        sent = data.get("sent") or {}
        labels = [sent.get(by_path.get(p)) for p in sem["paths"]]
        pos = [float(scores[i]) for i, l in enumerate(labels) if l == "pos" and have[i]]
        neg = [float(scores[i]) for i, l in enumerate(labels) if l == "neg" and have[i]]
        neu = [float(scores[i]) for i, l in enumerate(labels) if l == "neu" and have[i]]
        if len(pos) >= 10 and len(neg) >= 10:
            out["validation"] = {"against": "情绪标签（正面 vs 负面）", "auc": round(auc(pos, neg), 4), "n_pos": len(pos), "n_neg": len(neg),
                                 "mean_pos": round(float(np.mean(pos)), 5), "mean_neu": round(float(np.mean(neu)), 5) if neu else None,
                                 "mean_neg": round(float(np.mean(neg)), 5)}
    return out


def build(sem, vec_paths, vecs, data, embed, cache_root=None, model="voyage-context-4", config=None, log=print):
    """返回写进 sem["axes"] 的字典。取不到锚句向量时返回 status=unavailable，不让夜间构建失败。"""
    try:
        cfg, source, config_error = resolve_config(config, log)
    except Exception as exc:
        log(f"axes: 锚句文件无效（{type(exc).__name__}: {exc}）")
        return {"version": VERSION, "status": "unavailable", "error": f"{type(exc).__name__}: {exc}"[:200], "axes": [], "scores": {}}
    if not cfg["axes"]:
        return {"version": VERSION, "status": "disabled", "axes": [], "scores": {}}
    pos_of = {p: i for i, p in enumerate(vec_paths)}
    rows = np.asarray([pos_of.get(p, -1) for p in sem["paths"]], np.int64)
    have = rows >= 0
    V = np.asarray(vecs, np.float32)
    cache = AnchorCache(cache_root, model)
    out = {"version": VERSION, "status": "ok", "model": model, "config_version": cfg["version"], "config_source": source,
           "axes": [], "scores": {}, "correlation": {}}
    if config_error:
        out["config_error"] = config_error
    fetched = 0
    try:
        for axis in cfg["axes"]:
            pv, a = cache.vectors(axis["pos"], embed)
            nv, b = cache.vectors(axis["neg"], embed) if axis["neg"] else (None, 0)
            fetched += a + b
            d, pole_cos = direction(pv, nv)
            scores = np.full(len(sem["paths"]), np.nan, np.float64)
            if have.any():
                scores[have] = V[rows[have]] @ d
            block = score_block(axis, scores, sem, data)
            out["axes"].append({"id": axis["id"], "name": axis["name"], "pos_label": axis["pos_label"], "neg_label": axis["neg_label"],
                                "anchors": [len(axis["pos"]), len(axis["neg"])], "anchors_hash": anchors_hash(axis, model),
                                "pole_cosine": None if pole_cos is None else round(pole_cos, 4), **block})
            out["scores"][axis["id"]] = [None if math.isnan(s) else int(round(s * SCALE)) for s in scores]
    except Exception as exc:                                   # 网络、额度、配置错误都不应让整次结构构建失败
        log(f"axes: 不可用（{type(exc).__name__}: {exc}）")
        return {"version": VERSION, "status": "unavailable", "error": f"{type(exc).__name__}: {exc}"[:200], "axes": [], "scores": {}}
    ids = [a["id"] for a in out["axes"]]
    for i, a in enumerate(ids):
        for b in ids[i + 1:]:
            x = np.asarray([np.nan if v is None else v for v in out["scores"][a]], np.float64)
            y = np.asarray([np.nan if v is None else v for v in out["scores"][b]], np.float64)
            m = ~np.isnan(x) & ~np.isnan(y)
            if m.sum() >= 30:
                out["correlation"][f"{a}~{b}"] = round(float(np.corrcoef(x[m], y[m])[0, 1]), 3)
    by_path = {v["path"]: k for k, v in data["notes"].items()}
    ym = data.get("ym") or {}
    out["ym"] = [int(ym[by_path[p]][0]) * 100 + int(ym[by_path[p]][1]) if p in by_path and by_path[p] in ym and ym[by_path[p]][0] else 0 for p in sem["paths"]]
    log(f"axes: {len(ids)} 条轴，{int(have.sum())}/{len(have)} 篇有分数，新取锚句向量 {fetched} 句；"
        + "；".join(f"{a['id']} 两极余弦 {a['pole_cosine']}" + (f"、对情绪标签区分度 {a['validation']['auc']}" if a.get("validation") else "") for a in out["axes"]))
    return out


# ---------- 查询期 ----------
def available(sem):
    ax = (sem or {}).get("axes")
    return isinstance(ax, dict) and ax.get("version") == VERSION and ax.get("status") == "ok" and bool(ax.get("axes"))


def adjusted_scores(sem, axis_id):
    """每篇笔记的分数减去它所属来源的基准（没有基准的来源减全库均值）。返回 float 数组（缺失为 nan），单位为原始分数。"""
    ax = sem["axes"]
    meta = next(a for a in ax["axes"] if a["id"] == axis_id)
    raw = np.asarray([np.nan if v is None else v / SCALE for v in ax["scores"][axis_id]], np.float64)
    src_names = sem.get("src_names") or []
    base = np.full(len(raw), meta["mean"] if meta.get("mean") is not None else 0.0, np.float64)
    for i, row in enumerate(sem["nodes"]):
        name = src_names[row[4]] if 0 <= row[4] < len(src_names) else None
        if name in meta["baseline"]:
            base[i] = meta["baseline"][name]
    return raw - base, meta


def series(sem, axis_id, members_by_period, min_n=MIN_PERIOD_N, min_history=MIN_HISTORY):
    """members_by_period: [(期, [semantic 下标...])]，按时间升序。返回每期的来源校正均值、95% 区间、相对自身历史的 z。

    - value：当期成员的（分数 − 来源基准）均值，再除以全库分数标准差，单位是“全库标准差”。
    - lo / hi：均值的 95% 区间（正态近似）。
    - z_history：当期 value 相对此前各有效期 value 的均值与标准差；此前有效期不足 min_history 个时为 null。
    """
    adj, meta = adjusted_scores(sem, axis_id)
    sd = meta.get("std") or 1.0
    rows, hist = [], []
    for period, members in members_by_period:
        v = adj[np.asarray(members, np.int64)] if len(members) else np.asarray([], np.float64)
        v = v[~np.isnan(v)] / sd
        row = {"period": period, "n": int(len(v)), "value": None, "lo": None, "hi": None, "z_history": None}
        if len(v) >= min_n:
            m, se = float(v.mean()), float(v.std(ddof=1) / math.sqrt(len(v))) if len(v) > 1 else 0.0
            row.update(value=round(m, 3), lo=round(m - 1.96 * se, 3), hi=round(m + 1.96 * se, 3))
            if len(hist) >= min_history:
                hs = float(np.std(hist))
                row["z_history"] = round((m - float(np.mean(hist))) / hs, 2) if hs > 1e-9 else None
            hist.append(m)
        rows.append(row)
    return {"axis": axis_id, "name": meta["name"], "pos_label": meta["pos_label"], "neg_label": meta["neg_label"], "rows": rows,
            "unit": "全库标准差（已扣来源基准）"}


def describe(sem):
    """给 MCP / CLI 的轴清单（不含逐篇分数）。"""
    if not available(sem):
        return {"status": (sem or {}).get("axes", {}).get("status", "unavailable"), "axes": []}
    ax = sem["axes"]
    return {"status": "ok", "version": ax["version"], "model": ax.get("model"), "correlation": ax.get("correlation", {}),
            "config_source": ax.get("config_source"), "config_error": ax.get("config_error"),
            "axes": [{k: a.get(k) for k in ("id", "name", "pos_label", "neg_label", "anchors", "pole_cosine", "covered", "mean", "std", "baseline", "validation")}
                     | {"top": [{"path": sem["paths"][i], "title": sem["titles"][i], "score": s / SCALE} for i, s in a["top"][:5]],
                        "bottom": [{"path": sem["paths"][i], "title": sem["titles"][i], "score": s / SCALE} for i, s in a["bottom"][:5]]}
                     for a in ax["axes"]]}


# ---------- 向量类演变信号：中心漂移、离散度、新颖度 ----------
MIN_DRIFT_N = 20                   # 一期少于这么多篇有向量的笔记，不算漂移
NOVEL_SIM = 0.65                   # 与此前所有笔记的最高相似度低于它，算“新内容”
PERMUTATIONS = 40
DRIFT_RATIO = 2.0                  # 漂移达到噪声线的这么多倍才标为明显移动：相邻两期内容总会变，只超过噪声线不说明问题


def drift_series(members_by_period, lookup, titles=None, min_n=MIN_DRIFT_N, seed=7):
    """members_by_period: [(期, [路径...])] 按时间升序；lookup(paths) -> (命中的下标列表, float32 单位向量矩阵)。

    每个有效期给出：
    - drift：本期中心与上一个有效期中心的余弦距离；noise_p95：把两期笔记混在一起随机重分 40 次得到的距离的 95 分位；
      ratio = drift ÷ noise_p95，达到 2 倍才标为明显移动（significant）。
    - dispersion：本期笔记到本期中心的平均余弦距离（越大越分散）。
    - novel_share：本期笔记里，与此前全部笔记的最高相似度低于 0.65 的比例。
    - movers：沿移动方向投影最大的三篇，用来解释“往哪里移动”。
    """
    rng = np.random.default_rng(seed)
    rows, prev, seen = [], None, None
    for period, paths in members_by_period:
        hit, V = lookup(paths)
        row = {"period": period, "n": int(len(hit)), "drift": None, "noise_p95": None, "ratio": None, "significant": None,
               "dispersion": None, "novel_share": None, "movers": []}
        if len(hit) >= min_n:
            c = unit(V.mean(axis=0))
            row["dispersion"] = round(float(1 - (V @ c).mean()), 4)
            if seen is not None and len(seen):
                best = np.max(V @ seen.T, axis=1)
                row["novel_share"] = round(float((best < NOVEL_SIM).mean()), 3)
            if prev is not None:
                pc, PV = prev
                row["drift"] = round(float(1 - c @ pc), 4)
                pool = np.vstack([PV, V]); k = len(PV); perm = []
                for _ in range(PERMUTATIONS):
                    order = rng.permutation(len(pool))
                    a, b = unit(pool[order[:k]].mean(axis=0)), unit(pool[order[k:]].mean(axis=0))
                    perm.append(float(1 - a @ b))
                row["noise_p95"] = round(float(np.percentile(perm, 95)), 4)
                row["ratio"] = round(row["drift"] / max(row["noise_p95"], 1e-6), 2)
                row["significant"] = bool(row["ratio"] >= DRIFT_RATIO)
                move = unit(c - pc)
                top = np.argsort(-(V @ move))[:3]
                row["movers"] = [(titles or {}).get(paths[hit[i]], paths[hit[i]].rsplit("/", 1)[-1])[:70] for i in top]
            prev = (c, V)
        if len(hit):
            seen = V if seen is None else np.vstack([seen, V])
        rows.append(row)
    return rows
