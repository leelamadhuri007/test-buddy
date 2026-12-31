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


PUBLIC, VIEWER, TESTER, ADMIN = "public", "viewer", "tester", "admin"

# Every API route and the lowest role allowed to call it. A route that is not listed here is refused (403) even
# for admins, so a new route cannot be reachable by accident: add it here (tests check that every route is
# listed). PUBLIC needs no login (logging in itself); VIEWER means any logged-in person.
ROUTE_ROLES: dict[tuple[str, str], str] = {
    ("GET", "/api/auth/state"): PUBLIC,
    ("POST", "/api/auth/setup"): PUBLIC,
    ("POST", "/api/auth/login"): PUBLIC,
    ("POST", "/api/auth/logout"): PUBLIC,
    ("POST", "/api/auth/password"): VIEWER,
    ("GET", "/api/users"): ADMIN,
    ("POST", "/api/users"): ADMIN,
    ("PUT", "/api/users/{user_id}"): ADMIN,
    ("GET", "/api/projects"): VIEWER,
    ("POST", "/api/projects"): ADMIN,
    ("PUT", "/api/projects/{project_id}"): ADMIN,
    ("DELETE", "/api/projects/{project_id}"): ADMIN,
    ("GET", "/api/audit"): ADMIN,
    ("GET", "/api/status"): VIEWER,
    ("GET", "/api/ai/status"): VIEWER,
    ("POST", "/api/ai/draft"): TESTER,
    ("POST", "/api/ai/prompt"): TESTER,
    ("POST", "/api/ai/explore"): TESTER,
    ("GET", "/api/ai/explore"): VIEWER,
    ("GET", "/api/ai/explore/screen.png"): VIEWER,
    ("POST", "/api/ai/explore/approval"): TESTER,
    ("POST", "/api/ai/explore/stop"): TESTER,
    ("GET", "/api/runs/{run_id}/ai"): VIEWER,
    ("POST", "/api/runs/{run_id}/ai/explain"): TESTER,
    ("POST", "/api/runs/{run_id}/ai/fix"): TESTER,
    ("POST", "/api/runs/{run_id}/ai/fix/apply"): TESTER,
    ("POST", "/api/runs/{run_id}/ai/fix/undo"): TESTER,
    ("POST", "/api/ai/answer"): TESTER,
    ("GET", "/api/doctor"): VIEWER,
    ("GET", "/api/devices"): VIEWER,
    ("POST", "/api/plans/import-maestro"): TESTER,
    ("POST", "/api/plans/import"): TESTER,
    ("POST", "/api/test-data/parse"): TESTER,
    ("GET", "/api/settings"): VIEWER,
    ("PUT", "/api/settings"): ADMIN,
    ("GET", "/api/summary"): VIEWER,
    ("GET", "/api/analytics"): VIEWER,
    ("GET", "/api/plans"): VIEWER,
    ("GET", "/api/examples"): VIEWER,
    ("POST", "/api/plans/validate"): TESTER,
    ("POST", "/api/plans"): TESTER,
    ("GET", "/api/plans/{plan_id}"): VIEWER,
    ("PUT", "/api/plans/{plan_id}"): TESTER,
    ("DELETE", "/api/plans/{plan_id}"): TESTER,
    ("POST", "/api/plans/{plan_id}/run"): TESTER,
    ("GET", "/api/export-formats"): VIEWER,
    ("GET", "/api/cucumber-styles"): VIEWER,
    ("GET", "/api/plans/{plan_id}/export"): VIEWER,
    ("POST", "/api/plans/run-many"): TESTER,
    ("GET", "/api/runs"): VIEWER,
    ("GET", "/api/runs/{run_id}"): VIEWER,
    ("POST", "/api/runs/{run_id}/approval"): TESTER,
    ("POST", "/api/runs/{run_id}/stop"): TESTER,   # and only who started it, or an admin
    ("GET", "/api/runs/{run_id}/files/{file_path:path}"): VIEWER,
    ("GET", "/api/integrations"): VIEWER,
    ("POST", "/api/runs/{run_id}/jira"): TESTER,
    ("POST", "/api/runs/{run_id}/slack"): TESTER,
    ("POST", "/api/runs/{run_id}/teams"): TESTER,
    ("POST", "/api/integrations/teams/test"): ADMIN,
    ("POST", "/api/integrations/slack/test"): ADMIN,
    ("GET", "/api/runs/{run_id}/bug-report"): VIEWER,
    ("POST", "/api/runs/{run_id}/fix"): TESTER,
    ("PUT", "/api/plans/{plan_id}/baseline"): TESTER,
    ("GET", "/api/runs/{run_id}/visual"): VIEWER,
    ("GET", "/api/recorder"): VIEWER,
    ("POST", "/api/recorder/start"): TESTER,
    ("GET", "/api/recorder/screen.png"): VIEWER,
    ("POST", "/api/recorder/action"): TESTER,
    ("PUT", "/api/recorder/steps"): TESTER,
    ("POST", "/api/recorder/undo"): TESTER,
    ("POST", "/api/recorder/save"): TESTER,
    ("POST", "/api/recorder/stop"): TESTER,
    ("GET", "/api/api-recorder"): VIEWER,
    ("POST", "/api/api-recorder/start"): TESTER,
    ("POST", "/api/api-recorder/send"): TESTER,
    ("POST", "/api/api-recorder/check"): TESTER,
    ("POST", "/api/api-recorder/save-value"): TESTER,
    ("PUT", "/api/api-recorder/steps"): TESTER,
    ("POST", "/api/api-recorder/undo"): TESTER,
    ("POST", "/api/api-recorder/save"): TESTER,
    ("POST", "/api/api-recorder/stop"): TESTER,
}


def needed_role(method: str, route_path: str) -> str | None:
    """The lowest role allowed to call this route (its path template, e.g. /api/runs/{run_id}), or None when the
    route is not listed (refuse it)."""
    return ROUTE_ROLES.get((method, route_path))


class LoginLimiter:
    """Wrong-password limits, kept in the database so they survive restarts and hold across server processes:
    per account (users.failures / locked_until: 5 in a row lock it for 15 minutes), per username that has no account
    (the same limit, so the answers do not reveal which usernames exist) and per client address (20 in 15 minutes,
    many usernames from one place). Every attempt is counted before its password is checked, in one transaction, so
    attempts sent at the same moment cannot all get through; a successful login gives its attempt back.
    Names and addresses are stored only as keyed hashes (a username box sometimes holds a password). The client
    address is the connection's own, or a proxy's report of it only when that proxy is named in TB_TRUSTED_PROXIES
    (see __main__.server_options)."""

    def __init__(self, db, per_name: int = MAX_FAILURES, per_client: int = 20, window: float = LOCK_SECONDS):
        self.db, self.per_name, self.per_client, self.window = db, per_name, per_client, window
        self._secret = db.server_secret("login_limits")

    def _key(self, kind: str, value: str) -> str:
        return hmac.new(self._secret, f"{kind}:{value}".encode("utf-8"), hashlib.sha256).hexdigest()

    def reserve(self, user_id: int | None, username: str, client: str, t: float) -> tuple[float, list[int]]:
        """(seconds to wait, nothing counted) or (0, the attempt rows counted). username: only for names that have
        no account (an account is counted by user_id)."""
        keys = [(kind, self._key(kind, value), limit)
                for kind, value, limit in (("name", username, self.per_name), ("client", client, self.per_client))
                if value]
        return self.db.reserve_login(user_id, keys, t, self.window, MAX_FAILURES, LOCK_SECONDS)

    def succeeded(self, user_id: int, attempt_ids: list[int]) -> None:
        self.db.login_succeeded(user_id, attempt_ids)
