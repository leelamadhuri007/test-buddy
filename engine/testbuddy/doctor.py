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
        out = subprocess.run([adb, "devices"], capture_output=True, text=True, timeout=30).stdout
    except (OSError, subprocess.TimeoutExpired):
        return []
    return [l.split()[0] for l in out.splitlines()[1:] if l.strip().endswith("device")]


def checks(appium_url: str = "http://127.0.0.1:4723") -> list[dict]:
    """[{name, ok (True/False/None for optional), detail}]"""
    out = [{"name": "Python", "ok": sys.version_info >= (3, 9), "detail": sys.version.split()[0]}]
    if shutil.which("adb"):
        devices = android_devices()
        out.append({"name": "Android device", "ok": bool(devices),
                    "detail": ", ".join(devices) or "none connected: start the emulator (Android Studio > Device "
                                                     "Manager > Play) or plug in a phone with USB debugging"})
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
    out.append(web_check())
    out.append(selenium_check())
    key = bool(os.environ.get("ANTHROPIC_API_KEY"))
    out.append({"name": "Claude API key", "ok": True if key else None,
                "detail": "set" if key else "not set (only needed for the AI agent)"})
    return out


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
            path = p.chromium.executable_path
        if os.path.isfile(path):
            return {"name": name, "ok": True, "detail": "Playwright with Chromium is ready"}
    except Exception:
        pass
    return {"name": name, "ok": None, "detail": "browser not installed (only needed for website tests): "
                                                "python -m playwright install chromium"}


def selenium_check() -> dict:
    """Website testing with Selenium: the package and an installed Chrome or Edge. Optional."""
    name = "Website testing (Selenium)"
    try:
        import selenium
    except ImportError:
        return {"name": name, "ok": None, "detail": "not installed (optional; only if you want Selenium instead of "
                                                    "Playwright): pip install selenium"}
    found = [b for b, paths in _BROWSER_PATHS.items() if any(os.path.isfile(os.path.expandvars(p)) for p in paths)]
    if found:
        return {"name": name, "ok": True, "detail": f"Selenium {selenium.__version__} with {' and '.join(found)}"}
    return {"name": name, "ok": None, "detail": f"Selenium {selenium.__version__} is installed, but no Chrome or "
                                                "Edge was found on this computer"}


_BROWSER_PATHS = {
    "Chrome": [r"%ProgramFiles%\Google\Chrome\Application\chrome.exe",
               r"%ProgramFiles(x86)%\Google\Chrome\Application\chrome.exe",
               r"%LOCALAPPDATA%\Google\Chrome\Application\chrome.exe",
               "/usr/bin/google-chrome", "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome"],
    "Edge": [r"%ProgramFiles(x86)%\Microsoft\Edge\Application\msedge.exe",
             r"%ProgramFiles%\Microsoft\Edge\Application\msedge.exe",
             "/usr/bin/microsoft-edge", "/Applications/Microsoft Edge.app/Contents/MacOS/Microsoft Edge"],
}


def ready(results: list[dict]) -> bool:
    return all(c["ok"] is not False for c in results)
