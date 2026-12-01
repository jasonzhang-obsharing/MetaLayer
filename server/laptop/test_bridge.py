"""Offline coverage for payload translation and request routing. No ports or services needed."""
import io
import json
import unittest
from email.message import Message
from types import SimpleNamespace

from metalayer_forwarder import Handler, check_endpoint, map_fields


class BridgeCase(unittest.TestCase):
    def call(self, target, path="/mcp", method="POST", headers=None, data=None, split=False):
        received = []
        config = {"local_folder": "Local", "remote_folder": "Remote", "split_routing": split}
        def send(method, path, raw, headers, miyo):
            received.append((method, path, raw, headers, miyo))
            return 200, {"Content-Type": "application/json"}, json.dumps(target).encode()
        raw = json.dumps(data).encode() if data is not None else b''
        h = object.__new__(Handler)
        h.command, h.path, h.rfile, h.headers = method, path, io.BytesIO(raw), Message()
        for k, v in {"Host": "127.0.0.1:8181", "Content-Length": str(len(raw)),
                     **(headers or {})}.items():
            h.headers[k] = v
        h.connection = SimpleNamespace(settimeout=lambda _: None)
        h.server = SimpleNamespace(settings=config, server_port=8181, token="fixture", miyo=split, request_upstream=send)
        result = {}
        h.reply = lambda status, data, headers=None: result.update(status=status, data=data)
        h.dispatch()
        return received, result

    def test_mcp_keeps_content_and_maps_path_fields(self):
        calls, result = self.call({"path": "Remote/a.md", "content": "Remote/a.md"}, data={"query": "Local/a.md"})
        self.assertEqual(json.loads(result["data"]), {"path": "Local/a.md", "content": "Remote/a.md"})
        self.assertEqual(calls[0][3]["Authorization"], "Bearer fixture")
        self.assertEqual(json.loads(calls[0][2]), {"query": "Local/a.md"})

    def test_recommendations_use_typed_query_and_raw_score(self):
        answer = {"results": [{"path": "Remote/b.md", "score": 1.0, "metadata": {"cosine": .25}}]}
        calls, result = self.call(answer, "/v0/recommend", data={"draft": "Example query"})
        self.assertEqual(calls[0][1], "/v0/search")
        self.assertEqual(json.loads(calls[0][2])["query"], "Example query")
        self.assertEqual(result["data"]["results"][0]["score"], .25)
        self.assertEqual(result["data"]["results"][0]["path"], "Local/b.md")

    def test_miyo_route_does_not_inject_metalayer_credentials(self):
        calls, _ = self.call({}, "/v0/search", data={"query": "anything"}, split=True)
        self.assertTrue(calls[0][4])
        self.assertNotIn("Authorization", calls[0][3])

    def test_unlisted_and_cross_origin_requests_stop_locally(self):
        for path, headers in (("/admin", {}), ("/mcp", {"Host": "outside.example"}),
                              ("/mcp", {"Origin": "https://outside.example"})):
            with self.subTest(path=path, headers=headers):
                calls, result = self.call({}, path, headers=headers)
                self.assertFalse(calls)
                self.assertEqual(result["status"], 403)

    def test_transport(self):
        self.assertEqual(check_endpoint("https://api.example").scheme, "https")
        with self.assertRaises(ValueError):
            check_endpoint("http://api.example")
        with self.assertRaises(ValueError):
            check_endpoint("https://api.example/private")

    def test_file_prefix_mapping(self):
        self.assertEqual(map_fields({"file_paths": ["local/a.md"], "query": "local/a.md"}, "local", "remote"),
                         {"file_paths": ["remote/a.md"], "query": "local/a.md"})


if __name__ == "__main__":
    unittest.main()
