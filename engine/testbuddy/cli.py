"""Command line:

    python -m testbuddy doctor                     check this computer: adb, emulator/phone, Appium, Java, API key
    python -m testbuddy check examples/demo-cart.json      check a plan without running it
    python -m testbuddy run examples/demo-cart.json [--appium http://127.0.0.1:4723] [--udid emulator-5554]
                                                    [--app path/to/app.apk] [--out runs] [--timeout 10] [--no-open]

Exit codes of run: 0 passed, 1 failed, 2 blocked or device error, 3 invalid plan.
"""
from __future__ import annotations

import argparse
import os
import sys
import webbrowser

from .doctor import checks, ready
from .drivers.android import AndroidDriver
from .plan import PlanError, Step, load_plan
from .report import write_report
from .runner import BLOCKED, ERROR, FAILED, PASSED, run_plan

MARK = {PASSED: "PASS", FAILED: "FAIL", BLOCKED: "BLOCK", "SKIPPED": "skip", ERROR: "ERROR"}


def ask_approval(step: Step, reason: str) -> bool:
    if not sys.stdin.isatty():
        print(f"  ! Step '{step.summary()}' {reason}. No one to approve it here, so it is blocked.")
        return False
    answer = input(f"  ? Step '{step.summary()}' {reason}. Run it? Type yes to approve: ").strip().lower()
    return answer == "yes"


def cmd_run(a) -> int:
    try:
        plan = load_plan(a.plan)
    except PlanError as e:
        print(e)
        return 3
    app_path = a.app or plan.app_path
    if app_path and not os.path.isfile(app_path):
        print(f"App file not found: {app_path}")
        return 3
    driver = AndroidDriver(server=a.appium, app_package=plan.app_package, app_path=app_path, udid=a.udid)
    print(f"Running '{plan.name}' ({len(plan.steps)} steps) ...")

    def show(res):
        line = f"  [{MARK.get(res.status, res.status):>5}] {res.number:>2}. {res.summary}"
        if res.status == FAILED:
            line += f"\n          {res.message}"
        print(line)
    result = run_plan(plan, driver, out_root=a.out, timeout=a.timeout, approve=ask_approval, on_step=show)
    report = write_report(result)
    print(f"\nResult: {result.status} - {result.message}")
    print(f"Report: {report.resolve()}")
    if not a.no_open:
        webbrowser.open(report.resolve().as_uri())
    return {PASSED: 0, FAILED: 1}.get(result.status, 2)


def cmd_check(a) -> int:
    try:
        plan = load_plan(a.plan)
    except PlanError as e:
        print(e)
        return 3
    print(f"OK: '{plan.name}', {len(plan.steps)} steps, app {plan.app_package or '(not set)'}")
    for i, s in enumerate(plan.steps, 1):
        print(f"  {i:>2}. {s.summary()}")
    return 0


def cmd_doctor(a) -> int:
    results = checks(a.appium)
    print("Test Buddy doctor")
    for c in results:
        mark = {True: "ok", False: "!!", None: "--"}[c["ok"]]
        print(f"  [{mark}] {c['name']}: {c['detail']}")
    good = ready(results)
    print("Ready to run tests." if good else "Fix the items marked !! first.")
    return 0 if good else 1


def main(argv=None) -> int:
    p = argparse.ArgumentParser(prog="testbuddy", description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = p.add_subparsers(dest="cmd", required=True)
    r = sub.add_parser("run", help="run a test plan on a device")
    r.add_argument("plan")
    r.add_argument("--appium", default="http://127.0.0.1:4723")
    r.add_argument("--udid", default="")
    r.add_argument("--app", default="", help="app file (.apk) to install; default: the plan's app.path")
    r.add_argument("--out", default="runs")
    r.add_argument("--timeout", type=float, default=10.0, help="seconds to wait for an element")
    r.add_argument("--no-open", action="store_true", help="do not open the report in the browser")
    c = sub.add_parser("check", help="check a plan without running it")
    c.add_argument("plan")
    d = sub.add_parser("doctor", help="check this computer is ready")
    d.add_argument("--appium", default="http://127.0.0.1:4723")
    a = p.parse_args(argv)
    return {"run": cmd_run, "check": cmd_check, "doctor": cmd_doctor}[a.cmd](a)
