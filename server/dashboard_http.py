"""Dashboard 页面的 HTTP 应答：每代结构只读一次文件，缓存 gzip 正文与 ETag；浏览器带回相同 ETag 时回 304，不再传正文。

Online clients can reuse the same snapshot until the dashboard changes.
"""
import gzip
import hashlib
import threading

CACHE_CONTROL = "private, no-cache"      # 允许浏览器存一份，但每次使用前必须向服务校验 ETag；结构重建后立即拿到新页面
GZIP_LEVEL = 6


def accepts_gzip(header):
    for part in (header or "").split(","):
        name, _, params = part.strip().partition(";")
        if name.strip().lower() in ("gzip", "*"):
            q = params.strip().lower()
            if q.startswith("q="):
                try:
                    if float(q[2:]) == 0: continue
                except ValueError: pass
            return True
    return False


def etag_matches(header, digest):
    """If-None-Match 用弱比较：忽略 W/ 前缀与编码后缀（同一份内容的 gzip 与原文算同一版本）。"""
    for part in (header or "").split(","):
        tag = part.strip()
        if tag == "*": return True
        if tag.startswith("W/"): tag = tag[2:]
        tag = tag.strip('"')
        if tag.split("-")[0] == digest: return True
    return False


class DashboardResponder:
    def __init__(self, level=GZIP_LEVEL):
        self.level = level
        self._lock = threading.Lock()
        self._key = None
        self._raw = self._gz = self._digest = None

    def _load(self, path):
        st = path.stat()
        key = (str(path), st.st_mtime_ns, st.st_size)
        with self._lock:
            if key != self._key:
                raw = path.read_bytes()
                self._raw, self._gz = raw, gzip.compress(raw, self.level, mtime=0)
                self._digest = hashlib.sha256(raw).hexdigest()[:32]
                self._key = key
            return self._raw, self._gz, self._digest

    def respond(self, path, headers):
        """返回 httpd 处理器约定的 (status, body, ctype, extra)。headers 只需支持 .get()。"""
        raw, gz, digest = self._load(path)
        use_gzip = accepts_gzip(headers.get("Accept-Encoding"))
        extra = {"ETag": f'"{digest}-gz"' if use_gzip else f'"{digest}"', "Cache-Control": CACHE_CONTROL, "Vary": "Accept-Encoding"}
        if etag_matches(headers.get("If-None-Match"), digest):
            return (304, None, "text/html", extra)
        if use_gzip:
            return (200, gz, "text/html", {**extra, "Content-Encoding": "gzip"})
        return (200, raw, "text/html", extra)
