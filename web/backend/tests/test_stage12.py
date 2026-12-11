r"""Stage 12 in the web app: plans with accessibility checks are accepted, wrong ones are explained, and a run's
step details (the problems found) come back to the run page. A fake phone plays the app. From web/backend:

    ..\..\.venv\Scripts\python -m unittest discover -s tests -p "test_stage12.py" -v
"""
import tempfile
import time
import unittest

from testbuddy.drivers.fake import FakeDriver
from testbuddy_web.app import create_app

from test_api import fake_doctor, logged_in

SCREENS = {"start": "home", "screens": {"home": {"elements": [{"id": "title", "text": "Products"},
                                                              {"id": "menu", "text": ""}]}}}
PLAN = {"name": "Accessibility", "app": {"package": "com.example.shop"},
        "steps": [{"action": "check", "target": "id=title", "value": "Products"},
                  {"action": "check_accessibility", "value": "serious"}]}


class Stage12Tests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.app = create_app(self.tmp.name, driver_factory=lambda p, s: FakeDriver(SCREENS), doctor=fake_doctor)
        self.c = logged_in(self.app)

    def tearDown(self):
        for t in self.app.state.manager.threads:
            t.join(10)
        self.tmp.cleanup()

    def wait(self, run_id):
        end = time.time() + 10
        while time.time() < end:
            r = self.c.get(f"/api/runs/{run_id}").json()
            if r["status"] in ("PASSED", "FAILED", "BLOCKED", "ERROR"):
                return r
            time.sleep(0.05)
        self.fail("run stuck")

    def test_accessibility_run_shows_the_problems(self):
        r = self.c.post("/api/plans", json={"plan": PLAN})
        self.assertEqual(r.status_code, 201, r.text)
        run = self.wait(self.c.post(f"/api/plans/{r.json()['id']}/run").json()["run_id"])
        self.assertEqual(run["status"], "FAILED")
        step = run["steps"][1]
        self.assertEqual(step["details"]["kind"], "accessibility")
        self.assertEqual(step["details"]["issues"][0]["rule"], "button-name")
        self.assertEqual(run["diagnosis"]["category"], "APP_BUG")

    def test_wrong_checks_are_explained(self):
        bad = dict(PLAN, steps=[{"action": "check_speed", "value": "load<1000"},
                                {"action": "check_accessibility", "value": "terrible"}])
        r = self.c.post("/api/plans", json={"plan": bad})
        self.assertEqual(r.status_code, 422)
        errors = " ".join(r.json()["detail"]["errors"])
        self.assertIn("only for websites", errors)
        self.assertIn("not understood", errors)

    def test_load_test_must_only_read(self):
        bad = {"name": "Load", "platform": "api", "app": {"url": "http://127.0.0.1:1/api/"},
               "steps": [{"action": "load_test", "target": "DELETE /cart"}]}
        r = self.c.post("/api/plans", json={"plan": bad})
        self.assertEqual(r.status_code, 422)
        self.assertIn("GET or HEAD", " ".join(r.json()["detail"]["errors"]))


if __name__ == "__main__":
    unittest.main()
