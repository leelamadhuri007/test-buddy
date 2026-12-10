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
    key = bool(os.environ.get("ANTHROPIC_API_KEY"))
    out.append({"name": "Claude API key", "ok": True if key else None,
                "detail": "set" if key else "not set (only needed for the AI agent)"})
    return out


def ready(results: list[dict]) -> bool:
    return all(c["ok"] is not False for c in results)
