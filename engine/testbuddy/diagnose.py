"""Bug detective: why did this run fail? Rules over the evidence (step result, screen source, crash log, device
answer). No AI. Each answer says how sure it is and what to do next.

Categories:
  APP_CRASH     the app crashed (crash log from the phone)
  APP_BUG       the app showed something wrong (wrong value, an error message, something that should be gone);
                websites: a JavaScript error or a server error (HTTP 5xx) during the steps
  TEST_PROBLEM  the test is out of date (an element was renamed) or has a mistake
  SLOW          the app was still loading when the step gave up
  ENVIRONMENT   device, Appium, app file or a missing secret: not the app's fault
  NEEDS_LOOK    the evidence does not point one way: a person should look at the screenshot
"""
from __future__ import annotations

import re
from pathlib import Path

from .envfile import server_owned
from .heal import suggest
from .hints import python, set_variable
from .screen import parse

LABELS = {"APP_CRASH": "App crash", "APP_BUG": "Likely app bug", "TEST_PROBLEM": "Test needs updating",
          "SLOW": "App too slow", "ENVIRONMENT": "Setup problem", "NEEDS_LOOK": "Needs a person to look",
          "UNKNOWN": "Unknown"}

ERROR_WORDS = re.compile(r"\b(error|failed|failure|went wrong|try again|invalid|incorrect|unable|not available|"
                         r"no internet|no connection|exception|denied|locked out|expired|declined)\b", re.I)


def _read(folder: str, rel: str) -> str:
    if not rel:
        return ""
    try:
        return (Path(folder) / rel).read_text(encoding="utf-8", errors="replace")
    except OSError:
        return ""


def _out(category, title, explanation, suggestions=(), evidence=(), step=None, sure="likely") -> dict:
    return {"category": category, "label": LABELS[category], "title": title, "explanation": explanation,
            "suggestions": list(suggestions), "evidence": [e for e in evidence if e], "step": step, "sure": sure}


def _environment(message: str) -> dict:
    m = message.lower()
    if "could not reach the api" in m:
        tips = ["Check the API address in the plan, and that the server is running and reachable from this "
                "computer (VPN, firewall)."]
        title = "The API could not be reached"
    elif "playwright is not installed" in m or "browser is not installed" in m:
        named = re.search(r"playwright install (chromium|firefox|webkit)\b", m)
        package = f"{python()} -m pip install playwright  then  " if "playwright is not installed" in m else ""
        tips = [f"In the Test Buddy folder run:  {package}{python()} -m playwright install "
                f"{named.group(1) if named else 'chromium'}"]
        title = "The test browser is not installed"
    elif "could not open the website" in m:
        tips = ["Check the website address in the plan, and that the website is running and reachable from "
                "this computer (open it in your own browser)."]
        title = "The website could not be opened"
    elif "cannot reach the appium" in m:
        tips = ["Open a terminal and run  appium  then run the test again. (Windows PowerShell on this computer:  "
                "appium.cmd --address 127.0.0.1 )"]
        title = "Appium is not running"
    elif "app file not found" in m:
        tips = ["Check the app file path in Devices & settings (or the plan's app file)."]
        title = "The app file was not found"
    elif "could not open the app" in m and "could not find" in m and "driver" in m and "uiautomator2" in m:
        tips = ["On the computer that runs Appium, run  appium driver install uiautomator2  (Windows PowerShell: "
                "appium.cmd instead of appium). Then restart Appium and run the test again."]
        title = "Appium's Android driver is not installed"
    elif "could not open the app" in m and ("android_home" in m or "android sdk root folder" in m):
        tips = ["On the computer that runs Appium, set ANDROID_HOME to the Android SDK folder (on Windows usually "
                "%LOCALAPPDATA%\\Android\\Sdk). Then open a new terminal, start Appium there and run the test again."]
        title = "Appium cannot find the Android SDK"
    elif "could not open the app" in m and "java_home" in m:
        tips = ["On the computer that runs Appium, install a Java JDK (17 works) and set JAVA_HOME to its folder. "
                "Then open a new terminal, start Appium there and run the test again."]
        title = "Appium cannot find Java"
    elif "could not open the app" in m and ("device" in m or "udid" in m or "emulator" in m):
        tips = ["Start the emulator or reconnect the phone, then check Devices & settings > Check again."]
        title = "The device is not available"
    elif "could not open the app" in m:
        tips = ["Check the app package name in the plan and that the app file installs on this device.",
                "Look at the Appium terminal window for the detailed error."]
        title = "The app could not be opened"
    else:
        tips = ["Check Devices & settings > Check again, then run the test again."]
        title = "Device or Appium problem"
    return _out("ENVIRONMENT", title, f"This is not an app failure. {message}", [{"text": t} for t in tips],
                sure="certain")


def diagnose(result, plan=None) -> dict:
    """result: runner.RunResult (FAILED or ERROR). Returns a dict (see _out)."""
    if result.status == "ERROR":
        return _environment(result.message)
    failed = next((s for s in result.steps if s.status == "FAILED"), None)
    if not failed:
        return _out("NEEDS_LOOK", "No failed step found", result.message)
    n = failed.number
    shot = failed.screenshot
    package = getattr(result, "app_package", "") or (plan.app_package if plan else "")

    if failed.crash_log:
        log = _read(result.folder, failed.crash_log)
        exc = next((l.split("AndroidRuntime:", 1)[-1].strip() for l in log.splitlines()
                    if "Exception" in l and "FATAL" not in l), "")
        if log.startswith("APP STOPPED:"):                   # iPhone: the report stays on the phone or the Mac
            exc = log.splitlines()[0].replace("APP STOPPED:", "").strip() + ". " + " ".join(log.splitlines()[1:])
        return _out("APP_CRASH", f"The app crashed at step {n}",
                    f"Right after step {n} ({failed.summary}) the app stopped with a crash"
                    + (f": {exc}" if exc else ".") + " This is an app bug: send the crash log to the developers.",
                    [{"text": "Download the bug report below; it includes the crash log."}],
                    [shot, failed.crash_log], n, "certain")

    if "environment variable" in failed.message and "may not be read by test plans" in failed.message:
        name = re.search(r"variable (\w+)", failed.message)
        var = name.group(1) if name else "it"
        if name and server_owned(var):      # decided by the name alone, as the rule is: says nothing about a value
            tips = [{"text": f"{var} is one of Test Buddy's own settings or secrets. Test plans can never read it, "
                             "even when it is listed in TB_PLAN_VARIABLES."},
                    {"text": "Put the test account's password in a separate variable with an ordinary name (for "
                             "example TB_WEB_PASSWORD), add that name to TB_PLAN_VARIABLES, restart Test Buddy, and "
                             "change the step to env: followed by that name."}]
        else:
            tips = [{"text": "If it is the password of a test account and you started Test Buddy yourself: stop it "
                             f"(Ctrl+C in its window, or stop its container), set {var} and add {var} to "
                             "TB_PLAN_VARIABLES (keep any names already listed, separated by commas), then start it "
                             "again. A running Test Buddy does not see variables set later."},
                    {"text": f"On a Test Buddy someone else runs: ask them to add {var} to TB_PLAN_VARIABLES and "
                             "restart it."}]
        return _out("ENVIRONMENT", f"Test plans may not read {var} here",
                    f"Step {n} uses the environment variable {var}. Test plans can only read the names listed in "
                    "TB_PLAN_VARIABLES, and never Test Buddy's own settings and secrets. Nothing was sent or opened. "
                    "This is not an app failure.",
                    tips, [shot], n, "certain")

    if "environment variable" in failed.message and "is not set" in failed.message:
        name = re.search(r"variable (\w+)", failed.message)
        var = name.group(1) if name else "it"
        return _out("ENVIRONMENT", f"The secret {var} is not set on this computer",
                    f"Step {n} uses a value read from the environment variable {var}, which is not set. "
                    "This is not an app failure.",
                    [{"text": f"In the terminal that starts Test Buddy:  {set_variable(var)}  then start it again."}],
                    [shot], n, "certain")

    if failed.action in ("check_accessibility", "check_speed", "load_test"):
        return _quality(failed, shot)

    is_api = (result.device or {}).get("platform") == "API" or (plan is not None and plan.platform == "api")
    if is_api:
        return _diagnose_api(result, failed, plan)

    upto = [s for s in result.steps if s.number <= n]
    page_errors = [(s, e) for s in upto for e in (getattr(s, "page_errors", None) or [])]
    if page_errors:
        first_step, first = page_errors[0]
        where = "during this step" if first_step.number == n else f"at step {first_step.number} ({first_step.summary})"
        more = f" ({len(page_errors) - 1} more in the report)" if len(page_errors) > 1 else ""
        return _out("APP_BUG", f"The website had an error {'at step ' + str(first_step.number)}",
                    f"The website reported an error {where}: {first}{more}. Then step {n} failed: {failed.message.rstrip('.')}. "
                    "This points to a bug in the website, not in the test.",
                    [{"text": "Download the bug report below; it includes the website errors for the developers."}],
                    [first_step.screenshot, shot], n)

    if failed.foreground and package and failed.foreground != package:
        return _out("NEEDS_LOOK", f"The app was no longer on screen at step {n}",
                    f"When step {n} failed, “{failed.foreground}” was in front instead of the app. The app may have "
                    "closed without a crash report, or a previous step opened another app.",
                    [{"text": "Look at the screenshots of the previous steps to see where the app went."}],
                    [shot], n)

    source = _read(result.folder, failed.page_source)
    elements = parse(source)
    visible = [e.text for e in elements if e.text.strip()][:12]
    error_texts = [t for t in visible if ERROR_WORDS.search(t)]
    missing = failed.message.startswith("element not found") or failed.actual in ("(element not on the screen)",
                                                                                  "not on the screen")
    loading = any("ProgressBar" in e.cls for e in elements)

    if missing:
        target = failed.target
        heals = suggest(target, source, package) if source else []
        strong = [h for h in heals if h["score"] >= 75]
        if error_texts:
            return _out("APP_BUG", f"The app showed an error at step {n}",
                        f"“{target}” was not on the screen, and the app shows: “{error_texts[0]}”.",
                        [{"text": "Check whether the previous steps used valid test data; if so, this is an app bug."}],
                        [shot, failed.page_source], n)
        if strong:
            return _out("TEST_PROBLEM", f"“{target}” was probably renamed",
                        f"Step {n} looked for {target}, which is not on the screen, but a very similar element is: "
                        f"{strong[0]['reason']}. If the app changed on purpose, update the step. If the name should "
                        "not have changed, it is an app bug.",
                        [{"text": f"Use {h['locator']} instead ({h['reason']})", "fix": {"step": n, "target": h["locator"]},
                          "score": h["score"]} for h in heals],
                        [shot, failed.page_source], n)
        if loading:
            return _out("SLOW", f"The app was still loading at step {n}",
                        f"{target} did not appear in time, and a loading indicator was still on the screen.",
                        [{"text": "Raise “Wait for elements” in Devices & settings and run again."},
                         {"text": "If it is always this slow, report it as a performance problem."}],
                        [shot, failed.page_source], n)
        on_screen = ", ".join(f"“{t}”" for t in visible[:6]) or "no readable text"
        return _out("NEEDS_LOOK", f"The expected screen did not appear at step {n}",
                    f"{target} is not on the screen. The screen shows {on_screen}. The app may be on a different "
                    "screen than the test expects (an earlier step went somewhere else), or the element was "
                    "removed.",
                    [{"text": f"Use {h['locator']} instead ({h['reason']})", "fix": {"step": n, "target": h["locator"]},
                      "score": h["score"]} for h in heals]
                    + [{"text": "Compare the screenshots of this and the previous step."}],
                    [shot, failed.page_source], n)

    if failed.expected == "not shown":
        return _out("APP_BUG", f"Something that should be gone is still shown (step {n})",
                    f"{failed.target} is still on the screen after “{result.steps[n - 2].summary if n > 1 else 'start'}”.",
                    [], [shot], n)

    if failed.expected and failed.actual:
        exp, act = failed.expected.strip(), failed.actual.strip()
        if exp.lower() == act.lower() or " ".join(exp.split()) == " ".join(act.split()):
            return _out("TEST_PROBLEM", f"Only capitals or spaces differ at step {n}",
                        f"Expected “{exp}”, the app shows “{act}”. The meaning is the same; the test is probably "
                        "too strict.",
                        [{"text": f"Change the expected text to “{act}”.", "fix": {"step": n, "value": act}}],
                        [shot], n)
        return _out("APP_BUG", f"Wrong value shown at step {n}",
                    f"“{failed.summary}”: expected “{exp}” but the app shows “{act}”. Unless the expectation is "
                    "wrong, this is an app bug.",
                    [{"text": "If the app is right and the test is wrong, change the expected value.",
                      "fix": {"step": n, "value": act}}],
                    [shot], n)

    return _out("NEEDS_LOOK", f"Step {n} failed", failed.message, [], [shot, failed.page_source], n)


# ---------------------------------------------------------------------------------------------------------- APIs

def _answer(evidence: str) -> tuple[int | None, str, object]:
    """(status, error text, parsed JSON body) of the answer in a step's evidence file (see drivers/api.py)."""
    import json
    m = re.search(r"--- answer: (\d{3}) in \d+ ms ---\n(.*)", evidence, re.S)
    if not m:
        return None, "", None
    status, rest = int(m.group(1)), m.group(2)
    body = rest.split("\n\n", 1)[1].strip() if "\n\n" in rest else ""
    try:
        parsed = json.loads(body) if body else None
    except ValueError:
        parsed = None
    error = ""
    if isinstance(parsed, dict):
        for key in ("error", "message", "detail", "title", "errors"):
            if parsed.get(key):
                error = parsed[key] if isinstance(parsed[key], str) else json.dumps(parsed[key])[:200]
                break
    elif body and not body.startswith("{"):
        error = body[:200]
    return status, error, parsed


def _last_request(result, n: int):
    return next((s for s in reversed(result.steps) if s.number <= n and s.action == "request"), None)


def _diagnose_api(result, failed, plan) -> dict:
    from .drivers.api import keys_of
    from .heal import similarity
    n, msg = failed.number, failed.message
    req = _last_request(result, n)
    evidence_file = failed.response or failed.page_source or (req.response if req else "")
    status, error, body = _answer(_read(result.folder, evidence_file))
    said = f" The server said: “{error}”." if error else ""
    what = f"“{req.target}” (step {req.number})" if req else "the request"
    ev = [evidence_file]

    if "no answer from" in msg or failed.action == "check_time":
        sure = "certain" if failed.action == "check_time" else "likely"
        return _out("SLOW", f"The API was too slow at step {n}",
                    f"{msg[0].upper() + msg[1:]}. The server is overloaded, or this request is slow." ,
                    [{"text": "Run it again to see whether it is always slow; if so, tell the developers which "
                              "request and how long it took."},
                     {"text": "If this speed is acceptable, raise the limit in the check (or the plan's timeout)."}],
                    ev, n, sure)
    if "has no value yet" in msg:
        return _out("TEST_PROBLEM", f"Step {n} uses a value that was never saved",
                    f"{msg[0].upper() + msg[1:]}. Add a save step after the request that returns it.", [], ev, n,
                    "certain")
    if status is not None and status >= 500:
        return _out("APP_BUG", f"The server failed at {what}",
                    f"The API answered HTTP {status} (a server error) to {what}.{said} A server error is a bug in "
                    "the server, not in the test.",
                    [{"text": "Download the bug report below; it includes the request and the answer."}], ev, n,
                    "likely")
    if status in (401, 403):
        login = req is not None and re.search(r"log ?in|sign ?in|auth|token|session", req.target, re.I)
        if login:
            return _out("ENVIRONMENT", f"The login was refused at step {req.number}",
                        f"The API answered {status} to the login request.{said} The test user's details are probably "
                        "wrong or the account is locked: this is a setup problem, not an app failure.",
                        [{"text": "Check the user name, and the password in the environment variable the plan reads "
                                  "({{env:...}})."}], ev, n, "likely")
        return _out("TEST_PROBLEM", f"Not allowed at {what}",
                    f"The API answered {status} ({'not logged in' if status == 401 else 'not allowed'}) to {what}.{said} "
                    "The request probably lacks a valid login token, or the token expired.",
                    [{"text": "Check that the request sends the token from the login step, e.g. the header "
                              "Authorization: Bearer {{token}}."},
                     {"text": "If this user should be allowed, it is an app bug."}], ev, n, "likely")
    if status == 404 and failed.action == "check_status":
        return _out("TEST_PROBLEM", f"Address not found at {what}",
                    f"The API answered 404 (not found) to {what}.{said} The path in the plan may be wrong or out of "
                    "date, or the item it asks for does not exist (any more).",
                    [{"text": "Check the path and any id in it against the API documentation."},
                     {"text": "If the item should exist, it is an app bug."}], ev, n, "likely")
    if status in (400, 405, 409, 415, 422) and failed.action == "check_status":
        return _out("TEST_PROBLEM", f"The server rejected {what}",
                    f"The API answered {status} to {what}.{said} The request (its body, fields or method) probably "
                    "does not match what the API expects.",
                    [{"text": "Compare the request body with the API documentation."}], ev, n, "likely")
    if failed.action == "check_status":
        return _out("APP_BUG", f"Unexpected status at step {n}",
                    f"Expected status {failed.expected}, but the API answered {failed.actual} to {what}.{said} "
                    "Unless the expectation is wrong, this is an app bug.",
                    [{"text": "If the API is right and the test is wrong, change the expected status.",
                      "fix": {"step": n, "value": failed.actual}}], ev, n, "likely")
    if "the answer has no" in msg and failed.target.startswith("json="):
        wanted = failed.target[5:]
        keys = keys_of(body) if body is not None else []
        scored = []
        from .heal import _words
        for k in keys:
            s = max(similarity(wanted, k), similarity(wanted.split(".")[-1], k.split(".")[-1]) * 0.95)
            a, b = set(_words(wanted.split(".")[-1]).split()), set(_words(k.split(".")[-1]).split())
            if a and b and (a < b or b < a) and wanted.rsplit(".", 1)[0:-1] == k.rsplit(".", 1)[0:-1]:
                s = max(s, 0.8)                     # product_name -> name, total -> total_price (same place)
            if s >= 0.6:
                scored.append((round(s * 100), k))
        scored.sort(key=lambda x: -x[0])
        fixes = [{"text": f"Use json={k} ({score}% similar)", "fix": {"step": n, "target": f"json={k}"},
                  "score": score} for score, k in scored[:3]]
        if fixes and scored[0][0] >= 75:
            return _out("TEST_PROBLEM", f"The field “{wanted}” was probably renamed",
                        f"The answer has no field {wanted}, but a very similar one: {scored[0][1]}. The API probably "
                        "renamed it. If the rename was not intended, it is an app bug.", fixes, ev, n, "likely")
        listed = ", ".join(keys[:12]) or "no fields (empty or not JSON)"
        return _out("NEEDS_LOOK", f"The field “{wanted}” is not in the answer",
                    f"The answer to {what} has no field {wanted}. It has: {listed}.", fixes, ev, n, "unsure")
    if failed.action == "check" and failed.expected and failed.actual and failed.actual != "(not in the answer)":
        if _norm(failed.expected) == _norm(failed.actual):
            return _out("TEST_PROBLEM", f"Only spaces or capitals differ at step {n}",
                        f"Expected “{failed.expected}”, the API answers “{failed.actual}”.",
                        [{"text": "Use the exact value.", "fix": {"step": n, "value": failed.actual}}], ev, n, "likely")
        return _out("APP_BUG", f"Wrong value in the answer at step {n}",
                    f"“{failed.summary}”: expected “{failed.expected}” but the API answers “{failed.actual}”. Unless "
                    "the expectation is wrong, this is an app bug.",
                    [{"text": "If the API is right and the test is wrong, change the expected value.",
                      "fix": {"step": n, "value": failed.actual}}], ev, n, "likely")
    return _out("NEEDS_LOOK", f"Step {n} failed", f"{msg}. Look at the request and answer of this step.", [], ev, n,
                "unsure")


def _norm(s: str) -> str:
    return " ".join(s.split()).lower()


def _quality(failed, shot) -> dict:
    """Accessibility, speed and load checks: the numbers are the evidence; no 'use this value' fix is offered,
    because accepting the result would hide the problem."""
    n, d, msg = failed.number, getattr(failed, "details", {}) or {}, failed.message
    if failed.action == "check_accessibility":
        if not d.get("issues"):
            return _out("ENVIRONMENT", f"The accessibility check could not run at step {n}", msg, [], [shot], n)
        rules = ", ".join(sorted({i["rule"] for i in d["issues"]})[:5])
        return _out("APP_BUG", f"Accessibility problems on the screen at step {n}",
                    f"{msg}. People who use a screen reader, a keyboard or large text may not be able to use "
                    "this part of the app. Each problem below says where it is and how to fix it.",
                    [{"text": "Send the list to the developers (the bug report includes it)."},
                     {"text": f"Only if a rule really does not apply to this app, add ignore:rule to the step "
                              f"(rules found: {rules})."}], [shot], n, "certain")
    if failed.action == "check_speed":
        if "did not report" in msg:
            return _out("ENVIRONMENT", f"The browser could not measure the speed at step {n}", msg, [], [shot], n)
        return _out("SLOW", f"The page was slower than the limit at step {n}",
                    f"{msg}. Measured by the browser on this computer: networks, computers and the server's load "
                    "change the numbers, so run it again before reporting it.",
                    [{"text": "Run the test again to see whether it is always slow."},
                     {"text": "If it is, send the numbers to the developers (the bug report includes them)."}],
                    [shot], n, "likely")
    if "does not look like a test server" in msg:
        return _out("ENVIRONMENT", f"Load test refused at step {n}", msg,
                    [{"text": "Point the plan at a test server, or add the host to TB_LOAD_TEST_HOSTS if you run it."}],
                    [], n, "certain")
    failed_requests = d.get("errors", 0)
    return _out("APP_BUG" if failed_requests else "SLOW",
                f"The API {'failed' if failed_requests else 'was too slow'} under load at step {n}",
                f"{msg}. {d.get('requests', 0)} requests were sent, {d.get('at_once', 0)} at a time.",
                [{"text": "Run it again with fewer requests at once to see where it starts to fail."},
                 {"text": "Send the numbers to the developers."}], [], n, "likely")
