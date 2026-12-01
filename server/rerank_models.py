"""重排模型的选择与切换（MCP 0.12.0 起）。搜索与公司阅读清单都从这里取在用的模型。

在用的模型按这个顺序取：库内 MetaLayer/config/models.yaml 的 rerank → 运行配置 search.rerank.model → DEFAULT_RERANK。
- 库内文件改了，服务最多 CHECK_SECONDS 秒后读到（调度线程每分钟也看一次）。新名字先给一对样本打分，成功才换用，
  并记进运行目录的 rerank-models.json，重启后照用；名字不被接受时继续用原来的模型，等文件再改才重试；
  网络之类的临时失败隔 RETRY_SECONDS 秒再试。文件写坏时一律保持现状，原因写进 status.rerank。
- try 写了模型名时只比较、不换用。比较由订阅了 "try" 的服务完成（阅读清单：同一批样本两个模型各打一遍分，
  近期算过的几份清单各算一遍），结果存进 rerank-models.json，同一对模型不重复比较。
- 订阅 "switch" 的服务在换用之后收到 (原模型, 新模型)，阅读清单借此换算门槛。
"""
import json
import math
import os
import re
import threading
import time

import yaml

DEFAULT_RERANK = "rerank-3"
FILE_REL = "MetaLayer/config/models.yaml"
STATE_FILE = "rerank-models.json"
CHECK_SECONDS = 20
RETRY_SECONDS = 300
PROBE_QUERY = "重排模型可用性检查"
PROBE_DOC = "这是一段用来确认重排模型可以调用的文字。"
NAME = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._\-]{0,63}$")
PERMANENT = {"InvalidRequestError", "MalformedRequestError"}       # 名字不被接受：等文件再改才重试
KEYS = {"rerank", "try"}
SOURCES = {"vault": "库内 models.yaml", "config": "运行配置", "default": "缺省"}


def configured_model(cfg):
    """运行配置里的模型名，没有时用缺省。"""
    return (((cfg or {}).get("search") or {}).get("rerank") or {}).get("model") or DEFAULT_RERANK


def clock_text(ts):
    return time.strftime("%m-%d %H:%M", time.localtime(ts)) if ts else "?"


class RerankModels:
    def __init__(self, cfg, client, data_dir=None, log=print, clock=time.time, background=True):
        """client：有 rerank(query, docs, model=, top_k=) 的对象，或返回它的无参函数。background=False 时试调用与比较在调用方线程里做完（测试用）。"""
        self.cfg, self._client, self.log, self.clock, self.background = cfg, client, log, clock, background
        vault = os.path.expanduser(cfg.get("vault_path") or "")
        self.path = os.path.join(vault, FILE_REL) if vault else None
        self.state_path = os.path.join(os.path.expanduser(data_dir), STATE_FILE) if data_dir else None
        self._lock = threading.RLock()
        self._listeners = {"switch": [], "try": []}
        self._sig, self._checked = None, None
        self._failed = {}                       # 模型 → (文件签名, 隔多久再试；None = 等文件再改)
        self.file = {"path": FILE_REL, "found": False, "rerank": None, "try": None, "error": None, "unknown_keys": []}
        self.pending, self.last_error = None, None
        state = self._load_state()
        self.current = state.get("model") or configured_model(cfg)
        self.source = state.get("source") or ("config" if (((cfg.get("search") or {}).get("rerank") or {}).get("model")) else "default")
        self.since, self.previous = state.get("since"), state.get("previous")
        self.trial = state.get("trial")
        self._trying, self._ready = None, False
        self.check(force=True)

    # ---------- 对外 ----------
    def model(self):
        """在用的模型。顺带按间隔看一眼库内文件有没有改。"""
        self.check()
        with self._lock:
            return self.current

    def subscribe(self, kind, fn):
        self._listeners[kind].append(fn)

    def start(self):
        """各服务都订阅完之后调用：从这时起才做 try 的比较（启动时文件里已经写了 try 的情形）。"""
        with self._lock:
            self._ready = True
        self.check(force=True)

    def check(self, force=False):
        now = self.clock()
        start = None
        with self._lock:
            if not force and self._checked is not None and now - self._checked < CHECK_SECONDS:
                return
            self._checked = now
            sig = self._stat()
            if sig != self._sig:
                self._sig = sig
                self._read()
            want, source = self._desired()
            if want is not None:
                if want == self.current:
                    self.source = source
                    if self.pending and self.pending["model"] != want:
                        self.pending = None
                elif self._may_try(want, now):
                    self.pending = {"model": want, "source": source, "started": now}
                    start = ("switch", want, source, self._sig)
            trial_start = self._may_compare()
        if start:
            self._spawn(self._switch, *start[1:])
        if trial_start:
            self._spawn(self._compare, *trial_start)

    def status(self):
        with self._lock:
            return {"model": self.current, "source": self.source, "source_text": SOURCES.get(self.source, self.source), "since": self.since,
                    "previous": self.previous, "configured": configured_model(self.cfg), "default": DEFAULT_RERANK, "file": dict(self.file),
                    "pending": dict(self.pending) if self.pending else None, "last_error": dict(self.last_error) if self.last_error else None,
                    "trial": dict(self.trial) if self.trial else None, "checked_at": self._checked}

    # ---------- 文件 ----------
    def _stat(self):
        if not self.path:
            return None
        try:
            st = os.stat(self.path)
        except OSError:
            return None
        return (st.st_mtime_ns, st.st_size)

    def _read(self):
        f = {"path": FILE_REL, "found": False, "rerank": None, "try": None, "error": None, "unknown_keys": []}
        if self._sig is not None:
            f["found"] = True
            try:
                with open(self.path, encoding="utf-8") as fh:
                    data = yaml.safe_load(fh)
                data = {} if data is None else data
                if not isinstance(data, dict):
                    raise ValueError("文件内容应是“键: 值”的形式")
                f["unknown_keys"] = sorted(str(k) for k in data if k not in KEYS)
                for k in KEYS:
                    v = data.get(k)
                    if v is None or (isinstance(v, str) and not v.strip()):
                        continue
                    if not isinstance(v, str) or not NAME.match(v.strip()):
                        raise ValueError(f"{k} 的值 {v!r} 不是模型名")
                    f["rerank" if k == "rerank" else "try"] = v.strip()
            except Exception as exc:
                f["error"] = f"{type(exc).__name__}: " + " ".join(str(exc).split())[:200]
                f["rerank"] = f["try"] = None
        self.file = f
        if f["error"]:
            self.log(f"rerank: 库内 models.yaml 读不了（{f['error']}），继续用 {self.current}")

    def _desired(self):
        """(应当用的模型, 来源)；文件写坏时返回 (None, None)，保持现状。"""
        if self.file["found"] and self.file["error"]:
            return None, None
        if self.file["rerank"]:
            return self.file["rerank"], "vault"
        cfg_model = ((self.cfg.get("search") or {}).get("rerank") or {}).get("model")
        return (cfg_model, "config") if cfg_model else (DEFAULT_RERANK, "default")

    # ---------- 换用 ----------
    def _may_try(self, want, now):
        if self.pending and self.pending["model"] == want:
            return False
        failed = self._failed.get(want)
        if failed:
            sig, retry_after = failed
            if retry_after is None and sig == self._sig:
                return False
            if retry_after is not None and now < retry_after:
                return False
        return True

    def _client_obj(self):
        return self._client() if callable(self._client) and not hasattr(self._client, "rerank") else self._client

    def probe(self, model):
        """给一对样本打分；不报错且分数完整才算可用。"""
        r = self._client_obj().rerank(PROBE_QUERY, [PROBE_DOC], model=model, top_k=1)
        res = list(getattr(r, "results", None) or [])
        if len(res) != 1 or not math.isfinite(float(res[0].relevance_score)):
            raise ValueError("模型返回的分数不完整")

    def _switch(self, want, source, sig):
        try:
            self.probe(want)
        except Exception as exc:
            name = type(exc).__name__
            permanent = name in PERMANENT
            now = self.clock()
            with self._lock:
                self.pending = None
                self._failed[want] = (sig, None if permanent else now + RETRY_SECONDS)
                self.last_error = {"model": want, "error": f"{name}: {str(exc)[:240]}", "at": now,
                                   "retry_after": None if permanent else now + RETRY_SECONDS}
                keep = self.current
            self.log(f"rerank: {want} 调用失败（{name}: {str(exc)[:160]}），继续用 {keep}" +
                     ("；改对名字后生效" if permanent else f"；{RETRY_SECONDS // 60} 分钟后再试"))
            return
        with self._lock:
            now_want, now_source = self._desired()
            if now_want != want:                        # 试调用期间文件又改了：这一次作废，交给下一次检查
                self.pending = None
                return
            old = self.current
            self.previous, self.current, self.source, self.since = old, want, now_source, self.clock()
            self.pending, self.last_error = None, None
            self._failed.pop(want, None)
            self._save_state()
        self.log(f"rerank: 换用 {want}（原 {old}，{SOURCES.get(now_source, now_source)}）")
        for fn in list(self._listeners["switch"]):
            try:
                fn(old, want)
            except Exception as exc:
                self.log(f"rerank: 换用后的处理没有做完（{type(exc).__name__}: {str(exc)[:160]}）")
        self.check(force=True)                          # 换用之后 try 的比较对象变了

    # ---------- 只比较 ----------
    def _may_compare(self):
        """该不该开始比较 try 写的模型；同一对模型比较过就不再比较（失败的按 retry_after 再试）。"""
        cand = self.file.get("try")
        if not self._ready or not cand or cand == self.current or self.pending or self._trying:
            return None
        key = f"{self.current}->{cand}"
        t = self.trial or {}
        if t.get("key") == key and t.get("state") != "running":
            if t.get("state") != "failed" or t.get("retry_after") is None or self.clock() < t["retry_after"]:
                return None
        self._trying = key
        self.trial = {"key": key, "from": self.current, "to": cand, "state": "running", "started": self.clock()}
        return (self.current, cand, key)

    def _compare(self, current, cand, key):
        result, state = {}, "done"
        try:
            self.probe(cand)
            listeners = list(self._listeners["try"])
            if listeners:
                result = listeners[0](current, cand) or {}
                state = result.pop("state", "done")
            else:
                result = {"summary": f"{cand} 可以调用；阅读清单没有启动，没有做分数与清单的比较。"}
        except Exception as exc:
            name = type(exc).__name__
            state = "failed"
            result = {"error": f"{name}: {str(exc)[:240]}", "retry_after": None if name in PERMANENT else self.clock() + RETRY_SECONDS}
        with self._lock:
            self.trial = {"key": key, "from": current, "to": cand, "state": state, "started": (self.trial or {}).get("started"),
                          "finished": self.clock(), **result}
            self._trying = None
            self._save_state()
        self.log(f"rerank: 比较 {current} → {cand} " + ({"done": "完成", "partial": "部分完成"}.get(state, "没有做成")) +
                 (f"：{result.get('summary')}" if result.get("summary") else (f"（{result.get('error')}）" if result.get("error") else "")))

    # ---------- 线程与状态文件 ----------
    def _spawn(self, fn, *args):
        if self.background:
            threading.Thread(target=fn, args=args, daemon=True).start()
        else:
            fn(*args)

    def _load_state(self):
        if not self.state_path:
            return {}
        try:
            with open(self.state_path, encoding="utf-8") as fh:
                data = json.load(fh)
            return data if isinstance(data, dict) else {}
        except (OSError, ValueError):
            return {}

    def _save_state(self):
        if not self.state_path:
            return
        data = {"model": self.current, "source": self.source, "since": self.since, "previous": self.previous, "trial": self.trial}
        try:
            os.makedirs(os.path.dirname(self.state_path), exist_ok=True)
            tmp = self.state_path + ".tmp"
            with open(tmp, "w", encoding="utf-8") as fh:
                json.dump(data, fh, ensure_ascii=False)
            os.replace(tmp, self.state_path)
        except OSError as exc:
            self.log(f"rerank: 状态文件写不了（{exc}）")


def summary(st, thresholds=None):
    """status.rerank 的一句话说明，供 agent 转述。thresholds：阅读清单当前模型的门槛记录。"""
    parts = [f"在用 {st['model']}（{SOURCES.get(st['source'], st['source'])}" + (f"，{clock_text(st['since'])} 起" if st.get("since") else "") +
             (f"；原 {st['previous']}" if st.get("previous") else "") + "）。"]
    f = st.get("file") or {}
    if f.get("error"):
        parts.append(f"库内 models.yaml 读不了（{f['error'][:120]}），保持现状。")
    if st.get("pending"):
        parts.append(f"正在试调用 {st['pending']['model']}，成功后换用。")
    err = st.get("last_error")
    if err and err.get("model") != st["model"]:
        parts.append(f"{err['model']} 调用失败（{err['error'][:120]}），" + ("改对名字后生效。" if not err.get("retry_after") else f"{clock_text(err['retry_after'])} 再试。"))
    if thresholds:
        if thresholds.get("basis") == "reference":
            parts.append("阅读清单的门槛按这个模型调定，用原值。")
        elif thresholds.get("calibrated"):
            v, r = thresholds["values"], thresholds["reference_values"]
            parts.append(f"阅读清单的门槛已按 {thresholds['reference']} 的过线比例换算：主门槛 {r['tau']:.2f}→{v['tau']:.3f}（样本 {thresholds['sample']} 对）。")
        elif thresholds.get("reason"):
            parts.append(f"阅读清单的门槛暂用 {thresholds.get('reference')} 的原值（{thresholds['reason']}）。")
    t = st.get("trial")
    if t and (t.get("state") == "running" or st["model"] in (t.get("from"), t.get("to"))):      # 与在用模型无关的旧比较只留在 status.rerank.trial
        head = f"比较 {t['from']} → {t['to']}："
        if t.get("state") == "running":
            parts.append(head + "进行中。")
        elif t.get("summary"):
            parts.append(head + t["summary"])
        elif t.get("error"):
            parts.append(head + f"没有做成（{t['error'][:120]}）。")
    return "".join(parts)
