"""材料日期来源：只靠修改时间推出的日期不进任何按季度、月份的统计。"""
import importlib
import json
import os
import sqlite3
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from sources import date_known, quarter_of


def make_index(folder):
    db = os.path.join(folder, "index.sqlite")
    cx = sqlite3.connect(db)
    cx.executescript("""
      CREATE TABLE notes(id INTEGER PRIMARY KEY, path TEXT UNIQUE, title TEXT, folder TEXT, top TEXT, year INT, month INT, mtime REAL, size INT, date_src TEXT);
      CREATE TABLE mentions(note_id INT, term TEXT, kind TEXT);
      CREATE TABLE terms(term TEXT, canon TEXT, kind TEXT);
    """)
    rows = [(1, "A/GS - Note - 20250605.md", "GS - Note - 20250605", "A", "A", 2025, 6, 0, 1, "filename"),
            (2, "A/Plain with frontmatter.md", "Plain with frontmatter", "A", "A", 2024, 11, 0, 1, "frontmatter"),
            (3, "A/Moved note.md", "Moved note", "A", "A", 2026, 9, 0, 1, "mtime")]
    cx.executemany("INSERT INTO notes VALUES(?,?,?,?,?,?,?,?,?,?)", rows)
    cx.executemany("INSERT INTO terms VALUES(?,?,?)", [("ABC", "ABC", "concept")])
    cx.executemany("INSERT INTO mentions VALUES(?,?,?)", [(1, "ABC", "link"), (2, "ABC", "link"), (3, "ABC", "link")])
    cx.commit(); cx.close()
    return db


class DateSourceRules(unittest.TestCase):
    def test_quarter_only_from_filename_or_frontmatter(self):
        self.assertEqual(quarter_of(2025, 6, "filename"), "2025Q2")
        self.assertEqual(quarter_of(2024, 11, "frontmatter"), "2024Q4")
        self.assertEqual(quarter_of(2026, 9, "mtime"), "")
        self.assertEqual(quarter_of(None, None, "filename"), "")
        self.assertEqual(quarter_of(2025, 1, None), "2025Q1")          # 旧库没有 date_src 列：沿用原来的年月
        self.assertFalse(date_known(2026, 9, "mtime"))
        self.assertTrue(date_known(2026, 9, "frontmatter"))


class LoadersSkipMtimeDates(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.db = make_index(self.dir.name)
        self.graph = os.path.join(self.dir.name, "graph.json")
        with open(self.graph, "w", encoding="utf-8") as f:
            json.dump({"names": ["ABC"], "nd": [[3, 0, 1.0, 0.0, 0.0]], "ed": []}, f)

    def tearDown(self):
        self.dir.cleanup()

    def test_brief_loader(self):
        import brief
        data = brief._load_paths({"index": self.db, "graph": self.graph, "revision": "t"})
        self.assertEqual({n: data["notes"][n]["q"] for n in (1, 2, 3)}, {1: "2025Q2", 2: "2024Q4", 3: ""})
        self.assertEqual(data["ym"][3], (None, None))
        self.assertEqual(data["ym"][1], (2025, 6))
        self.assertEqual(data["date_src"][3], "mtime")

    def test_audit_loader(self):
        os.environ["METALAYER_STRUCTURE_CACHE"] = self.dir.name
        try:
            import audit
            audit = importlib.reload(audit)
            notes = audit.load()[0]
        finally:
            del os.environ["METALAYER_STRUCTURE_CACHE"]
        self.assertEqual(notes[3]["q"], "")
        self.assertEqual(notes[1]["q"], "2025Q2")
        self.assertTrue(notes[1]["dated"]); self.assertFalse(notes[3]["dated"])


class MonthlyEvolution(unittest.TestCase):
    def test_month_counts_use_material_dates_and_keep_sentiment(self):
        import collections
        import analyze
        notes = {1: ("A/x - 20250605.md", "x", "A", "A", 2025, 6, "filename"), 2: ("A/y.md", "y", "A", "A", 2025, 6, "frontmatter"),
                 3: ("A/z.md", "z", "A", "A", 2026, 9, "mtime"), 4: ("A/w - 20250712.md", "w", "A", "A", 2025, 7, "filename")}
        per_note = {1: {"ABC", "XYZ"}, 2: {"ABC"}, 3: {"ABC"}, 4: {"ABC"}}
        sent = {1: collections.Counter({"pos": 2, "neg": 1}), 4: collections.Counter({"neg": 1})}
        out = analyze.month_counts(notes, per_note, sent, {"ABC"})
        self.assertEqual(dict(out["ABC"]), {202506: [2, 1, 0, 0], 202507: [1, 0, 0, 1]})     # 只有修改时间的笔记（3）不计；XYZ 不在预计算范围
        self.assertEqual(analyze.encode_months(out, {"ABC": 7}), {"7": [[202506, 2, 1, 0, 0], [202507, 1, 0, 0, 1]]})
        out2 = analyze.month_counts(notes, {2: {"ABC"}}, {}, {"ABC"})
        self.assertEqual(analyze.encode_months(out2, {"ABC": 0}), {"0": [[202506, 1]]})         # 没有情绪标签的月只存篇数
        self.assertEqual(sum(v[0] for v in out["ABC"].values()), 3)


if __name__ == "__main__":
    unittest.main()
