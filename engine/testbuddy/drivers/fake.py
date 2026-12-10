"""A fake device for automated tests: a small app described as screens and transitions, no emulator needed.

    {
      "start": "catalog",
      "screens": {
        "catalog": {"elements": [{"id": "productTV", "text": "Products"},
                                 {"id": "cartBt", "text": "Add to cart", "goto": "cart", "sets": {"cartTV": "1"}}]},
        "cart":    {"elements": [{"id": "productTV", "text": "My Cart"}, {"id": "cartTV", "text": "0"}]}
      }
    }
"goto" = screen after a tap; "sets" = change element texts (on any screen) after a tap; "back" on a screen = where
Back goes. Typed text is kept per element id.
"""
from __future__ import annotations

import struct
import zlib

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

    def start(self) -> dict:
        if self.fail_start:
            raise DriverError("fake device: could not open the app")
        self.started = True
        self.screen = self.app["start"]
        return {"platform": "Android", "device": "fake-device", "os_version": "14", "app": "fake.app"}

    def stop(self) -> None:
        self.stopped = True

    def _elements(self) -> list[dict]:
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
        return _tiny_png(sorted(self.app["screens"]).index(self.screen) + 1)

    def page_source(self) -> str:
        nodes = "".join(f'<node resource-id="fake:id/{e.get("id", "")}" text="{self._text(e)}" '
                        f'content-desc="{e.get("desc", "")}"/>' for e in self._elements())
        return f'<hierarchy screen="{self.screen}">{nodes}</hierarchy>'
