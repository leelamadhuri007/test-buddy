"""Tests for the engine, on the fake device (no emulator needed). Run from the engine folder:

    python -m unittest discover -s tests -v
"""
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from testbuddy.drivers import DriverError
from testbuddy.drivers.fake import FakeDriver
from testbuddy.locators import LocatorError, android_strategy, parse_locator
from testbuddy.plan import PlanError, Step, plan_from_dict
from testbuddy.report import write_report
from testbuddy.runner import BLOCKED, ERROR, FAILED, PASSED, SKIPPED, run_plan
from testbuddy.safety import needs_approval

SHOP = {
    "start": "catalog",
    "screens": {
        "catalog": {"elements": [
            {"id": "productTV", "text": "Products"},
            {"id": "titleTV", "text": "Sauce Labs Backpack"},
            {"id": "productIV", "desc": "Product image", "goto": "product"},
            {"id": "cartRL", "desc": "Cart", "goto": "cart"}]},
        "product": {"elements": [
            {"id": "productTV", "text": "Sauce Labs Backpack"},
            {"id": "cartBt", "text": "Add to cart", "sets": {"cartTV": "1"}},
            {"id": "cartTV", "text": ""},
            {"id": "cartRL", "desc": "Cart", "goto": "cart"}]},
        "cart": {"elements": [
            {"id": "productTV", "text": "My Cart"},
            {"id": "nameET", "text": ""},
            {"id": "placeOrderBtn", "text": "Place Order", "goto": "done"}]},
        "done": {"elements": [{"id": "completeTV", "text": "Checkout Complete"}]},
    },
}


def plan(*steps, name="Add backpack"):
    return plan_from_dict({"name": name, "app": {"package": "com.example.shop"}, "steps": list(steps)})


GOOD = [
    {"action": "tap", "target": "id=productIV", "description": "Open the backpack"},
    {"action": "check", "target": "id=productTV", "value": "Sauce Labs Backpack"},
    {"action": "tap", "target": "id=cartBt", "description": "Add to cart"},
    {"action": "check", "target": "id=cartTV", "value": "1", "description": "Cart badge shows 1"},
    {"action": "tap", "target": "id=cartRL"},
    {"action": "check", "target": "text=My Cart"},
]


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.out = self.tmp.name

    def tearDown(self):
        self.tmp.cleanup()


class PlanTests(unittest.TestCase):
    def test_valid_plan(self):
        p = plan(*GOOD)
        self.assertEqual(len(p.steps), 6)
        self.assertEqual(p.app_package, "com.example.shop")

    def test_every_problem_is_reported(self):
        with self.assertRaises(PlanError) as e:
            plan_from_dict({"steps": [{"action": "jump"}, {"action": "tap"}, {"action": "type", "target": "id=x"},
                                      {"action": "wait", "value": "99"}, {"action": "tap", "target": "name=x"}]})
        msg = str(e.exception)
        for part in ("'name' is missing", "unknown action 'jump'", "step 2 (tap): 'target' is missing",
                     "step 3 (type): 'value' is missing", "step 4 (wait)", "step 5 (tap): 'name=x' is not a locator"):
            self.assertIn(part, msg)

    def test_secret_value_is_hidden(self):
        s = Step("type", "id=passwordET", "env:TB_PASSWORD")
        self.assertTrue(s.secret)
        self.assertNotIn("TB_PASSWORD_VALUE", s.summary())
        self.assertIn("hidden", s.shown_value())


class LocatorTests(unittest.TestCase):
    def test_parse(self):
        self.assertEqual(str(parse_locator("id=cartBt|2")), "id=cartBt|2")
        self.assertEqual(parse_locator("text=My Cart").value, "My Cart")
        with self.assertRaises(LocatorError):
            parse_locator("cartBt")

    def test_android_strategies(self):
        self.assertEqual(android_strategy(parse_locator("id=cartBt"), "com.x"), ("id", "com.x:id/cartBt"))
        self.assertEqual(android_strategy(parse_locator("id=other:id/b"), "com.x"), ("id", "other:id/b"))
        self.assertEqual(android_strategy(parse_locator('text=Say "hi"'), "com.x")[1],
                         'new UiSelector().text("Say \\"hi\\"")')
        self.assertEqual(android_strategy(parse_locator("desc=Cart"), ""), ("accessibility id", "Cart"))


class SafetyTests(unittest.TestCase):
    def test_risky_steps(self):
        self.assertIsNotNone(needs_approval(Step("tap", "id=placeOrderBtn")))
        self.assertIsNotNone(needs_approval(Step("tap", "text=Transfer", description="send 100 to account B")))
        self.assertIsNotNone(needs_approval(Step("tap", "id=btn_delete_account")))

    def test_normal_steps(self):
        self.assertIsNone(needs_approval(Step("tap", "id=cartBt", description="Add to cart")))
        self.assertIsNone(needs_approval(Step("check", "text=Place Order")))     # checks never act
        self.assertIsNone(needs_approval(Step("tap", "id=productIV")))


class RunnerTests(Base):
    def test_all_steps_pass(self):
        d = FakeDriver(SHOP)
        r = run_plan(plan(*GOOD), d, self.out)
        self.assertEqual(r.status, PASSED, r.message)
        self.assertEqual([s.status for s in r.steps], [PASSED] * 6)
        self.assertTrue(d.stopped)
        folder = Path(r.folder)
        self.assertTrue((folder / "screens" / "00-start.png").exists())
        self.assertTrue(all((folder / s.screenshot).exists() for s in r.steps))
        saved = json.loads((folder / "results.json").read_text(encoding="utf-8"))
        self.assertEqual(saved["status"], PASSED)

    def test_wrong_text_fails_and_stops(self):
        steps = GOOD[:3] + [{"action": "check", "target": "id=cartTV", "value": "2"}] + GOOD[4:]
        r = run_plan(plan(*steps), FakeDriver(SHOP), self.out)
        self.assertEqual(r.status, FAILED)
        self.assertEqual(r.steps[3].status, FAILED)
        self.assertEqual((r.steps[3].expected, r.steps[3].actual), ("2", "1"))
        self.assertIn('shows "1", expected "2"', r.message)
        self.assertEqual([s.status for s in r.steps[4:]], [SKIPPED, SKIPPED])
        self.assertTrue((Path(r.folder) / r.steps[3].page_source).exists())

    def test_missing_element_fails(self):
        r = run_plan(plan({"action": "tap", "target": "id=nope"}), FakeDriver(SHOP), self.out, timeout=0)
        self.assertEqual(r.status, FAILED)
        self.assertIn("element not found: id=nope", r.steps[0].message)

    def test_check_not_shown(self):
        ok = run_plan(plan({"action": "check_not_shown", "target": "text=My Cart"}), FakeDriver(SHOP), self.out)
        self.assertEqual(ok.status, PASSED)
        bad = run_plan(plan({"action": "check_not_shown", "target": "text=Products"}), FakeDriver(SHOP), self.out)
        self.assertEqual(bad.status, FAILED)

    def test_risky_step_blocked_without_approval(self):
        steps = [{"action": "tap", "target": "id=cartRL"}, {"action": "tap", "target": "id=placeOrderBtn"},
                 {"action": "check", "target": "text=Checkout Complete"}]
        d = FakeDriver(SHOP)
        r = run_plan(plan(*steps), d, self.out)
        self.assertEqual(r.status, BLOCKED)
        self.assertEqual([s.status for s in r.steps], [PASSED, BLOCKED, SKIPPED])
        self.assertNotIn(("tap", "id=placeOrderBtn"), d.actions)              # never tapped

    def test_risky_step_runs_when_approved(self):
        asked = []
        steps = [{"action": "tap", "target": "id=cartRL"}, {"action": "tap", "target": "id=placeOrderBtn"},
                 {"action": "check", "target": "text=Checkout Complete"}]
        r = run_plan(plan(*steps), FakeDriver(SHOP), self.out, approve=lambda s, why: asked.append(why) or True)
        self.assertEqual(r.status, PASSED)
        self.assertEqual(len(asked), 1)
        self.assertIn("approved", r.steps[1].message)

    def test_secret_typed_but_never_saved(self):
        os.environ["TB_TEST_SECRET"] = "s3cret-Value-42"
        os.environ["TB_PLAN_VARIABLES"] = "TB_TEST_SECRET"
        try:
            steps = [{"action": "tap", "target": "id=cartRL"},
                     {"action": "type", "target": "id=nameET", "value": "env:TB_TEST_SECRET"}]
            d = FakeDriver(SHOP)
            r = run_plan(plan(*steps), d, self.out)
            self.assertEqual(r.status, PASSED)
            self.assertEqual(d.typed["nameET"], "s3cret-Value-42")
            report = write_report(r)
            for f in (Path(r.folder) / "results.json", report):
                self.assertNotIn("s3cret-Value-42", f.read_text(encoding="utf-8"))
        finally:
            del os.environ["TB_TEST_SECRET"], os.environ["TB_PLAN_VARIABLES"]

    def test_missing_secret_fails_clearly(self):
        os.environ.pop("TB_NOT_SET", None)
        steps = [{"action": "tap", "target": "id=cartRL"},
                 {"action": "type", "target": "id=nameET", "value": "env:TB_NOT_SET"}]
        with mock.patch.dict(os.environ, {"TB_PLAN_VARIABLES": "TB_NOT_SET"}):
            r = run_plan(plan(*steps), FakeDriver(SHOP), self.out)
        self.assertEqual(r.status, FAILED)
        self.assertIn("TB_NOT_SET is not set", r.steps[1].message)

    def test_device_error_is_not_a_test_failure(self):
        d = FakeDriver(SHOP, fail_start=True)
        r = run_plan(plan(*GOOD), d, self.out)
        self.assertEqual(r.status, ERROR)
        self.assertIn("Device problem", r.message)
        self.assertTrue(d.stopped)

    def test_back(self):
        steps = [{"action": "tap", "target": "id=productIV"}, {"action": "back"},
                 {"action": "check", "target": "id=productTV", "value": "Products"}]
        self.assertEqual(run_plan(plan(*steps), FakeDriver(SHOP), self.out).status, PASSED)


class ReportTests(Base):
    def test_report_shows_failure_and_screens(self):
        steps = GOOD[:3] + [{"action": "check", "target": "id=cartTV", "value": "2", "description": "Badge 2"}]
        r = run_plan(plan(*steps), FakeDriver(SHOP), self.out)
        html = write_report(r).read_text(encoding="utf-8")
        self.assertIn("Failed", html)
        self.assertIn("Step 4 failed", html)
        self.assertIn("screens/04.png", html)
        self.assertIn("screens/00-start.png", html)
        self.assertIn("Badge 2", html)


if __name__ == "__main__":
    unittest.main()
