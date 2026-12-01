"""Read-only graph candidate generation; returned paths still require normal reranking.

The graph and sibling index.sqlite are build snapshots. No note text is read,
and no graph relationship is presented as a factual answer.
"""
import collections
import json
import math
from pathlib import Path
import re
import sqlite3
import threading
import sys

_SCRIPTS = Path(__file__).resolve().parent.parent / "scripts"
if str(_SCRIPTS) not in sys.path:
    sys.path.insert(0, str(_SCRIPTS))
from structure_snapshot import load_paths


class GraphCandidates:
    def __init__(self, vault, graph_path=None):
        self.vault = Path(vault).expanduser().resolve()
        runtime_cache = Path(__file__).resolve().parent.parent / ".cache"
        if graph_path is None and (runtime_cache / "structure-current.json").is_file():
            graph_path = runtime_cache / "graph.json"
        self.graph_path = (Path(graph_path).expanduser().resolve() if graph_path
                           else self.vault / "MetaLayer" / ".cache" / "graph.json")
        self.db_path = self.graph_path.with_name("index.sqlite")
        self._configured_graph_path = self.graph_path
        self._signature = None
        self._data = None
        self._lock = threading.RLock()

    def _stamp(self):
        # WAL matters if the snapshot database is refreshed without replacement.
        out = []
        for path in (self.graph_path, self.db_path,
                     self.db_path.with_name(self.db_path.name + "-wal")):
            try:
                st = path.stat()
                out.append((st.st_mtime_ns, st.st_size, st.st_ino))
            except FileNotFoundError:
                if path.name.endswith("-wal"):
                    out.append(None)
                else:
                    raise
        return tuple(out)

    def _load_snapshot(self):
        with self.graph_path.open(encoding="utf-8") as handle:
            graph = json.load(handle)
        names = graph["names"]
        if not isinstance(names, list) or not all(isinstance(n, str) for n in names):
            raise ValueError("Invalid graph names")
        known = set(names)
        neighbors = collections.defaultdict(dict)
        for a, b, weight, count in graph["ed"]:
            if not (0 <= a < len(names) and 0 <= b < len(names)):
                raise ValueError("Invalid graph edge index")
            weight = float(weight)
            if not math.isfinite(weight) or weight < 0:
                raise ValueError("Invalid graph edge weight")
            neighbors[names[a]][names[b]] = weight
            neighbors[names[b]][names[a]] = weight
        conn = sqlite3.connect(self.db_path.as_uri() + "?mode=ro", uri=True)
        try:
            conn.execute("BEGIN")
            paths = dict(conn.execute("SELECT id,path FROM notes"))
            aliases = {term: canon for term, canon in conn.execute(
                "SELECT term,canon FROM terms WHERE kind='concept'") if canon in known}
            per_note = collections.defaultdict(set)
            notes_of = collections.defaultdict(set)
            for nid, term in conn.execute(
                    "SELECT note_id,term FROM mentions WHERE kind IN ('link','tag')"):
                canon = aliases.get(term)
                if canon and nid in paths:
                    per_note[nid].add(canon)
                    notes_of[canon].add(nid)
        finally:
            conn.close()
        aliases.update({name: name for name in known})
        # Case-fold collisions are ambiguous: never guess their canonical entity.
        folded = collections.defaultdict(set)
        for term, canon in aliases.items():
            if term and term.strip() and canon in notes_of:
                folded[term.casefold()].add(canon)
        matchers = []
        for term, canons in sorted(folded.items(), key=lambda x: (-len(x[0]), x[0])):
            if len(canons) != 1:
                continue
            # ASCII boundaries allow Chinese prose immediately around English names.
            left = r"(?<![a-z0-9_])" if term[0].isascii() and term[0].isalnum() else ""
            right = r"(?![a-z0-9_])" if term[-1].isascii() and term[-1].isalnum() else ""
            matchers.append((re.compile(left + re.escape(term) + right), next(iter(canons))))
        return dict(paths=paths, per_note=per_note, notes_of=notes_of,
                    neighbors=neighbors, matchers=matchers,
                    built=graph.get("built"), stats=graph.get("stats", {}))

    def _load(self):
        with self._lock:
            # Only the normal cache graph follows its atomic generation pointer.
            # Explicit fixture or alternate graph paths retain their old meaning.
            configured = self._configured_graph_path
            if configured.name == "graph.json" and configured.parent.name == ".cache":
                snapshot = load_paths(configured.parent)
                graph_path, db_path = snapshot["graph"], snapshot["index"]
                if graph_path != self.graph_path or db_path != self.db_path:
                    self.graph_path, self.db_path = graph_path, db_path
                    self._data, self._signature = None, None
            stamp = self._stamp()
            if self._data is None or stamp != self._signature:
                data = self._load_snapshot()
                if stamp != self._stamp():
                    raise RuntimeError("Graph snapshot changed while loading")
                self._data, self._signature = data, stamp
            return self._data

    @staticmethod
    def _concepts(query, data):
        occupied, concepts = [], []
        for matcher, canon in data["matchers"]:
            for hit in matcher.finditer(query.casefold()):
                span = hit.span()
                if any(span[0] < end and span[1] > start for start, end in occupied):
                    continue
                occupied.append(span)
                if canon not in concepts:
                    concepts.append(canon)
                if len(concepts) == 3:
                    return concepts
        return concepts

    def candidates(self, query, allowed_paths, limit=8):
        """Return ordered vault-relative paths restricted to an explicit allowlist.

        Anchors contain a query entity. At most two bridge notes may omit it,
        but must cover at least two of its strongest graph neighbors. Graph
        scores are for candidate ordering only, not confidence or truth scores.
        """
        base = dict(paths=[], concepts=[], status="empty", built=None)
        if not allowed_paths or limit <= 0:
            return base
        try:
            data = self._load()
        except Exception as exc:
            return dict(base, status="unavailable", error=type(exc).__name__ + ": " + str(exc))
        concepts = self._concepts(query, data)
        base.update(concepts=concepts, built=data["built"], stats=data["stats"])
        if not concepts:
            return dict(base, status="no_concept")
        allowed = set(allowed_paths)
        notes_of, per_note = data["notes_of"], data["per_note"]
        seeds = set().union(*(notes_of[c] for c in concepts))
        neighborhood = {}
        for canon in concepts:
            top = sorted(data["neighbors"].get(canon, {}).items(), key=lambda x: (-x[1], x[0]))[:20]
            for other, weight in top:
                if other not in concepts and other in notes_of:
                    neighborhood[other] = max(neighborhood.get(other, 0), weight)
        pool = seeds | set().union(*(notes_of[c] for c in neighborhood))
        anchors, bridges = [], []
        for nid in pool:
            path = data["paths"][nid]
            # Absolute / traversal paths are never returned even if accidentally allowed.
            if path not in allowed or Path(path).is_absolute() or ".." in Path(path).parts:
                continue
            terms = per_note[nid]
            coverage = terms & neighborhood.keys()
            rarity = sum(neighborhood[c] / math.sqrt(len(notes_of[c])) for c in coverage)
            direct = len(terms & set(concepts))
            rank = (-direct, -rarity, -len(coverage), path)
            if direct:
                anchors.append((rank, path))
            elif len(coverage) >= 2:
                bridges.append((rank, path))
        anchors.sort()
        bridges.sort()
        # Reserve a small experimental bridge lane only when there are anchors.
        bridge_slots = min(2, limit // 4, len(bridges)) if anchors else 0
        selected = anchors[:limit - bridge_slots] + bridges[:bridge_slots]
        if len(selected) < limit:
            selected += anchors[limit - bridge_slots:limit - bridge_slots + limit - len(selected)]
        return dict(base, status="ok", paths=list(dict.fromkeys(path for _, path in selected)))
