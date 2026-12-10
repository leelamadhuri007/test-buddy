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
    back           press the Android Back button
    hide_keyboard  close the on-screen keyboard if it is open
    wait           pause; value = seconds (at most 30)
    open           websites: go to a page; value = an address, or a path relative to app.url
    press          websites: press a key; value = e.g. Enter, Tab, Escape
Locators (target): id=..., text=..., textcontains=..., desc=..., xpath=... ; add |2 for the 2nd match.
Websites also css=... and testid=... (data-testid). desc= finds aria-label, placeholder, title or image alt text.

A website plan has "platform": "web" and "app": {"url": "https://..."}; the test starts on that page.
"""
from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from pathlib import Path

from .locators import WEB_ONLY, LocatorError, parse_locator

ACTIONS = {"tap", "type", "check", "check_not_shown", "scroll_to", "back", "hide_keyboard", "wait", "open", "press"}
WEB_ACTIONS = {"open", "press"}
PLATFORMS = ("android", "web")
NEEDS_TARGET = {"tap", "type", "check", "check_not_shown", "scroll_to"}
MAX_WAIT_SECONDS = 30


class PlanError(ValueError):
    """The plan is not valid. The message lists every problem found."""


@dataclass
class Step:
    action: str
    target: str = ""
    value: str = ""
    description: str = ""

    @property
    def secret(self) -> bool:
        return self.value.startswith("env:")

    def shown_value(self) -> str:
        """The value as it may appear in logs and reports (secrets hidden)."""
        return f"(hidden, from {self.value[4:]})" if self.secret else self.value

    def summary(self) -> str:
        if self.description:
            return self.description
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
    url: str = ""                                   # websites: the start page


def plan_from_dict(data: dict) -> Plan:
    problems: list[str] = []
    if not isinstance(data, dict):
        raise PlanError("The plan must be a JSON object.")
    name = str(data.get("name") or "").strip()
    if not name:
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
        step = Step(action=action, target=str(s.get("target", "") or "").strip(),
                    value=str(s.get("value", "") if s.get("value") is not None else ""),
                    description=str(s.get("description", "") or "").strip())
        if action not in ACTIONS:
            problems.append(f"step {i}: unknown action '{action}'. Use one of: {', '.join(sorted(ACTIONS))}.")
        if action in NEEDS_TARGET and not step.target:
            problems.append(f"step {i} ({action}): 'target' is missing.")
        if action in NEEDS_TARGET - {"scroll_to"} and step.target:
            try:
                parse_locator(step.target)
            except LocatorError as e:
                problems.append(f"step {i} ({action}): {e}")
        if action in WEB_ACTIONS and platform != "web":
            problems.append(f"step {i} ({action}): only for websites.")
        if action in ("open", "press") and not step.value.strip():
            problems.append(f"step {i} ({action}): 'value' is missing (an address for open, a key for press).")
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
    return Plan(name=name, steps=steps, app_package=str(app.get("package", "") or ""),
                app_path=str(app.get("path", "") or ""), instruction=str(data.get("instruction", "") or ""),
                extra={k: v for k, v in data.items() if k not in ("name", "app", "steps", "instruction", "platform")},
                platform=platform, url=url)


def load_plan(path: str | Path) -> Plan:
    try:
        data = json.loads(Path(path).read_text(encoding="utf-8-sig"))
    except FileNotFoundError:
        raise PlanError(f"Plan file not found: {path}") from None
    except json.JSONDecodeError as e:
        raise PlanError(f"The plan is not valid JSON (line {e.lineno}, column {e.colno}): {e.msg}") from None
    return plan_from_dict(data)
