"""Android devices connected to this computer: emulators and real phones (USB or Wi-Fi), with plain-English
help when one cannot be used. Used before every Android run, by `python -m testbuddy devices`, the doctor and the
web app's Devices page. Needs adb (Android platform-tools); without it the list is empty."""
from __future__ import annotations

import shutil
import subprocess
from dataclasses import asdict, dataclass

from .drivers import DriverError

# What adb's device states mean for a person holding the phone.
STATE_HELP = {
    "unauthorized": "The phone is asking for permission: unlock it and tap Allow on \"Allow USB debugging?\" "
                    "(tick \"Always allow from this computer\").",
    "authorizing": "The phone is still being connected: unlock it and wait a few seconds.",
    "offline": "The device is not answering: unplug it and plug it in again (or restart the emulator).",
    "no permissions": "This computer may not use the phone yet (USB permissions): unplug and plug it in again, "
                      "and choose \"File transfer\" on the phone if it asks.",
    "recovery": "The phone is in recovery mode: restart it normally.",
    "bootloader": "The phone is in bootloader mode: restart it normally.",
    "sideload": "The phone is in sideload mode: restart it normally.",
}
NONE_CONNECTED = ("No Android device is connected. Start the emulator (Android Studio > Device Manager > Play), "
                  "or plug in a phone with USB debugging on (Settings > About phone > tap Build number 7 times, "
                  "then Settings > Developer options > USB debugging).")

# Appium/adb errors on real phones, and what to do about them.
INSTALL_HELP = {
    "INSTALL_FAILED_USER_RESTRICTED": "the phone blocked installing the app over USB: turn on \"Install via USB\" "
                                      "in Developer options (Xiaomi, Redmi, POCO, OPPO, vivo...), or tap Allow on "
                                      "the phone when it asks",
    "INSTALL_FAILED_UPDATE_INCOMPATIBLE": "a different build of this app is already on the phone (signed with "
                                          "another key): uninstall it from the phone first",
    "INSTALL_FAILED_VERSION_DOWNGRADE": "a newer version of this app is already on the phone: uninstall it first, "
                                        "or use the newer app file",
    "INSTALL_FAILED_INSUFFICIENT_STORAGE": "the phone is out of storage space: free some space",
    "INSTALL_FAILED_NO_MATCHING_ABIS": "this app file is not built for this phone's processor (for example an "
                                       "x86 build on an ARM phone): ask for a build for this phone",
    "INSTALL_FAILED_OLDER_SDK": "the app needs a newer Android version than this phone has",
    "device unauthorized": STATE_HELP["unauthorized"],
    "device offline": STATE_HELP["offline"],
}


@dataclass
class Device:
    udid: str
    state: str                     # "device" when ready; else unauthorized, offline...
    model: str = ""
    kind: str = "phone"            # "emulator" or "phone"
    wifi: bool = False             # a phone connected over Wi-Fi (wireless debugging)
    android: str = ""              # Android version, when it could be read
    manufacturer: str = ""

    @property
    def ready(self) -> bool:
        return self.state == "device"

    @property
    def problem(self) -> str:
        return "" if self.ready else STATE_HELP.get(self.state, f"The device is {self.state}.")

    def label(self) -> str:
        name = " ".join(x for x in (self.manufacturer if self.kind == "phone" else "", self.model) if x)
        what = "emulator" if self.kind == "emulator" else ("phone over Wi-Fi" if self.wifi else "phone")
        version = f", Android {self.android}" if self.android else ""
        return f"{name or self.udid} ({what}{version})"

    def to_dict(self) -> dict:
        return {**asdict(self), "ready": self.ready, "problem": self.problem, "label": self.label()}


def parse_adb_devices(text: str) -> list[Device]:
    """Read the output of `adb devices -l`."""
    out = []
    for line in text.splitlines():
        line = line.strip()
        if not line or line.startswith(("List of devices", "*", "adb server", "daemon")):
            continue
        parts = line.split()
        udid, rest = parts[0], parts[1:]
        state_words = [w for w in rest if ":" not in w]
        info = dict(w.split(":", 1) for w in rest if ":" in w)
        state = " ".join(state_words) or "unknown"
        if state.startswith("no permissions"):
            state = "no permissions"
        emulator = udid.startswith("emulator-") or info.get("product", "").startswith(("sdk_", "sdk ")) \
            or info.get("model", "").startswith("Android_SDK")
        out.append(Device(udid=udid, state=state, model=info.get("model", "").replace("_", " "),
                          kind="emulator" if emulator else "phone",
                          wifi=not emulator and (":" in udid or "._adb-tls-connect." in udid)))
    return out


def _adb(*args: str, timeout: float = 20) -> str:
    adb = shutil.which("adb")
    if not adb:
        return ""
    try:
        # adb writes UTF-8; without saying so, Windows would read it in its own text encoding
        return subprocess.run([adb, *args], capture_output=True, text=True, encoding="utf-8", errors="replace",
                              timeout=timeout).stdout
    except (OSError, subprocess.TimeoutExpired):
        return ""


def list_devices(details: bool = True) -> list[Device]:
    """Every device adb sees (ready or not). details: also read the Android version and maker of ready ones."""
    devices = parse_adb_devices(_adb("devices", "-l"))
    if details:
        for d in devices:
            if d.ready:
                d.android = _adb("-s", d.udid, "shell", "getprop", "ro.build.version.release", timeout=10).strip()
                maker = _adb("-s", d.udid, "shell", "getprop", "ro.product.manufacturer", timeout=10).strip()
                d.manufacturer = "" if maker.lower() in ("unknown", "") else maker.capitalize()
    return devices


def choose(udid: str, devices: list[Device]) -> Device:
    """The device to run on, or a DriverError that says in plain words what to do."""
    ready = [d for d in devices if d.ready]
    if udid:
        match = next((d for d in devices if d.udid == udid), None)
        if not match:
            others = ", ".join(d.label() + f" [{d.udid}]" for d in devices) or "none"
            raise DriverError(f"The device {udid} is not connected. Connected now: {others}.")
        if not match.ready:
            raise DriverError(f"{match.label()} cannot be used yet. {match.problem}")
        return match
    if not devices:
        raise DriverError(NONE_CONNECTED)
    if not ready:
        d = devices[0]
        raise DriverError(f"{d.label()} cannot be used yet. {d.problem}")
    if len(ready) > 1:
        names = "; ".join(f"{d.label()}: {d.udid}" for d in ready)
        raise DriverError(f"Several devices are connected ({names}). Choose one: --udid on the command line, or "
                          "Device in Devices & settings.")
    return ready[0]


def explain_install_error(message: str) -> str:
    """A plain-English hint for an app install or connection error on a real phone, or ""."""
    for key, hint in INSTALL_HELP.items():
        if key.lower() in message.lower():
            return hint
    return ""
