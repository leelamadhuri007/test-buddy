"""iPhone driver (Stage 14): talks to an Appium server with the XCUITest driver, the same way as the Android driver.

Apple only lets XCUITest run on a Mac (with Xcode): an iPhone simulator on that Mac, or a real iPhone connected to it
(the test helper, WebDriverAgent, must then be signed with an Apple developer account). From Windows, point
--appium at a Mac or at a device cloud's Appium address. Standard library only.

Differences from Android, handled here:
  - locators become iOS strategies: accessibility id, predicate strings, class chains (locators.ios_strategy);
  - there is no Back button: back taps the navigation bar's back button, else swipes from the left edge;
  - gestures and scrolling use XCUITest's own "mobile:" commands; positions are in points, not pixels;
  - a crash shows as the app no longer running (iOS crash reports stay on the Mac or phone).
"""
from __future__ import annotations

import os
import time

from ..locators import Locator, ios_strategy, predicate_string
from . import DriverError, ElementNotFound
from .android import POLL, W3C_ELEMENT, AndroidDriver, _W3CError

APP_STATES = {0: "unknown", 1: "not running", 2: "running in the background (suspended)",
              3: "running in the background", 4: "running in front"}


class IOSDriver(AndroidDriver):
    platform = "ios"

    def __init__(self, server: str = "http://127.0.0.1:4723", bundle_id: str = "", app_path: str = "",
                 udid: str = "", device_name: str = "", platform_version: str = "", idle_timeout: int = 300,
                 reset: bool = True, cloud=None, script_name: str = ""):
        super().__init__(server=server, app_package=bundle_id, app_path=app_path, udid=udid,
                         idle_timeout=idle_timeout, reset=reset, check_device=False, cloud=cloud,
                         script_name=script_name)
        self.bundle_id = bundle_id
        self.device_name = device_name or os.environ.get("TB_IOS_DEVICE", "") or "iPhone 16"
        self.platform_version = platform_version or os.environ.get("TB_IOS_VERSION", "")
        try:                    # how long opening the app may take (the first start builds WebDriverAgent)
            self.start_timeout = max(60, int(os.environ.get("TB_IOS_START_TIMEOUT", "") or 600))
        except ValueError:
            raise DriverError("TB_IOS_START_TIMEOUT must be a number of seconds, e.g. 1500.") from None

    # ------------------------------------------------------------------ session

    def start(self) -> dict:
        caps = {"platformName": "iOS", "appium:automationName": "XCUITest",
                "appium:deviceName": self.device_name, "appium:newCommandTimeout": self.idle_timeout,
                "appium:autoAcceptAlerts": False, "appium:wdaLaunchTimeout": self.start_timeout * 1000,
                "appium:wdaConnectionTimeout": self.start_timeout * 1000, "appium:noReset": not self.reset, "appium:fullReset": False}
        if self.platform_version:
            caps["appium:platformVersion"] = self.platform_version
        if self.app_path:
            caps["appium:app"] = self.app_path
        if self.bundle_id:
            caps["appium:bundleId"] = self.bundle_id
        if self.udid:
            caps["appium:udid"] = self.udid
        if self.cloud:
            caps = self.cloud.capabilities(caps, self.script_name)
        try:
            value = self._call("POST", "/session", {"capabilities": {"alwaysMatch": caps, "firstMatch": [{}]}},
                               timeout=self.start_timeout + 60)
        except _W3CError as e:
            raise DriverError(f"Could not open the app on the iPhone: {e.message}{_hint(e.message)}") from None
        self.session = value["sessionId"]
        c = value.get("capabilities", {})
        udid = str(c.get("udid") or self.udid or "")
        real = bool(udid) and udid.count("-") != 4                # simulators have UUIDs (4 dashes); iPhones not
        info = {"platform": "iOS", "device": c.get("deviceName") or self.device_name,
                "os_version": c.get("platformVersion") or self.platform_version,
                "udid": c.get("udid", "") or self.udid, "app": self.bundle_id or os.path.basename(self.app_path),
                "kind": "real iPhone" if real else "simulator"}
        if self.cloud:
            info["kind"], info["cloud"] = f"{self.cloud.label} cloud iPhone", self.cloud.label
        if not self.bundle_id:                                  # learn it, for app state and foreground checks
            try:
                self.bundle_id = self.app_package = str(self._mobile("activeAppInfo", {}).get("bundleId", ""))
            except (DriverError, _W3CError, AttributeError):
                pass
        return {k: v for k, v in info.items() if v}

    # ------------------------------------------------------------------ elements

    def _find(self, loc: Locator, timeout: float, tappable: bool = False) -> str:
        using, selector = ios_strategy(loc)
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
        """iOS has no clickable attribute: buttons, cells, links, switches and fields count as tappable."""
        try:
            kind = str(self._call("GET", self._s(f"/element/{el}/attribute/type")) or "")
            enabled = str(self._call("GET", self._s(f"/element/{el}/attribute/enabled"))).lower() == "true"
        except (_W3CError, DriverError):
            return False
        from ..screen import IOS_TAPPABLE
        return enabled and kind.replace("XCUIElementType", "") in IOS_TAPPABLE - {"Image"}

    def text_of(self, loc: Locator, timeout: float) -> str:
        """The visible text: the label for most elements, the value for text fields and switches."""
        el = self._find(loc, timeout)
        text = self._el_call("GET", el, "/text", None)
        if text in (None, ""):
            text = self._el_call("GET", el, "/attribute/value", None)
        return str(text or "")

    def scroll_to(self, text: str, timeout: float) -> None:
        q = predicate_string(text)
        deadline = time.monotonic() + max(timeout, 5)
        for _ in range(8):                          # scroll down a page at a time until it is on the screen
            try:
                found = self._call("POST", self._s("/elements"),
                                   {"using": "-ios predicate string", "value": f"label == {q} OR value == {q}"})
                for f in found or []:
                    el = f.get(W3C_ELEMENT) or f.get("ELEMENT")
                    if str(self._call("GET", self._s(f"/element/{el}/attribute/visible"))).lower() == "true":
                        return
            except _W3CError:
                pass
            if time.monotonic() >= deadline:
                break
            try:
                self._mobile("swipe", {"direction": "up"})
            except DriverError:
                break
        raise ElementNotFound(Locator("text", text), timeout)

    def back(self) -> None:
        """No Back button on an iPhone: tap the navigation bar's back button, else swipe in from the left edge."""
        try:
            found = self._call("POST", self._s("/elements"), {
                "using": "-ios class chain", "value": "**/XCUIElementTypeNavigationBar/XCUIElementTypeButton[1]"})
        except _W3CError:
            found = []
        if found:
            el = found[0].get(W3C_ELEMENT) or found[0].get("ELEMENT")
            self._el_call("POST", el, "/click", {})
            return
        rect = self._call("GET", self._s("/window/rect")) or {}
        w, h = int(rect.get("width", 390)), int(rect.get("height", 844))
        finger = {"type": "pointer", "id": "finger1", "parameters": {"pointerType": "touch"}, "actions": [
            {"type": "pointerMove", "duration": 0, "x": 2, "y": h // 2}, {"type": "pointerDown", "button": 0},
            {"type": "pointerMove", "duration": 300, "x": w * 2 // 3, "y": h // 2},
            {"type": "pointerUp", "button": 0}]}
        try:
            self._call("POST", self._s("/actions"), {"actions": [finger]})
        except _W3CError as e:
            raise DriverError(f"back failed: {e.message}") from None

    def hide_keyboard(self) -> None:
        try:
            self._mobile("hideKeyboard", {"keys": ["Done", "Return", "return", "done"]})
        except DriverError:
            pass                                    # keyboard was not open

    def display_density(self) -> int:
        """Page source positions are already in points (Apple's size unit), so no scaling is needed."""
        return 160

    # ------------------------------------------------------------------ gestures (XCUITest "mobile:" commands)

    def _mobile(self, name: str, args: dict):
        try:
            return self._call("POST", self._s("/execute/sync"), {"script": f"mobile: {name}", "args": [args]})
        except _W3CError as e:
            if e.error == "stale element reference":
                raise ElementNotFound(Locator("id", "(element changed while using it)"), 0) from None
            raise DriverError(f"{name} failed: {e.message}") from None

    def swipe(self, direction: str = "up", loc: Locator | None = None, timeout: float = 10) -> None:
        """Swipe the way the finger moves ("up" shows what is further down), like on Android."""
        args = {"direction": direction}
        if loc:
            args["elementId"] = self._find(loc, timeout)
        self._mobile("swipe", args)

    def long_press(self, loc: Locator, seconds: float, timeout: float) -> None:
        self._mobile("touchAndHold", {"elementId": self._find(loc, timeout, tappable=True), "duration": seconds})

    def double_tap(self, loc: Locator, timeout: float) -> None:
        self._mobile("doubleTap", {"elementId": self._find(loc, timeout, tappable=True)})

    def drag(self, loc: Locator, to: Locator, timeout: float) -> None:
        a = self._el_call("GET", self._find(loc, timeout), "/rect", None) or {}
        b = self._el_call("GET", self._find(to, timeout), "/rect", None) or {}
        mid = lambda r: (r.get("x", 0) + r.get("width", 0) / 2, r.get("y", 0) + r.get("height", 0) / 2)
        (fx, fy), (tx, ty) = mid(a), mid(b)
        self._mobile("dragFromToForDuration", {"fromX": fx, "fromY": fy, "toX": tx, "toY": ty, "duration": 1.0})

    def pinch(self, direction: str, loc: Locator | None = None, timeout: float = 10) -> None:
        args = {"scale": 2.0, "velocity": 1.0} if direction == "out" else {"scale": 0.5, "velocity": -1.0}
        if loc:
            args["elementId"] = self._find(loc, timeout)
        self._mobile("pinch", args)

    # ------------------------------------------------------------------ app state

    def app_state(self) -> str:
        if not self.bundle_id:
            return "unknown"
        try:
            return APP_STATES.get(int(self._mobile("queryAppState", {"bundleId": self.bundle_id})), "unknown")
        except (DriverError, TypeError, ValueError):
            return "unknown"

    def foreground_app(self) -> str:
        try:
            return str((self._mobile("activeAppInfo", {}) or {}).get("bundleId", ""))
        except (DriverError, AttributeError):
            return ""

    def crash_log(self) -> list[str]:
        """iOS keeps crash reports on the device; Test Buddy notices the app is no longer running (the runner
        treats an "APP STOPPED:" line like Android's FATAL EXCEPTION)."""
        state = self.app_state()
        if self.bundle_id and state == "not running":
            return [f"APP STOPPED: the app {self.bundle_id} is no longer running, it most likely crashed",
                    "Its crash report is on the iPhone (Settings > Privacy & Security > Analytics & Improvements > "
                    "Analytics Data) or, for the simulator, in Console.app on the Mac."]
        return []


def _hint(message: str) -> str:
    m = message.lower()
    if "securitytoken" in m or "security token" in m or "unauthorized" in m:
        return " What to do: check the cloud's security token (TB_PERFECTO_TOKEN)."
    if "no device" in m and ("available" in m or "match" in m) or "device is in use" in m:
        return " What to do: no cloud device matched or one was free: loosen TB_CLOUD_MODEL / TB_CLOUD_DEVICE or retry."
    if "could not find a driver" in m or "could not find installed driver" in m:
        return (" What to do: this Appium has no iPhone driver. On a Mac with Xcode run  appium driver install xcuitest"
                " ; from Windows, set the Appium address to a Mac or a device cloud (iPhone tests cannot run on Windows).")
    if "xcode" in m or "xcodebuild" in m or "mac" in m and "only" in m:
        return " What to do: XCUITest needs a Mac with Xcode; run Appium on the Mac and point --appium at it."
    if "webdriveragent" in m or "wda" in m or "code signing" in m or "signing" in m:
        return (" What to do: a real iPhone needs WebDriverAgent signed with your Apple developer team "
                "(appium:xcodeOrgId / appium:xcodeSigningId), or use the simulator.")
    if "unable to find device" in m or "device name" in m or "no device" in m:
        return " What to do: set TB_IOS_DEVICE to a simulator that exists (xcrun simctl list devices), or --udid."
    if ("could not find" in m or "does not exist" in m or "not installed" in m) and ("app" in m or "bundle" in m):
        return " What to do: check app.bundle_id, or give app.path (a .app for the simulator, an .ipa for an iPhone)."
    return ""
