"""Is this computer ready to run tests? Used by `python -m testbuddy doctor` and the web app's Devices page."""
from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import urllib.request
from concurrent.futures import ThreadPoolExecutor

from .hints import python
from .redact import short_address

ANDROID_DRIVER = "Appium Android driver"


def android_devices() -> list[str]:
    adb = shutil.which("adb")
    if not adb:
        return []
    try:
        out = subprocess.run([adb, "devices"], capture_output=True, text=True, encoding="utf-8", errors="replace",
                             timeout=30).stdout
    except (OSError, subprocess.TimeoutExpired):
        return []
    return [l.split()[0] for l in out.splitlines()[1:] if l.strip().endswith("device")]


def checks(appium_url: str = "http://127.0.0.1:4723") -> list[dict]:
    """[{name, ok (True/False/None for optional), detail}]. The Android driver's row also has a status, see there."""
    supported = sys.version_info >= (3, 11)            # keep in step with requires-python in pyproject.toml
    out = [{"name": "Python", "ok": supported, "detail": sys.version.split()[0] + (
        "" if supported else ". Test Buddy needs Python 3.11 or newer (3.12 recommended)")}]
    if shutil.which("adb"):
        from .devices import NONE_CONNECTED, list_devices
        devices = list_devices()
        if not devices:
            out.append({"name": "Android device", "ok": False, "detail": NONE_CONNECTED})
        for n, d in enumerate(devices, 1):
            out.append({"name": "Android device" + (f" {n}" if len(devices) > 1 else ""), "ok": d.ready,
                        "detail": f"{d.label()}: {d.udid}" + (f". {d.problem}" if d.problem else "")})
    else:
        out.append({"name": "adb", "ok": False,
                    "detail": "not found: install Android Studio (platform-tools) and add it to PATH"})
    try:
        with urllib.request.urlopen(appium_url.rstrip("/") + "/status", timeout=5) as r:
            ver = json.loads(r.read()).get("value", {}).get("build", {}).get("version", "?")
        out.append({"name": "Appium server", "ok": True, "detail": f"running at {short_address(appium_url)} (version {ver})"})
    except Exception:
        out.append({"name": "Appium server", "ok": False,
                    "detail": f"not reachable at {short_address(appium_url)}: " + (
                        "start Appium on that computer" if _elsewhere(appium_url) else "open a terminal and run  appium "
                        "--address 127.0.0.1  (Windows PowerShell: appium.cmd instead of appium)")})
    from .cloud import status as cloud_status
    cloud, after_appium = cloud_status(), len(out)
    pool = ThreadPoolExecutor(1)                       # Appium takes seconds to answer: check the rest meanwhile
    # on a device cloud, the driver of this computer's Appium is not used
    driver = pool.submit(android_driver_check, appium_url, out[-1]["ok"]) if cloud["ok"] is None else None
    pool.shutdown(wait=False)
    java = shutil.which("java")
    out.append({"name": "Java", "ok": bool(java), "detail": java or "not found (needed by Appium's Android driver)"})
    out.append(ios_check(appium_url))
    out.append(cloud)
    out.append(web_check())
    out.append(selenium_check())
    out.append(ai_check())
    if driver:
        out.insert(after_appium, driver.result())
    return out


def _elsewhere(appium_url: str) -> bool:
    return bool(appium_url) and "127.0.0.1" not in appium_url and "localhost" not in appium_url


def android_driver_check(appium_url: str, running: bool) -> dict:
    """Has this computer's Appium its Android driver (UiAutomator2)? status: "ready", "setup" (missing) or "unknown"
    (cannot tell). ok is never False: a missing driver must not change the doctor's exit code, or stop anything.
    Nothing of what Appium printed is shown, except a plain version number."""
    def row(status: str, detail: str) -> dict:
        return {"name": ANDROID_DRIVER, "ok": True if status == "ready" else None, "detail": detail, "status": status}

    if _elsewhere(appium_url):
        return row("unknown", "not checked: Appium runs on another computer, which needs the UiAutomator2 driver")
    if not running:
        return row("unknown", "checked once Appium is running")
    appium = shutil.which("appium")                    # on Windows appium.cmd, which needs no script permission
    if not appium:
        return row("unknown", "could not be checked: the appium command was not found on this computer")
    try:
        # a file, not a pipe: on Windows a pipe stays open after the timeout, because only appium.cmd is stopped
        with tempfile.TemporaryFile() as answer:
            subprocess.run([appium, "driver", "list", "--installed", "--json"], stdin=subprocess.DEVNULL,
                           stdout=answer, stderr=subprocess.DEVNULL, timeout=30, check=True)
            answer.seek(0)
            drivers = json.loads(answer.read().decode("utf-8", "replace"))
        if not isinstance(drivers, dict):
            raise ValueError
    except (OSError, ValueError, subprocess.SubprocessError):
        return row("unknown", "could not be checked: Appium did not list its drivers")
    if "uiautomator2" not in drivers:
        return row("setup", "the UiAutomator2 driver is missing: run  appium driver install uiautomator2  (Windows "
                            "PowerShell: appium.cmd instead of appium), then restart Appium")
    info = drivers["uiautomator2"]
    version = str(info.get("version", "")) if isinstance(info, dict) else ""
    return row("ready", "UiAutomator2" + (f" {version}" if re.fullmatch(r"\d[\w.-]{0,30}", version) else "") +
               " is installed")


def ios_check(appium_url: str = "http://127.0.0.1:4723") -> dict:
    """iPhone apps: optional. Apple's XCUITest runs only on a Mac with Xcode; from Windows, an Appium server on a Mac
    or a device cloud can run them."""
    name = "iPhone apps"
    if sys.platform != "darwin":
        if "127.0.0.1" not in appium_url and "localhost" not in appium_url:
            return {"name": name, "ok": None, "detail": f"Appium at {short_address(appium_url)} is used; it must have the "
                                                        "XCUITest driver on a Mac (or be a device cloud)"}
        return {"name": name, "ok": None, "detail": "optional: iPhone tests need a Mac with Xcode (Apple's rule). "
                                                    "Set the Appium address (--appium, or Devices & settings) to a "
                                                    "Mac or a device cloud, or use the GitHub iPhone simulator job. "
                                                    "iPhone-sized websites work here (browser: iphone)"}
    if not shutil.which("xcrun"):
        return {"name": name, "ok": None, "detail": "optional: install Xcode from the App Store for iPhone tests"}
    try:
        drivers = subprocess.run(["appium", "driver", "list", "--installed", "--json"], capture_output=True,
                                 text=True, encoding="utf-8", errors="replace", timeout=60, shell=False).stdout
        has = "xcuitest" in drivers
    except (OSError, subprocess.TimeoutExpired):
        has = False
    return {"name": name, "ok": None if not has else True,
            "detail": "Xcode and Appium's XCUITest driver are ready" if has else
            "Xcode found; add Appium's iPhone driver: appium driver install xcuitest"}


def ai_check() -> dict:
    """AI provider: optional. Test Buddy works without it."""
    from .ai import status
    s = status()
    if not s["provider"]:
        return {"name": "AI provider", "ok": None, "detail": "off (optional: set TB_AI_PROVIDER to use the AI agent)"}
    if s["mock"]:
        return {"name": "AI provider", "ok": None, "detail": "mock: no AI, fixed rules only"}
    if not s["configured"]:
        return {"name": "AI provider", "ok": False, "detail": f"{s['label']}: missing {', '.join(s['missing'])}"}
    return {"name": "AI provider", "ok": True, "detail": f"{s['label']}, model {s['model']}" +
            (f" ({s['note']})" if s["note"] else "")}


def web_check() -> dict:
    """Website testing: Playwright and its Chromium browser. Optional: only needed for website tests."""
    name = "Website testing (browser)"
    try:
        from playwright.sync_api import sync_playwright
    except ImportError:
        return {"name": name, "ok": None, "detail": "not installed (only needed for website tests): in the Test "
                                                    f"Buddy folder run  {python()} -m pip install playwright  then  "
                                                    f"{python()} -m playwright install chromium"}
    try:
        with sync_playwright() as p:
            path, fox, kit = p.chromium.executable_path, p.firefox.executable_path, p.webkit.executable_path
        if os.path.isfile(path):
            extra = [b for b, f in (("Firefox", fox), ("WebKit (iPhone-sized websites)", kit)) if os.path.isfile(f)]
            return {"name": name, "ok": True, "detail": "Playwright with Chromium" +
                    "".join(f" and {b}" for b in extra) + " is ready"}
    except Exception:
        pass
    return {"name": name, "ok": None, "detail": "browser not installed (only needed for website tests): in the Test "
                                                f"Buddy folder run  {python()} -m playwright install chromium"}


def selenium_check() -> dict:
    """Website testing with Selenium: the package and an installed Chrome, Edge or Firefox. Optional."""
    name = "Website testing (Selenium)"
    try:
        import selenium
    except ImportError:
        return {"name": name, "ok": None, "detail": "not installed (optional; only if you want Selenium instead of "
                                                    f"Playwright): in the Test Buddy folder run  {python()} -m pip install "
                                                    "selenium"}
    found = [b for b, paths in _BROWSER_PATHS.items() if any(os.path.isfile(os.path.expandvars(p)) for p in paths)]
    if found:
        return {"name": name, "ok": True, "detail": f"Selenium {selenium.__version__} with {' and '.join(found)}"}
    return {"name": name, "ok": None, "detail": f"Selenium {selenium.__version__} is installed, but no Chrome, "
                                                "Edge or Firefox was found on this computer"}


_BROWSER_PATHS = {
    "Chrome": [r"%ProgramFiles%\Google\Chrome\Application\chrome.exe",
               r"%ProgramFiles(x86)%\Google\Chrome\Application\chrome.exe",
               r"%LOCALAPPDATA%\Google\Chrome\Application\chrome.exe",
               "/usr/bin/google-chrome", "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome"],
    "Edge": [r"%ProgramFiles(x86)%\Microsoft\Edge\Application\msedge.exe",
             r"%ProgramFiles%\Microsoft\Edge\Application\msedge.exe",
             "/usr/bin/microsoft-edge", "/Applications/Microsoft Edge.app/Contents/MacOS/Microsoft Edge"],
    "Firefox": [r"%ProgramFiles%\Mozilla Firefox\firefox.exe", r"%ProgramFiles(x86)%\Mozilla Firefox\firefox.exe",
                r"%LOCALAPPDATA%\Mozilla Firefox\firefox.exe", "/usr/bin/firefox", "/snap/bin/firefox",
                "/Applications/Firefox.app/Contents/MacOS/firefox"],
}


def ready(results: list[dict]) -> bool:
    return all(c["ok"] is not False for c in results)


def areas(results: list[dict], web_engine: str = "playwright", browser: str = "chrome", grid: str = "",
          appium_url: str = "") -> list[dict]:
    """What can be tested, worked out from the rows of checks(): [{name, status, detail}], where status is "ready",
    "setup" (something is missing) or "unknown" (this computer cannot tell). A detail holds fixed sentences and names
    of checks, never a row's own detail: addresses and settings stay out of it."""
    rows = {c["name"]: c for c in results}
    out = []

    def ok(name: str):
        return rows.get(name, {}).get("ok")

    def add(name: str, needs: list[str], detail: str, status: str = "ready"):
        needs = (["Python"] if ok("Python") is False else []) + needs
        out.append({"name": name, "status": "setup" if needs else status,
                    "detail": "needs " + ", ".join(needs) if needs else detail})

    if web_engine == "selenium" and grid:
        add("Websites", [], "browsers run on your Selenium Grid, which is not checked here", "unknown")
    else:
        row, wanted = (("Website testing (Selenium)", {"edge": "Edge", "firefox": "Firefox"}.get(browser, "Chrome"))
                       if web_engine == "selenium" else ("Website testing (browser)", {
                           "firefox": "Firefox", "webkit": "WebKit", "iphone": "WebKit"}.get(browser, "Chromium")))
        needs = [row] if ok(row) is not True else [] if wanted in rows[row]["detail"] else [f"{wanted} for {row}"]
        add("Websites", needs, "the browser for website tests is installed")
    add("APIs", [], "nothing else is needed")

    if ok("Device cloud") is not None:
        for name in ("Android apps", "iPhone apps"):
            add(name, [] if ok("Device cloud") else ["Device cloud"],
                "apps run on your device cloud, which is not contacted by this check", "unknown")
    else:
        elsewhere = _elsewhere(appium_url)
        appium = [] if ok("Appium server") else ["Appium server"]
        found = sum(1 for name, c in rows.items() if name.startswith("Android device") and c["ok"])
        # a run looks for a device here whenever adb is here, also when Appium is on another computer
        needs = [] if found or (elsewhere and "adb" in rows) else ["adb" if "adb" in rows else "Android device"]
        driver = rows.get(ANDROID_DRIVER, {}).get("status")
        needs += appium + (["Appium's Android driver"] if driver == "setup" and not elsewhere else [])
        needs += [] if elsewhere or ok("Java") else ["Java"]
        if elsewhere:
            add("Android apps", needs, "Appium answers on another computer, whose Android tools are not checked here",
                "unknown")
        else:
            known = driver == "ready"
            add("Android apps", needs, ("a device is connected, and Appium has its Android driver" if known else
                "a device is connected and Appium answers, but its Android driver could not be checked") +
                (f". {found} devices are ready: a run needs one chosen" if found > 1 else ""),
                "ready" if known else "unknown")
        mac = elsewhere or ok("iPhone apps") is True
        add("iPhone apps", ([] if mac else ["a Mac with Xcode and Appium's iPhone driver"]) + appium,
            "Appium answers on another computer, whose iPhone tools are not checked here" if elsewhere else
            "Xcode, Appium and its iPhone driver are there; whether an iPhone or simulator works is not checked",
            "unknown")
    wrong = [name for name in ("Device cloud", "AI provider") if ok(name) is False]
    if wrong:                                          # off is fine, so this shows only when one is set up wrongly
        out.append({"name": "Optional extras", "status": "setup", "detail": "needs " + ", ".join(wrong)})
    return out
