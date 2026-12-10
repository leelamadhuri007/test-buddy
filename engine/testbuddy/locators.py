"""Locators: how a step names an element. Same syntax as live mode: id=, text=, textcontains=, desc=, xpath=, |n.
Websites also: css= (a CSS selector) and testid= (the data-testid attribute).
APIs: json= (a field in the answer, e.g. json=items[0].name) and header= (an answer header)."""
from __future__ import annotations

import json
import re
from dataclasses import dataclass

KINDS = ("id", "text", "textcontains", "desc", "xpath", "css", "testid", "json", "header")
WEB_ONLY = ("css", "testid")
API_ONLY = ("json", "header")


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
    m = re.match(r"^(id|text|textcontains|desc|xpath|css|testid|json|header)=(.+?)(?:\|(\d+))?$", text, re.DOTALL)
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
    if loc.kind in WEB_ONLY or loc.kind in API_ONLY:
        raise LocatorError(f"{loc.kind}= locators only work for {'websites' if loc.kind in WEB_ONLY else 'APIs'}.")
    return "xpath", loc.value
