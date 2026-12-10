"""The Buddy Shop demo website (examples/web-demo), served locally for trying website tests.

    python -m testbuddy demo-site            serves it on http://127.0.0.1:8765/demo-shop/ until Ctrl+C

The Test Buddy web app serves the same site at /demo-shop/, so the example plans work with either.
api/fail answers HTTP 500 on purpose (a deliberate server error for the bug detective to find).
"""
from __future__ import annotations

import threading
from functools import partial
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

SITE = Path(__file__).resolve().parents[1] / "examples" / "web-demo"
PREFIX = "/demo-shop"


class _Handler(SimpleHTTPRequestHandler):
    def do_GET(self):
        path = self.path.split("?", 1)[0]
        if path == "/" or path == PREFIX:
            self.send_response(302)
            self.send_header("Location", PREFIX + "/")
            self.end_headers()
            return
        if not path.startswith(PREFIX + "/"):
            self.send_error(404)
            return
        if path == PREFIX + "/api/fail":
            body = b'{"error": "demo server error"}'
            self.send_response(500)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
            return
        self.path = self.path[len(PREFIX):]
        super().do_GET()

    def end_headers(self):
        self.send_header("Cache-Control", "no-store")
        super().end_headers()

    def log_message(self, *args):
        pass


def start(port: int = 0, host: str = "127.0.0.1") -> tuple[ThreadingHTTPServer, str]:
    """Start the demo site in a background thread. Returns (server, address of the shop). port 0 = any free port."""
    server = ThreadingHTTPServer((host, port), partial(_Handler, directory=str(SITE)))
    threading.Thread(target=server.serve_forever, daemon=True, name="demo-site").start()
    return server, f"http://{host}:{server.server_address[1]}{PREFIX}/"
