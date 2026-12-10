"""Test Buddy web API (FastAPI). Serves the built web interface too, so one command starts everything.

Only listens on this computer (127.0.0.1): there is no login yet, so it must not be reachable from the network.
"""
from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any, Callable

from fastapi import FastAPI, HTTPException
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from testbuddy.doctor import checks, ready
from testbuddy.drivers.android import AndroidDriver
from testbuddy.plan import Plan, PlanError, plan_from_dict

from .db import Database
from .runs import RunBusy, RunManager

MAX_STEPS = 200
FRONTEND = Path(__file__).resolve().parents[2] / "frontend" / "dist"
EXAMPLES = Path(__file__).resolve().parents[3] / "engine" / "examples"


class PlanBody(BaseModel):
    plan: dict[str, Any] = Field(..., description="Plan JSON, same format as engine/examples")


class Approval(BaseModel):
    approve: bool


class Settings(BaseModel):
    appium_url: str | None = None
    udid: str | None = None
    app_path: str | None = None
    timeout: float | None = Field(None, gt=0, le=120)


def android_driver(plan: Plan, settings: dict) -> AndroidDriver:
    app_path = plan.app_path or settings.get("app_path", "")
    if app_path and not os.path.isfile(app_path):
        raise FileNotFoundError(f"App file not found: {app_path} (Settings > App file)")
    return AndroidDriver(server=settings.get("appium_url") or "http://127.0.0.1:4723", app_package=plan.app_package,
                         app_path=app_path, udid=settings.get("udid", ""))


def check_plan(body: dict) -> Plan:
    steps = body.get("steps") if isinstance(body, dict) else None
    if isinstance(steps, list) and len(steps) > MAX_STEPS:
        raise HTTPException(422, {"errors": [f"A plan can have at most {MAX_STEPS} steps."]})
    try:
        return plan_from_dict(body)
    except PlanError as e:
        lines = [l[2:] for l in str(e).splitlines() if l.startswith("- ")] or [str(e)]
        raise HTTPException(422, {"errors": lines}) from None


def create_app(data_dir: str | Path = None, driver_factory: Callable[[Plan, dict], Any] = android_driver,
               doctor: Callable[[str], list] = checks) -> FastAPI:
    data_dir = Path(data_dir or Path(__file__).resolve().parents[2] / "data")
    db = Database(data_dir / "testbuddy.db")
    runs_dir = (data_dir / "runs").resolve()
    manager = RunManager(db, runs_dir, driver_factory)
    app = FastAPI(title="Test Buddy", version="0.2.0")
    app.state.db, app.state.manager = db, manager

    # ---------------------------------------------------------------- status

    @app.get("/api/status")
    def status():
        return {"version": "0.2.0", "busy": manager.busy(),
                "ai_connected": bool(os.environ.get("ANTHROPIC_API_KEY")), "ai_available": False}

    @app.get("/api/doctor")
    def doctor_route():
        results = doctor(db.settings()["appium_url"])
        return {"ready": ready(results), "checks": results}

    @app.get("/api/settings")
    def get_settings():
        return db.settings()

    @app.put("/api/settings")
    def put_settings(body: Settings):
        values = {k: v for k, v in body.model_dump().items() if v is not None}
        if values.get("app_path") and not os.path.isfile(values["app_path"]):
            raise HTTPException(422, {"errors": [f"App file not found: {values['app_path']}"]})
        return db.save_settings(values)

    @app.get("/api/summary")
    def summary():
        runs = db.list_runs(limit=500)
        done = [r for r in runs if r["status"] in ("PASSED", "FAILED", "BLOCKED", "ERROR")]
        recent = done[:20]
        passed = sum(1 for r in recent if r["status"] == "PASSED")
        return {"plans": len(db.list_plans()), "runs": len(done),
                "pass_rate": round(100 * passed / len(recent)) if recent else None, "recent_count": len(recent),
                "last_run": runs[0] if runs else None, "recent": runs[:8],
                "by_status": {s: sum(1 for r in done if r["status"] == s) for s in ("PASSED", "FAILED", "BLOCKED",
                                                                                    "ERROR")}}

    # ---------------------------------------------------------------- plans

    @app.get("/api/plans")
    def list_plans():
        return db.list_plans()

    @app.get("/api/examples")
    def examples():
        out = []
        for f in sorted(EXAMPLES.glob("*.json")) if EXAMPLES.is_dir() else []:
            try:
                body = json.loads(f.read_text(encoding="utf-8"))
                out.append({"file": f.name, "name": body.get("name", f.stem), "steps": len(body.get("steps", [])),
                            "plan": body})
            except (OSError, ValueError):
                continue
        return out

    @app.post("/api/plans/validate")
    def validate(body: PlanBody):
        plan = check_plan(body.plan)
        return {"ok": True, "steps": [s.summary() for s in plan.steps]}

    @app.post("/api/plans", status_code=201)
    def create_plan(body: PlanBody):
        check_plan(body.plan)
        return db.get_plan(db.create_plan(body.plan))

    @app.get("/api/plans/{plan_id}")
    def get_plan(plan_id: int):
        p = db.get_plan(plan_id)
        if not p:
            raise HTTPException(404, "Plan not found")
        return p

    @app.put("/api/plans/{plan_id}")
    def update_plan(plan_id: int, body: PlanBody):
        if not db.get_plan(plan_id):
            raise HTTPException(404, "Plan not found")
        check_plan(body.plan)
        db.update_plan(plan_id, body.plan)
        return db.get_plan(plan_id)

    @app.delete("/api/plans/{plan_id}", status_code=204)
    def delete_plan(plan_id: int):
        db.delete_plan(plan_id)

    @app.post("/api/plans/{plan_id}/run", status_code=202)
    def run_plan_route(plan_id: int):
        p = db.get_plan(plan_id)
        if not p:
            raise HTTPException(404, "Plan not found")
        check_plan(p["plan"])
        try:
            run_id = manager.start(p["plan"], plan_id)
        except RunBusy as e:
            raise HTTPException(409, str(e)) from None
        return {"run_id": run_id}

    # ---------------------------------------------------------------- runs

    @app.get("/api/runs")
    def list_runs(plan_id: int | None = None, limit: int = 100):
        return db.list_runs(limit=max(1, min(limit, 500)), plan_id=plan_id)

    @app.get("/api/runs/{run_id}")
    def get_run(run_id: int):
        r = db.get_run(run_id)
        if not r:
            raise HTTPException(404, "Run not found")
        return r

    @app.post("/api/runs/{run_id}/approval")
    def approval(run_id: int, body: Approval):
        if not manager.answer(run_id, body.approve):
            raise HTTPException(409, "This run is not waiting for an approval.")
        return {"ok": True}

    @app.get("/api/runs/{run_id}/files/{file_path:path}")
    def run_file(run_id: int, file_path: str):
        r = db.get_run(run_id)
        if not r or not r.get("folder"):
            raise HTTPException(404, "Run not found")
        folder = Path(r["folder"]).resolve()
        target = (folder / file_path).resolve()
        if runs_dir not in folder.parents or folder not in target.parents or not target.is_file():
            raise HTTPException(404, "File not found")          # also blocks ../ tricks outside the run folder
        return FileResponse(target)

    # ---------------------------------------------------------------- web interface

    if FRONTEND.is_dir():
        app.mount("/assets", StaticFiles(directory=FRONTEND / "assets"), name="assets")

        @app.get("/{path:path}", include_in_schema=False)
        def spa(path: str):
            if path.startswith("api/"):
                return JSONResponse({"detail": "Not found"}, status_code=404)
            f = (FRONTEND / path).resolve()
            if path and FRONTEND in f.parents and f.is_file():
                return FileResponse(f)
            return FileResponse(FRONTEND / "index.html")

    return app
