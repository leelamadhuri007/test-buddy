"""Runs test plans in the background, one at a time (one device), and keeps the database up to date so the web
page can show progress live. Risky steps wait for a person to press Approve or Block in the page."""
from __future__ import annotations

import threading
from dataclasses import asdict
from pathlib import Path
from typing import Callable

from testbuddy.plan import Plan, Step, plan_from_dict
from testbuddy.report import write_report
from testbuddy.runner import run_plan

from .db import Database, now

APPROVAL_TIMEOUT = 600          # seconds: no answer in 10 minutes = not approved


class RunBusy(Exception):
    pass


class RunManager:
    def __init__(self, db: Database, runs_dir: str | Path, driver_factory: Callable[[Plan, dict], object]):
        self.db = db
        self.runs_dir = Path(runs_dir)
        self.driver_factory = driver_factory
        self._busy = threading.Lock()
        self._approvals: dict[int, tuple[threading.Event, list]] = {}
        self.threads: list[threading.Thread] = []

    def busy(self) -> bool:
        return self._busy.locked()

    def start(self, plan_body: dict, plan_id: int | None, project_id: int | None = None, started_by: str = "") -> int:
        plan = plan_from_dict(plan_body)                    # raises PlanError for a bad plan
        if not self._busy.acquire(blocking=False):
            raise RunBusy("The device is busy (a test run or a recording). Wait for it to finish.")
        steps = [{"number": i, "summary": s.summary(), "action": s.action, "target": s.target,
                  "value": s.shown_value(), "status": "SKIPPED"} for i, s in enumerate(plan.steps, 1)]
        run_id = self.db.create_run(plan_id, plan.name, steps, project_id, started_by)
        t = threading.Thread(target=self._run, args=(run_id, plan), daemon=True, name=f"run-{run_id}")
        self.threads.append(t)
        t.start()
        return run_id

    def answer(self, run_id: int, approve: bool) -> bool:
        waiting = self._approvals.get(run_id)
        if not waiting:
            return False
        waiting[1].append(approve)
        waiting[0].set()
        return True

    # ------------------------------------------------------------------ the background run

    def _run(self, run_id: int, plan: Plan) -> None:
        try:
            settings = self.db.settings()
            self.db.update_run(run_id, status="STARTING", started=now(),
                               message="Opening the app on the device (installing it can take a minute)...")
            driver = self.driver_factory(plan, settings)

            live = {}                                        # the engine's RunResult, once the device is ready

            def on_event(kind: str, result, number: int) -> None:
                live["result"] = result
                if kind == "started":
                    self.db.update_run(run_id, status="RUNNING", message="", device=result.device,
                                       folder=result.folder)
                elif kind == "step":
                    self.db.update_run(run_id, current_step=number)

            def on_step(res) -> None:                        # a step finished: save all steps so far
                if "result" in live:
                    self.db.update_run(run_id, steps=[asdict(s) for s in live["result"].steps])

            def approve(step: Step, reason: str) -> bool:
                event, answer = threading.Event(), []
                self._approvals[run_id] = (event, answer)
                self.db.update_run(run_id, status="WAITING_APPROVAL",
                                   approval={"summary": step.summary(), "reason": reason,
                                             "target": step.target},
                                   message=f"Waiting for your approval: this step {reason}.")
                try:
                    answered = event.wait(APPROVAL_TIMEOUT)
                finally:
                    self._approvals.pop(run_id, None)
                ok = bool(answered and answer and answer[0])
                self.db.update_run(run_id, status="RUNNING", approval=None, message="")
                return ok

            result = run_plan(plan, driver, out_root=self.runs_dir, timeout=float(settings.get("timeout") or 10),
                              approve=approve, on_step=on_step, on_event=on_event)
            write_report(result)
            self.db.update_run(run_id, status=result.status, message=result.message, finished=now(),
                               seconds=result.seconds, folder=result.folder, device=result.device,
                               steps=[asdict(s) for s in result.steps], current_step=None, approval=None,
                               diagnosis=result.diagnosis or None)
        except Exception as e:                               # never leave a run "running" forever
            self.db.update_run(run_id, status="ERROR", message=f"Test Buddy problem: {e}", finished=now(),
                               approval=None, current_step=None)
        finally:
            self._busy.release()
