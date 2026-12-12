"""Masking secrets in evidence: reports, request/answer logs, messages and exported files.

Values are masked by what they are called (a header, JSON field or query parameter named like a password, token,
key, cookie, session, PIN or OTP), by what they look like (Bearer/Basic credentials, a password in an address), and
by value (secrets the run itself read from the environment, which the drivers pass in as `known`).
"""
from __future__ import annotations

import re
from urllib.parse import unquote_plus, urlsplit, urlunsplit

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
    for s in sorted({k for k in known if k and len(k) >= 3}, key=len, reverse=True):
        text = text.replace(s, MASK)
    return text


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
