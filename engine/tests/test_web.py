"""Website testing: plans, locators, and real runs in a headless browser against the local Buddy Shop demo.
The browser tests are skipped when Playwright or its Chromium browser is not installed."""
import ctypes
import importlib.util
import json
import os
import shutil
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

from testbuddy.doctor import selenium_check, web_check
from testbuddy.locators import LocatorError, android_strategy, parse_locator
from testbuddy.plan import PlanError, plan_from_dict
from testbuddy.screen import best_locator, parse

EXAMPLES = Path(__file__).resolve().parents[1] / "examples"
BROWSER = web_check()["ok"] is True
SELENIUM = selenium_check()
SELENIUM_BROWSERS = SELENIUM["detail"] if SELENIUM["ok"] else ""


ONE = [{"action": "check", "target": "testid=cart-count"}]


def web_plan(steps, url="http://127.0.0.1:1/demo-shop/"):
    return plan_from_dict({"name": "w", "platform": "web", "app": {"url": url}, "steps": steps})


class WebPlanTests(unittest.TestCase):
    def test_web_plan_needs_url(self):
        with self.assertRaises(PlanError) as e:
            plan_from_dict({"name": "w", "platform": "web", "steps": [{"action": "back"}]})
        self.assertIn("url", str(e.exception))

    def test_open_and_press_only_for_websites(self):
        with self.assertRaises(PlanError) as e:
            plan_from_dict({"name": "a", "steps": [{"action": "press", "value": "Enter"}]})
        self.assertIn("only for websites", str(e.exception))
        p = web_plan([{"action": "open", "value": "#/cart"}, {"action": "press", "value": "Enter"}])
        self.assertEqual((p.platform, p.steps[0].summary()), ("web", "Open #/cart"))

    def test_css_and_testid_locators(self):
        self.assertEqual(str(parse_locator("css=.card > a|2")), "css=.card > a|2")
        self.assertEqual(parse_locator("testid=cart-count").kind, "testid")
        with self.assertRaises(LocatorError):
            android_strategy(parse_locator("css=.x"), "pkg")
        with self.assertRaises(PlanError):
            plan_from_dict({"name": "a", "steps": [{"action": "tap", "target": "css=.x"}]})

    def test_unknown_platform(self):
        with self.assertRaises(PlanError):
            plan_from_dict({"name": "a", "platform": "ios", "steps": [{"action": "back"}]})

    def test_example_plans_are_valid(self):
        from testbuddy.plan import load_plan
        for name in ("web-demo-cart.json", "web-demo-broken-mug.json"):
            self.assertEqual(load_plan(EXAMPLES / name).platform, "web")

    def test_testid_is_preferred_locator(self):
        xml = ('<hierarchy><node class="web.span" resource-id="" testid="cart-count" text="0" content-desc="" '
               'clickable="false" editable="false" password="false" bounds="[0,0][10,10]"/>'
               '<node class="web.EditText.input" resource-id="password" testid="" text="" content-desc="Password" '
               'clickable="true" editable="true" password="true" bounds="[0,20][10,30]"/></hierarchy>')
        els = parse(xml)
        self.assertEqual(best_locator(els[0], els, ""), "testid=cart-count")
        self.assertTrue(els[1].editable and els[1].password)


@unittest.skipUnless(BROWSER, "Playwright with Chromium is not installed")
class WebRunTests(unittest.TestCase):
    engine, browser = "playwright", "chrome"

    def make_driver(self, plan):
        from testbuddy.drivers import driver_for
        return driver_for(plan, web_engine=self.engine, browser=self.browser)

    @classmethod
    def setUpClass(cls):
        from testbuddy.demo_site import start
        cls.server, cls.url = start()

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()

    def setUp(self):
        self.out = tempfile.mkdtemp()

    def tearDown(self):
        shutil.rmtree(self.out, ignore_errors=True)

    def run_steps(self, steps, timeout=3):
        from testbuddy.runner import run_plan
        plan = web_plan(steps, self.url)
        return run_plan(plan, self.make_driver(plan), out_root=self.out, timeout=timeout, approve=lambda s, why: False)

    def test_demo_cart_plan_passes(self):
        from testbuddy.plan import load_plan
        from testbuddy.runner import run_plan
        plan = load_plan(EXAMPLES / "web-demo-cart.json")
        plan.url = self.url
        os.environ["TB_WEB_PASSWORD"] = "buddy123"
        os.environ["TB_PLAN_VARIABLES"] = "TB_WEB_PASSWORD"
        try:
            r = run_plan(plan, self.make_driver(plan), out_root=self.out, timeout=10 if os.environ.get("CI") else 5)   # GitHub's machines can be slow
        finally:
            del os.environ["TB_WEB_PASSWORD"], os.environ["TB_PLAN_VARIABLES"]
        self.assertEqual(r.status, "PASSED", r.message)
        self.assertEqual(r.device["platform"], "Web")
        results = (Path(r.folder) / "results.json").read_text(encoding="utf-8")
        self.assertNotIn("buddy123", results)

    def test_javascript_error_is_diagnosed_as_app_bug(self):
        r = self.run_steps([{"action": "tap", "target": "id=add-4"},
                            {"action": "check", "target": "testid=cart-count", "value": "1"}])
        self.assertEqual(r.status, "FAILED")
        self.assertIn("JavaScript error", r.steps[0].page_errors[0])
        self.assertEqual(r.diagnosis["category"], "APP_BUG")
        from testbuddy.bugreport import bug_report
        self.assertIn("## Website errors", bug_report(r))

    def test_server_error_is_recorded(self):
        r = self.run_steps([{"action": "tap", "target": "text=Desk Lamp"},
                            {"action": "tap", "target": "id=check-stock"},
                            {"action": "check", "target": "id=stock-result", "value": "In stock"}])
        self.assertEqual(r.status, "FAILED")
        errors = [e for s in r.steps for e in s.page_errors]
        self.assertTrue(any("Server error 500" in e for e in errors), errors)
        self.assertEqual(r.diagnosis["category"], "APP_BUG")

    def test_renamed_element_gets_heal_suggestion(self):
        r = self.run_steps([{"action": "tap", "target": "text=Bike Light"},
                            {"action": "tap", "target": "id=add-to-basket"}], timeout=1)
        self.assertEqual(r.status, "FAILED")
        fixes = [s.get("fix", {}).get("target") for s in r.diagnosis["suggestions"]]
        self.assertIn("id=add-to-cart", fixes)

    def test_open_press_back_and_password_never_read(self):
        from testbuddy.locators import parse_locator as L
        d = self.make_driver(web_plan([{"action": "back"}], self.url))
        try:
            d.start()
            d.open("#/login")
            d.type(L("id=password"), "secret-value", 3)
            d.press("Tab")
            source = d.page_source()
            self.assertNotIn("secret-value", source)
            pw = [e for e in parse(source) if e.rid == "password"][0]
            self.assertTrue(pw.password and pw.editable)
            d.back()
            self.assertTrue(d.is_shown(L("text=Products"), 3))
            self.assertTrue(d.screenshot().startswith(b"\x89PNG"))
        finally:
            d.stop()

    def test_missing_website_is_environment_problem(self):
        from testbuddy.runner import run_plan
        plan = web_plan([{"action": "back"}], "http://127.0.0.1:9/nothing/")
        r = run_plan(plan, self.make_driver(plan), out_root=self.out, timeout=1)
        self.assertEqual(r.status, "ERROR")
        self.assertEqual(r.diagnosis["category"], "ENVIRONMENT")
        self.assertIn("website", r.diagnosis["title"])


@unittest.skipUnless("Chrome" in SELENIUM_BROWSERS, "Selenium with Chrome is not available")
class SeleniumChromeRunTests(WebRunTests):
    engine, browser = "selenium", "chrome"


@unittest.skipUnless("Edge" in SELENIUM_BROWSERS, "Selenium with Edge is not available")
@unittest.skipIf(sys.platform.startswith("linux") and os.environ.get("CI"),
                 "Edge on GitHub's Linux machines starts but then stops answering; Edge is tested on Windows")
class SeleniumEdgeRunTests(WebRunTests):
    engine, browser = "selenium", "edge"


class PlaywrightFirefoxRunTests(WebRunTests):
    """Playwright's own Firefox. Skipped (with the reason) where it is not installed or will not start."""
    engine, browser = "playwright", "firefox"

    @classmethod
    def setUpClass(cls):
        try:
            from playwright.sync_api import sync_playwright
            with sync_playwright() as p:
                p.firefox.launch().close()
        except Exception as e:
            raise unittest.SkipTest(f"Playwright's Firefox does not start here: {str(e).splitlines()[0][:120]}")
        super().setUpClass()


@unittest.skipUnless("Firefox" in SELENIUM_BROWSERS, "Selenium with Firefox is not available")
class SeleniumFirefoxRunTests(WebRunTests):
    engine, browser = "selenium", "firefox"


@unittest.skipUnless(os.environ.get("TB_TEST_GRID"), "no Selenium Grid given (set TB_TEST_GRID=http://host:4444)")
class SeleniumGridRunTests(WebRunTests):
    """The browser runs on a Selenium Grid (CI starts one; locally: set TB_TEST_GRID)."""
    engine, browser = "selenium", "chrome"

    def make_driver(self, plan):
        from testbuddy.drivers import driver_for
        return driver_for(plan, web_engine="selenium", browser="chrome", grid=os.environ["TB_TEST_GRID"])

    def test_grid_is_named_in_the_result(self):
        from testbuddy.runner import run_plan
        r = run_plan(web_plan([{"action": "check", "target": "testid=cart-count"}], self.url),
                     self.make_driver(web_plan(ONE, self.url)), out_root=self.out, timeout=5)
        self.assertEqual(r.status, "PASSED", r.message)
        self.assertIn("Selenium Grid", r.device["browser"])


class GridProblemTests(unittest.TestCase):
    def test_grid_not_running_is_a_setup_problem(self):
        from testbuddy.drivers import DriverError, driver_for
        d = driver_for(web_plan(ONE), web_engine="selenium", grid="http://127.0.0.1:9")
        with self.assertRaises(DriverError) as e:
            d.start()
        self.assertIn("Selenium Grid at http://127.0.0.1:9", str(e.exception))

    def test_playwright_browser_choice(self):
        from testbuddy.drivers import driver_for
        self.assertEqual(driver_for(web_plan(ONE), browser="firefox").browser_name, "firefox")
        self.assertEqual(driver_for(web_plan(ONE), browser="chrome").browser_name, "chromium")
        self.assertEqual(driver_for(web_plan(ONE), web_engine="selenium", browser="firefox").browser_name, "firefox")


@unittest.skipUnless("Chrome" in SELENIUM_BROWSERS, "Selenium with Chrome is not available")
class SeleniumDroppedClickTests(unittest.TestCase):
    """A busy browser (a slow CI machine) can drop the mouse events of a click without any error, so the tap did
    nothing and the next step failed ("id=product-title is not on the screen"). Chrome's Input.setIgnoreInputEvents
    drops them the same way, on purpose, so the case is the same on every machine."""

    @classmethod
    def setUpClass(cls):
        from testbuddy.demo_site import start
        cls.server, cls.url = start()

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()

    def setUp(self):
        from testbuddy.drivers.selenium_web import SeleniumWebDriver
        self.d = SeleniumWebDriver(self.url)
        self.d.start()
        self.addCleanup(self.d.stop)

    def ignore_input(self, ignore: bool) -> None:
        self.d._d.execute("executeCdpCommand", {"cmd": "Input.setIgnoreInputEvents", "params": {"ignore": ignore}})

    def drop_clicks_for(self, seconds: float) -> None:
        import threading
        self.ignore_input(True)
        timer = threading.Timer(seconds, self.ignore_input, (False,))
        timer.start()
        self.addCleanup(timer.cancel)

    def test_a_dropped_click_is_sent_again(self):
        from testbuddy.locators import Locator
        self.drop_clicks_for(1.0)
        self.d.tap(Locator("text", "Trail Backpack"), 10)
        self.assertEqual(self.d.text_of(Locator("id", "product-title"), 5), "Trail Backpack")

    def test_a_click_that_arrived_is_not_sent_twice(self):
        from testbuddy.locators import Locator
        self.d.open("#/product/1")
        self.d.tap(Locator("id", "add-to-cart"), 5)                # arrives at once
        self.drop_clicks_for(1.0)
        self.d.tap(Locator("id", "add-to-cart"), 10)               # first try dropped, then sent once more
        self.assertEqual(self.d.text_of(Locator("testid", "cart-count"), 5), "2")

    def test_clicks_dropped_the_whole_time_are_a_device_problem(self):
        from testbuddy.drivers import DriverError
        from testbuddy.locators import Locator
        self.drop_clicks_for(3.0)              # longer than the tap may take (a dropped click waits until then)
        with self.assertRaises(DriverError) as e:
            self.d.tap(Locator("text", "Trail Backpack"), 1)
        self.assertIn("did not take the tap on text=Trail Backpack", str(e.exception))
        self.assertEqual(self.d.current_url(), self.url)                 # never opened the product page


LEAK_CHECK_OFF = {"profile.password_manager_leak_detection": False}


@unittest.skipUnless(importlib.util.find_spec("selenium"), "Selenium is not installed")
class SeleniumPasswordCheckOptionsTests(unittest.TestCase):
    """Chrome's breached-password check is off in the test browser, and nothing else changes. No browser is started."""

    def options_for(self, browser, grid=""):
        """The options Test Buddy starts this browser with."""
        from selenium.common.exceptions import WebDriverException
        from testbuddy.drivers import DriverError
        from testbuddy.drivers.selenium_web import SeleniumWebDriver
        launcher = "Remote" if grid else browser.capitalize()
        with mock.patch(f"selenium.webdriver.{launcher}", side_effect=WebDriverException("not started")) as launch:
            with self.assertRaises(DriverError):
                SeleniumWebDriver("http://127.0.0.1:1/", browser=browser, grid=grid).start()
        return launch.call_args_list[0].kwargs["options"]

    def test_chrome_has_only_this_setting(self):
        self.assertEqual(self.options_for("chrome").experimental_options, {"prefs": LEAK_CHECK_OFF})

    def test_chrome_on_a_grid_has_it_too(self):
        opts = self.options_for("chrome", grid="http://127.0.0.1:9")
        self.assertEqual(opts.experimental_options, {"prefs": LEAK_CHECK_OFF})

    def test_edge_and_firefox_are_unchanged(self):
        self.assertEqual(self.options_for("edge").experimental_options, {})
        self.assertNotIn("password_manager_leak_detection", str(self.options_for("firefox").to_capabilities()))

    def test_the_other_chrome_options_are_still_there(self):
        chrome, edge = self.options_for("chrome"), self.options_for("edge")
        self.assertEqual(chrome.to_capabilities()["goog:loggingPrefs"], {"browser": "ALL"})
        for arg in ("--headless=new", "--window-size=1280,920", "--proxy-bypass-list=<-loopback>",
                    "--disable-background-networking", "--disable-sync", "--no-first-run"):
            self.assertIn(arg, chrome.arguments)
        self.assertTrue(any(a.startswith("--proxy-server=http://127.0.0.1:") for a in chrome.arguments))

        def without_port(opts):                # each start has its own proxy port
            return [a.split("=")[0] if a.startswith("--proxy-server=") else a for a in opts.arguments]
        self.assertEqual(without_port(chrome), without_port(edge))         # the same list for both, as before

    def test_no_profile_of_the_user_is_opened(self):
        for grid in ("", "http://127.0.0.1:9"):
            for arg in self.options_for("chrome", grid=grid).arguments:
                self.assertNotRegex(arg, r"^--(user-data-dir|profile-directory)")


def windows_administrator() -> bool:
    return sys.platform == "win32" and bool(ctypes.windll.shell32.IsUserAnAdmin())


def chrome_temp_folder() -> Path:
    """The one folder in which Chrome makes its temporary profiles: the user's own folder for temporary files, or
    Windows' protected one for an administrator (as on GitHub's Windows machines)."""
    if windows_administrator():
        return Path(os.environ["SystemRoot"]) / "SystemTemp"
    return Path(tempfile.gettempdir())


def temporary_profile(test, folder) -> Path:
    """Chrome's profile folder, after checking that it is a temporary one."""
    profile, temp = Path(folder).resolve(), chrome_temp_folder().resolve()
    test.assertIn(temp, profile.parents,                                       # not the user's own Chrome
                  f"Chrome's profile is {profile}, which is not inside {temp} (administrator: {windows_administrator()})")
    return profile


class TemporaryProfileTests(unittest.TestCase):
    """Which profile folders temporary_profile accepts. No browser is started and no profile is opened."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        home = Path(tmp.name).resolve()
        self.user_temp, self.system_temp = home / "Local" / "Temp", home / "Windows" / "SystemTemp"
        self.refused = [home / "Local" / "Google" / "Chrome" / "User Data",            # the user's own Chrome
                        home / "Windows", home / "Windows" / "SystemTemp2" / "scoped_dir1"]
        self.refused += [temp / ".." / "scoped_dir1" for temp in (self.user_temp, self.system_temp)]
        for patch in (mock.patch.dict(os.environ, {"SystemRoot": str(home / "Windows")}),
                      mock.patch.object(tempfile, "tempdir", str(self.user_temp))):
            patch.start()
            self.addCleanup(patch.stop)

    def check(self, administrator, good, other):
        with mock.patch(f"{__name__}.windows_administrator", return_value=administrator):
            self.assertEqual(temporary_profile(self, good / "scoped_dir1"), good / "scoped_dir1")
            for folder in (good, other, other / "scoped_dir1", *self.refused):
                with self.subTest(folder), self.assertRaises(AssertionError) as e:
                    temporary_profile(self, folder)
                self.assertIn(f"Chrome's profile is {folder.resolve()}, which is not inside {good} "
                              f"(administrator: {administrator})", str(e.exception))

    def test_only_the_users_temporary_folder(self):
        self.check(False, self.user_temp, self.system_temp)

    def test_only_the_system_one_for_an_administrator(self):
        self.check(True, self.system_temp, self.user_temp)


@unittest.skipUnless("Chrome" in SELENIUM_BROWSERS, "Selenium with Chrome is not available")
class SeleniumPasswordCheckTests(unittest.TestCase):
    """The same in a real Chrome. Every connection that is not to this computer is refused, so Google is never reached."""

    @classmethod
    def setUpClass(cls):
        from testbuddy.demo_site import start
        cls.server, cls.url = start()

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()

    def setUp(self):
        from testbuddy import netpolicy
        from testbuddy.drivers.selenium_web import SeleniumWebDriver
        self.hosts = []
        real = netpolicy._connect_checked

        def this_computer_only(host, *args, **kwargs):
            self.hosts.append(host)
            if host != "127.0.0.1":
                raise netpolicy.NetworkPolicyError("refused by the test")
            return real(host, *args, **kwargs)
        patch = mock.patch.object(netpolicy, "_connect_checked", this_computer_only)
        patch.start()
        self.addCleanup(patch.stop)
        self.d = SeleniumWebDriver(self.url)
        self.d.start()
        self.addCleanup(self.d.stop)

    def test_set_in_a_temporary_profile(self):
        profile = temporary_profile(self, self.d._d.capabilities["chrome"]["userDataDir"])
        prefs = json.loads((profile / "Default" / "Preferences").read_text(encoding="utf-8"))
        self.assertIs(prefs["profile"]["password_manager_leak_detection"], False)

    def test_login_does_not_ask_google_about_the_password(self):
        from testbuddy.locators import Locator
        self.d.tap(Locator("id", "login-link"), 10)
        self.d.type(Locator("desc", "you@example.com"), "demo@example.com", 10)
        self.d.type(Locator("id", "password"), "buddy123", 10)
        self.d.tap(Locator("id", "login-button"), 10)
        self.assertEqual(self.d.text_of(Locator("id", "welcome"), 10), "Hi, demo")
        time.sleep(2)                          # with the check on, Chrome asks within half a second of the login
        self.assertEqual([h for h in self.hosts if "leakcheck" in h], [])
        self.d.tap(Locator("text", "Trail Backpack"), 10)
        self.assertEqual(self.d.text_of(Locator("id", "product-title"), 10), "Trail Backpack")


class SeleniumHelperTests(unittest.TestCase):
    def test_xpath_text_with_quotes(self):
        from testbuddy.drivers.selenium_web import _xpath_literal
        self.assertEqual(_xpath_literal("Bob's"), "\"Bob's\"")
        self.assertEqual(_xpath_literal("a'b\"c"), "concat('a', \"'\", 'b\"c')")

    def test_engine_choice(self):
        from testbuddy.drivers import driver_for
        from testbuddy.drivers.selenium_web import SeleniumWebDriver
        from testbuddy.drivers.web import WebDriver
        plan = web_plan([{"action": "back"}])
        self.assertIsInstance(driver_for(plan), WebDriver)
        d = driver_for(plan, web_engine="selenium", browser="edge")
        self.assertIsInstance(d, SeleniumWebDriver)
        self.assertEqual(d.browser_name, "edge")


if __name__ == "__main__":
    unittest.main()
