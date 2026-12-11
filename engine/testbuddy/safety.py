"""Safety: steps that could move money, buy, delete or confirm something irreversible need a person's approval,
even in a test environment. The check is deliberately cautious: a false alarm costs one "yes"."""
from __future__ import annotations

import re

from .plan import Step

RISKY = [
    (r"\b(pay|payment|pay now|transfer|send money|remit|withdraw)\b", "moves money"),
    (r"\b(buy|purchase|place ?((the|an|your|my) )?order|checkout|confirm order|subscribe)\b", "buys or orders something"),
    (r"\b(delete|remove account|close account|deactivate|erase|reset)\b", "deletes or resets something"),
    (r"\b(confirm|submit|authori[sz]e|approve)\b", "confirms an action that may not be undone"),
]


def needs_approval(step: Step) -> str | None:
    """The reason a person must approve this step, or None. Only taps, typing, the touch gestures (long press,
    double tap, drag) and API requests that change something act."""
    if step.action == "request":
        if step.method == "DELETE":
            return "deletes something"
        if step.method in ("GET", "HEAD", "OPTIONS", ""):
            return None
    elif step.action not in ("tap", "type", "long_press", "double_tap", "drag"):
        return None
    text = " ".join((step.target, step.description, "" if step.secret or "{{env:" in step.value else step.value))
    text = text.replace("/", " ")
    text = re.sub(r"(?<=[a-z])(?=[A-Z])", " ", text)            # placeOrderBtn -> place Order Btn
    text = text.lower().replace("_", " ").replace("-", " ").replace("=", " ")
    for pattern, reason in RISKY:
        if re.search(pattern, text):
            return reason
    return None
