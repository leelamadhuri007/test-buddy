"""Runs a plan on a device: one step at a time, a screenshot after every step, and an honest result.

Rules:
- A step either does what it says and its check holds (PASSED), or the test FAILED at that step: the run stops
  there and the remaining steps are SKIPPED. Nothing is retried in a way that could hide an app failure.
- A risky step (see safety.py) runs only if the approve() callback says yes; otherwise it is BLOCKED and the run
  stops.
- Secrets (value "env:NAME") are typed but never written to results or reports.
- The device session is always closed, also after errors.
"""
from __future__ import annotations

import datetime as dt
import json
import os
import time
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Callable

from .drivers import DriverError, ElementNotFound
from .locators import parse_locator
from .plan import Plan, Step
from .safety import needs_approval

PASSED, FAILED, SKIPPED, BLOCKED, ERROR = "PASSED", "FAILED", "SKIPPED", "BLOCKED", "ERROR"


@dataclass
class StepResult:
    number: int
    action: str
    target: str
    value: str                      # secrets hidden
    summary: str
    status: str = SKIPPED
    expected: str = ""
    actual: str = ""
    message: str = ""
    seconds: float = 0.0
    screenshot: str = ""            # file name inside the run folder
    page_source: str = ""           # saved for failed steps


@dataclass
class RunResult:
    name: str
    instruction: str
    status: str
    started: str
    finished: str = ""
    seconds: float = 0.0
    device: dict = field(default_factory=dict)
    steps: list[StepResult] = field(default_factory=list)
    message: str = ""
    folder: str = ""

    def counts(self) -> dict:
        out = {s: 0 for s in (PASSED, FAILED, BLOCKED, SKIPPED)}
        for st in self.steps:
            out[st.status] = out.get(st.status, 0) + 1
        return out

    def to_json(self) -> str:
        return json.dumps(asdict(self), indent=2, ensure_ascii=False)


def _resolve(step: Step) -> str:
    if not step.secret:
        return step.value
    name = step.value[4:]
    val = os.environ.get(name)
    if not val:
        raise _StepFailed(f"the environment variable {name} is not set (it holds the value to type)")
    return val


class _StepFailed(Exception):
    pass


def _execute(step: Step, driver, timeout: float, res: StepResult) -> None:
    if step.action in ("tap", "type", "check", "check_not_shown"):
        loc = parse_locator(step.target)
    if step.action == "tap":
        driver.tap(loc, timeout)
    elif step.action == "type":
        driver.type(loc, _resolve(step), timeout)
    elif step.action == "check":
        if not step.value:
            res.expected = "shown"
            if not driver.is_shown(loc, timeout):
                res.actual = "not on the screen"
                raise _StepFailed(f"{loc} is not on the screen")
            res.actual = "shown"
        else:
            res.expected = step.value
            try:
                actual = driver.text_of(loc, timeout)
            except ElementNotFound:
                res.actual = "(element not on the screen)"
                raise _StepFailed(f"{loc} is not on the screen, expected it to show \"{step.value}\"") from None
            res.actual = actual
            if actual.strip() != step.value.strip():
                raise _StepFailed(f"{loc} shows \"{actual}\", expected \"{step.value}\"")
    elif step.action == "check_not_shown":
        res.expected = "not shown"
        if driver.is_shown(loc, min(timeout, 3)):
            res.actual = "shown"
            raise _StepFailed(f"{loc} is on the screen, but it should not be")
        res.actual = "not shown"
    elif step.action == "scroll_to":
        driver.scroll_to(step.target, timeout)
    elif step.action == "back":
        driver.back()
    elif step.action == "hide_keyboard":
        driver.hide_keyboard()
    elif step.action == "wait":
        time.sleep(float(step.value))


def run_plan(plan: Plan, driver, out_root: str | Path = "runs", timeout: float = 10.0,
             approve: Callable[[Step, str], bool] = lambda step, reason: False,
             on_step: Callable[[StepResult], None] | None = None,
             on_event: Callable[[str, RunResult, int], None] | None = None) -> RunResult:
    """Run the plan and write results.json + screenshots into a new folder under out_root.

    on_step(step_result) is called after every finished step; on_event(kind, result, step_number) is called with
    kind "started" (device ready) and "step" (a step is about to run), for live progress displays."""

    def event(kind: str, number: int = 0) -> None:
        if on_event:
            try:
                on_event(kind, result, number)
            except Exception:                               # a display problem must never break a run
                pass
    start = time.monotonic()
    now = dt.datetime.now()
    safe_name = "".join(c if c.isalnum() else "-" for c in plan.name.lower()).strip("-")[:40] or "run"
    folder = Path(out_root) / f"{now:%Y%m%d-%H%M%S}-{safe_name}"
    (folder / "screens").mkdir(parents=True, exist_ok=True)
    result = RunResult(name=plan.name, instruction=plan.instruction, status=PASSED,
                       started=now.isoformat(timespec="seconds"), folder=str(folder))
    result.steps = [StepResult(number=i, action=s.action, target=s.target, value=s.shown_value(), summary=s.summary())
                    for i, s in enumerate(plan.steps, 1)]

    def snap(name: str) -> str:
        try:
            (folder / "screens" / name).write_bytes(driver.screenshot())
            return f"screens/{name}"
        except Exception:                                   # a missing screenshot must not hide the result
            return ""

    try:
        result.device = driver.start()
        snap("00-start.png")
        event("started")
        for step, res in zip(plan.steps, result.steps):
            t0 = time.monotonic()
            event("step", res.number)
            reason = needs_approval(step)
            if reason and not approve(step, reason):
                res.status, res.message = BLOCKED, f"needs approval: this step {reason}; it was not approved"
                result.status, result.message = BLOCKED, f"Stopped before step {res.number}: {res.message}."
                break
            try:
                _execute(step, driver, timeout, res)
                res.status = PASSED
                if reason:
                    res.message = f"approved by a person ({reason})"
            except (_StepFailed, ElementNotFound) as e:
                res.status, res.message = FAILED, str(e)
            res.seconds = round(time.monotonic() - t0, 2)
            res.screenshot = snap(f"{res.number:02d}.png")
            if res.status == FAILED:
                try:
                    (folder / "screens" / f"{res.number:02d}.xml").write_text(driver.page_source(), encoding="utf-8")
                    res.page_source = f"screens/{res.number:02d}.xml"
                except Exception:
                    pass
                result.status = FAILED
                result.message = f"Step {res.number} failed: {res.message}."
                if on_step:
                    on_step(res)
                break
            if on_step:
                on_step(res)
    except DriverError as e:
        result.status, result.message = ERROR, f"Device problem: {e}"
    finally:
        driver.stop()
        result.seconds = round(time.monotonic() - start, 1)
        result.finished = dt.datetime.now().isoformat(timespec="seconds")
        (folder / "results.json").write_text(result.to_json(), encoding="utf-8")
    if result.status == PASSED:
        result.message = f"All {len(plan.steps)} steps passed."
        (folder / "results.json").write_text(result.to_json(), encoding="utf-8")
    return result
