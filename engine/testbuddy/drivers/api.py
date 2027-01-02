"""API driver: sends HTTP requests and checks the answers. Standard library only (urllib).

The driver keeps the last answer, so check / save steps read from it, and the values saved by `save` steps, which
later steps use as {{name}}. {{env:NAME}} reads a secret from the environment.

Evidence for each step is the request and the answer as text (see evidence()), with secrets masked: values read
from the environment, saved values whose names look secret, password/token/secret fields in JSON, and the
Authorization, Cookie and Set-Cookie headers.

Where requests may go is decided by netpolicy (TB_DEPLOYMENT, TB_ALLOWED_HOSTS, TB_ALLOW_PRIVATE_NETWORK): every
address is checked when the connection is made, including after each redirect, and credentials are not carried to
another site by a redirect.
"""
from __future__ import annotations

import json
import re
import socket
import time
import urllib.error
import urllib.request
from urllib.parse import urljoin, urlparse

from .. import netpolicy
from ..locators import Locator
from ..netpolicy import NetworkPolicyError
from .. import redact
from ..envfile import PlanVariableError, plan_variable
from ..redact import secret_name
from . import DriverError, ElementNotFound, StepFailed

MASK = redact.MASK
SECRET_KEY = redact.SECRET_NAME              # one list of secret-looking names for the whole of Test Buddy
_VAR = re.compile(r"\{\{\s*(env:)?([A-Za-z_][A-Za-z0-9_]*)\s*\}\}")
MAX_BODY = 2_000_000


class FieldNotFound(ElementNotFound):
    def __init__(self, locator: Locator):
        Exception.__init__(self, f"the answer has no {'header' if locator.kind == 'header' else 'field'} "
                                 f"{locator.value}")
        self.locator = locator


def _path_parts(path: str) -> list:
    """items[0].name, items.0.name and $.items[0].name all mean the same."""
    path = path.strip()
    if path.startswith("$"):
        path = path[1:].lstrip(".")
    parts = []
    for token in re.findall(r"[^.\[\]]+|\[-?\d+\]", path):
        parts.append(int(token[1:-1]) if token.startswith("[") else (int(token) if token.isdigit() else token))
    return parts


def lookup(data, path: str):
    """The value at path, or raise KeyError. A last part 'length' gives the length of a list, text or object."""
    cur = data
    parts = _path_parts(path)
    if not parts:
        return cur
    for i, part in enumerate(parts):
        last = i == len(parts) - 1
        if isinstance(cur, list) and isinstance(part, int):
            if not -len(cur) <= part < len(cur):
                raise KeyError(path)
            cur = cur[part]
        elif isinstance(cur, dict) and str(part) in cur:
            cur = cur[str(part)]
        elif last and part == "length" and isinstance(cur, (list, str, dict)):
            return len(cur)
        else:
            raise KeyError(path)
    return cur


def as_text(value) -> str:
    """How a JSON value is compared with an expected text: text as is, everything else as JSON (true, 3, 4.5)."""
    if isinstance(value, str):
        return value
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"))


def keys_of(data, prefix: str = "", limit: int = 400) -> list[str]:
    """Every field path in the answer (lists: the first item only), for healing suggestions."""
    out: list[str] = []

    def walk(node, pre):
        if len(out) >= limit:
            return
        if isinstance(node, dict):
            for k, v in node.items():
                p = f"{pre}.{k}" if pre else k
                out.append(p)
                walk(v, p)
        elif isinstance(node, list) and node:
            out.append(f"{pre}.length" if pre else "length")
            walk(node[0], f"{pre}[0]")
    walk(data, prefix)
    return out


def env_names(text: str) -> list[str]:
    """The names in every {{env:NAME}} of the text."""
    return [m.group(2) for m in _VAR.finditer(text or "") if m.group(1)]


def _template(v) -> bool:
    return isinstance(v, str) and bool(_VAR.fullmatch(v.strip()))


def mask_json(data, known=()):
    return redact.mask_json(data, known)


def _fast_local(url: str) -> tuple[str, str]:
    """On Windows, "localhost" is tried over IPv6 first, which costs about 2 seconds when the server only listens on
    IPv4. Returns (address to connect to, Host header): 127.0.0.1 when it answers there, otherwise unchanged."""
    u = urlparse(url)
    if u.hostname != "localhost":
        return url, ""
    port = u.port or (443 if u.scheme == "https" else 80)
    if u.scheme == "https":
        return url, ""                                   # keep the name for certificate checks
    try:
        with socket.create_connection(("127.0.0.1", port), timeout=1):
            pass
    except OSError:
        return url, ""
    return u._replace(netloc=u.netloc.replace("localhost", "127.0.0.1", 1)).geturl(), u.netloc


class ApiDriver:
    has_screen = False

    def __init__(self, base_url: str, headers: dict | None = None, request_timeout: float = 30.0):
        self.base_url = base_url.rstrip("/") + "/"
        self.headers = dict(headers or {})
        self.request_timeout = request_timeout
        self.vars: dict[str, str] = {}
        self.secret_values: set[str] = set()
        self.last: dict | None = None            # {method, url, request_headers, request_body, status, headers, body, json, ms}

    # ------------------------------------------------------------------ session

    def start(self) -> dict:
        u = urlparse(_fast_local(self.base_url)[0])
        port = u.port or (443 if u.scheme == "https" else 80)
        try:
            addresses = netpolicy.check_url(self.base_url)
        except NetworkPolicyError as e:
            raise DriverError(f"The API address is not allowed: {e}") from None
        if u.hostname == "127.0.0.1":                    # localhost answered on IPv4 (see _fast_local)
            addresses = ["127.0.0.1"]
        last = None
        for addr in addresses:                           # only addresses the policy checked
            try:
                with socket.create_connection((addr, port), timeout=10):
                    return {"platform": "API", "url": self.base_url}
            except OSError as e:
                last = e
        raise DriverError(f"Could not reach the API at {redact.mask_url(self.base_url)}: "
                          f"{getattr(last, 'strerror', None) or last}")

    def stop(self) -> None:
        self.vars.clear()

    # ------------------------------------------------------------------ variables and secrets

    def fill(self, text: str) -> str:
        """Replace {{name}} with saved values and {{env:NAME}} with secrets from the environment."""
        def sub(m):
            env, name = m.group(1), m.group(2)
            if env:
                try:
                    val = plan_variable(name)
                except PlanVariableError as e:
                    raise StepFailed(str(e)) from None
                if not val:
                    raise StepFailed(f"the environment variable {name} is not set (it holds a value this request "
                                     "sends)")
                self.secret_values.add(val)
                return val
            if name not in self.vars:
                raise StepFailed(f"{{{{{name}}}}} has no value yet: save it in an earlier step "
                                 f"(save json=... as {name})")
            return self.vars[name]
        return _VAR.sub(sub, text or "")

    def mask(self, text: str) -> str:
        """Secrets this run read from the environment, wherever they appear."""
        return redact.mask_known(text, self.secret_values)

    def _said(self, method: str, path: str) -> str:
        """'GET /path' as error messages may show it: secret query values and known secrets masked."""
        return f"{method} {redact.mask_url(path, self.secret_values)}"

    # ------------------------------------------------------------------ actions

    def request(self, method: str, path: str, body: str = "", headers: dict | None = None) -> None:
        url = urljoin(self.base_url, self.fill(path).lstrip("/")) if not re.match(r"^https?://", path) \
            else self.fill(path)
        sent_headers = {k: self.fill(v) for k, v in {**self.headers, **(headers or {})}.items()}
        data = None
        if body:
            data = self.fill(body).encode("utf-8")
            sent_headers.setdefault("Content-Type", "application/json")
        sent_headers.setdefault("Accept", "application/json")
        sent_headers.setdefault("User-Agent", "TestBuddy")
        try:
            netpolicy.check_url(url)
        except NetworkPolicyError as e:
            raise DriverError(f"{self._said(method, path)} is not allowed: {self.mask(str(e))}") from None
        target, host = _fast_local(url)
        req = urllib.request.Request(target, data=data, method=method,
                                     headers={**sent_headers, **({"Host": host} if host else {})})
        note = ""
        t0 = time.monotonic()
        try:
            with netpolicy.opener(secret_header=secret_name).open(req, timeout=self.request_timeout) as r:
                status, resp_headers, raw = r.status, dict(r.headers.items()), r.read(MAX_BODY)
        except urllib.error.HTTPError as e:
            status, resp_headers = e.code, dict((e.headers or {}).items())
            raw = e.read(MAX_BODY) if e.fp else b""
            if str(e.reason).startswith("redirect refused"):
                note = f"{e.reason} (the redirect was not followed)"
        except NetworkPolicyError as e:
            raise DriverError(f"{self._said(method, path)} is not allowed: {self.mask(str(e))}") from None
        except (socket.timeout, TimeoutError):
            raise StepFailed(f"no answer from {self._said(method, path)} within {self.request_timeout:.0f} "
                             "seconds") from None
        except urllib.error.URLError as e:
            if isinstance(e.reason, (socket.timeout, TimeoutError)):
                raise StepFailed(f"no answer from {self._said(method, path)} within {self.request_timeout:.0f} "
                                 "seconds") from None
            raise DriverError(f"Could not reach the API at {redact.mask_url(url, self.secret_values)}: "
                              f"{self.mask(str(e.reason))}") from None
        ms = round((time.monotonic() - t0) * 1000)
        text = raw.decode("utf-8", errors="replace")
        try:
            parsed = json.loads(text) if text.strip() else None
        except ValueError:
            parsed = None
        self.last = {"method": method, "url": url, "request_headers": sent_headers,
                     "request_body": data.decode("utf-8", errors="replace") if data else "",
                     "status": status, "headers": resp_headers, "body": text, "json": parsed, "ms": ms,
                     "note": note}

    def url_for(self, path: str) -> str:
        return urljoin(self.base_url, self.fill(path).lstrip("/")) if not re.match(r"^https?://", path)             else self.fill(path)

    def sender(self, method: str, path: str, headers: dict | None = None, body: str = "", stopped=lambda: False):
        """A function that sends this request once and returns (status or None, ms): for load tests. Saved values
        and secrets are filled in once; answers are not kept. Once stopped() is true, redirects are not followed."""
        url = self.url_for(path)
        sent = {k: self.fill(v) for k, v in {**self.headers, **(headers or {})}.items()}
        sent.setdefault("Accept", "application/json")
        sent.setdefault("User-Agent", "TestBuddy (load test)")
        data = self.fill(body).encode("utf-8") if body else None
        if data:
            sent.setdefault("Content-Type", "application/json")
        try:                                             # after filling: a refused variable does not even look up a name
            netpolicy.check_url(url)
        except NetworkPolicyError as e:
            raise DriverError(f"{self._said(method, path)} is not allowed: {self.mask(str(e))}") from None
        target, host = _fast_local(url)
        if host:
            sent["Host"] = host

        open_checked = netpolicy.opener(secret_header=secret_name, stopped=stopped).open

        def send():
            req = urllib.request.Request(target, data=data, method=method, headers=sent)
            t0 = time.monotonic()
            try:
                with open_checked(req, timeout=self.request_timeout) as r:
                    r.read(MAX_BODY)
                    status = r.status
            except urllib.error.HTTPError as e:
                status = e.code
            except (urllib.error.URLError, OSError, NetworkPolicyError):
                status = None
            return status, (time.monotonic() - t0) * 1000
        return send

    def _need_answer(self) -> dict:
        if not self.last:
            raise StepFailed("no request has been sent yet: add a request step first")
        return self.last

    def status(self) -> int:
        return self._need_answer()["status"]

    def elapsed_ms(self) -> int:
        return self._need_answer()["ms"]

    def value_of(self, loc: Locator):
        last = self._need_answer()
        if loc.kind == "header":
            for k, v in last["headers"].items():
                if k.lower() == loc.value.lower():
                    return v
            raise FieldNotFound(loc)
        if loc.kind != "json":
            raise StepFailed(f"{loc} is not an API target: use json=path or header=Name")
        if last["json"] is None:
            raise StepFailed(f"the answer is not JSON (status {last['status']}), so {loc} cannot be read")
        try:
            return lookup(last["json"], loc.value)
        except KeyError:
            raise FieldNotFound(loc) from None

    def text_of(self, loc: Locator, timeout: float = 0) -> str:
        return as_text(self.value_of(loc))

    def is_shown(self, loc: Locator, timeout: float = 0) -> bool:
        try:
            self.value_of(loc)
            return True
        except FieldNotFound:
            return False

    def save(self, loc: Locator, name: str) -> str:
        value = as_text(self.value_of(loc))
        self.vars[name] = value
        if SECRET_KEY.search(name) or SECRET_KEY.search(loc.value.split(".")[-1]):
            self.secret_values.add(value)
        return value

    # ------------------------------------------------------------------ evidence

    def evidence(self) -> str:
        """The last request and answer as text, secrets masked."""
        last = self.last
        if not last:
            return ""

        known = self.secret_values

        def headers(h):
            return "\n".join(f"{k}: {v}" for k, v in redact.mask_headers(h, known).items())

        def body(text, parsed):
            if parsed is not None:
                return json.dumps(mask_json(parsed, known), indent=2, ensure_ascii=False)[:200_000]
            return redact.mask_text(text or "", known)[:200_000]      # plain text, forms, broken JSON
        req_parsed = None
        try:
            req_parsed = json.loads(last["request_body"]) if last["request_body"] else None
        except ValueError:
            pass
        out = (f"{last['method']} {redact.mask_url(last['url'], known)}\n{headers(last['request_headers'])}\n\n"
               f"{body(last['request_body'], req_parsed)}\n\n"
               f"--- answer: {last['status']} in {last['ms']} ms ---\n"
               + (f"{last['note']}\n" if last.get("note") else "")
               + f"{headers(last['headers'])}\n\n"
               f"{body(last['body'], last['json'])}\n")
        return self.mask(out)

    def page_source(self) -> str:
        return self.evidence()

    def answer_keys(self) -> list[str]:
        return keys_of(self.last["json"]) if self.last and self.last["json"] is not None else []
