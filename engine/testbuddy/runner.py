"""Runs a plan on a device: one step at a time, a screenshot after every step, and an honest result.

Rules:
- A step either does what it says and its check holds (PASSED), or the test FAILED at that step: the run stops
  there and the remaining steps are SKIPPED. Nothing is retried in a way that could hide an app failure.
- A risky step (see safety.py) runs only if the approve() callback says yes; otherwise it is BLOCKED and the run
  stops.
- Secrets (value "env:NAME") are typed but not written as text to results or reports (a screenshot shows what the
  screen shows). A plan may only read the names in TB_PLAN_VARIABLES (envfile.py): a plan that names another one is
  refused before the device, browser or API is used.
- The device session is always closed, also after errors.
- A person can stop a run (StopSignal): the action in progress finishes, nothing new starts, the session is closed
  as usual, and the run is STOPPED, never FAILED.
"""
from __future__ import annotations

import datetime as dt
import json
import threading
import time
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Callable

from .drivers import DriverError, ElementNotFound, StepFailed, StepStopped
from .envfile import PlanVariableError, check_plan_variable, plan_variable
from .locators import parse_locator
from .plan import Plan, Step
from .redact import mask_all, mask_known, mask_text
from .safety import needs_approval

PASSED, FAILED, SKIPPED, BLOCKED, ERROR = "PASSED", "FAILED", "SKIPPED", "BLOCKED", "ERROR"
STOPPED = "STOPPED"                 # a person stopped the run


class StopSignal:
    """One run's Stop button. Only the run itself acts on it, so stopping can never touch another run's session.
    The lock decides what came first, the stop or the end: one that comes too late changes nothing."""

    def __init__(self):
        self._lock = threading.Lock()
        self._asked = threading.Event()
        self._ended = False
        self.by = ""
        self.unconfirmed = False        # closing gave no answer: it may still be working, so never call it stopped

    def request(self, by: str = "") -> bool | None:
        """True: the run will stop. False: it was already asked to. None: too late, the result is decided."""
        with self._lock:
            if self._ended:
                return None
            if self._asked.is_set():
                return False
            self.by = by
            self._asked.set()
            return True

    def requested(self) -> bool:
        return self._asked.is_set()

    def wait(self, seconds: float) -> bool:
        """A pause that ends early when the run is stopped (then True)."""
        return self._asked.wait(seconds)

    def end(self) -> bool:
        """The run is over: no stop is accepted from here on. True when it was stopped."""
        with self._lock:
            self._ended = True
            return self._asked.is_set()

    def text(self) -> str:
        return f"Stopped by {self.by or 'a person'}"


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
    crash_log: str = ""             # saved when the app crashed
    page_errors: list = field(default_factory=list)   # websites: JavaScript errors and server errors during the step
    response: str = ""              # APIs: the request and answer (secrets masked), file inside the run folder
    foreground: str = ""            # app in front when the step failed
    details: dict = field(default_factory=dict)       # accessibility problems, speed measurements, load test numbers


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
    app_package: str = ""
    platform: str = ""              # the plan's: android, ios, web or api (known even when the device never starts)
    diagnosis: dict = field(default_factory=dict)   # filled for failed / error runs (see diagnose.py)
    test_data: dict = field(default_factory=dict)   # the data row and made-up values used (see testdata.py)

    def counts(self) -> dict:
        out = {s: 0 for s in (PASSED, FAILED, BLOCKED, SKIPPED)}
        for st in self.steps:
            out[st.status] = out.get(st.status, 0) + 1
        return out

    def to_json(self) -> str:
        return json.dumps(asdict(self), indent=2, ensure_ascii=False)


APP_STOPPED = "APP STOPPED:"         # iPhone driver: the app is no longer running (iOS keeps the crash report)


def _resolve(step: Step) -> str:
    if not step.secret:
        return step.value
    name = step.value[4:]
    try:
        val = plan_variable(name)
    except PlanVariableError as e:
        raise _StepFailed(str(e)) from None
    if not val:
        raise _StepFailed(f"the environment variable {name} is not set (it holds the value to type)")
    return val


_StepFailed = StepFailed


def refused_variable(plan: Plan, step: Step) -> str:
    """Why this step may not run: it names an environment variable plans may not read. "" = fine."""
    names = [step.value[4:]] if step.action == "type" and step.secret else []
    if plan.platform == "api":
        from .drivers.api import env_names
        texts = [step.target, step.value, *step.headers.values()]
        if step.action in ("request", "load_test"):
            texts += plan.headers.values()
        names += [n for t in texts for n in env_names(t)]
    try:
        for name in names:
            check_plan_variable(name)
    except PlanVariableError as e:
        return str(e)
    return ""


def _status_matches(expected: str, actual: int) -> bool:
    expected = expected.strip().lower()
    return str(actual) == expected or (expected.endswith("xx") and str(actual)[0] == expected[0])


def shown_value(step: Step) -> str:
    """The step's value as results and reports may show it: secrets hidden, request bodies with secret fields
    masked."""
    if step.action == "request" and step.value:
        try:
            from .drivers.api import mask_json
            return json.dumps(mask_json(json.loads(step.value)), ensure_ascii=False)
        except ValueError:
            return step.value
    return step.shown_value()


def shown_target(step: Step, text: str) -> str:
    """A request's address with secret query values masked (other targets are locators, shown as written)."""
    return mask_text(text) if step.action == "request" else text


def _secrets(driver) -> set:
    """The secrets this run read from the environment."""
    return {k for k in getattr(driver, "secret_values", None) or () if k}


def _mask_step(s: StepResult, known) -> None:
    for name in ("target", "value", "summary", "expected", "actual", "message"):
        setattr(s, name, mask_known(getattr(s, name) or "", known))
    s.page_errors = mask_all(s.page_errors or [], known)
    s.details = mask_all(s.details or {}, known)


def _mask_result(result: "RunResult", known) -> None:
    """Last pass before anything is saved: secrets the run read from the environment never reach results."""
    if not known:
        return
    result.message = mask_known(result.message, known)
    for s in result.steps:
        _mask_step(s, known)
    result.diagnosis = mask_all(result.diagnosis, known)


def _execute(step: Step, driver, timeout: float, res: StepResult, stop: StopSignal | None = None) -> None:
    stop = stop or StopSignal()
    if step.action in ("check_accessibility", "check_speed", "load_test"):
        from .quality import run_step

        def fail(message: str):
            raise _StepFailed(message)
        run_step(step, driver, res, fail, stop.requested)
        return
    if step.action in ("tap", "type", "check", "check_not_shown", "save"):
        loc = parse_locator(step.target)
    api = loc.kind in ("json", "header") if step.action in ("check", "check_not_shown", "save") else False
    if step.action == "request":
        driver.request(step.method, step.path, step.value, step.headers)
        return
    if step.action == "check_status":
        res.expected, actual = step.value, driver.status()
        res.actual = str(actual)
        if not _status_matches(step.value, actual):
            raise _StepFailed(f"the answer status is {actual}, expected {step.value}")
        return
    if step.action == "check_time":
        ms = driver.elapsed_ms()
        res.expected, res.actual = f"at most {step.value} ms", f"{ms} ms"
        if ms > int(step.value):
            raise _StepFailed(f"the answer took {ms} ms, more than {step.value} ms")
        return
    if step.action == "save":
        driver.save(loc, step.value)
        res.message = f"saved as {{{{{step.value}}}}}"
        return
    if step.action == "tap":
        driver.tap(loc, timeout)
    elif step.action == "type":
        text = _resolve(step)
        if step.secret:                                     # before typing: also hidden when typing fails
            driver.secret_values = _secrets(driver) | {text}
        driver.type(loc, text, timeout)
    elif step.action == "check":
        if not step.value:
            res.expected = "in the answer" if api else "shown"
            if not driver.is_shown(loc, timeout):
                res.actual = "not in the answer" if api else "not on the screen"
                raise _StepFailed(f"the answer has no {loc.value}" if api else f"{loc} is not on the screen")
            res.actual = res.expected
        else:
            expected = driver.fill(step.value) if api else step.value
            res.expected = driver.mask(expected) if api else expected
            try:
                actual = driver.text_of(loc, timeout)
            except ElementNotFound as e:
                res.actual = "(not in the answer)" if api else "(element not on the screen)"
                if api:
                    raise _StepFailed(f"{e}, expected \"{res.expected}\"") from None
                raise _StepFailed(f"{loc} is not on the screen, expected it to show \"{step.value}\"") from None
            res.actual = driver.mask(actual) if api else actual
            if actual.strip() != expected.strip():
                if api:
                    raise _StepFailed(f"{loc} is \"{res.actual}\", expected \"{res.expected}\"")
                raise _StepFailed(f"{loc} shows \"{actual}\", expected \"{step.value}\"")
    elif step.action == "check_not_shown":
        res.expected = "not in the answer" if api else "not shown"
        if driver.is_shown(loc, min(timeout, 3)):
            res.actual = "in the answer" if api else "shown"
            raise _StepFailed(f"the answer has {loc.value}, but it should not" if api
                              else f"{loc} is on the screen, but it should not be")
        res.actual = res.expected
    elif step.action == "scroll_to":
        driver.scroll_to(step.target, timeout)
    elif step.action == "back":
        driver.back()
    elif step.action == "hide_keyboard":
        driver.hide_keyboard()
    elif step.action == "wait":
        if stop.wait(float(step.value)):
            raise StepStopped("Stopped during this pause.")
    elif step.action == "open":
        driver.open(step.value)
    elif step.action == "press":
        driver.press(step.value)
    elif step.action == "swipe":
        driver.swipe(step.value, parse_locator(step.target) if step.target else None, timeout)
    elif step.action == "long_press":
        driver.long_press(parse_locator(step.target), float(step.value or 1), timeout)
    elif step.action == "double_tap":
        driver.double_tap(parse_locator(step.target), timeout)
    elif step.action == "drag":
        driver.drag(parse_locator(step.target), parse_locator(step.value), timeout)
    elif step.action == "pinch":
        driver.pinch(step.value, parse_locator(step.target) if step.target else None, timeout)


SETTLE_AFTER = ("tap", "type", "back", "hide_keyboard", "scroll_to", "open", "press", "swipe", "long_press",
                "double_tap", "drag", "pinch")


def _optional(driver, name: str, *args, default=None):
    """Call a driver extra (settle, foreground_app, crash_log) if the driver has it."""
    fn = getattr(driver, name, None)
    if not fn:
        return default
    try:
        return fn(*args)
    except Exception:
        return default


def run_plan(plan: Plan, driver, out_root: str | Path = "runs", timeout: float = 10.0,
             approve: Callable[[Step, str], bool] = lambda step, reason: False,
             on_step: Callable[[StepResult], None] | None = None,
             on_event: Callable[[str, RunResult, int], None] | None = None,
             stop: StopSignal | None = None) -> RunResult:
    """Run the plan and write results.json + screenshots into a new folder under out_root.

    on_step(step_result) is called after every finished step; on_event(kind, result, step_number) is called with
    kind "started" (device ready) and "step" (a step is about to run), for live progress displays. stop: lets
    another thread end the run early."""
    stop = stop or StopSignal()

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
    Path(out_root).mkdir(parents=True, exist_ok=True)
    for extra in range(2, 1000):                      # tests running at the same time never share a folder
        try:
            folder.mkdir()
            break
        except FileExistsError:
            folder = Path(out_root) / f"{now:%Y%m%d-%H%M%S}-{safe_name}-{extra}"
    (folder / "screens").mkdir(parents=True, exist_ok=True)
    result = RunResult(name=plan.name, instruction=plan.instruction, status=PASSED,
                       started=now.isoformat(timespec="seconds"), folder=str(folder), app_package=plan.app_package,
                       platform=plan.platform,
                       test_data=dict(plan.extra.get("test_data") or {}))
    result.steps = [StepResult(number=i, action=s.action, target=shown_target(s, s.target), value=shown_value(s),
                               summary=shown_target(s, s.summary()))
                    for i, s in enumerate(plan.steps, 1)]
    screen = getattr(driver, "has_screen", True)

    def snap(name: str) -> str:
        if not screen:
            return ""
        try:
            (folder / "screens" / name).write_bytes(driver.screenshot())
            return f"screens/{name}"
        except Exception:                                   # a missing screenshot must not hide the result
            return ""

    try:
        for step, res in zip(plan.steps, result.steps):     # nothing is opened or sent for a refused plan
            problem = refused_variable(plan, step)
            if problem:
                res.status, res.message = FAILED, problem
                result.status, result.message = FAILED, f"Step {res.number} failed: {problem}."
                if on_step:
                    on_step(res)
                return result                               # "finally" below saves it
        if stop.requested():
            return result                                   # nothing was opened
        result.device = driver.start()                      # not interruptible: see AndroidDriver.start
        snap("00-start.png")
        _optional(driver, "crash_log")                      # start the crash log from here
        event("started")
        for step, res in zip(plan.steps, result.steps):
            if stop.requested():
                break
            t0 = time.monotonic()
            event("step", res.number)
            reason = needs_approval(step)
            approved = not reason or approve(step, reason)
            if stop.requested():                            # also when it was approved at the same moment
                break
            if not approved:
                res.status, res.message = BLOCKED, f"needs approval: this step {reason}; it was not approved"
                result.status, result.message = BLOCKED, f"Stopped before step {res.number}: {res.message}."
                break
            try:
                _execute(step, driver, timeout, res, stop)
                res.status = PASSED
                if reason:
                    res.message = f"approved by a person ({reason})"
            except (_StepFailed, ElementNotFound) as e:
                res.status, res.message = FAILED, str(e)
            except StepStopped as e:                        # cut short: neither passed nor failed
                res.message = str(e)
            if step.action in SETTLE_AFTER:
                _optional(driver, "settle")
            res.page_errors = _optional(driver, "page_errors", default=[]) or []
            crash = _optional(driver, "crash_log", default=[]) or []
            if any("FATAL EXCEPTION" in line or line.startswith(APP_STOPPED) for line in crash):
                crash = mask_all(crash, _secrets(driver))
                (folder / "screens" / f"{res.number:02d}-crash.txt").write_text("\n".join(crash), encoding="utf-8")
                res.crash_log = f"screens/{res.number:02d}-crash.txt"
                res.status = FAILED
                cause = next((l for l in crash if "Exception" in l and "FATAL" not in l), crash[0])
                cause = cause.split("AndroidRuntime:", 1)[-1].replace(APP_STOPPED, "").strip()[:200]   # drop prefixes
                res.message = "The app crashed" + (f" ({res.message})" if res.message else "") + ": " + cause
            res.seconds = round(time.monotonic() - t0, 2)
            res.screenshot = snap(f"{res.number:02d}.png")
            if not screen and (step.action == "request" or res.status == FAILED):
                text = _optional(driver, "evidence", default="") or ""
                if text:
                    (folder / "screens" / f"{res.number:02d}.http.txt").write_text(text, encoding="utf-8")
                    res.response = f"screens/{res.number:02d}.http.txt"
            _mask_step(res, _secrets(driver))               # before on_step: live progress is saved and shown too
            if res.status == FAILED:
                res.foreground = _optional(driver, "foreground_app", default="") or ""
                try:
                    if screen:                              # APIs: the request and answer are already saved
                        (folder / "screens" / f"{res.number:02d}.xml").write_text(
                            mask_known(driver.page_source(), _secrets(driver)), encoding="utf-8")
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
        stopped = stop.end()                                # before the clean-up, which can take a while
        if stopped:
            done = sum(s.status in (PASSED, FAILED) for s in result.steps)
            result.status, result.message = STOPPED, (f"{stop.text()} after {done} of {len(result.steps)} steps. "
                                                      f"{result.message}").strip()
        if result.status in (FAILED, ERROR):
            try:
                from .diagnose import diagnose
                result.diagnosis = diagnose(result, plan)
            except Exception as e:                          # never lose the result because of the diagnosis
                result.diagnosis = {"category": "UNKNOWN", "title": "Could not analyse this failure",
                                    "explanation": str(e), "suggestions": [], "evidence": []}
        known = _secrets(driver)
        try:
            driver.stop()
            problem = getattr(driver, "stop_problem", "")
        except Exception as e:
            if not stopped:
                raise
            stop.unconfirmed, problem = True, ""
            result.status = ERROR
            result.message += (f" The stop is not confirmed: closing the browser or device failed ({e}), so it may still "
                               "be open or working.")
        warning = f" Warning: {problem}" if problem else ""   # whatever the result: never hide what may be left open
        result.message = (result.message + warning).strip()
        _mask_result(result, known)
        result.seconds = round(time.monotonic() - start, 1)
        result.finished = dt.datetime.now().isoformat(timespec="seconds")
        (folder / "results.json").write_text(result.to_json(), encoding="utf-8")
    if result.status == PASSED:
        result.message = f"All {len(plan.steps)} steps passed.{mask_known(warning, known)}"
        (folder / "results.json").write_text(result.to_json(), encoding="utf-8")
    return result
