"""Graph retrieval tests, all fixtures in memory; run with python -B -m unittest."""
import io
import json
import sqlite3
import unittest
from unittest.mock import patch

try:
    from .graph_retrieval import GraphCandidates
except ImportError:
    from graph_retrieval import GraphCandidates


GRAPH = dict(built="test-build", stats={"notes": 5},
             names=["Frost Oak", "Oak", "Marble", "Kiwi", "冰原"],
             ed=[[0, 2, .9, 2], [0, 3, .8, 2]])


def memory_db(*args, **kwargs):
    db = sqlite3.connect(":memory:")
    db.executescript("""
        CREATE TABLE notes(id INTEGER, path TEXT);
        CREATE TABLE terms(term TEXT, canon TEXT, kind TEXT);
        CREATE TABLE mentions(note_id INTEGER, term TEXT, kind TEXT);
    """)
    db.executemany("INSERT INTO notes VALUES (?,?)", enumerate(
        ["z.md", "a.md", "bridge.md", "unrelated.md", "chinese.md"]))
    db.executemany("INSERT INTO terms VALUES (?,?,'concept')",
                   [(x, x) for x in GRAPH["names"]] + [("FOA", "Frost Oak")])
    for nid, terms in enumerate([
            ["Frost Oak", "Marble", "Kiwi"],
            ["Frost Oak", "Marble", "Kiwi"],
            ["Marble", "Kiwi"], ["Oak"], ["冰原"]]):
        db.executemany("INSERT INTO mentions VALUES (?,?,'link')", [(nid, t) for t in terms])
    db.commit()
    return db


class GraphTests(unittest.TestCase):
    def setUp(self):
        self.engine = GraphCandidates("/vault")
        # Patch connect at module level but preserve original connect for fixtures.
        original = sqlite3.connect
        def factory(*a, **kw):
            with patch.object(sqlite3, "connect", original):
                return memory_db()
        with patch("pathlib.Path.open", lambda *a, **kw: io.StringIO(json.dumps(GRAPH))), \
                patch.object(sqlite3, "connect", factory):
            self.data = self.engine._load_snapshot()
        self.engine._load = lambda: self.data
        self.allowed = {"a.md", "z.md", "bridge.md", "unrelated.md", "chinese.md"}

    def test_longest_nonoverlap_and_boundaries(self):
        self.assertEqual(self.engine._concepts("Frost Oak量产如何？", self.data), ["Frost Oak"])
        self.assertEqual(self.engine._concepts("Kiwiish Marbleish FOAX", self.data), [])

    def test_alias_chinese_and_max_three(self):
        self.assertEqual(self.engine._concepts("foa冰原情况", self.data), ["Frost Oak", "冰原"])
        self.assertEqual(len(self.engine._concepts("Frost Oak Marble Kiwi 冰原", self.data)), 3)

    def test_allowlist_and_deterministic_anchor_order(self):
        got = self.engine.candidates("Frost Oak", self.allowed, limit=4)
        self.assertEqual(got["paths"], ["a.md", "z.md", "bridge.md"])
        self.assertEqual(got["built"], "test-build")
        self.assertEqual(self.engine.candidates("FOA", {"z.md"})["paths"], ["z.md"])

    def test_no_allowlist_fails_closed(self):
        self.assertEqual(self.engine.candidates("FOA", None)["paths"], [])
        self.assertEqual(self.engine.candidates("FOA", set())["paths"], [])

    def test_small_limit_does_not_push_out_anchor(self):
        self.assertEqual(self.engine.candidates("FOA", self.allowed, 1)["paths"], ["a.md"])

    def test_no_fuzzy_entity_expansion(self):
        self.assertEqual(self.engine.candidates("lithography", self.allowed)["status"], "no_concept")

    def test_unavailable_graph_is_explicit(self):
        def broken():
            raise ValueError("invalid snapshot")
        self.engine._load = broken
        result = self.engine.candidates("FOA", self.allowed)
        self.assertEqual(result["status"], "unavailable")
        self.assertEqual(result["paths"], [])

    def test_cache_reloads_only_on_changed_signature(self):
        engine = GraphCandidates("/vault")
        with patch.object(engine, "_stamp", return_value=(1,)) as stamp, \
                patch.object(engine, "_load_snapshot", return_value=self.data) as read:
            engine._load()
            engine._load()
            self.assertEqual(read.call_count, 1)
            stamp.return_value = (2,)
            engine._load()
            self.assertEqual(read.call_count, 2)

    def test_snapshot_change_does_not_cache_partial_load(self):
        engine = GraphCandidates("/vault")
        with patch.object(engine, "_stamp", side_effect=[(1,), (2,)]), \
                patch.object(engine, "_load_snapshot", return_value=self.data):
            with self.assertRaises(RuntimeError):
                engine._load()
        self.assertIsNone(engine._data)

    def test_explicit_snapshot_path_is_independent_of_cwd(self):
        engine = GraphCandidates("/vault", "/snapshots/graph.json")
        self.assertEqual(str(engine.db_path), "/snapshots/index.sqlite")


if __name__ == "__main__":
    unittest.main()
