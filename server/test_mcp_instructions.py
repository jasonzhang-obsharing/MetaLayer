"""连接时下发的工具选择说明与工具自带说明：initialize 返回 instructions；说明里点到的每个工具都真实存在、每个工具都被点到；
面向 agent 的文字里没有版本号一类的改动痕迹；relations 的说明开头先讲它回答的两类问题。内存里直接调用路由，不监听端口、不联网。"""
import re
import sys
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))

import mcp_http                                                     # noqa: E402
from httpd import Router                                            # noqa: E402

TRACE = re.compile(r"v\d\b|\d+\.\d+\.\d+|新增(?:工具|参数|功能|了)|升级后|旧版|第.批")      # “新增和消失的段落”是内容含义，不算


class InstructionsTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        ctx = {"cfg": {"folder_name": "Vault", "vault_path": "/vault"}, "retriever": SimpleNamespace(search=Mock()), "store": SimpleNamespace(cx=None),
               "indexer": None, "status_fn": lambda: {}, "axis": None}
        router = Router(); router.log = lambda *_: None
        mcp_http.register(router, ctx, log=lambda *_: None)
        cls.post = staticmethod(router.match("POST", "/mcp")[0])

    def rpc(self, method, params=None):
        out = self.post({"body": {"jsonrpc": "2.0", "id": 1, "method": method, "params": params or {}}, "headers": {}})
        self.assertEqual(out[0], 200)
        return out[1]["result"]

    def test_initialize_returns_instructions(self):
        result = self.rpc("initialize", {"protocolVersion": "2025-03-26"})
        self.assertEqual(result["serverInfo"]["name"], "metalayer")
        text = result["instructions"]
        self.assertIsInstance(text, str)
        self.assertLessEqual(len(text), 700)                       # 每个会话都会带上，控制长度
        self.assertIn("结论回到正文核对", text)

    def test_instructions_name_every_tool_that_exists(self):
        names = {t["name"] for t in self.rpc("tools/list")["tools"]}
        text = self.rpc("initialize")["instructions"]
        mentioned = set(re.findall(r"\b(search|timeline|brief|clusters|cluster|neighbors|relations|related|evolve|audit|company|rank|read_file|list_files|status)\b", text))
        self.assertFalse(mentioned - names, f"instructions mention unknown tools: {mentioned - names}")
        for tool in ("search", "timeline", "brief", "clusters", "cluster", "neighbors", "relations", "related", "evolve", "audit", "company", "rank"):
            self.assertIn(tool, mentioned)
        for param in ("mode", "date_after", "date_before", "path", "cluster_id", "rising", "summaries", "view"):
            self.assertIn(param, text)
        by = {t["name"]: t for t in self.rpc("tools/list")["tools"]}
        self.assertIn("mode", by["search"]["inputSchema"]["properties"])
        for param in ("path", "cluster_id", "rising", "summaries"):
            self.assertIn(param, by["relations"]["inputSchema"]["properties"])

    def test_agent_facing_text_has_no_change_markers(self):
        self.assertIsNone(TRACE.search(self.rpc("initialize")["instructions"]))
        for tool in self.rpc("tools/list")["tools"]:
            hit = TRACE.search(tool["description"])
            self.assertIsNone(hit, f"{tool['name']}: {hit.group(0) if hit else ''}")

    def test_relations_description_leads_with_the_two_questions(self):
        by = {t["name"]: t for t in self.rpc("tools/list")["tools"]}
        head = by["relations"]["description"][:120]
        self.assertIn("两个主题", head)
        self.assertIn("一篇笔记", head)


if __name__ == "__main__":
    unittest.main()
