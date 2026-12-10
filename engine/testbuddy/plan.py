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
Locators (target): id=..., text=..., textcontains=..., desc=..., xpath=... ; add |2 for the 2nd match.
"""
from __future__ import annotations

import json
from dataclasses import dataclass, field
from pathlib import Path

from .locators import LocatorError, parse_locator

ACTIONS = {"tap", "type", "check", "check_not_shown", "scroll_to", "back", "hide_keyboard", "wait"}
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
                 "scroll_to": "Scroll to", "back": "Press Back", "hide_keyboard": "Hide keyboard", "wait": "Wait"}
        text = f"{words.get(self.action, self.action)} {self.target}".strip()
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
                extra={k: v for k, v in data.items() if k not in ("name", "app", "steps", "instruction")})


def load_plan(path: str | Path) -> Plan:
    try:
        data = json.loads(Path(path).read_text(encoding="utf-8-sig"))
    except FileNotFoundError:
        raise PlanError(f"Plan file not found: {path}") from None
    except json.JSONDecodeError as e:
        raise PlanError(f"The plan is not valid JSON (line {e.lineno}, column {e.colno}): {e.msg}") from None
    return plan_from_dict(data)
