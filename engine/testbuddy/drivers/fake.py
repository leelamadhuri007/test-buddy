"""A fake device for automated tests: a small app described as screens and transitions, no emulator needed.

    {
      "start": "catalog",
      "screens": {
        "catalog": {"elements": [{"id": "productTV", "text": "Products"},
                                 {"id": "cartBt", "text": "Add to cart", "goto": "cart", "sets": {"cartTV": "1"}}]},
        "cart":    {"elements": [{"id": "productTV", "text": "My Cart"}, {"id": "cartTV", "text": "0"}]}
      }
    }
"goto" = screen after a tap; "sets" = change element texts (on any screen) after a tap; "crash": true = the app
crashes when tapped; "back" on a screen = where Back goes. Gestures: "on": {"long_press": {...}, "double_tap": {...},
"drop": {...} (something dragged onto it), "swipe_left": {...}, "pinch_out": {...}} on an element (or on a screen,
for swipes and pinches without a target), each with optional "goto" and "sets". Typed text is kept per element id. Optional "package"
(default com.example.shop) is used for element ids in the page source.
"""
from __future__ import annotations

import struct
import zlib
from xml.sax.saxutils import quoteattr

from ..locators import Locator
from . import DriverError, ElementNotFound


def _tiny_png(seed: int) -> bytes:
    """A 4x4 PNG whose colour depends on the screen, so screenshots of different screens differ."""
    def chunk(kind: bytes, body: bytes) -> bytes:
        return struct.pack(">I", len(body)) + kind + body + struct.pack(">I", zlib.crc32(kind + body) & 0xffffffff)
    rgb = bytes(((seed * 53) % 256, (seed * 97) % 256, (seed * 31) % 256))
    raw = b"".join(b"\x00" + rgb * 4 for _ in range(4))
    return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", 4, 4, 8, 2, 0, 0, 0))
            + chunk(b"IDAT", zlib.compress(raw)) + chunk(b"IEND", b""))


class FakeDriver:
    def __init__(self, app: dict, fail_start: bool = False):
        self.app = app
        self.fail_start = fail_start
        self.screen = ""
        self.texts: dict[str, str] = {}
        self.typed: dict[str, str] = {}
        self.history: list[str] = []
        self.started = False
        self.stopped = False
        self.actions: list[tuple] = []
        self.package = app.get("package", "com.example.shop")
        self.crashed = False
        self._new_crash: list[str] = []

    def start(self) -> dict:
        if self.fail_start:
            raise DriverError("fake device: could not open the app")
        self.started = True
        self.screen = self.app["start"]
        return {"platform": "Android", "device": "fake-device", "os_version": "14", "app": "fake.app"}

    def stop(self) -> None:
        self.stopped = True

    def _elements(self) -> list[dict]:
        if self.crashed:
            return []
        return self.app["screens"][self.screen]["elements"]

    def _text(self, el: dict) -> str:
        key = el.get("id", "")
        return self.typed.get(key) or self.texts.get(key, el.get("text", ""))

    def _find(self, loc: Locator) -> dict:
        matches = []
        for el in self._elements():
            text = self._text(el)
            if (loc.kind == "id" and el.get("id") == loc.value.split(":id/")[-1]
                    or loc.kind == "text" and text == loc.value
                    or loc.kind == "textcontains" and loc.value in text
                    or loc.kind == "desc" and el.get("desc") == loc.value):
                matches.append(el)
        if len(matches) >= loc.index:
            return matches[loc.index - 1]
        raise ElementNotFound(loc, 0)

    def tap(self, loc: Locator, timeout: float) -> None:
        el = self._find(loc)
        self.actions.append(("tap", str(loc)))
        if el.get("crash"):
            self.crashed = True
            self._new_crash = ["E AndroidRuntime: FATAL EXCEPTION: main",
                               "E AndroidRuntime: java.lang.NullPointerException: fake crash"]
            return
        self.texts.update(el.get("sets", {}))
        if el.get("goto"):
            self.history.append(self.screen)
            self.screen = el["goto"]

    def type(self, loc: Locator, text: str, timeout: float) -> None:
        el = self._find(loc)
        self.actions.append(("type", str(loc)))
        self.typed[el.get("id", str(loc))] = text

    def text_of(self, loc: Locator, timeout: float) -> str:
        return self._text(self._find(loc))

    def is_shown(self, loc: Locator, timeout: float) -> bool:
        try:
            self._find(loc)
            return True
        except ElementNotFound:
            return False

    def scroll_to(self, text: str, timeout: float) -> None:
        self._find(Locator("text", text))

    def back(self) -> None:
        target = self.app["screens"][self.screen].get("back") or (self.history.pop() if self.history else self.screen)
        self.screen = target

    def hide_keyboard(self) -> None:
        pass

    def screenshot(self) -> bytes:
        return _tiny_png(0 if self.crashed else sorted(self.app["screens"]).index(self.screen) + 1)

    def page_source(self) -> str:
        nodes = []
        for i, e in enumerate(self._elements()):
            rid = f"{self.package}:id/{e['id']}" if e.get("id") else ""
            cls = e.get("class", "android.widget.EditText" if e.get("editable") else "android.widget.TextView")
            nodes.append(f'<node class={quoteattr(cls)} resource-id={quoteattr(rid)} text={quoteattr(self._text(e))} '
                         f'content-desc={quoteattr(e.get("desc", ""))} clickable="true" '
                         f'password="{"true" if e.get("password") else "false"}" '
                         f'bounds="[0,{i * 100}][1080,{i * 100 + 100}]"/>')
        return f'<hierarchy screen={quoteattr(self.screen)}>{"".join(nodes)}</hierarchy>'

    def settle(self, max_wait: float = 3.0) -> None:
        pass

    def _react(self, where: dict, gesture: str) -> None:
        what = where.get("on", {}).get(gesture, {})
        self.texts.update(what.get("sets", {}))
        if what.get("goto"):
            self.history.append(self.screen)
            self.screen = what["goto"]

    def swipe(self, direction: str = "up", loc: Locator | None = None, timeout: float = 0) -> None:
        where = self._find(loc) if loc else self.app["screens"][self.screen]
        self.actions.append(("swipe", direction) + ((str(loc),) if loc else ()))
        self._react(where, f"swipe_{direction}")

    def long_press(self, loc: Locator, seconds: float, timeout: float) -> None:
        el = self._find(loc)
        self.actions.append(("long_press", str(loc), seconds))
        self._react(el, "long_press")

    def double_tap(self, loc: Locator, timeout: float) -> None:
        el = self._find(loc)
        self.actions.append(("double_tap", str(loc)))
        self._react(el, "double_tap")

    def drag(self, loc: Locator, to: Locator, timeout: float) -> None:
        self._find(loc)
        target = self._find(to)
        self.actions.append(("drag", str(loc), str(to)))
        self._react(target, "drop")

    def pinch(self, direction: str, loc: Locator | None = None, timeout: float = 0) -> None:
        where = self._find(loc) if loc else self.app["screens"][self.screen]
        self.actions.append(("pinch", direction) + ((str(loc),) if loc else ()))
        self._react(where, f"pinch_{direction}")

    def open(self, address: str) -> None:              # websites
        self.actions.append(("open", address))

    def press(self, key: str) -> None:                 # websites
        self.actions.append(("press", key))

    def foreground_app(self) -> str:
        return "com.android.launcher3" if self.crashed else self.package

    def crash_log(self) -> list[str]:
        out, self._new_crash = self._new_crash, []
        return out
