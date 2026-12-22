"""Stage 14: iPhone apps (Appium XCUITest) and iPhone-sized websites (Playwright WebKit).

There is no Mac here, so iPhone apps run against drivers.fake_xcuitest: a fake Appium XCUITest server playing a
made-up shop. It proves Test Buddy's side (what is sent to Appium, how answers are read, plans, reports, healing,
accessibility). It does NOT prove a real iPhone or simulator; GitHub's macOS job (.github/workflows/ios.yml) does
the simulator part."""
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from testbuddy.drivers import DriverError, driver_for
from testbuddy.drivers.fake_xcuitest import FakeXCUITestServer, predicate_matches
from testbuddy.drivers.ios import IOSDriver
from testbuddy.heal import suggest
from testbuddy.locators import LocatorError, android_strategy, ios_strategy, parse_locator, predicate_string
from testbuddy.plan import PlanError, plan_from_dict
from testbuddy.quality import android_accessibility
from testbuddy.report import write_report
from testbuddy.runner import FAILED, PASSED, run_plan
from testbuddy.screen import best_locator, element_at, locator_matches, parse

SHOP = {"start": "login", "bundle_id": "com.example.shop", "screens": {
    "login": {"nav": "Log in", "elements": [
        {"type": "StaticText", "label": "Welcome back"},
        {"type": "TextField", "name": "email", "placeholder": "Email"},
        {"type": "SecureTextField", "name": "password", "placeholder": "Password"},
        {"type": "Button", "name": "login-btn", "label": "Log In", "goto": "products"}]},
    "products": {"nav": "Products", "back": "login", "on_swipe": {"left": "cart"}, "elements": [
        {"type": "StaticText", "name": "title", "label": "Products"},
        {"type": "Button", "name": "add-1", "label": "Add To Cart", "sets": {"badge": "1"}},
        {"type": "StaticText", "name": "badge", "label": "0"},
        {"type": "Cell", "name": "row-1", "label": "Sauce Labs Backpack", "on": {"touchAndHold": "details"}},
        {"type": "Button", "name": "crash", "label": "Crash the app", "crash": True}]},
    "details": {"nav": "Details", "back": "products", "elements": [
        {"type": "StaticText", "name": "details-title", "label": "Backpack details"}]},
    "cart": {"elements": [{"type": "StaticText", "name": "cart-title", "label": "Your cart"}]}}}

LOGIN = [{"action": "type", "target": "id=email", "value": "bob@example.com"},
         {"action": "type", "target": "id=password", "value": "env:TB_DEMO_PASSWORD"},
         {"action": "hide_keyboard"},
         {"action": "tap", "target": "text=Log In"}]


def ios_plan(steps, **app):
    return plan_from_dict({"name": "iPhone test", "platform": "ios",
                           "app": app or {"bundle_id": "com.example.shop"}, "steps": steps})


class LocatorTests(unittest.TestCase):
    def test_ios_strategies(self):
        self.assertEqual(ios_strategy(parse_locator("id=login-btn")), ("accessibility id", "login-btn"))
        self.assertEqual(ios_strategy(parse_locator("text=Log In")),
                         ("-ios predicate string", 'label == "Log In" OR value == "Log In"'))
        self.assertEqual(ios_strategy(parse_locator("textcontains=Back")),
                         ("-ios predicate string", 'label CONTAINS "Back" OR value CONTAINS "Back"'))
        self.assertEqual(ios_strategy(parse_locator("desc=Menu")), ("-ios predicate string", 'label == "Menu"'))
        self.assertEqual(ios_strategy(parse_locator('predicate=type == "XCUIElementTypeButton"|2')),
                         ("-ios predicate string", 'type == "XCUIElementTypeButton"'))
        self.assertEqual(ios_strategy(parse_locator("chain=**/XCUIElementTypeCell[1]")),
                         ("-ios class chain", "**/XCUIElementTypeCell[1]"))
        self.assertEqual(ios_strategy(parse_locator("xpath=//XCUIElementTypeButton")),
                         ("xpath", "//XCUIElementTypeButton"))

    def test_quotes_and_backslashes_are_escaped(self):
        self.assertEqual(predicate_string('say "hi" \\ ok'), '"say \\"hi\\" \\\\ ok"')
        self.assertTrue(predicate_matches(ios_strategy(parse_locator('text=say "hi"'))[1],
                                          {"label": 'say "hi"', "value": ""}))

    def test_platform_only_locators(self):
        with self.assertRaisesRegex(LocatorError, "iPhone apps"):
            android_strategy(parse_locator("predicate=label == 'x'"), "com.app")
        with self.assertRaisesRegex(LocatorError, "websites"):
            ios_strategy(parse_locator("css=.x"))
        with self.assertRaisesRegex(LocatorError, "APIs"):
            ios_strategy(parse_locator("json=a.b"))


class PlanTests(unittest.TestCase):
    def test_ios_plan(self):
        p = ios_plan(LOGIN + [{"action": "swipe", "value": "left"},
                              {"action": "long_press", "target": "id=row-1"},
                              {"action": "check", "target": 'predicate=label BEGINSWITH "Your"'}])
        self.assertEqual((p.platform, p.app_package), ("ios", "com.example.shop"))
        p = ios_plan(LOGIN, path="/apps/Shop.app")
        self.assertEqual(p.app_path, "/apps/Shop.app")

    def test_ios_plan_problems(self):
        with self.assertRaisesRegex(PlanError, "bundle_id"):
            ios_plan(LOGIN, url="https://x")
        with self.assertRaisesRegex(PlanError, "not a 'package'"):
            ios_plan(LOGIN, package="com.x")
        with self.assertRaisesRegex(PlanError, "only work for websites"):
            ios_plan([{"action": "tap", "target": "css=.btn"}])
        with self.assertRaisesRegex(PlanError, "only for websites"):
            ios_plan([{"action": "open", "value": "/x"}])
        with self.assertRaisesRegex(PlanError, "only work for iPhone apps"):
            plan_from_dict({"name": "a", "app": {"package": "com.x"},
                            "steps": [{"action": "tap", "target": "chain=**/XCUIElementTypeButton"}]})
        with self.assertRaisesRegex(PlanError, "Android and iPhone"):
            plan_from_dict({"name": "w", "platform": "web", "app": {"url": "https://x"},
                            "steps": [{"action": "swipe", "value": "up"}]})


SOURCE = """<?xml version="1.0" encoding="UTF-8"?><AppiumAUT>
<XCUIElementTypeApplication type="XCUIElementTypeApplication" name="Shop" label="Shop" x="0" y="0" width="390" height="844">
<XCUIElementTypeWindow type="XCUIElementTypeWindow" x="0" y="0" width="390" height="844">
<XCUIElementTypeOther type="XCUIElementTypeOther" x="0" y="0" width="390" height="844">
<XCUIElementTypeButton type="XCUIElementTypeButton" name="login-btn" label="Log In" enabled="true" visible="true" x="20" y="400" width="350" height="44"/>
<XCUIElementTypeButton type="XCUIElementTypeButton" name="Log In" label="Log In" enabled="true" visible="true" x="20" y="460" width="350" height="44"/>
<XCUIElementTypeTextField type="XCUIElementTypeTextField" name="email" label="" value="bob@example.com" placeholderValue="Email" enabled="true" visible="true" x="20" y="200" width="350" height="44"/>
<XCUIElementTypeSecureTextField type="XCUIElementTypeSecureTextField" name="password" label="" value="••••••" placeholderValue="Password" enabled="true" visible="true" x="20" y="260" width="350" height="44"/>
<XCUIElementTypeStaticText type="XCUIElementTypeStaticText" name="Hidden" label="Hidden" visible="false" x="0" y="0" width="10" height="10"/>
<XCUIElementTypeButton type="XCUIElementTypeButton" name="" label="" enabled="true" visible="true" x="340" y="50" width="30" height="30"/>
</XCUIElementTypeOther></XCUIElementTypeWindow></XCUIElementTypeApplication></AppiumAUT>"""


class ScreenTests(unittest.TestCase):
    def test_parse_ios_source(self):
        els = parse(SOURCE)
        self.assertNotIn("XCUIElementTypeApplication", [e.cls for e in els])
        self.assertNotIn("Hidden", [e.text for e in els])          # not visible: left out
        btn = next(e for e in els if e.rid == "login-btn")
        self.assertTrue(btn.ios and btn.clickable)
        self.assertEqual((btn.text, btn.desc, btn.x1, btn.y1, btn.x2, btn.y2), ("Log In", "Log In", 20, 400, 370, 444))
        email = next(e for e in els if e.rid == "email")
        self.assertEqual((email.text, email.hint, email.editable), ("bob@example.com", "Email", True))
        pw = next(e for e in els if e.rid == "password")
        self.assertEqual((pw.text, pw.password), ("", True))         # a password is never read

    def test_best_locator_and_matches(self):
        els = parse(SOURCE)
        first = next(e for e in els if e.rid == "login-btn")
        second = next(e for e in els if e.rid == "Log In")
        self.assertEqual(best_locator(first, els), "id=login-btn")
        self.assertEqual(best_locator(second, els), "text=Log In|2")  # its name is only its label: no id
        self.assertEqual(locator_matches("id=email", els)[0].rid, "email")
        self.assertEqual(locator_matches("text=Log In|2", els)[0].rid, "Log In")
        self.assertIs(element_at(els, 30, 410), first)

    def test_accessibility_uses_apple_sizes(self):
        r = android_accessibility(SOURCE, 160)
        self.assertEqual(r["engine"], "Test Buddy rules for iPhone")
        rules = {i["rule"]: i for i in r["issues"]}
        self.assertIn("button-name", rules)                          # the unnamed 30 x 30 button
        self.assertIn("44 × 44 pt", rules["target-size"]["help"])
        self.assertIn("accessibilityLabel", json.dumps(rules["button-name"]["nodes"], ensure_ascii=False))
        self.assertNotIn("field-label", rules)                       # both fields have placeholders


class DriverTests(unittest.TestCase):
    def setUp(self):
        env = mock.patch.dict(os.environ, {"TB_DEMO_PASSWORD": "10203040", "TB_PLAN_VARIABLES": "TB_DEMO_PASSWORD"})
        env.start()
        self.addCleanup(env.stop)
        self.out = tempfile.TemporaryDirectory()
        self.addCleanup(self.out.cleanup)

    def run_steps(self, steps, app=SHOP):
        plan = ios_plan(steps)
        with FakeXCUITestServer(app) as (url, phone):
            result = run_plan(plan, driver_for(plan, appium_url=url), self.out.name)
        return result, phone

    def test_login_and_cart(self):
        r, phone = self.run_steps(LOGIN + [
            {"action": "check", "target": "id=title", "value": "Products"},
            {"action": "tap", "target": "desc=Add To Cart"},
            {"action": "check", "target": "id=badge", "value": "1"},
            {"action": "check_not_shown", "target": "id=login-btn"},
            {"action": "check", "target": 'predicate=type == "XCUIElementTypeCell" AND label CONTAINS "Backpack"'}])
        self.assertEqual(r.status, PASSED, r.message)
        self.assertEqual(r.device["platform"], "iOS")
        self.assertEqual(r.device["kind"], "simulator")
        caps = next(b for m, p, b in phone.calls if p == "/session")["capabilities"]["alwaysMatch"]
        self.assertEqual((caps["platformName"], caps["appium:automationName"], caps["appium:bundleId"]),
                         ("iOS", "XCUITest", "com.example.shop"))
        self.assertEqual(phone.texts["password"], "10203040")      # typed into the app...
        saved = Path(r.folder, "results.json").read_text(encoding="utf-8")
        self.assertNotIn("10203040", saved)                          # ...but never written down
        self.assertNotIn("10203040", write_report(r).read_text(encoding="utf-8"))
        self.assertTrue(Path(r.folder, "screens", "01.xml").exists() or list(Path(r.folder).rglob("*.png")))

    def test_back_uses_the_navigation_bar_then_an_edge_swipe(self):
        r, phone = self.run_steps(LOGIN + [{"action": "back"}, {"action": "check", "target": "id=login-btn"},
                                           {"action": "back"}])
        self.assertEqual(r.status, PASSED, r.message)
        chains = [b["value"] for m, p, b in phone.calls if p.endswith("/elements") and b["using"] == "-ios class chain"]
        self.assertEqual(len(chains), 2)
        swipes = [b for m, p, b in phone.calls if p.endswith("/actions")]
        self.assertEqual(len(swipes), 1)                             # login has no back button: edge swipe
        self.assertEqual(swipes[0]["actions"][0]["actions"][0]["x"], 2)

    def test_gestures_use_xcuitest_commands(self):
        r, phone = self.run_steps(LOGIN + [
            {"action": "long_press", "target": "id=row-1", "value": "2"},
            {"action": "check", "target": "id=details-title"},
            {"action": "back"},
            {"action": "double_tap", "target": "id=row-1"},
            {"action": "pinch", "value": "out"},
            {"action": "drag", "target": "id=row-1", "value": "id=badge"},
            {"action": "swipe", "value": "left"},
            {"action": "check", "target": "text=Your cart"}])
        self.assertEqual(r.status, PASSED, r.message)
        scripts = [(b["script"], b["args"][0]) for m, p, b in phone.calls if p.endswith("/execute/sync")]
        names = [s for s, _ in scripts]
        for want in ("mobile: touchAndHold", "mobile: doubleTap", "mobile: pinch", "mobile: dragFromToForDuration"):
            self.assertIn(want, names)
        self.assertEqual(dict(scripts)["mobile: touchAndHold"]["duration"], 2.0)
        self.assertEqual(dict(scripts)["mobile: pinch"]["scale"], 2.0)

    def test_missing_element_gets_healing_suggestions(self):
        r, _ = self.run_steps(LOGIN + [{"action": "tap", "target": "id=add-to-cart"}])
        self.assertEqual(r.status, FAILED)
        step = r.steps[-1]
        self.assertIn("not found", step.message)
        source = Path(r.folder, "screens", f"{step.number:02d}.xml").read_text(encoding="utf-8")
        self.assertEqual(suggest("id=add-to-cart", source)[0]["locator"], "id=add-1")

    def test_a_crash_is_noticed(self):
        r, _ = self.run_steps(LOGIN + [{"action": "tap", "target": "id=crash"},
                                       {"action": "check", "target": "id=title"}])
        self.assertEqual(r.status, FAILED)
        failed = next(s for s in r.steps if s.status == FAILED)
        self.assertEqual(failed.number, 5)                           # the tap that crashed it
        self.assertTrue(failed.crash_log)
        self.assertIn("no longer running", Path(r.folder, failed.crash_log).read_text(encoding="utf-8"))
        self.assertIn("The app crashed", failed.message)
        self.assertEqual(r.diagnosis["category"], "APP_CRASH")
        self.assertIn("no longer running", r.diagnosis["explanation"])

    def test_scroll_to(self):
        r, _ = self.run_steps(LOGIN + [{"action": "scroll_to", "target": "Sauce Labs Backpack"}])
        self.assertEqual(r.status, PASSED, r.message)

    def test_session_refused_explains_what_to_do(self):
        with FakeXCUITestServer(dict(SHOP, refuse="xcodebuild failed with code 65: Unable to launch "
                                     "WebDriverAgent because of xcodebuild failure")) as (url, _):
            d = IOSDriver(server=url, bundle_id="com.example.shop")
            with self.assertRaisesRegex(DriverError, "Could not open the app on the iPhone.*Xcode"):
                d.start()

    def test_simulator_app_is_a_folder(self):
        from testbuddy.plan import app_file_exists
        with tempfile.TemporaryDirectory() as d:
            app = Path(d, "My Demo App.app")                   # what Xcode builds for the simulator: a folder
            app.mkdir()
            other = Path(d, "not-an-app")
            other.mkdir()
            apk = Path(d, "shop.apk")
            apk.write_bytes(b"x")
            self.assertTrue(app_file_exists(str(app)))
            self.assertTrue(app_file_exists(str(app) + "/"))
            self.assertTrue(app_file_exists(str(apk)))
            self.assertFalse(app_file_exists(str(other)))
            self.assertFalse(app_file_exists(str(Path(d, "missing.app"))))
            plan_file = Path(d, "p.json")
            plan_file.write_text(json.dumps({"name": "iPhone test", "platform": "ios",
                                             "app": {"bundle_id": "com.example.shop"},
                                             "steps": LOGIN + [{"action": "check", "target": "id=title",
                                                                "value": "Products"}]}), encoding="utf-8")
            with FakeXCUITestServer(SHOP) as (url, phone):
                from testbuddy.cli import main
                code = main(["run", str(plan_file), "--appium", url, "--app", str(app), "--out", self.out.name,
                             "--no-open"])
            self.assertEqual(code, 0)
            caps = next(b for m, p, b in phone.calls if p == "/session")["capabilities"]["alwaysMatch"]
            self.assertEqual(caps["appium:app"], str(app))

    def test_appium_that_never_answers_gives_a_plain_message(self):
        import socket
        import threading
        listener = socket.socket()
        listener.bind(("127.0.0.1", 0))
        listener.listen(1)
        self.addCleanup(listener.close)
        held = []
        threading.Thread(target=lambda: held.append(listener.accept()), daemon=True).start()  # accepts, never answers
        url = f"http://127.0.0.1:{listener.getsockname()[1]}"
        with mock.patch.dict(os.environ, {"TB_IOS_START_TIMEOUT": "60"}):
            driver = driver_for(ios_plan(LOGIN), appium_url=url)
        self.assertEqual(driver.start_timeout, 60)
        driver.start_timeout = 1 - 60                      # Test Buddy waits start_timeout + 60: here 1 second
        with self.assertRaisesRegex(DriverError, "did not open the app within 1 seconds.*TB_IOS_START_TIMEOUT"):
            driver.start()
        def hang_up():                                         # like Appium after its keep-alive timeout
            conn, _ = listener.accept()
            conn.recv(65536)
            conn.close()
        threading.Thread(target=hang_up, daemon=True).start()
        driver.start_timeout = 30
        with self.assertRaisesRegex(DriverError, "closed the connection.*keep-alive-timeout 1800"):
            driver.start()
        with mock.patch.dict(os.environ, {"TB_IOS_START_TIMEOUT": "soon"}):
            with self.assertRaisesRegex(DriverError, "number of seconds"):
                driver_for(ios_plan(LOGIN), appium_url=url)

    def test_hints(self):
        from testbuddy.drivers.ios import _hint
        self.assertIn("appium driver install xcuitest", _hint(
            "Could not find a driver for automationName 'XCUITest' and platformName 'iOS'."))
        self.assertIn("signed", _hint("Unable to launch WebDriverAgent. Code signing is required"))
        self.assertIn("bundle_id", _hint("App with bundle identifier 'com.x' unknown: the app is not installed"))
        self.assertEqual(_hint("something else entirely"), "")

    def test_device_settings_come_from_the_plan_and_environment(self):
        plan = plan_from_dict({"name": "x", "platform": "ios",
                               "app": {"bundle_id": "com.example.shop", "device": "iPhone 15", "os_version": "17.5"},
                               "steps": [{"action": "check", "target": "id=title"}]})
        d = driver_for(plan, udid="00008110-001A2B3C4D5E801E")
        self.assertEqual((d.device_name, d.platform_version, d.udid), ("iPhone 15", "17.5", "00008110-001A2B3C4D5E801E"))
        with mock.patch.dict(os.environ, {"TB_IOS_DEVICE": "iPhone SE (3rd generation)"}):
            self.assertEqual(IOSDriver().device_name, "iPhone SE (3rd generation)")

    def test_real_iphone_is_recognised(self):
        with FakeXCUITestServer(SHOP) as (url, _):
            d = IOSDriver(server=url, bundle_id="com.example.shop", udid="00008110-001A2B3C4D5E801E")
            self.assertEqual(d.start()["kind"], "real iPhone")
            d.stop()



EVERY_STEP = LOGIN + [
    {"action": "check", "target": "id=title", "value": "Products"},
    {"action": "check", "target": 'predicate=type == "XCUIElementTypeCell"|2'},
    {"action": "check_not_shown", "target": "chain=**/XCUIElementTypeAlert"},
    {"action": "scroll_to", "target": 'Sauce "Labs" Backpack'},
    {"action": "swipe", "value": "left"}, {"action": "swipe", "target": "id=carousel", "value": "up"},
    {"action": "long_press", "target": "id=row-1", "value": "2"}, {"action": "double_tap", "target": "id=row-1"},
    {"action": "drag", "target": "id=row-1", "value": "id=badge"}, {"action": "drag", "target": "id=row-2", "value": "id=badge"},
    {"action": "pinch", "value": "out"}, {"action": "pinch", "target": "id=map", "value": "in"},
    {"action": "back"}, {"action": "back"}, {"action": "wait", "value": "1"},
    {"action": "tap", "target": "text=Place Order"}]


def _java_classpath() -> str:
    import shutil
    if os.environ.get("TB_CUCUMBER_CLASSPATH") and shutil.which("javac"):
        return os.environ["TB_CUCUMBER_CLASSPATH"]     # CI: the exact jars Maven resolved (tests/cucumber-check)
    m2 = Path.home() / ".m2" / "repository"
    groups = [m2 / "io/appium/java-client/11.1.0", m2 / "org/testng/testng/7.10.2", m2 / "org/jspecify"]
    groups += [d / "4.54.0" for d in (m2 / "org/seleniumhq/selenium").glob("*")] if m2.exists() else []
    jars = [str(j) for g in groups if g.exists() for j in g.rglob("*.jar") if "sources" not in j.name]
    ok = shutil.which("javac") and any("java-client-11.1.0" in j for j in jars) and any("testng" in j for j in jars)
    return os.pathsep.join(jars) if ok else ""


class ExportTests(unittest.TestCase):
    def test_formats_for_ios(self):
        from testbuddy.export import export_plan, formats_for
        self.assertEqual([f["id"] for f in formats_for("ios")], ["appium-java-ios", "appium-python-ios", "cucumber-java-ios"])
        with self.assertRaisesRegex(Exception, "for android plans"):
            export_plan(ios_plan(LOGIN), "appium-java")

    def test_python_export(self):
        from testbuddy.export import export_plan
        name, code = export_plan(ios_plan(EVERY_STEP), "appium-python-ios")
        compile(code, name, "exec")
        for want in ("XCUITestOptions", 'options.bundle_id = BUNDLE_ID', "AppiumBy.IOS_PREDICATE",
                     "AppiumBy.IOS_CLASS_CHAIN", '"mobile: touchAndHold"', '"mobile: swipe"', '"mobile: scroll"',
                     '"mobile: dragFromToForDuration"', '"mobile: pinch"', 'secret("TB_DEMO_PASSWORD")', "RISKY"):
            self.assertIn(want, code)
        self.assertNotIn("UiAutomator", code)
        self.assertNotIn("10203040", code)

    def test_java_export(self):
        from testbuddy.export import export_plan
        name, code = export_plan(ios_plan(EVERY_STEP), "appium-java-ios")
        for want in ("import io.appium.java_client.ios.IOSDriver;", "new XCUITestOptions()", "setBundleId(BUNDLE_ID)",
                     "AppiumBy.iOSNsPredicateString", "AppiumBy.iOSClassChain", '"mobile: doubleTap"', "RISKY"):
            self.assertIn(want, code)
        self.assertNotIn("AndroidDriver", code)
        cp = _java_classpath()
        if not cp:
            self.skipTest("javac or the Appium java-client 11.1 / TestNG jars are not on this computer")
        import subprocess
        with tempfile.TemporaryDirectory() as d:
            Path(d, name).write_text(code, encoding="utf-8")
            done = subprocess.run(["javac", "-d", d, "-cp", cp, str(Path(d, name))], capture_output=True, text=True)
            self.assertEqual(done.returncode, 0, done.stderr[-2000:])


def _webkit_installed() -> bool:
    try:
        from playwright.sync_api import sync_playwright
        with sync_playwright() as pw:
            return Path(pw.webkit.executable_path).exists()
    except Exception:
        return False


WEBKIT = _webkit_installed()


@unittest.skipUnless(WEBKIT, "Playwright WebKit is not installed (python -m playwright install webkit)")
class IPhoneWebsiteTests(unittest.TestCase):
    """Websites in WebKit (Safari's engine) with an iPhone's screen, touch and user agent. Not a real iPhone."""

    @classmethod
    def setUpClass(cls):
        from testbuddy import demo_site
        cls.server, cls.url = demo_site.start()

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.server.server_close()

    def plan(self, steps):
        return plan_from_dict({"name": "shop", "platform": "web", "app": {"url": self.url}, "steps": steps})

    def test_iphone_emulation(self):
        plan = self.plan([{"action": "tap", "target": "id=login-link"},
                          {"action": "type", "target": "desc=you@example.com", "value": "demo@example.com"},
                          {"action": "check", "target": "desc=you@example.com", "value": "demo@example.com"}])
        d = driver_for(plan, browser="iphone")
        with tempfile.TemporaryDirectory() as out:
            r = run_plan(plan, d, out)
        self.assertEqual(r.status, PASSED, r.message)
        self.assertEqual((r.device["device"], r.device["screen"]), ("iPhone 15", "393x659"))
        self.assertIn("not a real phone", r.device["kind"])
        self.assertTrue(r.device["browser"].startswith("WebKit"))

    def test_phone_reports_itself_as_an_iphone(self):
        d = driver_for(self.plan([{"action": "check", "target": "css=body"}]), browser="iphone:iPhone 13")
        d.start()
        try:
            seen = d.eval_js("() => ({ua: navigator.userAgent, touch: 'ontouchstart' in window})")
        finally:
            d.stop()
        self.assertIn("iPhone", seen["ua"])
        self.assertTrue(seen["touch"])
        self.assertEqual(d.device, "iPhone 13")

    def test_desktop_webkit_and_unknown_device(self):
        plan = self.plan([{"action": "check", "target": "text=Products"}])
        with tempfile.TemporaryDirectory() as out:
            r = run_plan(plan, driver_for(plan, browser="webkit"), out)
            self.assertEqual(r.status, PASSED, r.message)
            self.assertEqual(r.device["screen"], "1280x800")
            r = run_plan(plan, driver_for(plan, browser="iphone:iPhone 99"), out)
            self.assertEqual(r.status, "ERROR")
            self.assertIn("not a device Playwright knows", r.message)

    def test_selenium_cannot_do_iphone(self):
        with self.assertRaisesRegex(DriverError, "Playwright"):
            driver_for(self.plan([{"action": "check", "target": "css=body"}]), web_engine="selenium",
                       browser="iphone")


if __name__ == "__main__":
    unittest.main()


class CloudTests(unittest.TestCase):
    """Device clouds (Perfecto) against the fake iPhone server pretending to be one. Not real Perfecto."""
    TOKEN = "fake-token-123"

    def setUp(self):
        env = mock.patch.dict(os.environ, {"TB_DEMO_PASSWORD": "10203040", "TB_PLAN_VARIABLES": "TB_DEMO_PASSWORD"})
        env.start()
        self.addCleanup(env.stop)
        self.out = tempfile.TemporaryDirectory()
        self.addCleanup(self.out.cleanup)

    def env(self, url="", **more):
        return {"TB_CLOUD": "perfecto", "TB_CLOUD_URL": url, "TB_PERFECTO_TOKEN": self.TOKEN, **more}

    def test_settings_and_what_is_missing(self):
        from testbuddy.cloud import CloudError, cloud_from, status
        self.assertIsNone(cloud_from({}, env={}))
        c = cloud_from({"cloud": "perfecto", "cloud_name": "mycompany"}, env={"TB_PERFECTO_TOKEN": "t"})
        self.assertEqual(c.url, "https://mycompany.perfectomobile.com/nexperience/perfectomobile/wd/hub")
        c = cloud_from({}, env={"TB_CLOUD": "perfecto", "TB_PERFECTO_CLOUD": "https://mycompany.app.perfectomobile.com",
                                "TB_PERFECTO_TOKEN": "t"})
        self.assertEqual(c.url, "https://mycompany.perfectomobile.com/nexperience/perfectomobile/wd/hub")
        with self.assertRaisesRegex(CloudError, "TB_PERFECTO_TOKEN"):
            cloud_from({"cloud": "perfecto", "cloud_name": "mycompany"}, env={})
        with self.assertRaisesRegex(CloudError, "cloud name"):
            cloud_from({"cloud": "perfecto"}, env={"TB_PERFECTO_TOKEN": "t"})
        with self.assertRaisesRegex(CloudError, "not a Perfecto cloud name"):
            cloud_from({"cloud": "perfecto", "cloud_name": "my company/x"}, env={"TB_PERFECTO_TOKEN": "t"})
        with self.assertRaisesRegex(CloudError, "Unknown device cloud"):
            cloud_from({"cloud": "nowhere"}, env={})
        with self.assertRaisesRegex(CloudError, "JSON object"):
            cloud_from({"cloud": "perfecto", "cloud_name": "x"}, env={"TB_PERFECTO_TOKEN": "t", "TB_CLOUD_CAPS": "[1]"})
        with self.assertRaisesRegex(CloudError, "Do not put the token"):
            cloud_from({"cloud": "perfecto", "cloud_name": "x"},
                       env={"TB_PERFECTO_TOKEN": "t", "TB_CLOUD_CAPS": '{"perfecto:options": {"securityToken": "t"}}'})
        s = status({"cloud": "perfecto", "cloud_name": "x"}, env={"TB_PERFECTO_TOKEN": "secret-value"})
        self.assertTrue(s["ok"])
        self.assertNotIn("secret-value", s["detail"])
        self.assertNotIn("secret-value", repr(cloud_from({"cloud": "perfecto", "cloud_name": "x"},
                                                         env={"TB_PERFECTO_TOKEN": "secret-value"})))
        self.assertIsNone(status({}, env={})["ok"])
        c = cloud_from({"cloud": "perfecto", "cloud_name": "x"}, env={"PERFECTO_TOKEN": "live-mode-name"})
        self.assertEqual((c.token, c.token_env), ("live-mode-name", "PERFECTO_TOKEN"))
        c = cloud_from({"cloud": "perfecto", "cloud_name": "x"}, env={"PERFECTO_TOKEN": "b", "TB_PERFECTO_TOKEN": "a"})
        self.assertEqual((c.token, c.token_env), ("a", "TB_PERFECTO_TOKEN"))

    def test_capabilities(self):
        from testbuddy.cloud import Cloud, is_repository_key
        c = Cloud("perfecto", "https://x", "tok", model="iPhone.*", os_version="18",
                  extra={"perfecto:options": {"appiumVersion": "2.19.0"}, "appium:newCommandTimeout": 900})
        caps = c.capabilities({"platformName": "iOS", "appium:udid": "local-sim", "appium:deviceName": "iPhone 16",
                               "appium:newCommandTimeout": 600}, "iPhone: add the backpack!")
        self.assertNotIn("appium:udid", caps)
        self.assertNotIn("appium:deviceName", caps)            # the local simulator's name means nothing there
        self.assertEqual(caps["perfecto:options"], {"securityToken": "tok", "scriptName": "iPhone_add_the_backpack",
                                                    "model": "iPhone.*", "appiumVersion": "2.19.0"})
        self.assertEqual(caps["appium:platformVersion"], "18")
        self.assertEqual(caps["appium:newCommandTimeout"], 900)
        self.assertEqual(Cloud("perfecto", "u", "t", device="ABC123").capabilities({})["appium:deviceName"], "ABC123")
        self.assertTrue(is_repository_key("PRIVATE:my-app.apk"))
        self.assertTrue(is_repository_key("public:Demo.ipa"))
        self.assertFalse(is_repository_key("C:\\apps\\my-app.apk"))

    def test_iphone_plan_runs_on_the_cloud(self):
        from testbuddy.cloud import cloud_from
        plan = ios_plan(LOGIN + [{"action": "check", "target": "id=title", "value": "Products"}],
                        path="PRIVATE:shop.ipa")
        with FakeXCUITestServer(dict(SHOP, token=self.TOKEN)) as (url, phone):
            cloud = cloud_from({}, env=self.env(url + "/nexperience/perfectomobile/wd/hub", TB_CLOUD_MODEL="iPhone.*"))
            driver = driver_for(plan, appium_url="http://127.0.0.1:1", udid="local-sim", cloud=cloud)
            result = run_plan(plan, driver, self.out.name)
        self.assertEqual(result.status, PASSED, result.message)
        caps = phone.session_caps
        self.assertEqual(caps["perfecto:options"]["securityToken"], self.TOKEN)
        self.assertEqual(caps["perfecto:options"]["model"], "iPhone.*")
        self.assertEqual(caps["appium:app"], "PRIVATE:shop.ipa")
        self.assertNotIn("appium:udid", caps)
        self.assertEqual(result.device["cloud"], "Perfecto")
        self.assertIn("Perfecto cloud iPhone", result.device["kind"])
        saved = "".join(p.read_text(encoding="utf-8", errors="ignore") for p in Path(self.out.name).rglob("*")
                        if p.is_file() and p.suffix in (".json", ".html", ".txt", ".xml", ".log"))
        self.assertNotIn(self.TOKEN, saved)                    # never in a result or report

    def test_wrong_token_and_redaction(self):
        from testbuddy.cloud import cloud_from
        from testbuddy.drivers import DriverError
        plan = ios_plan(LOGIN)
        with FakeXCUITestServer(dict(SHOP, token="the-right-one")) as (url, _):
            cloud = cloud_from({}, env=self.env(url + "/nexperience/perfectomobile/wd/hub"))
            with self.assertRaisesRegex(DriverError, "refused the security token.*TB_PERFECTO_TOKEN"):
                driver_for(plan, cloud=cloud).start()
        with FakeXCUITestServer(dict(SHOP, refuse=f"bad session for token {self.TOKEN}")) as (url, _):
            cloud = cloud_from({}, env=self.env(url + "/nexperience/perfectomobile/wd/hub"))
            with self.assertRaises(DriverError) as e:
                driver_for(plan, cloud=cloud).start()
        self.assertNotIn(self.TOKEN, str(e.exception))
        self.assertIn("***", str(e.exception))

    def test_android_on_the_cloud_skips_the_local_device_check(self):
        from testbuddy.cloud import cloud_from
        from testbuddy.plan import Plan
        plan = Plan(name="Android cloud", steps=[], app_package="com.example.app", platform="android",
                    app_path="PRIVATE:app.apk")
        with FakeXCUITestServer(dict(SHOP, token=self.TOKEN)) as (url, phone):
            cloud = cloud_from({}, env=self.env(url + "/nexperience/perfectomobile/wd/hub", TB_CLOUD_DEVICE="R58M123"))
            driver = driver_for(plan, udid="emulator-5554", cloud=cloud)
            self.assertFalse(driver.check_device)
            with self.assertRaises(Exception):                 # the fake only plays iPhones: the session is refused
                driver.start()
        caps = phone.session_caps                              # ... but it shows what Test Buddy asked the cloud for
        self.assertEqual(caps["platformName"], "Android")
        self.assertEqual(caps["appium:deviceName"], "R58M123")
        self.assertEqual(caps["appium:app"], "PRIVATE:app.apk")
        self.assertEqual(caps["perfecto:options"]["scriptName"], "Android_cloud")
        self.assertNotIn("appium:udid", caps)

    def test_auto_cloud_from_the_environment(self):
        from testbuddy.drivers import DriverError
        saved = {k: os.environ.get(k) for k in ("TB_CLOUD", "TB_PERFECTO_TOKEN", "PERFECTO_TOKEN", "TB_PERFECTO_CLOUD",
                                             "TB_CLOUD_URL")}
        self.addCleanup(lambda: [os.environ.pop(k, None) if v is None else os.environ.__setitem__(k, v)
                                 for k, v in saved.items()])
        for k in saved:
            os.environ.pop(k, None)
        os.environ["TB_CLOUD"] = "perfecto"
        with self.assertRaisesRegex(DriverError, "Perfecto is not set up"):
            driver_for(ios_plan(LOGIN))
        os.environ.update(TB_PERFECTO_CLOUD="mycompany", TB_PERFECTO_TOKEN="t")
        self.assertIn("mycompany.perfectomobile.com", driver_for(ios_plan(LOGIN)).server)


class LateSessionTests(unittest.TestCase):
    """Test Buddy stopped waiting while Appium was still opening the app (it timed out, or Appium hung up). Appium
    may still open it, and Test Buddy never got that session's id: the message says who ends it. A local Appium
    closes it after the idle time sent; a cloud ends it by its own rules, so no time is promised there."""
    TOKEN = "fake-token-123"
    FAILURES = {"timeout": TimeoutError(), "hang-up": ConnectionResetError()}

    def drivers(self, cloud=None, idle_timeout=300):
        from testbuddy.drivers.android import AndroidDriver
        server = cloud.url if cloud else "http://127.0.0.1:4723"
        return {"android": AndroidDriver(server, app_package="com.example.app", check_device=False,
                                         idle_timeout=idle_timeout, cloud=cloud),
                "ios": IOSDriver(server, bundle_id="com.example.shop", idle_timeout=idle_timeout, cloud=cloud)}

    def messages(self, cloud=None, idle_timeout=300):
        """(platform, failure, message, capabilities sent) for each driver and way of failing."""
        out = []
        for platform, driver in self.drivers(cloud, idle_timeout).items():
            for failure, error in self.FAILURES.items():
                with mock.patch("urllib.request.urlopen", side_effect=error) as urlopen:
                    with self.assertRaises(DriverError) as e:
                        driver.start()
                sent = json.loads(urlopen.call_args.args[0].data)["capabilities"]["alwaysMatch"]
                self.assertEqual(driver.session, "")             # nothing to close: stop() stays a no-op
                out.append((platform, failure, str(e.exception), sent))
        return out

    def perfecto(self, **more):
        from testbuddy.cloud import cloud_from
        return cloud_from({}, env={"TB_CLOUD": "perfecto", "TB_PERFECTO_TOKEN": self.TOKEN,
                                   "TB_CLOUD_URL": "https://mycompany.perfectomobile.com/nexperience/perfectomobile/wd/hub",
                                   **more})

    def test_a_local_appium_closes_it_after_the_idle_time_sent(self):
        for idle in (300, 120):
            for platform, failure, text, sent in self.messages(idle_timeout=idle):
                with self.subTest(platform=platform, failure=failure, idle=idle):
                    self.assertEqual(sent["appium:newCommandTimeout"], idle)
                    self.assertIn("Appium may still open the app later. If it does, Appium closes that session "
                                  f"itself after {idle} seconds without commands", text)

    def test_the_earlier_advice_is_kept(self):
        found = {(p, f): text for p, f, text, _ in self.messages()}
        self.assertIn("did not open the app within 660 seconds", found["ios", "timeout"])
        self.assertIn("TB_IOS_START_TIMEOUT", found["ios", "timeout"])
        self.assertIn("keep-alive-timeout 1800", found["ios", "hang-up"])
        self.assertIn("did not open the app within 300 seconds", found["android", "timeout"])
        self.assertIn("restart Appium and try again", found["android", "timeout"])
        self.assertIn("(POST /session). Appium may have stopped", found["android", "hang-up"])

    def test_a_cloud_ends_it_by_its_own_rules_and_no_time_is_promised(self):
        for caps in ("", '{"appium:newCommandTimeout": 900}'):          # also with the idle time changed
            more = {"TB_CLOUD_CAPS": caps} if caps else {}
            for platform, failure, text, sent in self.messages(cloud=self.perfecto(**more)):
                with self.subTest(platform=platform, failure=failure, caps=caps):
                    self.assertEqual(sent["appium:newCommandTimeout"], 900 if caps else 300)
                    self.assertIn("Perfecto may still open the app later. If it does, the device stays in use "
                                  "until Perfecto ends that session", text)
                    self.assertIn("Test Buddy cannot close it, because it never received the session's id", text)
                    self.assertNotIn("closes that session itself", text)
                    added = text[text.index("Perfecto may still open"):]    # the earlier advice is about start time
                    for time in ("seconds", "minute", "newCommandTimeout", "300", "900"):
                        self.assertNotIn(time, added)
                    self.assertNotIn(self.TOKEN, text)

    def test_other_requests_get_no_extra_sentence(self):
        driver = self.drivers()["android"]
        driver.session = "abc"
        for failure, error in self.FAILURES.items():
            with self.subTest(failure):
                with mock.patch("urllib.request.urlopen", side_effect=error):
                    with self.assertRaises(DriverError) as e:
                        driver._call("GET", driver._s("/source"), timeout=1)
                self.assertNotIn("may still open the app", str(e.exception))
