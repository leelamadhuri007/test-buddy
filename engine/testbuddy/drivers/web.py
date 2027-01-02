"""Website driver: a real Chromium browser through Playwright (free, open source). Same actions as the Android
driver, so plans, the recorder, healing, the bug detective and visual comparison all work for websites.

Playwright's browser objects may only be used from the thread that created them, so every call runs on this
driver's own worker thread. That makes the driver safe to use from web requests and background runs.

Website "crash" evidence: uncaught JavaScript errors and server errors (HTTP 5xx) are collected per step.
Chromium by default; browser="firefox" uses Playwright's Firefox (python -m playwright install firefox) and
browser="webkit" Playwright's WebKit, the engine inside Safari (python -m playwright install webkit). With
device="iPhone 15" (any Playwright device name) the page gets that phone's screen size, pixel density, touch and
Safari's user agent, so a website shows its iPhone layout. That is an emulation on this computer: it is NOT Safari
on a real iPhone (no iOS, no real touch screen, no iOS keyboard), and reports say so.
Needs: pip install playwright  and  python -m playwright install chromium
"""
from __future__ import annotations

import json
import queue
import threading
from urllib.parse import urljoin

from .. import netpolicy
from ..hints import python
from ..locators import Locator
from . import DriverError, ElementNotFound

# Collects the visible elements of the page in the same format as an Android screen (see screen.py), so the
# recorder, healing and the bug detective can read websites too. Coordinates are screenshot pixels.
_SCREEN_JS = r"""
() => {
  const r = window.devicePixelRatio || 1, out = [], esc = s => s.replace(/&/g,'&amp;').replace(/"/g,'&quot;')
    .replace(/</g,'&lt;').replace(/>/g,'&gt;');
  const ownText = el => {
    const tag = el.tagName;
    if (['INPUT','TEXTAREA','SELECT','SCRIPT','STYLE','NOSCRIPT'].includes(tag)) return '';
    const leafish = el.children.length === 0 || ['BUTTON','A','LABEL','OPTION','H1','H2','H3','H4','LI','TD','TH',
      'SUMMARY'].includes(tag);
    if (!leafish) return '';
    const t = (el.innerText || '').trim().replace(/\s+/g, ' ');
    return t.length <= 80 ? t : '';
  };
  for (const el of document.querySelectorAll('body *')) {
    if (out.length >= 1500) break;
    const b = el.getBoundingClientRect();
    if (b.width < 1 || b.height < 1) continue;
    const st = getComputedStyle(el);
    if (st.visibility === 'hidden' || st.display === 'none' || Number(st.opacity) === 0) continue;
    const tag = el.tagName, type = (el.getAttribute('type') || '').toLowerCase();
    const id = el.id || '', testid = el.getAttribute('data-testid') || el.getAttribute('data-test') || '';
    const desc = el.getAttribute('aria-label') || el.getAttribute('placeholder') || el.getAttribute('title')
      || (tag === 'IMG' ? el.getAttribute('alt') || '' : '');
    const text = ownText(el);
    if (!id && !testid && !desc && !text) continue;
    const editable = (tag === 'INPUT' && !['checkbox','radio','submit','button','hidden','image','reset'].includes(type))
      || tag === 'TEXTAREA' || el.isContentEditable;
    const clickable = ['A','BUTTON','SELECT','OPTION','SUMMARY'].includes(tag) || tag === 'INPUT'
      || el.getAttribute('role') === 'button' || el.onclick !== null || st.cursor === 'pointer';
    const progress = tag === 'PROGRESS' || el.getAttribute('role') === 'progressbar' || el.getAttribute('aria-busy') === 'true';
    const cls = progress ? 'web.ProgressBar' : (editable ? 'web.EditText.' : 'web.') + tag.toLowerCase();
    out.push(`<node class="${cls}" resource-id="${esc(id)}" testid="${esc(testid)}" text="${esc(text)}" ` +
      `content-desc="${esc(desc)}" clickable="${clickable}" editable="${editable}" password="${type === 'password'}" ` +
      `bounds="[${Math.round(b.left*r)},${Math.round(b.top*r)}][${Math.round(b.right*r)},${Math.round(b.bottom*r)}]"/>`);
  }
  return `<hierarchy url="${esc(location.href)}">${out.join('')}</hierarchy>`;
}
"""


_NAMES = {"chromium": "Chromium", "firefox": "Firefox", "webkit": "WebKit"}


def _css_string(value: str) -> str:
    return json.dumps(value)          # valid as a CSS string literal for attribute selectors


# How a test browser is told to send everything through the checking proxy (netpolicy.EgressProxy):
# Chromium-based browsers would skip a proxy for this computer's own addresses, and WebRTC can send UDP around a
# proxy; both are switched off.
CHROMIUM_PROXY_ARGS = ("--proxy-bypass-list=<-loopback>", "--force-webrtc-ip-handling-policy=disable_non_proxied_udp")


def firefox_proxy_prefs(proxy_url: str) -> dict:
    from urllib.parse import urlsplit as _split
    p = _split(proxy_url)
    return {"network.proxy.type": 1, "network.proxy.http": p.hostname, "network.proxy.http_port": p.port,
            "network.proxy.ssl": p.hostname, "network.proxy.ssl_port": p.port,
            "network.proxy.allow_hijacking_localhost": True, "network.proxy.no_proxies_on": "",
            "network.proxy.share_proxy_settings": False, "media.peerconnection.ice.proxy_only": True}


class WebDriver:
    def __init__(self, url: str, viewport: str = "1280x800", headless: bool = True, browser: str = "chromium",
                 device: str = ""):
        self.url = url
        self.device = device
        try:
            w, h = (int(x) for x in viewport.lower().split("x"))
        except ValueError:
            w, h = 1280, 800
        self.viewport = {"width": w, "height": h}
        self.headless = headless
        self.browser_name = browser
        self._jobs: queue.Queue = queue.Queue()
        self._thread: threading.Thread | None = None
        self._pw = self._browser = self._page = None
        self._errors: list[str] = []
        self._proxy = None                       # netpolicy.EgressProxy: every page and request goes through it
        self.stop_problem = ""                   # what stop() may have left open

    # ------------------------------------------------------------------ worker thread

    def _worker(self) -> None:
        while True:
            job = self._jobs.get()
            if job is None:
                return
            fn, args, box, done = job
            try:
                box["value"] = fn(*args)
            except BaseException as e:                     # handed back to the caller's thread
                box["error"] = e
            done.set()

    def _run(self, fn, *args, timeout: float = 300):
        if self._thread is None:
            self._thread = threading.Thread(target=self._worker, daemon=True, name="web-driver")
            self._thread.start()
        box, done = {}, threading.Event()
        self._jobs.put((fn, args, box, done))
        if not done.wait(timeout):
            raise DriverError("The browser did not answer in time.")
        if "error" in box:
            raise box["error"]
        return box.get("value")

    # ------------------------------------------------------------------ session

    def start(self) -> dict:
        return self._run(self._start)

    def _start(self) -> dict:
        try:
            from playwright.sync_api import Error as PwError
            from playwright.sync_api import sync_playwright
        except ImportError:
            browser = "webkit" if self.device else self.browser_name      # an iPhone's browser is WebKit
            raise DriverError(f"Playwright is not installed: in the Test Buddy folder run  {python()} -m pip install playwright  then  "
                              f"{python()} -m playwright install {browser}") from None
        try:
            self._pw = sync_playwright().start()
            if self.device and self.device not in self._pw.devices:
                raise DriverError(f"'{self.device}' is not a device Playwright knows, e.g. iPhone 15 or iPhone 13.")
            profile = dict(self._pw.devices[self.device]) if self.device else {}
            if profile:
                self.browser_name = profile.pop("default_browser_type", self.browser_name)
                self.viewport = profile["viewport"]
            launcher = getattr(self._pw, self.browser_name)
            # Ctrl+C: Playwright's helper would close the browser and end itself; Test Buddy closes both, in order
            launch = {"headless": self.headless, "handle_sigint": False}
            # all browser traffic goes through the checking proxy, in local and hosted mode (see netpolicy)
            self._proxy = netpolicy.EgressProxy(blocked=self._blocked)
            launch["proxy"] = {"server": self._proxy.url, "bypass": ""}
            if self.browser_name == "chromium":
                launch["args"] = list(CHROMIUM_PROXY_ARGS)
            elif self.browser_name == "firefox":
                launch["firefox_user_prefs"] = firefox_proxy_prefs(self._proxy.url)
            self._browser = launcher.launch(**launch)
            ctx = self._browser.new_context(**profile) if profile else                 self._browser.new_context(viewport=self.viewport, device_scale_factor=1)
            self._page = ctx.new_page()
            self._page.on("pageerror", lambda e: self._errors.append(f"JavaScript error: {e}"[:300]))
            self._page.on("response", lambda r: r.status >= 500 and self._errors.append(
                f"Server error {r.status} for {r.request.method} {r.url}"[:300]))
            if netpolicy.hosted():                     # and each request the page starts gets a clear early refusal
                ctx.route("**/*", netpolicy.browser_guard(blocked=self._blocked))
            self._check_address(self.url)
            self._page.goto(self.url, wait_until="load", timeout=60000)
            self._check_landed()
        except PwError as e:
            msg = str(e).splitlines()[0]
            if "Executable doesn't exist" in str(e):
                msg = f"the browser is not installed: in the Test Buddy folder run  {python()} -m playwright install {self.browser_name}"
            elif "spawn" in msg:                       # e.g. Windows would not start the browser program
                msg = (f"this computer would not start Playwright's {self.browser_name.capitalize()} ({msg}). "
                       f"Use Chromium, or Selenium with an installed browser")
            raise DriverError(f"Could not open the website {self.url}: {msg}") from None
        info = {"platform": "Web", "browser": f"{_NAMES.get(self.browser_name, self.browser_name)} {self._browser.version}",
                "screen": f"{self.viewport['width']}x{self.viewport['height']}", "url": self.url}
        if self.device:
            info["device"] = self.device
            info["kind"] = f"{self.device} emulation in {_NAMES.get(self.browser_name, self.browser_name)} (not a real phone)"
        return info

    def _blocked(self, url: str, why: str) -> None:
        self._errors.append(f"Blocked a request to {netpolicy._shown(url)}: {why}"[:300])

    def _check_address(self, url: str) -> None:
        why = netpolicy.browser_problem(url)
        if why:
            raise DriverError(f"Could not open {netpolicy._shown(url)}: {why}")

    def _check_landed(self) -> None:
        """Where the browser ended up (after any redirects) must be allowed too; otherwise leave the page."""
        why = netpolicy.browser_problem(self._page.url, resolve=False)
        if why:
            landed = netpolicy._shown(self._page.url)
            try:
                self._page.goto("about:blank")
            except Exception:
                pass
            raise DriverError(f"The website sent the browser to {landed}, which is not allowed: {why}")

    def stop(self) -> None:
        if self._thread is None:
            return

        def _stop():
            for thing in (self._browser, self._pw):
                try:
                    if thing is self._pw and thing:
                        thing.stop()
                    elif thing:
                        thing.close()
                except Exception:
                    self.stop_problem = "The browser could not be closed and may still be open."
            self._browser = self._pw = self._page = None
            if self._proxy:
                self._proxy.close()
                self._proxy = None
        try:
            self._run(_stop, timeout=60)
        finally:
            self._jobs.put(None)
            self._thread = None

    # ------------------------------------------------------------------ elements

    def _locator(self, loc: Locator):
        p, v = self._page, loc.value
        if loc.kind == "id":
            base = p.locator(f"[id={_css_string(v)}]")
        elif loc.kind == "testid":
            base = p.locator(f"[data-testid={_css_string(v)}], [data-test={_css_string(v)}]")
        elif loc.kind == "text":
            base = p.get_by_text(v, exact=True)
        elif loc.kind == "textcontains":
            base = p.get_by_text(v)
        elif loc.kind == "desc":
            s = _css_string(v)
            base = p.locator(f"[aria-label={s}], [placeholder={s}], [title={s}], img[alt={s}]")
        elif loc.kind == "css":
            base = p.locator(v)
        else:
            base = p.locator(f"xpath={v}")
        return base.filter(visible=True).nth(loc.index - 1)

    def _find(self, loc: Locator, timeout: float):
        from playwright.sync_api import Error as PwError
        el = self._locator(loc)
        try:
            el.wait_for(state="visible", timeout=max(timeout, 0.1) * 1000)
        except PwError as e:
            if "Timeout" in str(e) or "timeout" in str(e):
                raise ElementNotFound(loc, timeout) from None
            raise DriverError(f"The locator {loc} is not valid here: {str(e).splitlines()[0]}") from None
        return el

    def tap(self, loc: Locator, timeout: float) -> None:
        if self.device:                                        # a phone: a finger tap, not a mouse click
            self._run(lambda: self._find(loc, timeout).tap(timeout=max(timeout, 1) * 1000))
        else:
            self._run(lambda: self._find(loc, timeout).click(timeout=max(timeout, 1) * 1000))

    def type(self, loc: Locator, text: str, timeout: float) -> None:
        self._run(lambda: self._find(loc, timeout).fill(text, timeout=max(timeout, 1) * 1000))

    def text_of(self, loc: Locator, timeout: float) -> str:
        def _text():
            el = self._find(loc, timeout)
            tag = el.evaluate("e => e.tagName")
            if tag in ("INPUT", "TEXTAREA", "SELECT"):
                return el.input_value()
            return " ".join((el.inner_text() or "").split())
        return str(self._run(_text) or "")

    def is_shown(self, loc: Locator, timeout: float) -> bool:
        def _shown():
            try:
                self._find(loc, timeout)
                return True
            except ElementNotFound:
                return False
        return bool(self._run(_shown))

    def scroll_to(self, text: str, timeout: float) -> None:
        def _scroll():
            from playwright.sync_api import Error as PwError
            el = self._page.get_by_text(text, exact=True).filter(visible=True).first
            try:
                el.scroll_into_view_if_needed(timeout=max(timeout, 0.1) * 1000)
            except PwError:
                raise ElementNotFound(Locator("text", text), timeout) from None
        self._run(_scroll)

    def back(self) -> None:
        self._run(lambda: self._page.go_back(wait_until="load"))

    def hide_keyboard(self) -> None:
        pass                                                   # no on-screen keyboard in a desktop browser

    def open(self, address: str) -> None:
        def _open():
            from playwright.sync_api import Error as PwError
            target = urljoin(self._page.url or self.url, address)
            self._check_address(target)
            try:
                self._page.goto(target, wait_until="load", timeout=60000)
            except PwError as e:
                raise DriverError(f"Could not open {address}: {str(e).splitlines()[0]}") from None
            self._check_landed()
        self._run(_open)

    def press(self, key: str) -> None:
        self._run(lambda: self._page.keyboard.press(key))

    def screenshot(self) -> bytes:
        return self._run(lambda: self._page.screenshot(type="png"))

    def page_source(self) -> str:
        return str(self._run(lambda: self._page.evaluate(_SCREEN_JS)))

    # ------------------------------------------------------------------ extras used by runner / recorder

    def settle(self, max_wait: float = 3.0) -> None:
        def _settle():
            try:
                self._page.wait_for_load_state("networkidle", timeout=max_wait * 1000)
            except Exception:
                pass
        self._run(_settle)

    def foreground_app(self) -> str:
        return ""                                               # not meaningful for websites

    def page_errors(self) -> list[str]:
        def _take():
            out, self._errors[:] = list(self._errors), []
            return out
        return self._run(_take)

    def current_url(self) -> str:
        return str(self._run(lambda: self._page.url))

    def run_js(self, script: str) -> None:
        """Run a script in the page (e.g. load axe-core). Not subject to the page's content security policy."""
        self._run(lambda: self._page.evaluate(script))

    def eval_js(self, fn: str):
        """Call an async JavaScript function (source text) in the page and return its JSON result."""
        return self._run(lambda: self._page.evaluate(fn), timeout=120)

    def swipe(self, direction: str = "up") -> None:
        dy = 600 if direction == "up" else -600
        if self.device:                                        # phones have no mouse wheel: scroll the page
            self._run(lambda: (self._page.evaluate(f"window.scrollBy(0, {dy})"), self._page.wait_for_timeout(300)))
        else:
            self._run(lambda: (self._page.mouse.wheel(0, dy), self._page.wait_for_timeout(300)))
