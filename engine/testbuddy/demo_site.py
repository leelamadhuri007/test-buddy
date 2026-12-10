"""Buddy Shop: the demo website (examples/web-demo) and its small JSON API, served locally for trying website and
API tests. Made up: no real accounts, payments or network.

    python -m testbuddy demo-site            serves it on http://127.0.0.1:8765/demo-shop/ until Ctrl+C

The Test Buddy web app serves the same shop at /demo-shop/, so the example plans work with either.

API (under /demo-shop/api/):
    POST   /login            {"email", "password"} -> {"token", "user": {"name", "email"}}   (demo@example.com / buddy123)
    GET    /me               Authorization: Bearer <token> -> {"name", "email"}
    GET    /products         -> {"products": [{"id", "name", "price"}]}
    GET    /products/<id>    -> {"id", "name", "price", "in_stock"}            404 if unknown
    POST   /cart             Bearer; {"product_id", "quantity"} -> 201 {"items": [...], "count", "total"}
    GET    /cart             Bearer -> {"items", "count", "total"}
    DELETE /cart             Bearer -> 204 (empties the cart)
    GET    /stock            -> {"stock": 5}
    GET    /slow             answers after 2.5 seconds
    GET    /fail             always HTTP 500
Deliberate bugs, for the bug detective to find:
    - adding the Broken Mug (product 4) to the cart answers HTTP 500;
    - the cart total ignores the quantity (2 lamps cost as much as 1).
"""
from __future__ import annotations

import json
import secrets
import threading
import time
from functools import partial
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

SITE = Path(__file__).resolve().parents[1] / "examples" / "web-demo"
PREFIX = "/demo-shop"
DEMO_EMAIL, DEMO_PASSWORD = "demo@example.com", "buddy123"          # public demo account, not a real one
PRODUCTS = [
    {"id": 1, "name": "Trail Backpack", "price": 49.99},
    {"id": 2, "name": "Bike Light", "price": 9.99},
    {"id": 3, "name": "Desk Lamp", "price": 24.5},
    {"id": 4, "name": "Broken Mug", "price": 7.0},
]

_lock = threading.Lock()
_carts: dict[str, list] = {}            # token -> items


def _cart(items: list) -> dict:
    # deliberate bug: the total ignores the quantity
    total = round(sum(i["price"] for i in items), 2)
    return {"items": items, "count": sum(i["quantity"] for i in items), "total": total}


def handle_api(method: str, path: str, headers: dict, body: bytes) -> tuple[int, dict | None]:
    """One API request: (status, JSON answer or None). path is the part after /demo-shop/api/."""
    path = path.split("?", 1)[0].strip("/")
    auth = next((v for k, v in headers.items() if k.lower() == "authorization"), "")
    token = auth[7:].strip() if auth.lower().startswith("bearer ") else ""
    try:
        data = json.loads(body) if body else {}
    except ValueError:
        return 400, {"error": "The body is not valid JSON."}
    if not isinstance(data, dict):
        data = {}

    def logged_in():
        with _lock:
            return token in _carts

    if path == "login" and method == "POST":
        if data.get("email") == DEMO_EMAIL and data.get("password") == DEMO_PASSWORD:
            new = secrets.token_hex(16)
            with _lock:
                if len(_carts) > 1000:
                    _carts.clear()
                _carts[new] = []
            return 200, {"token": new, "user": {"name": "demo", "email": DEMO_EMAIL}}
        return 401, {"error": "Wrong email or password"}
    if path == "me" and method == "GET":
        return (200, {"name": "demo", "email": DEMO_EMAIL}) if logged_in() else (401, {"error": "Log in first"})
    if path == "products" and method == "GET":
        return 200, {"products": PRODUCTS}
    if path.startswith("products/") and method == "GET":
        p = next((p for p in PRODUCTS if str(p["id"]) == path.split("/", 1)[1]), None)
        return (200, {**p, "in_stock": True}) if p else (404, {"error": "No such product"})
    if path == "cart":
        if not logged_in():
            return 401, {"error": "Log in first"}
        if method == "GET":
            with _lock:
                return 200, _cart(_carts[token])
        if method == "DELETE":
            with _lock:
                _carts[token] = []
            return 204, None
        if method == "POST":
            p = next((p for p in PRODUCTS if p["id"] == data.get("product_id")), None)
            if not p:
                return 422, {"error": "product_id must be the id of a product"}
            if p["id"] == 4:
                return 500, {"error": "Internal server error"}                 # deliberate bug
            qty = data.get("quantity", 1)
            if not isinstance(qty, int) or not 1 <= qty <= 99:
                return 422, {"error": "quantity must be a number from 1 to 99"}
            with _lock:
                _carts[token].append({"product_id": p["id"], "name": p["name"], "price": p["price"],
                                      "quantity": qty})
                return 201, _cart(_carts[token])
        return 405, {"error": "Method not allowed"}
    if path == "stock" and method == "GET":
        return 200, {"stock": 5}
    if path == "slow" and method == "GET":
        time.sleep(2.5)
        return 200, {"ok": True}
    if path == "fail":
        return 500, {"error": "demo server error"}
    return 404, {"error": "Not found"}


class _Handler(SimpleHTTPRequestHandler):
    def _api(self, method: str) -> bool:
        path = self.path.split("?", 1)[0]
        if not path.startswith(PREFIX + "/api/"):
            return False
        length = min(int(self.headers.get("Content-Length") or 0), 1_000_000)
        status, answer = handle_api(method, path[len(PREFIX + "/api/"):], dict(self.headers.items()),
                                    self.rfile.read(length) if length else b"")
        raw = json.dumps(answer).encode() if answer is not None else b""
        self.send_response(status)
        if raw:
            self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)
        return True

    def do_GET(self):
        path = self.path.split("?", 1)[0]
        if path == "/" or path == PREFIX:
            self.send_response(302)
            self.send_header("Location", PREFIX + "/")
            self.end_headers()
            return
        if self._api("GET"):
            return
        if not path.startswith(PREFIX + "/"):
            self.send_error(404)
            return
        self.path = self.path[len(PREFIX):]
        super().do_GET()

    def do_POST(self):
        self._api("POST") or self.send_error(404)

    def do_PUT(self):
        self._api("PUT") or self.send_error(404)

    def do_PATCH(self):
        self._api("PATCH") or self.send_error(404)

    def do_DELETE(self):
        self._api("DELETE") or self.send_error(404)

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
