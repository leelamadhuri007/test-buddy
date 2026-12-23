"""Is this computer ready to run tests? Used by `python -m testbuddy doctor` and the web app's Devices page."""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import urllib.request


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
    """[{name, ok (True/False/None for optional), detail}]"""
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
        out.append({"name": "Appium server", "ok": True, "detail": f"running at {appium_url} (version {ver})"})
    except Exception:
        out.append({"name": "Appium server", "ok": False,
                    "detail": f"not reachable at {appium_url}: open a terminal and run  appium"})
    java = shutil.which("java")
    out.append({"name": "Java", "ok": bool(java), "detail": java or "not found (needed by Appium's Android driver)"})
    out.append(ios_check(appium_url))
    from .cloud import status as cloud_status
    out.append(cloud_status())
    out.append(web_check())
    out.append(selenium_check())
    out.append(ai_check())
    return out


def ios_check(appium_url: str = "http://127.0.0.1:4723") -> dict:
    """iPhone apps: optional. Apple's XCUITest runs only on a Mac with Xcode; from Windows, an Appium server on a Mac
    or a device cloud can run them."""
    name = "iPhone apps"
    if sys.platform != "darwin":
        if "127.0.0.1" not in appium_url and "localhost" not in appium_url:
            return {"name": name, "ok": None, "detail": f"Appium at {appium_url} is used; it must have the "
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
        return {"name": name, "ok": None, "detail": "not installed (only needed for website tests): "
                                                    "pip install playwright  then  python -m playwright install chromium"}
    try:
        with sync_playwright() as p:
            path, fox, kit = p.chromium.executable_path, p.firefox.executable_path, p.webkit.executable_path
        if os.path.isfile(path):
            extra = [b for b, f in (("Firefox", fox), ("WebKit (iPhone-sized websites)", kit)) if os.path.isfile(f)]
            return {"name": name, "ok": True, "detail": "Playwright with Chromium" +
                    "".join(f" and {b}" for b in extra) + " is ready"}
    except Exception:
        pass
    return {"name": name, "ok": None, "detail": "browser not installed (only needed for website tests): "
                                                "python -m playwright install chromium"}


def selenium_check() -> dict:
    """Website testing with Selenium: the package and an installed Chrome, Edge or Firefox. Optional."""
    name = "Website testing (Selenium)"
    try:
        import selenium
    except ImportError:
        return {"name": name, "ok": None, "detail": "not installed (optional; only if you want Selenium instead of "
                                                    "Playwright): pip install selenium"}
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
        elsewhere = bool(appium_url) and "127.0.0.1" not in appium_url and "localhost" not in appium_url
        appium = [] if ok("Appium server") else ["Appium server"]
        found = sum(1 for name, c in rows.items() if name.startswith("Android device") and c["ok"])
        # a run looks for a device here whenever adb is here, also when Appium is on another computer
        needs = [] if found or (elsewhere and "adb" in rows) else ["adb" if "adb" in rows else "Android device"]
        needs += appium + ([] if elsewhere or ok("Java") else ["Java"])
        if elsewhere:
            add("Android apps", needs, "Appium answers on another computer, whose Android tools are not checked here",
                "unknown")
        else:
            add("Android apps", needs, "a device is connected and Appium answers. Appium's Android driver is not "
                "checked" + (f". {found} devices are ready: a run needs one chosen" if found > 1 else ""))
        mac = elsewhere or ok("iPhone apps") is True
        add("iPhone apps", ([] if mac else ["a Mac with Xcode and Appium's iPhone driver"]) + appium,
            "Appium answers on another computer, whose iPhone tools are not checked here" if elsewhere else
            "Xcode, Appium and its iPhone driver are there; whether an iPhone or simulator works is not checked",
            "unknown")
    wrong = [name for name in ("Device cloud", "AI provider") if ok(name) is False]
    if wrong:                                          # off is fine, so this shows only when one is set up wrongly
        out.append({"name": "Optional extras", "status": "setup", "detail": "needs " + ", ".join(wrong)})
    return out
