"""Runs test plans in the background and keeps the database up to date so the web page can show progress live.
Risky steps wait for a person to press Approve or Block in the page.

App (Android) plans use the one device: one at a time, and not during a recording. Website and API plans need no
device: several run at the same time, up to the "parallel_runs" setting; more wait in the queue (QUEUED).

Stopping a run only sets that run's own StopSignal: its worker thread notices, closes the browser or device it opened
itself, and gives back the device or place only if it holds one."""
from __future__ import annotations

import threading
from dataclasses import asdict
from pathlib import Path
from typing import Callable

from testbuddy.plan import Plan, Step, plan_from_dict
from testbuddy.redact import mask_known
from testbuddy.report import write_report
from testbuddy.runner import STOPPED, StopSignal, run_plan

from .appfiles import AppFileError
from .db import Database, DatabaseUnavailable, is_database_error, now

DATABASE_PROBLEM = "Test Buddy could not save this run's results: its database was not available."
APPROVAL_TIMEOUT = 600          # seconds: no answer in 10 minutes = not approved
MAX_PARALLEL = 8
SERVER = "the server shutting down"


def needs_device(plan: Plan) -> bool:
    return plan.platform not in ("web", "api")


class RunBusy(Exception):
    pass


class ShuttingDown(Exception):
    def __init__(self):
        super().__init__("Test Buddy is shutting down, so nothing new can start.")


def free_device(lock: threading.Lock, driver) -> None:
    """Give the device back: at once, or when a session that could not be closed has ended by itself."""
    wait = getattr(driver, "in_use_for", 0)
    if not wait:
        lock.release()
        return
    later = threading.Timer(wait, lock.release)
    later.daemon = True
    later.start()


class RunManager:
    def __init__(self, db: Database, runs_dir: str | Path, driver_factory: Callable[[Plan, dict], object]):
        self.db = db
        self.runs_dir = Path(runs_dir)
        self.driver_factory = driver_factory
        self._busy = threading.Lock()                    # the device (app runs and recordings)
        self._slots = threading.Condition()              # website and API runs
        self._running = 0
        self._approvals: dict[int, tuple[threading.Event, list]] = {}
        self._stops: dict[int, StopSignal] = {}          # every run not finished yet
        self.threads: list[threading.Thread] = []
        self.closing = False

    def busy(self) -> bool:
        return self._busy.locked()

    def running(self) -> int:
        """Website and API runs going on now."""
        return self._running

    def limit(self) -> int:
        try:
            return max(1, min(int(self.db.settings().get("parallel_runs") or 2), MAX_PARALLEL))
        except (TypeError, ValueError):
            return 2

    def start(self, plan_body: dict, plan_id: int | None, project_id: int | None = None, started_by: str = "",
              queue: bool = False) -> int:
        """Start a run in the background. An app run refuses when the device is busy (RunBusy), unless queue=True:
        then it waits for the device. Website and API runs wait for a free place when the limit is reached."""
        if self.closing:
            raise ShuttingDown()
        plan = plan_from_dict(plan_body)                    # raises PlanError for a bad plan
        device = needs_device(plan)
        steps = [{"number": i, "summary": s.summary(), "action": s.action, "target": s.target,
                  "value": s.shown_value(), "status": "SKIPPED"} for i, s in enumerate(plan.steps, 1)]
        held = device and not queue
        if held and not self._busy.acquire(blocking=False):
            raise RunBusy("The device is busy (a test run or a recording). Wait for it to finish.")
        run_id = None
        try:
            # The run and its data are saved atomically, before ownership of the device passes to the worker.
            run_id = self.db.create_run(plan_id, plan.name, steps, project_id, started_by,
                                        test_data=plan.extra.get("test_data"))
            self._stops[run_id] = StopSignal()
            if self.closing:                                 # close() may just have missed it
                self.stop(run_id, SERVER)
            t = threading.Thread(target=self._work, args=(run_id, plan, device, held), daemon=True,
                                 name=f"run-{run_id}")
            t.start()
        except Exception:
            if held:
                self._busy.release()
            if run_id is not None:
                self._stops.pop(run_id, None)
                # A worker could not be started. Best effort: mark the row terminal, preserving the original error.
                try:
                    self.db.update_run(run_id, status="ERROR", finished=now(),
                                       message="Test Buddy could not start the run.")
                except Exception:
                    pass
            raise
        self.threads.append(t)
        return run_id

    def answer(self, run_id: int, approve: bool) -> bool:
        waiting = self._approvals.get(run_id)
        if not waiting or self.stopping(run_id):
            return False
        waiting[1].append(approve)
        waiting[0].set()
        return True

    def active(self, run_id: int) -> bool:
        return run_id in self._stops

    def stopping(self, run_id: int) -> bool:
        """Asked to stop and not finished yet (closing the browser or device can take a while)."""
        stop = self._stops.get(run_id)
        return bool(stop and stop.requested())

    def stop(self, run_id: int, by: str = "") -> bool | None:
        """Ask this one run to stop: True, False when it was already asked to, None when it is too late."""
        stop = self._stops.get(run_id)
        asked = stop.request(by) if stop else None
        if asked:                                        # wake it if it waits for an answer or for a place
            waiting = self._approvals.get(run_id)
            if waiting:
                waiting[0].set()
            with self._slots:
                self._slots.notify_all()
        return asked

    def close(self) -> None:
        """The server is ending: no new runs, and every unfinished one is asked to stop."""
        self.closing = True
        for run_id in self.unfinished():
            self.stop(run_id, SERVER)

    def unfinished(self) -> list[int]:
        return list(self._stops)

    # ------------------------------------------------------------------ the background run

    def _work(self, run_id: int, plan: Plan, device: bool, held: bool) -> None:
        try:
            self._queued(run_id, plan, device, held, self._stops[run_id])
        finally:
            self._stops.pop(run_id, None)

    def _never_started(self, run_id: int, stop: StopSignal) -> None:
        """Stopped while waiting: it holds neither the device nor a place, so there is nothing to give back."""
        stop.end()
        self.db.update_run(run_id, status=STOPPED, message=f"{stop.text()} before it started.", finished=now())

    def _queued(self, run_id: int, plan: Plan, device: bool, held: bool, stop: StopSignal) -> None:
        """Wait for the device (app runs) or for a free place (website and API runs), then run."""
        if device:
            if not held:
                if not self._busy.acquire(blocking=False):
                    self.db.update_run(run_id, message="Waiting for the device (another app test or a recording "
                                                       "is using it)...")
                    while not self._busy.acquire(timeout=0.5):
                        if stop.requested():
                            return self._never_started(run_id, stop)
            self._run(run_id, plan, lambda driver: free_device(self._busy, driver), stop)
            return
        with self._slots:
            if self._running >= self.limit():
                self.db.update_run(run_id, message="Waiting for a free place: the most tests at the same time "
                                                   "are running (Devices & settings).")
            while self._running >= self.limit():
                if stop.requested():
                    return self._never_started(run_id, stop)
                self._slots.wait(5)                       # also notices a changed setting
            self._running += 1

        def free(driver):
            with self._slots:
                self._running -= 1
                self._slots.notify_all()
        self._run(run_id, plan, free, stop)

    def _run(self, run_id: int, plan: Plan, done: Callable[[object], None], stop: StopSignal) -> None:
        driver = None
        live = {}                                            # the engine's RunResult, once the device is ready
        try:
            settings = {**self.db.settings(),                # the run's project decides which app folder
                        "_project_id": (self.db.get_run(run_id) or {}).get("project_id")}
            opening = {"web": "Opening the browser...", "api": "Starting..."}.get(
                plan.platform, "Opening the app on the device (installing it can take a minute)...")
            self.db.update_run(run_id, status="STARTING", started=now(), message=opening)
            driver = self.driver_factory(plan, settings)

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
                    if stop.requested():             # asked just before this wait was known
                        event.set()
                    answered = event.wait(APPROVAL_TIMEOUT)
                finally:
                    self._approvals.pop(run_id, None)
                ok = bool(answered and answer and answer[0])
                self.db.update_run(run_id, status="RUNNING", approval=None, message="")
                return ok

            result = run_plan(plan, driver, out_root=self.runs_dir, timeout=float(settings.get("timeout") or 10),
                              approve=approve, on_step=on_step, on_event=on_event, stop=stop)
            write_report(result)
            self.db.update_run(run_id, status=result.status, message=result.message, finished=now(),
                               seconds=result.seconds, folder=result.folder, device=result.device,
                               steps=[asdict(s) for s in result.steps], current_step=None, approval=None,
                               diagnosis=result.diagnosis or None)
        except AppFileError as e:                            # a setup problem the person can fix
            self._problem(run_id, stop, str(e))
        except Exception as e:                               # never leave a run "running" forever
            # a database error's text may describe the server: everyone who sees the run reads this message
            message = (DATABASE_PROBLEM if is_database_error(e) else "Test Buddy problem: " +
                       mask_known(str(e), getattr(driver, "secret_values", None) or ()))
            try:
                self._problem(run_id, stop, message, live.get("result"))
            except DatabaseUnavailable:                      # still unreachable: the next start marks it ERROR
                pass
        finally:
            done(driver)

    def _problem(self, run_id: int, stop: StopSignal, message: str, result=None) -> None:
        """The run broke off: ERROR, or STOPPED when it had already been stopped and its session was closed."""
        status = "ERROR"
        if stop.end():
            message = f"{stop.text()}. {message}"
            if stop.unconfirmed:
                message += " The stop is not confirmed: the browser or device may still be open or working."
            else:
                status = STOPPED
            if result:                                       # its results were saved: they need a report to open
                try:
                    write_report(result)
                except Exception:
                    pass
        self.db.update_run(run_id, status=status, message=message, finished=now(), approval=None, current_step=None)
