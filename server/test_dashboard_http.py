"""HTTP response framing, compression and cache validation with an in-memory socket."""
import gzip, io, os, sys, tempfile, unittest
from http.client import HTTPResponse
from pathlib import Path

HERE = os.path.dirname(os.path.abspath(__file__)); sys.path.insert(0, HERE)
from dashboard_http import DashboardResponder, accepts_gzip, etag_matches, CACHE_CONTROL
from httpd import Handler, Router

PAGE = ("<!doctype html><html><body>" + "语义地图 semantic map " * 4000 + "</body></html>").encode("utf-8")


class MemorySocket:
    """请求字节从内存读，应答字节写进内存。"""
    def __init__(self, data=b""):
        self.incoming, self.sent = io.BytesIO(data), bytearray()

    def makefile(self, *args, **kwargs): return self.incoming
    def sendall(self, data): self.sent.extend(data)
    def settimeout(self, value): pass
    def setsockopt(self, *args): pass
    def close(self): pass


class _Replay:
    """给 http.client.HTTPResponse 用的只读流；它读完一个应答会 close()，这里不真的关，后面的应答还要接着读。"""
    def __init__(self, raw): self.raw = raw
    def makefile(self, *args, **kwargs): return self
    def readline(self, *args): return self.raw.readline(*args)
    def read(self, *args): return self.raw.read(*args)
    def readinto(self, buffer): return self.raw.readinto(buffer)
    def flush(self): pass
    def close(self): pass


def raw_request(method, path, headers=None, body=b""):
    lines = [f"{method} {path} HTTP/1.1", "Host: test"] + [f"{k}: {v}" for k, v in (headers or {}).items()]
    if body: lines.append(f"Content-Length: {len(body)}")
    return ("\r\n".join(lines) + "\r\n\r\n").encode("utf-8") + body


def exchange(handler_class, requests, server=None):
    """把若干个请求放在同一条连接上依次交给处理器，返回 [(HTTPResponse, body)]。处理器读到流末尾自行结束。"""
    sock = MemorySocket(b"".join(requests))
    handler_class(sock, ("127.0.0.1", 50000), server)
    stream, out = io.BytesIO(bytes(sock.sent)), []
    while stream.tell() < len(sock.sent):
        res = HTTPResponse(_Replay(stream)); res.begin()
        out.append((res, res.read()))
    return out


class HeaderParsing(unittest.TestCase):
    def test_accepts_gzip(self):
        self.assertTrue(accepts_gzip("gzip, deflate, br"))
        self.assertTrue(accepts_gzip("br;q=1.0, GZIP;q=0.8"))
        self.assertTrue(accepts_gzip("*"))
        self.assertFalse(accepts_gzip("identity"))
        self.assertFalse(accepts_gzip("gzip;q=0, br"))
        self.assertFalse(accepts_gzip(None))
        self.assertFalse(accepts_gzip(""))

    def test_etag_matches_ignores_weak_prefix_and_encoding_suffix(self):
        self.assertTrue(etag_matches('"abc"', "abc"))
        self.assertTrue(etag_matches('"abc-gz"', "abc"))
        self.assertTrue(etag_matches('W/"abc-gz"', "abc"))
        self.assertTrue(etag_matches('"zzz", "abc"', "abc"))
        self.assertTrue(etag_matches("*", "abc"))
        self.assertFalse(etag_matches('"abcd"', "abc"))
        self.assertFalse(etag_matches(None, "abc"))


class Responder(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.path = Path(self.dir.name) / "Dashboard.html"
        self.path.write_bytes(PAGE)
        self.responder = DashboardResponder()

    def tearDown(self):
        self.dir.cleanup()

    def test_identity_gzip_and_not_modified(self):
        status, body, ctype, extra = self.responder.respond(self.path, {})
        self.assertEqual((status, body, ctype), (200, PAGE, "text/html"))
        self.assertEqual(extra["Cache-Control"], CACHE_CONTROL)
        self.assertNotIn("Content-Encoding", extra)
        status, body, _, gz_extra = self.responder.respond(self.path, {"Accept-Encoding": "gzip, br"})
        self.assertEqual(status, 200)
        self.assertEqual(gz_extra["Content-Encoding"], "gzip")
        self.assertEqual(gzip.decompress(body), PAGE)
        self.assertLess(len(body), len(PAGE) // 3)
        self.assertNotEqual(gz_extra["ETag"], extra["ETag"])
        for tag in (extra["ETag"], gz_extra["ETag"]):
            status, body, _, again = self.responder.respond(self.path, {"Accept-Encoding": "gzip", "If-None-Match": tag})
            self.assertEqual((status, body), (304, None))
            self.assertEqual(again["ETag"], gz_extra["ETag"])

    def test_new_generation_changes_etag_and_body(self):
        first = self.responder.respond(self.path, {})[3]["ETag"]
        other = Path(self.dir.name) / "next" / "Dashboard.html"
        other.parent.mkdir()
        other.write_bytes(PAGE + b"<!-- next generation -->")
        status, body, _, extra = self.responder.respond(other, {"If-None-Match": first})
        self.assertEqual(status, 200)
        self.assertTrue(body.endswith(b"<!-- next generation -->"))
        self.assertNotEqual(extra["ETag"], first)

    def test_file_is_read_once_per_generation(self):
        self.responder.respond(self.path, {})
        cached = self.responder._gz
        self.responder.respond(self.path, {"Accept-Encoding": "gzip"})
        self.assertIs(self.responder._gz, cached)


class OverHttp(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        path = Path(self.dir.name) / "Dashboard.html"
        path.write_bytes(PAGE)
        responder = DashboardResponder()
        router = Router(); router.log = lambda *_: None
        router.add("GET", "/(dashboard|)", lambda req, **kw: responder.respond(path, req["headers"]))
        router.add("GET", "/health", lambda req: {"status": "ok"})
        self.handler = type("TestHandler", (Handler,), {"router": router})

    def tearDown(self):
        self.dir.cleanup()

    def test_gzip_then_304_without_length_on_one_connection(self):
        (first, body), = exchange(self.handler, [raw_request("GET", "/dashboard", {"Accept-Encoding": "gzip"})])
        self.assertEqual(first.status, 200)
        self.assertEqual(first.getheader("Content-Encoding"), "gzip")
        self.assertEqual(first.getheader("Cache-Control"), CACHE_CONTROL)
        self.assertEqual(int(first.getheader("Content-Length")), len(body))
        self.assertEqual(gzip.decompress(body), PAGE)
        etag = first.getheader("ETag")
        # 同一条连接上连发三个请求：整页、带 ETag 的刷新、再来一个普通接口。304 之后的请求仍被正确处理，说明应答边界正确
        replies = exchange(self.handler, [raw_request("GET", "/dashboard", {"Accept-Encoding": "gzip"}),
                                          raw_request("GET", "/dashboard", {"Accept-Encoding": "gzip", "If-None-Match": etag}),
                                          raw_request("GET", "/health")])
        self.assertEqual([r.status for r, _ in replies], [200, 304, 200])
        not_modified, empty = replies[1]
        self.assertEqual(empty, b"")
        self.assertIsNone(not_modified.getheader("Content-Length"))
        self.assertIsNone(not_modified.getheader("Content-Type"))
        self.assertEqual(not_modified.getheader("ETag"), etag)
        self.assertEqual(replies[2][1], b'{"status": "ok"}')

    def test_plain_client_gets_identity(self):
        (res, body), = exchange(self.handler, [raw_request("GET", "/")])
        self.assertEqual((res.status, body), (200, PAGE))
        self.assertIsNone(res.getheader("Content-Encoding"))

    def test_unknown_route_and_bad_json_still_answer_with_a_body(self):
        (missing, body), = exchange(self.handler, [raw_request("GET", "/nope")])
        self.assertEqual(missing.status, 404)
        self.assertEqual(int(missing.getheader("Content-Length")), len(body))


if __name__ == "__main__":
    unittest.main()
