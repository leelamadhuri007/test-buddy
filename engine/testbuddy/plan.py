"""Test plans: what to do on the device, one step at a time.

A plan is JSON (written by a person today, by the AI planner later):

    {
      "name": "Add the backpack to the cart",
      "instruction": "the plain-English request this plan came from (optional)",
      "app": {"package": "com.example.app"},
      "steps": [
        {"action": "tap",   "target": "id=productIV|1", "description": "Open the first product"},
        {"action": "type",  "target": "id=passwordET", "value": "env:TEST_PASSWORD"},
        {"action": "check", "target": "id=cartTV", "value": "1", "description": "Cart badge shows 1"}
      ]
    }

Actions:
    tap            tap the element
    type           type value into the element (value "env:NAME" = read a secret from an environment variable;
                   it is typed but never shown in output or reports)
    check          the element is shown; with a value, its text must equal the value
    check_not_shown  the element is NOT on the screen (waits briefly first)
    scroll_to      scroll until an element with this text is visible (target = the text)
    back           press the Android Back button (iPhone: the navigation bar's back button, else a swipe from the
                   left edge)
    hide_keyboard  close the on-screen keyboard if it is open
    wait           pause; value = seconds (at most 30)
    open           websites: go to a page; value = an address, or a path relative to app.url
    press          websites: press a key; value = e.g. Enter, Tab, Escape
Gestures (Android and iPhone apps):
    swipe          value up, down, left or right (the way the finger moves: "up" shows what is further down);
                   with a target, swipes on that element (a carousel, a list), else on the whole screen
    long_press     press and hold the element; value = seconds (optional, default 1, at most 10)
    double_tap     tap the element twice quickly
    drag           drag the element (target) and drop it on another element (value = its locator)
    pinch          value "out" (zoom in, fingers apart) or "in" (zoom out); on the target element or the screen
Locators (target): id=..., text=..., textcontains=..., desc=..., xpath=... ; add |2 for the 2nd match.
Websites also css=... and testid=... (data-testid). desc= finds aria-label, placeholder, title or image alt text.

An iPhone plan has "platform": "ios" and "app": {"bundle_id": "com.example.app"} (and "path": a .app for the
simulator or an .ipa for a real iPhone, to install it). It needs Appium with the XCUITest driver on a Mac, or a
device cloud. iPhone locators also: predicate=... (an iOS predicate string) and chain=... (an iOS class chain).

A website plan has "platform": "web" and "app": {"url": "https://..."}; the test starts on that page.

An API plan has "platform": "api" and "app": {"url": "https://api.example.com", "headers": {...}} (headers sent with
every request, optional). Its steps:
    request        target "METHOD /path" (or a full address); optional "body" (JSON) and "headers"
    check_status   value: the expected status, e.g. 200, 201 or 2xx
    check          target json=path (e.g. json=items[0].name, json=items.length) or header=Name; with a value the
                   answer must hold exactly that value, without one the field must exist
    check_not_shown  the field is NOT in the answer
    save           target json=path, value: a name; later steps use {{name}} in the path, body or headers
    check_time     value: the most milliseconds the last request may take
    wait
Secrets: {{env:NAME}} anywhere in a path, body or header reads the environment variable NAME; it is sent but never
written to results or reports (nor are tokens, passwords or saved values with such names).
"""
from __future__ import annotations

import json
import os
import re
from dataclasses import dataclass, field
from pathlib import Path

from .locators import API_ONLY, IOS_ONLY, WEB_ONLY, LocatorError, parse_locator

GESTURES = {"swipe", "long_press", "double_tap", "drag", "pinch"}
ACTIONS = {"tap", "type", "check", "check_not_shown", "scroll_to", "back", "hide_keyboard", "wait", "open", "press",
           "request", "check_status", "save", "check_time"} | GESTURES | {"check_accessibility", "check_speed", "load_test"}
WEB_ACTIONS = {"open", "press"}
DIRECTIONS = ("up", "down", "left", "right")
MAX_LONG_PRESS = 10
API_ACTIONS = {"request", "check_status", "check", "check_not_shown", "save", "check_time", "wait", "load_test"}
METHODS = ("GET", "POST", "PUT", "PATCH", "DELETE", "HEAD", "OPTIONS")
PLATFORMS = ("android", "ios", "web", "api")


def app_file_exists(path: str) -> bool:
    """An app to install is on this computer: an .apk/.ipa file, or an iPhone simulator app, which is a folder
    ending in .app (macOS shows it as one file)."""
    return os.path.isfile(path) or (os.path.isdir(path) and path.rstrip("/\\").lower().endswith(".app"))
NEEDS_TARGET = {"tap", "type", "check", "check_not_shown", "scroll_to", "long_press", "double_tap", "drag"}
MAX_WAIT_SECONDS = 30


class PlanError(ValueError):
    """The plan is not valid. The message lists every problem found."""


@dataclass
class Step:
    action: str
    target: str = ""
    value: str = ""
    description: str = ""
    headers: dict = field(default_factory=dict)     # API request steps only

    @property
    def method(self) -> str:
        return self.target.split(None, 1)[0].upper() if self.action in ("request", "load_test") and self.target else ""

    @property
    def path(self) -> str:
        parts = self.target.split(None, 1)
        return parts[1].strip() if self.action in ("request", "load_test") and len(parts) > 1 else ""

    @property
    def secret(self) -> bool:
        return self.value.startswith("env:")

    def shown_value(self) -> str:
        """The value as it may appear in logs and reports (secrets hidden)."""
        return f"(hidden, from {self.value[4:]})" if self.secret else self.value

    def summary(self) -> str:
        if self.description:
            return self.description
        if self.action == "request":
            return f"Send {self.target}"
        if self.action == "check_status":
            return f"Check the status is {self.value}"
        if self.action == "save":
            return f"Save {self.target} as {{{{{self.value}}}}}"
        if self.action == "check_time":
            return f"Check the answer took at most {self.value} ms"
        if self.action == "check_accessibility":
            from .quality import QualityError, parse_a11y_value
            try:
                level = parse_a11y_value(self.value)[0]
            except QualityError:
                level = self.value
            return f"Check accessibility ({level} or worse fails)" + (f" in {self.target}" if self.target else "")
        if self.action == "check_speed":
            return f"Check the page speed: {self.value}"
        if self.action == "load_test":
            return f"Load test {self.target}" + (f": {self.value}" if self.value else "")
        if self.action == "swipe":
            return f"Swipe {self.value}" + (f" on {self.target}" if self.target else "")
        if self.action == "pinch":
            return ("Zoom in" if self.value == "out" else "Zoom out") + (f" on {self.target}" if self.target else "")
        if self.action == "drag":
            return f"Drag {self.target} to {self.value}"
        if self.action == "long_press":
            return f"Long press {self.target}" + (f" for {self.value}s" if self.value else "")
        if self.action == "double_tap":
            return f"Double tap {self.target}"
        words = {"tap": "Tap", "type": "Type into", "check": "Check", "check_not_shown": "Check not shown",
                 "scroll_to": "Scroll to", "back": "Press Back", "hide_keyboard": "Hide keyboard", "wait": "Wait",
                 "open": "Open", "press": "Press"}
        text = f"{words.get(self.action, self.action)} {self.target}".strip()
        if self.action in ("open", "press"):
            return f"{words[self.action]} {self.value}"
        if self.value and self.action != "wait":
            text += f" = {self.shown_value()}" if self.action == "check" else f": {self.shown_value()}"
        elif self.action == "wait":
            text += f" {self.value}s"
        return text


@dataclass
class Plan:
    name: str
    steps: list[Step]
    app_package: str = ""
    app_path: str = ""
    instruction: str = ""
    extra: dict = field(default_factory=dict)
    platform: str = "android"
    url: str = ""                                   # websites: the start page; APIs: the base address
    headers: dict = field(default_factory=dict)     # APIs: headers sent with every request
    source: dict = field(default_factory=dict, repr=False)   # the JSON it came from (test data is filled from it)
    source_dir: str = ""                            # the plan file's folder (for a data file next to it)


def plan_from_dict(data: dict) -> Plan:
    problems: list[str] = []
    if not isinstance(data, dict):
        raise PlanError("The plan must be a JSON object.")
    raw_name = data.get("name")
    name = raw_name.strip() if isinstance(raw_name, str) else ""
    if raw_name is not None and not isinstance(raw_name, str):
        problems.append("'name' must be text.")
    elif not name:
        problems.append("'name' is missing.")
    app = data.get("app") or {}
    if not isinstance(app, dict):
        problems.append("'app' must be an object like {\"package\": \"com.example\"}.")
        app = {}
    platform = str(data.get("platform") or "android").strip().lower()
    if platform not in PLATFORMS:
        problems.append(f"'platform' must be one of: {', '.join(PLATFORMS)}.")
    url = str(app.get("url", "") or "").strip()
    if platform == "web" and not re.match(r"^(https?|file)://", url):
        problems.append("A website plan needs 'app': {\"url\": \"https://...\"} (the page the test starts on).")
    if platform == "api" and not re.match(r"^https?://", url):
        problems.append("An API plan needs 'app': {\"url\": \"https://...\"} (the address all request paths start from).")
    if platform == "ios" and not (app.get("bundle_id") or app.get("path")):
        problems.append("An iPhone plan needs 'app': {\"bundle_id\": \"com.example.app\"} (and optionally \"path\": the "
                        ".app or .ipa file to install).")
    if platform == "ios" and app.get("package"):
        problems.append("iPhone apps have a 'bundle_id', not a 'package' (that is Android).")
    app_headers = app.get("headers") or {}
    if not isinstance(app_headers, dict) or not all(isinstance(v, str) for v in app_headers.values()):
        problems.append("'app.headers' must be an object of text values, like {\"Accept\": \"application/json\"}.")
        app_headers = {}
    raw_steps = data.get("steps")
    if not isinstance(raw_steps, list) or not raw_steps:
        problems.append("'steps' must be a non-empty list.")
        raw_steps = []
    steps = []
    for i, s in enumerate(raw_steps, 1):
        if not isinstance(s, dict):
            problems.append(f"step {i}: must be an object.")
            continue
        action = str(s.get("action", "")).strip()
        value = s.get("value")
        if "body" in s and s["body"] is not None:                       # request body as JSON
            value = s["body"] if isinstance(s["body"], str) else json.dumps(s["body"], ensure_ascii=False)
        headers = s.get("headers") or {}
        if not isinstance(headers, dict) or not all(isinstance(v, str) for v in headers.values()):
            problems.append(f"step {i}: 'headers' must be an object of text values.")
            headers = {}
        step = Step(action=action, target=str(s.get("target", "") or "").strip(),
                    value=str(value if value is not None else ""),
                    description=str(s.get("description", "") or "").strip(), headers=dict(headers))
        if action not in ACTIONS:
            problems.append(f"step {i}: unknown action '{action}'. Use one of: {', '.join(sorted(ACTIONS))}.")
        if platform == "api":
            _check_api_step(i, step, problems)
            steps.append(step)
            continue
        if action in ("request", "check_status", "save", "check_time", "load_test"):
            problems.append(f"step {i} ({action}): only for API tests.")
        if action in ("check_accessibility", "check_speed"):
            _check_quality(i, step, platform, problems)
        if action in NEEDS_TARGET and not step.target:
            problems.append(f"step {i} ({action}): 'target' is missing.")
        if action in (NEEDS_TARGET - {"scroll_to"} | {"swipe", "pinch"}) and step.target and "{{" not in step.target:
            try:
                parse_locator(step.target)
            except LocatorError as e:
                problems.append(f"step {i} ({action}): {e}")
        if action in GESTURES:
            _check_gesture(i, step, platform, problems)
        if action in WEB_ACTIONS and platform != "web":
            problems.append(f"step {i} ({action}): only for websites.")
        if action in ("open", "press") and not step.value.strip():
            problems.append(f"step {i} ({action}): 'value' is missing (an address for open, a key for press).")
        if step.target.split("=", 1)[0] in API_ONLY:
            problems.append(f"step {i} ({action}): {step.target.split('=', 1)[0]}= targets only work for API tests.")
        if platform != "ios" and step.target.split("=", 1)[0] in IOS_ONLY:
            problems.append(f"step {i} ({action}): {step.target.split('=', 1)[0]}= locators only work for iPhone apps.")
        if platform != "web" and step.target.split("=", 1)[0] in WEB_ONLY:
            problems.append(f"step {i} ({action}): {step.target.split('=', 1)[0]}= locators only work for websites.")
        if action == "type" and step.value == "":
            problems.append(f"step {i} (type): 'value' is missing.")
        if action == "wait":
            try:
                if not 0 < float(step.value or 0) <= MAX_WAIT_SECONDS:
                    raise ValueError
            except ValueError:
                problems.append(f"step {i} (wait): 'value' must be a number of seconds from 0 to {MAX_WAIT_SECONDS}.")
        steps.append(step)
    if problems:
        raise PlanError("The plan has problems:\n- " + "\n- ".join(problems))
    return Plan(name=name, steps=steps, app_package=str(app.get("package", "") or app.get("bundle_id", "") or ""),
                app_path=str(app.get("path", "") or ""), instruction=str(data.get("instruction", "") or ""),
                extra={k: v for k, v in data.items() if k not in ("name", "app", "steps", "instruction", "platform")},
                platform=platform, url=url, headers=dict(app_headers), source=data)


def _check_gesture(i: int, step: Step, platform: str, problems: list[str]) -> None:
    a = step.action
    if platform not in ("android", "ios"):
        problems.append(f"step {i} ({a}): gestures are only for Android and iPhone apps.")
    if a == "swipe" and step.value not in DIRECTIONS:
        problems.append(f"step {i} (swipe): 'value' must be up, down, left or right (the way the finger moves).")
    if a == "pinch" and step.value not in ("in", "out"):
        problems.append(f"step {i} (pinch): 'value' must be out (zoom in) or in (zoom out).")
    if a == "long_press" and step.value:
        try:
            if not 0 < float(step.value) <= MAX_LONG_PRESS:
                raise ValueError
        except ValueError:
            problems.append(f"step {i} (long_press): 'value' must be a number of seconds from 0 to {MAX_LONG_PRESS}.")
    if a == "drag":
        if not step.value:
            problems.append(f"step {i} (drag): 'value' is missing: the locator of where to drop it.")
        else:
            try:
                parse_locator(step.value)
            except LocatorError as e:
                problems.append(f"step {i} (drag): where to drop it: {e}")


def _check_quality(i: int, step: Step, platform: str, problems: list[str]) -> None:
    from .quality import QualityError, parse_a11y_value, parse_speed_value
    a = step.action
    if a == "check_speed" and platform != "web":
        problems.append(f"step {i} (check_speed): only for websites.")
    if a == "check_accessibility" and step.target and (platform != "web" or not step.target.startswith("css=")):
        problems.append(f"step {i} (check_accessibility): 'target' is empty (the whole screen) or, on websites, "
                        "css=... for a part of the page.")
    try:
        (parse_a11y_value if a == "check_accessibility" else parse_speed_value)(step.value)
    except QualityError as e:
        problems.append(f"step {i} ({a}): {e}.")


def _check_api_step(i: int, step: Step, problems: list[str]) -> None:
    a = step.action
    if a not in API_ACTIONS:
        problems.append(f"step {i}: '{a}' is not an API step. Use one of: {', '.join(sorted(API_ACTIONS))}.")
        return
    if a == "request":
        if step.method not in METHODS or not step.path:
            problems.append(f"step {i} (request): 'target' must be a method and a path, like \"GET /products\" "
                            f"or \"POST /cart\" (methods: {', '.join(METHODS)}).")
        if step.value and "{{" not in step.value:
            try:
                json.loads(step.value)
            except (ValueError, RecursionError):              # RecursionError: nested too deeply
                problems.append(f"step {i} (request): the body is not valid JSON.")
    elif a == "check_status":
        if not re.match(r"^[1-5](\d\d|xx)$", step.value.strip()):
            problems.append(f"step {i} (check_status): 'value' must be a status like 200, 404 or 2xx.")
    elif a in ("check", "check_not_shown", "save"):
        kind = step.target.split("=", 1)[0]
        if kind not in ("json", "header") or "=" not in step.target or not step.target.split("=", 1)[1]:
            problems.append(f"step {i} ({a}): 'target' must be json=path (e.g. json=items[0].name) or header=Name.")
        if a == "save" and not re.match(r"^[A-Za-z_][A-Za-z0-9_]{0,40}$", step.value):
            problems.append(f"step {i} (save): 'value' must be a name (letters, digits, _), used later as {{{{name}}}}.")
    elif a == "load_test":
        if step.method not in ("GET", "HEAD") or not step.path:
            problems.append(f"step {i} (load_test): 'target' must be GET or HEAD and a path, like \"GET /products\" "
                            "(load tests only read, so they cannot create or change anything).")
        from .quality import QualityError, parse_load_value
        try:
            parse_load_value(step.value)
        except QualityError as e:
            problems.append(f"step {i} (load_test): {e}.")
    elif a == "check_time":
        if not step.value.strip().isdigit() or not 0 < int(step.value) <= 600000:
            problems.append(f"step {i} (check_time): 'value' must be a number of milliseconds.")
    elif a == "wait":
        try:
            if not 0 < float(step.value or 0) <= MAX_WAIT_SECONDS:
                raise ValueError
        except ValueError:
            problems.append(f"step {i} (wait): 'value' must be a number of seconds from 0 to {MAX_WAIT_SECONDS}.")


def read_plan_json(path: str | Path) -> dict:
    try:
        return json.loads(Path(path).read_text(encoding="utf-8-sig"))
    except FileNotFoundError:
        raise PlanError(f"Plan file not found: {path}") from None
    except json.JSONDecodeError as e:
        raise PlanError(f"The plan is not valid JSON (line {e.lineno}, column {e.colno}): {e.msg}") from None


def load_plan(path: str | Path) -> Plan:
    """The plan as written (test data placeholders not filled in: use load_plans to run it)."""
    plan = plan_from_dict(read_plan_json(path))
    plan.source_dir = str(Path(path).parent)
    return plan


def plans_from_dict(data: dict, base_dir: str | Path | None = None, seed=None) -> list[Plan]:
    """The plans to run: one per test data row (or just one), placeholders filled in (see testdata.py)."""
    from .testdata import DataError, expand
    plan_from_dict(data)                                     # the plan's own problems first
    try:
        filled = expand(data, base_dir, seed)
    except DataError as e:
        raise PlanError(str(e)) from None
    return [plan_from_dict(d) for d in filled]


def load_plans(path: str | Path, seed=None) -> list[Plan]:
    return plans_from_dict(read_plan_json(path), Path(path).parent, seed)
