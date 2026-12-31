"""Device drivers. Every driver offers the same small set of actions, so the runner (and later the AI agent) does
not care whether it talks to an Android emulator, a real phone or the fake device used in tests."""
from __future__ import annotations

from typing import Protocol

from ..locators import Locator


class DriverError(Exception):
    """The device or the automation server failed (not a test failure)."""


class StepFailed(Exception):
    """The step ran but its check did not hold (a test failure, not a device problem)."""


class StepStopped(Exception):
    """A person stopped the run during this step, before its check could be judged."""


class ElementNotFound(Exception):
    def __init__(self, locator: Locator, waited: float):
        super().__init__(f"element not found: {locator} (waited {waited:.0f}s)")
        self.locator = locator


IPHONE = "iPhone 15"           # the iPhone emulated for --browser iphone (iphone:<name> picks another)


def driver_for(plan, appium_url: str = "http://127.0.0.1:4723", udid: str = "", app_path: str = "",
               viewport: str = "1280x800", headless: bool = True, web_engine: str = "playwright",
               browser: str = "chrome", grid: str = "", cloud="auto"):
    """The right driver for a plan: a browser for websites (Playwright with its own Chromium or Firefox, or
    Selenium with the Chrome, Edge or Firefox installed on the computer, or on a Selenium Grid), Appium for
    Android and iPhone apps (cloud: a device cloud such as Perfecto, see cloud.py; then appium_url and udid are
    not used)."""
    if getattr(plan, "platform", "android") == "api":
        from .api import ApiDriver
        return ApiDriver(plan.url, headers=getattr(plan, "headers", {}))
    if getattr(plan, "platform", "android") == "web":
        if (web_engine or "playwright").lower() == "selenium":
            if (browser or "").lower().startswith(("iphone", "webkit", "safari")):
                raise DriverError("WebKit and iPhone emulation run with Playwright: leave out --engine selenium.")
            from .selenium_web import SeleniumWebDriver
            return SeleniumWebDriver(plan.url, viewport=viewport or "1280x800", headless=headless,
                                     browser=browser or "chrome", grid=grid)
        from .web import WebDriver
        b = (browser or "").lower()
        if b == "iphone" or b.startswith("iphone:"):           # WebKit with an iPhone's screen and touch
            return WebDriver(plan.url, headless=headless, browser="webkit",
                             device=browser.split(":", 1)[1].strip() if ":" in b else IPHONE)
        return WebDriver(plan.url, viewport=viewport or "1280x800", headless=headless,
                         browser={"firefox": "firefox", "webkit": "webkit", "safari": "webkit"}.get(b, "chromium"))
    if cloud == "auto":                                    # TB_CLOUD in the environment (None: this computer)
        from ..cloud import CloudError, cloud_from
        try:
            cloud = cloud_from()
        except CloudError as e:
            raise DriverError(str(e)) from None
    if getattr(plan, "platform", "android") == "ios":
        from .ios import IOSDriver
        return IOSDriver(server=appium_url or "http://127.0.0.1:4723", bundle_id=plan.app_package,
                         app_path=app_path or plan.app_path, udid=udid, cloud=cloud, script_name=plan.name,
                         device_name=str((plan.source.get("app") or {}).get("device", "")) if plan.source else "",
                         platform_version=str((plan.source.get("app") or {}).get("os_version", "")) if plan.source else "")
    from .android import AndroidDriver
    return AndroidDriver(server=appium_url or "http://127.0.0.1:4723", app_package=plan.app_package,
                         app_path=app_path or plan.app_path, udid=udid, cloud=cloud, script_name=plan.name)


class Driver(Protocol):
    def start(self) -> dict: ...                       # opens the app; returns device info (model, OS version...)
    def stop(self) -> None: ...                        # always safe to call, also after errors
    def tap(self, loc: Locator, timeout: float) -> None: ...
    def type(self, loc: Locator, text: str, timeout: float) -> None: ...
    def text_of(self, loc: Locator, timeout: float) -> str: ...
    def is_shown(self, loc: Locator, timeout: float) -> bool: ...
    def scroll_to(self, text: str, timeout: float) -> None: ...
    def back(self) -> None: ...
    def hide_keyboard(self) -> None: ...
    def screenshot(self) -> bytes: ...                 # PNG
    def page_source(self) -> str: ...                  # XML of the current screen
