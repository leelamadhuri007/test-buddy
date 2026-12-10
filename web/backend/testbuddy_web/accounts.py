"""Logins, roles, projects and the activity log for the web app.

Every /api/ request passes one guard (install()):
- Requests that change something must carry the header X-TestBuddy: 1. Browsers do not let other websites add
  it, so a malicious page cannot make your browser act in Test Buddy (cross-site request forgery). The session
  cookie is also SameSite=Strict and HttpOnly.
- Apart from /api/auth/*, a logged-in session is required, and the role must allow the route (auth.needed_role).
Plans and runs belong to a project. Admins see all projects; others see the projects they are members of.
Something in a project you cannot see answers "not found", so its existence is not revealed either.
"""
from __future__ import annotations

import time
from contextvars import ContextVar

from fastapi import FastAPI, HTTPException, Request, Response
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field

from . import auth
from .db import Database, now

CURRENT_USER: ContextVar[dict | None] = ContextVar("tb_user", default=None)
REQUESTED_PROJECT: ContextVar[str] = ContextVar("tb_project", default="")
SAFE_METHODS = ("GET", "HEAD", "OPTIONS")
LOCAL_HOSTS = ("127.0.0.1", "::1", "localhost", "testclient")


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
    """The project chosen in the page (X-Project header) if this person may see it, else their first one."""
    wanted = REQUESTED_PROJECT.get()
    if wanted.isdigit() and can_see(int(wanted)) and db.get_project(int(wanted)):
        return int(wanted)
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

def install(app: FastAPI, db: Database) -> None:

    @app.middleware("http")
    async def guard(request: Request, call_next):
        path = request.url.path
        if not path.startswith("/api/"):
            return await call_next(request)
        if request.method not in SAFE_METHODS and request.headers.get("x-testbuddy") != "1":
            return JSONResponse({"detail": "Refused: changes must come from the Test Buddy page."}, status_code=403)
        token = request.cookies.get(auth.COOKIE)
        user = None
        if token:
            user = await run_in_threadpool(db.session_user, auth.token_hash(token), auth.SESSION_IDLE,
                                           auth.SESSION_MAX)
        CURRENT_USER.set(user)
        REQUESTED_PROJECT.set(request.headers.get("x-project", ""))
        if not path.startswith("/api/auth/"):
            if not user:
                return JSONResponse({"detail": "Please log in."}, status_code=401)
            need = auth.needed_role(request.method, path)
            if auth.RANK[user["role"]] < auth.RANK[need]:
                return JSONResponse({"detail": f"Your role ({user['role']}) cannot do this: it needs {need}."},
                                    status_code=403)
        return await call_next(request)

    def start_session(request: Request, response: Response, user_id: int) -> None:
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
        row = db.user_row(username) if username else None
        t = time.time()
        if row and row["locked_until"] > t:
            db.add_audit(username, "login.locked")
            minutes = max(1, round((row["locked_until"] - t) / 60))
            raise HTTPException(429, f"Too many wrong passwords. Try again in {minutes} minute(s), or ask an admin.")
        good = auth.verify_password(body.password, row["password_hash"] if row else auth.DUMMY_HASH)
        if not (row and good and row["active"]):
            if row:
                failures = (0 if row["locked_until"] else row["failures"]) + 1      # a lock that ran out starts over
                db.update_user(row["id"], failures=failures,
                               locked_until=t + auth.LOCK_SECONDS if failures >= auth.MAX_FAILURES else 0)
            db.add_audit(username or "?", "login.failed")
            raise HTTPException(401, "Wrong username or password.")
        db.update_user(row["id"], failures=0, locked_until=0, last_login=now())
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
    def auth_password(body: PasswordBody, request: Request):
        user = me()
        row = db.user_row(user["username"])
        if not auth.verify_password(body.current, row["password_hash"]):
            raise HTTPException(422, {"errors": ["The current password is not right."]})
        problem = auth.password_problem(body.new, user["username"])
        if problem:
            raise HTTPException(422, {"errors": [problem]})
        db.update_user(user["id"], password_hash=auth.hash_password(body.new))
        db.delete_user_sessions(user["id"], keep=auth.token_hash(request.cookies.get(auth.COOKIE, "")))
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
        return db.list_audit(max(1, min(limit, 1000)))
