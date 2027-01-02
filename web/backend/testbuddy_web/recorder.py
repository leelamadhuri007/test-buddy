"""Screen recorder: the live device screen (or website) in the browser. Each click is done on the device and becomes a test
step with a robust locator. No AI.

Safety:
- Risky taps (pay, buy, checkout, delete, confirm...) are only done after the person confirms in the page.
- Password fields only accept env:NAME (the value is read from this computer, never stored). Only the names in
  TB_PLAN_VARIABLES can be read; a value typed this way is hidden in the screen's texts (not in its picture).
- One device user at a time: recording and test runs share the device lock.
- A recording nobody touches for 15 minutes is closed.
"""
from __future__ import annotations

import dataclasses
import re
import threading
import time
from typing import Callable

from testbuddy.drivers import DriverError, ElementNotFound
from testbuddy.envfile import PlanVariableError, plan_variable
from testbuddy.locators import parse_locator
from testbuddy.plan import Plan, Step
from testbuddy.redact import MASK, mask_known
from testbuddy.safety import needs_approval
from testbuddy.screen import Element, best_locator, element_at, hide, locator_matches, parse

from .runs import ShuttingDown, free_device

IDLE_LIMIT = 15 * 60


class RecorderError(Exception):
    pass


class Recorder:
    def __init__(self, lock: threading.Lock, driver_factory: Callable[[Plan, dict], object]):
        self._device_lock = lock                 # shared with RunManager
        self._lock = threading.RLock()           # one recorder action at a time
        self.driver_factory = driver_factory
        self.closing = False                     # the server is ending
        self._reset()
        threading.Thread(target=self._watchdog, daemon=True, name="recorder-watchdog").start()

    def _reset(self) -> None:
        self.active = False
        self.driver = None
        self.package = ""
        self.app_path = ""
        self.url = ""                            # websites: the start page (empty = Android app)
        self.steps: list[dict] = []
        self.elements: list[Element] = []
        self.png = b""
        self.version = 0
        self.size = (0, 0)
        self.scrolled = False
        self.message = ""
        self.secrets: set[str] = set()           # values typed from env:NAME
        self.last_used = time.monotonic()

    # ------------------------------------------------------------------ lifecycle

    def start(self, package: str, app_path: str, settings: dict, url: str = "", platform: str = "android") -> dict:
        with self._lock:
            if self.closing:
                raise ShuttingDown()
            url = (url or "").strip()
            if self.active:
                raise RecorderError("A recording is already open. Finish or cancel it first.")
            if url and not re.match(r"^https?://", url):
                raise RecorderError("Enter the full website address, starting with http:// or https://")
            ios = platform == "ios" and not url
            if not url and not package.strip() and not (ios and app_path):
                raise RecorderError("Enter the app's bundle id (for example com.saucelabs.mydemo.app.ios)." if ios
                                    else "Enter the app package (for example com.saucelabs.mydemoapp.android).")
            # the app file itself is checked where the driver is made (appfiles.guard): only the app folders
            if not self._device_lock.acquire(blocking=False):
                raise RecorderError("The device is busy with a test run. Wait for it to finish.")
            try:
                if url:
                    plan = Plan(name="Recording", steps=[], platform="web", url=url)
                else:
                    plan = Plan(name="Recording", steps=[], app_package=package.strip(), app_path=app_path,
                                platform="ios" if ios else "android")
                self.driver = self.driver_factory(plan, {**settings, "app_path": app_path or settings.get("app_path")})
                self.device = self.driver.start()
            except Exception as e:
                text = mask_known(str(e), getattr(self.driver, "secret_values", None) or ())
                driver, self.driver = self.driver, None
                try:                                     # it may have opened a browser before it failed
                    if driver:
                        driver.stop()
                except Exception:
                    pass
                free_device(self._device_lock, driver)
                where = "the website" if url else "the app on the device"
                raise RecorderError(text if text.startswith("Could not open") else f"Could not open {where}: {text}")                     from None
            self.active, self.steps = True, []
            self.package, self.app_path, self.url = ("", "", url) if url else (package.strip(), app_path, "")
            self.ios = ios
            self._snapshot(settle=True)
            return self.state()

    def stop(self) -> str:
        """Returns what may still be open, else nothing."""
        with self._lock:
            if not self.active:
                return ""
            driver = self.driver
            try:
                driver.stop()
            finally:
                self._reset()
                free_device(self._device_lock, driver)
            return getattr(driver, "stop_problem", "")

    def _watchdog(self) -> None:
        while True:
            time.sleep(30)
            if self.active and time.monotonic() - self.last_used > IDLE_LIMIT:
                self.stop()

    # ------------------------------------------------------------------ screen

    def _snapshot(self, settle: bool = False) -> None:
        if settle and hasattr(self.driver, "settle"):
            self.driver.settle()
        self.png = self.driver.screenshot()
        source = self.driver.page_source()
        self.elements = hide(parse(source), self.secrets)
        self.size = _png_size(self.png)
        m = re.search(r'<XCUIElementTypeApplication\b[^>]*?\swidth="(\d+(?:\.\d+)?)"', source)
        if m and float(m.group(1)) > 0 and self.size[0]:        # iPhone: points -> screenshot pixels (2x, 3x)
            k = self.size[0] / float(m.group(1))
            if abs(k - 1) > 0.01:
                self.elements = [dataclasses.replace(e, x1=round(e.x1 * k), y1=round(e.y1 * k), x2=round(e.x2 * k),
                                                     y2=round(e.y2 * k)) for e in self.elements]
        self.version += 1

    def state(self) -> dict:
        page = ""
        if self.active and self.url and hasattr(self.driver, "current_url"):
            try:
                page = mask_known(self.driver.current_url(), self.secrets)
            except Exception:
                page = ""
        return {"active": self.active, "package": self.package, "steps": self.steps, "version": self.version,
                "platform": "web" if self.url else "ios" if getattr(self, "ios", False) else "android",
                "url": self.url, "page": page,
                "width": self.size[0], "height": self.size[1], "message": self.message,
                "elements": [self._describe(e) for e in self.elements if e.identifiable() and e.area > 0]}

    def _describe(self, e: Element) -> dict:
        try:
            loc = best_locator(e, self.elements, self.package)
        except ValueError:
            loc = ""
        return {"locator": loc, "label": e.label(), "text": e.text, "editable": e.editable, "password": e.password,
                "box": [e.x1, e.y1, e.x2, e.y2]}

    # ------------------------------------------------------------------ actions

    def act(self, kind: str, x: float | None = None, y: float | None = None, value: str = "",
            confirm: bool = False) -> dict:
        """Do one action on the device and record it. Returns the new state, or {needs_confirm} for risky taps."""
        with self._lock:
            if not self.active:
                raise RecorderError("No recording is open.")
            self.last_used = time.monotonic()
            self.message = ""
            try:
                return self._act(kind, x, y, value, confirm)
            except ElementNotFound:
                self._snapshot()
                raise RecorderError("That element is gone from the screen. The screen was refreshed: try again.")
            except DriverError as e:
                raise RecorderError(mask_known(f"Device problem: {e}", self.secrets | set(
                    getattr(self.driver, "secret_values", None) or ()))) from None

    def _element(self, x, y) -> tuple[Element, str]:
        if x is None or y is None:
            raise RecorderError("Click on the screen to choose an element.")
        el = element_at(self.elements, float(x), float(y))
        if not el:
            raise RecorderError("There is nothing with a name, text or label at that spot. Try clicking closer "
                                "to a button or text.")
        loc = best_locator(el, self.elements, self.package)
        if not locator_matches(loc, self.elements, self.package):
            raise RecorderError(f"Could not build a reliable locator for that element ({loc}).")
        return el, loc

    def _add(self, step: dict, el: Element | None = None) -> None:
        if self.scrolled and el is not None and el.text and step["action"] != "scroll_to":
            self.steps.append({"action": "scroll_to", "target": el.text,
                               "description": f"Scroll to “{el.label()}”"})
        self.scrolled = False
        self.steps.append(step)

    def _act(self, kind, x, y, value, confirm) -> dict:
        d = self.driver
        if kind == "tap":
            el, loc = self._element(x, y)
            step = {"action": "tap", "target": loc, "description": f"Tap “{el.label()}”"}
            reason = needs_approval(Step("tap", loc, description=step["description"]))
            if reason and not confirm:
                return {**self.state(), "needs_confirm": {"reason": reason, "summary": step["description"],
                                                          "x": x, "y": y}}
            d.tap(parse_locator(loc), 5)
            self._add(step, el)
        elif kind == "type":
            el, loc = self._element(x, y)
            if value == "":
                raise RecorderError("Enter the text to type.")
            secret = value.startswith("env:")
            if el.password and not secret:
                raise RecorderError("This is a password field. Enter env:NAME instead of the password: the value "
                                    "is then read from the environment variable NAME on this computer and never "
                                    "stored.")
            text = value
            if secret:
                try:
                    text = plan_variable(value[4:])
                except PlanVariableError as e:
                    raise RecorderError(str(e)[0].upper() + str(e)[1:] + ".") from None
                if not text:
                    raise RecorderError(f"The environment variable {value[4:]} is not set on this computer. Set it "
                                        "in the terminal before starting Test Buddy.")
                self.secrets.add(text)
            d.type(parse_locator(loc), text, 5)
            shown = f"(hidden, from {value[4:]})" if secret else f"“{value}”"
            self._add({"action": "type", "target": loc, "value": value,
                       "description": f"Type {shown} into “{el.label()}”"}, el)
        elif kind in ("check_text", "check_shown"):
            el, loc = self._element(x, y)
            if kind == "check_text":
                if not el.text:
                    raise RecorderError("That element shows no text. Use “Check it is shown” instead.")
                if MASK in el.text:
                    raise RecorderError("That text holds a secret. Use “Check it is shown” instead.")
                if loc.startswith("text="):
                    description = f"Check “{el.text}” is shown"
                else:
                    name = re.sub(r"(?<=[a-z])(?=[A-Z])|[_-]", " ", el.short_id or el.testid or el.desc).strip()
                    description = f"Check {name} shows “{el.text}”"
                self._add({"action": "check", "target": loc, "value": el.text, "description": description}, el)
            else:
                self._add({"action": "check", "target": loc, "description": f"Check “{el.label()}” is shown"}, el)
            return self.state()                                    # checks do not change the screen
        elif kind == "check_not_shown":
            text = value.strip()
            if not text:
                raise RecorderError("Enter the text that must NOT be on the screen.")
            loc = f"text={text}"
            if locator_matches(loc, self.elements, self.package):
                raise RecorderError(f"“{text}” is on the screen right now, so this check would fail.")
            self._add({"action": "check_not_shown", "target": loc, "description": f"Check “{text}” is not shown"})
            return self.state()
        elif kind in ("long_press", "double_tap"):
            if self.url:
                raise RecorderError("Long press and double tap are for Android apps.")
            el, loc = self._element(x, y)
            what = "Long press" if kind == "long_press" else "Double tap"
            step = {"action": kind, "target": loc, "description": f"{what} “{el.label()}”"}
            if kind == "long_press":
                step["value"] = "1"
            reason = needs_approval(Step(kind, loc, description=step["description"]))
            if reason and not confirm:
                return {**self.state(), "needs_confirm": {"reason": reason, "summary": step["description"],
                                                          "x": x, "y": y, "kind": kind}}
            if kind == "long_press":
                d.long_press(parse_locator(loc), 1.0, 5)
            else:
                d.double_tap(parse_locator(loc), 5)
            self._add(step, el)
        elif kind in ("swipe_left", "swipe_right"):
            if self.url:
                raise RecorderError("Swiping left and right is for Android apps.")
            direction = kind.split("_")[1]
            d.swipe(direction)
            self._add({"action": "swipe", "value": direction, "description": f"Swipe {direction}"})
        elif kind == "back":
            d.back()
            self._add({"action": "back", "description": "Press Back"})
        elif kind == "open":
            if not self.url:
                raise RecorderError("Opening an address only works for websites.")
            address = value.strip()
            if not address:
                raise RecorderError("Enter the address to open (a full address or a path like /cart).")
            d.open(address)
            self._add({"action": "open", "value": address, "description": f"Open {address}"})
        elif kind == "press":
            if not self.url:
                raise RecorderError("Pressing keys only works for websites.")
            key = value.strip() or "Enter"
            if not re.match(r"^[A-Za-z0-9+]{1,30}$", key):
                raise RecorderError("Enter a key name such as Enter, Tab or Escape.")
            d.press(key)
            self._add({"action": "press", "value": key, "description": f"Press {key}"})
        elif kind == "hide_keyboard":
            d.hide_keyboard()
            self._add({"action": "hide_keyboard", "description": "Hide the keyboard"})
        elif kind in ("scroll_down", "scroll_up"):
            d.swipe("up" if kind == "scroll_down" else "down")
            self.scrolled = True                                   # the next element step gets a scroll_to first
        elif kind == "wait":
            try:
                seconds = float(value or 2)
            except ValueError:
                raise RecorderError("Wait needs a number of seconds.") from None
            if not 0 < seconds <= 30:
                raise RecorderError("Wait between 1 and 30 seconds.")
            time.sleep(seconds)
            self._add({"action": "wait", "value": f"{seconds:g}", "description": f"Wait {seconds:g} seconds"})
        elif kind == "refresh":
            pass
        else:
            raise RecorderError(f"Unknown action: {kind}")
        self._snapshot(settle=True)
        return self.state()

    def set_steps(self, steps: list[dict]) -> dict:
        """The page edited descriptions or removed steps. Only those two changes are accepted."""
        with self._lock:
            if not self.active:
                raise RecorderError("No recording is open.")
            known = {(s["action"], s.get("target", ""), s.get("value", "")) for s in self.steps}
            for s in steps:
                if (s.get("action"), s.get("target", ""), s.get("value", "")) not in known:
                    raise RecorderError("Only descriptions can be edited here; change steps in the plan editor.")
            self.steps = [{k: v for k, v in s.items() if k in ("action", "target", "value", "description")}
                          for s in steps]
            return self.state()

    def undo(self) -> dict:
        with self._lock:
            if self.steps:
                self.steps.pop()
                self.message = "Removed the last step. The screen was not changed back: if needed, go back on the " \
                               "screen yourself (the Back button records a step)."
            return self.state()

    def plan(self, name: str, instruction: str = "", steps: list[dict] | None = None) -> dict:
        steps = steps if steps is not None else self.steps
        if self.url:
            return {"name": name.strip(), "instruction": instruction.strip(), "platform": "web",
                    "app": {"url": self.url}, "steps": steps}
        if getattr(self, "ios", False):
            body = {"name": name.strip(), "instruction": instruction.strip(), "platform": "ios",
                    "app": {"bundle_id": self.package} if self.package else {}, "steps": steps}
        else:
            body = {"name": name.strip(), "instruction": instruction.strip(), "app": {"package": self.package},
                    "steps": steps}
        if self.app_path:
            body["app"]["path"] = self.app_path
        return body


def _png_size(png: bytes) -> tuple[int, int]:
    if png[:8] == b"\x89PNG\r\n\x1a\n" and len(png) >= 24:
        return int.from_bytes(png[16:20], "big"), int.from_bytes(png[20:24], "big")
    return (0, 0)
