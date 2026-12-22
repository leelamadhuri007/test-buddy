"""API testing: plans, the JSON path reader, and real runs against the local Buddy Shop demo API.
No browser or device needed."""
import os
import shutil
import tempfile
import unittest
from pathlib import Path

from testbuddy.drivers import driver_for
from testbuddy.drivers.api import as_text, lookup, mask_json
from testbuddy.plan import PlanError, load_plan, plan_from_dict
from testbuddy.runner import run_plan
from testbuddy.safety import preapproved_api_change

EXAMPLES = Path(__file__).resolve().parents[1] / "examples"
LOGIN = [{"action": "request", "target": "POST /login",
          "body": {"email": "demo@example.com", "password": "{{env:TB_TEST_API_PW}}"}},
         {"action": "check_status", "value": "200"},
         {"action": "save", "target": "json=token", "value": "token"}]
AUTH = {"Authorization": "Bearer {{token}}"}



def API_CHANGES_ONLY(step, why):
    """What `testbuddy run --approve-api-changes` approves: plain POST/PUT/PATCH; never deleting, paying or ordering."""
    return preapproved_api_change(step, why)

class ApiPlanTests(unittest.TestCase):
    def test_paths(self):
        data = {"items": [{"name": "Lamp", "price": 24.5, "ok": True}], "count": 2}
        self.assertEqual(lookup(data, "items[0].name"), "Lamp")
        self.assertEqual(lookup(data, "items.0.name"), "Lamp")
        self.assertEqual(lookup(data, "$.items[0].price"), 24.5)
        self.assertEqual(lookup(data, "items.length"), 1)
        self.assertEqual(lookup(data, "items[-1].name"), "Lamp")
        for bad in ("items[1].name", "nope", "count.x"):
            with self.assertRaises(KeyError):
                lookup(data, bad)
        self.assertEqual([as_text(v) for v in (True, 3, 24.5, None, "x")], ["true", "3", "24.5", "null", "x"])

    def test_secret_fields_are_masked_but_templates_kept(self):
        masked = mask_json({"password": "pw", "token": "abc", "user": {"api_key": "k"}, "secret": "{{env:X}}",
                            "name": "demo"})
        self.assertEqual(masked, {"password": "•••", "token": "•••", "user": {"api_key": "•••"},
                                  "secret": "{{env:X}}", "name": "demo"})

    def test_validation(self):
        with self.assertRaises(PlanError) as e:
            plan_from_dict({"name": "a", "platform": "api", "app": {"url": "http://x/"},
                            "steps": [{"action": "check_status", "value": "ok"},
                                      {"action": "check", "target": "id=x"},
                                      {"action": "request", "target": "GET /x", "body": "{not json"}]})
        text = str(e.exception)
        self.assertIn("status like 200", text)
        self.assertIn("json=path", text)
        self.assertIn("not valid JSON", text)
        with self.assertRaises(PlanError):                          # API targets in an Android plan
            plan_from_dict({"name": "a", "steps": [{"action": "check", "target": "json=x"}]})
        with self.assertRaises(PlanError):
            plan_from_dict({"name": "a", "platform": "api", "steps": [{"action": "wait", "value": "1"}]})

    def test_examples_are_valid(self):
        for name in ("api-demo-cart.json", "api-demo-quantity-bug.json"):
            self.assertEqual(load_plan(EXAMPLES / name).platform, "api")


class ApiRunTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from testbuddy.demo_site import start
        cls.server, shop = start()
        cls.url = shop + "api/"

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()

    def setUp(self):
        self.out = tempfile.mkdtemp()
        os.environ["TB_TEST_API_PW"] = "buddy123"
        os.environ["TB_PLAN_VARIABLES"] = "TB_TEST_API_PW, TB_WEB_PASSWORD"

    def tearDown(self):
        os.environ.pop("TB_TEST_API_PW", None)
        os.environ.pop("TB_PLAN_VARIABLES", None)
        shutil.rmtree(self.out, ignore_errors=True)

    def run_steps(self, steps, approve=None, url=None):
        approve = approve or API_CHANGES_ONLY
        plan = plan_from_dict({"name": "api", "platform": "api", "app": {"url": url or self.url}, "steps": steps})
        return run_plan(plan, driver_for(plan), out_root=self.out, timeout=2, approve=approve)

    def all_files(self, r) -> str:
        return "".join(p.read_text(encoding="utf-8", errors="replace")
                       for p in Path(r.folder).rglob("*") if p.is_file())

    def test_example_cart_plan_passes_and_keeps_secrets_out(self):
        plan = load_plan(EXAMPLES / "api-demo-cart.json")
        plan.url = self.url
        os.environ["TB_WEB_PASSWORD"] = "buddy123"
        try:
            r = run_plan(plan, driver_for(plan), out_root=self.out, approve=API_CHANGES_ONLY)
        finally:
            del os.environ["TB_WEB_PASSWORD"]
        self.assertEqual(r.status, "PASSED", r.message)
        from testbuddy.report import write_report
        write_report(r)
        files = self.all_files(r)
        self.assertNotIn("buddy123", files)
        import re
        self.assertIsNone(re.search(r"[0-9a-f]{32}", files), "the login token was saved somewhere")
        self.assertTrue(r.steps[0].response.endswith(".http.txt"))

    def test_quantity_bug_is_an_app_bug_with_fix(self):
        r = self.run_steps(LOGIN + [
            {"action": "request", "target": "POST /cart", "headers": AUTH, "body": {"product_id": 3, "quantity": 2}},
            {"action": "check", "target": "json=total", "value": "49"}])
        self.assertEqual(r.status, "FAILED")
        self.assertEqual((r.steps[-1].expected, r.steps[-1].actual), ("49", "24.5"))
        self.assertEqual(r.diagnosis["category"], "APP_BUG")
        self.assertEqual(r.diagnosis["suggestions"][0]["fix"], {"step": 5, "value": "24.5"})

    def test_server_error_is_an_app_bug(self):
        r = self.run_steps(LOGIN + [
            {"action": "request", "target": "POST /cart", "headers": AUTH, "body": {"product_id": 4}},
            {"action": "check_status", "value": "201"}])
        self.assertEqual(r.diagnosis["category"], "APP_BUG")
        self.assertIn("500", r.diagnosis["explanation"])
        self.assertIn("Internal server error", r.diagnosis["explanation"])
        from testbuddy.bugreport import bug_report
        report = bug_report(r)
        self.assertIn("## Request and answer", report)
        self.assertNotIn("buddy123", report)

    def test_wrong_password_is_a_setup_problem(self):
        os.environ["TB_TEST_API_PW"] = "wrong"
        r = self.run_steps(LOGIN)
        self.assertEqual(r.diagnosis["category"], "ENVIRONMENT")
        self.assertIn("login was refused", r.diagnosis["title"])

    def test_missing_token_is_a_test_problem(self):
        r = self.run_steps([{"action": "request", "target": "GET /cart"}, {"action": "check_status", "value": "200"}])
        self.assertEqual((r.diagnosis["category"], r.steps[1].actual), ("TEST_PROBLEM", "401"))
        self.assertIn("token", r.diagnosis["explanation"])

    def test_renamed_field_gets_a_fix(self):
        r = self.run_steps([{"action": "request", "target": "GET /products/2"},
                            {"action": "check", "target": "json=product_name", "value": "Bike Light"}])
        self.assertEqual(r.status, "FAILED")
        self.assertEqual(r.diagnosis["category"], "TEST_PROBLEM")
        self.assertEqual(r.diagnosis["suggestions"][0]["fix"], {"step": 2, "target": "json=name"})

    def test_slow_answer(self):
        r = self.run_steps([{"action": "request", "target": "GET /slow"}, {"action": "check_time", "value": "1000"}])
        self.assertEqual((r.status, r.diagnosis["category"], r.diagnosis["sure"]), ("FAILED", "SLOW", "certain"))

    def test_wrong_path_is_a_test_problem(self):
        r = self.run_steps([{"action": "request", "target": "GET /prodcts"}, {"action": "check_status", "value": "200"}])
        self.assertEqual(r.diagnosis["category"], "TEST_PROBLEM")
        self.assertIn("not found", r.diagnosis["title"])

    def test_delete_needs_approval(self):
        steps = LOGIN + [{"action": "request", "target": "DELETE /cart", "headers": AUTH},
                         {"action": "check_status", "value": "204"}]
        self.assertEqual(self.run_steps(steps).status, "BLOCKED")
        self.assertEqual(self.run_steps(steps, approve=lambda s, why: True).status, "PASSED")

    def test_values_flow_between_steps(self):
        r = self.run_steps([{"action": "request", "target": "GET /products"},
                            {"action": "save", "target": "json=products[2].id", "value": "lamp"},
                            {"action": "request", "target": "GET /products/{{lamp}}"},
                            {"action": "check", "target": "json=name", "value": "Desk Lamp"},
                            {"action": "check", "target": "json=id", "value": "{{lamp}}"},
                            {"action": "check", "target": "header=Content-Type", "value": "application/json"},
                            {"action": "check_not_shown", "target": "json=error"}])
        self.assertEqual(r.status, "PASSED", r.message)

    def test_unsaved_value_and_missing_secret(self):
        r = self.run_steps([{"action": "request", "target": "GET /products/{{nothing}}"}])
        self.assertEqual(r.diagnosis["category"], "TEST_PROBLEM")
        del os.environ["TB_TEST_API_PW"]
        r = self.run_steps(LOGIN)
        self.assertEqual(r.diagnosis["category"], "ENVIRONMENT")
        self.assertIn("TB_TEST_API_PW", r.diagnosis["title"])

    def test_unreachable_api(self):
        r = self.run_steps([{"action": "request", "target": "GET /x"}], url="http://127.0.0.1:9/api/")
        self.assertEqual((r.status, r.diagnosis["category"]), ("ERROR", "ENVIRONMENT"))
        self.assertIn("API", r.diagnosis["title"])


if __name__ == "__main__":
    unittest.main()
