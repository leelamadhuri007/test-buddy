"""Healing: an element was not found. Which element on the screen is most likely the same thing?

Only suggests. A person decides whether to use a suggestion; a test is never changed silently, because a changed
button name can also be a real app bug."""
from __future__ import annotations

import re
from difflib import SequenceMatcher

from .locators import parse_locator
from .screen import Element, best_locator, parse

MIN_SCORE = 0.6


def _words(s: str) -> str:
    s = re.sub(r"(?<=[a-z0-9])(?=[A-Z])", " ", s.split(":id/")[-1])
    s = re.sub(r"[_\-.]+", " ", s).lower()
    s = re.sub(r"\b(btn|bt)\b", "button", s)
    s = re.sub(r"\b(tv|txt)\b", "text", s)
    s = re.sub(r"\b(et|edt)\b", "edit", s)
    s = re.sub(r"\b(iv|img)\b", "image", s)
    return " ".join(s.split())


def similarity(a: str, b: str) -> float:
    a, b = _words(a), _words(b)
    if not a or not b:
        return 0.0
    if a == b:
        return 1.0
    ratio = SequenceMatcher(None, a, b).ratio()
    wa, wb = set(a.split()), set(b.split())
    overlap = len(wa & wb) / max(len(wa), len(wb))
    return max(ratio, overlap * 0.95)


def suggest(locator: str, page_source: str, app_package: str = "", limit: int = 3) -> list[dict]:
    """[{locator, score (0-100), reason, element}] best first."""
    try:
        loc = parse_locator(locator)
    except ValueError:
        return []
    if loc.kind in ("xpath", "css"):
        return []
    wanted = loc.value
    elements = parse(page_source)
    fields = {"id": (("short_id", 1.0), ("testid", 0.9), ("text", 0.8), ("desc", 0.8)),
              "testid": (("testid", 1.0), ("short_id", 0.9), ("text", 0.8), ("desc", 0.8)),
              "text": (("text", 1.0), ("desc", 0.9), ("short_id", 0.7)),
              "textcontains": (("text", 1.0), ("desc", 0.9), ("short_id", 0.7)),
              "desc": (("desc", 1.0), ("text", 0.9), ("short_id", 0.7))}[loc.kind]
    scored: dict[str, dict] = {}
    for el in elements:
        if not el.identifiable() or el.area == 0:
            continue
        best, why = 0.0, ""
        for attr, weight in fields:
            value = getattr(el, attr)
            if not value:
                continue
            if loc.kind == "textcontains" and attr == "text" and wanted.lower() in value.lower():
                s = 0.95
            else:
                s = similarity(wanted, value) * weight
            if s > best:
                best, why = s, f"{'id' if attr == 'short_id' else attr} \"{value}\""
        if best < MIN_SCORE:
            continue
        try:
            new = best_locator(el, elements, app_package)
        except ValueError:
            continue
        if new == locator:
            continue
        if new not in scored or scored[new]["score"] < round(best * 100):
            scored[new] = {"locator": new, "score": round(best * 100),
                           "reason": f"{why} looks like \"{wanted}\" ({round(best * 100)}% similar)",
                           "element": _brief(el)}
    return sorted(scored.values(), key=lambda s: -s["score"])[:limit]


def _brief(el: Element) -> dict:
    return {"id": el.short_id, "text": el.text, "desc": el.desc, "class": el.cls.split(".")[-1],
            "bounds": [el.x1, el.y1, el.x2, el.y2]}
