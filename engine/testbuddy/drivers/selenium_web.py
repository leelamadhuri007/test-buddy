"""Website driver through Selenium WebDriver, for computers where Selenium is already used (for example a work
laptop). Same actions and evidence as the Playwright driver (drivers/web.py), so plans, the recorder, healing, the
bug detective and visual comparison work the same.

Uses the Chrome or Edge installed on the computer; Selenium Manager (part of Selenium 4) finds or fetches the
matching driver. Website errors (uncaught JavaScript errors, failed server responses) come from the browser's log.
Needs: pip install selenium
"""
from __future__ import annotations

import sys
import threading
import time
from urllib.parse import urljoin

from ..locators import Locator
from . import DriverError, ElementNotFound
from .web import _SCREEN_JS

BROWSERS = ("chrome", "edge")

# Key names as in plans (the same names Playwright uses) -> Selenium Keys attribute names
_KEYS = {"enter": "ENTER", "tab": "TAB", "escape": "ESCAPE", "esc": "ESCAPE", "backspace": "BACKSPACE",
         "delete": "DELETE", "space": "SPACE", "arrowdown": "ARROW_DOWN", "arrowup": "ARROW_UP",
         "arrowleft": "ARROW_LEFT", "arrowright": "ARROW_RIGHT", "home": "HOME", "end": "END",
         "pageup": "PAGE_UP", "pagedown": "PAGE_DOWN", "control": "CONTROL", "ctrl": "CONTROL", "shift": "SHIFT",
         "alt": "ALT", "meta": "META", **{f"f{i}": f"F{i}" for i in range(1, 13)}}


def _xpath_literal(s: str) -> str:
    if "'" not in s:
        return f"'{s}'"
    if '"' not in s:
        return f'"{s}"'
    return "concat(" + ", \"'\", ".join(f"'{p}'" for p in s.split("'")) + ")"


def _css_string(s: str) -> str:
    return '"' + s.replace("\\", "\\\\").replace('"', '\\"') + '"'


class SeleniumWebDriver:
    def __init__(self, url: str, viewport: str = "1280x800", headless: bool = True, browser: str = "chrome"):
        self.url = url
        try:
            self.width, self.height = (int(x) for x in viewport.lower().split("x"))
        except ValueError:
            self.width, self.height = 1280, 800
        self.headless = headless
        self.browser_name = browser.lower() if browser.lower() in BROWSERS else "chrome"
        self._d = None
        self._lock = threading.RLock()            # one WebDriver command at a time
        self._errors: list[str] = []

    # ------------------------------------------------------------------ session

    def start(self) -> dict:
        try:
            from selenium import webdriver
            from selenium.common.exceptions import WebDriverException
        except ImportError:
            raise DriverError("Selenium is not installed: pip install selenium") from None
        with self._lock:
            edge = self.browser_name == "edge"
            opts = webdriver.EdgeOptions() if edge else webdriver.ChromeOptions()
            if self.headless:
                opts.add_argument("--headless=new")
            opts.add_argument(f"--window-size={self.width},{self.height + 120}")
            opts.set_capability("goog:loggingPrefs", {"browser": "ALL"})
            def launch():
                return webdriver.Edge(options=opts) if edge else webdriver.Chrome(options=opts)
            try:
                try:
                    self._d = launch()
                except WebDriverException:
                    if not sys.platform.startswith("linux"):
                        raise
                    # Linux CI machines and containers often cannot give the browser its sandbox or enough
                    # shared memory; try once more without them (only after the normal start failed).
                    opts.add_argument("--no-sandbox")
                    opts.add_argument("--disable-dev-shm-usage")
                    self._d = launch()
            except WebDriverException as e:
                raise DriverError(f"Could not open the website {self.url}: could not start "
                                  f"{'Edge' if edge else 'Chrome'} through Selenium "
                                  f"({str(e).splitlines()[0][:200]})") from None
            try:
                # The page area gets exactly the chosen size, so screenshots match Playwright's.
                self._d.execute_cdp_cmd("Emulation.setDeviceMetricsOverride", {
                    "width": self.width, "height": self.height, "deviceScaleFactor": 1, "mobile": False})
                self._d.set_page_load_timeout(60)
                self._d.get(self.url)
                self._wait_loaded()
                self._check_reached(self.url)
                self._collect_errors()
            except DriverError:
                self.stop()
                raise
            except WebDriverException as e:
                self.stop()
                raise DriverError(f"Could not open the website {self.url}: {str(e).splitlines()[0][:200]}") from None
            except Exception as e:                      # e.g. the browser stopped answering (a timeout)
                self.stop()
                detail = str(e).splitlines()[0][:200] if str(e) else type(e).__name__
                raise DriverError(f"Could not open the website {self.url}: the browser stopped answering "
                                  f"({detail})") from None
            caps = self._d.capabilities
            return {"platform": "Web", "browser": f"{'Edge' if edge else 'Chrome'} {caps.get('browserVersion', '')}"
                                                  " (Selenium)",
                    "screen": f"{self.width}x{self.height}", "url": self.url}

    def stop(self) -> None:
        with self._lock:
            if self._d is not None:
                try:
                    self._d.quit()
                except Exception:
                    pass
                self._d = None

    # ------------------------------------------------------------------ helpers

    def _wait_loaded(self, max_wait: float = 10) -> None:
        end = time.monotonic() + max_wait
        while time.monotonic() < end:
            try:
                if self._d.execute_script("return document.readyState") == "complete":
                    return
            except Exception:
                pass
            time.sleep(0.1)

    def _check_reached(self, address: str) -> None:
        """Chrome and Edge show their own error page when a site cannot be reached; WebDriver does not fail."""
        try:
            href = self._d.execute_script("return location.href") or ""
        except Exception:
            href = ""
        if href.startswith(("chrome-error://", "edge-error://")):
            reason = ""
            try:
                reason = self._d.execute_script(
                    "const e = document.querySelector('.error-code'); return e ? e.textContent : ''") or ""
            except Exception:
                pass
            raise DriverError(f"Could not open the website {address}: the browser could not reach it"
                              + (f" ({reason.strip()})" if reason.strip() else "") + ".")

    def _collect_errors(self) -> None:
        try:
            entries = self._d.get_log("browser")
        except Exception:
            return
        for e in entries:
            if e.get("level") != "SEVERE":
                continue
            msg = str(e.get("message", ""))
            if "status of 5" in msg:                     # Failed to load resource: ... status of 500 (...)
                where = msg.split(" - ", 1)[0]
                code = msg.split("status of ", 1)[1].split()[0]
                self._errors.append(f"Server error {code} for {where}"[:300])
            elif e.get("source") == "javascript" or "Uncaught" in msg:
                text = msg.split(" ", 2)[-1] if msg.startswith("http") or msg.startswith("javascript") else msg
                self._errors.append(f"JavaScript error: {text.removeprefix('Uncaught ').strip()}"[:300])

    def _by(self, loc: Locator) -> tuple[str, str]:
        from selenium.webdriver.common.by import By
        v = loc.value
        if loc.kind == "id":
            return By.CSS_SELECTOR, f"[id={_css_string(v)}]"
        if loc.kind == "testid":
            return By.CSS_SELECTOR, f"[data-testid={_css_string(v)}], [data-test={_css_string(v)}]"
        if loc.kind == "desc":
            s = _css_string(v)
            return By.CSS_SELECTOR, f"[aria-label={s}], [placeholder={s}], [title={s}], img[alt={s}]"
        if loc.kind == "css":
            return By.CSS_SELECTOR, v
        if loc.kind in ("text", "textcontains"):
            lit = _xpath_literal(" ".join(v.split()))
            test = f"normalize-space(.)={lit}" if loc.kind == "text" else f"contains(normalize-space(.), {lit})"
            # the innermost elements with that text (not every parent that also contains it)
            return By.XPATH, f"//body//*[not(self::script or self::style)][{test} and not(*[{test}])]"
        return By.XPATH, v

    def _visible(self, loc: Locator):
        from selenium.common.exceptions import InvalidSelectorException, WebDriverException
        try:
            found = self._d.find_elements(*self._by(loc))
        except InvalidSelectorException as e:
            raise DriverError(f"The locator {loc} is not valid here: {str(e).splitlines()[0][:150]}") from None
        visible = []
        for el in found:
            try:
                if el.is_displayed():
                    visible.append(el)
            except WebDriverException:
                continue
        return visible[loc.index - 1] if len(visible) >= loc.index else None

    def _find(self, loc: Locator, timeout: float):
        end = time.monotonic() + max(timeout, 0.1)
        while True:
            el = self._visible(loc)
            if el is not None:
                return el
            if time.monotonic() >= end:
                raise ElementNotFound(loc, timeout)
            time.sleep(0.2)

    # ------------------------------------------------------------------ actions

    def tap(self, loc: Locator, timeout: float) -> None:
        from selenium.common.exceptions import (ElementClickInterceptedException, ElementNotInteractableException,
                                                StaleElementReferenceException)
        with self._lock:
            end = time.monotonic() + max(timeout, 1)
            while True:
                el = self._find(loc, max(end - time.monotonic(), 0.1))
                try:
                    self._d.execute_script("arguments[0].scrollIntoView({block: 'center'})", el)
                    el.click()
                    return
                except (ElementClickInterceptedException, ElementNotInteractableException,
                        StaleElementReferenceException):
                    if time.monotonic() >= end:
                        raise ElementNotFound(loc, timeout) from None
                    time.sleep(0.2)

    def type(self, loc: Locator, text: str, timeout: float) -> None:
        with self._lock:
            el = self._find(loc, timeout)
            el.clear()
            el.send_keys(text)

    def text_of(self, loc: Locator, timeout: float) -> str:
        with self._lock:
            el = self._find(loc, timeout)
            if el.tag_name.lower() in ("input", "textarea", "select"):
                return el.get_attribute("value") or ""
            return " ".join((el.text or "").split())

    def is_shown(self, loc: Locator, timeout: float) -> bool:
        with self._lock:
            try:
                self._find(loc, timeout)
                return True
            except ElementNotFound:
                return False

    def scroll_to(self, text: str, timeout: float) -> None:
        with self._lock:
            el = self._find(Locator("text", text), timeout)
            self._d.execute_script("arguments[0].scrollIntoView({block: 'center'})", el)

    def back(self) -> None:
        with self._lock:
            self._d.back()
            self._wait_loaded()

    def hide_keyboard(self) -> None:
        pass                                                   # no on-screen keyboard in a desktop browser

    def open(self, address: str) -> None:
        from selenium.common.exceptions import WebDriverException
        with self._lock:
            try:
                self._d.get(urljoin(self._d.current_url or self.url, address))
            except WebDriverException as e:
                raise DriverError(f"Could not open {address}: {str(e).splitlines()[0][:200]}") from None
            self._wait_loaded()
            self._check_reached(address)

    def press(self, key: str) -> None:
        from selenium.webdriver.common.action_chains import ActionChains
        from selenium.webdriver.common.keys import Keys
        parts = [p for p in key.split("+") if p]
        names = [getattr(Keys, _KEYS[p.lower()]) if p.lower() in _KEYS else p for p in parts]
        with self._lock:
            chain = ActionChains(self._d)
            for k in names[:-1]:
                chain.key_down(k)
            chain.send_keys(names[-1] if names else key)
            for k in reversed(names[:-1]):
                chain.key_up(k)
            chain.perform()

    def screenshot(self) -> bytes:
        with self._lock:
            return self._d.get_screenshot_as_png()

    def page_source(self) -> str:
        with self._lock:
            return str(self._d.execute_script(f"return ({_SCREEN_JS})()"))

    # ------------------------------------------------------------------ extras used by runner / recorder

    def settle(self, max_wait: float = 3.0) -> None:
        """Wait until the page has loaded and its content stops changing (or max_wait passes)."""
        with self._lock:
            self._wait_loaded(max_wait)
            end, last = time.monotonic() + max_wait, None
            while time.monotonic() < end:
                try:
                    now = self._d.execute_script("return document.body ? document.body.innerHTML.length : 0")
                except Exception:
                    return
                if now == last:
                    return
                last = now
                time.sleep(0.3)

    def foreground_app(self) -> str:
        return ""

    def page_errors(self) -> list[str]:
        with self._lock:
            self._collect_errors()
            out, self._errors = self._errors, []
            return out

    def current_url(self) -> str:
        with self._lock:
            return str(self._d.current_url)

    def swipe(self, direction: str = "up") -> None:
        with self._lock:
            self._d.execute_script("window.scrollBy(0, arguments[0])", 600 if direction == "up" else -600)
            time.sleep(0.3)
