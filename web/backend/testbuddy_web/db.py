"""SQLite storage: test plans, runs (with their steps) and settings. One file, no server to install."""
from __future__ import annotations

import json
import sqlite3
import threading
from contextlib import closing, contextmanager
from datetime import datetime
from pathlib import Path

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
CREATE TABLE IF NOT EXISTS settings (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL
);
"""

DEFAULT_SETTINGS = {"appium_url": "http://127.0.0.1:4723", "udid": "", "app_path": "", "timeout": "10",
                    "web_engine": "playwright", "web_browser": "chrome"}


def now() -> str:
    return datetime.now().isoformat(timespec="seconds")


class Database:
    def __init__(self, path: str | Path):
        self.path = str(path)
        Path(self.path).parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.Lock()
        with self._conn() as c:
            c.executescript(SCHEMA)
            for table, column, kind in (("runs", "diagnosis", "TEXT"), ("plans", "baseline_run_id", "INTEGER")):
                if column not in [r[1] for r in c.execute(f"PRAGMA table_info({table})")]:
                    c.execute(f"ALTER TABLE {table} ADD COLUMN {column} {kind}")
            # a run that was in progress when the server stopped can never finish: say so
            c.execute("UPDATE runs SET status='ERROR', message='The server stopped during this run.', "
                      "approval=NULL WHERE status IN ('QUEUED','STARTING','RUNNING','WAITING_APPROVAL')")

    @contextmanager
    def _conn(self):
        """A connection that commits on success and is always closed (Windows keeps open files locked)."""
        with closing(sqlite3.connect(self.path, timeout=10)) as c:
            c.row_factory = sqlite3.Row
            with c:
                yield c

    def _exec(self, sql: str, args: tuple = ()) -> list[sqlite3.Row]:
        with self._lock, self._conn() as c:
            cur = c.execute(sql, args)
            return cur.fetchall()

    def _insert(self, sql: str, args: tuple) -> int:
        with self._lock, self._conn() as c:
            return c.execute(sql, args).lastrowid

    # ---------------------------------------------------------------- plans

    def list_plans(self) -> list[dict]:
        rows = self._exec("""SELECT p.id, p.name, p.updated, p.body,
                             (SELECT status FROM runs r WHERE r.plan_id = p.id ORDER BY r.id DESC LIMIT 1) AS last_status,
                             (SELECT created FROM runs r WHERE r.plan_id = p.id ORDER BY r.id DESC LIMIT 1) AS last_run,
                             (SELECT group_concat(DISTINCT status) FROM runs r WHERE r.plan_id = p.id
                                AND r.created >= p.updated AND r.status IN ('PASSED','FAILED')) AS outcomes,
                             p.baseline_run_id
                             FROM plans p ORDER BY p.updated DESC""")
        out = []
        for r in rows:
            body = json.loads(r["body"])
            out.append({"id": r["id"], "name": r["name"], "updated": r["updated"], "steps": len(body.get("steps", [])),
                        "app": (body.get("app") or {}).get("package", "") or (body.get("app") or {}).get("url", ""),
                        "platform": body.get("platform") or "android", "last_status": r["last_status"],
                        "last_run": r["last_run"], "baseline_run_id": r["baseline_run_id"],
                        "flaky": set((r["outcomes"] or "").split(",")) == {"PASSED", "FAILED"}})
        return out

    def get_plan(self, plan_id: int) -> dict | None:
        rows = self._exec("SELECT * FROM plans WHERE id=?", (plan_id,))
        if not rows:
            return None
        r = rows[0]
        return {"id": r["id"], "name": r["name"], "created": r["created"], "updated": r["updated"],
                "baseline_run_id": r["baseline_run_id"], "plan": json.loads(r["body"]),
                "flaky": self.outcomes_since_edit(plan_id) == {"PASSED", "FAILED"}}

    def set_baseline(self, plan_id: int, run_id: int | None) -> None:
        self._exec("UPDATE plans SET baseline_run_id=? WHERE id=?", (run_id, plan_id))

    def outcomes_since_edit(self, plan_id: int) -> set[str]:
        rows = self._exec("""SELECT DISTINCT r.status FROM runs r JOIN plans p ON p.id = r.plan_id
                             WHERE p.id=? AND r.created >= p.updated AND r.status IN ('PASSED','FAILED')""",
                          (plan_id,))
        return {r[0] for r in rows}

    def create_plan(self, body: dict) -> int:
        t = now()
        return self._insert("INSERT INTO plans (name, body, created, updated) VALUES (?,?,?,?)",
                            (body["name"], json.dumps(body), t, t))

    def update_plan(self, plan_id: int, body: dict) -> bool:
        self._exec("UPDATE plans SET name=?, body=?, updated=? WHERE id=?", (body["name"], json.dumps(body), now(),
                                                                              plan_id))
        return self.get_plan(plan_id) is not None

    def delete_plan(self, plan_id: int) -> None:
        self._exec("DELETE FROM plans WHERE id=?", (plan_id,))

    # ---------------------------------------------------------------- runs

    def create_run(self, plan_id: int | None, plan_name: str, steps: list[dict]) -> int:
        return self._insert("INSERT INTO runs (plan_id, plan_name, status, created, steps) VALUES (?,?,?,?,?)",
                            (plan_id, plan_name, "QUEUED", now(), json.dumps(steps)))

    def update_run(self, run_id: int, **fields) -> None:
        if not fields:
            return
        for k in ("device", "steps", "approval", "diagnosis"):
            if k in fields and fields[k] is not None and not isinstance(fields[k], str):
                fields[k] = json.dumps(fields[k])
        cols = ", ".join(f"{k}=?" for k in fields)
        self._exec(f"UPDATE runs SET {cols} WHERE id=?", (*fields.values(), run_id))

    def _run_dict(self, r: sqlite3.Row) -> dict:
        d = dict(r)
        d["device"] = json.loads(d["device"] or "{}")
        d["steps"] = json.loads(d["steps"] or "[]")
        d["approval"] = json.loads(d["approval"]) if d["approval"] else None
        d["diagnosis"] = json.loads(d["diagnosis"]) if d.get("diagnosis") else None
        return d

    def get_run(self, run_id: int) -> dict | None:
        rows = self._exec("SELECT * FROM runs WHERE id=?", (run_id,))
        return self._run_dict(rows[0]) if rows else None

    def list_runs(self, limit: int = 100, plan_id: int | None = None) -> list[dict]:
        if plan_id is None:
            rows = self._exec("SELECT * FROM runs ORDER BY id DESC LIMIT ?", (limit,))
        else:
            rows = self._exec("SELECT * FROM runs WHERE plan_id=? ORDER BY id DESC LIMIT ?", (plan_id, limit))
        out = []
        for r in rows:
            d = self._run_dict(r)
            d["counts"] = {s: sum(1 for st in d["steps"] if st.get("status") == s)
                           for s in ("PASSED", "FAILED", "BLOCKED", "SKIPPED")}
            del d["steps"]
            out.append(d)
        return out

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
