"""Build or enrich structural snapshots, then publish a single immutable generation.

`--from-current --stage-only` prepares hierarchy on the current graph without
scanning notes or changing root communities. `--publish-stage PATH` commits an
already reviewed stage only if its source generation is still current.
"""
import argparse
import contextlib
import fcntl
import json
import os
import math
from pathlib import Path
import re
import shutil
import sqlite3
import stat
import subprocess
import sys
import time
import uuid

from hierarchy import ensure_hierarchy
from cluster_labels import ensure_labels
from structure_snapshot import FILES, load_paths, sha256, validate_generation_files, structure_code_identity

ROOT = Path(__file__).resolve().parent.parent
GENERATION_MARKER = ".generation-owner.json"
PUBLISHER_ID = "metalayer-structure-publisher-v1"
MIN_RETAIN_SECONDS = 24 * 3600


def preflight_space(path, generation_bytes):
    required = 2 * int(generation_bytes) + 1024 ** 3
    available = shutil.disk_usage(path).free
    if available < required:
        raise RuntimeError(f"Insufficient space for structural generation: {available} bytes free, {required} required")
    return {"available_bytes": available, "required_bytes": required}


def _owned_generation(directory):
    """Only exact, marked, immutable directories created by this publisher qualify."""
    if directory.is_symlink() or not directory.is_dir() or not re.fullmatch(r"\d{8}T\d{6}-[a-f0-9]{12}", directory.name):
        return None
    entries = list(directory.iterdir())
    if {entry.name for entry in entries} != set(FILES) | {GENERATION_MARKER}:
        return None
    if any(entry.is_symlink() or not entry.is_file() for entry in entries):
        return None
    try:
        marker = json.loads((directory / GENERATION_MARKER).read_text(encoding="utf-8"))
        if (marker.get("publisher") != PUBLISHER_ID or marker.get("schema") != 1 or
                marker.get("generation") != directory.name or set(marker.get("hashes", {})) != set(FILES)):
            return None
        created = marker.get("created_at")
        if isinstance(created, bool) or not isinstance(created, (int, float)) or not math.isfinite(created):
            return None
        producer = marker.get("producer", {})
        if not re.fullmatch(r"[a-f0-9]{64}", str(producer.get("structure_code_fingerprint", ""))):
            return None
        return marker
    except (OSError, ValueError, TypeError):
        return None


def _delete_owned_generation(directory, marker):
    """Delete only the exact owned files; never recursively traverse a directory."""
    if _owned_generation(directory) != marker:
        raise ValueError("Generation ownership changed before retention cleanup")
    import hashlib
    flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
    parent_fd = os.open(directory.parent, flags)
    child_fd = None
    try:
        child_fd = os.open(directory.name, flags, dir_fd=parent_fd)
        for name in FILES:
            digest = hashlib.sha256()
            fd = os.open(name, os.O_RDONLY | os.O_NOFOLLOW, dir_fd=child_fd)
            with os.fdopen(fd, "rb") as handle:
                if not stat.S_ISREG(os.fstat(handle.fileno()).st_mode):
                    raise ValueError("Retention requires ordinary generation files")
                for block in iter(lambda: handle.read(1024 * 1024), b""):
                    digest.update(block)
            if digest.hexdigest() != marker["hashes"][name]:
                raise ValueError("Generation content changed; retention cleanup refused")
        if os.stat(directory.name, dir_fd=parent_fd, follow_symlinks=False).st_ino != os.fstat(child_fd).st_ino:
            raise ValueError("Generation directory changed during retention cleanup")
        for name in (*FILES, GENERATION_MARKER):
            os.unlink(name, dir_fd=child_fd)
        os.rmdir(directory.name, dir_fd=parent_fd)
    finally:
        if child_fd is not None:
            os.close(child_fd)
        os.close(parent_fd)


def prune_generations(cache, now=None):
    """Caller holds build_lock; retain current, previous, newest three and 24h.

    Only marked publisher-owned generations are eligible. Flat files, backups,
    foreign directories, extra files, symlinks and modified content are retained.
    """
    cache = Path(cache)
    base = cache / "structures"
    result = {"removed": [], "warnings": []}
    if cache.is_symlink() or base.is_symlink() or not base.is_dir():
        return result
    try:
        pointer = json.loads((cache / "structure-current.json").read_text(encoding="utf-8"))
        # Verify the current generation before even considering old files.
        current = load_paths(cache)
        if current["generation"] != pointer.get("generation"):
            raise RuntimeError("Current generation changed during retention check")
        owned = [(directory, marker) for directory in base.iterdir()
                 if (marker := _owned_generation(directory)) is not None]
        newest = sorted(owned, key=lambda item: (item[1]["created_at"], item[0].name), reverse=True)[:3]
        protected = {pointer.get("generation"), pointer.get("previous_generation")} | {item[0].name for item in newest}
        cutoff = (time.time() if now is None else now) - MIN_RETAIN_SECONDS
        for directory, marker in owned:
            if directory.name in protected or marker["created_at"] >= cutoff:
                continue
            try:
                fresh = json.loads((cache / "structure-current.json").read_text(encoding="utf-8"))
                if fresh != pointer:
                    raise RuntimeError("Current pointer changed; retention cleanup stopped")
                _delete_owned_generation(directory, marker)
                result["removed"].append(directory.name)
            except Exception as exc:
                result["warnings"].append(f"{directory.name}: {exc}")
    except Exception as exc:
        result["warnings"].append(str(exc))
    return result


def _json(path, value):
    Path(path).write_text(json.dumps(value, ensure_ascii=False, separators=(",", ":")), encoding="utf-8")


def vault_path():
    selected = os.environ.get("METALAYER_VAULT")
    if not selected or not Path(selected).expanduser().is_dir():
        raise RuntimeError("Set METALAYER_VAULT to the directory you want to index")
    return Path(selected).expanduser().resolve()


def new_stage(cache):
    # A sibling of the published generation allows an atomic pointer update.
    stage = cache / "staging" / ("metalayer-structure-" + uuid.uuid4().hex)
    stage.mkdir(parents=True, mode=0o700, exist_ok=False)
    _json(stage / ".owner.json", {"publisher": PUBLISHER_ID, "name": stage.name})
    return stage


def _check_stage(stage, cache):
    stage = Path(stage).expanduser()
    parent = cache / "staging"
    if stage.is_symlink() or parent.is_symlink():
        raise ValueError("Symbolic staging paths are not supported")
    stage = stage.resolve()
    if stage.parent != parent.resolve() or not re.fullmatch(r"metalayer-structure-[a-f0-9]{32}", stage.name):
        raise ValueError("Stage is not a candidate in this cache")
    marker = stage / ".owner.json"
    if marker.is_symlink() or not marker.is_file() or json.loads(marker.read_text()) != {"publisher": PUBLISHER_ID, "name": stage.name}:
        raise ValueError("Unknown staging directory")
    return stage


def _source_identity(cache):
    paths = load_paths(cache)
    pointer = cache / "structure-current.json"
    return {"pointer_sha256": sha256(pointer) if pointer.exists() else None,
            "graph_sha256": sha256(paths["graph"]) if paths["graph"].is_file() else None,
            "index_sha256": sha256(paths["index"]) if paths["index"].is_file() else None,
            "index_wal_sha256": sha256(paths["index"].with_name("index.sqlite-wal"))
                if paths["index"].with_name("index.sqlite-wal").is_file() else None,
            "audit_sha256": sha256(paths["audit"]) if paths["audit"] is not None else None,
            "generation": paths["generation"], "revision": paths["revision"]}


def _database_stamp(path):
    result = []
    for p in (path, path.with_name(path.name + "-wal")):
        result.append((p.stat().st_size, p.stat().st_mtime_ns, p.stat().st_ino) if p.exists() else None)
    return result


def backup_database(source, destination):
    """SQLite's backup API includes committed WAL pages without modifying source."""
    before = _database_stamp(source)
    src = sqlite3.connect(source.as_uri() + "?mode=ro", uri=True)
    dst = sqlite3.connect(destination)
    try:
        src.backup(dst)
        if dst.execute("PRAGMA quick_check").fetchone() != ("ok",):
            raise RuntimeError("Copied structure index failed SQLite quick_check")
        dst.execute("PRAGMA journal_mode=DELETE")
    finally:
        dst.close()
        src.close()
    if before != _database_stamp(source):
        raise RuntimeError("Source structure index changed during snapshot copy; retry after the active build completes")


def load_label_environment(env_file=None):
    """Load only the naming credential; never print or copy the environment file."""
    if os.environ.get("OPENROUTER_API_KEY", "").strip():
        return
    if env_file is None:
        config_path = os.environ.get("METALAYER_CONFIG")
        if config_path:
            import yaml
            config = yaml.safe_load(Path(config_path).expanduser().read_text(encoding="utf-8")) or {}
            env_file = config.get("env_file", "~/.config/metalayer-oss/env")
        else:
            env_file = "~/.config/metalayer-oss/env"
        path = Path(env_file).expanduser()
        if not path.is_file():
            return  # A complete label cache does not require a credential.
    else:
        path = Path(env_file).expanduser()
    for line in path.read_text(encoding="utf-8").splitlines():
        key, separator, value = line.strip().partition("=")
        if separator and key.strip() == "OPENROUTER_API_KEY" and value.strip():
            os.environ["OPENROUTER_API_KEY"] = value.strip()
            return


def semantic_enabled():
    """语义层开关：环境变量 METALAYER_SEMANTIC=0 或运行配置 semantic.enabled=false 关闭；默认开。"""
    if os.environ.get("METALAYER_SEMANTIC", "").strip().lower() in ("0", "false", "off", "no"):
        return False
    config_path = os.environ.get("METALAYER_CONFIG")
    if config_path:
        try:
            import yaml
            cfg = yaml.safe_load(Path(config_path).expanduser().read_text(encoding="utf-8")) or {}
            return bool((cfg.get("semantic") or {}).get("enabled", True))
        except Exception:
            return True
    return True


def _runtime_config():
    path = os.environ.get("METALAYER_CONFIG")
    if not path or not Path(path).is_file():
        return {}
    try:
        import yaml
        return yaml.safe_load(Path(path).read_text(encoding="utf-8")) or {}
    except Exception:
        return {}


def pair_summaries_enabled():
    """簇对概括开关：环境变量 METALAYER_PAIR_SUMMARIES=0 或运行配置 pair_summaries.enabled=false 关闭；默认开。"""
    if os.environ.get("METALAYER_PAIR_SUMMARIES", "1") == "0":
        return False
    return bool((_runtime_config().get("pair_summaries") or {}).get("enabled", True))


def pair_summaries_limit():
    try:
        return max(1, min(400, int((_runtime_config().get("pair_summaries") or {}).get("pairs", 150))))
    except (TypeError, ValueError):
        return 150


def company_enabled():
    """公司层开关：环境变量 METALAYER_COMPANY=0 或运行配置 company.enabled=false 关闭；默认开。"""
    if os.environ.get("METALAYER_COMPANY", "").strip().lower() in ("0", "false", "off", "no"):
        return False
    return bool((_runtime_config().get("company") or {}).get("enabled", True))


def discard_company_layer(stage):
    """公司层没有跑完时撤掉半成品：图里的 companies 与结构库里的 company_notes 要么都在、要么都不在。"""
    path = stage / "graph.json"
    graph = json.loads(path.read_text(encoding="utf-8"))
    if graph.pop("companies", None) is not None:
        _json(path, graph)
    index = sqlite3.connect(stage / "index.sqlite")
    try:
        index.execute("DROP TABLE IF EXISTS company_notes")
        index.commit()
    finally:
        index.close()


def company_step(stage, cache, env):
    """公司层（名册、三层材料范围、按月统计）。用得到语义维度与簇名，所以放在命名与簇对概括之后。
    脚本失败或超时都撤掉半成品，返回 False；结构构建照常发布。"""
    if not company_enabled():
        discard_company_layer(stage)
        return False
    config_path = os.environ.get("METALAYER_CONFIG")
    try:
        subprocess.run([sys.executable, "-B", str(ROOT / "scripts" / "company_layer.py"), "--stage", str(stage), "--cache-root", str(cache),
                        "--vault", str(vault_path()), *(["--config", config_path] if config_path else [])],
                       cwd=ROOT, env=env, check=True, timeout=1800)
        return True
    except (subprocess.CalledProcessError, subprocess.TimeoutExpired) as error:
        print(json.dumps({"company": {"status": "skipped", "reason": type(error).__name__,
                                      "exit_code": getattr(error, "returncode", None)}}, ensure_ascii=False), flush=True)
        discard_company_layer(stage)
        return False


def api_summary(link_stats, graph):
    """本次构建的模型调用汇总：链接簇命名、语义簇命名、簇对概括、公司类型判断各自的来源计数、HTTP 请求数与新响应 tokens。
    公司页提及句的取向量用量单列在 company_passages，不计入模型请求的合计。"""
    sem = dict((graph.get("semantic") or {}).get("labeling_stats") or {})
    ps = graph.get("pair_summaries") or {}
    pairs = {k: ps.get(k, 0) for k in ("requested", "summarized", "cached", "called", "cooling", "failed", "requests")}
    pairs["tokens"] = int((ps.get("usage") or {}).get("total_tokens", 0) or 0)
    link = dict(link_stats or {})
    company = (graph.get("companies") or {}).get("stats") or {}
    typing = dict(company.get("typing") or {})
    windows = company.get("passage") or {}
    passages = {k: windows.get(k, 0) for k in ("pairs", "scored", "cached", "embedded", "pending", "requests", "tokens", "failed")}
    if windows.get("stopped"):
        passages["stopped"] = windows["stopped"]
    parts = (link, sem, pairs, typing)
    return {"link_labels": link, "semantic_labels": sem, "pair_summaries": pairs, "company_typing": typing, "company_passages": passages,
            "requests": sum(int(p.get("requests", 0) or 0) for p in parts),
            "tokens": sum(int(p.get("tokens", 0) or 0) for p in parts)}


def prepare(cache, stage, from_current=False, full=False, semantic=True):
    cache, stage = Path(cache).resolve(), Path(stage).resolve()
    source = load_paths(cache)
    identity = _source_identity(cache)
    producer = structure_code_identity(ROOT)
    estimated_bytes = sum(path.stat().st_size for key in ("graph", "index", "audit", "dashboard")
                          if (path := source.get(key)) is not None and path.is_file())
    preflight_space(stage, estimated_bytes)
    preflight_space(cache, estimated_bytes)
    if source["index"].is_file():
        backup_database(source["index"], stage / "index.sqlite")
    elif from_current:
        raise RuntimeError("Hierarchy migration requires the current complete structural index")
    env = {**os.environ, "METALAYER_STRUCTURE_CACHE": str(stage),
           "METALAYER_STRUCTURE_DATA": str(stage)}
    if source["graph"].is_file():
        env["METALAYER_PREVIOUS_GRAPH"] = str(source["graph"])   # 链接簇以上一代的划分为起点（analyze.py / link_warm）

    def run(script, *args):
        subprocess.run([sys.executable, "-B", str(ROOT / "scripts" / script), *args],
                       cwd=ROOT, env=env, check=True)

    if from_current:
        if not source["graph"].is_file() or source["audit"] is None:
            raise RuntimeError("Hierarchy migration requires the current graph and audit")
        graph = json.loads(source["graph"].read_text(encoding="utf-8"))
        _json(stage / "graph.json", ensure_hierarchy(graph, previous=graph))
        shutil.copyfile(source["audit"], stage / "audit.json")
    else:
        run("scan.py", *(["--full"] if full else []))
        run("normalize.py")
        run("analyze.py")
        run("audit.py")
    if semantic and semantic_enabled():
        # 语义层：向量近邻 → 语义簇 → 地图 → 对照；写回 stage 的 graph.json["semantic"] 并给 audit.json 补栏目。
        # 开发用环境变量：METALAYER_SEMANTIC_KNN（近邻 JSONL）、METALAYER_SEMANTIC_RELAYOUT、METALAYER_SEMANTIC_NO_LABELS。
        extra = []
        if os.environ.get("METALAYER_SEMANTIC_KNN"):
            extra += ["--knn-jsonl", os.environ["METALAYER_SEMANTIC_KNN"]]
        if os.environ.get("METALAYER_SEMANTIC_RELAYOUT"):
            extra.append("--relayout")
        if os.environ.get("METALAYER_SEMANTIC_NO_LABELS"):
            extra.append("--no-labels")
        config_path = os.environ.get("METALAYER_CONFIG")
        run("semantic_layer.py", "--stage", str(stage), "--cache-root", str(cache), *(["--config", config_path] if config_path else []), *extra)
    graph = json.loads((stage / "graph.json").read_text(encoding="utf-8"))
    previous_graph = None                         # 上一代已发布的图：簇名按成员重合沿用的依据
    if source["graph"].is_file():
        try:
            previous_graph = json.loads(source["graph"].read_text(encoding="utf-8"))
        except (OSError, ValueError):
            previous_graph = None
    link_stats = {}
    graph = ensure_labels(graph, cache_path=cache / "cluster-labels.sqlite", workers=4, previous=previous_graph, stats=link_stats,
        progress=lambda event: print(json.dumps({"labeling": event}, ensure_ascii=False), flush=True))
    previous_graph = None
    _json(stage / "graph.json", graph)
    if pair_summaries_enabled():
        # 簇对关系的一句话概括（模型生成的增强项）：放在命名之后，用得到簇名；脚本自己兜住所有失败，不会让构建失败。
        try:
            run("relation_summaries.py", "--stage", str(stage), "--cache-root", str(cache), "--pairs", str(pair_summaries_limit()))
        except subprocess.CalledProcessError as error:
            print(json.dumps({"pair_summaries": {"status": "skipped", "exit_code": error.returncode}}, ensure_ascii=False), flush=True)
        graph = json.loads((stage / "graph.json").read_text(encoding="utf-8"))
    company_step(stage, cache, env)
    graph = json.loads((stage / "graph.json").read_text(encoding="utf-8"))
    print(json.dumps({"api_calls": api_summary(link_stats, graph)}, ensure_ascii=False), flush=True)
    revision = graph["hierarchy"]["structure_revision"]
    audit = json.loads((stage / "audit.json").read_text(encoding="utf-8"))
    audit["structure_revision"] = revision
    _json(stage / "audit.json", audit)
    run("build_dashboard.py", "--graph", str(stage / "graph.json"),
        "--audit", str(stage / "audit.json"), "--output", str(stage / "Dashboard.html"))
    if identity != _source_identity(cache):
        raise RuntimeError("Current structure changed during staging; the prepared files were not published")
    if producer != structure_code_identity(ROOT):
        raise RuntimeError("Structure producer code changed during staging; prepare a fresh snapshot")
    manifest = {"schema": 1, "source": identity, "cache_root": str(cache),
                "structure_revision": revision, "from_current": from_current,
                "labeling_revision": graph["hierarchy"].get("labeling_revision"),
                "producer": producer,
                "hashes": {name: sha256(stage / name) for name in FILES}}
    _json(stage / "staging-manifest.json", manifest)
    return manifest


def publish(cache, stage, mirror_dashboard=True):
    cache, stage = Path(cache).resolve(), Path(stage).resolve()
    manifest = json.loads((stage / "staging-manifest.json").read_text(encoding="utf-8"))
    if manifest.get("schema") != 1 or manifest.get("cache_root") != str(cache):
        raise ValueError("Staging manifest belongs to another cache root")
    if manifest.get("source") != _source_identity(cache):
        raise RuntimeError("Current structure changed since staging; prepare and review a fresh snapshot")
    if manifest.get("producer") != structure_code_identity(ROOT):
        raise RuntimeError("Structure producer code changed since staging; prepare and review a fresh snapshot")
    validate_generation_files(stage, manifest["structure_revision"], manifest.get("hashes"))
    preflight_space(cache, sum((stage / name).stat().st_size for name in FILES))
    generation = time.strftime("%Y%m%dT%H%M%S") + "-" + uuid.uuid4().hex[:12]
    directory = cache / "structures" / generation
    directory.mkdir(parents=True, exist_ok=False)
    for name in FILES:
        target = directory / name
        shutil.copyfile(stage / name, target)
        with target.open("rb") as handle:
            os.fsync(handle.fileno())
        target.chmod(0o444)
    pointer = {"generation": generation, "structure_revision": manifest["structure_revision"],
               "hashes": manifest["hashes"], "published_at": time.time(),
               "producer": manifest["producer"],
               "previous_generation": manifest["source"].get("generation")}
    # Validate the exact finalized directory before the pointer becomes visible.
    validate_generation_files(directory, pointer["structure_revision"], pointer["hashes"])
    marker = {"publisher": PUBLISHER_ID, "schema": 1, "generation": generation,
              "created_at": pointer["published_at"], "producer": pointer["producer"],
              "hashes": pointer["hashes"]}
    _json(directory / GENERATION_MARKER, marker)
    (directory / GENERATION_MARKER).chmod(0o444)
    if manifest["producer"] != structure_code_identity(ROOT):
        raise RuntimeError("Structure producer code changed during publication; prior generation retained")
    if manifest["source"] != _source_identity(cache):
        raise RuntimeError("Current structure changed during publication; prior generation retained")
    pending = stage / "structure-current.json"
    _json(pending, pointer)
    with pending.open("rb") as handle:
        os.fsync(handle.fileno())
    # Sanctioned staging and runtime cache must be on the same filesystem.
    os.replace(pending, cache / "structure-current.json")
    directory_fd = os.open(cache, os.O_RDONLY)
    try:
        os.fsync(directory_fd)
    finally:
        os.close(directory_fd)
    if mirror_dashboard:
        try:
            mirror = stage / "Dashboard-mirror.html"
            shutil.copyfile(directory / "Dashboard.html", mirror)
            os.replace(mirror, cache.parent / "Dashboard.html")
        except OSError as exc:
            print(f"Structure published; root Dashboard mirror could not update: {exc}", file=sys.stderr)
    retention = prune_generations(cache)
    for warning in retention["warnings"]:
        print("Structure published; retention warning: " + warning, file=sys.stderr)
    return {**pointer, "retention": retention}


@contextlib.contextmanager
def build_lock(cache):
    cache.mkdir(parents=True, exist_ok=True)
    with (cache / ".structure-build.lock").open("a") as handle:
        try:
            fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as exc:
            raise RuntimeError("Another structure build or publish is active") from exc
        try:
            yield
        finally:
            fcntl.flock(handle, fcntl.LOCK_UN)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--from-current", action="store_true")
    parser.add_argument("--stage-only", action="store_true")
    parser.add_argument("--publish-stage", type=Path)
    parser.add_argument("--full", action="store_true")
    parser.add_argument("--cache-root", type=Path, default=ROOT / ".cache")
    parser.add_argument("--env-file", type=Path, help="Read OPENROUTER_API_KEY from the existing external runtime env file")
    parser.add_argument("--no-dashboard-mirror", action="store_true")
    parser.add_argument("--no-semantic", action="store_true", help="跳过语义层（只在排障时用；正常构建默认包含）")
    parser.add_argument("--relayout", action="store_true", help="语义地图完整重排（默认旧点不动、新点按近邻放置）")
    parser.add_argument("--semantic-knn", help="开发用：近邻 JSONL，跳过向量存储")
    parser.add_argument("--no-semantic-labels", action="store_true", help="开发用：语义簇不命名")
    parser.add_argument("--no-label-reuse", action="store_true", help="不沿用上一代簇名：成员变了的簇全部重新命名（排障或整体刷新时用）")
    parser.add_argument("--recluster", action="store_true", help="链接簇这一次从零重新分群，不以上一代的划分为起点")
    args = parser.parse_args(argv)
    if args.recluster:
        os.environ["METALAYER_LINK_FRESH"] = "1"
    if args.no_label_reuse:
        os.environ["METALAYER_LABEL_REUSE"] = "0"
    if args.relayout:
        os.environ["METALAYER_SEMANTIC_RELAYOUT"] = "1"
    if args.semantic_knn:
        os.environ["METALAYER_SEMANTIC_KNN"] = str(Path(args.semantic_knn).expanduser().resolve())
    if args.no_semantic_labels:
        os.environ["METALAYER_SEMANTIC_NO_LABELS"] = "1"
    if args.publish_stage and (args.from_current or args.stage_only or args.full):
        parser.error("--publish-stage cannot be combined with build options")
    vault = vault_path()
    cache = args.cache_root.expanduser().resolve()
    if cache == vault or vault in cache.parents:
        parser.error("The cache must be outside the vault")
    if not args.publish_stage:
        load_label_environment(args.env_file)
    with build_lock(cache):
        stage = _check_stage(args.publish_stage, cache) if args.publish_stage else new_stage(cache)
        try:
            if not args.publish_stage:
                prepare(cache, stage, args.from_current, args.full, semantic=not args.no_semantic)
            if args.stage_only:
                print(json.dumps({"staged": str(stage), "published": False}, ensure_ascii=False))
            else:
                pointer = publish(cache, stage, not args.no_dashboard_mirror)
                print(json.dumps({"published": True, **pointer}, ensure_ascii=False))
        finally:
            # Reviewed stages belong to their creating session and are never
            # automatically removed by a later publisher or a failed build.
            if not args.publish_stage and not args.stage_only and (cache / "structure-current.json").exists():
                current = json.loads((cache / "structure-current.json").read_text())
                if 'pointer' in locals() and current.get("generation") == pointer["generation"]:
                    shutil.rmtree(_check_stage(stage, cache))



if __name__ == "__main__":
    main()
