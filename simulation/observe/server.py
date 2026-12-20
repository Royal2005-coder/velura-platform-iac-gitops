"""Dedicated aggregate-only origin. No filesystem routing or request logging."""

import os
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path


class Origin(BaseHTTPRequestHandler):
    server_version = "Velura"
    sys_version = ""
    timeout = 5

    def log_message(self, *args):
        pass

    def do_GET(self):
        if self.path == "/":
            path, mime = Path("index.html"), "text/html; charset=utf-8"
        elif self.path == "/metrics.json":
            path, mime = (
                Path.home() / ".local/state/velura-observe/metrics.json",
                "application/json",
            )
        else:
            return self.send_error(404)
        try:
            data = path.read_bytes()
        except OSError:
            return self.send_error(503)
        self.send_response(200)
        self.send_header("Content-Type", mime)
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Robots-Tag", "noindex, nofollow")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header(
            "Content-Security-Policy",
            "default-src 'none'; style-src 'unsafe-inline'; script-src 'unsafe-inline'; connect-src 'self'; img-src data:; frame-ancestors 'none'; base-uri 'none'",
        )
        self.end_headers()
        if self.command == "GET":
            self.wfile.write(data)

    do_HEAD = do_GET


if __name__ == "__main__":
    address = os.environ.get("VELURA_OBSERVE_BIND", "127.0.0.1")
    ThreadingHTTPServer((address, 18749), Origin).serve_forever()
