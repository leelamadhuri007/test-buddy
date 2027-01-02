"""Maestro flows (https://maestro.dev): turn an Android plan into a Maestro flow, and a Maestro flow into a plan.

    plan_to_flow(plan) -> YAML text          (also: python -m testbuddy export plan.json --to maestro)
    flow_to_plan(yaml_text) -> (plan dict, notes)   (python -m testbuddy import flow.yaml)

Plan -> flow keeps Test Buddy's rules: secrets stay environment variables (${NAME}, given to Maestro with
-e NAME=...), and steps Test Buddy asks a person about stop the flow unless TB_APPROVE_RISKY is "yes".
Not possible in Maestro: drag, pinch and xpath= locators (the export says so instead of guessing).

Flow -> plan converts the common commands (launchApp, tapOn, inputText, eraseText, assertVisible,
assertNotVisible, scroll, scrollUntilVisible, swipe, back, hideKeyboard, longPressOn, doubleTapOn,
waitForAnimationToEnd, pressKey Back/Enter). Anything else is listed in the notes, never silently dropped, and the
plan is checked like any other plan. Reading YAML needs PyYAML (pip install pyyaml); writing does not.
"""
from __future__ import annotations

import json
import re

from .hints import python
from .locators import parse_locator
from .plan import Plan, PlanError, Step, plan_from_dict
from .safety import needs_approval
from .untrusted import TooComplex, load_yaml


class MaestroError(ValueError):
    pass


_REGEX_CHARS = set(".^$*+?()[]{}|\\")
_ENV = re.compile(r"\{\{\s*env:([A-Za-z_][A-Za-z0-9_]*)\s*\}\}")


def _y(s: str) -> str:
    """A YAML string (JSON strings are valid YAML)."""
    return json.dumps(s, ensure_ascii=False)


def _exact(text: str) -> str:
    """Maestro matches text as a regular expression: escape it so it matches exactly."""
    return "".join("\\" + c if c in _REGEX_CHARS else c for c in text)


def _selector(target: str, text: str = "") -> dict:
    loc = parse_locator(target)
    sel: dict = {}
    if loc.kind == "id":
        sel["id"] = loc.value.split(":id/")[-1]
    elif loc.kind in ("text", "desc"):
        sel["text"] = _exact(loc.value)          # Maestro's text also matches content descriptions
    elif loc.kind == "textcontains":
        sel["text"] = ".*" + _exact(loc.value) + ".*"
    else:
        raise MaestroError(f"{loc.kind}= locators ({target}) cannot be used in Maestro: use id=, text= or desc=.")
    if text:
        if "text" in sel:
            raise MaestroError(f"Maestro cannot check the text of {target}: use an id= locator for this check.")
        sel["text"] = _exact(text)
    if loc.index > 1:
        sel["index"] = loc.index - 1               # Maestro counts from 0
    return sel


# Test Buddy's screen swipe: from 71% to 29% of the height (up/down) or 78% to 22% of the width (left/right).
SCREEN_SWIPES = {"up": ("50%, 71%", "50%, 29%"), "down": ("50%, 29%", "50%, 71%"),
                 "left": ("78%, 50%", "22%, 50%"), "right": ("22%, 50%", "78%, 50%")}


def _direction(start: str, end: str) -> str:
    """The way the finger moves between two Maestro points ("50%, 70%" or "540, 1500")."""
    try:
        (x1, y1), (x2, y2) = ([float(v.strip().rstrip("%")) for v in p.split(",")] for p in (start, end))
    except ValueError:
        return ""
    dx, dy = x2 - x1, y2 - y1
    if abs(dy) >= abs(dx):
        return "up" if dy < 0 else "down"
    return "left" if dx < 0 else "right"


def _value(step: Step) -> str:
    if step.secret:
        return "${" + step.value[4:] + "}"
    return _ENV.sub(lambda m: "${" + m.group(1) + "}", step.value)


def _sel_lines(command: str, sel: dict, indent: str) -> list[str]:
    return [f"{indent}- {command}:"] + [f"{indent}    {k}: {v if isinstance(v, int) else _y(v)}"
                                         for k, v in sel.items()]


def plan_to_flow(plan: Plan) -> str:
    if plan.platform != "android":
        raise MaestroError("Maestro flows are for Android app plans.")
    if not plan.app_package:
        raise MaestroError("The plan has no app package (app.package): Maestro needs the appId.")
    secrets = sorted({s.value[4:] for s in plan.steps if s.secret}
                     | {m for s in plan.steps for m in _ENV.findall(s.value)})
    risky = [(i, s, needs_approval(s)) for i, s in enumerate(plan.steps, 1) if needs_approval(s)]
    out = [f"# {plan.name}", "#", "# Exported from Test Buddy as a Maestro flow. Run it with:",
           "#   maestro test " + " ".join(f"-e {n}=..." for n in secrets) + (" " if secrets else "") + "<this file>"]
    if secrets:
        out += ["# Secrets are read from these values, never written here: " + ", ".join(secrets)]
    if risky:
        out += ["# RISKY steps (" + ", ".join(str(i) for i, _, _ in risky) + ") stop the flow unless you add "
                "-e TB_APPROVE_RISKY=yes (only in a test environment)."]
    if plan.instruction:
        out += ["#", "# " + plan.instruction]
    safe_name = re.sub(r'\s*[<>:"/\\|?*]\s*', " - ", plan.name).strip(" -")  # Maestro uses it as a file name
    out += [f"appId: {_y(plan.app_package)}", f"name: {_y(safe_name)}"]
    out += ["---", "- launchApp:", "    clearState: true    # like Test Buddy: start the app with its data cleared"]
    for i, s in enumerate(plan.steps, 1):
        out.append(f"# {i}. {s.summary()}")
        reason = needs_approval(s)
        if reason:
            out += ["- assertTrue:",
                    "    condition: ${typeof TB_APPROVE_RISKY !== 'undefined' && TB_APPROVE_RISKY == 'yes'}",
                    f"    label: {_y(f'RISKY step {i} ({reason}): set TB_APPROVE_RISKY=yes to allow it')}"]
        a = s.action
        if a == "tap":
            out += _sel_lines("tapOn", _selector(s.target), "")
        elif a == "type":
            out += _sel_lines("tapOn", _selector(s.target), "") + ["- eraseText", f"- inputText: {_y(_value(s))}"]
        elif a == "check":
            out += _sel_lines("assertVisible", _selector(s.target, s.value), "")
        elif a == "check_not_shown":
            out += _sel_lines("assertNotVisible", _selector(s.target), "")
        elif a == "scroll_to":
            out += ["- scrollUntilVisible:", "    element:", f"        text: {_y(_exact(s.target))}",
                    "    direction: DOWN"]
        elif a == "back":
            out.append("- back")
        elif a == "hide_keyboard":
            out.append("- hideKeyboard")
        elif a == "wait":
            out += ["- waitForAnimationToEnd:", f"    timeout: {int(float(s.value) * 1000)}"]
        elif a == "swipe":
            if s.target:
                out += ["- swipe:", f"    direction: {s.value.upper()}", "    from:"]
                out += [f"        {k}: {v if isinstance(v, int) else _y(v)}" for k, v in _selector(s.target).items()]
            else:                                # the same finger movement as Test Buddy's screen swipe
                start, end = SCREEN_SWIPES[s.value]
                out += ["- swipe:", f"    start: {_y(start)}", f"    end: {_y(end)}", "    duration: 450"]
        elif a == "long_press":
            out += _sel_lines("longPressOn", _selector(s.target), "")
        elif a == "double_tap":
            out += _sel_lines("doubleTapOn", _selector(s.target), "")
        else:
            raise MaestroError(f"Step {i} ({a}) cannot be done in Maestro"
                               + (": it has no drag or pinch commands." if a in ("drag", "pinch") else "."))
    return "\n".join(out) + "\n"


# ------------------------------------------------------------------------------------------ flow -> plan

def _unexact(text: str) -> tuple[str, bool]:
    """(plain text, True) when the Maestro text is plain or only escaped; ("", False) for a real pattern."""
    plain, i = [], 0
    while i < len(text):
        c = text[i]
        if c == "\\" and i + 1 < len(text) and text[i + 1] in _REGEX_CHARS:
            plain.append(text[i + 1])
            i += 2
            continue
        if c in _REGEX_CHARS:
            return "", False
        plain.append(c)
        i += 1
    return "".join(plain), True


def _target(sel, notes: list[str], where: str) -> tuple[str, str]:
    """(Test Buddy locator, expected text) for a Maestro selector (a text, or a map with id/text/index)."""
    if isinstance(sel, str):
        sel = {"text": sel}
    if not isinstance(sel, dict):
        raise MaestroError(f"{where}: cannot read the element {sel!r}.")
    unknown = sorted(set(sel) - {"id", "text", "index", "label", "optional"})
    if unknown:
        notes.append(f"{where}: ignored {', '.join(unknown)} (not supported by Test Buddy).")
    idx = f"|{int(sel['index']) + 1}" if "index" in sel else ""
    text = str(sel.get("text", "")) if sel.get("text") is not None else ""
    if "id" in sel:
        tid = str(sel["id"]).split(":id/")[-1]
        plain = _unexact(text)[0] if text else ""
        if text and not plain:
            notes.append(f"{where}: the text pattern {text!r} was not kept (Test Buddy checks exact text).")
        return f"id={tid}{idx}", plain
    if text:
        plain, ok = _unexact(text)
        if ok:
            return f"text={plain}{idx}", ""
        m = re.fullmatch(r"\.\*(.+?)\.\*", text)
        if m and _unexact(m.group(1))[1]:
            return f"textcontains={_unexact(m.group(1))[0]}{idx}", ""
        raise MaestroError(f"{where}: the text pattern {text!r} cannot be turned into a Test Buddy locator.")
    raise MaestroError(f"{where}: the element has no id or text.")


def _from_value(text: str) -> str:
    m = re.fullmatch(r"\$\{([A-Za-z_][A-Za-z0-9_]*)\}", text.strip())
    if m:
        return "env:" + m.group(1)
    return re.sub(r"\$\{([A-Za-z_][A-Za-z0-9_]*)\}", r"{{env:\1}}", text)


def flow_to_plan(text: str, name: str = "") -> tuple[dict, list[str]]:
    """A Maestro flow (YAML) as a Test Buddy plan dict, plus notes on what was not converted."""
    try:
        import yaml
        docs = load_yaml(text)
    except ImportError:
        raise MaestroError("Reading Maestro flows needs PyYAML: in the Test Buddy folder run  "
                           f"{python()} -m pip install pyyaml") from None
    except TooComplex as e:
        raise MaestroError(str(e)) from None
    except (yaml.YAMLError, ValueError) as e:        # ValueError: e.g. a number with thousands of digits
        raise MaestroError(f"This is not valid YAML: {str(e).splitlines()[0]}") from None
    if len(docs) == 1 and isinstance(docs[0], list):
        config, commands = {}, docs[0]
    elif len(docs) >= 2 and isinstance(docs[0], dict) and isinstance(docs[1], list):
        config, commands = docs[0], docs[1]
    else:
        raise MaestroError("This does not look like a Maestro flow (appId, then --- and a list of commands).")
    try:
        return _convert(config, commands, name)
    except (MaestroError, PlanError):
        raise
    except (AttributeError, KeyError, OverflowError, TypeError, ValueError):    # a word where a number belongs, ...
        raise MaestroError("This Maestro flow is not laid out as expected: a part of it has the wrong type.") from None


def _convert(config: dict, commands: list, name: str) -> tuple[dict, list[str]]:
    notes: list[str] = []
    steps: list[dict] = []
    field = ""                                   # the element tapped last: inputText types into it
    for n, cmd in enumerate(commands, 1):
        if isinstance(cmd, str):
            key, arg = cmd, None
        elif isinstance(cmd, dict) and len(cmd) == 1:
            key, arg = next(iter(cmd.items()))
        else:
            notes.append(f"command {n}: not understood, skipped.")
            continue
        where = f"command {n} ({key})"
        if key in ("launchApp", "stopApp", "clearState", "eraseText"):
            if key == "launchApp" and n > 1:
                notes.append(f"{where}: the app is started once at the beginning in Test Buddy; skipped.")
            continue
        if key == "tapOn":
            target, _ = _target(arg, notes, where)
            steps.append({"action": "tap", "target": target})
            field = target
        elif key == "inputText":
            if not field:
                raise MaestroError(f"{where}: Test Buddy needs to know which field to type into; tap the field "
                                   "first (tapOn) in the flow.")
            if steps and steps[-1]["action"] == "tap" and steps[-1]["target"] == field:
                steps.pop()                      # tapOn + inputText = one "type" step
            steps.append({"action": "type", "target": field, "value": _from_value(str(arg))})
        elif key == "assertVisible":
            target, expected = _target(arg, notes, where)
            steps.append({"action": "check", "target": target, **({"value": expected} if expected else {})})
        elif key == "assertNotVisible":
            steps.append({"action": "check_not_shown", "target": _target(arg, notes, where)[0]})
        elif key == "scroll":
            steps.append({"action": "swipe", "value": "up"})
        elif key == "scrollUntilVisible":
            element = (arg or {}).get("element") if isinstance(arg, dict) else None
            target = _target(element, notes, where)[0] if element is not None else ""
            if not target.startswith("text="):
                raise MaestroError(f"{where}: Test Buddy scrolls to a text; give the element a text.")
            steps.append({"action": "scroll_to", "target": target[5:].split("|")[0]})
        elif key == "swipe":
            direction = str(arg.get("direction", "")).lower() if isinstance(arg, dict) else ""
            if not direction and isinstance(arg, dict) and arg.get("start") and arg.get("end"):
                direction = _direction(str(arg["start"]), str(arg["end"]))
            if direction not in ("up", "down", "left", "right"):
                raise MaestroError(f"{where}: only swipes with a direction (or start and end) can be converted.")
            step = {"action": "swipe", "value": direction}
            if arg.get("from") is not None:
                step["target"] = _target(arg["from"], notes, where)[0]
            steps.append(step)
        elif key in ("back", "hideKeyboard"):
            steps.append({"action": "back" if key == "back" else "hide_keyboard"})
        elif key == "pressKey" and str(arg).lower() == "back":
            steps.append({"action": "back"})
        elif key == "longPressOn":
            steps.append({"action": "long_press", "target": _target(arg, notes, where)[0]})
        elif key == "doubleTapOn":
            steps.append({"action": "double_tap", "target": _target(arg, notes, where)[0]})
        elif key == "waitForAnimationToEnd":
            ms = (arg or {}).get("timeout", 2000) if isinstance(arg, dict) else 2000
            steps.append({"action": "wait", "value": f"{min(max(int(ms) / 1000, 0.5), 30):g}"})
        elif key in ("assertTrue",) and isinstance(arg, dict) and "TB_APPROVE_RISKY" in str(arg.get("condition")):
            continue                             # Test Buddy's own risky-step guard: Test Buddy asks instead
        else:
            notes.append(f"{where}: not converted (Test Buddy has no such step).")
    if not steps:
        raise MaestroError("No steps could be converted from this flow.")
    plan = {"name": str(config.get("name") or name or "Imported Maestro flow"), "platform": "android",
            "app": {"package": str(config.get("appId", ""))}, "steps": steps,
            "instruction": "Imported from a Maestro flow."}
    try:
        plan_from_dict(plan)                     # the same checks as every plan
    except PlanError as e:
        raise MaestroError(str(e)) from None
    if not plan["app"]["package"]:
        notes.append("The flow has no appId: set the app package before running.")
    return plan, notes
