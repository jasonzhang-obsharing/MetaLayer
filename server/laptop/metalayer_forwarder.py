"""Serve a loopback adapter for MCP and Miyo-compatible Obsidian clients."""
import argparse
import http.client
import ipaddress
import json
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
import socket
import struct
import time
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

from recommend_adapter import raw_cosine_scores, recommend


ROUTES = {
    "GET": {"/", "/dashboard", "/health", "/mcp", "/v0/health", "/v0/folder",
            "/v0/folder/files", "/v0/folder/documents", "/v0/folder/file-status",
            "/v0/folder/files-detailed", "/v0/file/content"},
    "POST": {"/mcp", "/dashboard/axis", "/v0/folder", "/v0/scan", "/v0/parse-doc",
             "/v0/search", "/v0/search/related", "/v0/recommend"},
    "DELETE": {"/mcp"},
}
PATH_FIELDS = {"folder_name", "folderName", "folder_path", "folderPath", "file_path",
               "filePath", "file_paths", "path", "paths", "folder"}
MAX_REQUEST = 2 * 1024 ** 2
MAX_RESPONSE = 64 * 1024 ** 2


def rename_path(value, old, new):
    if isinstance(value, list):
        return [rename_path(item, old, new) for item in value]
    if isinstance(value, str) and (value == old or value.startswith((old + "/", old + "\\"))):
        return new + value[len(old):]
    return value


def map_fields(value, old, new):
    if isinstance(value, list):
        return [map_fields(item, old, new) for item in value]
    if isinstance(value, dict):
        return {k: rename_path(v, old, new) if k in PATH_FIELDS else
                (v if k in {"text", "metadata", "content", "title", "query", "snippet", "draft"}
                 else map_fields(v, old, new)) for k, v in value.items()}
    return value


def loopback(host):
    if host == "localhost":
        return True
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


def check_endpoint(value, socks=False):
    u = urlsplit(value)
    if (u.scheme not in {"http", "https"} or not u.hostname or u.username or u.password or
            u.path not in ("", "/") or u.query or u.fragment):
        raise ValueError("upstream URLs must contain only scheme, host and port")
    if not socks and u.scheme == "http" and not loopback(u.hostname):
        raise ValueError("non-loopback upstreams require HTTPS or an explicit SOCKS tunnel")
    return u


class SocksConnection(http.client.HTTPConnection):
    """IPv4 upstream through a local SOCKS5 proxy on an encrypted/private tunnel."""
    def __init__(self, endpoint, proxy_port, timeout):
        super().__init__(endpoint.hostname, port=endpoint.port or 80, timeout=timeout)
        self.proxy_port = proxy_port

    def connect(self):
        address = ipaddress.IPv4Address(self.host).packed
        sock = socket.create_connection(("127.0.0.1", self.proxy_port), self.timeout)
        try:
            with sock.makefile("rb", buffering=0) as reader:
                def read_exact(size):
                    data = bytearray()
                    while len(data) < size:
                        part = reader.read(size - len(data))
                        if not part:
                            raise ConnectionError("SOCKS proxy disconnected")
                        data.extend(part)
                    return bytes(data)
                sock.sendall(bytes([5, 1, 0]))
                if read_exact(2) != bytes([5, 0]):
                    raise ConnectionError("SOCKS proxy rejected handshake")
                sock.sendall(bytes([5, 1, 0, 1]) + address + struct.pack("!H", self.port))
                version, status, _, kind = read_exact(4)
                if version != 5 or status != 0:
                    raise ConnectionError("SOCKS proxy rejected connection")
                size = {1: 4, 4: 16}.get(kind)
                if kind == 3:
                    size = read_exact(1)[0]
                if size is None:
                    raise ConnectionError("Invalid SOCKS address")
                read_exact(size + 2)
            self.sock = sock
        except BaseException:
            sock.close()
            raise


class Bridge(ThreadingHTTPServer):
    daemon_threads = True
    request_queue_size = 128

    def __init__(self, config):
        self.settings = config
        self.target = check_endpoint(config["upstream_url"], socks=bool(config.get("socks_port")))
        if config.get("socks_port") and self.target.scheme != "http":
            raise ValueError("SOCKS mode expects an HTTP endpoint reachable through a private tunnel")
        self.miyo = check_endpoint(config["miyo_bridge_url"]) if config.get("split_routing") else None
        self.token = Path(config["token_file"]).expanduser().read_text().strip()
        if not self.token or any(c.isspace() for c in self.token):
            raise ValueError("The bridge token file must contain one bearer token")
        super().__init__(("127.0.0.1", int(config["listen_port"])), Handler)

    def request_upstream(self, method, path, data, headers, miyo):
        target = self.miyo if miyo else self.target
        timeout = float(self.settings.get("timeout_seconds", 60))
        if not miyo and self.settings.get("socks_port"):
            conn = SocksConnection(target, self.settings["socks_port"], timeout)
        else:
            cls = http.client.HTTPSConnection if target.scheme == "https" else http.client.HTTPConnection
            conn = cls(target.hostname, target.port, timeout=timeout)
        try:
            conn.request(method, path, data, headers)
            r = conn.getresponse()
            payload = r.read(MAX_RESPONSE + 1)
            if len(payload) > MAX_RESPONSE:
                raise ValueError("Upstream response exceeded size limit")
            safe = {k: r.getheader(k) for k in ("Content-Type", "Content-Encoding", "ETag", "Vary",
                                                  "Cache-Control") if r.getheader(k)}
            return r.status, safe, payload
        finally:
            conn.close()


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *_):
        pass

    def reply(self, status, data, headers=None):
        self.send_response(status)
        if not isinstance(data, bytes):
            data = json.dumps(data, ensure_ascii=False).encode()
            headers = {"Content-Type": "application/json; charset=utf-8"}
        headers = dict(headers or {})
        headers.setdefault("Cache-Control", "no-store")
        for k, v in headers.items():
            self.send_header(k, v)
        if status not in (204, 304):
            self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        if data and status not in (204, 304):
            self.wfile.write(data)

    def dispatch(self):
        cfg = self.server.settings
        port = self.server.server_port
        hosts = {f"localhost:{port}", f"127.0.0.1:{port}"}
        if self.headers.get("Host") not in hosts:
            return self.reply(403, {"error": "invalid_host"})
        origin = self.headers.get("Origin")
        allowed_origins = {"app://obsidian.md", *(f"http://{h}" for h in hosts)}
        if (origin and origin not in allowed_origins) or self.headers.get("Sec-Fetch-Site") == "cross-site" and origin != "app://obsidian.md":
            return self.reply(403, {"error": "invalid_origin"})
        u = urlsplit(self.path)
        if not (u.scheme or u.netloc or u.fragment) and self.command == "GET" and u.path == "/__metalayer_remote/status":
            return self.reply(200, {"forwarder": "ready", "split_routing": bool(self.server.miyo),
                                    "local_folder": cfg["local_folder"], "remote_folder": cfg["remote_folder"]})
        if u.scheme or u.netloc or u.fragment or u.path not in ROUTES.get(self.command, set()):
            return self.reply(403, {"error": "unsupported_route"})
        lengths = self.headers.get_all("Content-Length", [])
        if self.headers.get("Transfer-Encoding") or len(lengths) > 1:
            return self.reply(400, {"error": "unsupported_framing"})
        try:
            n = int(lengths[0]) if lengths else 0
            if not 0 <= n <= MAX_REQUEST:
                return self.reply(413, {"error": "request_size"})
            self.connection.settimeout(20)
            body = self.rfile.read(n)
            if len(body) != n:
                raise ValueError("short body")
        except (OSError, ValueError):
            return self.reply(400, {"error": "invalid_body"})

        try:
            miyo = bool(self.server.miyo and u.path.startswith("/v0/") and
                        u.path not in cfg.get("metalayer_v0_routes", ["/v0/recommend", "/v0/search/related"]) and
                        self.headers.get("X-Bridge-Upstream") != "metalayer")
            if not miyo:
                # Optional local supervisor contract. Refuse requests on stale or invalid state.
                status_file = cfg.get("supervisor_status_file")
                if status_file:
                    st = json.loads(Path(status_file).expanduser().read_text())
                    age = time.time() - float(st["updated_at"])
                    if not st["transport_allowed"] or not 0 <= age <= cfg.get("supervisor_max_age_seconds", 12):
                        return self.reply(503, {"error": "transport_paused"})
            local, remote = cfg["local_folder"], cfg["remote_folder"]
            headers = {"Accept": self.headers.get("Accept", "*/*")}
            if self.headers.get("Content-Type"):
                headers["Content-Type"] = self.headers["Content-Type"]
            target = self.path
            if miyo:
                # Do not pass the bridge's stored credential to a different server.
                if self.headers.get("Authorization"):
                    headers["Authorization"] = self.headers["Authorization"]
            else:
                headers["Authorization"] = "Bearer " + self.server.token
                if u.path in ("/", "/dashboard"):
                    for k in ("If-None-Match", "Accept-Encoding"):
                        if self.headers.get(k):
                            headers[k] = self.headers[k]
                params = [(k, rename_path(v, local, remote) if k in PATH_FIELDS else v)
                          for k, v in parse_qsl(u.query, keep_blank_values=True)]
                target = urlunsplit(("", "", u.path, urlencode(params), ""))
                if body:
                    try:
                        payload = json.loads(body)
                    except (ValueError, UnicodeError):
                        return self.reply(400, {"error": "invalid_json"})
                    if u.path == "/v0/recommend":
                        def fetch(route, args):
                            data = json.dumps(map_fields(args, local, remote)).encode()
                            status, _, raw = self.server.request_upstream("POST", route, data, headers, False)
                            return status, map_fields(json.loads(raw), remote, local)
                        status, result = recommend(payload, fetch, local)
                        return self.reply(status, raw_cosine_scores(result) if status == 200 else result)
                    body = json.dumps(map_fields(payload, local, remote)).encode()
            status, out, raw = self.server.request_upstream(self.command, target, body or None, headers, miyo)
            if not miyo and raw and "json" in out.get("Content-Type", ""):
                result = json.loads(raw)
                if u.path == "/v0/search/related" and status == 200:
                    result = raw_cosine_scores(result)
                raw = json.dumps(map_fields(result, remote, local), ensure_ascii=False).encode()
            self.reply(status, raw, out)
        except (OSError, http.client.HTTPException, ValueError, KeyError, TypeError):
            self.reply(502, {"error": "upstream_unavailable"})

    do_GET = do_POST = do_DELETE = dispatch


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--config", required=True, type=Path)
    args = parser.parse_args()
    with Bridge(json.loads(args.config.read_text())) as server:
        print(f"Listening on 127.0.0.1:{server.server_port}", flush=True)
        server.serve_forever()


if __name__ == "__main__":
    main()
