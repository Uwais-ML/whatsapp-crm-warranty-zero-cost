"""Static Frontend server with built-in reverse proxy for Public (8000) and Admin (8001) APIs.

Allows a single port (5173) or single ngrok URL to serve the Frontend UI,
Public API (including SSE /chat/stream), and Admin API with same-origin requests.
"""

from http.client import HTTPConnection
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
import os
from pathlib import Path
from urllib.parse import urlsplit

FRONTEND_DIR = str(Path(__file__).resolve().parents[1] / "Frontend")
if not Path(FRONTEND_DIR).is_dir() and Path("/app/Frontend").is_dir():
    FRONTEND_DIR = "/app/Frontend"

PUBLIC_UPSTREAM = os.getenv("PUBLIC_API_UPSTREAM", "http://127.0.0.1:8000")
ADMIN_UPSTREAM = os.getenv("ADMIN_API_UPSTREAM", "http://127.0.0.1:8001")
PORT = int(os.getenv("FRONTEND_PORT", "5173"))

PUBLIC_PREFIXES = (
    "/chat",
    "/appointments",
    "/offers",
    "/today",
    "/working-hours",
    "/catalog",
    "/simulator",
    "/public",
    "/health",
    "/webhook",
    "/docs",
    "/openapi.json",
)


def _select_upstream(path: str) -> str | None:
    clean = urlsplit(path).path
    if clean == "/admin" or clean.startswith("/admin/"):
        return ADMIN_UPSTREAM
    if any(clean == p or clean.startswith(p + "/") for p in PUBLIC_PREFIXES):
        return PUBLIC_UPSTREAM
    return None


class FrontendProxyHandler(SimpleHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def __init__(self, *args, **kwargs):
        super().__init__(*args, directory=FRONTEND_DIR, **kwargs)

    def log_message(self, format: str, *args) -> None:
        return

    def end_headers(self) -> None:
        if _select_upstream(self.path) is None:
            self.send_header("Cache-Control", "no-store, no-cache, must-revalidate")
        super().end_headers()

    def _proxy(self, upstream_url: str) -> None:
        parsed = urlsplit(upstream_url)
        host = parsed.hostname or "127.0.0.1"
        port = parsed.port or 80
        length = int(self.headers.get("Content-Length") or 0)
        body = self.rfile.read(length) if length > 0 else None

        fwd_headers = {
            k: v
            for k, v in self.headers.items()
            if k.lower() not in {"host", "connection", "accept-encoding"}
        }
        fwd_headers["Connection"] = "close"

        conn = HTTPConnection(host, port, timeout=60)
        try:
            conn.request(self.command, self.path, body=body, headers=fwd_headers)
            resp = conn.getresponse()
            self.send_response(resp.status, resp.reason)
            is_sse = "text/event-stream" in (resp.getheader("Content-Type") or "").lower()
            hop_by_hop = {"transfer-encoding", "connection", "keep-alive"}
            if is_sse:
                hop_by_hop.add("content-length")
            for k, v in resp.getheaders():
                if k.lower() not in hop_by_hop:
                    self.send_header(k, v)
            self.send_header("Connection", "close")
            self.end_headers()
            if is_sse:
                while True:
                    chunk = resp.read(1024)
                    if not chunk:
                        break
                    self.wfile.write(chunk)
                    self.wfile.flush()
            else:
                data = resp.read()
                if data:
                    self.wfile.write(data)
                self.wfile.flush()
        except Exception as exc:
            msg = f"Upstream proxy error: {exc}".encode("utf-8")
            self.send_response(502)
            self.send_header("Content-Type", "text/plain; charset=utf-8")
            self.send_header("Content-Length", str(len(msg)))
            self.send_header("Connection", "close")
            self.end_headers()
            self.wfile.write(msg)
        finally:
            conn.close()

    def _handle(self, method_fn) -> None:
        upstream = _select_upstream(self.path)
        if upstream:
            self._proxy(upstream)
        else:
            method_fn()

    def do_GET(self) -> None:
        self._handle(super().do_GET)

    def do_HEAD(self) -> None:
        self._handle(super().do_HEAD)

    def do_POST(self) -> None:
        self._proxy(_select_upstream(self.path) or PUBLIC_UPSTREAM)

    def do_PUT(self) -> None:
        self._proxy(_select_upstream(self.path) or ADMIN_UPSTREAM)

    def do_DELETE(self) -> None:
        self._proxy(_select_upstream(self.path) or ADMIN_UPSTREAM)

    def do_OPTIONS(self) -> None:
        upstream = _select_upstream(self.path)
        if upstream:
            self._proxy(upstream)
        else:
            self.send_response(204)
            self.send_header("Content-Length", "0")
            self.end_headers()


if __name__ == "__main__":
    server = ThreadingHTTPServer(("0.0.0.0", PORT), FrontendProxyHandler)
    print(f"Frontend + API proxy listening on 0.0.0.0:{PORT} (public={PUBLIC_UPSTREAM}, admin={ADMIN_UPSTREAM})")
    server.serve_forever()
