"""Offline API contract tests: no embedding calls, service writes, or disk fixtures."""
import json
import sqlite3
import unittest
from types import SimpleNamespace
from unittest.mock import Mock

from mcp_http import McpTools, parse_date_bounds, register as register_mcp
from miyo_api import register as register_miyo


class Router:
    def __init__(self): self.routes = {}
    def add(self, method, path, handler): self.routes[method, path] = handler


class SearchApiTests(unittest.TestCase):
    def setUp(self):
        self.cx = sqlite3.connect(":memory:")
        self.cx.execute("CREATE TABLE notes (path TEXT, title TEXT, mtime REAL, size INTEGER, chunk_count INTEGER, indexed_at REAL)")
        self.day, self.next_day = parse_date_bounds("2026-09-14", "2026-09-14")
        self.cx.executemany("INSERT INTO notes VALUES (?, ?, ?, 1, 1, 0)", [
            ("A/first.md", "first", self.day),
            ("A/last.md", "last", self.next_day - 0.001),
            ("A/next.md", "next", self.next_day),
        ])
        self.result = {"results": [{"path": "A/first.md", "title": "first", "mtime": self.day,
            "file_name": "first.md", "chunk_index": 0, "total_chunks": 1,
            "nchars": 3, "chunk_text": "one", "snippet": "one", "chunk_id": "stable-id",
            "start": 0, "end": 3, "score": 0.8, "fused": 0.8, "how": "vector"}],
            "timing": {}, "terms": ["one"], "query_count": 2, "rerank_applied": False,
            "errors": [], "graph": {"enabled": False}}
        self.rt = SimpleNamespace(search=Mock(return_value=self.result), note_text=Mock(return_value="one\ntwo\nthree"))
        self.ctx = {"cfg": {"folder_name": "Vault", "vault_path": "/vault", "embedding": {"model": "fake"}},
                    "retriever": self.rt, "store": SimpleNamespace(cx=self.cx), "indexer": None,
                    "status_fn": lambda: {}}
        self.mcp = McpTools(self.ctx)
        self.router = Router()
        register_miyo(self.router, self.ctx)

    def tearDown(self): self.cx.close()

    def request(self, method, path, body=None, query=None):
        return self.router.routes[method, path]({"body": body, "query": query or {}, "headers": {}})

    def test_dates_are_utc_and_strict(self):
        self.assertEqual(self.day, 1789344000)
        self.assertEqual(self.next_day - self.day, 86400)
        for value in ["2026-9-14", "2026-02-30", "2026-09-14T00:00:00Z", "bad"]:
            with self.assertRaises(ValueError): parse_date_bounds(value)
        with self.assertRaises(ValueError): parse_date_bounds("2026-09-15", "2026-09-14")

    def test_mcp_forwards_filters_and_multiround_controls(self):
        result = self.mcp.call("search", {"query": "question", "path": "Vault/A", "mtime_after": "2026-09-14",
            "mtime_before": "2026-09-14", "variants": ["alternative"], "exclude_paths": ["Vault/B.md"],
            "seen_chunk_ids": ["seen"], "graph": True, "max_chars": 2000, "format": "json"})
        self.assertIs(result, self.result)
        kw = self.rt.search.call_args.kwargs
        self.assertEqual(kw["path_prefix"], "A")
        self.assertEqual((kw["mtime_after"], kw["mtime_before"]), (self.day, self.next_day))
        self.assertEqual(kw["variants"], ["alternative"])
        self.assertEqual(kw["exclude_paths"], ["B.md"])
        self.assertEqual(kw["seen_chunk_ids"], ["seen"])
        self.assertTrue(kw["graph"])
        self.assertEqual(kw["max_chars"], 2000)

    def test_mcp_json_has_structured_content_and_text_exposes_identity(self):
        router = Router()
        register_mcp(router, self.ctx)
        response = router.routes["POST", "/mcp"]({"headers": {}, "body": {
            "jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {
                "name": "search", "arguments": {"query": "q", "format": "json"}}}})
        result = response[1]["result"]
        self.assertEqual(result["structuredContent"], self.result)
        self.assertEqual(json.loads(result["content"][0]["text"]), self.result)
        text = self.mcp.call("search", {"query": "q"})
        self.assertIn("chunk_id=stable-id", text)
        self.assertIn("start=0 end=3", text)

    def test_mcp_invalid_date_fails_before_search(self):
        with self.assertRaises(ValueError): self.mcp.call("search", {"query": "q", "mtime_after": "nonsense"})
        self.rt.search.assert_not_called()

    def test_miyo_top_level_and_object_filters_are_equivalent(self):
        options = {"path": "Vault/A", "mtime_after": "2026-09-14", "mtime_before": "2026-09-14", "variants": ["alt"]}
        first = self.request("POST", "/v0/search", {"query": "q", **options})
        kwargs = self.rt.search.call_args.kwargs
        second = self.request("POST", "/v0/search", {"query": "q", "filters": options})
        self.assertEqual(self.rt.search.call_args.kwargs, kwargs)
        self.assertEqual(kwargs["mtime_before"], self.next_day)
        self.assertEqual(first["results"], second["results"])
        self.assertEqual(first["results"][0]["chunk_id"], "stable-id")
        self.assertEqual(first["query_count"], 2)

    def test_miyo_rejects_unknown_conflicting_and_invalid_filters(self):
        for body in [{"filters": {"tags": ["unknown"]}}, {"mtime_after": "bad"},
                     {"path": "A", "filters": {"path": "B"}},
                     {"filters": [{"field": "path", "operator": "contains", "value": "A"}]}]:
            result = self.request("POST", "/v0/search", {"query": "q", **body})
            self.assertEqual(result[0], 400)
        self.rt.search.assert_not_called()

    def test_legacy_explicit_filters_are_preserved(self):
        self.request("POST", "/v0/search", {"query": "q", "filters": [{"field": "path", "value": "Vault/A", "operator": "prefix"}]})
        self.assertEqual(self.rt.search.call_args.kwargs["path_prefix"], "A")

    def test_date_boundaries_apply_to_both_file_apis(self):
        query = {"mtime_after": "2026-09-14", "mtime_before": "2026-09-14"}
        text = self.mcp.call("list_files", query)
        self.assertIn("first.md", text)
        self.assertIn("last.md", text)
        self.assertNotIn("next.md", text)
        result = self.request("GET", "/v0/folder/files", query=query)
        self.assertEqual(result["total"], 2)
        result = self.request("GET", "/v0/folder/files", query={"mtime_after": str(self.day * 1000)})
        self.assertEqual(result["total"], 3)

    def test_paging_is_optional_zero_based_and_line_preserving(self):
        self.assertEqual(self.mcp.call("read_file", {"path": "A.md"}), "one\ntwo\nthree")
        self.assertEqual(self.mcp.call("read_file", {"path": "A.md", "offset": 1, "limit": 1}), "two\n")
        self.assertEqual(self.mcp.call("read_file", {"path": "A.md", "limit": 0}), "")
        result = self.request("GET", "/v0/file/content", query={"path": "A.md", "offset": "1", "limit": "1"})
        self.assertEqual(result["content"], "two\n")
        self.assertEqual(self.request("GET", "/v0/file/content", query={"path": "A.md", "offset": "-1"})[0], 400)

    def test_file_api_prefixes_treat_underscore_as_literal(self):
        self.cx.executemany("INSERT INTO notes VALUES (?, ?, 0, 1, 1, 0)", [
            ("A_B/yes.md", "yes"), ("AXB/no.md", "no")])
        text = self.mcp.call("list_files", {"path": "Vault/A_B"})
        self.assertIn("yes.md", text)
        self.assertNotIn("no.md", text)
        result = self.request("GET", "/v0/folder/files", query={"file_path": "Vault/A_B"})
        self.assertEqual(result["total"], 1)


if __name__ == "__main__": unittest.main()
