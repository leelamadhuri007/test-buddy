"""Web API tests on the fake device (no emulator needed). From web/backend:

    ..\\..\\.venv\\Scripts\\python -m unittest discover -s tests -v
"""
import tempfile
import time
import unittest

from fastapi.testclient import TestClient

from testbuddy.drivers.fake import FakeDriver
from testbuddy_web.app import create_app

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
                              {"id": "placeOrderBtn", "text": "Place Order", "goto": "done"}]},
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


class ApiTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.app = create_app(self.tmp.name, driver_factory=lambda plan, s: FakeDriver(SHOP), doctor=fake_doctor)
        self.c = TestClient(self.app)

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
        self.assertEqual(self.c.post("/api/runs/999/approval", json={"approve": True}).status_code, 409)

    def test_driver_problem_is_error(self):
        app = create_app(self.tmp.name + "/b", driver_factory=lambda p, s: FakeDriver(SHOP, fail_start=True),
                         doctor=fake_doctor)
        c = TestClient(app)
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
        self.assertFalse(st["ai_available"])


if __name__ == "__main__":
    unittest.main()
