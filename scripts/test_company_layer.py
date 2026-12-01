"""公司层：名册规则、三层材料范围、由逐篇向量分数现算的语义维度读数、别处提到公司的句子（提及窗口）、同一期各家公司的对照、
主页与日报解析、配置叠加、写出与撤回、工具输出、页面脚本与 Python 读数一致。
在临时目录里造一个小库和结构快照；模型类型判断与取向量都用假的应答。不联网，不监听端口，不读生产数据。"""
import datetime
import json
import os
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import unittest
import unittest.mock
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import numpy as np

import brief
import company_api as api
import company_layer as layer
import company_units as units
import company_windows as cw
import semantic_axes
import structure_build

SECTOR = "Companies/Manufacturing"
WATCH = "Watchlist/Manufacturing"
THEME = "Topics/Science"
DAILY = "Daily/2026/08"
TODAY = datetime.date(2026, 8, 15)
CONFIG = """version: 1
thresholds: {folder_notes: 10, mentions: 6}
roots:
  - {path: "Companies", tier: focus}
  - {path: "Watchlist", tier: watch}
registry: "Registry/Companies"
concept_types: {}
groups: []
sector_like: []
generic_dirs: [updates, financial report, important references]
ignore_aliases:
  Costly: [cost, 成本]
"""
TYPES = {"Initech": ("company", "", False), "Globex": ("company", "", True), "Widget": ("product", "", None), "Costly": ("company", "", True),
         "CloudUnit": ("unit", "Acme", None), "Cursorly": ("product", "Anyco", None)}
HOME = """---
aliases: [Acme Corp, 艾克米]
ticker: ACME
---
# TOC
# Fundamentals
## Business Model
### Demand
#### [[2026-08-10#[Acme wins big order](https //news.example.com/a)|2026-08-10]]
#### [[Broker - Acme demand check - 20260712]]
### Supply/Competition
#### [[2026-08-10#Rival launches widget|2026-08-10]]
## Risk
### Legal
#### [[Acme lawsuit update - 20260601]]
"""
DAILY_NOTE = """# 2026-08-10
# +++ Others
## [Acme wins big order](https://news.example.com/a)
#positive
""" + "Acme signed a multi-year supply agreement with a large customer. " * 5 + """
## Rival launches widget
""" + "A rival introduced a competing widget at a lower price point. " * 5 + "\n"
PASSING = """---
tags: [supply-chain]
---
# AI supply chain {i}
#broker #sample
## Key Logic
- [[Acme]] raised widget prices again and order intake stays strong into next quarter, batch {i}.
- Initech lost a major customer and its orders were pushed out by two quarters, batch {i}.
- [[Globex]] received certification for the new product line and starts shipping, batch {i}.
- Cursorly usage keeps growing among developer teams according to the survey, batch {i}.
## Macro
The macro backdrop is unchanged and has nothing to do with any single company in this list.
"""
RETAIL = "# Retail check {i}\n- Costly opened new stores and membership renewal stays high in region {i}.\n"
DIM = 8


def fake_vector(text, dim=DIM):
    """假的向量：由文字的散列定出，同一段文字总是同一个向量。"""
    import hashlib
    seed = int.from_bytes(hashlib.sha256(text.encode("utf-8")).digest()[:8], "big")
    v = np.random.default_rng(seed).normal(size=dim).astype(np.float32)
    return v / np.linalg.norm(v)


class FakeEmbed:
    """假的取向量函数。windows 返回 (向量, tokens)，anchors 只返回向量；fail_at 指定第几次调用抛错；vector 可以换成别的造向量的办法。"""
    def __init__(self, fail_at=(), dim=DIM, vector=None):
        self.calls, self.texts, self.fail_at, self.dim = 0, [], set(fail_at), dim
        self.vector = vector or (lambda text: fake_vector(text, dim))

    def windows(self, texts):
        self.calls += 1
        if self.calls in self.fail_at:
            raise RuntimeError("offline")
        self.texts += list(texts)
        return np.asarray([self.vector(t) for t in texts], np.float32), 10 * len(texts)

    def anchors(self, texts):
        return np.asarray([fake_vector("anchor:" + t, self.dim) for t in texts], np.float32)

    def spec(self, **kw):
        return {"model": "fake-model", "dim": self.dim, "embed_windows": self.windows, "embed_anchors": self.anchors, **kw}


NEWS = """# Daily Company News
## Positive
- **[[Acme]]** — 签下多年期供货协议
- **[[Globex]]** — 新产品获得认证
## Neutral
- **[[Acme]]** — 管理层参加行业会议
## Negative
- **[[Initech|Initech Inc]]** — 主要客户推迟订单
# Other
- **[[Acme]]** — 不在分组里的不算
"""


class Fixture:
    """小库 + 结构快照。笔记编号从 1 起；每篇笔记的 tone 分数按编号确定。"""
    def __init__(self, root):
        self.root = Path(root)
        self.vault, self.stage, self.cache = self.root / "vault", self.root / "stage", self.root / "cache"
        for d in (self.vault, self.stage, self.cache):
            d.mkdir(parents=True)
        self.notes, self.mentions = [], []
        self.config = self.root / "companies.yaml"
        self.config.write_text(CONFIG, encoding="utf-8")
        self.build()

    def add(self, path, ym=None, mentions=(), text="", src=None):
        nid = len(self.notes) + 1
        p = self.vault / path
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(text or f"# {p.stem}\n", encoding="utf-8")
        y, m = (ym // 100, ym % 100) if ym else (2026, 8)
        self.notes.append({"id": nid, "path": path, "title": p.stem, "folder": str(Path(path).parent), "year": y, "month": m,
                           "date_src": src or ("filename" if ym else "mtime")})
        for term in mentions:
            kind = "sent" if term in ("pos", "neu", "neg") else "link"
            self.mentions.append((nid, term, kind))
        return nid

    def build(self):
        acme = f"{SECTOR}/Acme"
        self.home = self.add(f"{acme}/Acme.md", None, ["Acme"], HOME)
        self.daily = self.add(f"{acme}/Updates/2026/202608/2026-08-10.md", 202608, ["Acme", "pos"], DAILY_NOTE)
        self.demand = self.add(f"{acme}/Broker - Acme demand check - 20260712.md", 202607, ["Acme", "Widget"])
        self.lawsuit = self.add(f"{acme}/Acme lawsuit update - 20260601.md", 202606, ["neg"])          # 目录内、没有链接本公司
        self.call = self.add(f"{acme}/Reports/Official/2Q26/Acme 2Q26 Earnings Call Q&A.md", 202607, ["Acme"])
        self.review = self.add(f"{acme}/Reports/Reviews/2Q26/review/Acme 2Q26 Earnings Review.md", 202607, ["Acme"])
        self.annual = self.add(f"{acme}/References/10-K/Annual/SEC 10-K - Acme - 20260225.md", 202602, ["Acme"])
        self.expert = self.add(f"{acme}/References/Interviews/Interview - Acme former VP - 20260505.md", 202605, ["Acme"])
        self.own = self.add(f"{acme}/Internal - Acme deep dive - 20260315.md", 202603, ["Acme"])
        self.quarterly = []
        for q, months in enumerate([(202410, 202411, 202412), (202501, 202502, 202503), (202504, 202505, 202506), (202507, 202508, 202509),
                                    (202510, 202511, 202512), (202601, 202602, 202603), (202604, 202605, 202606), (202607, 202608)]):
            for j in range(6):
                ym = months[j % len(months)]
                self.quarterly.append(self.add(f"{acme}/Updates/notes/Broker - Acme update {q}-{j} - {ym}15.md", ym, ["Acme", "Widget"] + (["pos"] if j == 0 else [])))
        self.title_only = self.add("Summaries/Acme 2Q26 Earnings Review Short Summary - 20260801.md", 202608, [])       # 别处、标题含公司名、没有链接
        self.passing = [self.add(f"{THEME}/Broker - AI supply chain {i} - 202607{10 + i}.md", 202607, ["Acme", "Initech", "Globex", "Widget", "CloudUnit", "Cursorly", "MA", "Sample Feed"],
                                 PASSING.replace("{i}", str(i))) for i in range(7)]
        self.bolt = [self.add(f"{WATCH}/Bolt/Bolt memo {i} - 2026010{i + 1}.md", 202601, ["Bolt"]) for i in range(3)]
        self.add("Registry/Companies/Globex.md", None, [], "---\naliases: [GLBX]\n---\n")
        self.add(f"{THEME}/Anyco tooling {0} - 20260701.md", 202607, ["Anyco"])
        self.costly = [self.add(f"{THEME}/Retail check {i} - 2026070{i + 1}.md", 202607, ["Costly"], RETAIL.replace("{i}", str(i))) for i in range(7)]
        self.cost_ticker = [self.add(f"{THEME}/Staples basket {i} - 2026071{i}.md", 202607, ["COST"]) for i in range(2)]
        self.cost_word = [self.add(f"{THEME}/Broker - Cost of compute {i} - 2026072{i}.md", 202607, ["cost"]) for i in range(9)]
        self.cost_cn = [self.add(f"{THEME}/算力成本拆解 {i} - 2026073{i}.md", 202607, ["成本"]) for i in range(2)]
        self.news = self.add(f"{DAILY}/2026-08-12.md", 202608, [], NEWS)
        self.undated = self.add(f"{acme}/Acme factory photos.md", None, ["Acme"])
        terms = {"Acme": "Acme", "Acme Corp": "Acme", "ACME": "Acme", "Bolt": "Bolt", "Globex": "Globex", "Initech": "Initech", "Initech Inc": "Initech",
                 "Widget": "Widget", "CloudUnit": "CloudUnit", "Cursorly": "Cursorly", "Anyco": "Cursorly", "MA": "MA",
                 "Costly": "Costly", "COST": "Costly", "cost": "Costly", "成本": "Costly"}
        df = {}
        for _, term, kind in self.mentions:
            if kind == "link":
                df[term] = df.get(term, 0) + 1
        cx = sqlite3.connect(self.stage / "index.sqlite")
        cx.execute("CREATE TABLE notes(id INTEGER PRIMARY KEY, path TEXT, title TEXT, folder TEXT, top TEXT, year INTEGER, month INTEGER, mtime REAL, size INTEGER, date_src TEXT)")
        cx.execute("CREATE TABLE mentions(note_id INTEGER, term TEXT, kind TEXT)")
        cx.execute("CREATE TABLE terms(term TEXT PRIMARY KEY, canon TEXT, kind TEXT, df INTEGER)")
        cx.executemany("INSERT INTO notes VALUES (?,?,?,?,?,?,?,?,?,?)",
                       [(n["id"], n["path"], n["title"], n["folder"], n["path"].split("/")[0], n["year"], n["month"], 0.0, 10, n["date_src"]) for n in self.notes])
        cx.executemany("INSERT INTO mentions VALUES (?,?,?)", self.mentions)
        cx.executemany("INSERT INTO terms VALUES (?,?,?,?)", [(t, c, "concept", df.get(t, 0)) for t, c in terms.items()] + [("Sample Feed", "Sample Feed", "source", df.get("Sample Feed", 0))])
        cx.commit(); cx.close()
        names = ["Acme", "Bolt", "Globex", "Initech", "Widget", "CloudUnit", "Cursorly", "MA", "Costly"]
        self.scores = {n["id"]: ((n["id"] * 37) % 41 - 20) / 100 for n in self.notes}                 # −0.20 … +0.20，库内标准差取 0.1
        paths = [n["path"] for n in self.notes]
        concepts = {}
        for nid, term, kind in self.mentions:
            if kind == "link" and terms.get(term) in names:
                concepts.setdefault(nid, set()).add(names.index(terms[term]))
        sem = {"version": "semantic-clusters-1.0", "paths": paths, "titles": [n["title"] for n in self.notes], "src_names": ["unknown"],
               "members": [layer.encode_indices(sorted(concepts.get(n["id"], ()))) for n in self.notes],
               "nodes": [[float(i), 0.0, 0, 0, 0, n["year"], -1] for i, n in enumerate(self.notes)],
               "knn": [[j for j in (i - 2, i - 1, i + 1, i + 2) if 0 <= j < len(self.notes)] for i in range(len(self.notes))],
               "roots": [{"id": "s0", "level": 1, "size": len(paths), "display_name": "测试大簇", "concept_counts": [["Acme", 10]]}],
               "subs": [{"id": "s0/0", "level": 2, "size": len(paths), "root": "s0", "display_name": "测试子簇", "concept_counts": [["Acme", 10]]}],
               "axes": {"version": semantic_axes.VERSION, "status": "ok",
                        "axes": [{"id": "tone", "name": "乐观—悲观", "pos_label": "乐观", "neg_label": "悲观", "mean": 0.0, "std": 0.1, "baseline": {}}],
                        "scores": {"tone": [int(round(self.scores[n["id"]] * semantic_axes.SCALE)) for n in self.notes]},
                        "ym": [n["year"] * 100 + n["month"] if n["date_src"] != "mtime" else 0 for n in self.notes]}}
        graph = {"built": "2026-08-15 00:00", "names": names, "nd": [[1, 0, 0.1, 0.0, 0.0] for _ in names],
                 "ed": [[0, 3, 0.4, 7], [0, 2, 0.3, 7], [2, 3, 0.2, 7], [0, 4, 0.5, 50]], "semantic": sem}
        (self.stage / "graph.json").write_text(json.dumps(graph, ensure_ascii=False), encoding="utf-8")

    def request(self, fail=False):
        calls = []

        def send(body):
            calls.append(body)
            if fail:
                raise RuntimeError("offline")
            items = json.loads(body["messages"][1]["content"])["items"]
            out = []
            for it in items:
                typ, parent, listed = TYPES.get(it["name"], ("other", "", None))
                out.append({"name": it["name"], "type": typ, "parent": parent, "listed": listed})
            return {"choices": [{"message": {"content": json.dumps({"items": out}, ensure_ascii=False)}}], "usage": {"total_tokens": 100}}
        return send, calls

    def run(self, fail=False, cache=None, **kw):
        send, calls = self.request(fail)
        typer = layer.Typer(cache or self.cache, request_fn=send, bundled=None)
        block, roster, data, extra = layer.build(self.stage, cache or self.cache, str(self.vault), typer=typer, today=TODAY,
                                                 companies_config=kw.pop("config", str(self.config)), **kw)
        self.extra = extra
        return block, {e["key"]: e for e in roster}, data, extra["info"], calls


class CompanyLayerTests(unittest.TestCase):
    def expected(self, ids, grain):
        by = {}
        for nid in ids:
            n = self.fx.notes[nid - 1]
            if n["date_src"] == "mtime":
                continue
            ym = n["year"] * 100 + n["month"]
            p = layer.quarter_of(ym) if grain == "quarter" else f"{ym // 100}-{ym % 100:02d}"
            by.setdefault(p, []).append(self.fx.scores[nid] / 0.1)
        return by

    def axis(self, name, scope, grain):
        sem = self.data["g"]["semantic"]
        z = layer.axis_z(sem, sem["axes"]["axes"][0], sem["axes"]["scores"]["tone"])
        members = layer.scope_indices(self.block["notes"][self.k[name]], scope)
        whole = [(i, z[i], 0) for i in members]
        return layer.axis_series(layer.axis_sparse(whole, sem["axes"]["ym"], self.block["months"]), self.block["months"], grain), members, z

    def passages(self, name, **kw):
        fake = FakeEmbed(**kw.pop("embed", {}))
        cache = self.fx.root / name
        block, roster, data, info, _ = self.fx.run(cache=cache, passages=fake.spec(**kw))
        return block, data, fake, cache

    def staged(self):
        stage = Path(tempfile.mkdtemp(dir=self.fx.root))
        for name in ("graph.json", "index.sqlite"):
            shutil.copyfile(self.fx.stage / name, stage / name)
        return stage

    def written(self):
        stage = self.staged()
        send, _ = self.fx.request()
        typer = layer.Typer(self.fx.cache, request_fn=send, bundled=None)
        block, roster, data, extra = layer.build(stage, self.fx.cache, str(self.fx.vault), typer=typer, today=TODAY, companies_config=str(self.fx.config))
        info = extra["info"]
        rows = layer.write_note_sets(stage, roster)
        graph = json.loads((stage / "graph.json").read_text(encoding="utf-8")); graph["companies"] = block
        (stage / "graph.json").write_text(json.dumps(graph, ensure_ascii=False), encoding="utf-8")
        (stage / "待确认公司.txt").write_text(layer.review_text(roster, info, data), encoding="utf-8")
        return stage, rows, brief._load_paths({"graph": stage / "graph.json", "index": stage / "index.sqlite", "revision": None, "generation": None})
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory(dir=os.environ.get("METALAYER_TEST_TMP") or None)
        cls.fx = Fixture(Path(cls.tmp.name) / "fx")
        cls.block, cls.roster, cls.data, cls.info, cls.calls = cls.fx.run()
        cls.k = {r["name"]: i for i, r in enumerate(cls.block["rows"])}

    @classmethod
    def tearDownClass(cls):
        cls.tmp.cleanup()

    # ---------- 名册 ----------


    def test_three_tiers_are_nested_and_title_rule(self):
        for e in self.roster.values():
            self.assertLessEqual(e["sets"]["folder"], e["sets"]["core"])
            self.assertLessEqual(e["sets"]["core"], e["sets"]["all"])
        acme = self.roster["Acme"]["sets"]
        self.assertIn(self.fx.lawsuit, acme["folder"])                        # 目录内的笔记没有链接本公司也算
        self.assertIn(self.fx.title_only, acme["core"])                       # 写法可靠时，别处标题含公司名即算
        self.assertNotIn(self.fx.title_only, acme["folder"])
        self.assertTrue(set(self.fx.passing) <= acme["all"] - acme["core"])    # 行业笔记只是顺带提到
        costly = self.roster["Costly"]
        self.assertEqual(costly["mention_n"], 9)                              # Costly 7 篇 + 代码 COST 2 篇；cost 与 成本 不算
        self.assertFalse(set(self.fx.cost_word) & costly["sets"]["all"])
        self.assertFalse(set(self.fx.cost_cn) & costly["sets"]["all"])
        self.assertTrue(set(self.fx.cost_ticker) <= costly["sets"]["all"])


    # ---------- 类型判断 ----------
    def test_typing_is_cached(self):
        _, _, _, _, calls = self.fx.run()
        self.assertEqual(calls, [])                                           # 第二次全部读缓存
        self.assertTrue((self.fx.cache / "company" / "entity_types.json").is_file())

    def test_typing_failure_keeps_directories_and_registry(self):
        cache = self.fx.root / "cache-offline"
        block, roster, _, _, calls = self.fx.run(fail=True, cache=cache)
        self.assertTrue(calls)
        self.assertEqual(block["stats"]["typing"]["failed"], len(json.loads(calls[0]["messages"][1]["content"])["items"]))
        self.assertIn("Acme", roster)
        self.assertEqual(roster["Globex"]["typed_by"], "registry")             # 判断失败时只认目录与登记
        self.assertNotIn("Initech", roster)


    # ---------- 语义维度：由逐篇的向量分数现算 ----------


    def test_note_sets_are_semantic_indices(self):
        paths = self.data["g"]["semantic"]["paths"]
        for name, e in self.roster.items():
            sets = self.block["notes"][self.k[e["name"]]]
            want = {scope: {self.data["notes"][n]["path"] for n in e["sets"][scope]} for scope in ("folder", "core", "all")}
            for scope in ("folder", "core", "all"):
                got = layer.scope_indices(sets, scope)
                self.assertEqual(got, sorted(got))
                self.assertEqual({paths[i] for i in got}, want[scope], (name, scope))
            self.assertEqual(sum(len(t) for t in sets), len(want["all"]))                 # 三层互不重叠
        self.assertEqual(layer.decode_indices(layer.encode_indices([7, 3, 3000, 12])), [3, 7, 12, 3000])
        self.assertEqual(layer.encode_indices([]), [])

    def test_readings_come_from_note_scores(self):
        k, core = self.k["Acme"], self.roster["Acme"]["sets"]["core"]
        for grain in ("quarter", "month"):
            want = self.expected(core, grain)
            counts = dict(layer.aggregate(self.block["series"][k]["count"], self.block["months"], grain, keys=("folder", "core", "all")))
            self.assertEqual({p: c["core"] for p, c in counts.items()}, {p: len(v) for p, v in want.items()})
            rows, _, _ = self.axis("Acme", "core", grain)
            self.assertEqual([r["period"] for r in rows], sorted(want))
            for r in rows:
                v = want[r["period"]]
                self.assertEqual(r["n"], len(v))
                if len(v) >= 5:
                    self.assertAlmostEqual(r["value"], sum(v) / len(v), delta=0.0006)
                    self.assertLessEqual(r["lo"], r["value"]); self.assertGreaterEqual(r["hi"], r["value"])
                else:
                    self.assertIsNone(r["value"])
        quarters = [r for r in self.axis("Acme", "core", "quarter")[0] if r["value"] is not None]
        self.assertEqual([r["z_history"] is None for r in quarters[:4]], [True, True, True, False])      # 此前满 3 个有效期才给 z
        self.assertEqual(self.block["series"][k]["undated"], [2, 2, 2])                       # 主页笔记与一篇没有日期的照片
        self.assertNotIn("axes", self.block["series"][k])                                      # 读数不预先存，随用随算
        wide, narrow = self.axis("Acme", "core", "quarter")[0], self.axis("Acme", "folder", "quarter")[0]
        self.assertGreater(sum(r["n"] for r in wide), sum(r["n"] for r in narrow))
        self.assertIsNone(self.block["passage"])                                               # 没给取向量的函数：不算提及窗口

    def test_source_baseline_and_missing_vectors(self):
        sem = {"src_names": ["卖方", "日更"], "nodes": [[0, 0, 0, 0, 0, 2026, -1], [0, 0, 0, 0, 1, 2026, -1], [0, 0, 0, 0, 1, 2026, -1], [0, 0, 0, 0, 9, 2026, -1]]}
        meta = {"mean": 0.02, "std": 0.1, "baseline": {"卖方": 0.05}}
        z = layer.axis_z(sem, meta, [1500, 1500, None, 200])
        self.assertAlmostEqual(z[0], (0.15 - 0.05) / 0.1)                       # 有基准的来源扣来源基准
        self.assertAlmostEqual(z[1], (0.15 - 0.02) / 0.1)                       # 没有基准的来源扣全库均值
        self.assertIsNone(z[2])                                                  # 没有向量的笔记没有读数
        self.assertAlmostEqual(z[3], 0.0)
        sparse = layer.axis_sparse([(i, z[i], 0) for i in range(4)], [202601, 202601, 202601, 0], [202512, 202601])
        self.assertEqual((sparse["m"], sparse["n"]), ([1], [2]))                 # 没有读数、日期不可信的都不进统计


    # ---------- 别处提到公司的句子（提及窗口） ----------


    def test_passage_budget_failures_and_resume(self):
        cache = self.fx.root / "cache-budget"
        with unittest.mock.patch.object(cw, "BATCH", 4), unittest.mock.patch.object(cw, "SETTLE_EVERY", 2):
            fake = FakeEmbed(fail_at=(2,))
            block, *_ = self.fx.run(cache=cache, passages=fake.spec(max_tokens=200, workers=1))
            st = block["passage"]["stats"]
            self.assertEqual((st["failed"], st["stopped"]), (1, "budget"))                     # 第 2 批失败后继续；用到 200 tokens 停下
            self.assertEqual(st["tokens"], 200)
            self.assertEqual(st["embedded"], 20); self.assertEqual(st["scored"], 20)           # 成功 5 批各 4 个窗口；失败的那一批没取到
            self.assertEqual(st["pending"], st["pairs"] - st["no_window"] - 20)
            cx = sqlite3.connect(cache / "company" / "passages.sqlite")
            self.assertEqual(cx.execute("SELECT COUNT(*) FROM pairs").fetchone()[0], 20); cx.close()
            fake = FakeEmbed()
            block, *_ = self.fx.run(cache=cache, passages=fake.spec())                        # 下一次构建只取上次没取到的
            st = block["passage"]["stats"]
            self.assertEqual((st["cached"], st["pending"], st["failed"]), (20, 0, 0))
            self.assertEqual(st["embedded"], st["scored"] - 20)
            self.assertEqual(len(fake.texts), st["embedded"])
            broken = FakeEmbed(fail_at=(1, 2, 3))
            block, *_ = self.fx.run(cache=self.fx.root / "cache-down", passages=broken.spec(workers=1))
            self.assertEqual((block["passage"]["stats"]["stopped"], block["passage"]["stats"]["scored"]), ("errors", 0))      # 失败满三次就停，构建照常
            self.assertIsNone(api.passage(block))                                                  # 一句都没取到：读数只有整篇的两种范围
            slow = FakeEmbed()
            block, *_ = self.fx.run(cache=self.fx.root / "cache-slow", passages=slow.spec(max_seconds=0))
            st = block["passage"]["stats"]
            self.assertEqual((st["stopped"], st["requests"], st["scored"]), ("time", 0, 0))      # 时间预算用完：不再发请求
            wide = FakeEmbed()
            block, *_ = self.fx.run(cache=self.fx.root / "cache-wide", passages=wide.spec(workers=3))
            st = block["passage"]["stats"]
            self.assertEqual((st["requests"], st["embedded"], st["pending"], st.get("stopped")), (9, 35, 0, None))      # 35 个窗口、每批 4 个、三个请求并行：结果与逐个取相同
            one = FakeEmbed()
            alone, *_ = self.fx.run(cache=self.fx.root / "cache-one", passages=one.spec(workers=1))
            self.assertEqual(alone["passage"]["rows"], block["passage"]["rows"])


    def test_vector_file_roundtrip(self):
        block, data, _, cache = self.passages("cache-vectors")
        mat, order = self.fx.extra["vectors"]
        P = block["passage"]
        self.assertEqual(len(order), sum(len(r["w"]) for r in P["rows"]))
        self.assertEqual([i for _, i in order], cw.pair_notes(P))
        path = cw.save_vectors(cache, (mat, order), block["built"])
        self.assertTrue(path.name.startswith("pairs-") and path.is_file())
        loaded = cw.load_vectors(cache, block["built"], len(order))
        self.assertEqual(loaded.shape, (len(order), DIM))
        direction = layer.axis_directions(data, cache, "fake-model", None)["tone"]
        scores = [int(round(float(v) * P["scale"])) for v in cw.project(loaded, direction, chunk=5)]
        flat = [v for r in P["rows"] for v in r["tone"]]
        self.assertEqual(scores, flat)                                                          # 向量文件里的向量与算读数时用的是同一份
        self.assertIsNone(cw.load_vectors(cache, block["built"], len(order) + 1))              # 条数对不上这一代数据：不用
        self.assertIsNone(cw.load_vectors(cache, "2020-01-01 00:00", len(order)))
        for stamp in ("2026-08-16 01:00", "2026-08-17 01:00", "2026-08-18 01:00"):
            cw.save_vectors(cache, (mat, order), stamp)
        kept = sorted(x.name for x in (cache / "company").glob("pairs-*.npy"))
        self.assertEqual(kept, sorted(["pairs-202608180100.npy", path.name]))                 # 只留最近两代（文件名里的时间最晚的两个）
        self.assertEqual(len(list((cache / "company").glob("pairs-*.json"))), 2)

    # ---------- 同一期各家公司的对照、长期水平、相关 ----------
    def test_cross_section_rank_and_level(self):
        row = lambda p, v: {"period": p, "n": 9, "value": v, "lo": v, "hi": v, "z_history": None}
        series = [[row("2026Q1", 0.5), row("2026Q2", 0.1)], [row("2026Q1", -0.2), row("2026Q2", None)], [row("2026Q1", 0.3)], [row("2026Q1", 0.3)],
                  [row("2026Q1", 1.0)], [], [row("2026Q1", -1.0), row("2026Q2", 0.4)]]
        ref = layer.cross_section(series)
        self.assertEqual(ref["2026Q1"]["ranked"], [(4, 1.0), (0, 0.5), (2, 0.3), (3, 0.3), (1, -0.2), (6, -1.0)])      # 并列按名册顺序
        self.assertEqual((ref["2026Q1"]["n"], ref["2026Q1"]["median"], ref["2026Q1"]["p25"], ref["2026Q1"]["p75"]), (6, 0.3, -0.075, 0.45))
        self.assertEqual(ref["2026Q2"], {"n": 2, "median": None, "p25": None, "p75": None, "ranked": [(6, 0.4), (0, 0.1)]})     # 不足 5 家不给分位数
        self.assertEqual((layer.rank_in(ref["2026Q1"], 4), layer.rank_in(ref["2026Q1"], 6), layer.rank_in(ref["2026Q1"], 5)), (1, 6, None))
        self.assertEqual((layer.quantile([1.0], .5), layer.quantile([1.0, 3.0], .5), layer.quantile([1.0, 2.0, 4.0], .25)), (1.0, 2.0, 1.5))
        self.assertEqual(layer.level([(0.5, 0.1), (0.3, 0.2), (-0.1, 0.0)]), {"periods": 3, "own": 0.233, "median": 0.1, "gap": 0.133, "above": 2})
        self.assertIsNone(layer.level([(0.5, 0.1), (0.3, 0.2)]))

    def test_correlation_and_chance(self):
        rows = lambda vs: [{"period": f"p{j}", "value": v} for j, v in enumerate(vs)]
        a = [0.1, 0.4, 0.2, 0.5, 0.3, 0.6, 0.2, 0.7, 0.4]
        self.assertEqual(layer.correlate(rows(a), rows([2 * x + 1 for x in a])), (1.0, 9))
        self.assertEqual(layer.correlate(rows(a), rows([-x for x in a])), (-1.0, 9))
        self.assertEqual(layer.correlate(rows(a), rows(a[:7])), (None, 7))                     # 共同的期不足 8 个
        self.assertEqual(layer.correlate(rows(a), rows([0.3] * 9)), (None, 9))                 # 一条是平的：算不出
        holes = [None if j in (1, 5) else x for j, x in enumerate(a + [0.5, 0.1])]
        r, n = layer.correlate(rows(a + [0.5, 0.1]), rows(holes))
        self.assertEqual((r, n), (1.0, 9))
        self.assertAlmostEqual(layer.chance(0.0, 12), 0.5, places=6)
        self.assertAlmostEqual(layer.chance(0.5, 12), 0.0497, places=3)                        # atanh(0.5)·√9 = 1.648，正态单侧尾部
        self.assertAlmostEqual(layer.chance(-0.5, 12), layer.chance(0.5, 12))
        self.assertGreater(layer.chance(0.5, 8), layer.chance(0.5, 30))                        # 期数越多，碰巧越难
        self.assertIsNone(layer.chance(0.5, 3)); self.assertIsNone(layer.chance(None, 12))
        self.assertEqual(layer.by_chance(0.5, [12] * 100), 5.0)
        self.assertEqual([layer.shared_periods(n) for n in (3, 8, 15, 16, 35, 36)], [12, 12, 12, 12, 18, 18])
        series = [rows([0.1, 0.2, None]), rows([0.3, 0.4, 0.5]), rows([0.5, None, 0.7]), rows([0.2, 0.2, 0.2]), rows([0.9, 0.1, None])]
        self.assertEqual(layer.medians(series), {"p0": 0.3})                                   # 只有第一期凑够五条
        self.assertEqual(layer.medians(series, minimum=3), {"p0": 0.3, "p1": 0.2, "p2": 0.5})
        self.assertEqual([r["value"] for r in layer.relative(rows([0.5, 0.4, None, 0.1]), {"p0": 0.3, "p2": 0.1})], [0.2, None, None, None])
        self.assertEqual([layer.standing(*x) for x in ((1, 0.2), (1, 0.21), (4, 2.0), (4, 2.1))], ["solid", "doubt", "doubt", "chance"])


    # ---------- 主页、新材料、常备材料、日报 ----------


    def test_daily_news_groups(self):
        acme = self.block["series"][self.k["Acme"]]
        news = dict(layer.aggregate(acme["news"], self.block["months"], "month", keys=("pos", "neu", "neg")))
        self.assertEqual(news, {"2026-08": {"pos": 1, "neu": 1, "neg": 0}})
        self.assertEqual(acme["news_latest"][0][:2], [20260812, "pos"])
        initech = dict(layer.aggregate(self.block["series"][self.k["Initech"]]["news"], self.block["months"], "month", keys=("pos", "neu", "neg")))
        self.assertEqual(initech, {"2026-08": {"pos": 0, "neu": 0, "neg": 1}})       # [[Initech|Initech Inc]] 也认
        self.assertEqual(self.block["stats"]["news_files"], 1)


    # ---------- 配置 ----------


    # ---------- 写出、读取、撤回 ----------


    def test_discard_removes_both_halves(self):
        stage, _, _ = self.written()
        structure_build.discard_company_layer(stage)
        self.assertNotIn("companies", json.loads((stage / "graph.json").read_text(encoding="utf-8")))
        cx = sqlite3.connect(stage / "index.sqlite")
        self.assertIsNone(cx.execute("SELECT 1 FROM sqlite_master WHERE name='company_notes'").fetchone()); cx.close()
        structure_build.discard_company_layer(stage)                           # 没有可撤的也不报错
        data = brief._load_paths({"graph": stage / "graph.json", "index": stage / "index.sqlite", "revision": None, "generation": None})
        self.assertEqual(data["company_notes"], {})
        with self.assertRaises(api.CompanyError):
            api.dispatch({}, data)


    # ---------- 工具输出 ----------


    # ---------- 页面脚本与 Python 的读数逐值相等 ----------


if __name__ == "__main__":
    unittest.main()
