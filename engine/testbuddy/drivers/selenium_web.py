"""Website driver through Selenium WebDriver, for computers where Selenium is already used (for example a work
laptop). Same actions and evidence as the Playwright driver (drivers/web.py), so plans, the recorder, healing, the
bug detective and visual comparison work the same.

Uses the Chrome, Edge or Firefox installed on the computer; Selenium Manager (part of Selenium 4) finds or fetches
the matching driver. With grid="http://host:4444" the browser runs on a Selenium Grid instead (any computer the
Grid can reach), so nothing needs to be installed here.
Website errors (uncaught JavaScript errors, failed server responses): Chrome and Edge report them in the
browser's log (also on a Grid). Firefox has no such log, so a small script on each page records them instead
(errors in the very first moments of loading a page can be missed there).
Needs: pip install selenium
"""
from __future__ import annotations

import os
import shutil
import sys
import tempfile
import threading
import time
from urllib.parse import urljoin

from .. import netpolicy
from ..hints import python
from ..locators import Locator
from ..redact import BAD_ADDRESS, address_secrets, mask_known, short_address
from . import DriverError, ElementNotFound
from .web import _SCREEN_JS

BROWSERS = ("chrome", "edge", "firefox")
NAMES = {"chrome": "Chrome", "edge": "Edge", "firefox": "Firefox"}

# Records JavaScript errors and failed (5xx) responses on the page, for browsers without a log (see above).
_WATCH_JS = r"""
if (!window.__tbWatch) {
  window.__tbWatch = true; window.__tbErrors = []; window.__tbSeen = new Set();
  window.addEventListener('error', e => window.__tbErrors.push('JavaScript error: ' + (e.message || e)));
  window.addEventListener('unhandledrejection', e => window.__tbErrors.push('JavaScript error: ' +
    ((e.reason && e.reason.message) || e.reason)));
}
const out = window.__tbErrors.splice(0);
for (const r of performance.getEntriesByType('navigation').concat(performance.getEntriesByType('resource'))) {
  const s = r.responseStatus || 0, key = r.name + '@' + r.startTime;
  if (s >= 500 && !window.__tbSeen.has(key)) { window.__tbSeen.add(key); out.push('Server error ' + s + ' for ' + r.name); }
}
return out;
"""

# Before a tap: scroll the element into view and start noting whether the page receives the click (see tap)
_ARM_CLICK_JS = r"""
arguments[0].scrollIntoView({block: 'center'});
window.__tbClick = 0;
if (!window.__tbClickWatch) {
  window.__tbClickWatch = true;
  for (const k of ['pointerdown', 'mousedown', 'mouseup', 'click'])
    window.addEventListener(k, () => { window.__tbClick = 1; }, true);
}
"""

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


class _Job:
    """Windows: a job object that owns one session's driver program and everything that one starts, and nothing else.
    Windows ends them all when its handle closes: in close(), or when Test Buddy ends, however it ends. Without it
    ChromeDriver died at Ctrl+C and left Chrome open."""

    def __init__(self):
        import ctypes
        from ctypes import wintypes as w

        class Limits(ctypes.Structure):                  # JOBOBJECT_EXTENDED_LIMIT_INFORMATION
            _fields_ = [("times", ctypes.c_int64 * 2), ("flags", w.DWORD), ("sizes", ctypes.c_size_t * 2),
                        ("count", w.DWORD), ("affinity", ctypes.c_size_t), ("priority", w.DWORD * 2),
                        ("io", ctypes.c_uint64 * 6), ("memory", ctypes.c_size_t * 4)]

        class Counts(ctypes.Structure):                  # JOBOBJECT_BASIC_ACCOUNTING_INFORMATION
            _fields_ = [("times", ctypes.c_int64 * 4), ("faults", w.DWORD), ("total", w.DWORD),
                        ("active", w.DWORD), ("ended", w.DWORD)]

        class Programs(ctypes.Structure):                # JOBOBJECT_BASIC_PROCESS_ID_LIST
            _fields_ = [("all", w.DWORD), ("count", w.DWORD), ("ids", ctypes.c_size_t * 512)]
        self._c, self._counts, self._programs = ctypes, Counts, Programs
        self._watched: list[int] = []                    # handles, see watch()
        k = self._k = ctypes.WinDLL("kernel32", use_last_error=True)
        k.CreateJobObjectW.argtypes, k.CreateJobObjectW.restype = [w.LPVOID, w.LPCWSTR], w.HANDLE
        k.SetInformationJobObject.argtypes = [w.HANDLE, ctypes.c_int, w.LPVOID, w.DWORD]
        k.QueryInformationJobObject.argtypes = [w.HANDLE, ctypes.c_int, w.LPVOID, w.DWORD, w.LPVOID]
        k.AssignProcessToJobObject.argtypes = [w.HANDLE, w.HANDLE]
        k.OpenProcess.argtypes, k.OpenProcess.restype = [w.DWORD, w.BOOL, w.DWORD], w.HANDLE
        k.WaitForSingleObject.argtypes = [w.HANDLE, w.DWORD]
        k.TerminateJobObject.argtypes, k.CloseHandle.argtypes = [w.HANDLE, w.UINT], [w.HANDLE]
        self._resume = ctypes.WinDLL("ntdll").NtResumeProcess
        self._resume.argtypes, self._resume.restype = [w.HANDLE], ctypes.c_long
        self._h = k.CreateJobObjectW(None, None)         # no name and not inherited: only this program holds it
        limits = Limits(flags=0x2000)                    # JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
        if not self._h or not k.SetInformationJobObject(self._h, 9, ctypes.byref(limits), ctypes.sizeof(limits)):
            why = ctypes.WinError(ctypes.get_last_error())
            if self._h:
                k.CloseHandle(self._h)
            raise self._refused(why)
        self.folder = tempfile.mkdtemp(prefix="testbuddy-browser-")       # the browser's temporary profile

    @staticmethod
    def _refused(why) -> DriverError:
        return DriverError("The browser was not started: Windows did not let Test Buddy make sure that it closes "
                           f"together with Test Buddy ({why}).")

    def service(self, base):
        """The driver program's Selenium service. It starts suspended and runs only once the job owns it, so it cannot
        start a browser before. Its own process group: Ctrl+C is for Test Buddy, which then closes it properly."""
        job = self

        class Owned(base):
            def _start_process(self, path):              # should Selenium rename this, it stays suspended: no browser
                super()._start_process(path)
                job._own(self.process)
        env = {**os.environ, "TEMP": self.folder, "TMP": self.folder}
        return Owned(env=env, popen_kw={"creation_flags": 0x4 | 0x200})   # CREATE_SUSPENDED, CREATE_NEW_PROCESS_GROUP

    def _own(self, process) -> None:
        handle = int(process._handle)
        if not self._k.AssignProcessToJobObject(self._h, handle):
            why = self._c.WinError(self._c.get_last_error())
        elif self._resume(handle) < 0:
            why = "it could not be resumed"
        else:
            return
        process.kill()                                   # still suspended: it has started nothing
        process.wait(10)
        raise self._refused(why)

    def _active(self) -> int | None:
        counts = self._counts()
        ok = self._k.QueryInformationJobObject(self._h, 1, self._c.byref(counts), self._c.sizeof(counts), None)
        return counts.active if ok else None

    def watch(self) -> None:
        """Hold on to the session's programs, to see each one's real end: the job stops counting a program a moment
        before it has let go of its files."""
        now = self._programs()
        self._k.QueryInformationJobObject(self._h, 3, self._c.byref(now), self._c.sizeof(now), None)
        for pid in now.ids[:now.count]:
            if handle := self._k.OpenProcess(0x100000, False, pid):       # SYNCHRONIZE: only to wait
                self._watched.append(handle)

    def _running(self) -> bool:
        return self._active() != 0 or any(self._k.WaitForSingleObject(h, 0) != 0 for h in self._watched)

    def close(self, wait: float = 60) -> bool:
        """End what is left of this session. True when Windows confirms that none of its programs runs any more: at once
        as a rule, but more than 10 seconds were seen on a computer short of memory."""
        if not self._h:
            return True
        end = time.monotonic() + wait
        self.watch()
        self._k.TerminateJobObject(self._h, 1)
        while (running := self._running()) and time.monotonic() < end:
            time.sleep(0.05)
        for handle in (*self._watched, self._h):
            self._k.CloseHandle(handle)
        self._h, self._watched = None, []
        shutil.rmtree(self.folder, ignore_errors=True)
        end = time.monotonic() + 10
        while os.path.exists(self.folder) and not running and time.monotonic() < end:     # e.g. a virus scanner reads it
            time.sleep(0.2)
            shutil.rmtree(self.folder, ignore_errors=True)
        return not running


class SeleniumWebDriver:
    def __init__(self, url: str, viewport: str = "1280x800", headless: bool = True, browser: str = "chrome",
                 grid: str = ""):
        self.url = url
        try:
            self.width, self.height = (int(x) for x in viewport.lower().split("x"))
        except ValueError:
            self.width, self.height = 1280, 800
        self.headless = headless
        self.browser_name = browser.lower() if browser.lower() in BROWSERS else "chrome"
        self.grid = (grid or "").strip().rstrip("/")
        self.grid_shown = short_address(self.grid)           # what messages may show
        self.secret_values = address_secrets(self.grid)      # masked in results, see runner.py
        self._log = False                       # True: errors come from the browser log (local Chrome/Edge)
        self._d = None
        self._lock = threading.RLock()            # one WebDriver command at a time
        self._errors: list[str] = []
        self._proxy = None                       # netpolicy.EgressProxy (not with a Grid)
        self._job: _Job | None = None            # Windows (not with a Grid)
        self.stop_problem = ""                   # what stop() may have left open

    # ------------------------------------------------------------------ session

    def start(self) -> dict:
        try:
            from selenium import webdriver
            from selenium.common.exceptions import WebDriverException
        except ImportError:
            raise DriverError(f"Selenium is not installed: in the Test Buddy folder run  {python()} -m pip install selenium") from None
        with self._lock:
            name = self.browser_name
            where = f" on the Selenium Grid at {self.grid_shown}" if self.grid else " through Selenium"
            if name == "firefox":
                opts = webdriver.FirefoxOptions()
                if self.headless:
                    opts.add_argument("-headless")
                opts.add_argument(f"--width={self.width}")
                opts.add_argument(f"--height={self.height}")
            else:
                opts = webdriver.EdgeOptions() if name == "edge" else webdriver.ChromeOptions()
                if self.headless:
                    opts.add_argument("--headless=new")
                opts.add_argument(f"--window-size={self.width},{self.height + 120}")
                opts.set_capability("goog:loggingPrefs", {"browser": "ALL"})
                if name == "chrome":
                    # After a login Chrome asks Google whether the password was in a data breach. If it was, the page
                    # stops receiving clicks, so the next tap failed at random. Off only in the temporary profile
                    # ChromeDriver makes for this test browser (also on a Grid), never in the user's own Chrome.
                    opts.add_experimental_option("prefs", {"profile.password_manager_leak_detection": False})

            # every page and request goes through the checking proxy (netpolicy.EgressProxy). A Grid's browsers
            # run on other computers and cannot reach it: refused when Test Buddy is shared (hosted mode).
            from .web import CHROMIUM_PROXY_ARGS, firefox_proxy_prefs
            if self.grid:
                if netpolicy.hosted():
                    raise DriverError("A Selenium Grid cannot be used when Test Buddy is shared (TB_DEPLOYMENT="
                                      "hosted): its browsers run on other computers, where Test Buddy cannot check "
                                      "which addresses they reach. Leave the Grid address empty to use the "
                                      "browsers on this server.")
                if self.grid_shown == BAD_ADDRESS:
                    raise DriverError("The Selenium Grid address is not valid. Use an address like "
                                      "http://127.0.0.1:4444.")
            else:
                self._proxy = netpolicy.EgressProxy(blocked=self._blocked)
                if name == "firefox":
                    for k, v in firefox_proxy_prefs(self._proxy.url).items():
                        opts.set_preference(k, v)
                else:
                    opts.add_argument(f"--proxy-server={self._proxy.url}")
                    for arg in CHROMIUM_PROXY_ARGS:
                        opts.add_argument(arg)
            if name != "firefox":                       # only the test's own requests (as Playwright does):
                for arg in ("--disable-background-networking", "--disable-component-update",   # no updates,
                            "--disable-sync", "--no-first-run", "--no-default-browser-check",  # sign-in or sync
                            "--disable-component-extensions-with-background-pages", "--disable-default-apps",
                            "--disable-client-side-phishing-detection", "--disable-domain-reliability",
                            "--metrics-recording-only", "--no-service-autorun", "--no-pings",
                            "--disable-search-engine-choice-screen",
                            "--disable-features=OptimizationHints,MediaRouter,DialMediaRouteProvider,Translate,"
                            "CertificateTransparencyComponentUpdater,NetworkTimeServiceQuerying,SigninInterceptBubble,"
                            "ChromeSignin,OptimizationGuideModelDownloading,AutofillServerCommunication"):
                    opts.add_argument(arg)

            def launch():
                if self.grid:
                    return webdriver.Remote(command_executor=self.grid, options=opts)
                make = {"chrome": webdriver.Chrome, "edge": webdriver.Edge, "firefox": webdriver.Firefox}[name]
                if sys.platform != "win32":
                    return make(options=opts)
                self._job = _Job()
                return make(options=opts, service=self._job.service(
                    getattr(webdriver, f"{name.capitalize()}Service")))
            try:
                try:
                    self._d = launch()
                except WebDriverException:
                    if not sys.platform.startswith("linux") or self.grid or name == "firefox":
                        raise
                    # Linux CI machines and containers often cannot give the browser its sandbox or enough
                    # shared memory; try once more without them (only after the normal start failed).
                    opts.add_argument("--no-sandbox")
                    opts.add_argument("--disable-dev-shm-usage")
                    self._d = launch()
            except WebDriverException as e:
                self._close_job()
                self._close_proxy()
                raise DriverError(f"Could not open the website {self.url}: could not start {NAMES[name]}{where} "
                                  f"({self._first_line(e)})") from None
            except Exception as e:                      # e.g. the Grid address cannot be reached
                self._close_job()
                self._close_proxy()
                if not self.grid:
                    raise
                raise DriverError(f"Could not reach the Selenium Grid at {self.grid_shown} ({type(e).__name__}: "
                                  f"{self._first_line(e, 150)}). Is it running?") from None
            try:
                self._size_page()
                self._d.set_page_load_timeout(60)
                self._check_address(self.url)
                self._d.get(self.url)
                self._wait_loaded()
                self._check_landed()
                self._check_reached(self.url)
                self._collect_errors()
            except DriverError:
                self.stop()
                raise
            except WebDriverException as e:
                self.stop()
                raise DriverError(f"Could not open the website {self.url}: {self._first_line(e)}") from None
            except Exception as e:                      # e.g. the browser stopped answering (a timeout)
                self.stop()
                raise DriverError(f"Could not open the website {self.url}: the browser stopped answering "
                                  f"({self._first_line(e)})") from None
            caps = self._d.capabilities
            return {"platform": "Web", "browser": f"{NAMES[name]} {caps.get('browserVersion', '')} (Selenium"
                                                  f"{' Grid' if self.grid else ''})",
                    "screen": f"{self.width}x{self.height}", "url": self.url}

    def _first_line(self, e: Exception, most: int = 200) -> str:
        """The start of an error's text, for a message. Secrets are hidden first: cut in half they are not found."""
        return (mask_known(str(e), self.secret_values).splitlines() or [type(e).__name__])[0][:most]

    def stop(self) -> None:
        with self._lock:
            if self._job is not None:
                self._job.watch()
            if self._d is not None:
                # quit() reports success also when the driver program is gone (Ctrl+C ended it) and the browser is not
                service = getattr(self._d, "service", None)
                closed = service is None or service.process.poll() is None
                if closed:
                    try:
                        self._d.quit()
                    except Exception:
                        closed = False
                if not closed and self._job is None:     # Windows: the job decides
                    self.stop_problem = "The browser could not be closed and may still be open."
                self._d = None
            self._close_job()
            self._close_proxy()

    def _close_job(self) -> None:
        if self._job is not None:
            if not self._job.close():
                self.stop_problem = "The browser could not be closed and may still be open."
            self._job = None

    def _close_proxy(self) -> None:
        if self._proxy is not None:
            self._proxy.close()
            self._proxy = None

    def _blocked(self, url: str, why: str) -> None:
        self._errors.append(f"Blocked a request to {netpolicy._shown(url)}: {why}"[:300])

    # ------------------------------------------------------------------ helpers

    def _size_page(self) -> None:
        """Give the page area exactly the chosen size, so screenshots match Playwright's."""
        if self.browser_name != "firefox":      # Chrome and Edge, here or on a Grid: exact size, and their log
            self._d.execute("executeCdpCommand", {"cmd": "Emulation.setDeviceMetricsOverride", "params": {
                "width": self.width, "height": self.height, "deviceScaleFactor": 1, "mobile": False}})
            self._log = True
            return
        for _ in range(4):                      # Firefox: size the window around the page
            try:
                w, h = self._d.execute_script("return [window.innerWidth, window.innerHeight]")
                if (w, h) == (self.width, self.height):
                    return
                size = self._d.get_window_size()
                self._d.set_window_size(size["width"] + self.width - w, size["height"] + self.height - h)
            except Exception:
                return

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
        if href.startswith(("chrome-error://", "edge-error://", "about:neterror")):
            reason = ""
            try:
                reason = self._d.execute_script(
                    "const e = document.querySelector('.error-code'); return e ? e.textContent : ''") or ""
            except Exception:
                pass
            raise DriverError(f"Could not open the website {address}: the browser could not reach it"
                              + (f" ({reason.strip()})" if reason.strip() else "") + ".")

    def _collect_errors(self) -> None:
        if not self._log:
            try:
                self._errors.extend(str(x)[:300] for x in self._d.execute_script(_WATCH_JS) or [])
            except Exception:
                pass
            return
        try:
            entries = self._d.execute("getLog", {"type": "browser"})["value"] or []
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
            raise DriverError(f"The locator {loc} is not valid here: {self._first_line(e, 150)}") from None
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
            end, dropped = time.monotonic() + max(timeout, 1), False
            while True:
                el = self._find(loc, max(end - time.monotonic(), 0.1))
                try:
                    self._d.execute_script(_ARM_CLICK_JS, el)
                    el.click()
                    if self._click_arrived():
                        return
                    dropped = True
                except (ElementClickInterceptedException, ElementNotInteractableException,
                        StaleElementReferenceException):
                    dropped = False
                if time.monotonic() >= end:
                    if dropped:
                        raise DriverError(f"The browser did not take the tap on {loc}: the page received none of "
                                          f"the mouse events for {timeout:.0f}s (the browser may be too busy)")
                    raise ElementNotFound(loc, timeout) from None
                time.sleep(0.2)

    def _click_arrived(self) -> bool:
        """Whether the page received the click just sent. A browser that is busy (a slow CI machine) can drop the
        mouse events WebDriver sends without any error, so the tap silently does nothing. Only when the page saw
        none of them (no mousedown, no click) is the tap tried again, so a click is never done twice."""
        for _ in range(3):                         # the events are normally there at once; allow a little lag
            try:
                seen = self._d.execute_script("return window.__tbClick")
            except Exception:
                return True                        # the page is busy loading after the click: it arrived
            if seen is None or seen:               # None: a new page opened (the marker is gone)
                return True
            time.sleep(0.1)
        return False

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
            self._collect_errors()

    def hide_keyboard(self) -> None:
        pass                                                   # no on-screen keyboard in a desktop browser

    def _check_address(self, url: str) -> None:
        why = netpolicy.browser_problem(url)
        if why:
            raise DriverError(f"Could not open {netpolicy._shown(url)}: {why}")

    def _check_landed(self) -> None:
        """Where the browser ended up (after any redirects) must be allowed too; otherwise leave the page. (Every
        connection, redirect hops and background requests included, is already checked by the proxy; this gives a
        clear message. A Grid in local mode has no proxy: then this is the only check.)"""
        url = self._d.current_url or ""
        why = netpolicy.browser_problem(url, resolve=False)
        if why:
            try:
                self._d.get("about:blank")
            except Exception:
                pass
            raise DriverError(f"The website sent the browser to {netpolicy._shown(url)}, which is not allowed: {why}")

    def open(self, address: str) -> None:
        from selenium.common.exceptions import WebDriverException
        with self._lock:
            target = urljoin(self._d.current_url or self.url, address)
            self._check_address(target)
            try:
                self._d.get(target)
            except WebDriverException as e:
                raise DriverError(f"Could not open {address}: {self._first_line(e)}") from None
            self._wait_loaded()
            self._check_landed()
            self._check_reached(address)
            self._collect_errors()                     # Firefox and Grid: watch the new page too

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

    def run_js(self, script: str) -> None:
        with self._lock:
            self._d.execute_script(script)

    def eval_js(self, fn: str):
        """Call an async JavaScript function (source text) in the page and return its JSON result."""
        with self._lock:
            self._d.set_script_timeout(120)
            out = self._d.execute_async_script(
                "const done = arguments[arguments.length - 1];"
                f"Promise.resolve(({fn})()).then(r => done({{ok: r}}), e => done({{error: String(e)}}));")
        if isinstance(out, dict) and "error" in out:
            raise DriverError(f"script failed in the page: {out['error'][:300]}")
        return out.get("ok") if isinstance(out, dict) else out

    def current_url(self) -> str:
        with self._lock:
            return str(self._d.current_url)

    def swipe(self, direction: str = "up") -> None:
        with self._lock:
            self._d.execute_script("window.scrollBy(0, arguments[0])", 600 if direction == "up" else -600)
            time.sleep(0.3)
