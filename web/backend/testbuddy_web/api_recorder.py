"""API recorder: send a request from the browser, see the answer, click a value to check or save it. Every action
becomes a step of an API plan. No AI.

Safety (same rules as the screen recorder):
- Requests that delete, pay or order something are only sent after the person confirms.
- Secrets: a password or token typed as plain text into a body field or header with such a name is refused; use
  {{env:NAME}} (read from this computer) or a value saved from an earlier answer, like {{token}}.
- Answers shown in the page have secret fields masked.
- A recording nobody touches for 15 minutes is closed.
"""
from __future__ import annotations

import json
import re
import threading
import time

from testbuddy.drivers import DriverError, StepFailed
from testbuddy.drivers.api import MASK, SECRET_KEY, ApiDriver, FieldNotFound, as_text, mask_json
from testbuddy.redact import mask_headers, mask_text, mask_url
from testbuddy.locators import Locator
from testbuddy.plan import METHODS, Step
from testbuddy.safety import needs_approval

IDLE_LIMIT = 15 * 60
_TEMPLATE = re.compile(r"^\s*(\{\{[^}]+\}\}\s*)+$|^\s*Bearer\s+\{\{[^}]+\}\}\s*$")


class ApiRecorderError(Exception):
    pass


def _plain_secrets(data, path="") -> list[str]:
    """Paths of secret-looking fields that hold a literal value instead of {{env:NAME}} or {{saved}}."""
    out = []
    if isinstance(data, dict):
        for k, v in data.items():
            p = f"{path}.{k}" if path else str(k)
            if SECRET_KEY.search(str(k)) and isinstance(v, str) and v and not _TEMPLATE.match(v):
                out.append(p)
            out += _plain_secrets(v, p)
    elif isinstance(data, list):
        for i, v in enumerate(data):
            out += _plain_secrets(v, f"{path}[{i}]")
    return out


class ApiRecorder:
    def __init__(self):
        self._lock = threading.RLock()
        self._reset()
        threading.Thread(target=self._watchdog, daemon=True, name="api-recorder-watchdog").start()

    def _reset(self) -> None:
        self.active = False
        self.url = ""
        self.driver: ApiDriver | None = None
        self.headers: dict = {}
        self.steps: list[dict] = []
        self.message = ""
        self.last_used = time.monotonic()

    def _watchdog(self) -> None:
        while True:
            time.sleep(30)
            if self.active and time.monotonic() - self.last_used > IDLE_LIMIT:
                self.stop()

    # ------------------------------------------------------------------ lifecycle

    def start(self, url: str, headers: dict | None = None) -> dict:
        with self._lock:
            url = (url or "").strip()
            if self.active:
                raise ApiRecorderError("An API recording is already open. Finish or cancel it first.")
            if not re.match(r"^https?://", url):
                raise ApiRecorderError("Enter the API's base address, starting with http:// or https://")
            headers = {str(k): str(v) for k, v in (headers or {}).items()}
            bad = [k for k, v in headers.items() if SECRET_KEY.search(k) and not _TEMPLATE.match(v)]
            if bad:
                raise ApiRecorderError(f"The header {bad[0]} holds a secret: use {{{{env:NAME}}}} instead of the "
                                       "value itself.")
            driver = ApiDriver(url, headers=headers)
            try:
                driver.start()
            except DriverError as e:
                raise ApiRecorderError(str(e)) from None
            self._reset()
            self.active, self.url, self.driver, self.headers = True, url, driver, headers
            return self.state()

    def stop(self) -> None:
        with self._lock:
            self._reset()

    # ------------------------------------------------------------------ state

    def state(self) -> dict:
        answer = None
        d = self.driver
        if self.active and d and d.last:
            last = d.last
            known = d.secret_values
            body = mask_json(last["json"], known) if last["json"] is not None else None
            answer = {"method": last["method"], "url": mask_url(last["url"], known), "status": last["status"],
                      "ms": last["ms"], "json": body,
                      "text": "" if body is not None else mask_text(last["body"][:20000], known),
                      "headers": mask_headers(last["headers"], known)}
        return {"active": self.active, "url": self.url, "headers": self.headers, "steps": self.steps,
                "saved": sorted(d.vars) if d else [], "answer": answer, "message": self.message}

    # ------------------------------------------------------------------ actions

    def _touch(self):
        if not self.active:
            raise ApiRecorderError("No API recording is open.")
        self.last_used = time.monotonic()
        self.message = ""

    def send(self, method: str, path: str, body: str = "", headers: dict | None = None, confirm: bool = False,
             description: str = "") -> dict:
        with self._lock:
            self._touch()
            method = (method or "").upper()
            if method not in METHODS:
                raise ApiRecorderError(f"Choose a method: {', '.join(METHODS)}.")
            path = (path or "").strip()
            if not path:
                raise ApiRecorderError("Enter the path, for example /products.")
            body = (body or "").strip()
            if body:
                try:
                    parsed = json.loads(body)
                except ValueError:
                    raise ApiRecorderError("The body is not valid JSON.") from None
                plain = _plain_secrets(parsed)
                if plain:
                    raise ApiRecorderError(f"The field {plain[0]} holds a secret. Enter {{{{env:NAME}}}} instead: "
                                           "the value is then read from the environment variable NAME on this "
                                           "computer and never stored.")
                body = json.dumps(parsed, ensure_ascii=False)
            headers = {str(k): str(v) for k, v in (headers or {}).items() if str(k).strip()}
            bad = [k for k, v in headers.items() if SECRET_KEY.search(k) and not _TEMPLATE.match(v)]
            if bad:
                raise ApiRecorderError(f"The header {bad[0]} holds a secret: use a saved value like "
                                       "Bearer {{token}}, or {{env:NAME}}.")
            from urllib.parse import parse_qsl, urlsplit
            in_address = [k for k, v in parse_qsl(urlsplit(path).query, keep_blank_values=True)
                          if SECRET_KEY.search(k) and v and not _TEMPLATE.match(v)]
            if in_address:
                raise ApiRecorderError(f"The address part {in_address[0]}= holds a secret. Enter {{{{env:NAME}}}} "
                                       "instead: the value is then read from the environment variable NAME on this "
                                       "computer and never stored.")
            step = {"action": "request", "target": f"{method} {path}",
                    "description": description.strip() or f"Send {method} {path}"}
            if body:
                step["body"] = json.loads(body)
            if headers:
                step["headers"] = headers
            reason = needs_approval(Step("request", f"{method} {path}", body, step["description"], headers))
            if reason and not confirm:
                return {**self.state(), "needs_confirm": {"reason": reason, "summary": step["description"]}}
            try:
                self.driver.request(method, path, body, headers)
            except StepFailed as e:
                raise ApiRecorderError(str(e)[0].upper() + str(e)[1:] + ".") from None
            except DriverError as e:
                raise ApiRecorderError(str(e)) from None
            self.steps.append(step)
            return self.state()

    def check(self, kind: str, path: str = "", value: str | None = None) -> dict:
        """kind: status (the last status), time (value = max ms), field (path = json path or header:Name; the
        current value, or value given), exists, absent."""
        with self._lock:
            self._touch()
            d = self.driver
            if not d.last:
                raise ApiRecorderError("Send a request first.")
            if kind == "status":
                self.steps.append({"action": "check_status", "value": str(d.last["status"]),
                                   "description": f"The status is {d.last['status']}"})
            elif kind == "time":
                limit = str(value or max(1000, d.last["ms"] * 3))
                if not limit.isdigit():
                    raise ApiRecorderError("Enter a number of milliseconds.")
                self.steps.append({"action": "check_time", "value": limit,
                                   "description": f"The answer comes within {limit} ms"})
            elif kind in ("field", "exists", "absent"):
                loc = self._loc(path)
                try:
                    current = d.value_of(loc)
                except FieldNotFound:
                    current = None
                    if kind != "absent":
                        raise ApiRecorderError(f"The answer has no {path}.") from None
                if kind == "absent":
                    if current is not None:
                        raise ApiRecorderError(f"The answer has {path} right now, so this check would fail.")
                    self.steps.append({"action": "check_not_shown", "target": str(loc),
                                       "description": f"The answer has no {loc.value}"})
                elif kind == "exists":
                    self.steps.append({"action": "check", "target": str(loc),
                                       "description": f"The answer has {loc.value}"})
                else:
                    shown = as_text(current) if value is None else str(value)
                    if (SECRET_KEY.search(loc.value.split(".")[-1]) or d.mask(shown) != shown) and value is None:
                        raise ApiRecorderError("That value is a secret: save it instead of checking it, or check "
                                               "that it exists.")
                    self.steps.append({"action": "check", "target": str(loc), "value": shown,
                                       "description": f"Check {loc.value}"})
            else:
                raise ApiRecorderError(f"Unknown check: {kind}")
            return self.state()

    def save(self, path: str, name: str) -> dict:
        with self._lock:
            self._touch()
            if not self.driver.last:
                raise ApiRecorderError("Send a request first.")
            name = (name or "").strip()
            if not re.match(r"^[A-Za-z_][A-Za-z0-9_]{0,40}$", name):
                raise ApiRecorderError("The name must be letters, digits or _, like token or order_id.")
            loc = self._loc(path)
            try:
                self.driver.save(loc, name)
            except FieldNotFound:
                raise ApiRecorderError(f"The answer has no {path}.") from None
            self.steps.append({"action": "save", "target": str(loc), "value": name,
                               "description": f"Keep {loc.value} as {{{{{name}}}}}"})
            return self.state()

    @staticmethod
    def _loc(path: str) -> Locator:
        path = (path or "").strip()
        if path.lower().startswith("header:"):
            return Locator("header", path[7:].strip())
        if not path:
            raise ApiRecorderError("Choose a value in the answer.")
        return Locator("json", path)

    def set_steps(self, steps: list[dict]) -> dict:
        """Only descriptions can be edited and steps removed here."""
        with self._lock:
            self._touch()
            key = lambda s: (s.get("action"), s.get("target", ""), json.dumps(s.get("value", s.get("body")),
                                                                              sort_keys=True))
            known = {key(s) for s in self.steps}
            for s in steps:
                if key(s) not in known:
                    raise ApiRecorderError("Only descriptions can be edited here; change steps in the plan editor.")
            by_key = {key(s): s for s in self.steps}
            self.steps = [{**by_key[key(s)], "description": str(s.get("description", ""))} for s in steps]
            return self.state()

    def undo(self) -> dict:
        with self._lock:
            if self.steps:
                self.steps.pop()
                self.message = "Removed the last step. A request that was sent is not undone on the server."
            return self.state()

    def plan(self, name: str, instruction: str = "", steps: list[dict] | None = None) -> dict:
        app = {"url": self.url}
        if self.headers:
            app["headers"] = self.headers
        return {"name": name.strip(), "instruction": instruction.strip(), "platform": "api", "app": app,
                "steps": steps if steps is not None else self.steps}
