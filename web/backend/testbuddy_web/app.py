"""Test Buddy web API (FastAPI). Serves the built web interface too, so one command starts everything.

Only listens on this computer (127.0.0.1). Everyone logs in (accounts.py); plans and runs belong to projects.
"""
from __future__ import annotations

import json
import os
import re
from pathlib import Path
from typing import Any, Callable, Literal

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import FileResponse, JSONResponse, PlainTextResponse, Response
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from testbuddy.doctor import ANDROID_DRIVER, areas, checks, ready
from testbuddy.cloud import CloudError, check_cloud_name, cloud_from, is_repository_key, status as cloud_status
from testbuddy.drivers import driver_for
from testbuddy.redact import BAD_ADDRESS, short_address
from testbuddy import ai, notify
from testbuddy.envfile import variable_status
from testbuddy.plan import Plan, PlanError, app_file_exists, plan_from_dict

from . import accounts, appfiles, auth
from .accounts import audit, can_see, current_project, me
from .api_recorder import ApiRecorder, ApiRecorderError
from .db import DatabaseUnavailable, now as _now, open_database
from .explorer import Explorer, ExplorerError
from .recorder import Recorder, RecorderError
from .runs import RunBusy, RunManager, ShuttingDown
from .shutdown import Shutdown

MAX_STEPS = 200
FRONTEND = Path(__file__).resolve().parents[2] / "frontend" / "dist"
EXAMPLES = Path(__file__).resolve().parents[3] / "engine" / "examples"
ENV_NAME = re.compile(r"env:([A-Za-z_][A-Za-z0-9_]*)")      # env:NAME in a step, {{env:NAME}} in an API plan


class PlanBody(BaseModel):
    plan: dict[str, Any] = Field(..., description="Plan JSON, same format as engine/examples")


class Approval(BaseModel):
    approve: bool


class RunMany(BaseModel):
    plan_ids: list[int] = Field(..., min_length=1, max_length=200)


class Fix(BaseModel):
    step: int
    target: str | None = None
    value: str | None = None


class Baseline(BaseModel):
    run_id: int | None = None


class RecStart(BaseModel):
    platform: Literal["android", "ios"] = "android"   # app recordings (url set = a website)
    package: str = ""
    app_path: str | None = None
    url: str | None = None                     # set = record a website


class MaestroImport(BaseModel):
    flow: str = Field(min_length=1, max_length=200_000)
    name: str = Field(default="", max_length=200)


class FileImport(BaseModel):
    text: str = Field(min_length=1, max_length=5_000_000)
    filename: str = Field(default="", max_length=300)
    url: str = Field(default="", max_length=2000)


class DataUpload(BaseModel):
    text: str = Field(min_length=1, max_length=2_000_000)
    filename: str = Field(default="", max_length=300)


class RecAction(BaseModel):
    kind: str
    x: float | None = None
    y: float | None = None
    value: str | None = None
    confirm: bool = False


class ApiRecStart(BaseModel):
    url: str
    headers: dict[str, str] | None = None


class ApiRecSend(BaseModel):
    method: str
    path: str
    body: str | None = None
    headers: dict[str, str] | None = None
    description: str | None = None
    confirm: bool = False


class ApiRecCheck(BaseModel):
    kind: str
    path: str | None = None
    value: str | None = None


class ApiRecSave(BaseModel):
    path: str
    name: str


class RecSteps(BaseModel):
    steps: list[dict[str, Any]]


class RecSave(BaseModel):
    name: str = Field(..., min_length=1)
    instruction: str | None = None
    steps: list[dict[str, Any]] | None = None


class AIDraftBody(BaseModel):
    request: str = Field(..., min_length=1, max_length=4000, description="what to test, in words")
    platform: Literal["android", "ios", "web", "api"] = "web"
    url: str = Field("", max_length=2000)
    package: str = Field("", max_length=300)          # iPhone: the bundle id


class AIExploreBody(BaseModel):
    goal: str = Field(..., min_length=1, max_length=2000, description="what to reach, in words")
    platform: Literal["android", "ios", "web"] = "web"
    url: str = Field("", max_length=2000)
    package: str = Field("", max_length=300)
    max_steps: int = Field(20, ge=1, le=40)


class AIApproval(BaseModel):
    approve: bool


class AIFixApply(BaseModel):
    accept_warnings: bool = False


class AIAnswerBody(AIDraftBody):
    answer: str = Field(..., min_length=1, max_length=200_000, description="the chat's answer, pasted")


class Settings(BaseModel):
    appium_url: str | None = None
    udid: str | None = None
    app_path: str | None = None
    timeout: float | None = Field(None, gt=0, le=120)
    web_engine: Literal["playwright", "selenium"] | None = None      # how website tests drive the browser
    web_browser: Literal["chrome", "edge", "firefox", "webkit", "iphone"] | None = None  # Playwright: chrome = its
    # Chromium; webkit = Safari's engine; iphone = WebKit as an iPhone (screen, touch, user agent; not a real iPhone)
    selenium_grid: str | None = Field(None, max_length=500)          # Selenium: run browsers on this Grid
    parallel_runs: int | None = Field(None, ge=1, le=8)              # website and API tests at the same time
    cloud: Literal["", "perfecto"] | None = None                     # app tests on a device cloud ("" = this computer)
    cloud_name: str | None = Field(None, max_length=100)             # Perfecto: <name>.perfectomobile.com
    cloud_device: str | None = Field(None, max_length=200)           # one device id, or empty
    cloud_model: str | None = Field(None, max_length=200)            # any device of this model (a pattern)
    cloud_os_version: str | None = Field(None, max_length=20)
    # the cloud's security token is deliberately not a setting: TB_PERFECTO_TOKEN in the server's environment only


def short_addresses(settings: dict) -> dict:
    """Settings for people who cannot change them, and for the activity log: servers as http://host:port only."""
    return {k: short_address(v) if k in ("appium_url", "selenium_grid", "cloud_name") else v for k, v in settings.items()}


def checked_address(address: str, wanted: str) -> str:
    """A server address as it may be saved. A login or a token in it is refused, without repeating it."""
    address = address.strip()
    if any(c in address for c in "@?#"):
        raise HTTPException(422, {"errors": [wanted + " It must not contain a user name, a password or anything "
                                                      "after a ? or #."]})
    if address and (not address.startswith(("http://", "https://")) or short_address(address) == BAD_ADDRESS):
        raise HTTPException(422, {"errors": [wanted]})
    return address


def make_driver(plan: Plan, settings: dict):
    """A browser for website plans, the Android device for app plans."""
    if plan.platform == "web":
        return driver_for(plan, viewport=settings.get("viewport") or "1280x800",
                          web_engine=settings.get("web_engine") or "playwright",
                          browser=settings.get("web_browser") or "chrome",
                          grid=settings.get("selenium_grid") or "")
    cloud = cloud_from(settings)                 # None: this computer's Appium; CloudError: says what is missing
    app_path = plan.app_path or settings.get("app_path", "")
    if app_path and not app_file_exists(app_path) and not (cloud and is_repository_key(app_path)):
        raise FileNotFoundError(f"App file not found: {app_path} (Settings > App file)")
    return driver_for(plan, appium_url=settings.get("appium_url") or "", udid=settings.get("udid", ""),
                      app_path=app_path, cloud=cloud)


android_driver = make_driver            # old name


def check_plan(body: dict) -> Plan:
    steps = body.get("steps") if isinstance(body, dict) else None
    if isinstance(steps, list) and len(steps) > MAX_STEPS:
        raise HTTPException(422, {"errors": [f"A plan can have at most {MAX_STEPS} steps."]})
    try:
        plan = plan_from_dict(body)
    except PlanError as e:
        lines = [l[2:] for l in str(e).splitlines() if l.startswith("- ")] or [str(e)]
        raise HTTPException(422, {"errors": lines}) from None
    from testbuddy.testdata import check
    problems = check(body)
    if problems:
        lines = []
        for p in problems:              # "The test data has problems:\n- a\n- b" becomes a, b
            lines += [l[2:] for l in p.splitlines() if l.startswith("- ")] or [p]
        raise HTTPException(422, {"errors": lines})
    return plan


def expand_plan(body: dict) -> list[dict]:
    """The runs a plan makes: one per test data row (placeholders filled in), or just one."""
    from testbuddy.testdata import DataError, expand
    try:
        return expand(body)
    except DataError as e:
        lines = [l[2:] for l in str(e).splitlines() if l.startswith("- ")] or [str(e)]
        raise HTTPException(422, {"errors": lines}) from None


def now_text() -> str:
    import datetime as dt
    return dt.datetime.now().isoformat(timespec="seconds")


DEFAULT_DATA = Path(__file__).resolve().parents[2] / "data"      # web/data


# ---------------------------------------------------------------------------------------------- security headers

PAGE_CSP = ("default-src 'self'; script-src 'self'; style-src 'self' 'unsafe-inline'; img-src 'self' data: blob:; "
            "font-src 'self' data:; connect-src 'self'; object-src 'none'; base-uri 'self'; form-action 'self'; "
            "frame-ancestors 'none'")
# The demo shop is a page to test, with its script and styles inline on purpose.
DEMO_CSP = ("default-src 'self'; script-src 'self' 'unsafe-inline'; style-src 'self' 'unsafe-inline'; "
            "img-src 'self' data:; connect-src 'self'; object-src 'none'; base-uri 'self'; frame-ancestors 'none'")
# Run files hold what the tested app showed (page sources, answers): never run them as part of Test Buddy.
RUN_FILE_CSP = ("sandbox; default-src 'none'; img-src 'self' data:; style-src 'unsafe-inline'; "
                "frame-ancestors 'none'")


def install_security_headers(app: FastAPI) -> None:
    import re as _re
    run_file = _re.compile(r"^/api/runs/[^/]+/files/")

    @app.middleware("http")
    async def security_headers(request: Request, call_next):
        response = await call_next(request)
        path = request.url.path
        h = response.headers
        h.setdefault("X-Content-Type-Options", "nosniff")
        h.setdefault("Referrer-Policy", "no-referrer")
        h.setdefault("X-Frame-Options", "DENY")
        h.setdefault("Cross-Origin-Opener-Policy", "same-origin")
        h.setdefault("Permissions-Policy", "camera=(), microphone=(), geolocation=(), payment=()")
        if run_file.match(path):
            h["Content-Security-Policy"] = RUN_FILE_CSP
        elif path.startswith("/demo-shop"):
            h.setdefault("Content-Security-Policy", DEMO_CSP)
        else:
            h.setdefault("Content-Security-Policy", PAGE_CSP)
        if path.startswith("/api/"):
            h.setdefault("Cache-Control", "no-store")
        if request.url.scheme == "https":           # the connection itself, or a proxy named in TB_TRUSTED_PROXIES
            h.setdefault("Strict-Transport-Security", "max-age=31536000")
        return response


def create_app(data_dir: str | Path = None, driver_factory: Callable[[Plan, dict], Any] = make_driver,
               doctor: Callable[[str], list] = checks,
               ai_provider: Callable[[], Any] = ai.get_provider) -> FastAPI:
    data_dir = Path(data_dir or DEFAULT_DATA)
    db = open_database(data_dir)
    db.stop_unfinished_runs()
    runs_dir = (data_dir / "runs").resolve()
    apps_root = data_dir / "apps"                 # the only app files a run, recording or exploration may install
    driver_factory = appfiles.guard(driver_factory, apps_root)
    manager = RunManager(db, runs_dir, driver_factory)
    recorder = Recorder(manager._busy, driver_factory)
    explorer = Explorer(manager._busy, driver_factory)
    shutdown = Shutdown(manager, recorder, explorer)
    app = FastAPI(title="Test Buddy", version="0.5.0", lifespan=shutdown.lifespan)
    app.state.shutdown = shutdown
    explorer.on_finish = lambda s: db.add_ai_usage("explore", s["status"] != "error", s.get("usage") or [],
                                                   s.get("provider", ""), s.get("model", ""))
    app.state.explorer = explorer
    api_recorder = ApiRecorder()
    app.state.api_recorder = api_recorder
    app.state.db, app.state.manager, app.state.recorder = db, manager, recorder
    accounts.install(app, db)                     # logins, roles, projects, activity log
    app.add_exception_handler(DatabaseUnavailable, lambda request, e: accounts.database_unavailable())
    app.add_exception_handler(ShuttingDown, lambda request, e: JSONResponse({"detail": {"errors": [str(e)]}}, 503))
    install_security_headers(app)                 # added last, so it also covers the guard's own answers

    # ---------------------------------------------------------------- status

    @app.get("/api/status")
    def status():
        return {"version": "0.8.0", "busy": manager.busy(), "recording": recorder.active,
                "running": manager.running(), "parallel_runs": manager.limit(),
                "ai_connected": ai.status()["configured"], "ai_available": True}

    # ---------------------------------------------------------------- AI (optional)

    @app.get("/api/ai/status")
    def ai_status():
        # the server-wide totals (all projects, everyone) are for admins; others see their own run's usage only
        return {**ai.status(), "usage": db.ai_usage_totals() if me()["role"] == "admin" else None}

    @app.post("/api/ai/draft")
    def ai_draft(body: AIDraftBody):
        """The AI writes a plan for a person to review. Nothing is saved or run here."""
        app_info = _app_info(body)
        try:
            provider = ai_provider()
        except ai.AIError as e:
            raise HTTPException(422, {"errors": [str(e)]}) from None
        try:
            d = ai.draft_plan(body.request, body.platform, app_info, provider)
        except ai.AIError as e:
            db.add_ai_usage("plan", False, [{"provider": getattr(provider, "name", ""), "mock": getattr(provider, "mock", False),
                                             "model": getattr(provider, "model", "")}])
            raise HTTPException(422, {"errors": [str(e)]}) from None
        db.add_ai_usage("plan", True, d.usage)
        return d.to_dict()

    def _app_info(body: AIDraftBody) -> dict:
        if body.platform == "ios":
            return {"bundle_id": body.package.strip()}
        return {"url": body.url.strip()} if body.platform in ("web", "api") else {"package": body.package.strip()}

    @app.post("/api/ai/prompt")
    def ai_prompt(body: AIDraftBody):
        """Copy and paste: the text to paste into GitHub Copilot Chat (or any AI chat). Nothing is sent anywhere."""
        try:
            return {"prompt": ai.paste_prompt(body.request, body.platform, _app_info(body))}
        except ai.AIError as e:
            raise HTTPException(422, {"errors": [str(e)]}) from None

    # ---------------------------------------------------------------- AI agents (Stage 11)

    def _provider():
        try:
            return ai_provider()
        except ai.AIError as e:
            raise HTTPException(422, {"errors": [str(e)]}) from None

    # ---------------------------------------------------------------- who is using the live tools
    # The recorder, the API recorder and the AI explorer exist once per server. While one is open, only the person
    # who opened it (and admins, who may stop it) can see it or act in it; anyone else sees that it is in use.
    owners: dict[str, dict] = {}

    def _take(tool: str) -> None:
        user = me()
        owners[tool] = {"id": user["id"], "username": user["username"]}

    def _owner_other(tool: str, active: bool) -> dict | None:
        """The person using this tool when that is someone else (None when it is free or yours)."""
        owner = owners.get(tool)
        if not active or not owner or owner["id"] == me()["id"]:
            return None
        return owner

    def _must_own(tool: str, active: bool, stopping: bool = False) -> None:
        owner = _owner_other(tool, active)
        if owner and not (stopping and me()["role"] == "admin"):
            raise HTTPException(409, {"errors": [f"{owner['username']} is using this right now. "
                                                 "You can start when they finish."]})

    def _hidden(tool: str, state: dict, owner: dict) -> dict:
        blank = {"active": False, "in_use_by": owner["username"],
                 "message": f"{owner['username']} is using this right now. You can start when they finish.",
                 "version": state.get("version", 0)}
        if tool == "explorer":
            return {**blank, "status": ""}
        keep = {k: v for k, v in state.items() if k in ("width", "height", "platform")}
        return {**keep, **blank, "steps": [], "elements": [], "url": "", "package": "", "page": "", "headers": {},
                "saved": [], "answer": None}

    def _shown(tool: str, state: dict, active: bool) -> dict:
        owner = _owner_other(tool, active)
        return _hidden(tool, state, owner) if owner and me()["role"] != "admin" else state

    def _explorer_active() -> bool:
        return bool(explorer.state().get("active"))

    @app.post("/api/ai/explore", status_code=202)
    def ai_explore(body: AIExploreBody):
        """The AI explores the app live towards a goal. The result is a plan to review; nothing is saved."""
        if recorder.active:
            raise HTTPException(409, {"errors": ["A recording is open. Finish it first."]})
        _must_own("explorer", _explorer_active())
        provider = _provider()
        try:
            s = explorer.start(body.goal, body.platform, body.url, body.package,
                               {**db.settings(), "_project_id": current_project(db)}, provider,
                               me()["username"], body.max_steps)
        except ExplorerError as e:
            raise HTTPException(409 if "busy" in str(e) or "already" in str(e) else 422, {"errors": [str(e)]}) from None
        _take("explorer")
        audit(db, "ai.explore", body.url or body.package, body.goal[:200])
        return s

    @app.get("/api/ai/explore")
    def ai_explore_state():
        return _shown("explorer", explorer.state(), _explorer_active())

    @app.get("/api/ai/explore/screen.png")
    def ai_explore_screen(v: int = 0):
        if not explorer.png or (_owner_other("explorer", _explorer_active()) and me()["role"] != "admin"):
            raise HTTPException(404, "No screen yet.")
        return Response(explorer.png, media_type="image/png", headers={"Cache-Control": "no-store"})

    @app.post("/api/ai/explore/approval")
    def ai_explore_approval(body: AIApproval):
        _must_own("explorer", _explorer_active())
        try:
            explorer.answer(body.approve)
        except ExplorerError as e:
            raise HTTPException(409, {"errors": [str(e)]}) from None
        audit(db, "ai.explore.approval", "", "approved" if body.approve else "refused")
        return explorer.state()

    @app.post("/api/ai/explore/stop")
    def ai_explore_stop():
        _must_own("explorer", _explorer_active(), stopping=True)
        explorer.stop()
        return explorer.state()

    def _failure(run_id: int):
        from testbuddy.ai.agents import load_failure
        r = _run_or_404(run_id)
        p = db.get_plan(r["plan_id"]) if r.get("plan_id") else None
        if not r.get("folder"):
            raise HTTPException(409, {"errors": ["This run has no results yet."]})
        try:
            return r, p, load_failure(r["folder"], p["plan"] if p else {})
        except ai.AIError as e:
            raise HTTPException(422, {"errors": [str(e)]}) from None

    def _ai_file(r: dict, name: str) -> Path:
        return Path(r["folder"]) / name

    def _read_ai(r: dict, name: str) -> dict | None:
        f = _ai_file(r, name) if r.get("folder") else None
        try:
            return json.loads(f.read_text(encoding="utf-8")) if f and f.is_file() else None
        except ValueError:
            return None

    @app.get("/api/runs/{run_id}/ai")
    def ai_for_run(run_id: int):
        """The AI explanation and fix proposal already made for this run (if any)."""
        r = _run_or_404(run_id)
        return {"explanation": _read_ai(r, "ai-explanation.json"), "fix": _read_ai(r, "ai-fix.json")}

    @app.post("/api/runs/{run_id}/ai/explain")
    def ai_explain(run_id: int):
        from testbuddy.ai.agents import explain
        r, p, failure = _failure(run_id)
        provider = _provider()
        try:
            e = explain(failure, provider)
        except ai.AIError as err:
            db.add_ai_usage("explain", False, [], getattr(provider, "name", ""), getattr(provider, "model", ""))
            raise HTTPException(422, {"errors": [str(err)]}) from None
        db.add_ai_usage("explain", True, e.usage)
        out = {**e.to_dict(), "created": _now(), "by": me()["username"]}
        _ai_file(r, "ai-explanation.json").write_text(json.dumps(out, ensure_ascii=False, indent=1), encoding="utf-8")
        audit(db, "ai.explain", f"run {run_id}", e.label)
        return out

    @app.post("/api/runs/{run_id}/ai/fix")
    def ai_fix(run_id: int):
        """The AI proposes changes to the plan. Nothing is saved until a person approves (ai/fix/apply)."""
        from testbuddy.ai.agents import propose_fix
        r, p, failure = _failure(run_id)
        if not p:
            raise HTTPException(404, {"errors": ["The plan of this run no longer exists."]})
        _same_steps(r, p)
        provider = _provider()
        try:
            f = propose_fix(failure, provider)
        except ai.AIError as err:
            db.add_ai_usage("fix", False, [], getattr(provider, "name", ""), getattr(provider, "model", ""))
            raise HTTPException(422, {"errors": [str(err)]}) from None
        db.add_ai_usage("fix", True, f.usage)
        out = {**f.to_dict(), "base": p["plan"], "plan_id": p["id"], "created": _now(), "by": me()["username"],
               "applied": None, "undone": None}
        _ai_file(r, "ai-fix.json").write_text(json.dumps(out, ensure_ascii=False, indent=1), encoding="utf-8")
        audit(db, "ai.fix.proposed", f"run {run_id}", f"{f.kind}, {len(f.diff)} change(s)")
        return out

    def _same_steps(r: dict, p: dict) -> None:
        steps = p["plan"].get("steps", [])
        if len(steps) != len(r["steps"]) or any(s.get("action") != rs.get("action") for s, rs in zip(steps, r["steps"])):
            raise HTTPException(409, {"errors": ["The plan was edited after this run. Run it again first."]})

    @app.post("/api/runs/{run_id}/ai/fix/apply")
    def ai_fix_apply(run_id: int, body: AIFixApply):
        """A person approved the AI's fix: save it as the plan, then run the plan again to check it."""
        r = _run_or_404(run_id)
        prop = _read_ai(r, "ai-fix.json")
        if not prop or not prop.get("diff"):
            raise HTTPException(404, {"errors": ["There is no proposed fix for this run."]})
        if prop.get("applied"):
            raise HTTPException(409, {"errors": ["This fix was already applied."]})
        p = db.get_plan(prop["plan_id"])
        if not p or not can_see(p["project_id"]):
            raise HTTPException(404, {"errors": ["The plan no longer exists."]})
        if p["plan"] != prop["base"]:
            raise HTTPException(409, {"errors": ["The plan was changed after this fix was proposed. Ask for a new fix."]})
        if prop.get("warnings") and not body.accept_warnings:
            raise HTTPException(422, {"errors": ["Please read the warnings and confirm them first."]})
        check_plan(prop["plan"])
        db.update_plan(p["id"], prop["plan"])
        prop["applied"] = {"at": _now(), "by": me()["username"]}
        audit(db, "plan.ai_fix", f"plan {p['id']}", f"from run {run_id}: " + "; ".join(
            f"step {d['step']} {d['change']}" for d in prop["diff"]))
        run_ids, message = [], ""
        try:
            bodies = expand_plan(prop["plan"])
            run_ids = [manager.start(bodies[0], p["id"], p["project_id"], me()["username"])]
            for b in bodies[1:]:
                run_ids.append(manager.start(b, p["id"], p["project_id"], me()["username"], queue=True))
            for rid, b in zip(run_ids, bodies):
                audit(db, "run.start", f"run {rid}", b["name"] + " (checking an AI fix)")
        except RunBusy as e:
            message = f"The fix is saved, but it could not be run now: {e}"
        prop["check_runs"] = run_ids
        _ai_file(r, "ai-fix.json").write_text(json.dumps(prop, ensure_ascii=False, indent=1), encoding="utf-8")
        return {"plan": db.get_plan(p["id"]), "run_ids": run_ids, "message": message}

    @app.post("/api/runs/{run_id}/ai/fix/undo")
    def ai_fix_undo(run_id: int):
        r = _run_or_404(run_id)
        prop = _read_ai(r, "ai-fix.json")
        if not prop or not prop.get("applied") or prop.get("undone"):
            raise HTTPException(409, {"errors": ["There is no applied fix to undo."]})
        p = db.get_plan(prop["plan_id"])
        if not p or not can_see(p["project_id"]):
            raise HTTPException(404, {"errors": ["The plan no longer exists."]})
        if p["plan"] != prop["plan"]:
            raise HTTPException(409, {"errors": ["The plan was edited after the fix; change it in the editor instead."]})
        db.update_plan(p["id"], prop["base"])
        prop["undone"] = {"at": _now(), "by": me()["username"]}
        _ai_file(r, "ai-fix.json").write_text(json.dumps(prop, ensure_ascii=False, indent=1), encoding="utf-8")
        audit(db, "plan.ai_fix.undo", f"plan {p['id']}", f"from run {run_id}")
        return {"plan": db.get_plan(p["id"])}

    @app.post("/api/ai/answer")
    def ai_answer(body: AIAnswerBody):
        """Copy and paste: check the chat's answer like any AI plan. Nothing is saved or run here."""
        try:
            return ai.plan_from_answer(body.answer, body.request, body.platform, _app_info(body)).to_dict()
        except ai.PasteProblem as e:
            raise HTTPException(422, {"errors": [str(e)], "fix_prompt": e.fix_prompt}) from None
        except ai.AIError as e:
            raise HTTPException(422, {"errors": [str(e)]}) from None

    @app.get("/api/doctor")
    def doctor_route():
        settings = db.settings()
        cloud = cloud_status(settings)
        skip = {"Device cloud"} | (set() if cloud["ok"] is None else {ANDROID_DRIVER})     # not used on a cloud
        results = [c for c in doctor(settings["appium_url"]) if c.get("name") not in skip] + [cloud]
        return {"ready": ready(results), "checks": results, "areas": areas(
            results, web_engine=settings["web_engine"], browser=settings["web_browser"],
            grid=settings["selenium_grid"], appium_url=settings["appium_url"])}

    @app.get("/api/devices")
    def devices_route():
        """Connected Android emulators and phones (adb), with what to fix for ones that cannot be used."""
        from testbuddy.devices import NONE_CONNECTED, list_devices
        found = list_devices()
        return {"devices": [d.to_dict() for d in found], "chosen": db.settings().get("udid", ""),
                "help": "" if found else NONE_CONNECTED}

    @app.post("/api/plans/import-maestro", status_code=201)
    def import_maestro(body: MaestroImport):
        from testbuddy.maestro import MaestroError, flow_to_plan
        try:
            plan, notes = flow_to_plan(body.flow, name=body.name)
        except MaestroError as e:
            raise HTTPException(422, {"errors": [str(e)]}) from None
        plan_id = db.create_plan(plan, current_project(db))
        audit(db, "plan.import", f"plan {plan_id}", f"Maestro flow, {len(plan['steps'])} steps")
        return {"id": plan_id, "notes": notes, "steps": len(plan["steps"])}

    @app.post("/api/plans/import", status_code=201)
    def import_file(body: FileImport):
        """An OpenAPI / Swagger description, a Postman collection or a Maestro flow: one or more plans."""
        from testbuddy.apiimport import ImportError_, import_text
        if body.url and not body.url.startswith(("http://", "https://")):
            raise HTTPException(422, {"errors": ["The API address must start with http:// or https://."]})
        try:
            kind, plans, notes = import_text(body.text, body.filename, base_url=body.url.strip())
        except ImportError_ as e:
            raise HTTPException(422, {"errors": [str(e)]}) from None
        if len(plans) > 100:
            raise HTTPException(422, {"errors": [f"This file makes {len(plans)} plans; at most 100 at a time."]})
        project = current_project(db)
        made = []
        for plan in plans:
            plan_id = db.create_plan(plan, project)
            made.append({"id": plan_id, "name": plan["name"], "steps": len(plan["steps"]),
                         "rows": len(plan.get("data") or [])})
        audit(db, "plan.import", ", ".join(f"plan {m['id']}" for m in made), f"{kind}, {len(made)} plans")
        return {"kind": kind, "plans": made, "notes": notes}

    @app.post("/api/test-data/parse")
    def parse_test_data(body: DataUpload):
        """Rows from an uploaded CSV or JSON file, for the plan editor's test data table (nothing is saved)."""
        from testbuddy.testdata import DataError, from_upload
        try:
            rows = from_upload(body.text, body.filename)
        except DataError as e:
            lines = [l[2:] for l in str(e).splitlines() if l.startswith("- ")] or [str(e)]
            raise HTTPException(422, {"errors": lines}) from None
        return {"rows": rows}

    @app.get("/api/settings")
    def get_settings():
        return db.settings() if me()["role"] == "admin" else short_addresses(db.settings())

    @app.put("/api/settings")
    def put_settings(body: Settings):
        values = {k: v for k, v in body.model_dump().items() if v is not None}
        if "cloud_name" in values:
            values["cloud_name"] = values["cloud_name"].strip()
            try:
                check_cloud_name(values["cloud_name"])
            except CloudError as e:
                raise HTTPException(422, {"errors": [str(e)]}) from None
        merged = {**db.settings(), **values}
        if merged.get("cloud"):
            try:                                 # a bad cloud name is refused now; a missing token is only a warning
                cloud_from(merged, env={**os.environ, "TB_PERFECTO_TOKEN": os.environ.get("TB_PERFECTO_TOKEN") or "x"})
            except CloudError as e:
                raise HTTPException(422, {"errors": [str(e)]}) from None
        if values.get("app_path"):              # the shared app folder (or a device-cloud app)
            try:
                appfiles.checked(values["app_path"], apps_root, None, bool(merged.get("cloud")))
            except appfiles.AppFileError as e:
                raise HTTPException(422, {"errors": [str(e)]}) from None
        if "selenium_grid" in values:
            values["selenium_grid"] = checked_address(
                values["selenium_grid"], "Selenium Grid: an address like http://127.0.0.1:4444 "
                                         "(or empty to use the browsers on this computer).")
        if "appium_url" in values:
            values["appium_url"] = checked_address(
                values["appium_url"], "Appium server: an address like http://127.0.0.1:4723.")
        audit(db, "settings.change", "", ", ".join(f"{k}={v}" for k, v in short_addresses(values).items()))
        return db.save_settings(values)

    @app.get("/api/summary")
    def summary():
        pid = current_project(db)
        runs = db.list_runs(limit=8, project_id=pid)
        totals, recent = db.run_statistics(pid)
        recent_count = sum(recent.values())
        return {"plans": len(db.list_plans(pid)), "runs": sum(totals.values()), "project_id": pid,
                "pass_rate": round(100 * recent["PASSED"] / recent_count) if recent_count else None,
                "recent_count": recent_count, "last_run": runs[0] if runs else None, "recent": runs,
                "by_status": totals}

    @app.get("/api/analytics")
    def analytics_route(days: int = 30):
        from datetime import date, timedelta
        from testbuddy import analytics
        days = max(1, min(int(days), 365))
        since = (date.today() - timedelta(days=days + 90)).isoformat()    # older runs: flakiness since the last edit
        s = analytics.summarize(db.analytics_records(current_project(db), since), days=days)
        for row in s["tests"] + s["flaky"] + s["slowest"]:
            key = row["key"]
            row["plan_id"] = int(key.split()[1]) if key.startswith("plan ") else None
        return s

    # ---------------------------------------------------------------- plans

    def _plan_or_404(plan_id: int) -> dict:
        p = db.get_plan(plan_id)
        if not p or not can_see(p["project_id"]):
            raise HTTPException(404, "Plan not found")
        return p

    @app.get("/api/plans")
    def list_plans():
        return db.list_plans(current_project(db))

    @app.get("/api/examples")
    def examples(request: Request):
        out = []
        here = str(request.base_url).rstrip("/")
        tester = auth.RANK[me()["role"]] >= auth.RANK[auth.TESTER]      # only those who can add and run plans
        for f in sorted(EXAMPLES.glob("*.json")) if EXAMPLES.is_dir() else []:
            try:
                body = json.loads(f.read_text(encoding="utf-8"))
                url = (body.get("app") or {}).get("url", "")
                if body.get("platform") in ("web", "api") and "/demo-shop/" in url:     # the demo shop served by this app
                    body["app"]["url"] = here + "/demo-shop/" + url.split("/demo-shop/", 1)[1]
                if isinstance(body.get("data"), str):         # a data file next to the example: put its rows in
                    from testbuddy.testdata import load_rows
                    body["data"] = load_rows(body["data"], f.parent)
                item = {"file": f.name, "name": body.get("name", f.stem), "steps": len(body.get("steps", [])),
                        "plan": body}
                if tester:      # the variables this bundled example reads, and whether plans may read them: never a value
                    item["needs"] = [{"name": n, "status": variable_status(n)}
                                     for n in sorted(set(ENV_NAME.findall(json.dumps(body))))]
                out.append(item)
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
        plan_id = db.create_plan(body.plan, current_project(db))
        audit(db, "plan.create", f"plan {plan_id}", body.plan.get("name", ""))
        return db.get_plan(plan_id)

    @app.get("/api/plans/{plan_id}")
    def get_plan(plan_id: int):
        return _plan_or_404(plan_id)

    @app.put("/api/plans/{plan_id}")
    def update_plan(plan_id: int, body: PlanBody):
        _plan_or_404(plan_id)
        check_plan(body.plan)
        db.update_plan(plan_id, body.plan)
        audit(db, "plan.update", f"plan {plan_id}", body.plan.get("name", ""))
        return db.get_plan(plan_id)

    @app.delete("/api/plans/{plan_id}", status_code=204)
    def delete_plan(plan_id: int):
        p = _plan_or_404(plan_id)
        db.delete_plan(plan_id)
        audit(db, "plan.delete", f"plan {plan_id}", p["name"])

    @app.post("/api/plans/{plan_id}/run", status_code=202)
    def run_plan_route(plan_id: int):
        p = _plan_or_404(plan_id)
        check_plan(p["plan"])
        bodies = expand_plan(p["plan"])
        try:
            run_ids = [manager.start(bodies[0], plan_id, p["project_id"], me()["username"])]
        except RunBusy as e:
            raise HTTPException(409, str(e)) from None
        for b in bodies[1:]:                                  # more data rows: they wait their turn
            run_ids.append(manager.start(b, plan_id, p["project_id"], me()["username"], queue=True))
        for run_id, b in zip(run_ids, bodies):
            audit(db, "run.start", f"run {run_id}", b["name"])
        return {"run_id": run_ids[0], "run_ids": run_ids}

    @app.get("/api/export-formats")
    def export_formats(platform: str = "web"):
        from testbuddy.export import formats_for
        return formats_for(platform)

    @app.get("/api/cucumber-styles")
    def cucumber_styles():
        from testbuddy.cucumber import BUILT_IN
        return [{"id": k, "label": v["label"], "actor": v.get("actor", "")} for k, v in BUILT_IN.items()]

    @app.get("/api/plans/{plan_id}/export")
    def export_route(plan_id: int, to: str, style: str = "plain", actor: str = ""):
        """The plan as code, downloaded as a file (nothing is run). Cucumber: a zip, in a built-in step style (a
        team's own style file is used from the command line: the server never reads a path given here)."""
        from testbuddy.cucumber import BUILT_IN
        from testbuddy.export import ExportError, export_plan
        p = _plan_or_404(plan_id)
        if style not in BUILT_IN:
            raise HTTPException(422, {"errors": [f"Unknown step style '{style}'. Use {' or '.join(BUILT_IN)}."]})
        if len(actor) > 40:
            raise HTTPException(422, {"errors": ["The actor is at most 40 characters."]})
        try:
            name, code = export_plan(p["plan"], to, style=style, actor=actor.strip())
        except (ExportError, PlanError) as e:
            raise HTTPException(422, {"errors": [str(e)]}) from None
        audit(db, "plan.export", f"plan {plan_id}", to + (f" ({style} style)" if isinstance(code, bytes) else ""))
        if isinstance(code, bytes):
            return Response(code, media_type="application/zip",
                            headers={"Content-Disposition": f'attachment; filename="{name}"'})
        return PlainTextResponse(code, media_type="text/plain; charset=utf-8",
                                 headers={"Content-Disposition": f'attachment; filename="{name}"'})

    @app.post("/api/plans/run-many", status_code=202)
    def run_many(body: RunMany):
        """Start several plans: website and API plans run side by side (up to the setting), app plans one after
        another on the device. Nothing is refused for being busy: runs wait in the queue."""
        plans = []
        for pid in dict.fromkeys(body.plan_ids):
            p = _plan_or_404(pid)
            check_plan(p["plan"])
            plans.append((p, expand_plan(p["plan"])))
        started = []
        for p, bodies in plans:
            for b in bodies:
                run_id = manager.start(b, p["id"], p["project_id"], me()["username"], queue=True)
                audit(db, "run.start", f"run {run_id}", b["name"])
                started.append({"plan_id": p["id"], "run_id": run_id})
        return {"runs": started, "parallel_runs": manager.limit()}

    # ---------------------------------------------------------------- runs

    def _run_or_404(run_id: int) -> dict:
        r = db.get_run(run_id)
        if not r or not can_see(r.get("project_id")):
            raise HTTPException(404, "Run not found")
        return r

    @app.get("/api/runs")
    def list_runs(plan_id: int | None = None, limit: int = 100):
        pid = _plan_or_404(plan_id)["project_id"] if plan_id is not None else current_project(db)
        return db.list_runs(limit=max(1, min(limit, 500)), plan_id=plan_id, project_id=pid)

    def _may_stop(run: dict) -> bool:
        return me()["role"] == "admin" or (me()["role"] == auth.TESTER and run.get("started_by") == me()["username"])

    @app.get("/api/runs/{run_id}")
    def get_run(run_id: int):
        r = _run_or_404(run_id)
        r["stopping"] = manager.stopping(run_id)
        r["can_stop"] = manager.active(run_id) and not r["stopping"] and _may_stop(r)
        f = Path(r.get("folder") or "") / "integrations.json"
        try:
            r["integrations"] = json.loads(f.read_text(encoding="utf-8")) if r.get("folder") and f.is_file() else {}
        except ValueError:
            r["integrations"] = {}
        return r

    @app.post("/api/runs/{run_id}/stop")
    def stop_run(run_id: int):
        """Ask this run to stop; it ends itself (see runner.StopSignal). Asking again is fine."""
        r = _run_or_404(run_id)
        if not _may_stop(r):
            raise HTTPException(403, "Only the person who started this run, or an admin, can stop it.")
        asked = manager.stop(run_id, me()["username"])
        if asked is None:
            raise HTTPException(409, "This run is already finishing or finished.")
        if asked:
            audit(db, "run.stop", f"run {run_id}", r["plan_name"])
        return {"stopping": True}

    @app.post("/api/runs/{run_id}/approval")
    def approval(run_id: int, body: Approval):
        r = _run_or_404(run_id)
        if not manager.answer(run_id, body.approve):
            raise HTTPException(409, "This run is not waiting for an approval.")
        step = (r.get("approval") or {}).get("summary", "")
        audit(db, "run.approve" if body.approve else "run.block", f"run {run_id}", step)
        return {"ok": True}

    @app.get("/api/runs/{run_id}/files/{file_path:path}")
    def run_file(run_id: int, file_path: str):
        r = _run_or_404(run_id)
        if not r.get("folder"):
            raise HTTPException(404, "Run not found")
        folder = Path(r["folder"]).resolve()
        target = (folder / file_path).resolve()
        if runs_dir not in folder.parents or folder not in target.parents or not target.is_file():
            raise HTTPException(404, "File not found")          # also blocks ../ tricks outside the run folder
        return FileResponse(target)

    # ---------------------------------------------------------------- bug detective, healing, visual

    # ---------------------------------------------------------------- Jira and Slack (only when a person clicks)

    def _finished_run(run_id: int):
        r = _run_or_404(run_id)
        if not r.get("folder") or not (Path(r["folder"]) / "results.json").is_file():
            raise HTTPException(409, {"errors": ["This run has not finished yet."]})
        return notify.load_run(r["folder"])

    @app.get("/api/integrations")
    def integrations_status():
        return notify.status()

    @app.post("/api/runs/{run_id}/jira")
    def run_to_jira(run_id: int):
        run = _finished_run(run_id)
        try:
            info = notify.create_jira_issue(run)
        except notify.NotifyError as e:
            raise HTTPException(422, {"errors": [str(e)]}) from None
        notify.save_record(run, "jira", info)
        audit(db, "share.jira", f"run {run_id}", info.get("key", ""))
        return info

    @app.post("/api/runs/{run_id}/slack")
    def run_to_slack(run_id: int):
        run = _finished_run(run_id)
        try:
            notify.send_slack(notify.slack_text([run]))
        except notify.NotifyError as e:
            raise HTTPException(422, {"errors": [str(e)]}) from None
        record = {"sent": now_text()}
        notify.save_record(run, "slack", record)
        audit(db, "share.slack", f"run {run_id}")
        return record

    @app.post("/api/runs/{run_id}/teams")
    def run_to_teams(run_id: int):
        run = _finished_run(run_id)
        try:
            notify.send_teams(notify.teams_card([run]))
        except notify.NotifyError as e:
            raise HTTPException(422, {"errors": [str(e)]}) from None
        record = {"sent": now_text()}
        notify.save_record(run, "teams", record)
        audit(db, "share.teams", f"run {run_id}")
        return record

    @app.post("/api/integrations/teams/test")
    def teams_test():
        try:
            notify.send_teams(notify.teams_card([], text="👋 Test Buddy is connected. Results you choose to share "
                                                         "will appear here."))
        except notify.NotifyError as e:
            raise HTTPException(422, {"errors": [str(e)]}) from None
        return {"ok": True}

    @app.post("/api/integrations/slack/test")
    def slack_test():
        try:
            notify.send_slack(":wave: Test Buddy is connected. Results you choose to share will appear here.")
        except notify.NotifyError as e:
            raise HTTPException(422, {"errors": [str(e)]}) from None
        return {"ok": True}

    @app.get("/api/runs/{run_id}/bug-report")
    def bug_report_route(run_id: int):
        r = _run_or_404(run_id)
        f = Path(r["folder"] or "") / "bug-report.md"
        if not r.get("folder") or not f.is_file():
            raise HTTPException(404, "This run has no bug report (only failed runs do).")
        return PlainTextResponse(f.read_text(encoding="utf-8"), media_type="text/markdown; charset=utf-8",
                                 headers={"Content-Disposition": f'attachment; filename="bug-report-run-{run_id}.md"'})

    @app.post("/api/runs/{run_id}/fix")
    def apply_fix(run_id: int, body: Fix):
        """A person chose a suggested fix: change that step of the run's plan."""
        r = _run_or_404(run_id)
        p = db.get_plan(r["plan_id"]) if r.get("plan_id") else None
        if not p or not can_see(p["project_id"]):
            raise HTTPException(404, "The plan of this run no longer exists.")
        steps = p["plan"].get("steps", [])
        if not 1 <= body.step <= len(steps):
            raise HTTPException(422, {"errors": [f"The plan has no step {body.step}."]})
        ran = next((s for s in r["steps"] if s["number"] == body.step), None)
        now = steps[body.step - 1]
        if len(steps) != len(r["steps"]) or not ran or ran["action"] != now.get("action")                 or ran["target"] != now.get("target", ""):
            raise HTTPException(409, "The plan was edited after this run. Open the plan and change the step there.")
        new = json.loads(json.dumps(p["plan"]))
        if body.target is not None:
            new["steps"][body.step - 1]["target"] = body.target
        if body.value is not None:
            new["steps"][body.step - 1]["value"] = body.value
        check_plan(new)
        db.update_plan(p["id"], new)
        audit(db, "plan.fix", f"plan {p['id']}", f"step {body.step} from run {run_id}")
        return db.get_plan(p["id"])

    @app.put("/api/plans/{plan_id}/baseline")
    def set_baseline(plan_id: int, body: Baseline):
        _plan_or_404(plan_id)
        if body.run_id is not None:
            r = _run_or_404(body.run_id)
            if r.get("plan_id") != plan_id or r["status"] != "PASSED":
                raise HTTPException(422, {"errors": ["Only a passed run of this plan can be the baseline."]})
        db.set_baseline(plan_id, body.run_id)
        audit(db, "plan.baseline", f"plan {plan_id}", f"run {body.run_id}")
        return db.get_plan(plan_id)

    @app.get("/api/runs/{run_id}/visual")
    def visual(run_id: int):
        r = _run_or_404(run_id)
        p = db.get_plan(r["plan_id"]) if r.get("plan_id") else None
        base_id = p and p.get("baseline_run_id")
        if not base_id:
            return {"baseline_run_id": None, "steps": [], "note": "No baseline yet. Open a passed run that looks "
                    "right and press “Use as visual baseline”."}
        if base_id == run_id:
            return {"baseline_run_id": base_id, "steps": [], "note": "This run is the baseline."}
        base = db.get_run(base_id)
        if not base or not base.get("folder") or not r.get("folder"):
            return {"baseline_run_id": base_id, "steps": [], "note": "The baseline run's files are missing."}
        from testbuddy.visual import METHOD_VERSION, ImageError, compare
        cache = Path(r["folder"]) / "visual" / f"against-{base_id}-v{METHOD_VERSION}.json"
        if cache.is_file():
            return json.loads(cache.read_text(encoding="utf-8"))
        (Path(r["folder"]) / "visual").mkdir(exist_ok=True)
        base_shots = {s["number"]: s.get("screenshot") for s in base["steps"]}
        out, refused = [], []
        for s in r["steps"]:
            mine, theirs = s.get("screenshot"), base_shots.get(s["number"])
            if not mine or not theirs:
                continue
            a, b = (Path(base["folder"]) / theirs).resolve(), (Path(r["folder"]) / mine).resolve()
            if Path(base["folder"]).resolve() not in a.parents or Path(r["folder"]).resolve() not in b.parents:
                refused.append(f"step {s['number']}: the screenshot is not in its run folder")
                continue
            if not (a.is_file() and b.is_file()):
                continue
            diff_rel = f"visual/{s['number']:02d}-diff.png"
            # no clock or navigation bars in a browser
            strips = {"ignore_top": 0, "ignore_bottom": 0} if p["plan"].get("platform") == "web" else {}
            try:
                res = compare(a, b, Path(r["folder"]) / diff_rel, **strips)
            except ImageError as e:
                refused.append(f"step {s['number']}: {e}")
                continue
            out.append({"number": s["number"], "summary": s.get("summary", ""), "changed": res["changed"],
                        "changed_percent": res["changed_percent"], "boxes": len(res["boxes"]),
                        "baseline": theirs, "current": mine, "diff": diff_rel})
        note = ""
        if p["updated"] > base["created"]:
            note = "The plan was edited after the baseline run, so steps may not line up exactly."
        if refused:                                                # never silently: these steps were not checked
            note = f"{note} Not compared: {'; '.join(refused)}.".strip()
        data = {"baseline_run_id": base_id, "steps": out, "note": note,
                "changed": sum(1 for s in out if s["changed"])}
        if r["status"] in ("PASSED", "FAILED", "BLOCKED", "ERROR", "STOPPED"):
            cache.write_text(json.dumps(data), encoding="utf-8")
        return data

    # ---------------------------------------------------------------- recorder

    def _rec(fn, *args, **kw):
        try:
            return fn(*args, **kw)
        except RecorderError as e:
            raise HTTPException(409 if "busy" in str(e) or "already open" in str(e) else 422,
                                {"errors": [str(e)]}) from None

    @app.get("/api/recorder")
    def recorder_state():
        return _shown("recorder", recorder.state(), recorder.active)

    @app.post("/api/recorder/start")
    def recorder_start(body: RecStart):
        _must_own("recorder", recorder.active)
        settings = {**db.settings(), "_project_id": current_project(db)}      # whose app folder
        s = _rec(recorder.start, body.package, body.app_path or "", settings, body.url or "", body.platform)
        _take("recorder")
        return s

    @app.get("/api/recorder/screen.png")
    def recorder_screen(v: int = 0):
        if not recorder.active or not recorder.png or \
                (_owner_other("recorder", recorder.active) and me()["role"] != "admin"):
            raise HTTPException(404, "No recording is open.")
        return Response(recorder.png, media_type="image/png", headers={"Cache-Control": "no-store"})

    @app.post("/api/recorder/action")
    def recorder_action(body: RecAction):
        _must_own("recorder", recorder.active)
        return _rec(recorder.act, body.kind, body.x, body.y, body.value or "", body.confirm)

    @app.put("/api/recorder/steps")
    def recorder_steps(body: RecSteps):
        _must_own("recorder", recorder.active)
        return _rec(recorder.set_steps, body.steps)

    @app.post("/api/recorder/undo")
    def recorder_undo():
        _must_own("recorder", recorder.active)
        return recorder.undo()

    @app.post("/api/recorder/save", status_code=201)
    def recorder_save(body: RecSave):
        _must_own("recorder", recorder.active)
        if not recorder.active:
            raise HTTPException(409, "No recording is open.")
        plan_body = recorder.plan(body.name, body.instruction or "", body.steps)
        if not plan_body["steps"]:
            raise HTTPException(422, {"errors": ["Record at least one step first."]})
        check_plan(plan_body)
        plan_id = db.create_plan(plan_body, current_project(db))
        audit(db, "plan.record", f"plan {plan_id}", plan_body.get("name", ""))
        recorder.stop()
        return db.get_plan(plan_id)

    @app.post("/api/recorder/stop")
    def recorder_stop():
        _must_own("recorder", recorder.active, stopping=True)
        recorder.stop()
        return {"ok": True}

    # ---------------------------------------------------------------- API recorder

    def _arec(fn, *args, **kw):
        try:
            return fn(*args, **kw)
        except ApiRecorderError as e:
            raise HTTPException(409 if "already open" in str(e) else 422, {"errors": [str(e)]}) from None

    @app.get("/api/api-recorder")
    def api_recorder_state():
        return _shown("api_recorder", api_recorder.state(), api_recorder.active)

    @app.post("/api/api-recorder/start")
    def api_recorder_start(body: ApiRecStart):
        _must_own("api_recorder", api_recorder.active)
        s = _arec(api_recorder.start, body.url, body.headers)
        _take("api_recorder")
        return s

    @app.post("/api/api-recorder/send")
    def api_recorder_send(body: ApiRecSend):
        _must_own("api_recorder", api_recorder.active)
        return _arec(api_recorder.send, body.method, body.path, body.body or "", body.headers, body.confirm,
                     body.description or "")

    @app.post("/api/api-recorder/check")
    def api_recorder_check(body: ApiRecCheck):
        _must_own("api_recorder", api_recorder.active)
        return _arec(api_recorder.check, body.kind, body.path or "", body.value)

    @app.post("/api/api-recorder/save-value")
    def api_recorder_save_value(body: ApiRecSave):
        _must_own("api_recorder", api_recorder.active)
        return _arec(api_recorder.save, body.path, body.name)

    @app.put("/api/api-recorder/steps")
    def api_recorder_steps(body: RecSteps):
        _must_own("api_recorder", api_recorder.active)
        return _arec(api_recorder.set_steps, body.steps)

    @app.post("/api/api-recorder/undo")
    def api_recorder_undo():
        _must_own("api_recorder", api_recorder.active)
        return api_recorder.undo()

    @app.post("/api/api-recorder/save", status_code=201)
    def api_recorder_save(body: RecSave):
        _must_own("api_recorder", api_recorder.active)
        if not api_recorder.active:
            raise HTTPException(409, "No API recording is open.")
        plan_body = api_recorder.plan(body.name, body.instruction or "", body.steps)
        if not plan_body["steps"]:
            raise HTTPException(422, {"errors": ["Record at least one step first."]})
        check_plan(plan_body)
        plan_id = db.create_plan(plan_body, current_project(db))
        audit(db, "plan.record", f"plan {plan_id}", plan_body.get("name", ""))
        api_recorder.stop()
        return db.get_plan(plan_id)

    @app.post("/api/api-recorder/stop")
    def api_recorder_stop():
        _must_own("api_recorder", api_recorder.active, stopping=True)
        api_recorder.stop()
        return {"ok": True}

    # ---------------------------------------------------------------- demo website

    from testbuddy.demo_site import SITE as DEMO_SITE

    from testbuddy.demo_site import handle_api

    @app.api_route("/demo-shop/api/{path:path}", methods=["GET", "POST", "PUT", "PATCH", "DELETE"])
    async def demo_api(path: str, request: Request):
        body = await request.body()
        import anyio
        status, answer = await anyio.to_thread.run_sync(handle_api, request.method, path, dict(request.headers),
                                                        body[:1_000_000])
        if answer is None:
            return Response(status_code=status)
        return JSONResponse(answer, status_code=status)        # api/fail and the cart bugs are deliberate

    @app.get("/demo-shop")
    def demo_root():
        return Response(status_code=307, headers={"Location": "/demo-shop/"})

    @app.get("/demo-shop/")
    def demo_index():
        return FileResponse(DEMO_SITE / "index.html", headers={"Cache-Control": "no-store"})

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
