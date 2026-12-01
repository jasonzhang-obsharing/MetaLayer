"""Version and non-secret runtime identity for reproducible live search experiments."""
import hashlib
import json
from pathlib import Path
import sys

_SCRIPTS = Path(__file__).resolve().parent.parent / "scripts"
if str(_SCRIPTS) not in sys.path:
    sys.path.insert(0, str(_SCRIPTS))
from structure_snapshot import structure_code_identity

ENGINE_VERSION = "0.3.0"          # 正文检索排序策略；0.5.0 的材料日期/簇过滤只收窄白名单，不改排序
SERVER_VERSION = "0.13.1"         # rank 的读数改为不扣来源基准的绝对位置（JSON 另给 adjusted 供与 evolve / company 对照），排行页同步
STRUCTURE_VERSION = "1.0"
ENGINE_FILES = ("retrieval.py", "mcp_http.py", "miyo_api.py", "store.py", "store_qdrant.py", "graph_retrieval.py", "version.py",
                "doc_date.py", "semantic_web.py", "note_relations.py", "rerank_models.py")


def runtime_identity(cfg):
    base = Path(__file__).resolve().parent
    files = {name: hashlib.sha256((base / name).read_bytes()).hexdigest() for name in ENGINE_FILES}
    search = dict(cfg.get("search", {}))
    # Only search controls, no env_file, auth token, upstream credentials, or vector API keys.
    public_search = {k: search[k] for k in ("candidates", "section_expand", "max_section_chars", "max_output_chars", "evidence_chunks", "granularity", "rerank") if k in search}
    return {**structure_code_identity(base.parent),
            "server_version": SERVER_VERSION, "structure_version": STRUCTURE_VERSION,
            "engine_version": ENGINE_VERSION,
            "engine_fingerprint": hashlib.sha256(json.dumps(files, sort_keys=True).encode()).hexdigest(),
            "vector_store": cfg.get("vector_store", "numpy"),
            "search_config": public_search,
            "graph_enabled": bool((search.get("graph") or {}).get("enabled", False))}


def index_revision(store):
    rows = store.cx.execute("SELECT path,content_hash,mtime,indexed_at FROM notes ORDER BY path").fetchall()
    return hashlib.sha256(json.dumps(rows, ensure_ascii=False, separators=(",", ":")).encode()).hexdigest()
