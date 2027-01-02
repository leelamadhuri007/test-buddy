"""SQLite storage: test plans, runs (with their steps), settings, people, projects and the activity log.
One file, no server to install."""
from __future__ import annotations

import json
import os
import secrets
import sqlite3
import threading
import time
from contextlib import closing, contextmanager
from datetime import datetime
from pathlib import Path
from urllib.parse import urlsplit

SCHEMA = """
CREATE TABLE IF NOT EXISTS plans (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    name TEXT NOT NULL,
    body TEXT NOT NULL,              -- the plan JSON (same format as engine/examples)
    created TEXT NOT NULL,
    updated TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS runs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    plan_id INTEGER,
    plan_name TEXT NOT NULL,
    status TEXT NOT NULL,            -- QUEUED STARTING RUNNING WAITING_APPROVAL PASSED FAILED BLOCKED ERROR
    message TEXT NOT NULL DEFAULT '',
    created TEXT NOT NULL,
    started TEXT,
    finished TEXT,
    seconds REAL,
    folder TEXT,
    device TEXT NOT NULL DEFAULT '{}',
    steps TEXT NOT NULL DEFAULT '[]',
    current_step INTEGER,
    approval TEXT                    -- JSON {step, summary, reason} while waiting for a person
);
CREATE TABLE IF NOT EXISTS ai_usage (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    created TEXT NOT NULL,
    task TEXT NOT NULL,              -- e.g. "plan"
    provider TEXT NOT NULL,
    model TEXT NOT NULL,
    mock INTEGER NOT NULL DEFAULT 0,
    ok INTEGER NOT NULL,
    input_tokens INTEGER NOT NULL DEFAULT 0,
    output_tokens INTEGER NOT NULL DEFAULT 0,
    seconds REAL NOT NULL DEFAULT 0,
    cost_usd REAL                    -- NULL when the price is not known
);
CREATE TABLE IF NOT EXISTS users (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    username TEXT NOT NULL UNIQUE,   -- lower case
    display_name TEXT NOT NULL,
    password_hash TEXT NOT NULL,     -- scrypt (see auth.py); never the password
    role TEXT NOT NULL,              -- viewer tester admin
    active INTEGER NOT NULL DEFAULT 1,
    failures INTEGER NOT NULL DEFAULT 0,
    locked_until REAL NOT NULL DEFAULT 0,
    created TEXT NOT NULL,
    last_login TEXT
);
CREATE TABLE IF NOT EXISTS sessions (
    token_hash TEXT PRIMARY KEY,     -- SHA-256 of the cookie value; the cookie value itself is not stored
    user_id INTEGER NOT NULL,
    created REAL NOT NULL,
    last_seen REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS projects (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    name TEXT NOT NULL UNIQUE,
    created TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS project_members (
    project_id INTEGER NOT NULL,
    user_id INTEGER NOT NULL,
    PRIMARY KEY (project_id, user_id)
);
CREATE TABLE IF NOT EXISTS audit (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    at TEXT NOT NULL,
    username TEXT NOT NULL,          -- who ("" before login)
    action TEXT NOT NULL,            -- e.g. login, plan.create, run.approve
    target TEXT NOT NULL DEFAULT '',
    detail TEXT NOT NULL DEFAULT ''  -- never passwords or keys
);
CREATE TABLE IF NOT EXISTS settings (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS login_attempts (
    kind TEXT NOT NULL,              -- name (a username with no account) or client (the connection's address)
    key TEXT NOT NULL,               -- keyed hash (HMAC-SHA256) of the name or address, never the value itself
    at REAL NOT NULL                 -- rows older than the waiting time are deleted
);
CREATE INDEX IF NOT EXISTS login_attempts_by_key ON login_attempts (kind, key, at);
CREATE TABLE IF NOT EXISTS server_secrets (
    name TEXT PRIMARY KEY,
    value TEXT NOT NULL              -- random, made on first use; never shown in the page or the API
);
"""

DEFAULT_SETTINGS = {"appium_url": "http://127.0.0.1:4723", "udid": "", "app_path": "", "timeout": "10",
                    "web_engine": "playwright", "web_browser": "chrome", "selenium_grid": "", "parallel_runs": "2",
                    # Device cloud (Stage 14): never the token, which is only in TB_PERFECTO_TOKEN on the server
                    "cloud": "", "cloud_name": "", "cloud_device": "", "cloud_model": "", "cloud_os_version": ""}


def now() -> str:
    return datetime.now().isoformat(timespec="seconds")


class SQLiteBackend:
    """Everything that is specific to SQLite: connections, the login write transaction, making the tables, the id
    of a new row and reading a field of the JSON kept in a text column. Database holds the SQL that is the same."""
    # SQL that differs between databases (postgres.PostgresBackend has its own); these are SQLite's, unchanged
    nullable_id = "?"                     # a parameter compared with IS NULL
    row_id = "rowid"                      # the column that identifies a login_attempts row
    insert_ignore_secret = "INSERT OR IGNORE INTO server_secrets (name, value) VALUES (?,?)"

    def __init__(self, path: str):
        self.path = path

    @contextmanager
    def connect(self):
        """A connection that commits on success and is always closed (Windows keeps open files locked)."""
        with closing(sqlite3.connect(self.path, timeout=10)) as c:
            c.row_factory = sqlite3.Row
            with c:
                yield c

    @contextmanager
    def write_transaction(self):
        """One write transaction that starts by taking the database's write lock (BEGIN IMMEDIATE): other threads and
        other server processes wait. Commits when the block ends, rolls back on any error."""
        with closing(sqlite3.connect(self.path, timeout=10, isolation_level=None)) as c:
            c.row_factory = sqlite3.Row
            c.execute("BEGIN IMMEDIATE")
            try:
                yield c
            except BaseException:
                c.execute("ROLLBACK")
                raise
            c.execute("COMMIT")

    def claim_instance(self) -> None:
        """Nothing on SQLite: commands may run beside a server, and a second server is refused by the data folder's
        lock (__main__.lock_data_folder)."""

    def release_instance(self) -> None:
        pass

    def close(self) -> None:
        pass

    def create_schema(self, c) -> None:
        c.executescript(SCHEMA)
        for table, column, kind in (("runs", "diagnosis", "TEXT"), ("plans", "baseline_run_id", "INTEGER"),
                                    ("plans", "project_id", "INTEGER"), ("runs", "project_id", "INTEGER"),
                                    ("runs", "started_by", "TEXT"), ("runs", "test_data", "TEXT")):
            if column not in [r[1] for r in c.execute(f"PRAGMA table_info({table})")]:
                c.execute(f"ALTER TABLE {table} ADD COLUMN {column} {kind}")

    def insert(self, c, sql: str, args: tuple) -> int:
        """Runs an INSERT; the id of the new row."""
        return c.execute(sql, args).lastrowid

    def json_field(self, column: str, key: str) -> str:
        """SQL for one top-level field of the JSON text in a column."""
        return f"json_extract({column}, '$.{key}')"


class DatabaseProblem(RuntimeError):
    """The database cannot be used: a database setting is refused, the server cannot be reached, or its schema is
    refused. The message says what to do and never shows a password or the address."""


class DatabaseUnavailable(DatabaseProblem):
    """The database server cannot be reached (only for a database server; SQLite is a file)."""


def is_database_error(error: BaseException) -> bool:
    """An error from the database itself (sqlite3, psycopg or its pool), whose text may describe the server. psycopg
    is recognised by its module, so SQLite installations never load it."""
    return isinstance(error, (sqlite3.Error, DatabaseProblem)) or any(
        c.__module__.split(".")[0] in ("psycopg", "psycopg_pool") for c in type(error).__mro__)


class Database:
    def __init__(self, path: str | Path, backend=None):
        """backend: SQLiteBackend at path unless another is given (postgres.PostgresBackend, from open_database)."""
        self.path = str(path)
        Path(self.path).parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.Lock()
        self._b = backend or SQLiteBackend(self.path)
        # every server and command opens the database here: on PostgreSQL, refused while another one uses it, before
        # anything is read or written
        self._b.claim_instance()
        try:
            self._start()
        except BaseException:
            self._b.release_instance()
            raise

    def _start(self) -> None:
        with self._b.connect() as c:
            self._b.create_schema(c)
            # projects arrived in version 0.7: everything made before belongs to the Default project
            if not c.execute("SELECT 1 FROM projects LIMIT 1").fetchall():
                c.execute("INSERT INTO projects (name, created) VALUES ('Default project', ?)", (now(),))
            first = c.execute("SELECT MIN(id) AS id FROM projects").fetchone()["id"]
            c.execute("UPDATE plans SET project_id=? WHERE project_id IS NULL", (first,))
            c.execute("UPDATE runs SET project_id=? WHERE project_id IS NULL", (first,))

    def stop_unfinished_runs(self) -> None:
        """A run that was in progress when the server stopped can never finish: say so. Only for a starting server
        (create_app), never a command: another server's runs may be in progress."""
        self._exec("UPDATE runs SET status='ERROR', message='The server stopped before this run had ended. If it had "
                   "opened a browser or phone, that may still be in use.', "
                   "approval=NULL WHERE status IN ('QUEUED','STARTING','RUNNING','WAITING_APPROVAL')")

    def close(self) -> None:
        """Done with the database (a command's end): on PostgreSQL this releases the single-instance lock."""
        self._b.close()

    def _exec(self, sql: str, args: tuple = ()) -> list[sqlite3.Row]:
        with self._lock, self._b.connect() as c:
            cur = c.execute(sql, args)
            return cur.fetchall()

    def _insert(self, sql: str, args: tuple) -> int:
        with self._lock, self._b.connect() as c:
            return self._b.insert(c, sql, args)

    # ---------------------------------------------------------------- plans

    def list_plans(self, project_id: int | None = None) -> list[dict]:
        data_row, n = self._b.json_field("r.test_data", "row"), self._b.nullable_id
        rows = self._exec(f"""SELECT p.id, p.name, p.updated, p.body,
                             (SELECT status FROM runs r WHERE r.plan_id = p.id ORDER BY r.id DESC LIMIT 1) AS last_status,
                             (SELECT created FROM runs r WHERE r.plan_id = p.id ORDER BY r.id DESC LIMIT 1) AS last_run,
                             EXISTS (SELECT 1 FROM runs r WHERE r.plan_id = p.id AND r.created >= p.updated
                                AND r.status IN ('PASSED','FAILED') GROUP BY COALESCE({data_row}, 0)
                                HAVING COUNT(DISTINCT r.status) = 2) AS flaky,
                             p.baseline_run_id
                             FROM plans p WHERE ({n} IS NULL OR p.project_id = ?) ORDER BY p.updated DESC""",
                          (project_id, project_id))
        out = []
        for r in rows:
            body = json.loads(r["body"])
            out.append({"id": r["id"], "name": r["name"], "updated": r["updated"], "steps": len(body.get("steps", [])),
                        "app": (body.get("app") or {}).get("package", "") or (body.get("app") or {}).get("bundle_id", "")
                               or (body.get("app") or {}).get("url", ""),
                        "platform": body.get("platform") or "android", "last_status": r["last_status"],
                        "last_run": r["last_run"], "baseline_run_id": r["baseline_run_id"],
                        "flaky": bool(r["flaky"])})
        return out

    def get_plan(self, plan_id: int) -> dict | None:
        rows = self._exec("SELECT * FROM plans WHERE id=?", (plan_id,))
        if not rows:
            return None
        r = rows[0]
        return {"id": r["id"], "name": r["name"], "created": r["created"], "updated": r["updated"],
                "project_id": r["project_id"],
                "baseline_run_id": r["baseline_run_id"], "plan": json.loads(r["body"]),
                "flaky": self.flaky(plan_id)}

    def set_baseline(self, plan_id: int, run_id: int | None) -> None:
        self._exec("UPDATE plans SET baseline_run_id=? WHERE id=?", (run_id, plan_id))

    def flaky(self, plan_id: int) -> bool:
        """Passed and failed since its last edit. With test data, per row: different rows may rightly differ."""
        data_row = self._b.json_field("r.test_data", "row")
        rows = self._exec(f"""SELECT 1 FROM runs r JOIN plans p ON p.id = r.plan_id
                             WHERE p.id=? AND r.created >= p.updated AND r.status IN ('PASSED','FAILED')
                             GROUP BY COALESCE({data_row}, 0)
                             HAVING COUNT(DISTINCT r.status) = 2""", (plan_id,))
        return bool(rows)

    def create_plan(self, body: dict, project_id: int | None = None) -> int:
        t = now()
        return self._insert("INSERT INTO plans (name, body, created, updated, project_id) VALUES (?,?,?,?,?)",
                            (body["name"], json.dumps(body), t, t, project_id or self.first_project_id()))

    def update_plan(self, plan_id: int, body: dict) -> bool:
        self._exec("UPDATE plans SET name=?, body=?, updated=? WHERE id=?", (body["name"], json.dumps(body), now(),
                                                                              plan_id))
        return self.get_plan(plan_id) is not None

    def delete_plan(self, plan_id: int) -> None:
        self._exec("DELETE FROM plans WHERE id=?", (plan_id,))

    # ---------------------------------------------------------------- runs

    def create_run(self, plan_id: int | None, plan_name: str, steps: list[dict], project_id: int | None = None,
                   started_by: str = "", test_data: dict | None = None) -> int:
        # Save the data row with the run in one insert, so a failed metadata write cannot leave a queued orphan.
        return self._insert("INSERT INTO runs (plan_id, plan_name, status, created, steps, project_id, started_by, "
                            "test_data) VALUES (?,?,?,?,?,?,?,?)",
                            (plan_id, plan_name, "QUEUED", now(), json.dumps(steps),
                             project_id or self.first_project_id(), started_by,
                             json.dumps(test_data) if test_data else None))

    def update_run(self, run_id: int, **fields) -> None:
        if not fields:
            return
        for k in ("device", "steps", "approval", "diagnosis", "test_data"):
            if k in fields and fields[k] is not None and not isinstance(fields[k], str):
                fields[k] = json.dumps(fields[k])
        for k, v in fields.items():          # run text made by Test Buddy (e.g. an error quoting the tested app)
            if isinstance(v, str) and "\x00" in v:
                fields[k] = v.replace("\x00", "\ufffd")   # PostgreSQL cannot store NUL in text: the same on SQLite
        cols = ", ".join(f"{k}=?" for k in fields)
        self._exec(f"UPDATE runs SET {cols} WHERE id=?", (*fields.values(), run_id))

    def _run_dict(self, r: sqlite3.Row) -> dict:
        d = dict(r)
        d["device"] = json.loads(d["device"] or "{}")
        d["steps"] = json.loads(d["steps"] or "[]")
        d["approval"] = json.loads(d["approval"]) if d["approval"] else None
        d["diagnosis"] = json.loads(d["diagnosis"]) if d.get("diagnosis") else None
        d["test_data"] = json.loads(d["test_data"]) if d.get("test_data") else None
        return d

    def analytics_records(self, project_id: int | None, since: str, limit: int = 5000) -> list[dict]:
        """Finished runs since a time, as run records for testbuddy.analytics (one key per plan and data row)."""
        n = self._b.nullable_id
        rows = self._exec(f"""SELECT r.id, r.plan_id, r.plan_name, r.status, r.started, r.created, r.seconds, r.steps,
                             r.diagnosis, r.test_data, p.updated AS plan_updated FROM runs r
                             LEFT JOIN plans p ON p.id = r.plan_id
                             WHERE ({n} IS NULL OR r.project_id = ?) AND r.created >= ?
                             AND r.status IN ('PASSED','FAILED','BLOCKED','ERROR') ORDER BY r.id DESC LIMIT ?""",
                          (project_id, project_id, since, limit))
        out = []
        for r in rows:
            steps = json.loads(r["steps"] or "[]")
            failed = next((s for s in steps if s.get("status") == "FAILED"), None)
            row = (json.loads(r["test_data"]) if r["test_data"] else {}).get("row")
            key = f"plan {r['plan_id']}" if r["plan_id"] is not None else f"name {r['plan_name']}"
            out.append({"id": r["id"], "plan_id": r["plan_id"], "key": key + (f" row {row}" if row else ""),
                        "name": r["plan_name"] + (f" (data row {row})" if row else ""), "status": r["status"],
                        "started": r["started"] or r["created"], "seconds": r["seconds"],
                        "failed_step": failed.get("number") if failed else None,
                        "failed_summary": failed.get("summary") if failed else "",
                        "category": (json.loads(r["diagnosis"]) if r["diagnosis"] else {}).get("category", ""),
                        "changed": r["plan_updated"] or ""})
        return out[::-1]

    def get_run(self, run_id: int) -> dict | None:
        rows = self._exec("SELECT * FROM runs WHERE id=?", (run_id,))
        return self._run_dict(rows[0]) if rows else None

    def list_runs(self, limit: int = 100, plan_id: int | None = None, project_id: int | None = None) -> list[dict]:
        n = self._b.nullable_id
        rows = self._exec(f"SELECT * FROM runs WHERE ({n} IS NULL OR plan_id=?) AND ({n} IS NULL OR project_id=?) "
                          "ORDER BY id DESC LIMIT ?", (plan_id, plan_id, project_id, project_id, limit))
        out = []
        for r in rows:
            d = self._run_dict(r)
            d["counts"] = {s: sum(1 for st in d["steps"] if st.get("status") == s)
                           for s in ("PASSED", "FAILED", "BLOCKED", "SKIPPED")}
            del d["steps"]
            out.append(d)
        return out

    def run_statistics(self, project_id: int | None = None) -> tuple[dict[str, int], dict[str, int]]:
        """All finished runs by status, and the most recent 20 finished runs by status, in one snapshot."""
        statuses = ("PASSED", "FAILED", "BLOCKED", "ERROR")
        n = self._b.nullable_id
        where = f"({n} IS NULL OR project_id=?) AND status IN ('PASSED','FAILED','BLOCKED','ERROR')"
        rows = self._exec(f"""WITH recent AS (
                            SELECT status FROM runs WHERE {where} ORDER BY id DESC LIMIT 20
                            )
                            SELECT counts.status, counts.n,
                            (SELECT COUNT(*) FROM recent WHERE recent.status=counts.status) AS recent_n
                            FROM (SELECT status, COUNT(*) AS n FROM runs WHERE {where} GROUP BY status) counts""",
                          (project_id, project_id, project_id, project_id))
        totals = dict.fromkeys(statuses, 0)
        recent = dict.fromkeys(statuses, 0)
        for r in rows:
            totals[r["status"]] = r["n"]
            recent[r["status"]] = r["recent_n"]
        return totals, recent

    # ---------------------------------------------------------------- people

    USER_COLS = "id, username, display_name, role, active, created, last_login"

    def count_users(self) -> int:
        return self._exec("SELECT COUNT(*) AS n FROM users")[0]["n"]

    def count_admins(self) -> int:
        return self._exec("SELECT COUNT(*) AS n FROM users WHERE role='admin' AND active=1")[0]["n"]

    def create_user(self, username: str, display_name: str, password_hash: str, role: str) -> int:
        return self._insert("INSERT INTO users (username, display_name, password_hash, role, created) "
                            "VALUES (?,?,?,?,?)", (username, display_name, password_hash, role, now()))

    def user_row(self, username: str) -> dict | None:
        rows = self._exec("SELECT * FROM users WHERE username=?", (username,))
        return dict(rows[0]) if rows else None

    def get_user(self, user_id: int) -> dict | None:
        rows = self._exec(f"SELECT {self.USER_COLS} FROM users WHERE id=?", (user_id,))
        if not rows:
            return None
        u = dict(rows[0])
        u["active"] = bool(u["active"])
        u["projects"] = self.user_project_ids(user_id)
        return u

    def list_users(self) -> list[dict]:
        return [self.get_user(r["id"]) for r in self._exec("SELECT id FROM users ORDER BY username")]

    # ---------------------------------------------------------------- login limits (see auth.LoginLimiter)

    def server_secret(self, name: str) -> bytes:
        """A random secret kept in this database (made on first use; the same in every server process)."""
        with self._lock, self._b.connect() as c:
            c.execute(self._b.insert_ignore_secret, (name, secrets.token_bytes(32).hex()))
            return bytes.fromhex(c.execute("SELECT value FROM server_secrets WHERE name=?",
                                           (name,)).fetchone()["value"])

    def reserve_login(self, user_id: int | None, keys: list[tuple[str, str, int]], t: float, window: float,
                      max_failures: int, lock_seconds: float) -> tuple[float, list[int]]:
        """Count one login attempt before its password is checked, in one write transaction (BEGIN IMMEDIATE: other
        threads and other server processes wait), so attempts sent at the same moment cannot all get through.
        keys: (kind, hashed key, limit) for login_attempts; user_id: an account, whose failures and locked_until are
        counted the same way (the fifth failure locks it). Returns (seconds to wait, nothing counted) when a limit
        is reached, else (0, the login_attempts rows counted, which a successful login gives back)."""
        with self._lock, self._b.write_transaction() as c:
            c.execute("DELETE FROM login_attempts WHERE at <= ?", (t - window,))      # expired: cleaned up
            waits = []
            for kind, key, limit in keys:
                recent = c.execute("SELECT at FROM login_attempts WHERE kind=? AND key=? ORDER BY at DESC "
                                   "LIMIT ?", (kind, key, limit)).fetchall()
                if len(recent) >= limit:
                    waits.append(recent[-1]["at"] + window - t)
            account = None
            if user_id is not None:
                account = c.execute("SELECT failures, locked_until FROM users WHERE id=?", (user_id,)).fetchone()
                if account and account["locked_until"] > t:
                    waits.append(account["locked_until"] - t)
            if waits:
                return max(waits), []
            ids = [self._b.insert(c, "INSERT INTO login_attempts (kind, key, at) VALUES (?,?,?)", (kind, key, t))
                   for kind, key, _ in keys]
            if account:
                failures = (0 if account["locked_until"] else account["failures"]) + 1   # an expired lock starts over
                c.execute("UPDATE users SET failures=?, locked_until=? WHERE id=?",
                          (failures, t + lock_seconds if failures >= max_failures else 0, user_id))
            return 0.0, ids

    def login_succeeded(self, user_id: int, attempt_ids: list[int]) -> None:
        """The password was right: this attempt does not count, and the account's failures start over."""
        with self._lock, self._b.connect() as c:
            c.executemany(f"DELETE FROM login_attempts WHERE {self._b.row_id}=?", [(i,) for i in attempt_ids])
            c.execute("UPDATE users SET failures=0, locked_until=0, last_login=? WHERE id=?", (now(), user_id))

    def login_attempt_rows(self) -> int:
        return self._exec("SELECT COUNT(*) n FROM login_attempts")[0]["n"]

    def update_user(self, user_id: int, **fields) -> None:
        allowed = {"display_name", "role", "active", "password_hash", "failures", "locked_until", "last_login"}
        fields = {k: v for k, v in fields.items() if k in allowed}
        if fields:
            cols = ", ".join(f"{k}=?" for k in fields)
            self._exec(f"UPDATE users SET {cols} WHERE id=?", (*fields.values(), user_id))

    # ---------------------------------------------------------------- sessions

    def create_session(self, token_hash: str, user_id: int) -> None:
        t = time.time()
        self._exec("INSERT INTO sessions (token_hash, user_id, created, last_seen) VALUES (?,?,?,?)",
                   (token_hash, user_id, t, t))

    def session_user(self, token_hash: str, idle: float, longest: float) -> dict | None:
        """The active user of a session that has not expired, or None. Expired sessions are removed."""
        t = time.time()
        self._exec("DELETE FROM sessions WHERE last_seen < ? OR created < ?", (t - idle, t - longest))
        rows = self._exec("SELECT s.user_id, s.last_seen FROM sessions s JOIN users u ON u.id = s.user_id "
                          "WHERE s.token_hash=? AND u.active=1", (token_hash,))
        if not rows:
            return None
        if t - rows[0]["last_seen"] > 60:
            self._exec("UPDATE sessions SET last_seen=? WHERE token_hash=?", (t, token_hash))
        return self.get_user(rows[0]["user_id"])

    def delete_session(self, token_hash: str) -> None:
        self._exec("DELETE FROM sessions WHERE token_hash=?", (token_hash,))

    def delete_user_sessions(self, user_id: int, keep: str = "") -> None:
        self._exec("DELETE FROM sessions WHERE user_id=? AND token_hash != ?", (user_id, keep))

    # ---------------------------------------------------------------- projects

    def first_project_id(self) -> int:
        return self._exec("SELECT MIN(id) AS id FROM projects")[0]["id"]

    def list_projects(self) -> list[dict]:
        rows = self._exec("SELECT p.id, p.name, p.created, (SELECT COUNT(*) FROM plans WHERE project_id=p.id) plans, "
                          "(SELECT COUNT(*) FROM runs WHERE project_id=p.id) runs FROM projects p ORDER BY p.name")
        return [dict(r) for r in rows]

    def get_project(self, project_id: int) -> dict | None:
        return next((p for p in self.list_projects() if p["id"] == project_id), None)

    def create_project(self, name: str) -> int:
        return self._insert("INSERT INTO projects (name, created) VALUES (?,?)", (name, now()))

    def rename_project(self, project_id: int, name: str) -> None:
        self._exec("UPDATE projects SET name=? WHERE id=?", (name, project_id))

    def delete_project(self, project_id: int) -> None:
        self._exec("DELETE FROM project_members WHERE project_id=?", (project_id,))
        self._exec("DELETE FROM projects WHERE id=?", (project_id,))

    def user_project_ids(self, user_id: int) -> list[int]:
        return [r["project_id"] for r in self._exec("SELECT project_id FROM project_members WHERE user_id=? "
                                                    "ORDER BY project_id", (user_id,))]

    def set_user_projects(self, user_id: int, project_ids: list[int]) -> None:
        self._exec("DELETE FROM project_members WHERE user_id=?", (user_id,))
        for pid in sorted(set(project_ids)):
            self._exec("INSERT INTO project_members (project_id, user_id) VALUES (?,?)", (pid, user_id))

    # ---------------------------------------------------------------- activity log

    def add_audit(self, username: str, action: str, target: str = "", detail: str = "") -> None:
        self._insert("INSERT INTO audit (at, username, action, target, detail) VALUES (?,?,?,?,?)",
                     (now(), username, action, target[:200], detail[:500]))

    def list_audit(self, limit: int = 200) -> list[dict]:
        return [dict(r) for r in self._exec("SELECT * FROM audit ORDER BY id DESC LIMIT ?", (limit,))]

    # ---------------------------------------------------------------- AI usage (counts only: no prompts, no keys)

    def add_ai_usage(self, task: str, ok: bool, usage: list[dict], provider: str = "", model: str = "") -> None:
        for u in usage or [{"provider": provider, "model": model}]:
            self._insert("INSERT INTO ai_usage (created, task, provider, model, mock, ok, input_tokens, output_tokens,"
                         " seconds, cost_usd) VALUES (?,?,?,?,?,?,?,?,?,?)",
                         (now(), task, u.get("provider") or provider, u.get("model") or model, int(bool(u.get("mock"))),
                          int(ok), int(u.get("input_tokens") or 0), int(u.get("output_tokens") or 0),
                          float(u.get("seconds") or 0), u.get("cost_usd")))

    def ai_usage_totals(self) -> dict:
        r = self._exec("SELECT COUNT(*) n, COALESCE(SUM(input_tokens),0) tin, COALESCE(SUM(output_tokens),0) tout, "
                       "COALESCE(SUM(cost_usd),0) cost, SUM(CASE WHEN cost_usd IS NULL THEN 1 ELSE 0 END) unknown, "
                       "SUM(CASE WHEN ok=0 THEN 1 ELSE 0 END) failed FROM ai_usage WHERE mock=0")[0]
        return {"requests": r["n"], "input_tokens": r["tin"], "output_tokens": r["tout"],
                "cost_usd": round(r["cost"], 4), "cost_unknown": r["unknown"] or 0, "failed": r["failed"] or 0}

    # ---------------------------------------------------------------- settings

    def settings(self) -> dict:
        out = dict(DEFAULT_SETTINGS)
        out.update({r["key"]: r["value"] for r in self._exec("SELECT key, value FROM settings")})
        return out

    def save_settings(self, values: dict) -> dict:
        for k, v in values.items():
            if k in DEFAULT_SETTINGS:
                self._exec("INSERT INTO settings (key, value) VALUES (?,?) ON CONFLICT(key) DO UPDATE SET value=?",
                           (k, str(v), str(v)))
        return self.settings()


DATABASE_SETTINGS = ("TB_DATABASE_URL", "TB_DATABASE_URL_FILE")
MAX_URL_FILE = 4096           # an address is one short line; anything bigger is the wrong file
ALLOW_EXISTING_SQLITE = "TB_POSTGRESQL_ALLOW_EXISTING_SQLITE"
NOT_INSTALLED = ("{setting} is set, but PostgreSQL support is not installed here (the postgres extra: psycopg). "
                 "Install it, or remove {setting} to use SQLite.")
EXISTING_SQLITE = ("{setting} is set, but the data folder already has a SQLite database (testbuddy.db). "
                   "Test Buddy would start on PostgreSQL without that data: it is not copied, changed or "
                   "deleted, only not used. To start on PostgreSQL anyway, set " + ALLOW_EXISTING_SQLITE +
                   "=true; to keep using SQLite, remove {setting}.")


def database_url(env=None) -> tuple[str, str] | None:
    """(setting, address) of the PostgreSQL database the server is told to use, or None for SQLite. The address comes
    from TB_DATABASE_URL, or the first line of the file named by TB_DATABASE_URL_FILE (a Docker secret). Errors name
    the setting, never its value or the file's content: an address may hold a password."""
    env = os.environ if env is None else env
    url, file = ((env.get(name) or "").strip() for name in DATABASE_SETTINGS)
    if url and file:
        raise DatabaseProblem("TB_DATABASE_URL and TB_DATABASE_URL_FILE are both set: set only one of them.")
    if file:
        setting = "TB_DATABASE_URL_FILE"
        try:
            if Path(file).stat().st_size > MAX_URL_FILE:
                raise DatabaseProblem(f"The file named by {setting} is too big for a database address.")
            text = Path(file).read_text(encoding="utf-8-sig")
        except (OSError, UnicodeError):
            raise DatabaseProblem(f"The file named by {setting} cannot be read as text.") from None
        url = next((line.strip() for line in text.splitlines() if line.strip()), "")
        if not url:
            raise DatabaseProblem(f"The file named by {setting} is empty.")
    elif url:
        setting = "TB_DATABASE_URL"
    else:
        return None
    try:
        parts = urlsplit(url)
    except ValueError:
        parts = None
    if not parts or parts.scheme not in ("postgresql", "postgres") or not parts.path.strip("/"):
        raise DatabaseProblem(f"{setting} must be a postgresql:// address that names the database, "
                              "e.g. postgresql://user@host:5432/testbuddy.")
    return setting, url


def open_database(data_dir: str | Path, env=None) -> Database:
    """The database the server and its commands use: SQLite at <data dir>/testbuddy.db unless a PostgreSQL database is
    set (database_url), never one in place of the other. With PostgreSQL, run reports and app files stay in the data
    folder, and an existing testbuddy.db there is refused unless TB_POSTGRESQL_ALLOW_EXISTING_SQLITE=true: its data
    is not copied (that is a separate tool), and is never changed or deleted."""
    env = os.environ if env is None else env
    server = database_url(env)
    path = Path(data_dir) / "testbuddy.db"
    if not server:
        return Database(path)
    setting, url = server
    if path.exists() and (env.get(ALLOW_EXISTING_SQLITE) or "").strip().lower() != "true":
        raise DatabaseProblem(EXISTING_SQLITE.format(setting=setting))   # before any connection
    from .postgres import PostgresBackend               # imports psycopg only when a backend is made
    missing = False
    try:
        backend = PostgresBackend(url, setting)
    except ImportError:
        missing = True
    if missing:                                          # raised here, so the import error is not kept with it
        raise DatabaseProblem(NOT_INSTALLED.format(setting=setting))
    try:
        return Database(path, backend=backend)
    except BaseException:
        backend.close()                                  # its pool too, not only the single-instance lock
        raise
