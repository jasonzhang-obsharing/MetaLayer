"""别名归一的待确认清单只列尚未裁决的对：distinct 里的对、两边都已进 merge 组的对、含 split 写法的对都不再列出；
distinct 不影响合并；已由 merge / split 覆盖的可疑等价类不再列入 suspicious_clusters.txt。"""
import os
import re
import sqlite3
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import normalize


def make_index(path, pairs, mentions):
    cx = sqlite3.connect(path)
    cx.executescript("""
      CREATE TABLE mentions(note_id INT, term TEXT, kind TEXT);
      CREATE TABLE alias_pairs(a TEXT, b TEXT, n INT);
    """)
    cx.executemany("INSERT INTO mentions VALUES(?,?,'link')", mentions)
    cx.executemany("INSERT INTO alias_pairs VALUES(?,?,?)", pairs)
    cx.commit(); cx.close()


def notes(term, n, start):
    return [(start + i, term) for i in range(n)]


class ReviewListOnlyNewPairs(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        d = self.dir.name
        self.db, self.data, self.yaml = os.path.join(d, "index.sqlite"), os.path.join(d, "data"), os.path.join(d, "aliases.yaml")
        mentions = (notes("Alpha Tools", 20, 0) + notes("ALPH", 8, 100) + notes("Beta Forge", 9, 200) + notes("BTF", 7, 300)
                    + notes("Omega", 12, 400) + notes("Omega Net", 6, 500) + notes("Delta Works", 6, 600) + notes("DLTW", 6, 700))
        pairs = [("Alpha Tools", "ALPH", 30), ("Beta Forge", "BTF", 12), ("Omega", "Omega Net", 9), ("Delta Works", "DLTW", 5)]
        make_index(self.db, pairs, mentions)
        with open(self.yaml, "w", encoding="utf-8") as f:
            f.write("merge:\n  - Alpha Tools | ALPH\n\nsplit:\n  - Omega Net\n\ndistinct:\n  - Beta Forge | BTF\n")
        self.saved = (normalize.DB, normalize.DATA, normalize.YAML)
        normalize.DB, normalize.DATA, normalize.YAML = self.db, self.data, self.yaml

    def tearDown(self):
        normalize.DB, normalize.DATA, normalize.YAML = self.saved
        self.dir.cleanup()

    def listed_pairs(self):
        rows = open(os.path.join(self.data, "待确认别名.txt"), encoding="utf-8").read()
        return {(m.group(1), m.group(2)) for m in re.finditer(r"\|\s(.+?) \(\d+\) \| (.+?) \(\d+\)", rows)}

    def test_only_unsettled_pairs_are_listed(self):
        canon = normalize.build(verbose=False)
        self.assertEqual(self.listed_pairs(), {("Delta Works", "DLTW")})          # 唯一没裁决过的对
        self.assertEqual(canon["ALPH"], "Alpha Tools")                            # merge 生效
        self.assertEqual(canon["BTF"], "BTF")                                  # distinct 不合并
        self.assertEqual(canon["Omega Net"], "Omega Net")                      # split 不合并

    def test_distinct_is_parsed_and_does_not_merge(self):
        merge, split, distinct = normalize.load_yaml_overrides()
        self.assertEqual(merge, [["Alpha Tools", "ALPH"]])
        self.assertEqual(split, {"Omega Net"})
        self.assertEqual(distinct, {frozenset(("Beta Forge", "BTF"))})

    def test_settled_suspicious_cluster_is_not_listed(self):
        with sqlite3.connect(self.db) as cx:                                   # 30 个写法经中英对译连成一个超大等价类
            cx.executemany("INSERT INTO mentions VALUES(?,?,'link')", [(900 + i, f"Chip{i}") for i in range(30)])
            cx.executemany("INSERT INTO mentions VALUES(?,?,'link')", [(1000 + i * 10 + k, f"Chip{i}") for i in range(30) for k in range(5)])
            cx.executemany("INSERT INTO mentions VALUES(?,'芯片','link')", [(2000 + k,) for k in range(6)])
            cx.executemany("INSERT INTO alias_pairs VALUES('芯片',?,3)", [(f"Chip{i}",) for i in range(30)])
        normalize.build(verbose=False)
        sus = open(os.path.join(self.data, "suspicious_clusters.txt"), encoding="utf-8").read()
        self.assertIn("Chip0", sus)                                          # 未裁决：列出
        with open(self.yaml, "a", encoding="utf-8") as f:
            f.write("\nmerge:\n  - 芯片 | " + " | ".join(f"Chip{i}" for i in range(30)) + "\n")
        canon = normalize.build(verbose=False)
        self.assertEqual(open(os.path.join(self.data, "suspicious_clusters.txt"), encoding="utf-8").read(), "")
        self.assertEqual(canon["Chip7"], "芯片")


if __name__ == "__main__":
    unittest.main()
