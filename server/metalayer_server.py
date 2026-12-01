#!/usr/bin/env python3
"""MetaLayer Server 主进程：索引 + 检索 + Miyo 兼容 API + MCP + 文件监听 + 图层调度 + Dashboard。

  python metalayer_server.py                  # 读同目录 config.yaml
  python metalayer_server.py --config x.yaml  # 指定配置
  python metalayer_server.py --reindex        # 启动时全量重建索引
"""
import os, sys, time, json, argparse, threading, subprocess, logging, signal, hashlib
from pathlib import Path
from logging.handlers import RotatingFileHandler
import yaml
from ipaddress import ip_address

HERE = os.path.dirname(os.path.abspath(__file__)); sys.path.insert(0, HERE)
SCRIPTS = os.path.join(os.path.dirname(HERE), "scripts")
sys.path.insert(0, SCRIPTS)
from structure_snapshot import load_paths
import structure_api
from httpd import Router, serve
from dashboard_http import DashboardResponder
from axis_service import AxisService
from company_reading import ReadingService
from storage import make_store
from indexer import Indexer
from retrieval import Retriever
from rerank_models import RerankModels, summary as rerank_summary
import miyo_api, mcp_http
from watcher import Watcher
from version import runtime_identity, index_revision


class StructureRetry:
    """Back off failed scheduled builds without delaying search/index updates."""
    def __init__(self):
        self.failures = 0
        self.retry_after = 0

    def ready(self, now):
        return now >= self.retry_after

    def failed(self, now):
        self.failures += 1
        self.retry_after = now + min(3600, 300 * 2 ** min(self.failures - 1, 4))

    def succeeded(self):
        self.failures = 0
        self.retry_after = 0


GRAPH_SKIP_DIRS = {".git", ".tmp", ".trash", ".obsidian", "node_modules", "MetaLayer", "Metalayer", "__pycache__"}   # 与 scan.py 相同
GRAPH_CONFIG_FILES = ("MetaLayer/config/companies.yaml", "MetaLayer/config/company_aspects.yaml")   # 库内的公司配置：改了也算范围内有改动


def graph_scope_fingerprint(cfg):
    """结构层范围内全部 Markdown 的路径、修改时间与大小的摘要。夜间用它判断距上次重建有没有改动：
    结构层范围比检索索引宽，只在结构层范围内的改动不会进入 changed_since_rebuild。"""
    from excludes import Matcher
    vault = os.path.expanduser(cfg["vault_path"])
    g, idx = cfg.get("graph") or {}, cfg.get("index") or {}
    inc = g.get("include") or idx.get("include") or ["**/*.md"]
    exc = g.get("exclude") if g.get("exclude") is not None else (idx.get("exclude") or [])
    match, digest, count = Matcher(inc, exc), hashlib.sha256(), 0
    for root, dirs, files in os.walk(vault):
        dirs[:] = sorted(d for d in dirs if d not in GRAPH_SKIP_DIRS)
        rel_root = os.path.relpath(root, vault).replace(os.sep, "/")
        rel_root = "" if rel_root == "." else rel_root + "/"
        for name in sorted(files):
            rel = rel_root + name
            if not name.endswith(".md") or not match.allowed(rel):
                continue
            try:
                st = os.stat(os.path.join(root, name))
            except OSError:
                continue
            digest.update(f"{rel}\0{st.st_mtime_ns}\0{st.st_size}\n".encode("utf-8"))
            count += 1
    for rel in GRAPH_CONFIG_FILES:
        try:
            st = os.stat(os.path.join(vault, rel))
        except OSError:
            continue
        digest.update(f"{rel}\0{st.st_mtime_ns}\0{st.st_size}\n".encode("utf-8"))
    return f"{count}:{digest.hexdigest()}"


def parse_api_calls(stdout):
    """结构构建输出的最后一行 {"api_calls": ...}；没有时返回 None。"""
    for line in reversed((stdout or "").splitlines()):
        if line.startswith('{"api_calls"'):
            try:
                return json.loads(line)["api_calls"]
            except (ValueError, KeyError):
                return None
    return None


def describe_api_calls(api):
    """server.log 里的一行：本次重建各步调用了几次模型、沿用或复用了多少。"""
    link, sem, pairs, typing, windows = (api.get(k) or {} for k in ("link_labels", "semantic_labels", "pair_summaries", "company_typing", "company_passages"))
    stopped = {"budget": "用量到上限", "time": "时间到上限", "errors": "连续失败"}.get(windows.get("stopped"))
    return (f"graph: 模型请求 {api.get('requests', 0)} 次，新 tokens {api.get('tokens', 0)}；"
            f"链接簇命名 调用 {link.get('model', 0)}、沿用 {link.get('reused', 0)}、缓存 {link.get('cache', 0)}（到期重写 {link.get('refreshed', 0)}）；"
            f"语义簇命名 调用 {sem.get('model', 0)}、沿用 {sem.get('reused', 0)}、缓存 {sem.get('cache', 0)}（到期重写 {sem.get('refreshed', 0)}）；"
            f"簇对概括 调用 {pairs.get('called', 0)}、复用 {pairs.get('cached', 0)}、冷却 {pairs.get('cooling', 0)}、失败 {pairs.get('failed', 0)}；"
            f"公司类型判断 调用 {typing.get('model', 0)}、已有 {typing.get('cache', 0)}、失败 {typing.get('failed', 0)}；"
            f"公司提及句取向量 请求 {windows.get('requests', 0)} 次、tokens {windows.get('tokens', 0)}、新取 {windows.get('embedded', 0)} 对、"
            f"缓存 {windows.get('cached', 0)} 对、待取 {windows.get('pending', 0)} 对" + (f"（{stopped}，余下的留到下一次）" if stopped else ""))


def load_env(path):
    p = os.path.expanduser(path)
    if os.path.exists(p):
        for line in open(p):
            line = line.strip()
            if line and not line.startswith("#") and "=" in line:
                k, v = line.split("=", 1); os.environ.setdefault(k.strip(), v.strip())


def main():
    ap = argparse.ArgumentParser(); ap.add_argument("--config", default=os.path.join(HERE, "config.yaml"))
    ap.add_argument("--reindex", action="store_true"); ap.add_argument("--no-reindex", action="store_true", help="启动时不做补齐扫描（测试用）")
    a = ap.parse_args()
    cfg = yaml.safe_load(open(a.config, encoding="utf-8"))
    if cfg.get("env_file"):
        load_env(cfg["env_file"])
    token = os.environ.get("METALAYER_TOKEN") or cfg.get("auth_token")
    host = cfg["host"]
    if not token and host != "localhost":
        try:
            loopback = ip_address(host).is_loopback
        except ValueError:
            loopback = False
        if not loopback:
            raise SystemExit("Set METALAYER_TOKEN before binding to a non-loopback host.")
    data_dir = os.path.expanduser(cfg["data_dir"]); os.makedirs(data_dir, exist_ok=True)

    log = logging.getLogger("metalayer"); log.setLevel(logging.INFO)
    h = RotatingFileHandler(os.path.join(data_dir, "server.log"), maxBytes=5_000_000, backupCount=3)
    h.setFormatter(logging.Formatter("%(asctime)s %(message)s")); log.addHandler(h)
    log.addHandler(logging.StreamHandler(sys.stdout))
    L = log.info

    store = make_store(cfg)
    ix = Indexer(cfg, store, log=L)
    models = RerankModels(cfg, lambda: ix.vo, data_dir=data_dir, log=L)          # 在用的重排模型：库内 MetaLayer/config/models.yaml 改一行即可换
    rt = Retriever(cfg, store, ix, log=L, models=models)
    runtime = runtime_identity(cfg)
    state = {"indexing": None, "graph_last_build": None, "graph_building": False,
             "graph_last_nightly": None, "started": time.time(), "graph_scope_fp": None, "graph_last_api": None,
             "graph_nightly_skipped": None}
    graph_lock = threading.Lock()
    graph_retry = StructureRetry()
    cache_root = Path(HERE).parent / ".cache"

    def status_fn():
        s = store.stats(); s.update(indexing=state["indexing"], graph_last_build=state["graph_last_build"],
                                    graph_building=state["graph_building"], tokens_session=ix.tokens_total,
                                    watch_pending=len(watcher.pending) if watcher else None,
                                    changed_since_rebuild=watcher.changed_since_rebuild if watcher else None,
                                    uptime_s=int(time.time() - state["started"]))
        s.update(graph_build_failures=graph_retry.failures, graph_retry_after=graph_retry.retry_after,
                 graph_last_api=state["graph_last_api"], graph_nightly_skipped=state["graph_nightly_skipped"])
        rr_cfg = {**((runtime.get("search_config") or {}).get("rerank") or {}), "model": models.model()}      # 运行身份里写实际在用的模型
        s.update(runtime={**runtime, "search_config": {**(runtime.get("search_config") or {}), "rerank": rr_cfg}}, index_revision=index_revision(store))
        try:
            s["notes_without_doc_date"] = store.cx.execute("SELECT COUNT(*) FROM notes WHERE doc_date IS NULL").fetchone()[0]
        except Exception:
            s["notes_without_doc_date"] = None
        try:
            s["structure"] = structure_api.status(cache_root)
        except Exception as exc:
            s["structure"] = {"status": "unavailable", "error": str(exc)}
        try:
            s["query_cache"] = ix.qvec.stats()
        except Exception as exc:
            s["query_cache"] = {"error": str(exc)[:120]}
        try:
            s["reading"] = reading.status() if reading is not None else {"enabled": False}
        except Exception as exc:
            s["reading"] = {"enabled": False, "error": str(exc)[:120]}
        try:
            rr = models.status()
            rr["thresholds"] = reading.thresholds_status(rr["model"]) if reading is not None and reading.enabled else None
            rr["summary"] = rerank_summary(rr, rr["thresholds"])
            s["rerank"] = rr
        except Exception as exc:
            s["rerank"] = {"error": f"{type(exc).__name__}: {str(exc)[:120]}"}
        return s

    def reindex_fn(full=False):
        if state["indexing"]: return
        def run():
            state["indexing"] = {"phase": "scan", "started": time.time()}
            try:
                n = ix.full_index(); gone = ix.remove_missing(); store.compact()
                state["indexing"] = {"phase": "doc_date", "started": time.time()}
                filled = ix.backfill_doc_dates()          # 只补旧记录的材料日期两列，不动向量
                state["indexing"] = None; L(f"index: 完成 {n} 篇，移除 {gone} 篇，补材料日期 {filled} 篇")
            except Exception as e:
                state["indexing"] = None; L(f"index failed: {e}")
        threading.Thread(target=run, daemon=True).start()

    def graph_build(full=False, nightly_day=None):
        if not graph_retry.ready(time.time()): return False
        if not graph_lock.acquire(blocking=False): return False
        state["graph_building"] = True
        changes_at_start = watcher.changed_since_rebuild if watcher else 0
        def run():
            try:
                try:
                    scope_fp = graph_scope_fingerprint(cfg)       # 构建开始前的范围指纹；构建期间的改动留给下一次
                except Exception as exc:
                    scope_fp = None; L(f"graph: 范围指纹失败（{exc}），夜间将照常重建")
                r = subprocess.run([sys.executable, os.path.join(SCRIPTS, "ml.py"), "build", *(["--full"] if full else [])],
                                   capture_output=True, text=True, cwd=SCRIPTS, timeout=3600,
                                   env={**os.environ, "METALAYER_VAULT": os.path.expanduser(cfg["vault_path"]), "METALAYER_CONFIG": os.path.abspath(a.config)})
                if r.returncode:
                    graph_retry.failed(time.time())
                    L(f"graph build failed: {r.stderr[-800:]}")
                    return
                snapshot = load_paths(cache_root)
                state["graph_last_build"] = snapshot["graph"].stat().st_mtime
                state["graph_scope_fp"] = scope_fp
                api = parse_api_calls(r.stdout)
                if api is not None:
                    state["graph_last_api"] = {"at": time.time(), **api}
                    L(describe_api_calls(api))
                if nightly_day:
                    state["graph_last_nightly"] = nightly_day
                if watcher:
                    watcher.changed_since_rebuild = max(0, watcher.changed_since_rebuild - changes_at_start)
                graph_retry.succeeded()
                L("graph: 新结构快照已发布")
            except Exception as exc:
                graph_retry.failed(time.time())
                L(f"graph build failed: {exc}")
            finally:
                state["graph_building"] = False
                graph_lock.release()
        threading.Thread(target=run, daemon=True).start()
        return True

    watcher = None
    axis = AxisService(cache_root, ix, L)
    try:
        reading = ReadingService(cfg, store, rt, ix, data_dir, axis=axis, log=L, models=models)
    except Exception as exc:                                  # 阅读清单是增强项：起不来时其余功能照常
        reading = None; L(f"reading: 没有启动（{type(exc).__name__}: {str(exc)[:120]}），company 的 aspect / question 退回主页链接与建议问句")
    models.start()
    L(f"rerank: 在用 {models.model()}（{models.status()['source_text']}）")
    ctx = {"cfg": cfg, "store": store, "indexer": ix, "retriever": rt, "status_fn": status_fn, "reindex_fn": reindex_fn,
           "axis": axis, "reading": reading, "log": L}
    router = Router(); router.log = L; router.token = token
    miyo_api.register(router, ctx, L); mcp_http.register(router, ctx, L)
    router.add("GET", "/health", lambda req: {"status": "ok", "metalayer": status_fn()})
    dash_responder = DashboardResponder()
    def dashboard(req, **kwargs):
        try:
            dash = load_paths(cache_root)["dashboard"]
            return dash_responder.respond(dash, req["headers"]) if dash else (404, {"detail": "no dashboard"})
        except Exception as exc:
            return (503, {"detail": "structure snapshot unavailable", "error": str(exc)})
    router.add("GET", "/(dashboard|)", dashboard)

    srv = serve(router, cfg["host"], int(cfg["port"]))
    L(f"listening on http://{cfg['host']}:{cfg['port']}  (mcp: /mcp, miyo: /v0, dashboard: /)  token={'on' if router.token else 'off'}")

    watcher = Watcher(cfg, ix, store, log=L)
    L("watch: 正在启动 FSEvents 监听（若此后无任何日志且 /health 无响应，是 Full Disk Access 未授权）")
    threading.Thread(target=watcher.start, daemon=True).start()   # FSEvents 在 TCC 未授权时会卡住，放独立线程
    try:
        fixed = store.verify(log=L)
        if fixed: L(f"startup verify: 清理 {fixed} 篇不一致记录")
    except Exception as e:
        L(f"startup verify skipped: {e}")
    try:
        n_mig = ix.migrate_segments()
        if n_mig: L(f"migrate: 清理 {n_mig} 篇超长笔记记录（旧版只存了最后一段的向量），补齐扫描将重做")
    except Exception as e:
        L(f"migrate skipped: {e}")
    if a.no_reindex: pass
    elif a.reindex or store.stats()["notes"] == 0: reindex_fn(full=True)
    else: reindex_fn(full=False)       # 启动时补齐离线期间的改动（按内容哈希跳过未变的）
    try:
        snapshot = load_paths(cache_root)
        if snapshot["graph"].is_file():
            state["graph_last_build"] = snapshot["graph"].stat().st_mtime
        else:
            graph_build(full=True)
    except Exception as exc:
        L(f"graph startup snapshot invalid; existing files retained: {exc}")

    g = cfg.get("graph", {}); min_changed = g.get("rebuild_min_changed", 50); min_hours = g.get("rebuild_min_hours", 6); audit_hour = g.get("audit_hour", 3)
    def scheduler():
        last_catchup = time.time()
        while True:
            time.sleep(60)
            try:
                models.check()                         # 库内 models.yaml 有没有改
                now = time.time(); hrs = (now - (state["graph_last_build"] or 0)) / 3600
                if now - last_catchup >= 6 * 3600 and not state["indexing"]:
                    last_catchup = now; L("index: 定时补齐扫描"); reindex_fn(full=False)
                if watcher.changed_since_rebuild >= min_changed or (watcher.changed_since_rebuild > 0 and hrs >= min_hours):
                    L(f"graph: 触发重建（改动 {watcher.changed_since_rebuild} 篇，距上次 {hrs:.1f}h）"); graph_build()
                day = time.strftime("%Y-%m-%d")
                if time.localtime().tm_hour == audit_hour and state["graph_last_nightly"] != day and not state["graph_building"]:
                    unchanged = False
                    if watcher.changed_since_rebuild == 0 and state["graph_scope_fp"]:
                        try:
                            unchanged = graph_scope_fingerprint(cfg) == state["graph_scope_fp"]
                        except Exception as exc:
                            L(f"graph: 夜间范围检查失败（{exc}），照常重建")
                    if unchanged:
                        state["graph_last_nightly"] = state["graph_nightly_skipped"] = day
                        L("graph: 夜间检查距上次重建没有改动，跳过重建")
                    else:
                        L("graph: 夜间重建 + 审计")
                        graph_build(nightly_day=day)
                if store.dirty: store.flush()
            except Exception as e:
                L(f"scheduler error: {e}")
    threading.Thread(target=scheduler, daemon=True).start()

    def stop(*_):
        L("shutting down"); watcher.shutdown(); store.flush(); srv.shutdown(); sys.exit(0)
    signal.signal(signal.SIGTERM, stop); signal.signal(signal.SIGINT, stop)
    while True: time.sleep(3600)


if __name__ == "__main__":
    main()
