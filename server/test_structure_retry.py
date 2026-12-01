"""Scheduled structural API failures must not generate a per-minute request storm; nightly builds skip when nothing changed."""
import json
import os
from pathlib import Path
import unittest
import tempfile

import metalayer_server as server
from metalayer_server import StructureRetry


class StructureRetryTests(unittest.TestCase):
    def test_first_failure_blocks_next_scheduler_ticks(self):
        retry = StructureRetry()
        self.assertTrue(retry.ready(1000))
        retry.failed(1000)
        for now in (1060, 1120, 1180, 1240, 1299):
            self.assertFalse(retry.ready(now))
        self.assertTrue(retry.ready(1300))

    def test_repeated_failure_has_bounded_backoff(self):
        retry = StructureRetry()
        now = 1000
        delays = []
        for _ in range(10):
            retry.failed(now)
            delays.append(retry.retry_after - now)
            now = retry.retry_after
        self.assertEqual(delays[:5], [300, 600, 1200, 2400, 3600])
        self.assertEqual(delays[5:], [3600] * 5)

    def test_success_resets_failure_and_next_failure_delay(self):
        retry = StructureRetry()
        retry.failed(1000)
        retry.failed(1300)
        retry.succeeded()
        self.assertEqual((retry.failures, retry.retry_after), (0, 0))
        self.assertTrue(retry.ready(1400))
        retry.failed(1400)
        self.assertEqual(retry.retry_after, 1700)


class NightlySkipAndCallLogTests(unittest.TestCase):
    """0.9.4：夜间重建前判断结构层范围内有没有改动；每次重建把模型调用汇总写进日志。"""
    def vault(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        for rel, text in (("A/n1.md", "one"), ("B/n2.md", "two"), ("Ignored/i.md", "inbox"), ("A/Attachment/x.md", "att"), (".obsidian/w.md", "ws")):
            (root / rel).parent.mkdir(parents=True, exist_ok=True)
            (root / rel).write_text(text, encoding="utf-8")
        cfg = {"vault_path": str(root), "graph": {"exclude": ["**/Attachment/**", "Ignored/**"]},
               "index": {"include": ["**/*.md"], "exclude": ["B/**"]}}
        return root, cfg

    def test_fingerprint_follows_graph_scope_only(self):
        root, cfg = self.vault()
        fp = server.graph_scope_fingerprint(cfg)
        self.assertTrue(fp.startswith("2:"))                                  # A/n1、B/n2；B 只被检索索引排除，仍在结构层范围内
        (root / "Ignored/i.md").write_text("inbox changed", encoding="utf-8")
        (root / "A/Attachment/x.md").write_text("att changed", encoding="utf-8")
        self.assertEqual(server.graph_scope_fingerprint(cfg), fp)
        (root / "B/n2.md").write_text("two changed", encoding="utf-8")
        changed = server.graph_scope_fingerprint(cfg)
        self.assertNotEqual(changed, fp)
        (root / "B/n3.md").write_text("new", encoding="utf-8")
        self.assertTrue(server.graph_scope_fingerprint(cfg).startswith("3:"))
        (root / "B/n3.md").unlink()
        self.assertEqual(server.graph_scope_fingerprint(cfg), changed)

    def test_api_calls_line_is_parsed_and_described(self):
        api = {"requests": 7, "tokens": 900, "link_labels": {"model": 2, "reused": 80, "cache": 10, "refreshed": 1},
               "semantic_labels": {"model": 3, "reused": 190, "cache": 3, "refreshed": 0},
               "pair_summaries": {"called": 1, "cached": 60, "cooling": 2, "failed": 0},
               "company_typing": {"model": 4, "cache": 700, "failed": 0},
               "company_passages": {"requests": 12, "tokens": 56000, "embedded": 300, "cached": 50000, "pending": 40, "stopped": "time"}}
        out = "\n".join(['{"labeling": {"completed": 1}}', json.dumps({"api_calls": api}), '{"published": true}'])
        self.assertEqual(server.parse_api_calls(out), api)
        self.assertIsNone(server.parse_api_calls('{"published": true}'))
        line = server.describe_api_calls(api)
        for part in ("模型请求 7 次", "新 tokens 900", "链接簇命名 调用 2、沿用 80", "语义簇命名 调用 3、沿用 190", "簇对概括 调用 1、复用 60、冷却 2",
                     "公司类型判断 调用 4、已有 700", "公司提及句取向量 请求 12 次、tokens 56000、新取 300 对、缓存 50000 对、待取 40 对（时间到上限，余下的留到下一次）"):
            self.assertIn(part, line)


if __name__ == "__main__":
    unittest.main()
