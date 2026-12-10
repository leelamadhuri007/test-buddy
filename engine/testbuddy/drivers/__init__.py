"""Device drivers. Every driver offers the same small set of actions, so the runner (and later the AI agent) does
not care whether it talks to an Android emulator, a real phone or the fake device used in tests."""
from __future__ import annotations

from typing import Protocol

from ..locators import Locator


class DriverError(Exception):
    """The device or the automation server failed (not a test failure)."""


class StepFailed(Exception):
    """The step ran but its check did not hold (a test failure, not a device problem)."""


class ElementNotFound(Exception):
    def __init__(self, locator: Locator, waited: float):
        super().__init__(f"element not found: {locator} (waited {waited:.0f}s)")
        self.locator = locator


def driver_for(plan, appium_url: str = "http://127.0.0.1:4723", udid: str = "", app_path: str = "",
               viewport: str = "1280x800", headless: bool = True, web_engine: str = "playwright",
               browser: str = "chrome", grid: str = ""):
    """The right driver for a plan: a browser for websites (Playwright with its own Chromium or Firefox, or
    Selenium with the Chrome, Edge or Firefox installed on the computer, or on a Selenium Grid), Appium for
    Android."""
    if getattr(plan, "platform", "android") == "api":
        from .api import ApiDriver
        return ApiDriver(plan.url, headers=getattr(plan, "headers", {}))
    if getattr(plan, "platform", "android") == "web":
        if (web_engine or "playwright").lower() == "selenium":
            from .selenium_web import SeleniumWebDriver
            return SeleniumWebDriver(plan.url, viewport=viewport or "1280x800", headless=headless,
                                     browser=browser or "chrome", grid=grid)
        from .web import WebDriver
        return WebDriver(plan.url, viewport=viewport or "1280x800", headless=headless,
                         browser="firefox" if (browser or "").lower() == "firefox" else "chromium")
    from .android import AndroidDriver
    return AndroidDriver(server=appium_url or "http://127.0.0.1:4723", app_package=plan.app_package,
                         app_path=app_path or plan.app_path, udid=udid)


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
