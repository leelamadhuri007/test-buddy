"""Device drivers. Every driver offers the same small set of actions, so the runner (and later the AI agent) does
not care whether it talks to an Android emulator, a real phone or the fake device used in tests."""
from __future__ import annotations

from typing import Protocol

from ..locators import Locator


class DriverError(Exception):
    """The device or the automation server failed (not a test failure)."""


class ElementNotFound(Exception):
    def __init__(self, locator: Locator, waited: float):
        super().__init__(f"element not found: {locator} (waited {waited:.0f}s)")
        self.locator = locator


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
