"""Is the iPhone simulator ready for tests? Opens an app through Appium and closes it again.
CI runs this before the iPhone plans (.github/workflows/ios.yml), with the app the plans test: the first launch of a
newly installed app can be slower than the 30 seconds Apple's XCUITest allows, and here it may be tried again.
Without an app, it opens Apple's Settings app.

It may try three times, and shows every error. The plans themselves run once: a problem of the Mac shows here, so a plan
that fails afterwards is worth looking at.

From engine/:
    python tests/ios_ready.py <Appium's address> <the simulator's UDID> [<the app (.app folder) to install and open>]
"""
import json
import plistlib
import subprocess
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

SIMCTL = ["xcrun", "simctl"]
SETTINGS = "com.apple.Preferences"      # Settings: on every iPhone, opened when no app is given
IN_FRONT = 4                            # XCUITest's number for an app that is open and in front

TRIES = 3
PAUSE = 15                              # all times are in seconds
LOOKUP_LIMIT = 60                       # the Mac lists its simulators
INSTALL_LIMIT = 90                      # the Mac installs the app (17 s on GitHub's Intel Mac)
WDA_LIMIT = 240                         # Appium starts WebDriverAgent, its helper app, which is already built
SESSION_LIMIT = 420                     # Appium's answer. Longer than WDA_LIMIT, so that Appium gives up first
CALL_LIMIT = 60                         # any other answer of Appium
LAST_TRY_STARTS_BEFORE = 480            # so that this ends, and says why, before the step's own limit in ios.yml

wait = time.sleep


class NotReady(Exception):
    """Trying again may help."""


class Busy(NotReady):
    """Appium may still be working on a session: a second one on the same iPhone would get in its way."""


class WrongApp(Exception):
    """The app given cannot be used: trying again does not help."""


def app_id(app: str) -> str:
    """The app's own bundle id, from its Info.plist (simulator builds keep it in the .app folder itself)."""
    info = Path(app) / "Info.plist"
    try:
        with info.open("rb") as f:
            bundle = plistlib.load(f).get("CFBundleIdentifier")
    except FileNotFoundError:
        raise WrongApp(f"there is no app at {app} (no {info})") from None
    except (OSError, plistlib.InvalidFileException, ValueError, AttributeError) as e:
        raise WrongApp(f"cannot read {info}: {e}") from None
    if not isinstance(bundle, str) or not bundle:
        raise WrongApp(f"{info} names no app id (CFBundleIdentifier)")
    return bundle


def install(udid: str, app: str) -> None:
    """Installing an app that is already there replaces it, so every try may do it."""
    start = time.monotonic()
    try:
        answer = subprocess.run([*SIMCTL, "install", udid, app], capture_output=True, text=True, encoding="utf-8",
                                errors="replace", timeout=INSTALL_LIMIT)
    except subprocess.TimeoutExpired:
        raise NotReady(f"simctl did not install the app within {INSTALL_LIMIT} seconds") from None
    except OSError as e:
        raise NotReady(f"simctl (to install the app) cannot be started: {e}") from None
    if answer.returncode:
        raise NotReady(f"simctl could not install the app, exit code {answer.returncode}: "
                       f"{answer.stderr.strip() or answer.stdout.strip()}")
    print(f"The Mac installed the app ({time.monotonic() - start:.0f} s)", flush=True)


def look_up(udid: str) -> None:
    """Ask the Mac itself. Appium hides the reason when its own lookup fails, and says "Unknown device"."""
    start = time.monotonic()
    try:
        answer = subprocess.run([*SIMCTL, "list", "devices", "-j"], capture_output=True, text=True, encoding="utf-8",
                                errors="replace", timeout=LOOKUP_LIMIT)
    except subprocess.TimeoutExpired:
        raise NotReady(f"simctl (the Mac's list of simulators): no answer within {LOOKUP_LIMIT} seconds") from None
    except OSError as e:
        raise NotReady(f"simctl (the Mac's list of simulators) cannot be started: {e}") from None
    if answer.returncode:
        raise NotReady(f"simctl (the Mac's list of simulators) failed, exit code {answer.returncode}: "
                       f"{answer.stderr.strip() or answer.stdout.strip()}")
    try:
        runtimes = json.loads(answer.stdout)["devices"].values()
        states = {device["udid"]: device["state"] for devices in runtimes for device in devices}
    except (ValueError, KeyError, TypeError, AttributeError):
        raise NotReady(f"simctl (the Mac's list of simulators) gave an unexpected answer: {answer.stdout[:300]!r} "
                       f"{answer.stderr.strip()}") from None
    if udid not in states:
        raise NotReady(f"the Mac does not list the simulator {udid}, only: {', '.join(states) or 'none'}")
    if states[udid] != "Booted":
        raise NotReady(f"the simulator is {states[udid]}, not Booted")
    print(f"The Mac lists the simulator as Booted ({time.monotonic() - start:.0f} s)", flush=True)


def ask(server: str, method: str, path: str, body: dict | None = None, limit: float = 0):
    limit = limit or CALL_LIMIT
    request = urllib.request.Request(server.rstrip("/") + path, method=method,
                                     data=None if body is None else json.dumps(body).encode(),
                                     headers={"Content-Type": "application/json"})
    try:
        with urllib.request.build_opener(urllib.request.ProxyHandler({})).open(request, timeout=limit) as answer:
            return json.load(answer)["value"]
    except urllib.error.HTTPError as e:
        text = e.read().decode("utf-8", "replace")
        try:
            text = json.loads(text)["value"]["message"]
        except (ValueError, KeyError, TypeError):
            pass
        raise NotReady(f"Appium: {text}") from None
    except (OSError, ValueError, KeyError, TypeError) as e:
        if isinstance(getattr(e, "reason", e), ConnectionRefusedError):
            raise NotReady(f"cannot reach Appium at {server}: {e}") from None
        raise Busy(f"no usable answer from Appium to {method} {path} (waited up to {limit} seconds): {e!r}") from None


def open_app(server: str, udid: str, bundle: str, name: str) -> None:
    start = time.monotonic()
    session = ask(server, "POST", "/session", {"capabilities": {"alwaysMatch": {
        "platformName": "iOS", "appium:automationName": "XCUITest", "appium:udid": udid, "appium:bundleId": bundle,
        "appium:wdaLaunchTimeout": WDA_LIMIT * 1000, "appium:wdaConnectionTimeout": WDA_LIMIT * 1000,
        "appium:wdaStartupRetries": 1}}}, limit=SESSION_LIMIT)
    try:
        path = f"/session/{session['sessionId']}"
    except (KeyError, TypeError):
        raise Busy(f"Appium's answer to a new session has no session id: {session!r}") from None
    problem = None
    try:
        state = ask(server, "POST", f"{path}/execute/sync",
                    {"script": "mobile: queryAppState", "args": [{"bundleId": bundle}]})
        if state != IN_FRONT:
            problem = NotReady(f"the {name} is not open (its state is {state}, not {IN_FRONT})")
    except NotReady as e:
        problem = e
    try:
        ask(server, "DELETE", path)
    except NotReady as e:
        raise Busy(f"{problem}; and " * bool(problem) + f"the session cannot be closed: {e}") from None
    if problem:
        raise problem
    print(f"Appium opened the {name} and closed the session ({time.monotonic() - start:.0f} s)", flush=True)


def note(kind: str, text: str) -> None:
    """A message that GitHub also shows on the run's page (one line, so line breaks are written as %0A)."""
    print(f"::{kind} title=iPhone simulator::" + text.replace("%", "%25").replace("\r", "").replace("\n", "%0A"),
          flush=True)


def main(args: list[str]) -> int:
    if len(args) not in (2, 3) or not all(args):
        sys.exit(__doc__)
    server, udid, app = (*args, "")[:3]
    if app:
        try:
            bundle = app_id(app)
        except WrongApp as e:
            note("error", f"The simulator was not tried, so no plan was run: {e}")
            return 1
        name = f"app {bundle}"
    else:
        bundle, name = SETTINGS, "Settings app"
    start = time.monotonic()
    for number in range(1, TRIES + 1):
        print(f"Try {number} of {TRIES}", flush=True)
        try:
            look_up(udid)
            if app:
                install(udid, app)
            open_app(server, udid, bundle, name)
        except NotReady as e:
            problem, why_stop = str(e), ""
            note("warning", f"Try {number} of {TRIES}: {problem}")
            if isinstance(e, Busy):
                why_stop = "Not trying again: Appium may still be busy with this session."
            elif number == TRIES:
                why_stop = f"That was try {TRIES} of {TRIES}."
            elif time.monotonic() - start >= LAST_TRY_STARTS_BEFORE:
                why_stop = "There is no time for another try."
            if why_stop:
                note("error", f"The simulator is not ready, so no plan was run. {why_stop} Last problem: {problem}")
                return 1
            wait(PAUSE)
        else:
            print(f"READY after {number} of {TRIES} tries ({time.monotonic() - start:.0f} s)", flush=True)
            return 0
    return 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
