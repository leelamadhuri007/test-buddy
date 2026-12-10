"""Android driver: talks to an Appium server (UiAutomator2) over its HTTP API. Standard library only.

Works with an emulator or phone on this computer (local Appium server). Device clouds come later."""
from __future__ import annotations

import base64
import json
import time
import urllib.error
import urllib.request

from ..locators import Locator, android_strategy
from . import DriverError, ElementNotFound

W3C_ELEMENT = "element-6066-11e4-a07c-4ab3-9cdc-6f5d0c9c87c7"
POLL = 0.5


class AndroidDriver:
    def __init__(self, server: str = "http://127.0.0.1:4723", app_package: str = "", app_path: str = "",
                 udid: str = "", app_activity: str = "", idle_timeout: int = 300, reset: bool = True):
        self.server = server.rstrip("/")
        self.app_package = app_package
        self.app_path = app_path
        self.udid = udid
        self.app_activity = app_activity
        self.idle_timeout = idle_timeout
        self.reset = reset
        self.session = ""

    # ------------------------------------------------------------------ HTTP

    def _call(self, method: str, path: str, body: dict | None = None, timeout: float = 120) -> object:
        url = self.server + path
        data = json.dumps(body).encode() if body is not None else None
        req = urllib.request.Request(url, data=data, method=method, headers={"Content-Type": "application/json"})
        try:
            with urllib.request.urlopen(req, timeout=timeout) as r:
                payload = json.loads(r.read().decode("utf-8") or "{}")
        except urllib.error.HTTPError as e:
            try:
                payload = json.loads(e.read().decode("utf-8") or "{}")
            except json.JSONDecodeError:
                raise DriverError(f"Appium answered HTTP {e.code} for {method} {path}") from None
        except urllib.error.URLError as e:
            raise DriverError(f"Cannot reach the Appium server at {self.server} ({e.reason}). Is `appium` running?") \
                from None
        value = payload.get("value") if isinstance(payload, dict) else None
        if isinstance(value, dict) and "error" in value:
            raise _W3CError(value.get("error", ""), str(value.get("message", "")).splitlines()[0][:300])
        return value

    def _s(self, path: str) -> str:
        if not self.session:
            raise DriverError("No device session: start() was not called or failed.")
        return f"/session/{self.session}{path}"

    # ------------------------------------------------------------------ session

    def start(self) -> dict:
        caps = {"platformName": "Android", "appium:automationName": "UiAutomator2",
                "appium:newCommandTimeout": self.idle_timeout, "appium:autoGrantPermissions": True,
                "appium:appWaitActivity": "*", "appium:appWaitDuration": 60000,
                "appium:uiautomator2ServerLaunchTimeout": 120000, "appium:noReset": not self.reset,
                "appium:fullReset": False}
        if self.app_path:
            caps["appium:app"] = self.app_path
        if self.app_package:
            caps["appium:appPackage"] = self.app_package
        if self.app_activity:
            caps["appium:appActivity"] = self.app_activity
        if self.udid:
            caps["appium:udid"] = self.udid
        try:
            value = self._call("POST", "/session", {"capabilities": {"alwaysMatch": caps, "firstMatch": [{}]}},
                               timeout=300)
        except _W3CError as e:
            raise DriverError(f"Could not open the app on the device: {e.message}") from None
        self.session = value["sessionId"]
        c = value.get("capabilities", {})
        info = {"platform": "Android", "device": c.get("deviceName") or c.get("appium:deviceName", ""),
                "model": c.get("deviceModel", ""), "manufacturer": c.get("deviceManufacturer", ""),
                "os_version": c.get("platformVersion") or c.get("appium:platformVersion", ""),
                "udid": c.get("deviceUDID") or c.get("udid", ""), "screen": c.get("deviceScreenSize", ""),
                "app": self.app_package}
        return {k: v for k, v in info.items() if v}

    def stop(self) -> None:
        if not self.session:
            return
        try:
            self._call("DELETE", f"/session/{self.session}", timeout=60)
        except (DriverError, _W3CError):
            pass
        self.session = ""

    # ------------------------------------------------------------------ elements

    def _find(self, loc: Locator, timeout: float) -> str:
        using, selector = android_strategy(loc, self.app_package)
        deadline = time.monotonic() + timeout
        while True:
            try:
                found = self._call("POST", self._s("/elements"), {"using": using, "value": selector})
            except _W3CError as e:
                if e.error in ("invalid selector", "invalid argument"):
                    raise DriverError(f"The locator {loc} is not valid here: {e.message}") from None
                found = []
            if isinstance(found, list) and len(found) >= loc.index:
                el = found[loc.index - 1]
                return el.get(W3C_ELEMENT) or el.get("ELEMENT")
            if time.monotonic() >= deadline:
                raise ElementNotFound(loc, timeout)
            time.sleep(POLL)

    def tap(self, loc: Locator, timeout: float) -> None:
        el = self._find(loc, timeout)
        self._el_call("POST", el, "/click", {})

    def type(self, loc: Locator, text: str, timeout: float) -> None:
        el = self._find(loc, timeout)
        self._el_call("POST", el, "/clear", {})
        self._el_call("POST", el, "/value", {"text": text})

    def text_of(self, loc: Locator, timeout: float) -> str:
        el = self._find(loc, timeout)
        return str(self._el_call("GET", el, "/text", None) or "")

    def is_shown(self, loc: Locator, timeout: float) -> bool:
        try:
            el = self._find(loc, timeout)
        except ElementNotFound:
            return False
        try:
            return bool(self._el_call("GET", el, "/displayed", None))
        except ElementNotFound:
            return False

    def _el_call(self, method: str, el: str, what: str, body: dict | None) -> object:
        try:
            return self._call(method, self._s(f"/element/{el}{what}"), body)
        except _W3CError as e:
            if e.error == "stale element reference":
                raise ElementNotFound(Locator("id", "(element changed while using it)"), 0) from None
            raise DriverError(f"{what.strip('/')} failed: {e.message}") from None

    def scroll_to(self, text: str, timeout: float) -> None:
        selector = ("new UiScrollable(new UiSelector().scrollable(true)).scrollIntoView("
                    f"new UiSelector().text({json.dumps(text)}))")
        try:
            self._call("POST", self._s("/element"), {"using": "-android uiautomator", "value": selector})
        except _W3CError:
            raise ElementNotFound(Locator("text", text), timeout) from None

    def back(self) -> None:
        self._call("POST", self._s("/back"), {})

    def hide_keyboard(self) -> None:
        try:
            self._call("POST", self._s("/appium/device/hide_keyboard"), {})
        except _W3CError:
            pass                                    # keyboard was not open

    def screenshot(self) -> bytes:
        return base64.b64decode(str(self._call("GET", self._s("/screenshot"))))

    def page_source(self) -> str:
        return str(self._call("GET", self._s("/source")))

    # ------------------------------------------------------------------ extras (optional for drivers)

    def settle(self, max_wait: float = 3.0) -> None:
        """Wait until the screen stops changing (two equal page sources in a row), at most max_wait seconds,
        so the screenshot after a tap shows the new screen, not the old one."""
        deadline = time.monotonic() + max_wait
        try:
            last = self.page_source()
            while time.monotonic() < deadline:
                time.sleep(0.3)
                now = self.page_source()
                if now == last:
                    return
                last = now
        except (DriverError, _W3CError):
            pass

    def swipe(self, direction: str = "up") -> None:
        """Swipe the screen: "up" shows what is further down, "down" goes back up."""
        rect = self._call("GET", self._s("/window/rect")) or {}
        w, h = int(rect.get("width", 1080)), int(rect.get("height", 1920))
        y1, y2 = (int(h * 0.70), int(h * 0.30)) if direction == "up" else (int(h * 0.30), int(h * 0.70))
        finger = {"type": "pointer", "id": "finger1", "parameters": {"pointerType": "touch"}, "actions": [
            {"type": "pointerMove", "duration": 0, "x": w // 2, "y": y1}, {"type": "pointerDown", "button": 0},
            {"type": "pause", "duration": 100}, {"type": "pointerMove", "duration": 450, "x": w // 2, "y": y2},
            {"type": "pointerUp", "button": 0}]}
        try:
            self._call("POST", self._s("/actions"), {"actions": [finger]})
        except _W3CError as e:
            raise DriverError(f"swipe failed: {e.message}") from None

    def foreground_app(self) -> str:
        try:
            return str(self._call("POST", self._s("/execute/sync"),
                                  {"script": "mobile: getCurrentPackage", "args": []}) or "")
        except (DriverError, _W3CError):
            return ""

    def crash_log(self) -> list[str]:
        """New Android crash lines (FATAL EXCEPTION blocks from AndroidRuntime) since the last call."""
        try:
            entries = self._call("POST", self._s("/se/log"), {"type": "logcat"}, timeout=60) or []
        except (DriverError, _W3CError):
            return []
        lines = [str(e.get("message", "")) for e in entries if isinstance(e, dict)]
        out, keep = [], False
        for line in lines:
            if "FATAL EXCEPTION" in line:
                keep = True
            if keep and ("AndroidRuntime" in line or "FATAL EXCEPTION" in line):
                out.append(line)
            elif keep and out and "AndroidRuntime" not in line:
                keep = False
        return out[:200]


class _W3CError(Exception):
    def __init__(self, error: str, message: str):
        super().__init__(f"{error}: {message}")
        self.error = error
        self.message = message
