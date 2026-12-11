"""A fake Appium XCUITest server for tests (Stage 14): plays a made-up iPhone app so the real IOSDriver, the runner,
healing, accessibility and the recorder can be tested on any computer, without a Mac.

It answers the W3C/Appium calls the iOS driver makes, finds elements with the same strategies (accessibility id,
a subset of iOS predicate strings, the class chain for the navigation bar's back button), and keeps every call so
tests can check exactly what was sent. It is not Apple's XCUITest: what it proves is Test Buddy's side.

App description (like drivers.fake):
    {"start": "products", "bundle_id": "com.example.shop",
     "screens": {"products": {"nav": "Products", "back": "home", "elements": [
         {"type": "Button", "name": "add-1", "label": "Add To Cart", "goto": "cart", "sets": {"badge": "1"}},
         {"type": "TextField", "name": "email", "placeholder": "Email"},
         {"type": "SecureTextField", "name": "password", "label": "Password"}]}}}

Pretending to be a device cloud (Perfecto): also served under /nexperience/perfectomobile/wd/hub, and with
"token": "..." in the app description a session needs that perfecto:options securityToken (else HTTP 401).
"""
from __future__ import annotations

import base64
import json
import re
import struct
import threading
import zlib
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from xml.sax.saxutils import quoteattr

W3C = "element-6066-11e4-a52e-4f735466cecf"
ROW = 60                                       # points per element row


_PNGS: dict = {}


def blank_png(width: int = 4, height: int = 4) -> bytes:
    """A white PNG of this size (an iPhone screenshot is 3 pixels per point: 1170 x 2532 for 390 x 844)."""
    if (width, height) not in _PNGS:
        raw = (b"\x00" + b"\xff\xff\xff" * width) * height
        chunk = lambda t, d: struct.pack(">I", len(d)) + t + d + struct.pack(">I", zlib.crc32(t + d))
        _PNGS[(width, height)] = (b"\x89PNG\r\n\x1a\n"
                                  + chunk(b"IHDR", struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0))
                                  + chunk(b"IDAT", zlib.compress(raw)) + chunk(b"IEND", b""))
    return _PNGS[(width, height)]


_COMPARE = re.compile(r'\s*(label|value|name|type)\s+(==|CONTAINS|BEGINSWITH)\s+"((?:[^"\\]|\\.)*)"\s*')


def predicate_matches(predicate: str, attrs: dict) -> bool:
    """A small iOS predicate evaluator: comparisons of label/value/name/type joined by AND / OR (AND first)."""
    def one(part: str) -> bool:
        m = _COMPARE.fullmatch(part)
        if not m:
            raise ValueError(f"unsupported predicate part: {part}")
        field, op, want = m.group(1), m.group(2), re.sub(r"\\(.)", r"\1", m.group(3))
        have = str(attrs.get(field, ""))
        return have == want if op == "==" else want in have if op == "CONTAINS" else have.startswith(want)
    ors = re.split(r'\s+OR\s+(?=(?:[^"]*"[^"]*")*[^"]*$)', predicate)
    return any(all(one(p) for p in re.split(r'\s+AND\s+(?=(?:[^"]*"[^"]*")*[^"]*$)', o)) for o in ors)


class FakeIPhone:
    """The app's state; FakeXCUITestServer serves it."""

    def __init__(self, app: dict):
        self.app = app
        self.screen = app["start"]
        self.texts: dict[str, str] = {}             # element name -> typed value or changed label
        self.calls: list[tuple] = []
        self.session_caps: dict = {}
        self.running = True
        self.keyboard = False
        self.lock = threading.Lock()

    def elements(self) -> list[dict]:
        if not self.running:
            return []
        scr = self.app["screens"][self.screen]
        out = []
        if scr.get("nav"):
            out.append({"type": "NavigationBar", "name": scr["nav"], "label": "", "id": "nav", "row": -1})
            if scr.get("back"):
                out.append({"type": "Button", "name": "BackButton", "label": "Back", "id": "nav-back", "row": -1,
                            "goto": scr["back"]})
        for i, e in enumerate(scr["elements"]):
            el = dict(e, id=f"{self.screen}-{i}", row=i)
            if e.get("name") in self.texts:
                key = "value" if e.get("type") in ("TextField", "SecureTextField", "TextView") else "label"
                el[key] = self.texts[e["name"]]
            out.append(el)
        return out

    def attrs(self, e: dict) -> dict:
        label = e.get("label", "")
        name = e.get("name") or label
        return {"type": "XCUIElementType" + e["type"], "name": name, "label": label,
                "value": e.get("value", ""), "enabled": "false" if e.get("disabled") else "true",
                "visible": "false" if e.get("hidden") else "true",
                "accessible": "true" if label or e["type"] in ("Button", "TextField") else "false",
                "placeholderValue": e.get("placeholder", "")}

    def rect(self, e: dict) -> dict:
        if e["row"] < 0:
            return {"x": 0, "y": 47, "width": 390, "height": 44} if e["type"] == "NavigationBar" else \
                {"x": 8, "y": 52, "width": 60, "height": 34}
        w, h = e.get("size", (350, 44))
        return {"x": 20, "y": 100 + e["row"] * ROW, "width": w, "height": h}

    def source(self) -> str:
        nodes = []
        for e in self.elements():
            a, r = self.attrs(e), self.rect(e)
            extra = f' placeholderValue={quoteattr(a["placeholderValue"])}' if a["placeholderValue"] else ""
            nodes.append(f'<{a["type"]} type={quoteattr(a["type"])} name={quoteattr(a["name"])} '
                         f'label={quoteattr(a["label"])} value={quoteattr(a["value"])} enabled="{a["enabled"]}" '
                         f'visible="{a["visible"]}" accessible="{a["accessible"]}" x="{r["x"]}" y="{r["y"]}" '
                         f'width="{r["width"]}" height="{r["height"]}"{extra}/>')
        bundle = self.app.get("bundle_id", "com.example.shop")
        return ('<?xml version="1.0" encoding="UTF-8"?><AppiumAUT>'
                f'<XCUIElementTypeApplication type="XCUIElementTypeApplication" name={quoteattr(bundle)} label="Shop" '
                'enabled="true" visible="true" accessible="true" x="0" y="0" width="390" height="844">'
                '<XCUIElementTypeWindow type="XCUIElementTypeWindow" enabled="true" visible="true" accessible="false" '
                'x="0" y="0" width="390" height="844">' + "".join(nodes)
                + "</XCUIElementTypeWindow></XCUIElementTypeApplication></AppiumAUT>")

    def find(self, using: str, value: str) -> list[dict]:
        els = self.elements()
        if using == "accessibility id":
            return [e for e in els if self.attrs(e)["name"] == value]
        if using == "-ios predicate string":
            return [e for e in els if predicate_matches(value, self.attrs(e))]
        if using == "-ios class chain":
            if value == "**/XCUIElementTypeNavigationBar/XCUIElementTypeButton[1]":
                return [e for e in els if e["id"] == "nav-back"]
            raise ValueError("unsupported class chain")
        raise ValueError(f"unsupported strategy {using}")

    def by_id(self, el_id: str) -> dict | None:
        return next((e for e in self.elements() if e["id"] == el_id), None)

    def tap(self, e: dict) -> None:
        if e.get("type") in ("TextField", "SecureTextField", "TextView"):
            self.keyboard = True
        for k, v in (e.get("sets") or {}).items():
            self.texts[k] = v
        if e.get("crash"):
            self.running = False
        if e.get("goto"):
            self.screen = e["goto"]


class _Handler(BaseHTTPRequestHandler):
    phone: FakeIPhone

    def log_message(self, *a):
        pass

    def _answer(self, value, code=200):
        body = json.dumps({"value": value}).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _error(self, error: str, message: str, code: int = 404):
        self._answer({"error": error, "message": message}, code)

    def _element(self, el_id: str):
        e = self.phone.by_id(el_id)
        if e is None:
            self._error("stale element reference", "The element is no longer on the screen")
        return e

    HUB = "/nexperience/perfectomobile/wd/hub"

    def parse_request(self):
        ok = super().parse_request()
        if ok and self.path.startswith(self.HUB):                 # the cloud's address: same calls underneath
            self.path = self.path[len(self.HUB):] or "/"
        return ok

    def do_DELETE(self):
        self.phone.calls.append(("DELETE", self.path, None))
        self._answer(None)

    def do_GET(self):
        p, parts = self.path, self.path.split("/")
        ph = self.phone
        with ph.lock:
            ph.calls.append(("GET", p, None))
            if p.endswith("/source"):
                return self._answer(ph.source())
            if p.endswith("/screenshot"):
                k = int(ph.app.get("pixels_per_point", 1))          # 3 = a real iPhone's screenshot size
                return self._answer(base64.b64encode(blank_png(390 * k, 844 * k) if k > 1 else blank_png()).decode())
            if p.endswith("/window/rect"):
                return self._answer({"x": 0, "y": 0, "width": 390, "height": 844})
            if len(parts) > 4 and parts[3] == "element":
                e = self._element(parts[4])
                if e is None:
                    return
                a = ph.attrs(e)
                if parts[5] == "text":
                    return self._answer(a["label"] or a["value"])
                if parts[5] == "displayed":
                    return self._answer(a["visible"] == "true")
                if parts[5] == "rect":
                    return self._answer(ph.rect(e))
                if parts[5] == "attribute":
                    return self._answer(a.get(parts[6]))
            self._answer(None)

    def do_POST(self):
        p, parts = self.path, self.path.split("/")
        body = json.loads(self.rfile.read(int(self.headers.get("Content-Length") or 0)) or b"{}")
        ph = self.phone
        with ph.lock:
            ph.calls.append(("POST", p, body))
            if p == "/session":
                c = body.get("capabilities") or {}                 # W3C: alwaysMatch merged with firstMatch[0]
                caps = {**(c.get("alwaysMatch") or {}), **((c.get("firstMatch") or [{}])[0] or {})}
                ph.session_caps = caps
                if ph.app.get("token") and (caps.get("perfecto:options") or {}).get("securityToken") != ph.app["token"]:
                    self.send_response(401)                        # a cloud refuses a wrong token before Appium
                    self.send_header("Content-Length", "12")
                    self.end_headers()
                    return self.wfile.write(b"Unauthorized")
                if str(caps.get("platformName")).lower() != "ios"                         or str(caps.get("appium:automationName")).lower() != "xcuitest":     # Appium ignores case
                    return self._error("session not created", "not an XCUITest session", 500)
                if ph.app.get("refuse"):
                    return self._error("session not created", ph.app["refuse"], 500)
                return self._answer({"sessionId": "ios-1", "capabilities": {
                    "deviceName": caps.get("appium:deviceName"), "platformVersion": "18.2",
                    "udid": caps.get("appium:udid") or "6F1B2C3D-0000-4000-8000-ABCDEF012345"}})
            if p.endswith("/elements") or p.endswith("/element"):
                try:
                    found = ph.find(body["using"], body["value"])
                except ValueError as e:
                    return self._error("invalid selector", str(e), 400)
                if p.endswith("/elements"):
                    return self._answer([{W3C: e["id"]} for e in found])     # W3C key only: stricter than Appium
                return self._answer({W3C: found[0]["id"]}) if found else self._error("no such element", "none")
            if len(parts) > 5 and parts[3] == "element":
                e = self._element(parts[4])
                if e is None:
                    return
                if parts[5] == "click":
                    ph.tap(e)
                elif parts[5] == "clear":
                    ph.texts[e.get("name", e["id"])] = ""
                elif parts[5] == "value":
                    name = e.get("name", e["id"])
                    ph.texts[name] = ph.texts.get(name, "") + body.get("text", "")
                    ph.keyboard = True
                return self._answer(None)
            if p.endswith("/execute/sync"):
                return self._mobile(body["script"], (body.get("args") or [{}])[0])
            if p.endswith("/actions"):
                return self._answer(None)
            self._answer(None)

    def _mobile(self, script: str, args: dict):
        ph = self.phone
        name = script.replace("mobile: ", "")
        if name == "activeAppInfo":
            return self._answer({"bundleId": ph.app.get("bundle_id", "com.example.shop") if ph.running
                                 else "com.apple.springboard"})
        if name == "queryAppState":
            return self._answer(4 if ph.running else 1)
        if name == "hideKeyboard":
            if not ph.keyboard:
                return self._error("unknown error", "The keyboard is not visible", 500)
            ph.keyboard = False
            return self._answer(None)
        if name in ("touchAndHold", "doubleTap"):
            e = ph.by_id(args.get("elementId", ""))
            if e is None:
                return self._error("stale element reference", "gone")
            if (e.get("on") or {}).get(name):
                ph.screen = e["on"][name]
            return self._answer(None)
        if name == "swipe":
            scr = ph.app["screens"][ph.screen]
            if scr.get("on_swipe", {}).get(args.get("direction")):
                ph.screen = scr["on_swipe"][args["direction"]]
            return self._answer(None)
        if name in ("dragFromToForDuration", "pinch"):
            return self._answer(None)
        return self._error("unknown method", f"{script} is not supported here", 404)


class FakeXCUITestServer:
    """with FakeXCUITestServer(app) as (url, phone): ... (an Appium address and the phone's state)."""

    def __init__(self, app: dict):
        self.phone = FakeIPhone(app)
        handler = type("Handler", (_Handler,), {"phone": self.phone})
        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), handler)
        self.url = f"http://127.0.0.1:{self.httpd.server_address[1]}"

    def __enter__(self):
        threading.Thread(target=self.httpd.serve_forever, daemon=True).start()
        return self.url, self.phone

    def __exit__(self, *exc):
        self.httpd.shutdown()
        self.httpd.server_close()
