"""Accounts: password hashing, session tokens and roles. Standard library only.

Passwords are stored as scrypt hashes with a random salt; the password itself is never stored or logged.
Session tokens are random (256 bits); only their SHA-256 is stored, so a copy of the database cannot be used to log in.
"""
from __future__ import annotations

import hashlib
import hmac
import re
import secrets

ROLES = ("viewer", "tester", "admin")
RANK = {r: i for i, r in enumerate(ROLES)}
ROLE_TEXT = {"viewer": "can look at plans, runs and reports",
             "tester": "can also write, record and run tests, approve risky steps and share results",
             "admin": "can also manage people, projects and settings"}

COOKIE = "tb_session"
SESSION_IDLE = 12 * 3600            # seconds without activity before a session ends
SESSION_MAX = 7 * 24 * 3600         # a session never lasts longer than this
MAX_FAILURES = 5                    # wrong passwords in a row before the account is locked for a while
LOCK_SECONDS = 15 * 60
MIN_PASSWORD = 10

_N, _R, _P = 2 ** 14, 8, 1
COMMON = {"password", "password1", "password123", "1234567890", "12345678910", "qwertyuiop", "qwerty1234",
          "letmein123", "welcome123", "iloveyou12", "admin12345", "testbuddy1", "testbuddy123", "changeme123"}


def hash_password(password: str) -> str:
    salt = secrets.token_bytes(16)
    digest = hashlib.scrypt(password.encode("utf-8"), salt=salt, n=_N, r=_R, p=_P, dklen=32)
    return f"scrypt${_N}${_R}${_P}${salt.hex()}${digest.hex()}"


def verify_password(password: str, stored: str) -> bool:
    try:
        kind, n, r, p, salt, digest = stored.split("$")
        if kind != "scrypt":
            return False
        test = hashlib.scrypt(password.encode("utf-8"), salt=bytes.fromhex(salt), n=int(n), r=int(r), p=int(p),
                              dklen=len(digest) // 2)
    except (ValueError, TypeError):
        return False
    return hmac.compare_digest(test.hex(), digest)


DUMMY_HASH = hash_password(secrets.token_hex(8))     # compared against for unknown users, so timing reveals nothing


def password_problem(password: str, username: str = "") -> str | None:
    """Why a new password is not acceptable, or None."""
    if not isinstance(password, str) or len(password) < MIN_PASSWORD:
        return f"The password needs at least {MIN_PASSWORD} characters."
    if len(password) > 200:
        return "The password is too long (at most 200 characters)."
    low = password.lower()
    if low in COMMON or (username and username.lower() in low):
        return "Choose a less guessable password (not a common one, and not containing the username)."
    if len(set(password)) < 4:
        return "Choose a less guessable password (more different characters)."
    return None


USERNAME = re.compile(r"[a-z0-9][a-z0-9._-]{1,39}")


def clean_username(name: str) -> str | None:
    name = (name or "").strip().lower()
    return name if USERNAME.fullmatch(name) else None


def new_token() -> str:
    return secrets.token_urlsafe(32)


def token_hash(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def needed_role(method: str, path: str) -> str:
    """The lowest role allowed to call an API route."""
    if path.startswith(("/api/users", "/api/audit")) or path in ("/api/integrations/slack/test",
                                                                        "/api/integrations/teams/test"):
        return "admin"
    if path.startswith("/api/projects") and method != "GET":
        return "admin"
    if path == "/api/settings" and method != "GET":
        return "admin"
    return "viewer" if method in ("GET", "HEAD", "OPTIONS") else "tester"
