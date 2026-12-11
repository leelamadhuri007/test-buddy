"""Locators: how a step names an element. Same syntax as live mode: id=, text=, textcontains=, desc=, xpath=, |n.
Websites also: css= (a CSS selector) and testid= (the data-testid attribute).
APIs: json= (a field in the answer, e.g. json=items[0].name) and header= (an answer header).
iPhone apps: id= is the accessibility identifier (or, when the app sets none, the label), text= the label or value,
desc= the accessibility label; also predicate= (an iOS predicate string, e.g. type == "XCUIElementTypeButton" AND
label BEGINSWITH "Add") and chain= (an iOS class chain, e.g. **/XCUIElementTypeCell[`name == "row"`])."""
from __future__ import annotations

import json
import re
from dataclasses import dataclass

KINDS = ("id", "text", "textcontains", "desc", "xpath", "css", "testid", "json", "header", "predicate", "chain")
WEB_ONLY = ("css", "testid")
API_ONLY = ("json", "header")
IOS_ONLY = ("predicate", "chain")


class LocatorError(ValueError):
    pass


@dataclass(frozen=True)
class Locator:
    kind: str
    value: str
    index: int = 1          # 1 = first match

    def __str__(self) -> str:
        return f"{self.kind}={self.value}" + (f"|{self.index}" if self.index != 1 else "")


def parse_locator(text: str) -> Locator:
    text = (text or "").strip()
    m = re.match(r"^(id|text|textcontains|desc|xpath|css|testid|json|header|predicate|chain)=(.+?)(?:\|(\d+))?$",
                 text, re.DOTALL)
    if not m:
        raise LocatorError(f"'{text}' is not a locator. Use id=..., text=..., textcontains=..., desc=... or xpath=..."
                           " (websites also css=... and testid=...; add |2 for the 2nd match).")
    index = int(m.group(3) or 1)
    if index < 1:
        raise LocatorError(f"'{text}': the match number after | starts at 1.")
    return Locator(m.group(1), m.group(2), index)


def java_string(s: str) -> str:
    """A string literal for UiSelector expressions (JSON escaping matches Java's for these characters)."""
    return json.dumps(s)


def android_strategy(loc: Locator, app_package: str) -> tuple[str, str]:
    """(Appium strategy, selector) for an Android (UiAutomator2) session."""
    if loc.kind == "id":
        full = loc.value if ":id/" in loc.value or not app_package else f"{app_package}:id/{loc.value}"
        return "id", full
    if loc.kind == "text":
        return "-android uiautomator", f"new UiSelector().text({java_string(loc.value)})"
    if loc.kind == "textcontains":
        return "-android uiautomator", f"new UiSelector().textContains({java_string(loc.value)})"
    if loc.kind == "desc":
        return "accessibility id", loc.value
    _only_check(loc, "android")
    return "xpath", loc.value


def _only_check(loc: Locator, here: str) -> None:
    for kinds, where in ((WEB_ONLY, "websites"), (API_ONLY, "APIs"), (IOS_ONLY, "iPhone apps")):
        if loc.kind in kinds and where != here:
            raise LocatorError(f"{loc.kind}= locators only work for {where}.")


def predicate_string(s: str) -> str:
    """A quoted string for an iOS predicate (NSPredicate): double quotes, backslash escapes."""
    return '"' + s.replace("\\", "\\\\").replace('"', '\\"') + '"'


def ios_strategy(loc: Locator) -> tuple[str, str]:
    """(Appium strategy, selector) for an iOS (XCUITest) session."""
    q = predicate_string(loc.value)
    if loc.kind == "id":
        return "accessibility id", loc.value
    if loc.kind == "text":
        return "-ios predicate string", f"label == {q} OR value == {q}"
    if loc.kind == "textcontains":
        return "-ios predicate string", f"label CONTAINS {q} OR value CONTAINS {q}"
    if loc.kind == "desc":
        return "-ios predicate string", f"label == {q}"
    if loc.kind == "predicate":
        return "-ios predicate string", loc.value
    if loc.kind == "chain":
        return "-ios class chain", loc.value
    _only_check(loc, "iPhone apps")
    return "xpath", loc.value
