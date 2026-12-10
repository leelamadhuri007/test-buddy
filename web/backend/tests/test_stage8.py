"""Stage 8 in the web app: website/API runs side by side (with a limit and a queue), app runs alone on the device,
run several plans at once, export as code, browser and Grid settings. From web/backend:

    ..\\..\\.venv\\Scripts\\python -m unittest tests.test_stage8 -v
"""
import tempfile
import threading
import time
import unittest

from testbuddy.drivers.fake import FakeDriver
from testbuddy_web.app import create_app, make_driver
from testbuddy_web.runs import needs_device

from test_api import GOOD, SHOP, fake_doctor, logged_in

WEB = {**GOOD, "name": "Web backpack", "platform": "web", "app": {"url": "http://shop.test/"}}
APP = {**GOOD, "name": "App backpack"}
FINISHED = ("PASSED", "FAILED", "BLOCKED", "ERROR")


class Gate:
    """A test device that waits at the start until the test opens the gate, and counts runs at the same time."""

    def __init__(self):
        self.open = threading.Event()
        self.lock = threading.Lock()
        self.now = self.most = 0

    def factory(self, plan, settings):
        gate = self

        class Held(FakeDriver):
            def start(self):
                with gate.lock:
                    gate.now += 1
                    gate.most = max(gate.most, gate.now)
                gate.open.wait(20)
                return super().start()

            def stop(self):
                with gate.lock:
                    gate.now -= 1
                return super().stop()
        return Held(SHOP)


class ParallelRunTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.gate = Gate()
        self.app = create_app(self.tmp.name, driver_factory=self.gate.factory, doctor=fake_doctor)
        self.c = logged_in(self.app)

    def tearDown(self):
        self.gate.open.set()
        for t in self.app.state.manager.threads:
            t.join(20)
        self.tmp.cleanup()

    def plan(self, body):
        return self.c.post("/api/plans", json={"plan": body}).json()["id"]

    def status_of(self, run_id):
        return self.c.get(f"/api/runs/{run_id}").json()

    def wait_until(self, test, seconds=10):
        end = time.time() + seconds
        while time.time() < end:
            if test():
                return
            time.sleep(0.05)
        self.fail("timed out")

    def test_web_runs_side_by_side_up_to_the_limit(self):
        self.c.put("/api/settings", json={"parallel_runs": 2})
        ids = [self.plan({**WEB, "name": f"Web {i}"}) for i in range(3)]
        r = self.c.post("/api/plans/run-many", json={"plan_ids": ids})
        self.assertEqual(r.status_code, 202)
        self.assertEqual(r.json()["parallel_runs"], 2)
        runs = [x["run_id"] for x in r.json()["runs"]]
        self.wait_until(lambda: self.gate.now == 2)
        time.sleep(0.3)
        waiting = [self.status_of(x) for x in runs if self.status_of(x)["status"] == "QUEUED"]
        self.assertEqual(len(waiting), 1)
        self.assertIn("Waiting for a free place", waiting[0]["message"])
        self.assertEqual(self.c.get("/api/status").json()["running"], 2)
        self.gate.open.set()
        self.wait_until(lambda: all(self.status_of(x)["status"] in FINISHED for x in runs), 20)
        self.assertEqual({self.status_of(x)["status"] for x in runs}, {"PASSED"})
        self.assertEqual(self.gate.most, 2)                         # never more than the limit
        self.assertEqual(self.c.get("/api/status").json()["running"], 0)

    def test_single_web_runs_are_not_refused(self):
        a, b = self.plan(WEB), self.plan({**WEB, "name": "Other"})
        self.c.put("/api/settings", json={"parallel_runs": 1})
        first = self.c.post(f"/api/plans/{a}/run")
        second = self.c.post(f"/api/plans/{b}/run")                  # queued, not "busy"
        self.assertEqual((first.status_code, second.status_code), (202, 202))
        self.gate.open.set()
        for r in (first, second):
            self.wait_until(lambda r=r: self.status_of(r.json()["run_id"])["status"] in FINISHED, 20)

    def test_app_runs_keep_the_device_to_themselves(self):
        app_plan, web_plan = self.plan(APP), self.plan(WEB)
        first = self.c.post(f"/api/plans/{app_plan}/run").json()["run_id"]
        self.wait_until(lambda: self.gate.now == 1)
        self.assertEqual(self.c.post(f"/api/plans/{app_plan}/run").status_code, 409)     # the device is busy
        self.assertEqual(self.c.post(f"/api/plans/{web_plan}/run").status_code, 202)     # websites need no device
        queued = self.c.post("/api/plans/run-many", json={"plan_ids": [app_plan]}).json()["runs"][0]["run_id"]
        self.wait_until(lambda: "Waiting for the device" in (self.status_of(queued)["message"] or ""))
        self.gate.open.set()
        for x in (first, queued):
            self.wait_until(lambda x=x: self.status_of(x)["status"] in FINISHED, 20)
        self.assertEqual(self.status_of(queued)["status"], "PASSED")

    def test_run_many_checks_every_plan_first(self):
        ok = self.plan(WEB)
        r = self.c.post("/api/plans/run-many", json={"plan_ids": [ok, 999]})
        self.assertEqual(r.status_code, 404)
        self.assertEqual(self.c.get("/api/runs").json(), [])        # nothing started
        self.assertEqual(self.c.post("/api/plans/run-many", json={"plan_ids": []}).status_code, 422)

    def test_needs_device(self):
        from testbuddy.plan import plan_from_dict
        self.assertTrue(needs_device(plan_from_dict(APP)))
        self.assertFalse(needs_device(plan_from_dict(WEB)))


class ExportAndSettingsTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.app = create_app(self.tmp.name, driver_factory=lambda p, s: FakeDriver(SHOP), doctor=fake_doctor)
        self.c = logged_in(self.app)

    def tearDown(self):
        for t in self.app.state.manager.threads:
            t.join(10)
        self.tmp.cleanup()

    def test_export_download(self):
        pid = self.c.post("/api/plans", json={"plan": WEB}).json()["id"]
        self.assertEqual([f["id"] for f in self.c.get("/api/export-formats?platform=web").json()],
                         ["playwright-python", "selenium-python", "selenium-java"])
        r = self.c.get(f"/api/plans/{pid}/export?to=playwright-python")
        self.assertEqual(r.status_code, 200)
        self.assertIn('filename="test_web_backpack.py"', r.headers["content-disposition"])
        compile(r.text, "x.py", "exec")
        self.assertIn("http://shop.test/", r.text)
        bad = self.c.get(f"/api/plans/{pid}/export?to=appium-java")
        self.assertEqual(bad.status_code, 422)
        self.assertIn("web plan", bad.json()["detail"]["errors"][0])
        self.assertEqual(self.c.get("/api/plans/999/export?to=playwright-python").status_code, 404)
        self.assertIn("plan.export", [a["action"] for a in self.c.get("/api/audit").json()])

    def test_viewer_can_export_but_other_projects_cannot(self):
        pid = self.c.post("/api/plans", json={"plan": WEB}).json()["id"]
        other = self.c.post("/api/projects", json={"name": "Other"}).json()["id"]
        for name, projects in (("vic", [1]), ("olga", [other])):
            self.c.post("/api/users", json={"username": name, "role": "viewer", "password": "viewer words 9902",
                                            "projects": projects})
        vic = logged_in(self.app, "vic", "viewer words 9902")
        olga = logged_in(self.app, "olga", "viewer words 9902")
        self.assertEqual(vic.get(f"/api/plans/{pid}/export?to=selenium-java").status_code, 200)
        self.assertEqual(olga.get(f"/api/plans/{pid}/export?to=selenium-java").status_code, 404)
        self.assertEqual(vic.post("/api/plans/run-many", json={"plan_ids": [pid]}).status_code, 403)

    def test_browser_grid_and_parallel_settings(self):
        s = self.c.put("/api/settings", json={"web_engine": "selenium", "web_browser": "firefox",
                                              "selenium_grid": " http://127.0.0.1:4444 ", "parallel_runs": 4}).json()
        self.assertEqual((s["web_browser"], s["selenium_grid"], s["parallel_runs"]),
                         ("firefox", "http://127.0.0.1:4444", "4"))
        self.assertEqual(self.c.get("/api/status").json()["parallel_runs"], 4)
        bad = self.c.put("/api/settings", json={"selenium_grid": "ftp://grid"})
        self.assertEqual(bad.status_code, 422)
        for n in (0, 9):
            self.assertEqual(self.c.put("/api/settings", json={"parallel_runs": n}).status_code, 422)
        self.assertEqual(self.c.put("/api/settings", json={"selenium_grid": ""}).json()["selenium_grid"], "")

    def test_driver_follows_the_settings(self):
        from testbuddy.plan import plan_from_dict
        plan = plan_from_dict(WEB)
        d = make_driver(plan, {"web_engine": "selenium", "web_browser": "firefox", "selenium_grid": "http://g:4444"})
        self.assertEqual((type(d).__name__, d.browser_name, d.grid), ("SeleniumWebDriver", "firefox", "http://g:4444"))
        d = make_driver(plan, {"web_engine": "playwright", "web_browser": "firefox"})
        self.assertEqual((type(d).__name__, d.browser_name), ("WebDriver", "firefox"))
        d = make_driver(plan, {"web_engine": "playwright", "web_browser": "edge"})
        self.assertEqual(d.browser_name, "chromium")                 # Playwright has no Edge: its Chromium


if __name__ == "__main__":
    unittest.main()
