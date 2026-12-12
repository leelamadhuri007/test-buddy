"""Safety: steps that could move money, buy, delete or confirm something irreversible need a person's approval,
even in a test environment. The check is deliberately cautious: a false alarm costs one "yes".

API requests are judged by their HTTP method first:
    GET, HEAD, OPTIONS      read only: no approval
    POST, PUT, PATCH        can change data: approval (API_CHANGE), or the more specific reason below
    DELETE                  deletes something: approval
Other methods are refused when the plan is checked (plan.METHODS). A load test may only read (GET or HEAD); one that
would change data needs approval too, before a single request is sent.

Runs without a person (CI) can approve plain API changes up front with `testbuddy run --approve-api-changes`
(preapproved_api_change): POST, PUT and PATCH requests whose words are not risky. Deleting, paying, ordering and
confirming still need a person, so they stay blocked there.
"""
from __future__ import annotations

import re

from .plan import Step

READ_METHODS = ("GET", "HEAD", "OPTIONS")
CHANGE_METHODS = ("POST", "PUT", "PATCH")
API_CHANGE = "sends a request that can change data"
DELETES = "deletes something"

RISKY = [
    (r"\b(pay|payment|pay now|transfer|send money|remit|withdraw)\b", "moves money"),
    (r"\b(buy|purchase|place ?((the|an|your|my) )?order|checkout|confirm order|subscribe)\b", "buys or orders something"),
    (r"\b(delete|remove account|close account|deactivate|erase|reset)\b", "deletes or resets something"),
    (r"\b(confirm|submit|authori[sz]e|approve)\b", "confirms an action that may not be undone"),
]


def _risky_words(step: Step) -> str | None:
    text = " ".join((step.target, step.description, "" if step.secret or "{{env:" in step.value else step.value))
    text = text.replace("/", " ")
    text = re.sub(r"(?<=[a-z])(?=[A-Z])", " ", text)            # placeOrderBtn -> place Order Btn
    text = text.lower().replace("_", " ").replace("-", " ").replace("=", " ")
    for pattern, reason in RISKY:
        if re.search(pattern, text):
            return reason
    return None


def needs_approval(step: Step) -> str | None:
    """The reason a person must approve this step, or None. Only taps, typing, the touch gestures (long press,
    double tap, drag), API requests that change something and load tests that would change something act."""
    if step.action in ("request", "load_test"):
        method = step.method
        if method in READ_METHODS or (step.action == "request" and method == ""):
            return None
        if method == "DELETE":
            return DELETES
        return _risky_words(step) or API_CHANGE         # POST, PUT, PATCH and anything unexpected
    if step.action not in ("tap", "type", "long_press", "double_tap", "drag"):
        return None
    return _risky_words(step)


def preapproved_api_change(step: Step, reason: str | None) -> bool:
    """True for the steps `--approve-api-changes` approves without asking: a POST, PUT or PATCH request whose only
    reason is that it can change data (no paying, ordering, deleting or confirming words)."""
    return step.action == "request" and step.method in CHANGE_METHODS and reason == API_CHANGE
