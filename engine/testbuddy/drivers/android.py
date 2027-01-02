"""Android driver: talks to an Appium server (UiAutomator2) over its HTTP API. Standard library only.

Works with an emulator or a real phone (USB or Wi-Fi) on this computer, through a local Appium server. Before the
session it checks the device with adb (devices.py), so an unplugged, locked or not-yet-allowed phone gives a clear
message instead of an Appium error. With a device cloud (cloud.py, e.g. Perfecto) it talks to the cloud's Appium
address instead and skips the local adb check."""
from __future__ import annotations

import base64
import http.client
import json
import shutil
import time
import urllib.error
import urllib.request

from ..devices import choose, explain_install_error, list_devices
from ..locators import Locator, android_strategy
from ..redact import BAD_ADDRESS, address_secrets, mask_known, short_address
from . import DriverError, ElementNotFound

W3C_ELEMENT = "element-6066-11e4-a52e-4f735466cecf"      # the W3C WebDriver element key
POLL = 0.5


class AndroidDriver:
    def __init__(self, server: str = "http://127.0.0.1:4723", app_package: str = "", app_path: str = "",
                 udid: str = "", app_activity: str = "", idle_timeout: int = 300, reset: bool = True,
                 check_device: bool = True, cloud=None, script_name: str = ""):
        self.cloud = cloud
        self.script_name = script_name
        if cloud:
            server, check_device = cloud.url, False
        self.server = server.rstrip("/")
        self.address = short_address(self.server)            # what messages may show
        self.secret_values = address_secrets(self.server)    # masked in results, see runner.py
        self.app_package = app_package
        self.app_path = app_path
        self.udid = udid
        self.app_activity = app_activity
        self.idle_timeout = idle_timeout
        self.reset = reset
        self.check_device = check_device
        self.device = None
        self.session = ""
        self.stop_problem = ""                                # what stop() may have left open
        self.in_use_for = 0                                   # seconds a session it could not close may stay open

    # ------------------------------------------------------------------ HTTP

    def _call(self, method: str, path: str, body: dict | None = None, timeout: float = 120) -> object:
        if self.address == BAD_ADDRESS:
            raise DriverError("The Appium address is not valid. Use an address like http://127.0.0.1:4723.")
        url = self.server + path
        data = json.dumps(body).encode() if body is not None else None
        try:
            req = urllib.request.Request(url, data=data, method=method, headers={"Content-Type": "application/json"})
            with urllib.request.urlopen(req, timeout=timeout) as r:
                payload = json.loads(r.read().decode("utf-8") or "{}")
        except urllib.error.HTTPError as e:
            if self.cloud and e.code in (401, 403):
                raise DriverError(f"{self.cloud.label} refused the security token (HTTP {e.code}). Check that "
                                  f"{self.cloud.token_env} holds a current token for {self.address}.") from None
            try:
                payload = json.loads(e.read().decode("utf-8") or "{}")
            except json.JSONDecodeError:
                raise DriverError(f"Appium answered HTTP {e.code} for {method} {path}") from None
        except (ConnectionResetError, ConnectionAbortedError, BrokenPipeError):  # incl. RemoteDisconnected: hung up
            slow_start = getattr(self, "platform", "") == "ios" and path == "/session"
            raise DriverError("Appium closed the connection before answering" + (
                " while opening the app. The first iPhone test on a simulator builds Appium's helper app "
                "(WebDriverAgent), which can take over 10 minutes, and Appium hangs up after 10 minutes by default: "
                "start Appium with  appium --keep-alive-timeout 1800  and allow the same time with "
                "TB_IOS_START_TIMEOUT=1500, or run it again (the next start is much faster)." if slow_start else
                f" ({method} {path}). Appium may have stopped or restarted: check its window, then try again.")
                + self._late_session(path, body)) from None
        except TimeoutError:
            what = "open the app" if path == "/session" else f"answer {method} {path}"
            raise DriverError(f"Appium did not {what} within {int(timeout)} seconds." + (
                " The first iPhone test on a simulator builds Appium's helper app (WebDriverAgent), which can take "
                "10 to 20 minutes on a slow Mac: allow more time with TB_IOS_START_TIMEOUT (seconds), or run it "
                "again (the next start is much faster)." if getattr(self, "platform", "") == "ios" and path == "/session" else
                " The device or Appium may be stuck: restart Appium and try again.")
                + self._late_session(path, body)) from None
        except urllib.error.URLError as e:
            if isinstance(e.reason, TimeoutError):
                raise DriverError(f"Appium at {self.address} did not answer within {int(timeout)} seconds.") from None
            reason = mask_known(str(e.reason), self.secret_values)
            if self.cloud:
                raise DriverError(f"Cannot reach {self.cloud.label} at {self.address} ({reason}). Check the cloud "
                                  "name and this computer's internet or proxy.") from None
            raise DriverError(f"Cannot reach the Appium server at {self.address} ({reason}). Is `appium` running?") \
                from None
        except (http.client.HTTPException, ValueError) as e:     # their texts repeat the address: name only the kind
            raise DriverError(f"The address {self.address} cannot be used, or what answers there is not Appium "
                              f"({type(e).__name__}). Use an address like http://127.0.0.1:4723.") from None
        value = payload.get("value") if isinstance(payload, dict) else None
        if isinstance(value, dict) and "error" in value:
            message = mask_known(str(value.get("message") or ""), self.secret_values)      # before it is cut short
            message = self.cloud.redact(message) if self.cloud else message
            raise _W3CError(value.get("error", ""), (message.splitlines() or [""])[0][:300])
        return value

    def _late_session(self, path: str, body: dict | None) -> str:
        """What becomes of a session that is still being opened after Test Buddy stopped waiting: it never got the
        session's id, so it cannot close it, and closing one it cannot tell apart from someone else's would be worse."""
        if path != "/session":
            return ""
        self.in_use_for = self.idle_timeout
        if self.cloud:                                  # the cloud's own rules end it: promise no time
            name = self.cloud.label
            return (f" {name} may still open the app later. If it does, the device stays in use until {name} ends "
                    f"that session: Test Buddy cannot close it, because it never received the session's id. "
                    f"Check your open sessions in {name}.")
        idle = ((body or {}).get("capabilities") or {}).get("alwaysMatch", {}).get("appium:newCommandTimeout")
        if not idle:
            return (" Appium may still open the app later. Test Buddy cannot close that session, because it never "
                    "received its id: stop it in Appium.")
        return (f" Appium may still open the app later. If it does, Appium closes that session itself after {idle} "
                "seconds without commands (appium:newCommandTimeout).")

    def _s(self, path: str) -> str:
        if not self.session:
            raise DriverError("No device session: start() was not called or failed.")
        return f"/session/{self.session}{path}"

    # ------------------------------------------------------------------ session

    def start(self) -> dict:
        """Opens the app. A run that is stopped meanwhile waits for this, then closes the session: Appium gives the
        session's id only when it is open, does not cancel when the caller hangs up, and lists open sessions only with
        an option that is off by default. Leaving earlier could keep the device in use with nobody able to close it."""
        if self.check_device and shutil.which("adb"):
            self.device = choose(self.udid, list_devices(details=False))     # DriverError with what to do
            self.udid = self.device.udid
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
        if self.cloud:
            caps = self.cloud.capabilities(caps, self.script_name)
        try:
            value = self._call("POST", "/session", {"capabilities": {"alwaysMatch": caps, "firstMatch": [{}]}},
                               timeout=600 if self.cloud else 300)
        except _W3CError as e:
            hint = explain_install_error(e.message)
            raise DriverError(f"Could not open the app on the device: {e.message}"
                              + (f" What to do: {hint}." if hint else "")) from None
        self.session = value["sessionId"]
        c = value.get("capabilities", {})
        info = {"platform": "Android", "device": c.get("deviceName") or c.get("appium:deviceName", ""),
                "model": c.get("deviceModel", ""), "manufacturer": c.get("deviceManufacturer", ""),
                "os_version": c.get("platformVersion") or c.get("appium:platformVersion", ""),
                "udid": c.get("deviceUDID") or c.get("udid", ""), "screen": c.get("deviceScreenSize", ""),
                "app": self.app_package,
                "kind": ("emulator" if self.device.kind == "emulator" else "real phone") if self.device else ""}
        if self.cloud:
            info["kind"] = f"{self.cloud.label} cloud device"
            info["cloud"] = self.cloud.label
        return {k: v for k, v in info.items() if v}

    def stop(self) -> None:
        if not self.session:
            return
        try:
            self._call("DELETE", f"/session/{self.session}", timeout=60)
        except (DriverError, _W3CError) as e:
            if getattr(e, "error", "") != "invalid session id":      # that one is closed already
                until = (f"{self.cloud.label} ends it" if self.cloud else
                         f"Appium closes it after {self.idle_timeout} seconds without commands")
                self.in_use_for = self.idle_timeout
                self.stop_problem = f"The device session could not be closed: the device may stay in use until {until}."
        self.session = ""

    # ------------------------------------------------------------------ elements

    def _find(self, loc: Locator, timeout: float, tappable: bool = False) -> str:
        """The element's id. tappable: when a text or label matches several elements and no position (|2) is
        given, prefer the first one that can be tapped (a "Login" button rather than a "Login" title)."""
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
                ids = [e.get(W3C_ELEMENT) or e.get("ELEMENT") for e in found]
                if tappable and loc.index == 1 and len(ids) > 1 and loc.kind in ("text", "textcontains", "desc"):
                    return next((i for i in ids if self._clickable(i)), ids[0])
                return ids[loc.index - 1]
            if time.monotonic() >= deadline:
                raise ElementNotFound(loc, timeout)
            time.sleep(POLL)

    def _clickable(self, el: str) -> bool:
        try:
            return str(self._call("GET", self._s(f"/element/{el}/attribute/clickable"))).lower() == "true"
        except (_W3CError, DriverError):
            return False

    def tap(self, loc: Locator, timeout: float) -> None:
        el = self._find(loc, timeout, tappable=True)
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

    def display_density(self) -> int:
        """Dots per inch class of the screen (160 = 1 dp per pixel), for touch-target sizes."""
        return int(self._call("POST", self._s("/execute/sync"), {"script": "mobile: getDisplayDensity", "args": []}))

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

    # ------------------------------------------------------------------ gestures (UiAutomator2 "mobile:" commands)

    def _gesture(self, name: str, args: dict) -> None:
        try:
            self._call("POST", self._s("/execute/sync"), {"script": f"mobile: {name}", "args": [args]})
        except _W3CError as e:
            if e.error == "stale element reference":
                raise ElementNotFound(Locator("id", "(element changed while using it)"), 0) from None
            raise DriverError(f"{name} failed: {e.message}") from None

    def _screen_area(self) -> dict:
        """The middle of the screen, away from the status bar and the navigation buttons."""
        rect = self._call("GET", self._s("/window/rect")) or {}
        w, h = int(rect.get("width", 1080)), int(rect.get("height", 1920))
        return {"left": w // 10, "top": h // 5, "width": w * 8 // 10, "height": h * 3 // 5}

    def swipe(self, direction: str = "up", loc: Locator | None = None, timeout: float = 10) -> None:
        """Swipe the way the finger moves: "up" shows what is further down. On the element, or the whole screen.
        (A finger movement, not UiAutomator2's swipeGesture: that one did not swipe down in some apps.)"""
        if loc:
            r = self._el_call("GET", self._find(loc, timeout), "/rect", None) or {}
            area = {"left": int(r.get("x", 0)), "top": int(r.get("y", 0)),
                    "width": int(r.get("width", 0)), "height": int(r.get("height", 0))}
        else:
            area = self._screen_area()
        cx, cy = area["left"] + area["width"] // 2, area["top"] + area["height"] // 2
        dx, dy = int(area["width"] * 0.35), int(area["height"] * 0.35)
        x1, y1, x2, y2 = {"up": (cx, cy + dy, cx, cy - dy), "down": (cx, cy - dy, cx, cy + dy),
                          "left": (cx + dx, cy, cx - dx, cy), "right": (cx - dx, cy, cx + dx, cy)}[direction]
        finger = {"type": "pointer", "id": "finger1", "parameters": {"pointerType": "touch"}, "actions": [
            {"type": "pointerMove", "duration": 0, "x": x1, "y": y1}, {"type": "pointerDown", "button": 0},
            {"type": "pause", "duration": 100}, {"type": "pointerMove", "duration": 450, "x": x2, "y": y2},
            {"type": "pause", "duration": 100}, {"type": "pointerUp", "button": 0}]}
        try:
            self._call("POST", self._s("/actions"), {"actions": [finger]})
        except _W3CError as e:
            raise DriverError(f"swipe failed: {e.message}") from None

    def long_press(self, loc: Locator, seconds: float, timeout: float) -> None:
        self._gesture("longClickGesture", {"elementId": self._find(loc, timeout, tappable=True),
                                           "duration": int(seconds * 1000)})

    def double_tap(self, loc: Locator, timeout: float) -> None:
        self._gesture("doubleClickGesture", {"elementId": self._find(loc, timeout, tappable=True)})

    def drag(self, loc: Locator, to: Locator, timeout: float) -> None:
        el = self._find(loc, timeout)
        target = self._find(to, timeout)
        r = self._el_call("GET", target, "/rect", None) or {}
        x, y = int(r.get("x", 0) + r.get("width", 0) / 2), int(r.get("y", 0) + r.get("height", 0) / 2)
        self._gesture("dragGesture", {"elementId": el, "endX": x, "endY": y})

    def pinch(self, direction: str, loc: Locator | None = None, timeout: float = 10) -> None:
        """direction "out": fingers apart (zoom in); "in": fingers together (zoom out)."""
        where = {"elementId": self._find(loc, timeout)} if loc else self._screen_area()
        self._gesture("pinchOpenGesture" if direction == "out" else "pinchCloseGesture", {**where, "percent": 0.75})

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
