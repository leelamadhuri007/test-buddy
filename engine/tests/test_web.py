"""Website testing: plans, locators, and real runs in a headless browser against the local Buddy Shop demo.
The browser tests are skipped when Playwright or its Chromium browser is not installed."""
import os
import shutil
import tempfile
import unittest
from pathlib import Path

from testbuddy.doctor import web_check
from testbuddy.locators import LocatorError, android_strategy, parse_locator
from testbuddy.plan import PlanError, plan_from_dict
from testbuddy.screen import best_locator, parse

EXAMPLES = Path(__file__).resolve().parents[1] / "examples"
BROWSER = web_check()["ok"] is True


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
        from testbuddy.drivers import driver_for
        from testbuddy.runner import run_plan
        plan = web_plan(steps, self.url)
        return run_plan(plan, driver_for(plan), out_root=self.out, timeout=timeout, approve=lambda s, why: False)

    def test_demo_cart_plan_passes(self):
        from testbuddy.drivers import driver_for
        from testbuddy.plan import load_plan
        from testbuddy.runner import run_plan
        plan = load_plan(EXAMPLES / "web-demo-cart.json")
        plan.url = self.url
        os.environ["TB_WEB_PASSWORD"] = "buddy123"
        try:
            r = run_plan(plan, driver_for(plan), out_root=self.out, timeout=5)
        finally:
            del os.environ["TB_WEB_PASSWORD"]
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
        from testbuddy.drivers.web import WebDriver
        from testbuddy.locators import parse_locator as L
        d = WebDriver(self.url)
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
        from testbuddy.drivers import driver_for
        from testbuddy.runner import run_plan
        plan = web_plan([{"action": "back"}], "http://127.0.0.1:9/nothing/")
        r = run_plan(plan, driver_for(plan), out_root=self.out, timeout=1)
        self.assertEqual(r.status, "ERROR")
        self.assertEqual(r.diagnosis["category"], "ENVIRONMENT")
        self.assertIn("website", r.diagnosis["title"])


if __name__ == "__main__":
    unittest.main()
