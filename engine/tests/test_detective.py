"""Tests for the screen reader, healing, bug detective, visual comparison and bug report (fake device)."""
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from testbuddy.bugreport import bug_report
from testbuddy.diagnose import _environment, diagnose
from testbuddy.drivers.fake import FakeDriver
from testbuddy.heal import similarity, suggest
from testbuddy.notify import load_run
from testbuddy.plan import plan_from_dict
from testbuddy.report import write_report
from testbuddy.runner import ERROR, FAILED, run_plan
from testbuddy.screen import best_locator, element_at, locator_matches, parse

PKG = "com.example.shop"
APP = {
    "package": PKG,
    "start": "login",
    "screens": {
        "login": {"elements": [
            {"id": "titleTV", "text": "Login"},
            {"id": "nameET", "text": "", "editable": True},
            {"id": "passwordET", "text": "", "editable": True, "password": True},
            {"id": "loginBtn", "text": "Log In", "goto": "home"},
            {"id": "crashBtn", "text": "Crash me", "crash": True},
            {"id": "errorBtn", "text": "Bad login", "goto": "error"}]},
        "home": {"elements": [
            {"id": "titleTV", "text": "Products"},
            {"id": "itemTV", "text": "Backpack"},
            {"id": "itemTV", "text": "Bike Light"},
            {"id": "cartTV", "text": "0"}]},
        "error": {"elements": [{"id": "msgTV", "text": "Something went wrong, please try again"}]},
    },
}

SOURCE = """<hierarchy>
<node class="android.widget.FrameLayout" bounds="[0,0][1080,2280]" resource-id="" text="" content-desc="">
  <node class="android.widget.Button" resource-id="com.example.shop:id/loginBtn" text="Log In" content-desc=""
        clickable="true" bounds="[100,500][980,620]">
    <node class="android.widget.TextView" resource-id="" text="Log In" content-desc="" bounds="[400,530][680,590]"/>
  </node>
  <node class="android.widget.TextView" resource-id="com.example.shop:id/itemTV" text="Backpack" bounds="[0,700][1080,800]"/>
  <node class="android.widget.TextView" resource-id="com.example.shop:id/itemTV" text="Backpack" bounds="[0,800][1080,900]"/>
  <node class="android.widget.ImageView" resource-id="" text="" content-desc="Cart" bounds="[950,50][1050,150]"/>
  <node class="android.widget.EditText" resource-id="com.example.shop:id/passwordET" text="" password="true"
        bounds="[100,300][980,400]"/>
</node></hierarchy>"""


def plan(*steps):
    return plan_from_dict({"name": "Shop test", "app": {"package": PKG}, "steps": list(steps)})


class ScreenTests(unittest.TestCase):
    def setUp(self):
        self.els = parse(SOURCE)

    def test_parse(self):
        self.assertEqual(len(self.els), 7)
        pw = [e for e in self.els if e.short_id == "passwordET"][0]
        self.assertTrue(pw.password and pw.editable)

    def test_element_at_picks_smallest(self):
        self.assertEqual(element_at(self.els, 500, 560).text, "Log In")          # inner text, not the button
        self.assertEqual(element_at(self.els, 1000, 100).desc, "Cart")
        self.assertIsNone(element_at(self.els, 10, 2200))                         # only the unnamed frame

    def test_best_locator(self):
        btn = [e for e in self.els if e.short_id == "loginBtn"][0]
        self.assertEqual(best_locator(btn, self.els, PKG), "id=loginBtn")
        text = element_at(self.els, 500, 560)
        self.assertEqual(best_locator(text, self.els, PKG), "text=Log In|2")      # the button also says Log In
        cart = element_at(self.els, 1000, 100)
        self.assertEqual(best_locator(cart, self.els, PKG), "desc=Cart")
        second = [e for e in self.els if e.short_id == "itemTV"][1]
        self.assertEqual(best_locator(second, self.els, PKG), "id=itemTV|2")
        self.assertEqual(locator_matches("id=itemTV|2", self.els, PKG), [second])

    def test_other_package_id_kept_in_full(self):
        btn = [e for e in self.els if e.short_id == "loginBtn"][0]
        self.assertEqual(best_locator(btn, self.els, "com.other"), "id=com.example.shop:id/loginBtn")


class HealTests(unittest.TestCase):
    def test_similarity(self):
        self.assertEqual(similarity("loginButton", "loginBtn"), 1.0)
        self.assertLess(similarity("loginButton", "itemTV"), 0.5)

    def test_suggest_renamed_id(self):
        s = suggest("id=loginButton", SOURCE, PKG)
        self.assertEqual(s[0]["locator"], "id=loginBtn")
        self.assertGreaterEqual(s[0]["score"], 90)

    def test_suggest_changed_text(self):
        s = suggest("text=Login", SOURCE, PKG)
        self.assertIn(s[0]["locator"], ("id=loginBtn", "text=Log In|2"))

    def test_no_wild_guesses(self):
        self.assertEqual(suggest("id=checkoutSummaryPanel", SOURCE, PKG), [])


class DiagnoseTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()

    def tearDown(self):
        self.tmp.cleanup()

    def run_steps(self, *steps, **kw):
        return run_plan(plan(*steps), FakeDriver(APP, **kw), self.tmp.name, timeout=0)

    def test_crash(self):
        r = self.run_steps({"action": "tap", "target": "id=crashBtn"}, {"action": "check", "target": "text=Products"})
        self.assertEqual(r.status, FAILED)
        self.assertIn("crashed", r.steps[0].message)
        self.assertTrue((Path(r.folder) / r.steps[0].crash_log).exists())
        self.assertEqual(r.diagnosis["category"], "APP_CRASH")
        self.assertIn("NullPointerException", r.diagnosis["explanation"])

    def test_renamed_element_is_test_problem_with_fix(self):
        r = self.run_steps({"action": "tap", "target": "id=loginButton"})
        d = r.diagnosis
        self.assertEqual(d["category"], "TEST_PROBLEM")
        self.assertEqual(d["suggestions"][0]["fix"], {"step": 1, "target": "id=loginBtn"})

    def test_wrong_value_is_app_bug(self):
        r = self.run_steps({"action": "tap", "target": "id=loginBtn"},
                           {"action": "check", "target": "id=cartTV", "value": "1"})
        self.assertEqual(r.diagnosis["category"], "APP_BUG")
        self.assertIn("expected “1” but the app shows “0”", r.diagnosis["explanation"])

    def test_case_only_difference(self):
        r = self.run_steps({"action": "check", "target": "id=titleTV", "value": "LOGIN"})
        self.assertEqual(r.diagnosis["category"], "TEST_PROBLEM")
        self.assertEqual(r.diagnosis["suggestions"][0]["fix"], {"step": 1, "value": "Login"})

    def test_error_message_on_screen_is_app_bug(self):
        r = self.run_steps({"action": "tap", "target": "id=errorBtn"}, {"action": "check", "target": "text=Products"})
        self.assertEqual(r.diagnosis["category"], "APP_BUG")
        self.assertIn("went wrong", r.diagnosis["explanation"])

    def test_missing_secret_is_environment(self):
        os.environ.pop("TB_NOPE", None)
        with mock.patch.dict(os.environ, {"TB_PLAN_VARIABLES": "TB_NOPE"}):
            r = self.run_steps({"action": "type", "target": "id=passwordET", "value": "env:TB_NOPE"})
        self.assertIn("is not set", r.message)
        self.assertEqual(r.diagnosis["category"], "ENVIRONMENT")

    def test_refused_variable_says_how_to_fix_it_on_your_own_and_a_shared_install(self):
        with mock.patch.dict(os.environ, {"TB_PLAN_VARIABLES": "", "TB_WEB_PASSWORD": "marker-pw-7f3"}):
            r = self.run_steps({"action": "type", "target": "id=passwordET", "value": "env:TB_WEB_PASSWORD"})
        d = r.diagnosis
        self.assertEqual((d["category"], d["sure"]), ("ENVIRONMENT", "certain"))
        todo = " ".join(f["text"] for f in d["suggestions"])
        for words in ("you started Test Buddy yourself", "Ctrl+C", "stop its container", "add TB_WEB_PASSWORD to",
                      "keep any names already listed", "start it again", "does not see variables set later",
                      "someone else runs"):
            self.assertIn(words, todo)
        self.assertNotIn("marker-pw-7f3", json.dumps(d) + r.message)
        self.assertNotIn("can never read it", todo)

    def test_a_protected_setting_is_not_told_to_be_listed(self):
        for name in ("TB_JIRA_TOKEN", "ANTHROPIC_API_KEY", "TB_DATABASE_URL"):
            for listed in ("", name):        # listing a protected setting changes nothing, so neither does the advice
                with mock.patch.dict(os.environ, {"TB_PLAN_VARIABLES": listed, name: "marker-pw-7f3"}):
                    r = self.run_steps({"action": "type", "target": "id=passwordET", "value": f"env:{name}"})
                d = r.diagnosis
                self.assertEqual((d["category"], d["sure"]), ("ENVIRONMENT", "certain"), name)
                todo = " ".join(f["text"] for f in d["suggestions"])
                for words in (f"{name} is one of Test Buddy's own settings or secrets", "can never read it",
                              "even when it is listed", "separate variable with an ordinary name",
                              "add that name to TB_PLAN_VARIABLES", "restart Test Buddy", "change the step"):
                    self.assertIn(words, todo, name)
                self.assertNotIn(f"add {name} to", todo)
                self.assertNotIn("marker-pw-7f3", json.dumps(d) + r.message)

    def test_device_error_is_environment(self):
        r = self.run_steps({"action": "tap", "target": "id=loginBtn"}, fail_start=True)
        self.assertEqual(r.status, ERROR)
        self.assertEqual(r.diagnosis["category"], "ENVIRONMENT")

    def test_a_missing_android_tool_is_not_called_a_missing_device(self):
        """The errors are Appium's own words (appium 4.0.2, appium-adb, appium-android-driver)."""
        for error, title, fix in (
                ("Could not find a driver for automationName 'UiAutomator2' and platformName 'Android'. Have you "
                 "installed a driver that supports those capabilities?", "Appium's Android driver is not installed",
                 "appium driver install uiautomator2"),
                ("Neither ANDROID_HOME nor ANDROID_SDK_ROOT environment variable was exported.",
                 "Appium cannot find the Android SDK", "set ANDROID_HOME"),
                ("The Android SDK root folder 'C:\\Sdk' does not exist on the local file system.",
                 "Appium cannot find the Android SDK", "set ANDROID_HOME"),
                ("The JAVA_HOME environment variable is not set for the current process", "Appium cannot find Java",
                 "set JAVA_HOME"),
                ("Could not find 'java.exe' neither in PATH nor under JAVA_HOME (C:\\jdk\\bin)", "Appium cannot find Java",
                 "set JAVA_HOME"),
                # as before
                ("Could not find a connected Android device in 20000ms", "The device is not available", "emulator"),
                ("Could not find a driver for automationName 'XCUITest' and platformName 'iOS'.",
                 "The device is not available", "emulator")):
            with self.subTest(error[:45]):
                d = _environment("Could not open the app on the device: " + error)
                self.assertEqual((d["category"], d["title"]), ("ENVIRONMENT", title))
                [tip] = [s["text"] for s in d["suggestions"]]
                self.assertIn(fix, tip)
        tip = _environment("Cannot reach the Appium server at http://127.0.0.1:4723")["suggestions"][0]["text"]
        self.assertIn("appium.cmd --address 127.0.0.1", tip)

    def test_unclear_needs_a_person(self):
        r = self.run_steps({"action": "tap", "target": "id=loginBtn"}, {"action": "tap", "target": "id=zzzQqq"})
        self.assertEqual(r.diagnosis["category"], "NEEDS_LOOK")
        self.assertIn("Products", r.diagnosis["explanation"])

    def test_bug_report(self):
        os.environ["TB_SECRET_X"] = "hunter2-secret"
        os.environ["TB_PLAN_VARIABLES"] = "TB_SECRET_X"
        try:
            r = self.run_steps({"action": "type", "target": "id=passwordET", "value": "env:TB_SECRET_X"},
                               {"action": "tap", "target": "id=loginBtn"},
                               {"action": "check", "target": "id=cartTV", "value": "1"})
        finally:
            del os.environ["TB_SECRET_X"], os.environ["TB_PLAN_VARIABLES"]
        text = bug_report(r)
        self.assertIn("## Steps to reproduce", text)
        self.assertIn("← fails here", text)
        self.assertNotIn("hunter2-secret", text)
        html = write_report(r).read_text(encoding="utf-8")
        self.assertIn("What went wrong", html)
        self.assertTrue((Path(r.folder) / "bug-report.md").exists())


class BugReportPlatformTests(unittest.TestCase):
    """The bug report names the plan's platform, also when the device, browser or first request never started."""
    PLANS = {
        "android": {"app": {"package": PKG}, "steps": [{"action": "tap", "target": "id=loginBtn"}]},
        "ios": {"app": {"bundle_id": PKG}, "steps": [{"action": "tap", "target": "id=loginBtn"}]},
        "web": {"app": {"url": "https://shop.example.com"}, "steps": [{"action": "tap", "target": "id=loginBtn"}]},
        "api": {"app": {"url": "https://api.example.com"}, "steps": [{"action": "request", "target": "GET /cart"}]},
    }

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)

    def never_started(self, platform):
        p = plan_from_dict({"name": "Shop test", "platform": platform, **self.PLANS[platform]})
        r = run_plan(p, FakeDriver(APP, fail_start=True), self.tmp.name, timeout=0)
        self.assertEqual((r.status, r.device), (ERROR, {}))
        return r

    def test_an_app_that_never_opened_names_its_platform(self):
        for platform, name in (("ios", "(iOS)"), ("android", "(Android)")):
            with self.subTest(platform):
                text = bug_report(self.never_started(platform))
                self.assertIn(f"- Device: unknown {name}", text)
                if platform == "ios":
                    self.assertNotIn("Android", text)

    def test_a_website_or_api_that_never_started_gets_its_own_section(self):
        web = bug_report(self.never_started("web"))
        self.assertIn("- Website: unknown", web)
        self.assertNotIn("Android", web)
        self.assertNotIn("- Device:", web)
        api = bug_report(self.never_started("api"))
        self.assertIn("- API: unknown", api)
        self.assertNotIn("Android", api)

    def test_a_started_run_keeps_its_device_details(self):
        r = run_plan(plan({"action": "tap", "target": "id=zzzQqq"}), FakeDriver(APP), self.tmp.name, timeout=0)
        self.assertEqual(r.status, FAILED)
        self.assertIn("- Device: fake-device (Android 14)", bug_report(r))

    def test_results_json_has_the_platform_and_the_html_report_is_unchanged(self):
        r = self.never_started("ios")
        saved = json.loads((Path(r.folder) / "results.json").read_text(encoding="utf-8"))
        self.assertEqual((saved["platform"], saved["device"]), ("ios", {}))
        self.assertIn("unknown (the device did not start)", write_report(r).read_text(encoding="utf-8"))

    def test_an_old_run_without_a_platform_says_unknown(self):
        r = self.never_started("android")
        results = Path(r.folder) / "results.json"
        saved = json.loads(results.read_text(encoding="utf-8"))
        del saved["platform"]                               # saved before Test Buddy recorded it
        results.write_text(json.dumps(saved), encoding="utf-8")
        text = bug_report(load_run(r.folder))
        self.assertIn("- Device: unknown (unknown)", text)
        self.assertNotIn("Android", text)


class VisualTests(unittest.TestCase):
    def test_compare(self):
        from PIL import Image, ImageDraw
        from testbuddy.visual import compare
        with tempfile.TemporaryDirectory() as tmp:
            base = Image.new("RGB", (400, 800), "white")
            ImageDraw.Draw(base).rectangle((50, 300, 350, 360), fill="navy")
            base.save(f"{tmp}/a.png")
            same = base.copy()
            ImageDraw.Draw(same).text((5, 5), "12:01", fill="black")                  # status bar: ignored
            same.save(f"{tmp}/b.png")
            changed = base.copy()
            ImageDraw.Draw(changed).rectangle((50, 500, 350, 600), fill="red")
            changed.save(f"{tmp}/c.png")
            r1 = compare(f"{tmp}/a.png", f"{tmp}/b.png")
            self.assertFalse(r1["changed"])
            r2 = compare(f"{tmp}/a.png", f"{tmp}/c.png", f"{tmp}/diff.png")
            self.assertTrue(r2["changed"])
            self.assertEqual(len(r2["boxes"]), 1)
            x1, y1, x2, y2 = r2["boxes"][0]
            self.assertTrue(x1 <= 50 and y1 <= 500 and x2 >= 350 and y2 >= 600)
            self.assertTrue(Path(f"{tmp}/diff.png").exists())
            # a colour change with the same brightness (dark red -> dark green) must be seen too
            red, green = base.copy(), base.copy()
            ImageDraw.Draw(red).rectangle((50, 500, 350, 600), fill=(128, 0, 0))
            ImageDraw.Draw(green).rectangle((50, 500, 350, 600), fill=(0, 65, 0))
            red.save(f"{tmp}/r.png")
            green.save(f"{tmp}/g.png")
            self.assertTrue(compare(f"{tmp}/r.png", f"{tmp}/g.png")["changed"])


if __name__ == "__main__":
    unittest.main()
