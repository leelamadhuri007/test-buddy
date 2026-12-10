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

from .heal import suggest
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
    if "playwright is not installed" in m or "browser is not installed" in m:
        tips = ["In the Test Buddy folder run:  .venv\\Scripts\\python -m playwright install chromium"]
        title = "The test browser is not installed"
    elif "could not open the website" in m:
        tips = ["Check the website address in the plan, and that the website is running and reachable from "
                "this computer (open it in your own browser)."]
        title = "The website could not be opened"
    elif "cannot reach the appium" in m:
        tips = ["Open a terminal and run  appium  then run the test again."]
        title = "Appium is not running"
    elif "app file not found" in m:
        tips = ["Check the app file path in Devices & settings (or the plan's app file)."]
        title = "The app file was not found"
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
        return _out("APP_CRASH", f"The app crashed at step {n}",
                    f"Right after step {n} ({failed.summary}) the app stopped with a crash"
                    + (f": {exc}" if exc else ".") + " This is an app bug: send the crash log to the developers.",
                    [{"text": "Download the bug report below; it includes the crash log."}],
                    [shot, failed.crash_log], n, "certain")

    if "environment variable" in failed.message and "is not set" in failed.message:
        name = re.search(r"variable (\w+)", failed.message)
        var = name.group(1) if name else "it"
        return _out("ENVIRONMENT", f"The secret {var} is not set on this computer",
                    f"Step {n} types a value read from the environment variable {var}, which is not set. "
                    "This is not an app failure.",
                    [{"text": f"In the terminal that starts Test Buddy:  $env:{var} = \"...\"  then start it again."}],
                    [shot], n, "certain")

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
