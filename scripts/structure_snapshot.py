"""Resolve one immutable structural generation for graph, index, audit and UI.

The pointer is the only commit point. A missing pointer means legacy flat files;
a malformed or incomplete pointer is an error, never a reason to mix generations.
"""
import hashlib
from html.parser import HTMLParser
import json
import math
from pathlib import Path
import re
import threading

FILES = ("graph.json", "index.sqlite", "audit.json", "Dashboard.html")
STRUCTURE_CODE_FILES = (
    "scripts/hierarchy.py", "scripts/hierarchy_layout.py", "scripts/dashboard_layout.py",
    "scripts/cluster_labels.py", "scripts/cluster_label_prompt.txt",
    "scripts/build_dashboard.py", "scripts/structure_snapshot.py", "scripts/structure_build.py",
    "scripts/structure_api.py", "scripts/brief.py", "scripts/ml.py", "scripts/mcp_server.py",
    "scripts/scan.py", "scripts/normalize.py", "scripts/analyze.py", "scripts/audit.py",
    "scripts/sources.py", "scripts/link_warm.py", "scripts/tpl/app.js", "scripts/tpl/shell.html",
    "scripts/evolve2.py", "scripts/relations.py", "scripts/axis_rank.py",
    "scripts/semantic_layer.py", "scripts/semantic_labels.py", "scripts/semantic_label_prompt.txt", "scripts/semantic_api.py", "scripts/note_vectors.py",
    "scripts/semantic_axes.py", "scripts/semantic_axes.yaml", "scripts/relation_summaries.py", "scripts/relation_summary_prompt.txt",
    "scripts/company_layer.py", "scripts/company_api.py", "scripts/company_units.py", "scripts/company_windows.py",
    "scripts/companies.default.yaml", "scripts/company_aspects.default.yaml", "scripts/company_types.default.json",
    "server/mcp_http.py", "server/metalayer_server.py", "server/graph_retrieval.py", "server/version.py",
)
_verified = {}
_lock = threading.RLock()


def sha256(path):
    h = hashlib.sha256()
    with Path(path).open("rb") as source:
        for block in iter(lambda: source.read(1024 * 1024), b""):
            h.update(block)
    return h.hexdigest()


def structure_code_identity(app_root=None):
    root = Path(app_root) if app_root is not None else Path(__file__).resolve().parent.parent
    files = {name: sha256(root / name) for name in STRUCTURE_CODE_FILES}
    return {"structure_code_fingerprint": hashlib.sha256(
                json.dumps(files, sort_keys=True, separators=(",", ":")).encode()).hexdigest(),
            "structure_code_files": files}


def _stamps(paths):
    stamps = []
    for path in paths:
        if path.is_symlink() or not path.is_file():
            raise ValueError("structure_snapshot_invalid_file: " + str(path))
        st = path.stat()
        stamps.append((st.st_ino, st.st_size, st.st_mtime_ns, st.st_ctime_ns))
    return tuple(stamps)


class _DashboardDataParser(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=False)
        self.matches, self.parts, self.active, self.closed = 0, [], False, False

    def handle_starttag(self, tag, attrs):
        ids = [value for key, value in attrs if key == "id"]
        if "DATA" not in ids:
            return
        self.matches += 1
        if (tag != "script" or ids != ["DATA"] or
                [value for key, value in attrs if key == "type"] != ["application/json"]):
            raise ValueError("structure_dashboard_invalid_DATA_element")
        self.active = True

    def handle_endtag(self, tag):
        if tag == "script" and self.active:
            self.active, self.closed = False, True

    def handle_data(self, data):
        if self.active:
            self.parts.append(data)


def dashboard_data(html):
    """Parse the unique inert DATA script, never a revision string elsewhere."""
    parser = _DashboardDataParser()
    parser.feed(html)
    parser.close()
    if parser.matches != 1 or parser.active or not parser.closed:
        raise ValueError("structure_dashboard_requires_unique_closed_DATA_script")
    result = json.loads("".join(parser.parts))
    if not isinstance(result, dict):
        raise ValueError("structure_dashboard_DATA_must_be_object")
    return result


def _finite_numbers(value):
    if isinstance(value, float) and not math.isfinite(value):
        raise ValueError("structure_snapshot_nonfinite_number")
    if isinstance(value, dict):
        for item in value.values():
            _finite_numbers(item)
    elif isinstance(value, list):
        for item in value:
            _finite_numbers(item)


def validate_generation_files(directory, revision, hashes):
    """Hash first, then verify one graph/index/audit/Dashboard generation.

    Display coordinates may change; every other graph field, including the
    hierarchy payload and node metadata, must be preserved exactly. Validation
    accepts self-consistent published parameters, independently of today's
    producer defaults, so an old generation can be read and then upgraded.
    """
    directory = Path(directory)
    if not isinstance(hashes, dict) or set(hashes) != set(FILES):
        raise ValueError("structure_pointer_requires_complete_hashes")
    paths = [directory / name for name in FILES]
    before = _stamps(paths)
    for suffix in ("-wal", "-journal"):
        sidecar = directory / ("index.sqlite" + suffix)
        if sidecar.exists() and sidecar.stat().st_size:
            raise ValueError("structure_snapshot_has_mutable_sqlite_sidecar")
    if any(sha256(path) != hashes[path.name] for path in paths):
        raise ValueError("structure_snapshot_hash_mismatch")
    graph = json.loads(paths[0].read_text(encoding="utf-8"))
    audit = json.loads(paths[2].read_text(encoding="utf-8"))
    display = dashboard_data(paths[3].read_text(encoding="utf-8"))
    for value in (graph, audit, display):
        _finite_numbers(value)
    from hierarchy import validate_hierarchy
    validate_hierarchy(graph, require_current=False)
    from cluster_labels import validate_labels
    validate_labels(graph, require_current=False)
    if graph.get("hierarchy", {}).get("structure_revision") != revision:
        raise ValueError("structure_graph_revision_mismatch")
    if not isinstance(audit, dict) or audit.get("structure_revision") != revision:
        raise ValueError("structure_audit_revision_mismatch")
    if display.get("audit") != audit:
        raise ValueError("structure_dashboard_audit_mismatch")
    if display.get("hierarchy") != graph["hierarchy"]:
        raise ValueError("structure_dashboard_hierarchy_mismatch")
    if not isinstance(display.get("layout"), dict) or display["layout"].get("structure_revision") != revision:
        raise ValueError("structure_dashboard_layout_revision_mismatch")
    ignored = {"layout", "audit", "nd"}
    if ({key: value for key, value in graph.items() if key not in ignored} !=
            {key: value for key, value in display.items() if key not in ignored}):
        raise ValueError("structure_dashboard_graph_semantics_mismatch")
    original, rendered = graph.get("nd"), display.get("nd")
    if not isinstance(original, list) or not isinstance(rendered, list) or len(original) != len(rendered):
        raise ValueError("structure_dashboard_node_coverage_mismatch")
    for a, b in zip(original, rendered):
        if (not isinstance(a, list) or not isinstance(b, list) or len(a) < 5 or len(a) != len(b)
                or a[:3] + a[5:] != b[:3] + b[5:]):
            raise ValueError("structure_dashboard_node_metadata_mismatch")
        if any(isinstance(v, bool) or not isinstance(v, (int, float)) or not math.isfinite(v) for v in b[3:5]):
            raise ValueError("structure_dashboard_nonfinite_coordinates")
    if before != _stamps(paths):
        raise ValueError("structure_snapshot_changed_during_verification")
    return before


def load_paths(cache_root):
    """Return pinned Paths; hash a generation once and reject subsequent mutation."""
    root = Path(cache_root).expanduser().resolve()
    pointer = root / "structure-current.json"
    try:
        raw = pointer.read_bytes()
    except FileNotFoundError:
        audit, dashboard = root / "audit.json", root.parent / "Dashboard.html"
        return {"graph": root / "graph.json", "index": root / "index.sqlite",
                "audit": audit if audit.is_file() else None,
                "dashboard": dashboard if dashboard.is_file() else None,
                "revision": None, "generation": None, "producer": None}
    if pointer.is_symlink():
        raise ValueError("structure_pointer_must_not_be_symlink")
    data = json.loads(raw)
    generation, revision = data.get("generation"), data.get("structure_revision")
    if not isinstance(generation, str) or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,120}", generation):
        raise ValueError("structure_pointer_invalid_generation")
    if not isinstance(revision, str) or not re.fullmatch(r"[a-f0-9]{64}", revision):
        raise ValueError("structure_pointer_invalid_revision")
    expected = data.get("hashes")
    if not isinstance(expected, dict) or set(expected) != set(FILES) or any(
            not isinstance(v, str) or not re.fullmatch(r"[a-f0-9]{64}", v) for v in expected.values()):
        raise ValueError("structure_pointer_requires_complete_hashes")
    base = root / "structures" / generation
    if base.is_symlink() or base.resolve().parent != (root / "structures").resolve() or (root / "structures").is_symlink():
        raise ValueError("structure_pointer_path_escape")
    paths = [base / filename for filename in FILES]
    stamps = _stamps(paths)
    for suffix in ("-wal", "-journal"):
        sidecar = base / ("index.sqlite" + suffix)
        if sidecar.exists() and sidecar.stat().st_size:
            raise ValueError("structure_snapshot_has_mutable_sqlite_sidecar")
    identity = (str(base), revision, tuple(sorted(expected.items())))
    with _lock:
        verified = _verified.get(identity)
        if verified is not None and verified != stamps:
            raise ValueError("structure_snapshot_mutated_after_publish")
        if verified is None:
            validate_generation_files(base, revision, expected)
            if stamps != _stamps(paths):
                raise ValueError("structure_snapshot_changed_during_verification")
            _verified[identity] = stamps
            if len(_verified) > 8:
                del _verified[next(iter(_verified))]
    return {"graph": paths[0], "index": paths[1], "audit": paths[2],
            "dashboard": paths[3], "revision": revision, "generation": generation,
            "producer": data.get("producer")}
