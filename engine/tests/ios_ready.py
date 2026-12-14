"""Is the iPhone simulator ready for tests? Opens Apple's Settings app through Appium and closes it again.
CI runs this before the iPhone plans (.github/workflows/ios.yml).

It may try three times, and shows every error. The plans themselves run once: a problem of the Mac shows here, so a plan
that fails afterwards is worth looking at.

From engine/:
    python tests/ios_ready.py <Appium's address> <the simulator's UDID>
"""
import json
import subprocess
import sys
import time
import urllib.error
import urllib.request

SIMCTL = ["xcrun", "simctl"]
APP = "com.apple.Preferences"           # Settings: on every iPhone, and not the app the plans test
IN_FRONT = 4                            # XCUITest's number for an app that is open and in front

TRIES = 3
PAUSE = 15                              # all times are in seconds
LOOKUP_LIMIT = 60                       # the Mac lists its simulators
WDA_LIMIT = 240                         # Appium starts WebDriverAgent, its helper app, which is already built
SESSION_LIMIT = 420                     # Appium's answer. Longer than WDA_LIMIT, so that Appium gives up first
CALL_LIMIT = 60                         # any other answer of Appium
LAST_TRY_STARTS_BEFORE = 480            # so that this ends, and says why, before the step's own limit in ios.yml

wait = time.sleep


class NotReady(Exception):
    """Trying again may help."""


class Busy(NotReady):
    """Appium may still be working on a session: a second one on the same iPhone would get in its way."""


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


def open_settings(server: str, udid: str) -> None:
    start = time.monotonic()
    session = ask(server, "POST", "/session", {"capabilities": {"alwaysMatch": {
        "platformName": "iOS", "appium:automationName": "XCUITest", "appium:udid": udid, "appium:bundleId": APP,
        "appium:wdaLaunchTimeout": WDA_LIMIT * 1000, "appium:wdaConnectionTimeout": WDA_LIMIT * 1000,
        "appium:wdaStartupRetries": 1}}}, limit=SESSION_LIMIT)
    try:
        path = f"/session/{session['sessionId']}"
    except (KeyError, TypeError):
        raise Busy(f"Appium's answer to a new session has no session id: {session!r}") from None
    problem = None
    try:
        state = ask(server, "POST", f"{path}/execute/sync",
                    {"script": "mobile: queryAppState", "args": [{"bundleId": APP}]})
        if state != IN_FRONT:
            problem = NotReady(f"the Settings app is not open (its state is {state}, not {IN_FRONT})")
    except NotReady as e:
        problem = e
    try:
        ask(server, "DELETE", path)
    except NotReady as e:
        raise Busy(f"{problem}; and " * bool(problem) + f"the session cannot be closed: {e}") from None
    if problem:
        raise problem
    print(f"Appium opened the Settings app and closed the session ({time.monotonic() - start:.0f} s)", flush=True)


def note(kind: str, text: str) -> None:
    """A message that GitHub also shows on the run's page (one line, so line breaks are written as %0A)."""
    print(f"::{kind} title=iPhone simulator::" + text.replace("%", "%25").replace("\r", "").replace("\n", "%0A"),
          flush=True)


def main(args: list[str]) -> int:
    if len(args) != 2 or not all(args):
        sys.exit(__doc__)
    server, udid = args
    start = time.monotonic()
    for number in range(1, TRIES + 1):
        print(f"Try {number} of {TRIES}", flush=True)
        try:
            look_up(udid)
            open_settings(server, udid)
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
