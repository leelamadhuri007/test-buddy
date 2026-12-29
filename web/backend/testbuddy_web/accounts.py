"""Logins, roles, projects and the activity log for the web app.

Every /api/ request passes one guard (install()):
- Requests that change something must carry the header X-TestBuddy: 1. Browsers do not let other websites add
  it, so a malicious page cannot make your browser act in Test Buddy (cross-site request forgery). The session
  cookie is also SameSite=Strict and HttpOnly. As further layers, such a request is refused when the browser says
  it comes from another site: an Origin header that is not this server's own address (the Host the browser used;
  forwarded headers only count from a proxy in TB_TRUSTED_PROXIES; TB_TRUSTED_ORIGINS adds addresses, e.g. behind
  a proxy that changes the Host), or Sec-Fetch-Site other than same-origin / none.
- Every API route has an explicit lowest role in auth.ROUTE_ROLES, found by the route's path template (so
  /api/runs/7 is checked as /api/runs/{run_id}). A route missing from that table is refused for everyone; an
  address that is no route answers 404, but only after login, so it reveals nothing.
- Logging in is limited per username (known or not, so the answers do not reveal who has an account) and per
  client address. Logging in and changing the password start a new session; the old one stops working.
Plans and runs belong to a project. Admins see all projects; others see the projects they are members of.
Something in a project you cannot see answers "not found", so its existence is not revealed either.
"""
from __future__ import annotations

import json
import logging
import re
import time
from contextvars import ContextVar
from urllib.parse import unquote_plus

from fastapi import FastAPI, HTTPException, Request, Response
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import JSONResponse
from fastapi.routing import APIRoute
from pydantic import BaseModel, Field
from starlette.routing import Match

from testbuddy.redact import short_address

from . import auth
from .db import DEFAULT_SETTINGS, Database, DatabaseUnavailable, now

CURRENT_USER: ContextVar[dict | None] = ContextVar("tb_user", default=None)
_TRUSTED_ORIGINS_ENV = "TB_TRUSTED_ORIGINS"
REQUESTED_PROJECT: ContextVar[str] = ContextVar("tb_project", default="")
SAFE_METHODS = ("GET", "HEAD", "OPTIONS")
LOCAL_HOSTS = ("127.0.0.1", "::1", "localhost", "testclient")
UNAVAILABLE = ("Test Buddy cannot reach its database right now. Try again in a minute; if this keeps happening, "
               "tell your administrator.")
NUL_REFUSED = ("The text contains a NUL character (\\u0000), which Test Buddy cannot store. Remove it and try "
               "again.")
_ADDRESS_SETTING = re.compile(rf"\b((?:appium_url|selenium_grid|cloud_name)=)(.*?)(?=, (?:{'|'.join(DEFAULT_SETTINGS)})=|$)",
                              re.S)
OUTAGE_LOG_EVERY = 30.0            # seconds between two "database not reachable" lines in the server log
_log = logging.getLogger("testbuddy_web")
_outage_logged = {"at": None}


def database_unavailable() -> JSONResponse:
    """The answer while the database cannot be reached: one fixed text (never the error's own, which names the
    server), Retry-After, and one line in the server log at most every OUTAGE_LOG_EVERY seconds, without details."""
    at = time.monotonic()
    if _outage_logged["at"] is None or at - _outage_logged["at"] >= OUTAGE_LOG_EVERY:
        _outage_logged["at"] = at
        _log.warning("Test Buddy cannot reach its database: requests are answered with 503 until it is back.")
    return JSONResponse({"detail": UNAVAILABLE}, status_code=503, headers={"Retry-After": "30"})


def has_nul(value) -> bool:
    """A NUL character in any string, key or value of parsed JSON, at any depth (no recursion: depth is free)."""
    stack = [value]
    while stack:
        v = stack.pop()
        if isinstance(v, str):
            if "\x00" in v:
                return True
        elif isinstance(v, dict):
            stack.extend(v.keys())
            stack.extend(v.values())
        elif isinstance(v, list):
            stack.extend(v)
    return False


async def nul_input(request: Request) -> bool:
    """A NUL character in the path, the query or the JSON body (raw, %00 or \\u0000). PostgreSQL cannot store one
    in text, so it is refused before any route runs, for both databases. The body is read once and kept: the route
    still gets it unchanged. A body that is not JSON is left to the route, which answers as before."""
    if "\x00" in request.scope["path"] or "\x00" in unquote_plus(request.scope["query_string"].decode("latin-1")):
        return True
    if request.method in SAFE_METHODS:
        return False
    body = await request.body()
    if not body:
        return False
    try:
        return has_nul(json.loads(body))
    except (ValueError, RecursionError):
        return False


class LoginBody(BaseModel):
    username: str = Field(..., max_length=100)
    password: str = Field(..., max_length=500)


class SetupBody(BaseModel):
    username: str = Field(..., max_length=100)
    display_name: str = Field("", max_length=100)
    password: str = Field(..., max_length=500)


class PasswordBody(BaseModel):
    current: str = Field(..., max_length=500)
    new: str = Field(..., max_length=500)


class UserBody(BaseModel):
    username: str | None = Field(None, max_length=100)
    display_name: str | None = Field(None, max_length=100)
    role: str | None = None
    active: bool | None = None
    password: str | None = Field(None, max_length=500)
    projects: list[int] | None = None


class ProjectBody(BaseModel):
    name: str = Field(..., min_length=1, max_length=80)


# ---------------------------------------------------------------- helpers for the other routes

def me() -> dict:
    user = CURRENT_USER.get()
    if not user:
        raise HTTPException(401, "Please log in.")
    return user


def can_see(project_id: int | None) -> bool:
    user = me()
    return user["role"] == "admin" or (project_id is not None and project_id in user["projects"])


def visible_projects(db: Database) -> list[dict]:
    return [p for p in db.list_projects() if can_see(p["id"])]


def current_project(db: Database) -> int:
    """The project chosen in the page (X-Project header), else this person's first one. A project they cannot see,
    or one that does not exist, is refused with the same answer (so it does not reveal which projects exist)."""
    wanted = REQUESTED_PROJECT.get().strip()
    if wanted:
        if wanted.isdigit() and can_see(int(wanted)) and db.get_project(int(wanted)):
            return int(wanted)
        raise HTTPException(403, "You cannot use this project. Choose one of your projects.")
    mine = visible_projects(db)
    if not mine:
        raise HTTPException(403, "You are not in any project yet. Ask an admin to add you to one.")
    return mine[0]["id"]


def audit(db: Database, action: str, target: str = "", detail: str = "") -> None:
    user = CURRENT_USER.get()
    db.add_audit(user["username"] if user else "", action, target, detail)


def _public_user(u: dict | None) -> dict | None:
    return None if not u else {k: u[k] for k in ("id", "username", "display_name", "role", "active", "projects",
                                                   "created", "last_login")}


# ---------------------------------------------------------------- the guard and the routes

def cross_site_problem(request: Request) -> str | None:
    """Why a request that changes something looks like it comes from another website, or None. Browsers always
    send Origin on such requests and modern ones send Sec-Fetch-Site; other clients (scripts, tests) send neither
    and still need the X-TestBuddy header and a session."""
    import os
    site = (request.headers.get("sec-fetch-site") or "").lower()
    if site and site not in ("same-origin", "none"):
        return f"the browser says this request comes from another site ({site})"
    origin = (request.headers.get("origin") or "").rstrip("/").lower()
    if not origin:
        return None
    host = (request.headers.get("host") or "").lower()
    own = {f"{request.url.scheme}://{host}"} if host else set()
    own |= {o.strip().rstrip("/").lower() for o in os.environ.get(_TRUSTED_ORIGINS_ENV, "").split(",") if o.strip()}
    if origin not in own:
        return f"it comes from {origin}, not from this Test Buddy page"
    return None


def route_template(app: FastAPI, scope) -> tuple[str | None, bool]:
    """(the path template of the /api/ route this request is for, or None; whether some route has this path but
    not this method)."""
    other_method = False
    for r in app.router.routes:
        if isinstance(r, APIRoute) and r.path.startswith("/api/"):
            match, _ = r.matches(scope)
            if match == Match.FULL:
                return r.path, False
            if match == Match.PARTIAL:
                other_method = True
    return None, other_method


def install(app: FastAPI, db: Database) -> None:
    limiter = app.state.login_limiter = auth.LoginLimiter(db)

    @app.middleware("http")
    async def guard(request: Request, call_next):
        path = request.url.path
        if not path.startswith("/api/"):
            return await call_next(request)
        if request.method not in SAFE_METHODS:
            if request.headers.get("x-testbuddy") != "1":
                return JSONResponse({"detail": "Refused: changes must come from the Test Buddy page."},
                                    status_code=403)
            why = cross_site_problem(request)
            if why:
                return JSONResponse({"detail": f"Refused: {why}."}, status_code=403)
        token = request.cookies.get(auth.COOKIE)
        user = None
        if token:
            try:
                user = await run_in_threadpool(db.session_user, auth.token_hash(token), auth.SESSION_IDLE,
                                               auth.SESSION_MAX)
            except DatabaseUnavailable:                # fail closed, but not 401: the page would log everyone out
                return database_unavailable()
        CURRENT_USER.set(user)
        REQUESTED_PROJECT.set(request.headers.get("x-project", ""))
        template, other_method = route_template(app, request.scope)
        need = auth.needed_role(request.method, template) if template else None

        async def to_route():                          # only requests that reach a route are read for NUL
            if await nul_input(request):
                return JSONResponse({"detail": NUL_REFUSED}, status_code=400)
            return await call_next(request)

        if need == auth.PUBLIC:
            return await to_route()
        if not user:
            return JSONResponse({"detail": "Please log in."}, status_code=401)
        if template is None:
            if other_method:
                return JSONResponse({"detail": "Method Not Allowed"}, status_code=405)
            return JSONResponse({"detail": "Not Found"}, status_code=404)
        if need is None:                               # a route nobody gave a role: closed until someone does
            return JSONResponse({"detail": "This part of Test Buddy is not open to anyone."}, status_code=403)
        if auth.RANK[user["role"]] < auth.RANK[need]:
            return JSONResponse({"detail": f"Your role ({user['role']}) cannot do this: it needs {need}."},
                                status_code=403)
        return await to_route()

    def start_session(request: Request, response: Response, user_id: int) -> None:
        old = request.cookies.get(auth.COOKIE)
        if old:                                         # a new login never keeps using an earlier token
            db.delete_session(auth.token_hash(old))
        token = auth.new_token()
        db.create_session(auth.token_hash(token), user_id)
        response.set_cookie(auth.COOKIE, token, max_age=auth.SESSION_MAX, httponly=True, samesite="strict",
                            secure=request.url.scheme == "https", path="/")

    def state() -> dict:
        user = CURRENT_USER.get()
        return {"setup_needed": db.count_users() == 0, "user": _public_user(user),
                "projects": visible_projects(db) if user else [], "roles": auth.ROLE_TEXT}

    @app.get("/api/auth/state")
    def auth_state():
        return state()

    @app.post("/api/auth/setup")
    def auth_setup(body: SetupBody, request: Request, response: Response):
        """The very first account (an admin). Only when there are no accounts, and only on this computer."""
        if db.count_users():
            raise HTTPException(409, "Test Buddy is already set up. Log in instead.")
        if (request.client.host if request.client else "") not in LOCAL_HOSTS:
            raise HTTPException(403, "The first account can only be created on the computer that runs Test Buddy.")
        username = auth.clean_username(body.username)
        if not username:
            raise HTTPException(422, {"errors": ["Username: 2-40 lower-case letters, digits, dots, dashes or underscores."]})
        problem = auth.password_problem(body.password, username)
        if problem:
            raise HTTPException(422, {"errors": [problem]})
        uid = db.create_user(username, body.display_name.strip() or username, auth.hash_password(body.password), "admin")
        db.set_user_projects(uid, [p["id"] for p in db.list_projects()])
        db.update_user(uid, last_login=now())
        start_session(request, response, uid)
        CURRENT_USER.set(db.get_user(uid))
        audit(db, "setup", username, "first admin account")
        return state()

    @app.post("/api/auth/login")
    def auth_login(body: LoginBody, request: Request, response: Response):
        username = auth.clean_username(body.username) or ""
        name_key = username or body.username.strip().lower()[:100]
        client = request.client.host if request.client else ""   # forwarded only via TB_TRUSTED_PROXIES
        row = db.user_row(username) if username else None
        t = time.time()
        # The attempt is counted before the password is checked (see auth.LoginLimiter): a locked unknown name
        # answers exactly like a locked account, and attempts sent at the same moment cannot all get through.
        wait, attempt = limiter.reserve(row["id"] if row else None, "" if row else name_key, client, t)
        if wait > 0:
            db.add_audit(username or "?", "login.locked")
            minutes = max(1, round(wait / 60))
            raise HTTPException(429, f"Too many wrong passwords. Try again in {minutes} minute(s), or ask an admin.")
        good = auth.verify_password(body.password, row["password_hash"] if row else auth.DUMMY_HASH)
        if not (row and good and row["active"]):
            db.add_audit(username or "?", "login.failed")                   # already counted above
            raise HTTPException(401, "Wrong username or password.")
        limiter.succeeded(row["id"], attempt)                                # failures start over
        start_session(request, response, row["id"])
        CURRENT_USER.set(db.get_user(row["id"]))
        audit(db, "login")
        return state()

    @app.post("/api/auth/logout")
    def auth_logout(request: Request, response: Response):
        token = request.cookies.get(auth.COOKIE)
        if token:
            audit(db, "logout")
            db.delete_session(auth.token_hash(token))
        response.delete_cookie(auth.COOKIE, path="/")
        CURRENT_USER.set(None)
        return state()

    @app.post("/api/auth/password")
    def auth_password(body: PasswordBody, request: Request, response: Response):
        user = me()
        row = db.user_row(user["username"])
        if not auth.verify_password(body.current, row["password_hash"]):
            raise HTTPException(422, {"errors": ["The current password is not right."]})
        problem = auth.password_problem(body.new, user["username"])
        if problem:
            raise HTTPException(422, {"errors": [problem]})
        db.update_user(user["id"], password_hash=auth.hash_password(body.new))
        db.delete_user_sessions(user["id"])             # every session ends, this one too ...
        start_session(request, response, user["id"])    # ... and this browser gets a fresh one
        audit(db, "password.change", user["username"])
        return {"ok": True}

    # ---------------------------------------------------------------- people (admins)

    def _user_or_404(user_id: int) -> dict:
        u = db.get_user(user_id)
        if not u:
            raise HTTPException(404, "Person not found")
        return u

    def _check_projects(ids: list[int] | None) -> list[int]:
        known = {p["id"] for p in db.list_projects()}
        bad = [i for i in ids or [] if i not in known]
        if bad:
            raise HTTPException(422, {"errors": [f"Unknown project(s): {bad}"]})
        return list(ids or [])

    @app.get("/api/users")
    def users_list():
        return db.list_users()

    @app.post("/api/users", status_code=201)
    def users_create(body: UserBody):
        username = auth.clean_username(body.username or "")
        if not username:
            raise HTTPException(422, {"errors": ["Username: 2-40 lower-case letters, digits, dots, dashes or underscores."]})
        if db.user_row(username):
            raise HTTPException(409, {"errors": [f"There is already a person called {username}."]})
        if body.role not in auth.ROLES:
            raise HTTPException(422, {"errors": ["Role: viewer, tester or admin."]})
        problem = auth.password_problem(body.password or "", username)
        if problem:
            raise HTTPException(422, {"errors": [problem]})
        projects = _check_projects(body.projects)
        uid = db.create_user(username, (body.display_name or "").strip() or username,
                             auth.hash_password(body.password), body.role)
        db.set_user_projects(uid, projects)
        audit(db, "user.create", username, f"role {body.role}, projects {projects}")
        return db.get_user(uid)

    @app.put("/api/users/{user_id}")
    def users_update(user_id: int, body: UserBody):
        u = _user_or_404(user_id)
        mine = me()["id"] == user_id
        changes = []
        if body.role is not None and body.role != u["role"]:
            if body.role not in auth.ROLES:
                raise HTTPException(422, {"errors": ["Role: viewer, tester or admin."]})
            if mine:
                raise HTTPException(422, {"errors": ["You cannot change your own role."]})
            if u["role"] == "admin" and u["active"] and db.count_admins() <= 1:
                raise HTTPException(422, {"errors": ["Keep at least one active admin."]})
            db.update_user(user_id, role=body.role)
            changes.append(f"role {u['role']} -> {body.role}")
        if body.active is not None and body.active != u["active"]:
            if mine:
                raise HTTPException(422, {"errors": ["You cannot switch off your own account."]})
            if not body.active and u["role"] == "admin" and db.count_admins() <= 1:
                raise HTTPException(422, {"errors": ["Keep at least one active admin."]})
            db.update_user(user_id, active=int(body.active))
            if not body.active:
                db.delete_user_sessions(user_id)
            changes.append("switched on" if body.active else "switched off")
        if body.display_name is not None and body.display_name.strip() and body.display_name.strip() != u["display_name"]:
            db.update_user(user_id, display_name=body.display_name.strip())
            changes.append("name")
        if body.password:
            problem = auth.password_problem(body.password, u["username"])
            if problem:
                raise HTTPException(422, {"errors": [problem]})
            db.update_user(user_id, password_hash=auth.hash_password(body.password), failures=0, locked_until=0)
            if not mine:
                db.delete_user_sessions(user_id)
            changes.append("new password")
        if body.projects is not None:
            db.set_user_projects(user_id, _check_projects(body.projects))
            changes.append(f"projects {sorted(set(body.projects))}")
        if changes:
            audit(db, "user.update", u["username"], ", ".join(changes))
        return db.get_user(user_id)

    # ---------------------------------------------------------------- projects

    @app.get("/api/projects")
    def projects_list():
        return visible_projects(db)

    def _name_free(name: str, but: int | None = None) -> str:
        name = name.strip()
        if not name:
            raise HTTPException(422, {"errors": ["Give the project a name."]})
        if any(p["name"].lower() == name.lower() and p["id"] != but for p in db.list_projects()):
            raise HTTPException(409, {"errors": [f"There is already a project called {name}."]})
        return name

    @app.post("/api/projects", status_code=201)
    def projects_create(body: ProjectBody):
        name = _name_free(body.name)
        pid = db.create_project(name)
        audit(db, "project.create", name)
        return db.get_project(pid)

    @app.put("/api/projects/{project_id}")
    def projects_rename(project_id: int, body: ProjectBody):
        p = db.get_project(project_id)
        if not p:
            raise HTTPException(404, "Project not found")
        name = _name_free(body.name, project_id)
        db.rename_project(project_id, name)
        audit(db, "project.rename", p["name"], f"to {name}")
        return db.get_project(project_id)

    @app.delete("/api/projects/{project_id}", status_code=204)
    def projects_delete(project_id: int):
        p = db.get_project(project_id)
        if not p:
            raise HTTPException(404, "Project not found")
        if p["plans"] or p["runs"]:
            raise HTTPException(409, {"errors": ["Only an empty project can be deleted (it still has plans or runs)."]})
        if len(db.list_projects()) <= 1:
            raise HTTPException(409, {"errors": ["Keep at least one project."]})
        db.delete_project(project_id)
        audit(db, "project.delete", p["name"])

    # ---------------------------------------------------------------- activity log (admins)

    @app.get("/api/audit")
    def audit_list(limit: int = 200):
        rows = db.list_audit(max(1, min(limit, 1000)))
        for r in rows:                                  # older entries hold the whole address
            if r["action"] == "settings.change":
                r["detail"] = _ADDRESS_SETTING.sub(lambda m: m[1] + short_address(m[2].strip()), r["detail"])
        return rows
