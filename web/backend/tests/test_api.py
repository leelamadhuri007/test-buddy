"""Web API tests on the fake device (no emulator needed). From web/backend:

    ..\\..\\.venv\\Scripts\\python -m unittest discover -s tests -v
"""
import json
import os
import tempfile
import time
import unittest
from unittest import mock

from fastapi.testclient import TestClient

from testbuddy.drivers.fake import FakeDriver
from testbuddy.safety import API_CHANGE
from testbuddy_web.app import EXAMPLES, create_app

SHOP = {
    "start": "catalog",
    "screens": {
        "catalog": {"elements": [{"id": "productTV", "text": "Products"},
                                 {"id": "productIV", "desc": "Product", "goto": "product"},
                                 {"id": "cartRL", "desc": "Cart", "goto": "cart"}]},
        "product": {"elements": [{"id": "productTV", "text": "Sauce Labs Backpack"},
                                 {"id": "cartBt", "text": "Add to cart", "sets": {"cartTV": "1"}},
                                 {"id": "cartTV", "text": ""}]},
        "cart": {"elements": [{"id": "productTV", "text": "My Cart"},
                              {"id": "placeOrderBtn", "text": "Place Order", "goto": "done"},
                              {"id": "pinET", "text": "", "editable": True, "password": True}]},
        "done": {"elements": [{"id": "completeTV", "text": "Checkout Complete"}]},
    },
}

GOOD = {"name": "Add backpack", "app": {"package": "com.example.shop"}, "steps": [
    {"action": "tap", "target": "id=productIV"},
    {"action": "check", "target": "id=productTV", "value": "Sauce Labs Backpack"},
    {"action": "tap", "target": "id=cartBt"},
    {"action": "check", "target": "id=cartTV", "value": "1"}]}

RISKY = {"name": "Order", "app": {"package": "com.example.shop"}, "steps": [
    {"action": "tap", "target": "id=cartRL"},
    {"action": "tap", "target": "id=placeOrderBtn"},
    {"action": "check", "target": "text=Checkout Complete"}]}


def fake_doctor(url):
    return [{"name": "Appium server", "ok": True, "detail": url}]


ADMIN = {"username": "admin", "display_name": "Admin", "password": "blue kettle 7781"}


def logged_in(app, username: str = "admin", password: str = "blue kettle 7781") -> TestClient:
    """A client that sends the page header and is logged in (creating the first admin when needed)."""
    c = TestClient(app, headers={"X-TestBuddy": "1"})
    if c.get("/api/auth/state").json()["setup_needed"]:
        r = c.post("/api/auth/setup", json=ADMIN)
    else:
        r = c.post("/api/auth/login", json={"username": username, "password": password})
    assert r.status_code == 200, r.text
    return c


class ApiTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.app = create_app(self.tmp.name, driver_factory=lambda plan, s: FakeDriver(SHOP), doctor=fake_doctor)
        self.c = logged_in(self.app)

    def tearDown(self):
        for t in self.app.state.manager.threads:
            t.join(10)
        self.tmp.cleanup()

    def wait(self, run_id, until=("PASSED", "FAILED", "BLOCKED", "ERROR"), seconds=10):
        end = time.time() + seconds
        while time.time() < end:
            r = self.c.get(f"/api/runs/{run_id}").json()
            if r["status"] in until:
                return r
            time.sleep(0.05)
        self.fail(f"run {run_id} stuck in {r['status']}")

    def make(self, body):
        r = self.c.post("/api/plans", json={"plan": body})
        self.assertEqual(r.status_code, 201, r.text)
        return r.json()["id"]

    def test_plan_crud(self):
        pid = self.make(GOOD)
        self.assertEqual(self.c.get("/api/plans").json()[0]["steps"], 4)
        body = dict(GOOD, name="Renamed")
        self.assertEqual(self.c.put(f"/api/plans/{pid}", json={"plan": body}).json()["name"], "Renamed")
        self.assertEqual(self.c.delete(f"/api/plans/{pid}").status_code, 204)
        self.assertEqual(self.c.get(f"/api/plans/{pid}").status_code, 404)

    def test_bad_plan_lists_every_problem(self):
        r = self.c.post("/api/plans", json={"plan": {"steps": [{"action": "jump"}, {"action": "tap"}]}})
        self.assertEqual(r.status_code, 422)
        errors = r.json()["detail"]["errors"]
        self.assertTrue(any("name" in e for e in errors))
        self.assertTrue(any("jump" in e for e in errors))
        self.assertTrue(any("target" in e for e in errors))

    def test_run_passes_and_serves_files(self):
        pid = self.make(GOOD)
        run_id = self.c.post(f"/api/plans/{pid}/run").json()["run_id"]
        r = self.wait(run_id)
        self.assertEqual(r["status"], "PASSED", r["message"])
        self.assertEqual([s["status"] for s in r["steps"]], ["PASSED"] * 4)
        self.assertEqual(self.c.get(f"/api/runs/{run_id}/files/screens/01.png").status_code, 200)
        self.assertIn("Test Buddy report", self.c.get(f"/api/runs/{run_id}/files/report.html").text)
        for sneaky in ("%2e%2e/%2e%2e/testbuddy.db", "..%5c..%5ctestbuddy.db", "C:%5cWindows%5cwin.ini"):
            self.assertEqual(self.c.get(f"/api/runs/{run_id}/files/{sneaky}").status_code, 404, sneaky)
        s = self.c.get("/api/summary").json()
        self.assertEqual((s["runs"], s["pass_rate"]), (1, 100))
        self.assertEqual(self.c.get("/api/plans").json()[0]["last_status"], "PASSED")

    def test_wrong_value_fails(self):
        body = dict(GOOD, steps=GOOD["steps"][:3] + [{"action": "check", "target": "id=cartTV", "value": "2"}])
        run_id = self.c.post(f"/api/plans/{self.make(body)}/run").json()["run_id"]
        r = self.wait(run_id)
        self.assertEqual(r["status"], "FAILED")
        self.assertIn('expected "2"', r["message"])

    def test_risky_step_waits_then_blocked(self):
        run_id = self.c.post(f"/api/plans/{self.make(RISKY)}/run").json()["run_id"]
        r = self.wait(run_id, until=("WAITING_APPROVAL",))
        self.assertIn("buys or orders", r["approval"]["reason"])
        self.assertEqual(self.c.post(f"/api/runs/{run_id}/approval", json={"approve": False}).status_code, 200)
        r = self.wait(run_id)
        self.assertEqual(r["status"], "BLOCKED")
        self.assertEqual([s["status"] for s in r["steps"]], ["PASSED", "BLOCKED", "SKIPPED"])

    def test_risky_step_approved(self):
        run_id = self.c.post(f"/api/plans/{self.make(RISKY)}/run").json()["run_id"]
        self.wait(run_id, until=("WAITING_APPROVAL",))
        self.c.post(f"/api/runs/{run_id}/approval", json={"approve": True})
        self.assertEqual(self.wait(run_id)["status"], "PASSED")

    def test_one_run_at_a_time(self):
        pid = self.make(RISKY)
        run_id = self.c.post(f"/api/plans/{pid}/run").json()["run_id"]
        self.wait(run_id, until=("WAITING_APPROVAL",))
        self.assertEqual(self.c.post(f"/api/plans/{pid}/run").status_code, 409)
        self.c.post(f"/api/runs/{run_id}/approval", json={"approve": False})
        self.wait(run_id)

    def test_examples(self):
        names = [e["file"] for e in self.c.get("/api/examples").json()]
        self.assertIn("demo-cart.json", names)

    def test_approval_when_not_waiting(self):
        self.assertEqual(self.c.post("/api/runs/999/approval", json={"approve": True}).status_code, 404)
        pid = self.c.post("/api/plans", json={"plan": GOOD}).json()["id"]
        run_id = self.c.post(f"/api/plans/{pid}/run").json()["run_id"]
        self.wait(run_id)
        self.assertEqual(self.c.post(f"/api/runs/{run_id}/approval", json={"approve": True}).status_code, 409)

    def test_driver_problem_is_error(self):
        app = create_app(self.tmp.name + "/b", driver_factory=lambda p, s: FakeDriver(SHOP, fail_start=True),
                         doctor=fake_doctor)
        c = logged_in(app)
        pid = c.post("/api/plans", json={"plan": GOOD}).json()["id"]
        run_id = c.post(f"/api/plans/{pid}/run").json()["run_id"]
        for t in app.state.manager.threads:
            t.join(10)
        self.assertEqual(c.get(f"/api/runs/{run_id}").json()["status"], "ERROR")

    def test_settings_and_doctor(self):
        self.assertEqual(self.c.get("/api/settings").json()["timeout"], "10")
        self.assertEqual(self.c.put("/api/settings", json={"timeout": 5}).json()["timeout"], "5.0")
        self.assertEqual(self.c.put("/api/settings", json={"app_path": "C:/nope.apk"}).status_code, 422)
        d = self.c.get("/api/doctor").json()
        self.assertTrue(d["ready"])
        st = self.c.get("/api/status").json()
        self.assertTrue(st["ai_available"])            # the AI agent exists (it needs a provider to work)


class StageThreeTests(ApiTests):
    """Recorder, fixes, baseline, visual comparison, flaky flag, bug report."""

    def rec(self, kind, y=None, **kw):
        body = {"kind": kind, **kw}
        if y is not None:
            body.update(x=500, y=y)
        return self.c.post("/api/recorder/action", json=body)

    def test_recorder_records_steps_and_saves_a_plan(self):
        s = self.c.post("/api/recorder/start", json={"package": "com.example.shop"}).json()
        self.assertTrue(s["active"])
        self.assertIn("id=productIV", [e["locator"] for e in s["elements"]])
        self.assertEqual(self.c.get("/api/recorder/screen.png").status_code, 200)
        self.assertEqual(self.c.post(f"/api/plans/{self.make(GOOD)}/run").status_code, 409)   # device busy
        s = self.rec("tap", 150).json()                                 # productIV (row 2 of the catalog)
        self.assertEqual(s["steps"][-1]["target"], "id=productIV")
        s = self.rec("check_text", 50).json()                           # productTV on the product screen
        self.assertEqual(s["steps"][-1], {"action": "check", "target": "id=productTV",
                                          "value": "Sauce Labs Backpack",
                                          "description": "Check product TV shows “Sauce Labs Backpack”"})
        self.assertEqual(self.rec("tap", 2000).status_code, 422)        # nothing there
        s = self.c.post("/api/recorder/undo").json()
        self.assertEqual(len(s["steps"]), 1)
        r = self.c.post("/api/recorder/save", json={"name": "Recorded"})
        self.assertEqual(r.status_code, 201, r.text)
        self.assertEqual(r.json()["plan"]["steps"][0]["target"], "id=productIV")
        self.assertFalse(self.c.get("/api/recorder").json()["active"])
        run_id = self.c.post(f"/api/plans/{r.json()['id']}/run").json()["run_id"]   # device free again
        self.assertEqual(self.wait(run_id)["status"], "PASSED")

    def test_recorder_asks_before_risky_tap_and_protects_passwords(self):
        self.c.post("/api/recorder/start", json={"package": "com.example.shop"})
        self.rec("tap", 250)                                            # cartRL -> cart screen
        s = self.rec("tap", 150).json()                                 # Place Order
        self.assertIn("buys or orders", s["needs_confirm"]["reason"])
        self.assertEqual(len(s["steps"]), 1)                             # not done, not recorded
        r = self.rec("type", 250, value="1234")                         # password field, plain text
        self.assertEqual(r.status_code, 422)
        self.assertIn("env:NAME", r.json()["detail"]["errors"][0])
        os.environ["TB_PIN_TEST"] = "9876"
        os.environ["TB_PLAN_VARIABLES"] = "TB_PIN_TEST"
        try:
            s = self.rec("type", 250, value="env:TB_PIN_TEST").json()
        finally:
            del os.environ["TB_PIN_TEST"], os.environ["TB_PLAN_VARIABLES"]
        self.assertEqual(s["steps"][-1]["value"], "env:TB_PIN_TEST")
        self.assertNotIn("9876", json.dumps(s))
        s = self.rec("tap", 150, confirm=True).json()
        self.assertEqual(s["steps"][-1]["target"], "id=placeOrderBtn")
        self.c.post("/api/recorder/stop")

    def test_failed_run_has_diagnosis_fix_and_bug_report(self):
        body = dict(GOOD, steps=[{"action": "tap", "target": "id=productImage"}])     # renamed element
        pid = self.make(body)
        run_id = self.c.post(f"/api/plans/{pid}/run").json()["run_id"]
        r = self.wait(run_id)
        self.assertEqual(r["diagnosis"]["category"], "TEST_PROBLEM")
        fix = r["diagnosis"]["suggestions"][0]["fix"]
        self.assertEqual(fix, {"step": 1, "target": "id=productIV"})
        rep = self.c.get(f"/api/runs/{run_id}/bug-report")
        self.assertEqual(rep.status_code, 200)
        self.assertIn("Steps to reproduce", rep.text)
        p = self.c.post(f"/api/runs/{run_id}/fix", json=fix).json()
        self.assertEqual(p["plan"]["steps"][0]["target"], "id=productIV")
        again = self.wait(self.c.post(f"/api/plans/{pid}/run").json()["run_id"])
        self.assertEqual(again["status"], "PASSED")
        self.assertEqual(self.c.post(f"/api/runs/{run_id}/fix", json=fix).status_code, 409)   # plan changed since

    def test_baseline_visual_and_flaky(self):
        pid = self.make(GOOD)
        first = self.wait(self.c.post(f"/api/plans/{pid}/run").json()["run_id"])
        self.assertEqual(self.c.put(f"/api/plans/{pid}/baseline", json={"run_id": first["id"]}).status_code, 200)
        second = self.wait(self.c.post(f"/api/plans/{pid}/run").json()["run_id"])
        v = self.c.get(f"/api/runs/{second['id']}/visual").json()
        self.assertEqual(v["baseline_run_id"], first["id"])
        self.assertEqual(len(v["steps"]), 4)
        self.assertEqual(v["changed"], 0)
        self.assertEqual(self.c.get(f"/api/runs/{second['id']}/files/{v['steps'][0]['diff']}").status_code, 200)
        self.assertFalse(self.c.get("/api/plans").json()[0]["flaky"])
        failing = FakeDriver(dict(SHOP, screens=dict(SHOP["screens"], product={"elements": [
            {"id": "productTV", "text": "Sauce Labs Backpack"}, {"id": "cartBt", "text": "Add to cart"},
            {"id": "cartTV", "text": ""}]})))
        self.app.state.manager.driver_factory = lambda plan, s: failing            # same plan, app misbehaves
        self.assertEqual(self.wait(self.c.post(f"/api/plans/{pid}/run").json()["run_id"])["status"], "FAILED")
        self.assertTrue(self.c.get("/api/plans").json()[0]["flaky"])
        bad = self.c.put(f"/api/plans/{pid}/baseline", json={"run_id": 9999})
        self.assertEqual(bad.status_code, 404)

    def test_visual_only_compares_png_files_inside_the_run_folder(self):
        from pathlib import Path
        pid = self.make(GOOD)
        first, second = (self.wait(self.c.post(f"/api/plans/{pid}/run").json()["run_id"]) for _ in range(2))
        self.c.put(f"/api/plans/{pid}/baseline", json={"run_id": first["id"]})
        db = self.app.state.db
        base, now = (Path(db.get_run(r["id"])["folder"]) for r in (first, second))
        shots = [s["screenshot"] for s in second["steps"]]
        (now / shots[0]).write_bytes(b"\xff\xd8\xff\xe0\x00\x10JFIF\x00" + b"\0" * 50)          # a JPEG called .png
        (base / shots[1]).write_bytes((base / shots[1]).read_bytes()[:40])                      # cut off
        (now.parent / "outside.png").write_bytes((now / shots[2]).read_bytes())                 # a PNG, but elsewhere
        real = db.get_run

        def get_run(run_id):
            r = real(run_id)
            if run_id == second["id"]:
                r["steps"][2]["screenshot"] = "../outside.png"
            return r
        db.get_run = get_run
        try:
            answer = self.c.get(f"/api/runs/{second['id']}/visual")
        finally:
            db.get_run = real
        self.assertEqual(answer.status_code, 200, answer.text)                                  # no crash
        v = answer.json()
        self.assertEqual([s["number"] for s in v["steps"]], [4])                                # the good one still works
        self.assertEqual(v["changed"], 0)
        self.assertIn("Not compared: step 1: the current screenshot is not a PNG image; "
                      "step 2: the baseline screenshot is damaged or cannot be read; "
                      "step 3: the screenshot is not in its run folder.", v["note"])
        self.assertNotIn(str(now.parent), answer.text)
        self.assertEqual([p.name for p in (now / "visual").glob("*.png")], ["04-diff.png"])


if __name__ == "__main__":
    unittest.main()


class StageFourTests(ApiTests):
    """Website testing: driver choice, website recording, the demo shop, examples."""

    def setUp(self):
        super().setUp()
        self.plans_seen = []

        def factory(plan, settings):
            self.plans_seen.append(plan)
            return FakeDriver(SHOP)
        self.app.state.manager.driver_factory = factory
        self.app.state.recorder.driver_factory = factory

    def test_demo_shop_is_served(self):
        r = self.c.get("/demo-shop/")
        self.assertEqual(r.status_code, 200)
        self.assertIn("Buddy Shop", r.text)
        self.assertEqual(self.c.get("/demo-shop/api/fail").status_code, 500)
        self.assertEqual(self.c.get("/demo-shop/api/stock").json(), {"stock": 5})

    def test_web_examples_point_at_this_server(self):
        ex = {e["file"]: e for e in self.c.get("/api/examples").json()}
        url = ex["web-demo-cart.json"]["plan"]["app"]["url"]
        self.assertEqual(url, "http://testserver/demo-shop/")

    def test_website_plan_is_validated_and_run(self):
        bad = {"name": "w", "platform": "web", "steps": [{"action": "back"}]}
        self.assertEqual(self.c.post("/api/plans", json={"plan": bad}).status_code, 422)
        plan = {"name": "w", "platform": "web", "app": {"url": "http://127.0.0.1:1/"},
                "steps": [{"action": "open", "value": "/cart"}, {"action": "press", "value": "Enter"}]}
        pid = self.c.post("/api/plans", json={"plan": plan}).json()["id"]
        run_id = self.c.post(f"/api/plans/{pid}/run").json()["run_id"]
        self.assertEqual(self.wait(run_id)["status"], "PASSED")
        self.assertEqual((self.plans_seen[-1].platform, self.plans_seen[-1].url), ("web", "http://127.0.0.1:1/"))

    def test_website_recording(self):
        self.assertEqual(self.c.post("/api/recorder/start", json={"url": "shop.example"}).status_code, 422)
        s = self.c.post("/api/recorder/start", json={"url": "http://127.0.0.1:1/shop/"}).json()
        self.assertEqual((s["platform"], s["url"]), ("web", "http://127.0.0.1:1/shop/"))
        self.assertEqual(self.plans_seen[-1].platform, "web")
        self.c.post("/api/recorder/action", json={"kind": "open", "value": "/cart"})
        s = self.c.post("/api/recorder/action", json={"kind": "press", "value": "Enter"}).json()
        self.assertEqual([st["action"] for st in s["steps"]], ["open", "press"])
        bad = self.c.post("/api/recorder/action", json={"kind": "press", "value": "Enter; rm"})
        self.assertEqual(bad.status_code, 422)
        r = self.c.post("/api/recorder/save", json={"name": "Web recorded"})
        self.assertEqual(r.status_code, 201, r.text)
        self.assertEqual(r.json()["plan"]["platform"], "web")
        self.assertEqual(r.json()["plan"]["app"], {"url": "http://127.0.0.1:1/shop/"})

    def test_open_is_refused_for_android_recordings(self):
        self.c.post("/api/recorder/start", json={"package": "com.example.shop"})
        r = self.c.post("/api/recorder/action", json={"kind": "open", "value": "/x"})
        self.assertEqual(r.status_code, 422)
        self.c.post("/api/recorder/stop")


def _browser_ready():
    from testbuddy.doctor import web_check
    return web_check()["ok"] is True


@unittest.skipUnless(_browser_ready(), "Playwright with Chromium is not installed")
class RealBrowserTests(unittest.TestCase):
    """The real driver (make_driver) against the demo shop, through the API."""

    def test_example_web_plan_runs_in_a_real_browser(self):
        from testbuddy.demo_site import start
        from testbuddy_web.app import create_app
        server, url = start()
        tmp = tempfile.TemporaryDirectory()
        try:
            app = create_app(tmp.name, doctor=fake_doctor)
            c = logged_in(app)
            plan = json.loads((EXAMPLES / "web-demo-broken-mug.json").read_text(encoding="utf-8"))
            plan["app"]["url"] = url
            pid = c.post("/api/plans", json={"plan": plan}).json()["id"]
            run_id = c.post(f"/api/plans/{pid}/run").json()["run_id"]
            for _ in range(120):
                run = c.get(f"/api/runs/{run_id}").json()
                if run["status"] in ("PASSED", "FAILED", "BLOCKED", "ERROR"):
                    break
                time.sleep(0.5)
            self.assertEqual(run["status"], "FAILED")
            self.assertEqual(run["diagnosis"]["category"], "APP_BUG")
            self.assertIn("JavaScript error", run["diagnosis"]["explanation"])
            self.assertIn("## Website errors", c.get(f"/api/runs/{run_id}/bug-report").text)
        finally:
            server.shutdown()
            tmp.cleanup()


class SeleniumSettingTests(ApiTests):
    def test_web_engine_setting_reaches_the_driver(self):
        self.assertEqual(self.c.get("/api/settings").json()["web_engine"], "playwright")
        bad = self.c.put("/api/settings", json={"web_engine": "cypress"})
        self.assertEqual(bad.status_code, 422)
        s = self.c.put("/api/settings", json={"web_engine": "selenium", "web_browser": "edge"}).json()
        self.assertEqual((s["web_engine"], s["web_browser"]), ("selenium", "edge"))
        from testbuddy.drivers.selenium_web import SeleniumWebDriver
        from testbuddy.plan import plan_from_dict
        from testbuddy_web.app import make_driver
        plan = plan_from_dict({"name": "w", "platform": "web", "app": {"url": "http://127.0.0.1:1/"},
                               "steps": [{"action": "back"}]})
        d = make_driver(plan, self.app.state.db.settings())
        self.assertIsInstance(d, SeleniumWebDriver)
        self.assertEqual(d.browser_name, "edge")


class StageFiveTests(unittest.TestCase):
    """API testing in the web app: the demo API, the API recorder, and running API plans (real HTTP)."""

    @classmethod
    def setUpClass(cls):
        from testbuddy.demo_site import start
        cls.server, shop = start()
        cls.api_url = shop + "api/"

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.app = create_app(self.tmp.name, doctor=fake_doctor)
        self.c = logged_in(self.app)
        os.environ["TB_TEST_API_PW"] = "buddy123"
        os.environ["TB_PLAN_VARIABLES"] = "TB_TEST_API_PW"

    def tearDown(self):
        os.environ.pop("TB_TEST_API_PW", None)
        os.environ.pop("TB_PLAN_VARIABLES", None)
        self.app.state.api_recorder.stop()
        self.tmp.cleanup()

    def wait(self, run_id, approve=()):
        """Wait for the run to end. Steps waiting for approval are approved, as a person would in the page, when
        their reason is one of `approve`; otherwise the run stays waiting (and the test fails)."""
        approved = []
        for _ in range(200):
            r = self.c.get(f"/api/runs/{run_id}").json()
            if r["status"] in ("PASSED", "FAILED", "BLOCKED", "ERROR"):
                r["approved"] = approved
                return r
            if r.get("approval") and r["approval"]["reason"] in approve:
                approved.append(r["approval"]["reason"])
                self.c.post(f"/api/runs/{run_id}/approval", json={"approve": True})
            time.sleep(0.05)
        self.fail("run did not finish")

    def test_demo_api_is_served_by_the_app(self):
        self.assertEqual(self.c.get("/demo-shop/api/products").json()["products"][0]["name"], "Trail Backpack")
        r = self.c.post("/demo-shop/api/login", json={"email": "demo@example.com", "password": "x"})
        self.assertEqual(r.status_code, 401)
        self.assertEqual(self.c.get("/demo-shop/api/fail").status_code, 500)
        ex = {e["file"]: e for e in self.c.get("/api/examples").json()}
        self.assertEqual(ex["api-demo-cart.json"]["plan"]["app"]["url"], "http://testserver/demo-shop/api/")

    def test_api_recorder_flow_and_run(self):
        a = "/api/api-recorder"
        self.assertEqual(self.c.post(a + "/start", json={"url": "not-a-url"}).status_code, 422)
        s = self.c.post(a + "/start", json={"url": self.api_url}).json()
        self.assertTrue(s["active"])
        bad = self.c.post(a + "/send", json={"method": "POST", "path": "/login",
                                             "body": '{"email": "demo@example.com", "password": "buddy123"}'})
        self.assertEqual(bad.status_code, 422)                          # plain password refused
        self.assertIn("env:NAME", bad.json()["detail"]["errors"][0])
        login = {"method": "POST", "path": "/login",
                 "body": '{"email": "demo@example.com", "password": "{{env:TB_TEST_API_PW}}"}'}
        s = self.c.post(a + "/send", json=login).json()
        self.assertEqual(s["needs_confirm"]["reason"], API_CHANGE)        # a POST asks first, not sent
        self.assertEqual(s["steps"], [])
        s = self.c.post(a + "/send", json={**login, "confirm": True}).json()
        self.assertEqual(s["answer"]["status"], 200)
        self.assertEqual(s["answer"]["json"]["token"], "•••")            # masked in the page
        self.c.post(a + "/check", json={"kind": "status"})
        self.assertEqual(self.c.post(a + "/check", json={"kind": "field", "path": "token"}).status_code, 422)
        s = self.c.post(a + "/save-value", json={"path": "token", "name": "token"}).json()
        self.assertEqual(s["saved"], ["token"])
        bad = self.c.post(a + "/send", json={"method": "GET", "path": "/cart",
                                             "headers": {"Authorization": "Bearer abc123"}})
        self.assertEqual(bad.status_code, 422)                          # literal token refused
        s = self.c.post(a + "/send", json={"method": "POST", "path": "/cart", "body": '{"product_id": 2}',
                                           "headers": {"Authorization": "Bearer {{token}}"}, "confirm": True}).json()
        self.assertEqual(s["answer"]["status"], 201)
        self.c.post(a + "/check", json={"kind": "field", "path": "items[0].name"})
        s = self.c.post(a + "/send", json={"method": "DELETE", "path": "/cart",
                                           "headers": {"Authorization": "Bearer {{token}}"}}).json()
        self.assertIn("deletes", s["needs_confirm"]["reason"])           # asks first, not sent
        self.assertEqual(len(s["steps"]), 5)
        r = self.c.post(a + "/save", json={"name": "Recorded API test"})
        self.assertEqual(r.status_code, 201, r.text)
        plan = r.json()["plan"]
        self.assertEqual(plan["platform"], "api")
        self.assertEqual([st["action"] for st in plan["steps"]],
                         ["request", "check_status", "save", "request", "check"])
        self.assertEqual(plan["steps"][4], {"action": "check", "target": "json=items[0].name", "value": "Bike Light",
                                            "description": "Check items[0].name"})
        run_id = self.c.post(f"/api/plans/{r.json()['id']}/run").json()["run_id"]
        run = self.wait(run_id, approve=(API_CHANGE,))
        self.assertEqual(run["status"], "PASSED", run["message"])
        self.assertEqual(run["approved"], [API_CHANGE, API_CHANGE])         # both POSTs waited for a person
        self.assertEqual(run["device"]["platform"], "API")
        text = self.c.get(f"/api/runs/{run_id}/files/{run['steps'][0]['response']}").text
        self.assertIn("•••", text)
        self.assertNotIn("buddy123", text)

    def test_failed_api_run_has_diagnosis_and_bug_report(self):
        plan = {"name": "mug", "platform": "api", "app": {"url": self.api_url}, "steps": [
            {"action": "request", "target": "POST /login",
             "body": {"email": "demo@example.com", "password": "{{env:TB_TEST_API_PW}}"}},
            {"action": "save", "target": "json=token", "value": "token"},
            {"action": "request", "target": "POST /cart", "headers": {"Authorization": "Bearer {{token}}"},
             "body": {"product_id": 4}},
            {"action": "check_status", "value": "201"}]}
        pid = self.c.post("/api/plans", json={"plan": plan}).json()["id"]
        run = self.wait(self.c.post(f"/api/plans/{pid}/run").json()["run_id"], approve=(API_CHANGE,))
        self.assertEqual(run["diagnosis"]["category"], "APP_BUG")
        report = self.c.get(f"/api/runs/{run['id']}/bug-report").text
        self.assertIn("## Request and answer", report)
        self.assertIn("HTTP 500", run["diagnosis"]["explanation"])


class StageSixTests(unittest.TestCase):
    """Jira and Slack buttons, against fake servers on this computer."""

    @classmethod
    def setUpClass(cls):
        import json as _json
        import threading
        from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
        from testbuddy.demo_site import start
        cls.sent = []

        class Fake(BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def do_GET(self):                                   # Jira search: nothing open yet
                cls.sent.append(("GET", self.path, b""))
                self._send(200, {"issues": []})

            def do_POST(self):
                body = self.rfile.read(int(self.headers.get("Content-Length") or 0))
                cls.sent.append(("POST", self.path, body))
                self._send(201 if self.path == "/rest/api/2/issue" else 200,
                           {"key": "QA-7"} if self.path == "/rest/api/2/issue" else {})

            def _send(self, code, data):
                b = _json.dumps(data).encode()
                self.send_response(code)
                self.send_header("Content-Length", str(len(b)))
                self.end_headers()
                self.wfile.write(b)

        cls.fake = ThreadingHTTPServer(("127.0.0.1", 0), Fake)
        threading.Thread(target=cls.fake.serve_forever, daemon=True).start()
        cls.base = f"http://127.0.0.1:{cls.fake.server_port}"
        cls.shop, addr = start()
        cls.api_url = addr + "api/"

    @classmethod
    def tearDownClass(cls):
        cls.fake.shutdown()
        cls.shop.shutdown()

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.c = logged_in(create_app(self.tmp.name, doctor=fake_doctor))
        self.sent.clear()
        self.keys = ("TB_SLACK_WEBHOOK", "TB_JIRA_URL", "TB_JIRA_PROJECT", "TB_JIRA_TOKEN", "TB_JIRA_EMAIL")
        for k in self.keys:
            os.environ.pop(k, None)

    def tearDown(self):
        for k in self.keys:
            os.environ.pop(k, None)
        self.tmp.cleanup()

    def failed_run(self):
        plan = {"name": "bad status", "platform": "api", "app": {"url": self.api_url}, "steps": [
            {"action": "request", "target": "GET /fail"}, {"action": "check_status", "value": "200"}]}
        pid = self.c.post("/api/plans", json={"plan": plan}).json()["id"]
        run_id = self.c.post(f"/api/plans/{pid}/run").json()["run_id"]
        for _ in range(200):
            r = self.c.get(f"/api/runs/{run_id}").json()
            if r["status"] in ("PASSED", "FAILED", "ERROR", "BLOCKED"):
                return r
            time.sleep(0.05)
        self.fail("run did not finish")

    def test_not_set_up(self):
        st = self.c.get("/api/integrations").json()
        self.assertFalse(st["slack"]["configured"] or st["jira"]["configured"])
        run = self.failed_run()
        r = self.c.post(f"/api/runs/{run['id']}/jira")
        self.assertEqual(r.status_code, 422)
        self.assertIn("TB_JIRA_URL", r.json()["detail"]["errors"][0])
        self.assertEqual(self.sent, [])

    def test_jira_and_slack_buttons(self):
        os.environ.update({"TB_SLACK_WEBHOOK": self.base + "/hook", "TB_JIRA_URL": self.base,
                           "TB_JIRA_PROJECT": "QA", "TB_JIRA_TOKEN": "tok-secret"})
        st = self.c.get("/api/integrations").json()
        self.assertTrue(st["jira"]["configured"])
        self.assertNotIn("tok-secret", str(st))
        run = self.failed_run()
        self.assertEqual(run["diagnosis"]["category"], "APP_BUG")
        self.assertEqual(run["integrations"], {})
        self.assertEqual(self.sent, [])                         # running sends nothing
        info = self.c.post(f"/api/runs/{run['id']}/jira").json()
        self.assertEqual((info["key"], info["url"]), ("QA-7", self.base + "/browse/QA-7"))
        self.assertEqual(self.c.post(f"/api/runs/{run['id']}/slack").status_code, 200)
        self.assertEqual(self.c.post("/api/integrations/slack/test").status_code, 200)
        again = self.c.get(f"/api/runs/{run['id']}").json()["integrations"]
        self.assertEqual(again["jira"]["key"], "QA-7")
        self.assertIn("sent", again["slack"])
        self.assertNotIn("tok-secret", str(again))
        slack = [b for m, p, b in self.sent if p == "/hook"]
        self.assertEqual(len(slack), 2)
        self.assertIn(b"bad status", slack[0])


class StageSixFiveTests(unittest.TestCase):
    """The AI agent page's API, with a scripted provider (no AI service is called)."""

    class Scripted:
        name, model, mock = "scripted", "test-model", False

        def __init__(self, answers):
            self.answers, self.calls = list(answers), 0

        def ask_json(self, system, prompt, schema, mock_answer=None):
            from testbuddy.ai import AIAnswer
            self.calls += 1
            return AIAnswer(self.answers.pop(0), self.name, self.model, False, 120, 80, 0.1, 0.002)

    def plan_answer(self, steps):
        return {"name": "AI: add backpack", "instruction": "Adds the backpack", "assumptions": ["ids guessed"],
                "questions": [], "steps": [{"target": "", "value": "", "body_json": "", "headers": [],
                                            "description": "", **s} for s in steps]}

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        clean = {k: v for k, v in os.environ.items() if not k.startswith(("TB_AI", "ANTHROPIC", "OPENAI", "GEMINI"))}
        p = mock.patch.dict(os.environ, clean, clear=True)
        p.start()
        self.addCleanup(p.stop)
        self.provider = None
        self.app = create_app(self.tmp.name, driver_factory=lambda plan, s: FakeDriver(SHOP), doctor=fake_doctor,
                              ai_provider=lambda: self.provider or __import__("testbuddy.ai", fromlist=["x"]).get_provider())
        self.c = logged_in(self.app)

    def tearDown(self):
        for _ in range(200):
            if not self.app.state.manager.busy():
                break
            time.sleep(0.05)
        self.tmp.cleanup()

    def wait(self, run_id, until=("PASSED", "FAILED", "BLOCKED", "ERROR")):
        for _ in range(200):
            r = self.c.get(f"/api/runs/{run_id}").json()
            if r["status"] in until:
                return r
            time.sleep(0.05)
        self.fail(f"run stayed {r['status']}")

    def test_off_says_so(self):
        s = self.c.get("/api/ai/status").json()
        self.assertFalse(s["configured"])
        self.assertEqual(s["usage"]["requests"], 0)
        r = self.c.post("/api/ai/draft", json={"request": "check it", "platform": "android"})
        self.assertEqual(r.status_code, 422)
        self.assertIn("TB_AI_PROVIDER", r.json()["detail"]["errors"][0])

    def test_draft_save_and_run(self):
        self.provider = self.Scripted([self.plan_answer([
            {"action": "tap", "target": "id=productIV", "description": "Open the product"},
            {"action": "tap", "target": "id=cartBt"},
            {"action": "check", "target": "id=cartTV", "value": "1"}])])
        r = self.c.post("/api/ai/draft", json={"request": "add the backpack to the cart", "platform": "android",
                                               "package": "com.example.shop"})
        self.assertEqual(r.status_code, 200, r.text)
        d = r.json()
        self.assertEqual((d["provider"], d["mock"], d["attempts"]), ("scripted", False, 1))
        self.assertEqual(d["plan"]["app"], {"package": "com.example.shop"})
        self.assertEqual(self.c.get("/api/plans").json(), [])          # drafting saves nothing
        u = self.c.get("/api/ai/status").json()["usage"]
        self.assertEqual((u["requests"], u["input_tokens"], u["output_tokens"]), (1, 120, 80))
        plan_id = self.c.post("/api/plans", json={"plan": d["plan"]}).json()["id"]
        run_id = self.c.post(f"/api/plans/{plan_id}/run").json()["run_id"]
        self.assertEqual(self.wait(run_id)["status"], "PASSED")

    def test_bad_plan_is_corrected_once_then_reported(self):
        bad = self.plan_answer([{"action": "fly", "target": "id=x"}])
        good = self.plan_answer([{"action": "check", "target": "text=Products"}])
        self.provider = self.Scripted([bad, good])
        d = self.c.post("/api/ai/draft", json={"request": "check", "platform": "android"}).json()
        self.assertEqual(d["attempts"], 2)
        self.provider = self.Scripted([bad, bad])
        r = self.c.post("/api/ai/draft", json={"request": "check", "platform": "android"})
        self.assertEqual(r.status_code, 422)
        self.assertIn("fly", r.json()["detail"]["errors"][0])
        u = self.c.get("/api/ai/status").json()["usage"]
        self.assertEqual((u["requests"], u["failed"]), (3, 1))

    def test_risky_steps_are_flagged_and_still_need_approval(self):
        self.provider = self.Scripted([self.plan_answer([
            {"action": "tap", "target": "id=cartRL"}, {"action": "tap", "target": "id=placeOrderBtn"}])])
        d = self.c.post("/api/ai/draft", json={"request": "order", "platform": "android"}).json()
        self.assertEqual(d["risky"][0]["step"], 2)
        plan_id = self.c.post("/api/plans", json={"plan": d["plan"]}).json()["id"]
        run_id = self.c.post(f"/api/plans/{plan_id}/run").json()["run_id"]
        self.assertEqual(self.wait(run_id, ("WAITING_APPROVAL",))["approval"]["reason"], "buys or orders something")
        self.c.post(f"/api/runs/{run_id}/approval", json={"approve": False})
        self.assertEqual(self.wait(run_id)["status"], "BLOCKED")

    def test_mock_is_labelled(self):
        os.environ["TB_AI_PROVIDER"] = "mock"
        s = self.c.get("/api/ai/status").json()
        self.assertTrue(s["mock"] and s["configured"])
        d = self.c.post("/api/ai/draft", json={"request": 'is "Products" shown', "platform": "android"}).json()
        self.assertTrue(d["mock"])
        self.assertTrue(d["plan"]["name"].startswith("MOCK"))
        self.assertEqual(self.c.get("/api/ai/status").json()["usage"]["requests"], 0)   # mock is not AI usage

    def test_input_limits(self):
        os.environ["TB_AI_PROVIDER"] = "mock"
        for body in ({"request": ""}, {"request": "x" * 4001}, {"request": "x", "platform": "ios"}):
            self.assertEqual(self.c.post("/api/ai/draft", json=body).status_code, 422)
        r = self.c.post("/api/ai/draft", json={"request": "check", "platform": "web", "url": "ftp://x"})
        self.assertEqual(r.status_code, 422)

    def test_copilot_chat_copy_and_paste_needs_no_provider(self):
        form = {"request": "is Products shown", "platform": "android", "package": "com.example.shop"}
        prompt = self.c.post("/api/ai/prompt", json=form).json()["prompt"]       # AI is off in this test
        self.assertIn("is Products shown", prompt)
        good = self.plan_answer([{"action": "check", "target": "text=Products"}])
        d = self.c.post("/api/ai/answer", json={**form, "answer": "```json\n" + json.dumps(good) + "\n```"}).json()
        self.assertEqual((d["provider"], d["usage"], d["plan"]["app"]), ("chat", [], {"package": "com.example.shop"}))
        self.assertEqual(self.c.get("/api/plans").json(), [])                      # checking saves nothing
        bad = self.plan_answer([{"action": "fly", "target": "id=x"}])
        r = self.c.post("/api/ai/answer", json={**form, "answer": json.dumps(bad)})
        self.assertEqual(r.status_code, 422)
        self.assertIn("fly", r.json()["detail"]["fix_prompt"])
        self.assertEqual(self.c.post("/api/ai/answer", json={**form, "answer": "no idea"}).status_code, 422)
        self.assertEqual(self.c.get("/api/ai/status").json()["usage"]["requests"], 0)
