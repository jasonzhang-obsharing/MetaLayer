#!/usr/bin/env python3
"""簇对关系的一句话概括（模型生成，界面上标明来源）。

  python relation_summaries.py --stage <stage 目录> --cache-root <运行缓存根> [--pairs 150] [--workers 4]

在 structure_build.prepare() 里于簇命名之后调用：取全库最强的若干簇对（relations.top_pairs，确定性计算），
每对调用一次 OpenRouter 的 deepseek/deepseek-v4.1-flash（与簇命名同一模型与 reasoning.effort），输入只有簇名、概念、
定量关系和桥接笔记的标题，不含正文。输出必须从固定词表选关系类型，并逐字引用输入里的笔记标题作证据；校验不过就丢弃。
结果按簇对缓存在 cluster-labels.sqlite 的 relation_summaries_v2 表。先按两侧簇名来自哪次命名调用查（簇名沿用时不变），
查不到时按两侧的概念成员找：两侧都与写概括时的成员重合 ≥ PAIR_MIN_JACCARD、引用的标题仍是桥接笔记、未满 30 天，就沿用那条概括。
两次都没通过校验的簇对记入 relation_summary_failures，冷却期内且证据标题基本没变就不再重试。
这一步是增强项：任何失败都只让该簇对没有概括，不让整次结构构建失败。结果写进 graph.json["pair_summaries"]。
"""
import argparse
import concurrent.futures
import copy
import hashlib
import json
import os
import re
import sqlite3
import sys
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
from cluster_labels import (MODEL, EFFORT, REUSE_MIN_JACCARD, LabelingError, _jaccard, _json, _openrouter, _response_models,
                            _valid_text, counting)

VERSION = "pair-summaries-1.0"
PROMPT_PATH = HERE / "relation_summary_prompt.txt"
TYPES = ("上下游供需", "客户与供应商", "竞争或替代", "技术或产品依赖", "共同驱动因素", "资本开支传导", "监管与政策影响",
         "同一事件的不同侧面", "分析框架共用", "材料来源重合", "不明")
WEAK_TYPES = ("材料来源重合", "不明")
CONFIDENCE = ("high", "medium", "low")
MAX_SUMMARY_CHARS = 60
DEFAULT_PAIRS = 150
MIN_LIFT = 1.2                     # 同现不到随机预期 1.2 倍的簇对不概括：没有真实关系可说，模型只会硬凑
RULES_VERSION = "rules-3"          # 校验规则版本，进缓存键；规则变了旧概括作废
# 评级与买卖类用词：概括是导航线索，不能读起来像推荐
RE_RATING = re.compile(r"买入|卖出|增持|减持|超配|低配|目标价|上调评级|下调评级|评级上调|评级下调|看多|看空|BuyRating|SellRating|PriceTarget|TargetPrice|"
                       r"\b(?:overweight|underweight|outperform|underperform|upgrade|downgrade|buy|sell)\b", re.I)
MULTI_EVIDENCE_TYPES = ("同一事件的不同侧面", "分析框架共用")
RE_NAME_TOKEN = re.compile(r"[A-Za-z0-9][A-Za-z0-9.+\-&']*[A-Za-z0-9]|[A-Za-z]{2,}")      # 斜杠不算词内字符：“ABC/XYZ”按两个词分别核对
RE_SPLIT = re.compile(r"[\s,，、/·:：;；()（）\[\]【】|与和及—–\-]+")


def log(msg):
    print(time.strftime("%H:%M:%S"), "pairs:", msg, flush=True)


def _load_prompt():
    raw = PROMPT_PATH.read_bytes()
    return raw.decode("utf-8"), hashlib.sha256(raw).hexdigest()


def pair_input(item):
    """给模型的输入：只有名称、概念、数字和标题。"""
    def side(b, concepts):
        return {"name": b.get("display_name") or " · ".join(b["representatives"][:3]), "representative_concepts": b["representatives"][:4],
                "concepts_in_bridge_notes": concepts[:6]}
    return {"a": side(item["a"], item.get("concepts_a", [])), "b": side(item["b"], item.get("concepts_b", [])),
            "stats": {k: item.get(k) for k in ("bridge_notes", "lift", "share_a", "share_b", "first_period", "recent_4", "previous_4")},
            "evidence": [{"title": e["title"][:120], "period": e.get("period"), "source": e.get("source")} for e in item.get("evidence", [])[:10]]}


def _side_terms(side):
    """一侧可被引用的词：簇名及其拆开的片段、代表概念、桥接笔记里的概念。"""
    terms = {side["name"]} | set(side.get("representative_concepts", [])) | set(side.get("concepts_in_bridge_notes", []))
    terms |= {t for t in RE_SPLIT.split(side["name"]) if len(t) >= 2}
    return {t.strip().lower() for t in terms if t and len(t.strip()) >= 2}


def _bigrams(text):
    """中文二字片段 + 英文/数字词，用来判断两段文字有没有具体内容上的重合。"""
    text = text.lower()
    grams = {t for t in RE_NAME_TOKEN.findall(text)}
    for run in re.findall(r"[\u4e00-\u9fff]{2,}", text):
        grams.update(run[i:i + 2] for i in range(len(run) - 1))
    return grams


def check_grounding(result, input_data):
    """对模型返回的概括进行验证：
    - 英文与数字专名只能来自簇名或证据标题。概念列表不能替代被引用的证据标题。
    - 不出现评级与买卖类用词。
    - 两侧都要交代；需要多篇证据的关系类型至少引 2 篇。
    - 句子要和它引用的标题有具体内容上的重合（簇名本身的字不算），挡掉“在共同因素驱动下被一并讨论”这类空话。"""
    summary = result["summary"]
    if RE_RATING.search(summary):
        raise LabelingError("pair_output_rating_words")
    titles = [e["title"] for e in input_data["evidence"]]
    corpus = " ".join([input_data["a"]["name"], input_data["b"]["name"], *titles]).lower()
    unknown = [t for t in RE_NAME_TOKEN.findall(summary) if t.lower() not in corpus]
    if unknown:
        raise LabelingError("pair_output_ungrounded_names:" + ",".join(unknown[:4]))
    if result["relation_type"] not in WEAK_TYPES:
        cited = " ".join(result["evidence"])
        shared = (_bigrams(summary) & _bigrams(cited)) - _bigrams(input_data["a"]["name"] + " " + input_data["b"]["name"])
        if not shared:
            raise LabelingError("pair_output_not_specific")
        said = _bigrams(summary)
        grams = {side: _bigrams(" ".join(_side_terms(input_data[side]))) for side in ("a", "b")}
        for side, other in (("a", "b"), ("b", "a")):
            own = grams[side] - grams[other]                      # 两边共有的字词（如“AI”“生态”）认不出是哪一侧，不算数
            if own and not (own & said):                          # 按二字片段比：句子不必照抄簇名，但要用到这一侧自己的字词
                raise LabelingError("pair_output_side_missing:" + side)
        if result["relation_type"] in MULTI_EVIDENCE_TYPES and len(result["evidence"]) < 2:
            raise LabelingError("pair_output_needs_two_evidence")
    return result


def validate_output(value, titles):
    if not isinstance(value, dict) or set(value) != {"relation_type", "summary", "evidence", "confidence"}:
        raise LabelingError("pair_output_fields_invalid")
    if value["relation_type"] not in TYPES or value["confidence"] not in CONFIDENCE:
        raise LabelingError("pair_output_vocabulary_invalid")
    summary = value["summary"]
    if not isinstance(summary, str) or not summary.strip() or len(summary.strip()) > MAX_SUMMARY_CHARS or "\n" in summary:
        raise LabelingError("pair_output_summary_invalid")
    ev = value["evidence"]
    if not isinstance(ev, list) or len(ev) > 3 or len(set(ev)) != len(ev) or any(e not in titles for e in ev):
        raise LabelingError("pair_output_evidence_invalid")
    if not ev and value["relation_type"] not in WEAK_TYPES:
        raise LabelingError("pair_output_evidence_missing")
    return {"relation_type": value["relation_type"], "summary": summary.strip(), "evidence": list(ev), "confidence": value["confidence"]}


def _provider_response(response, titles):
    try:
        if not isinstance(response, dict) or response.get("error") is not None:
            raise LabelingError("pair_provider_reported_error")
        if response.get("model") not in _response_models(MODEL):
            raise LabelingError("pair_provider_identity_invalid")
        choice = response["choices"][0]
        if choice.get("finish_reason") != "stop":
            raise LabelingError("pair_provider_unfinished")
        content = choice["message"]["content"]
        if not isinstance(content, str) or not content.strip():
            raise LabelingError("pair_provider_content_empty")
        text = content.strip()
        if text.startswith("```"):
            text = text.strip("`").split("\n", 1)[-1].rsplit("```", 1)[0] if "\n" in text else text.strip("`")
        result = validate_output(json.loads(text), titles)
    except (KeyError, TypeError, IndexError, json.JSONDecodeError):
        raise LabelingError("pair_provider_json_invalid") from None
    usage = response.get("usage", {})
    rid = response.get("id")
    result.update(request_id=rid if _valid_text(rid) else None, response_model=response["model"],
                  usage={k: usage[k] for k in ("prompt_tokens", "completion_tokens", "total_tokens") if isinstance(usage, dict) and type(usage.get(k)) is int and usage[k] >= 0})
    return result


def generate(input_data, prompt, request_fn):
    titles = {e["title"] for e in input_data["evidence"]}
    messages = [{"role": "system", "content": prompt}, {"role": "user", "content": _json(input_data)}]
    started, last = time.monotonic(), "pair_provider_error"
    for attempt in range(2):
        body = {"model": MODEL, "reasoning": {"effort": EFFORT}, "messages": copy.deepcopy(messages)}
        if attempt:
            body["messages"].append({"role": "user", "content": "The previous response failed validation (" + last + "). Return only the JSON object; "
                                     "relation_type must be one of the listed values, summary at most 60 characters, evidence copied verbatim from the input titles. "
                                     "ungrounded_names = the summary uses an English or numeric name that appears neither in the two cluster names nor in the evidence titles "
                                     "(names that occur only in the concept lists are not allowed): remove it or use a generic Chinese term. "
                                     "rating_words = do not use rating, target-price or buy/sell wording. "
                                     "not_specific = name at least one concrete company, product, event or indicator taken from the evidence titles you cite. "
                                     "side_missing = the summary must use at least one original name or concept from that side. "
                                     "needs_two_evidence = this relation type needs two evidence titles; otherwise choose another type."})
        try:
            result = check_grounding(_provider_response(request_fn(body), titles), input_data)
            result["latency_ms"] = max(0, round((time.monotonic() - started) * 1000))
            return result
        except LabelingError as error:
            last = str(error)
        except Exception:
            last = "pair_provider_error"
    raise LabelingError(last + "_after_2_attempts")


MAX_AGE_DAYS = 30                  # 概括满 30 天重写一次；期间只要簇名没变、引用的笔记还在这对簇的桥接笔记里，就一直复用
PAIR_MIN_JACCARD = REUSE_MIN_JACCARD   # 两侧成员与写概括时都至少重合这么多，才算同一对簇
FAILURE_COOLDOWN_DAYS = 7          # 两次都没通过校验的簇对，7 天内不再重试
FAILURE_RETRY_TITLE_JACCARD = 0.7  # 冷却期内证据标题与失败时相比重合低于这个值（桥接笔记明显变了）就提前重试


class Cache:
    """按簇对缓存（不是按输入全文）：桥接篇数每天都在变，按全文缓存会让每晚都重写全部概括。
    复用条件：模型与 prompt 没变、两个簇的名称没变、概括引用的笔记标题仍在这对簇的桥接笔记里、未满 MAX_AGE_DAYS。"""
    def __init__(self, path):
        self.memory, self.db = {}, None
        if path is not None:
            self.db = sqlite3.connect(str(path))
            self.db.execute("CREATE TABLE IF NOT EXISTS relation_summaries_v2 (pair_key TEXT NOT NULL, policy TEXT NOT NULL, names_json TEXT NOT NULL, "
                            "result_json TEXT NOT NULL, created REAL NOT NULL, PRIMARY KEY(pair_key, policy))")
            self.db.execute("CREATE TABLE IF NOT EXISTS relation_summary_failures (pair_key TEXT NOT NULL, policy TEXT NOT NULL, titles_json TEXT NOT NULL, "
                            "code TEXT NOT NULL, failed_at REAL NOT NULL, PRIMARY KEY(pair_key, policy))")
            self.db.execute("CREATE TABLE IF NOT EXISTS relation_summary_sides (pair_key TEXT NOT NULL, policy TEXT NOT NULL, a_json TEXT NOT NULL, "
                            "b_json TEXT NOT NULL, PRIMARY KEY(pair_key, policy))")
            self.db.commit()
        self.failures, self.sides, self._candidates = {}, {}, None

    def get(self, pair_key, policy, names, titles, now=None):
        row = (self.db.execute("SELECT names_json, result_json, created FROM relation_summaries_v2 WHERE pair_key=? AND policy=?", (pair_key, policy)).fetchone()
               if self.db else self.memory.get((pair_key, policy)))
        if row is None or row[0] != _json(names) or ((now or time.time()) - row[2]) > MAX_AGE_DAYS * 86400:
            return None
        try:
            result = json.loads(row[1])
            validate_output({k: result[k] for k in ("relation_type", "summary", "evidence", "confidence")}, titles)
            return result
        except (LabelingError, KeyError, TypeError, json.JSONDecodeError):
            return None

    def put(self, pair_key, policy, names, result, now=None, created=None):
        row = (_json(names), _json(result), created if created is not None else (now or time.time()))
        if self.db:
            self.db.execute("INSERT OR REPLACE INTO relation_summaries_v2 VALUES(?,?,?,?,?)", (pair_key, policy, *row)); self.db.commit()
        else:
            self.memory[(pair_key, policy)] = row

    def get_sides(self, pair_key, policy):
        row = (self.db.execute("SELECT a_json, b_json FROM relation_summary_sides WHERE pair_key=? AND policy=?", (pair_key, policy)).fetchone()
               if self.db else self.sides.get((pair_key, policy)))
        return None if row is None else (set(json.loads(row[0])), set(json.loads(row[1])))

    def put_sides(self, pair_key, policy, a, b):
        row = (_json(sorted(a)), _json(sorted(b)))
        if self.db:
            self.db.execute("INSERT OR REPLACE INTO relation_summary_sides VALUES(?,?,?,?)", (pair_key, policy, *row)); self.db.commit()
        else:
            self.sides[(pair_key, policy)] = row

    def match_members(self, policy, a, b, titles, now=None):
        """按成员找同一对簇的旧概括：两侧（两种方向取较好的）都与写概括时重合 ≥ PAIR_MIN_JACCARD，引用的标题仍有效，未满 30 天。
        返回 (概括, 写概括的时间, 当时两侧成员) 或 None。"""
        now = now or time.time()
        if self._candidates is None:                                 # 每次构建只读一遍
            rows = (self.db.execute("SELECT s.pair_key, s.a_json, s.b_json, r.result_json, r.created FROM relation_summary_sides s "
                                    "JOIN relation_summaries_v2 r ON r.pair_key=s.pair_key AND r.policy=s.policy WHERE s.policy=?", (policy,)).fetchall()
                    if self.db else [(k, v[0], v[1], self.memory[(k, pol)][1], self.memory[(k, pol)][2])
                                     for (k, pol), v in self.sides.items() if pol == policy and (k, pol) in self.memory])
            self._candidates = [(k, set(json.loads(x)), set(json.loads(y)), r, c) for k, x, y, r, c in rows]
        best = None
        for key, ra, rb, result_json, created in self._candidates:
            if now - created > MAX_AGE_DAYS * 86400:
                continue
            j = max(min(_jaccard(a, ra), _jaccard(b, rb)), min(_jaccard(a, rb), _jaccard(b, ra)))
            if j < PAIR_MIN_JACCARD or (best and j <= best[0]):
                continue
            try:
                result = json.loads(result_json)
                validate_output({k: result[k] for k in ("relation_type", "summary", "evidence", "confidence")}, titles)
            except (LabelingError, KeyError, TypeError, json.JSONDecodeError):
                continue
            best = (j, result, created, (ra, rb) if min(_jaccard(a, ra), _jaccard(b, rb)) >= min(_jaccard(a, rb), _jaccard(b, ra)) else (rb, ra))
        return None if best is None else best[1:]

    def cooling(self, pair_key, policy, titles, now=None):
        """这对簇最近失败过、未满冷却期、证据标题基本没变：本次不再调用模型。"""
        row = (self.db.execute("SELECT titles_json, failed_at FROM relation_summary_failures WHERE pair_key=? AND policy=?", (pair_key, policy)).fetchone()
               if self.db else self.failures.get((pair_key, policy)))
        if row is None or ((now or time.time()) - row[1]) >= FAILURE_COOLDOWN_DAYS * 86400:
            return False
        try:
            return _jaccard(titles, json.loads(row[0])) >= FAILURE_RETRY_TITLE_JACCARD
        except (TypeError, ValueError):
            return False

    def failed(self, pair_key, policy, titles, code, now=None):
        row = (_json(sorted(titles)), str(code)[:60], now or time.time())
        if self.db:
            self.db.execute("INSERT OR REPLACE INTO relation_summary_failures VALUES(?,?,?,?,?)", (pair_key, policy, *row)); self.db.commit()
        else:
            self.failures[(pair_key, policy)] = (row[0], row[2])

    def succeeded(self, pair_key, policy):
        if self.db:
            self.db.execute("DELETE FROM relation_summary_failures WHERE pair_key=? AND policy=?", (pair_key, policy)); self.db.commit()
        else:
            self.failures.pop((pair_key, policy), None)

    def close(self):
        if self.db:
            self.db.close()


def _name_anchors(data):
    """叶子簇编号 → 它的名称来自哪次命名调用（沿用的簇名指向原调用）。没有命名字段时为空。"""
    import structure_api as api
    try:
        h, _ = api._hierarchy(data)
    except Exception:
        return {}
    return {n["id"]: n.get("label_reused_from") or n.get("label_request_signature")
            for n in h.get("nodes", []) if n.get("label_request_signature")}


def stable_pair_key(anchors, a_ref, b_ref):
    """簇对缓存键：两侧簇名来源的前 24 位；任一侧缺来源时退回按簇编号（relations.pair_key）。"""
    import relations
    a, b = anchors.get(a_ref.split(":", 1)[-1]), anchors.get(b_ref.split(":", 1)[-1])
    if not a or not b:
        return relations.pair_key(a_ref, b_ref)
    x, y = sorted((a[:24], b[:24]))
    return f"name:{x}|{y}"


def summarize(data, *, pairs=DEFAULT_PAIRS, cache_path=None, request_fn=None, workers=4, progress=None, now=None):
    """返回写进 graph["pair_summaries"] 的字典。单个簇对失败只记数，不抛出。"""
    import relations
    prompt, prompt_sha = _load_prompt()
    top = relations.top_pairs(data, limit=pairs, min_lift=MIN_LIFT)
    counts = {"requests": 0}
    transport = counting(request_fn or _openrouter, counts)
    cache = Cache(cache_path)
    out = {"version": VERSION, "model": MODEL, "reasoning_effort": EFFORT, "prompt_sha256": prompt_sha, "built": time.strftime("%Y-%m-%d %H:%M"),
           "structure_revision": top["structure_revision"], "requested": len(top["items"]), "items": [], "failed": 0, "cached": 0,
           "called": 0, "cooling": 0, "usage": {"total_tokens": 0}}
    jobs = []
    policy = f"{MODEL}|{EFFORT}|{prompt_sha}|{RULES_VERSION}"
    anchors = _name_anchors(data)
    groups, all_names = relations.groups_for(data), data["g"]["names"]
    out["matched"] = 0

    def side_members(ref):
        node = groups.nodes.get(ref.split(":", 1)[-1])
        return {hashlib.sha1(all_names[i].encode("utf-8")).hexdigest()[:10] for i in node["members"]} if node else set()
    try:
        for item in top["items"]:
            input_data = pair_input(item)
            key = relations.pair_key(item["a"]["cluster_id"], item["b"]["cluster_id"])
            ckey = stable_pair_key(anchors, item["a"]["cluster_id"], item["b"]["cluster_id"])
            names = [input_data["a"]["name"], input_data["b"]["name"]]
            a_m, b_m = side_members(item["a"]["cluster_id"]), side_members(item["b"]["cluster_id"])
            titles_ok = set(item.get("_titles") or ()) | {e["title"] for e in input_data["evidence"]}
            hit = cache.get(ckey, policy, names, titles_ok, now)
            if hit is None and ckey != key:
                hit = cache.get(key, policy, names, titles_ok, now)     # 旧版按簇编号存的概括：簇名没变就接着用，并改存到新键
                if hit is not None:
                    cache.put(ckey, policy, names, hit, now)
            if hit is None and a_m and b_m:
                found = cache.match_members(policy, a_m, b_m, titles_ok, now)   # 两侧成员基本没变：簇被改名或换了编号也沿用
                if found is not None:
                    hit, created, sides = found
                    cache.put(ckey, policy, names, hit, now, created=created)   # 保留原写作时间，30 天到期照常重写
                    cache.put_sides(ckey, policy, *sides)                         # 保留原成员作基准，漂移不会逐代累积
                    out["matched"] += 1
            if hit is not None and a_m and b_m and cache.get_sides(ckey, policy) is None:
                cache.put_sides(ckey, policy, a_m, b_m)
            cool = hit is None and cache.cooling(ckey, policy, [e["title"] for e in input_data["evidence"]], now)
            jobs.append((item, input_data, key, ckey, hit, cool, a_m, b_m))
        results = {}
        with concurrent.futures.ThreadPoolExecutor(max_workers=max(1, min(int(workers), 16))) as pool:
            futures = {pool.submit(generate, input_data, prompt, transport): (item, input_data, key, ckey, a_m, b_m)
                       for item, input_data, key, ckey, hit, cool, a_m, b_m in jobs if hit is None and not cool}
            out["called"] = len(futures)
            for future in concurrent.futures.as_completed(futures):
                item, input_data, key, ckey, a_m, b_m = futures[future]
                try:
                    result = future.result()
                    cache.put(ckey, policy, [input_data["a"]["name"], input_data["b"]["name"]], result, now)
                    if a_m and b_m:
                        cache.put_sides(ckey, policy, a_m, b_m)
                    cache.succeeded(ckey, policy)
                    results[key] = result
                    out["usage"]["total_tokens"] += result.get("usage", {}).get("total_tokens", 0)
                except Exception as error:
                    out["failed"] += 1
                    out.setdefault("errors", {})
                    code = str(error)[:60]
                    out["errors"][code] = out["errors"].get(code, 0) + 1
                    cache.failed(ckey, policy, [e["title"] for e in input_data["evidence"]], code, now)
                if progress:
                    progress({"done": len(results) + out["failed"], "total": len(futures)})
        out["requests"] = counts["requests"]
        for item, input_data, key, ckey, hit, cool, a_m, b_m in jobs:
            result = hit or results.get(key)
            if cool:
                out["cooling"] += 1
            if hit is not None:
                out["cached"] += 1
            row = {"key": key,
                   "a": {"cluster_id": item["a"]["cluster_id"], "name": input_data["a"]["name"]}, "b": {"cluster_id": item["b"]["cluster_id"], "name": input_data["b"]["name"]},
                   **{k: item.get(k) for k in ("bridge_notes", "lift", "first_period", "recent_4", "previous_4", "trend_ratio")}}
            if result is not None:
                by_title = {**(item.get("_titles") or {}), **{e["title"][:120]: e["path"] for e in item.get("evidence", [])}}
                row.update(relation_type=result["relation_type"], summary=result["summary"], confidence=result["confidence"],
                           evidence=[{"title": t, "path": by_title.get(t)} for t in result["evidence"]])
            out["items"].append(row)
    finally:
        cache.close()
    out["summarized"] = sum(1 for r in out["items"] if r.get("summary"))
    return out


_lookup_cache = {}


def lookup(graph, a_ref, b_ref):
    """给 relations 工具用：取一对簇的模型概括（没有则 None）。"""
    import relations
    ps = (graph or {}).get("pair_summaries")
    if not isinstance(ps, dict) or ps.get("version") != VERSION:
        return None
    cached = _lookup_cache.get("index")
    if cached is None or cached[0] is not ps:                       # 按对象身份缓存：结构快照换了就重建
        cached = _lookup_cache["index"] = (ps, {r["key"]: r for r in ps.get("items", []) if r.get("summary")})
    return cached[1].get(relations.pair_key(a_ref, b_ref))


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--stage", default=os.environ.get("METALAYER_STRUCTURE_CACHE")); ap.add_argument("--cache-root", default=str(HERE.parent / ".cache"))
    ap.add_argument("--pairs", type=int, default=DEFAULT_PAIRS); ap.add_argument("--workers", type=int, default=4)
    a = ap.parse_args(argv)
    if not a.stage:
        ap.error("--stage or METALAYER_STRUCTURE_CACHE is required")
    stage, cache_root = Path(a.stage).resolve(), Path(a.cache_root).expanduser().resolve()
    t0 = time.time()
    import brief
    data = brief._load_paths({"index": stage / "index.sqlite", "graph": stage / "graph.json", "audit": None, "revision": None, "generation": None})
    try:
        out = summarize(data, pairs=a.pairs, cache_path=cache_root / "cluster-labels.sqlite", workers=a.workers)
    except Exception as exc:                                        # 增强项：出任何问题都不让构建失败
        log(f"不可用（{type(exc).__name__}: {exc}）")
        out = {"version": VERSION, "status": "unavailable", "error": f"{type(exc).__name__}: {exc}"[:200], "items": []}
    graph = json.loads((stage / "graph.json").read_text(encoding="utf-8"))
    graph["pair_summaries"] = out
    (stage / "graph.json").write_text(json.dumps(graph, ensure_ascii=False, separators=(",", ":")), encoding="utf-8")
    print(json.dumps({"pair_summaries": {k: out.get(k) for k in ("requested", "summarized", "cached", "matched", "called", "cooling", "failed", "requests", "errors", "usage", "status")}, "seconds": round(time.time() - t0, 1)},
                     ensure_ascii=False), flush=True)


if __name__ == "__main__":
    main()
