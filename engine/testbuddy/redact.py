"""Masking secrets in evidence: reports, request/answer logs, messages and exported files.

Values are masked by what they are called (a header, JSON field or query parameter named like a password, token,
key, cookie, session, PIN or OTP), by what they look like (Bearer/Basic credentials, a password in an address), and
by value (secrets the run itself read from the environment, which the drivers pass in as `known`).
"""
from __future__ import annotations

import html
import json
import re
from urllib.parse import quote, quote_plus, unquote, unquote_plus, urlsplit, urlunsplit

MASK = "•••"
SECRET_NAME = re.compile(
    r"pass(word|wd|phrase)?|pwd|token|secret|api[_-]?key|apikey|access[_-]?key|private[_-]?key|"
    r"authori[sz]ation|cookie|session|sessid|credential|signature|jwt|pin$|(?<![a-z])otp|otp(?![a-z])", re.I)
_AUTH_VALUE = re.compile(r"\b(Bearer|Basic|Digest|Token|ApiKey|Negotiate)\s+[A-Za-z0-9._~+/=-]{6,}", re.I)
_URL_CREDS = re.compile(r"(\b[a-z][a-z0-9+.-]*://)([^/\s:@]+):([^/\s@]+)@", re.I)
# key=value or key: value or "key": "value" where the key looks secret (form bodies, logs, plain-text answers)
_KV = re.compile(r"""(?P<key>["']?(?P<name>[A-Za-z0-9_.-]{2,60})["']?\s*(?:=|:)\s*)(?P<q>["']?)(?P<val>[^"'&\s,;}{<>]{1,4000})(?P=q)""")
_JWT = re.compile(r"\beyJ[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}\b")


def secret_name(name: str) -> bool:
    return bool(SECRET_NAME.search(str(name or "")))


def mask_known(text: str, known=()) -> str:
    """Hide these values, in upper or lower case (host names are lower-cased) and as HTML, JSON and addresses write
    them. Other encodings (base64, a hash, reversed...) are not recognised."""
    forms = {f for k in known if k and len(k) >= 3
             for f in (k, html.escape(k), html.escape(k, quote=False), json.dumps(k)[1:-1],
                       json.dumps(k, ensure_ascii=False)[1:-1], quote(k, safe=""), quote_plus(k))}
    for s in sorted(forms, key=len, reverse=True):
        text = re.sub(re.escape(s), MASK, text, flags=re.I)
    return text


def mask_all(data, known=()):
    """mask_known for every text inside lists and objects (names of fields are kept)."""
    if isinstance(data, str):
        return mask_known(data, known)
    if isinstance(data, dict):
        return {k: mask_all(v, known) for k, v in data.items()}
    if isinstance(data, list):
        return [mask_all(v, known) for v in data]
    return data


def mask_url(url: str, known=()) -> str:
    """The address with any user:password and secret-looking query parameters masked."""
    if not url:
        return url
    try:
        p = urlsplit(url)
        netloc = p.netloc
        if p.username is not None or p.password is not None:
            netloc = MASK + "@" + netloc.rsplit("@", 1)[1]
        query = "&".join(_mask_pair(part) for part in p.query.split("&")) if p.query else p.query
        url = urlunsplit((p.scheme, netloc, p.path, query, p.fragment))
    except ValueError:
        url = _URL_CREDS.sub(lambda m: m.group(1) + MASK + "@", url)
    return mask_known(url, known)


BAD_ADDRESS = "an address that is not valid"
_HOST = re.compile(r"\w[\w-]*(\.\w[\w-]*)*\.?|[0-9a-f:.]*:[0-9a-f:.]*(%\w+)?", re.I)      # a name or IPv4, or IPv6
# parts of a server's path that say nothing secret, and that results may show
_PLAIN_PATH = {"wd", "hub", "session", "status", "grid", "appium", "selenium", "webdriver", "nexperience",
               "perfectomobile"}


def short_address(url: str) -> str:
    """Only http://host:port of a server's address (Appium, Selenium Grid, device cloud). mask_url is not enough for
    these: a token can also be in the path."""
    url = url.strip()
    if not url:
        return ""
    try:
        p = urlsplit(url if "://" in url else "//" + url)
        host, port = p.hostname or "", p.port
    except ValueError:
        return BAD_ADDRESS
    if (p.scheme not in ("", "http", "https") or not _HOST.fullmatch(host) or re.search(r"[\s\\\x00-\x1f\x7f]", url)
            or "@" in p.path + p.query + p.fragment):         # a password with / ? or # in it: the host is not the host
        return BAD_ADDRESS
    return (f"{p.scheme}://" if p.scheme else "") + (f"[{host}]" if ":" in host else host) + (f":{port}" if port else "")


def address_secrets(url: str) -> set[str]:
    """What short_address leaves out, for a driver's secret_values: error texts of other programs may repeat it, whole
    or in parts, as written or decoded. Usual paths (/wd/hub) and short words in a path are not secrets."""
    if short_address(url) in ("", BAD_ADDRESS):
        return set()
    url = url.strip()
    p = urlsplit(url if "://" in url else "//" + url)
    path = [s for s in p.path.split("/") if s and s.lower() not in _PLAIN_PATH]
    found = {s for s in (*path, p.path.rstrip("/")) if path and len(s) >= 8}
    found |= {p.query, p.fragment, p.netloc.rpartition("@")[0], p.username, p.password,
              *(pair.partition("=")[2] for pair in p.query.split("&"))} - {None, ""}
    return found | {unquote(s) for s in found} | {unquote_plus(s) for s in found}


def _mask_pair(part: str) -> str:
    key, eq, value = part.partition("=")
    return f"{key}={MASK}" if eq and value and secret_name(unquote_plus(key)) and not value.startswith("{{") else part


def mask_text(text: str, known=()) -> str:
    """Free text (logs, plain-text or form answers, messages): known secret values, credentials in addresses,
    Authorization-style values, JWTs and key=value pairs whose key looks secret."""
    if not text:
        return text
    text = mask_known(text, known)
    text = _URL_CREDS.sub(lambda m: m.group(1) + MASK + "@", text)
    text = _AUTH_VALUE.sub(lambda m: m.group(1) + " " + MASK, text)
    text = _JWT.sub(MASK, text)

    def kv(m):
        if not secret_name(m.group("name")) or m.group("val") == MASK or m.group("val").startswith("{{"):
            return m.group(0)
        return m.group("key") + m.group("q") + MASK + m.group("q")
    return _KV.sub(kv, text)


def mask_headers(headers: dict, known=()) -> dict:
    return {k: (MASK if secret_name(k) and v not in (None, "") else mask_text(str(v), known))
            for k, v in (headers or {}).items()}


def mask_json(data, known=()):
    if isinstance(data, dict):
        return {k: (MASK if secret_name(k) and v not in (None, "") and not _template(v) else mask_json(v, known))
                for k, v in data.items()}
    if isinstance(data, list):
        return [mask_json(v, known) for v in data]
    if isinstance(data, str):
        return mask_text(data, known) if known or _AUTH_VALUE.search(data) or _JWT.search(data) else data
    return data


def _template(v) -> bool:
    return isinstance(v, str) and bool(re.fullmatch(r"\s*\{\{\s*(env:)?[A-Za-z_][A-Za-z0-9_]*\s*\}\}\s*", v))
