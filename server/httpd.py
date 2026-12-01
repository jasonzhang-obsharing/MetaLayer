"""最小 HTTP 路由（标准库 ThreadingHTTPServer）。JSON 进出，Bearer 可选，线程安全交给各处理器自己的锁。"""
import json, re, threading, time, traceback
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlsplit, parse_qsl


class Router:
    def __init__(self):
        self.routes = []          # (method, regex, handler)
        self.token = None
        self.protected = ("/",)           # 全部路由都校验 Bearer，只豁免健康接口；Copilot 的请求由笔记本侧转发桥注入 token
        self.public = ("/health", "/v0/health")
        self.log = print

    def add(self, method, pattern, fn):
        self.routes.append((method, re.compile("^" + pattern + "$"), fn))

    def match(self, method, path):
        for m, rx, fn in self.routes:
            if m == method:
                mm = rx.match(path)
                if mm: return fn, mm.groupdict()
        return None, None


class Handler(BaseHTTPRequestHandler):
    router: Router = None
    protocol_version = "HTTP/1.1"

    def log_message(self, fmt, *args):
        pass

    def _send(self, status, body=None, ctype="application/json", extra=None):
        data = b"" if body is None else (body if isinstance(body, bytes) else json.dumps(body, ensure_ascii=False).encode("utf-8"))
        self.send_response(status)
        if status in (204, 304):
            data = b""                # 无正文的状态不发 Content-Length：304 带 0 长度会被部分缓存当成正文长度
        else:
            self.send_header("Content-Type", ctype + ("; charset=utf-8" if ctype.startswith(("application/json", "text/")) else ""))
            self.send_header("Content-Length", str(len(data)))
        for k, v in (extra or {}).items(): self.send_header(k, v)
        self.end_headers()
        if data: self.wfile.write(data)

    def _auth_ok(self):
        tok = self.router.token
        if not tok: return True
        h = self.headers.get("Authorization", "")
        if h == f"Bearer {tok}": return True
        q = dict(parse_qsl(urlsplit(self.path).query))
        return q.get("token") == tok

    def _dispatch(self, method):
        t0 = time.time()
        u = urlsplit(self.path); path = u.path.rstrip("/") or "/"
        fn, params = self.router.match(method, path)
        if not fn:
            return self._send(404, {"error": "not_found", "detail": f"{method} {path}"})
        if path not in self.router.public and path.startswith(self.router.protected) and not self._auth_ok():
            return self._send(401, {"error": "unauthorized"})          # 浏览器打开 Dashboard 用 ?token=，值由 _auth_ok 核对
        length = int(self.headers.get("Content-Length") or 0)
        raw = self.rfile.read(length) if length else b""
        body = None
        if raw:
            try: body = json.loads(raw.decode("utf-8"))
            except Exception: return self._send(400, {"error": "bad_json"})
        query = dict(parse_qsl(u.query, keep_blank_values=True))
        req = {"method": method, "path": path, "query": query, "body": body, "headers": self.headers, "raw": raw}
        try:
            res = fn(req, **params)
        except Exception as e:
            self.router.log(f"500 {method} {path}: {e}\n{traceback.format_exc()}")
            return self._send(500, {"error": "internal", "detail": str(e)})
        if isinstance(res, tuple):
            status, payload = res[0], res[1]; ctype = res[2] if len(res) > 2 else "application/json"; extra = res[3] if len(res) > 3 else None
        else:
            status, payload, ctype, extra = 200, res, "application/json", None
        self._send(status, payload, ctype, extra)
        self.router.log(f"{status} {method} {path} {int((time.time()-t0)*1000)}ms")

    def do_GET(self): self._dispatch("GET")
    def do_POST(self): self._dispatch("POST")
    def do_DELETE(self): self._dispatch("DELETE")


class Server(ThreadingHTTPServer):
    request_queue_size = 128          # 等待接入的连接数上限；标准库默认 5，十几个请求同时到达时会有连接被拒
    daemon_threads = True


def serve(router, host, port):
    Handler.router = router
    srv = Server((host, port), Handler)
    t = threading.Thread(target=srv.serve_forever, daemon=True); t.start()
    return srv
