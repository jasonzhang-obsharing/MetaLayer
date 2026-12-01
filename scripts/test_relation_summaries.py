"""簇对关系的模型概括：输出词表与证据校验、点名必须出自输入、两侧都要交代、单个簇对失败不影响其余、按簇对缓存并在簇名或证据变化时重写。假传输，不触网。"""
import json
import sqlite3
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import relation_summaries as rs
import relations
from cluster_labels import CANONICAL_MODEL, LabelingError
from test_relations import REV, fixture


def response(payload, model=CANONICAL_MODEL):
    return {"id": "req-1", "model": model, "choices": [{"finish_reason": "stop", "message": {"content": payload if isinstance(payload, str) else json.dumps(payload, ensure_ascii=False)}}],
            "usage": {"prompt_tokens": 10, "completion_tokens": 5, "total_tokens": 15}}


def good(input_data, **over):
    a, b = input_data["a"], input_data["b"]
    titles = [e["title"] for e in input_data["evidence"]]
    out = {"relation_type": "技术或产品依赖", "summary": f"{a['name']} 依赖 {b['name']} 的产品，见 {titles[0]}", "evidence": titles[:1], "confidence": "medium"}
    out.update(over)
    return out


class SummaryTests(unittest.TestCase):
    def setUp(self):
        self.saved = (relations.MIN_LEAF_CONCEPTS, rs.MIN_LIFT)
        relations.MIN_LEAF_CONCEPTS = 2
        rs.MIN_LIFT = 0.0                                   # 夹具只有 9 篇笔记，lift 都在 1 附近；门槛另测
        relations._cache.clear()
        self.d = fixture()
        for node in self.d["g"]["hierarchy"]["nodes"]:       # 夹具原名 R0/C0、R0/C1 与概念名 c1 撞字，换成互不重叠的中文簇名
            node["display_name"] = {"r0": "半导体", "r1": "园区资本开支", "r0/c0": "光刻设备", "r0/c1": "存储芯片"}[node["id"]]
        self.calls = []

    def tearDown(self):
        relations.MIN_LEAF_CONCEPTS, rs.MIN_LIFT = self.saved; relations._cache.clear()

    def transport(self, make):
        def call(body):
            input_data = json.loads(body["messages"][1]["content"])
            self.calls.append((input_data, len(body["messages"])))
            return response(make(input_data, len(body["messages"])))
        return call

    def test_top_pairs_shape_and_min_lift(self):
        top = relations.top_pairs(self.d, limit=10)
        self.assertEqual(top["structure_revision"], REV)
        keys = {relations.pair_key(i["a"]["cluster_id"], i["b"]["cluster_id"]) for i in top["items"]}
        self.assertEqual(keys, {"r0/c0|r0/c1", "r0/c0|r1", "r0/c1|r1"} - ({"r0/c1|r1"} if len(keys) == 2 else set()))
        first = top["items"][0]
        self.assertTrue(first["concepts_a"] and first["concepts_b"] and first["evidence"])
        self.assertTrue(all(t in first["_titles"] for t in (e["title"] for e in first["evidence"])))
        self.assertEqual(relations.top_pairs(self.d, limit=10, min_lift=99)["items"], [])
        self.assertEqual(relations.pair_key(f"{REV}:r1", f"{REV}:r0/c0"), "r0/c0|r1")

    def test_valid_outputs_are_written_with_paths_and_cached_per_pair(self):
        cache = Path(self.id().replace(".", "_") + ".sqlite")
        try:
            out = rs.summarize(self.d, pairs=10, cache_path=cache, request_fn=self.transport(lambda i, n: good(i)), workers=2)
            self.assertEqual((out["version"], out["failed"], out["cached"]), (rs.VERSION, 0, 0))
            self.assertEqual(out["summarized"], out["requested"])
            row = out["items"][0]
            self.assertEqual(row["relation_type"], "技术或产品依赖")
            self.assertTrue(row["evidence"][0]["path"].startswith("T/"))
            self.assertEqual(out["usage"]["total_tokens"], 15 * out["requested"])
            sent = self.calls[0][0]
            self.assertEqual(set(sent), {"a", "b", "stats", "evidence"})                # 输入里只有名称、概念、数字和标题
            self.assertNotIn("path", json.dumps(sent))
            n = len(self.calls)
            again = rs.summarize(self.d, pairs=10, cache_path=cache, request_fn=self.transport(lambda i, n: good(i)), workers=2)
            self.assertEqual((len(self.calls), again["cached"]), (n, again["requested"]))   # 第二晚：数字变不变都不重写
            for node in self.d["g"]["hierarchy"]["nodes"]:
                if node["id"] == "r1": node["display_name"] = "RENAMED"
            relations._cache.clear()
            third = rs.summarize(self.d, pairs=10, cache_path=cache, request_fn=self.transport(lambda i, n: good(i)), workers=2)
            self.assertEqual(len(self.calls), n)                                         # 只改了名、成员没变：按成员找到旧概括，不重写
            self.assertGreater(third["matched"], 0)
            self.assertIn("RENAMED", json.dumps([r["b"]["name"] for r in third["items"]] + [r["a"]["name"] for r in third["items"]]))
            import unittest.mock as um
            with um.patch.object(rs, "PAIR_MIN_JACCARD", 1.01):                          # 相当于成员大幅变化：涉及它的簇对重写
                fourth = rs.summarize(self.d, pairs=10, cache_path=cache, request_fn=self.transport(lambda i, n: good(i)), workers=2)
            self.assertEqual(len(self.calls), n)                                         # 上一步已按新名存过，这里按名字直接命中
            for node in self.d["g"]["hierarchy"]["nodes"]:
                if node["id"] == "r1": node["display_name"] = "RENAMED AGAIN"
            relations._cache.clear()
            with um.patch.object(rs, "PAIR_MIN_JACCARD", 1.01):
                fifth = rs.summarize(self.d, pairs=10, cache_path=cache, request_fn=self.transport(lambda i, n: good(i)), workers=2)
            self.assertGreater(len(self.calls), n)
            self.assertLess(fifth["cached"], fifth["requested"])
        finally:
            cache.unlink(missing_ok=True)

    def _sign(self, suffix=""):
        for node in self.d["g"]["hierarchy"]["nodes"]:                # 模拟已命名的簇：名称来自哪次调用
            node["label_request_signature"] = (node["id"].replace("/", "") + suffix).encode().hex().ljust(64, "0")[:64]
        relations._cache.clear()

    def test_cache_follows_name_origin_and_migrates_old_keys(self):
        """簇对按两侧名称来源缓存；编号换了而名称来源没变时照样复用；旧版按编号存的概括迁移过来不重写。"""
        cache = Path(self.id().replace(".", "_") + ".sqlite")
        try:
            first = rs.summarize(self.d, pairs=10, cache_path=cache, request_fn=self.transport(lambda i, n: good(i)))
            n = len(self.calls)
            self._sign()
            migrated = rs.summarize(self.d, pairs=10, cache_path=cache, request_fn=self.transport(lambda i, n: good(i)))
            self.assertEqual((len(self.calls), migrated["cached"], migrated["called"]), (n, first["requested"], 0))
            anchors = rs._name_anchors(self.d)
            self.assertTrue(all(rs.stable_pair_key(anchors, r["a"]["cluster_id"], r["b"]["cluster_id"]).startswith("name:") for r in migrated["items"]))
            with sqlite3.connect(cache) as db:
                keys = {k for (k,) in db.execute("SELECT pair_key FROM relation_summaries_v2")}
            self.assertTrue(any(k.startswith("name:") for k in keys))
            self._sign("-renamed")                                         # 簇被重新命名、成员没变：按成员沿用旧概括
            for node in self.d["g"]["hierarchy"]["nodes"]:
                if node["id"] == "r1": node["display_name"] = "园区资本开支计划"
            relations._cache.clear()
            renamed = rs.summarize(self.d, pairs=10, cache_path=cache, request_fn=self.transport(lambda i, n: good(i)))
            self.assertEqual(len(self.calls), n)
            self.assertGreater(renamed["matched"], 0)
            with sqlite3.connect(cache) as db:                              # 沿用时保留原写作时间，30 天到期不会被推迟
                created = {c for (c,) in db.execute("SELECT created FROM relation_summaries_v2")}
            self.assertEqual(len({round(c, -3) for c in created}), 1)
        finally:
            cache.unlink(missing_ok=True)

    def test_failed_pairs_cool_down_for_seven_days(self):
        cache = Path(self.id().replace(".", "_") + ".sqlite")
        try:
            bad = self.transport(lambda i, n: good(i, relation_type="互补"))
            first = rs.summarize(self.d, pairs=10, cache_path=cache, request_fn=bad, now=1_000_000)
            self.assertEqual(first["failed"], first["requested"])
            n = len(self.calls)
            cooled = rs.summarize(self.d, pairs=10, cache_path=cache, request_fn=bad, now=1_000_000 + 3 * 86400)
            self.assertEqual((len(self.calls), cooled["cooling"], cooled["called"], cooled["failed"]), (n, first["requested"], 0, 0))
            self.assertEqual(cooled["summarized"], 0)
            later = rs.summarize(self.d, pairs=10, cache_path=cache, request_fn=self.transport(lambda i, n: good(i)), now=1_000_000 + 8 * 86400)
            self.assertEqual((later["cooling"], later["summarized"]), (0, later["requested"]))
            again = rs.summarize(self.d, pairs=10, cache_path=cache, request_fn=bad, now=1_000_000 + 9 * 86400)
            self.assertEqual((again["cached"], again["cooling"]), (again["requested"], 0))  # 成功后失败记录清除
        finally:
            cache.unlink(missing_ok=True)

    def test_member_match_uses_both_sides_and_the_original_baseline(self):
        cache = rs.Cache(None)
        a, b = {f"a{i}" for i in range(10)}, {f"b{i}" for i in range(10)}
        result = {"relation_type": "不明", "summary": "标题不足以判断", "evidence": [], "confidence": "low"}
        cache.put("k1", "pol", ["A", "B"], result, now=1000)
        cache.put_sides("k1", "pol", a, b)
        found = cache.match_members("pol", (a - {"a0", "a1"}) | {"x"}, b, set(), now=2000)          # 一侧 8/11 重合，另一侧不变
        self.assertIsNotNone(found)
        self.assertEqual((found[1], found[2]), (1000, (a, b)))
        self.assertIsNotNone(cache.match_members("pol", b, a, set(), now=2000))                     # 方向相反也算同一对
        cache._candidates = None
        self.assertIsNone(cache.match_members("pol", {f"z{i}" for i in range(10)}, b, set(), now=2000))
        cache._candidates = None
        self.assertIsNone(cache.match_members("pol", a, b, set(), now=1000 + 31 * 86400))           # 满 30 天不沿用

    def test_request_count_includes_retries(self):
        out = rs.summarize(self.d, pairs=1, request_fn=self.transport(lambda i, n: good(i, relation_type="互补")))
        self.assertEqual((out["called"], out["requests"], out["failed"]), (1, 2, 1))

    def test_grounding_rules_reject_then_retry(self):
        def make(i, n):
            if n == 2:                                                                    # 第一次：点名了输入里没有的公司
                return good(i, summary=f"{i['a']['name']} 依赖 {i['b']['name']} 与 UnseenCo 的产品")
            return good(i)
        out = rs.summarize(self.d, pairs=1, request_fn=self.transport(make))
        self.assertEqual((out["summarized"], out["failed"]), (1, 0))
        self.assertEqual([n for _, n in self.calls], [2, 3])                              # 第二次请求带上了失败原因

    def test_names_must_come_from_cluster_names_or_cited_titles(self):
        item = {"a": {"name": "设备生产", "representative_concepts": ["GPU", "Kit"], "concepts_in_bridge_notes": ["WLAB"]},
                "b": {"name": "园区", "representative_concepts": ["SampleCo"], "concepts_in_bridge_notes": []},
                "evidence": [{"title": "SampleCo - Kitv7 Aldertree 发布与 ABC/XYZ 供给 - 20260401"}, {"title": "示例园区支出观察"}]}
        ok = {"relation_type": "上下游供需", "summary": "ABC/XYZ 供给与 Kitv7 Aldertree 决定园区的设备生产", "evidence": [item["evidence"][0]["title"]], "confidence": "medium"}
        self.assertIs(rs.check_grounding(ok, item), ok)                                   # 斜杠连写按两个词分别核对，且都在标题里
        for bad, code in ((ok["summary"].replace("Kitv7 Aldertree", "Kit v5p"), "ungrounded_names"),      # 代次写错：v5p 不在标题里
                          ("WLAB 评测把设备生产与园区连在一起，见 Aldertree", "ungrounded_names"),        # 只在概念列表里出现的名字不算
                          ("设备生产与园区在共同因素驱动下被一并讨论", "not_specific"),                  # 与所引标题没有具体重合
                          ("Aldertree 发布利好园区的设备生产，目标价上调", "rating_words")):
            with self.subTest(code):
                with self.assertRaises(LabelingError) as ctx: rs.check_grounding({**ok, "summary": bad}, item)
                self.assertIn(code, str(ctx.exception))
        weak = {"relation_type": "不明", "summary": "标题不足以判断这两个主题的关系", "evidence": [], "confidence": "low"}
        self.assertIs(rs.check_grounding(weak, item), weak)

    def test_bad_outputs_are_dropped_without_failing_the_run(self):
        cases = {"vocabulary": lambda i, n: good(i, relation_type="互补"), "long": lambda i, n: good(i, summary=i["a"]["name"] + i["b"]["name"] + "长" * 60),
                 "evidence": lambda i, n: good(i, evidence=["不存在的标题"]), "no_evidence": lambda i, n: good(i, evidence=[]),
                 "one_side": lambda i, n: good(i, summary=f"只提到 {i['a']['name']}"),
                 "needs_two": lambda i, n: good(i, relation_type="分析框架共用"), "not_json": lambda i, n: "不是 JSON"}
        for name, make in cases.items():
            with self.subTest(name):
                out = rs.summarize(self.d, pairs=1, request_fn=self.transport(make))
                self.assertEqual((out["summarized"], out["failed"]), (0, 1))
                self.assertNotIn("summary", out["items"][0])
                self.assertIn("bridge_notes", out["items"][0])                            # 定量部分照常保留
        weak = rs.summarize(self.d, pairs=1, request_fn=self.transport(lambda i, n: good(i, relation_type="不明", summary="标题不足以判断", evidence=[], confidence="low")))
        self.assertEqual(weak["summarized"], 1)

    def test_provider_identity_and_transport_errors(self):
        out = rs.summarize(self.d, pairs=1, request_fn=lambda body: response(good(json.loads(body["messages"][1]["content"])), model="other/model"))
        self.assertEqual(out["failed"], 1)
        def boom(body): raise LabelingError("label_provider_http_429")
        out = rs.summarize(self.d, pairs=2, request_fn=boom)
        self.assertEqual((out["summarized"], out["failed"]), (0, out["requested"]))
        self.assertIn("label_provider_http_429_after_2_attempts", out["errors"])

    def test_lookup_and_attach_to_relations(self):
        out = rs.summarize(self.d, pairs=10, request_fn=self.transport(lambda i, n: good(i)))
        self.d["g"]["pair_summaries"] = out
        hit = rs.lookup(self.d["g"], f"{REV}:r1", f"{REV}:r0/c0")
        self.assertEqual(hit["key"], "r0/c0|r1")
        r = relations.attach_summaries(self.d, relations.relations_for(self.d, f"{REV}:r0/c0"))
        with_summary = [it for it in r["items"] if it.get("model_summary")]
        self.assertTrue(with_summary)
        self.assertIn("模型概括【技术或产品依赖·medium】", relations.render(r))
        self.assertIn("光刻设备 依赖", relations.render(r))
        listing = relations.summaries(self.d, limit=5)
        self.assertEqual(listing["total"], out["summarized"])
        self.assertIn("簇对关系的模型概括", relations.render_summaries(listing))
        self.assertEqual(relations.summaries(self.d, relation_type="竞争或替代")["total"], 0)
        del self.d["g"]["pair_summaries"]
        with self.assertRaises(Exception): relations.summaries(self.d)


if __name__ == "__main__":
    unittest.main()
