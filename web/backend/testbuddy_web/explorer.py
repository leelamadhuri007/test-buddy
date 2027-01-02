"""The AI explorer in the web app: one live exploration at a time, in the background.

The page polls state() and the screenshot. Risky steps wait for the person's answer (approve()); no answer in 10
minutes counts as no. A phone exploration holds the device, like a run or a recording."""
from __future__ import annotations

import re
import threading
import time
from typing import Any, Callable

from testbuddy.ai.agents import explore
from testbuddy.plan import Plan
from testbuddy.redact import mask_known

from .runs import ShuttingDown, free_device

APPROVAL_TIMEOUT = 600


class ExplorerError(Exception):
    pass


class Explorer:
    def __init__(self, device_lock: threading.Lock, driver_factory: Callable[[Plan, dict], Any]):
        self._lock = threading.RLock()
        self._device_lock = device_lock
        self.driver_factory = driver_factory
        self.state_ = {"active": False, "status": "", "version": 0}
        self.png = b""
        self._stop = False
        self.closing = False                     # the server is ending
        self.thread: threading.Thread | None = None
        self._approval: tuple[threading.Event, list] | None = None
        self.on_finish: Callable[[dict], None] | None = None

    @property
    def active(self) -> bool:
        return bool(self.state_.get("active"))

    def start(self, goal: str, platform: str, url: str, package: str, settings: dict, provider,
              started_by: str = "", max_steps: int = 20) -> dict:
        goal, url, package = (goal or "").strip(), (url or "").strip(), (package or "").strip()
        if not goal:
            raise ExplorerError("Describe the goal, e.g. “log in and add the backpack to the cart”.")
        if platform not in ("web", "android", "ios"):
            raise ExplorerError("The explorer works on websites, Android and iPhone apps. For APIs, use Write a plan.")
        if platform == "web" and not re.match(r"^https?://", url):
            raise ExplorerError("Enter the full website address, starting with http:// or https://")
        if platform == "android" and not package:
            raise ExplorerError("Enter the app package (for example com.saucelabs.mydemoapp.android).")
        if platform == "ios" and not package:
            raise ExplorerError("Enter the app's bundle id (for example com.saucelabs.mydemo.app.ios).")
        with self._lock:
            if self.closing:
                raise ShuttingDown()
            if self.active:
                raise ExplorerError("An exploration is already running. Stop it first.")
            device = platform in ("android", "ios")
            if device and not self._device_lock.acquire(blocking=False):
                raise ExplorerError("The device is busy (a test run or a recording). Wait for it to finish.")
            try:
                plan = (Plan(name="Explore", steps=[], platform="web", url=url) if platform == "web"
                        else Plan(name="Explore", steps=[], app_package=package, platform=platform))
                driver = self.driver_factory(plan, settings)
            except Exception as e:
                if device:
                    self._device_lock.release()
                raise ExplorerError(f"Could not prepare the {'browser' if platform == 'web' else 'device'}: {e}") from None
            app = {"url": url} if platform == "web" else {"bundle_id": package} if platform == "ios" else \
                {"package": package}
            self._stop, self.png = False, b""
            self.state_ = {"active": True, "status": "running", "goal": goal, "platform": platform, "app": app,
                           "steps": [], "log": [], "plan": {}, "made_up": {}, "message": "Opening the app…",
                           "approval": None, "provider": getattr(provider, "name", ""),
                           "model": getattr(provider, "model", ""), "mock": bool(getattr(provider, "mock", False)),
                           "usage": [], "started_by": started_by, "version": self.state_.get("version", 0) + 1}
            self.thread = threading.Thread(target=self._run, args=(goal, platform, app, driver, provider, device,
                                                                   max_steps), daemon=True)
            self.thread.start()
            return self.state()

    def _run(self, goal, platform, app, driver, provider, device, max_steps):
        def update(ex, png):
            with self._lock:
                if png:
                    self.png = png
                self.state_.update(steps=list(ex.steps), log=list(ex.log), usage=list(ex.usage),
                                   message="" if ex.status == "running" else ex.message,
                                   version=self.state_["version"] + 1)

        def approve(step, reason):
            event, answer = threading.Event(), []
            with self._lock:
                self._approval = (event, answer)
                if self._stop or self.closing:                   # asked just before this wait was known
                    event.set()
                self.state_.update(approval={"summary": step.summary(), "description": step.description,
                                             "reason": reason}, version=self.state_["version"] + 1)
            try:
                answered = event.wait(APPROVAL_TIMEOUT)
            finally:
                with self._lock:
                    self._approval = None
                    self.state_.update(approval=None, version=self.state_["version"] + 1)
            return bool(answered and answer and answer[0])

        try:
            ex = explore(goal, platform, app, driver, provider, approve=approve, max_steps=max_steps,
                         on_update=update, should_stop=lambda: self._stop or self.closing)
            final = ex.to_dict()
        except Exception as e:                                   # never leave the explorer stuck as running
            final = {"status": "error", "message": f"The exploration stopped: {e}", "steps": [], "plan": {},
                     "usage": [], "log": self.state_.get("log", [])}
        finally:
            if device:
                free_device(self._device_lock, driver)
        message = mask_known(final.get("message", ""), getattr(driver, "secret_values", None) or ())
        with self._lock:
            self.state_.update(active=False, status=final["status"], message=message,
                               steps=final.get("steps", []), log=final.get("log", []), plan=final.get("plan", {}),
                               made_up=final.get("made_up", {}), usage=final.get("usage", []),
                               finished=time.strftime("%Y-%m-%dT%H:%M:%S"), version=self.state_["version"] + 1)
            snapshot = dict(self.state_)
        if self.on_finish:
            try:
                self.on_finish(snapshot)
            except Exception:
                pass

    def state(self) -> dict:
        with self._lock:
            return dict(self.state_)

    def answer(self, yes: bool) -> None:
        with self._lock:
            if not self._approval:
                raise ExplorerError("Nothing is waiting for approval.")
            event, answer = self._approval
            answer.append(bool(yes))
            event.set()

    def close(self) -> None:
        self.closing = True
        self.stop()

    def stop(self) -> None:
        self._stop = True
        with self._lock:
            if self._approval:                                   # a pending approval counts as no
                self._approval[1].append(False)
                self._approval[0].set()
