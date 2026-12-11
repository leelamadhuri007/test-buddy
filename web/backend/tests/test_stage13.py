r"""Stage 13 in the web app: analytics (per project, flaky tests, edits reset flakiness) and Microsoft Teams (a fake
webhook on this computer; nothing is sent to the internet). From web/backend:

    ..\..\.venv\Scripts\python -m unittest discover -s tests -p "test_stage13.py" -v
"""
import json
import os
import tempfile
import threading
import time
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from unittest import mock

from testbuddy.drivers.fake import FakeDriver
from testbuddy_web.app import create_app

from test_api import fake_doctor, logged_in

PLAN = {"name": "Home page", "app": {"package": "com.example.shop"},
        "steps": [{"action": "check", "target": "id=title", "value": "Products"}]}


def screens(title):
    return {"start": "home", "screens": {"home": {"elements": [{"id": "title", "text": title}]}}}


class Hook(BaseHTTPRequestHandler):
    log = []

    def log_message(self, *a):
        pass

    def do_POST(self):
        Hook.log.append(json.loads(self.rfile.read(int(self.headers["Content-Length"]))))
        self.send_response(202 if self.path == "/ok" else 400)
        self.send_header("Content-Length", "0")
        self.end_headers()


class Stage13Tests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.hook = ThreadingHTTPServer(("127.0.0.1", 0), Hook)
        threading.Thread(target=cls.hook.serve_forever, daemon=True).start()
        cls.base = f"http://127.0.0.1:{cls.hook.server_port}"

    @classmethod
    def tearDownClass(cls):
        cls.hook.shutdown()
        cls.hook.server_close()

    def setUp(self):
        Hook.log = []
        self.tmp = tempfile.TemporaryDirectory()
        self.titles = []                         # what the fake app shows, one per run: passes on "Products"
        self.app = create_app(self.tmp.name, doctor=fake_doctor,
                              driver_factory=lambda p, s: FakeDriver(screens(self.titles.pop(0))))
        self.c = logged_in(self.app)

    def tearDown(self):
        for t in self.app.state.manager.threads:
            t.join(10)
        self.tmp.cleanup()

    def wait(self, run_id):
        for _ in range(400):
            r = self.c.get(f"/api/runs/{run_id}").json()
            if r["status"] in ("PASSED", "FAILED", "BLOCKED", "ERROR"):
                return r
            time.sleep(0.025)
        self.fail("run stuck")

    def runs(self, plan_id, titles):
        for t in titles:
            self.titles.append(t)
            self.wait(self.c.post(f"/api/plans/{plan_id}/run").json()["run_id"])

    def test_analytics_finds_the_flaky_plan(self):
        flaky = self.c.post("/api/plans", json={"plan": PLAN}).json()["id"]
        steady = self.c.post("/api/plans", json={"plan": dict(PLAN, name="Steady")}).json()["id"]
        self.runs(flaky, ["Products", "Oops", "Products", "Oops"])
        self.runs(steady, ["Products", "Products"])
        s = self.c.get("/api/analytics?days=7").json()
        self.assertEqual(len(s["by_day"]), 7)
        self.assertEqual((s["totals"]["runs"], s["totals"]["PASSED"], s["totals"]["FAILED"]), (6, 4, 2))
        self.assertEqual(s["totals"]["pass_rate"], 66.7)
        self.assertEqual([f["plan_id"] for f in s["flaky"]], [flaky])
        self.assertEqual(s["flaky"][0]["flips"], 3)
        first = s["tests"][0]
        self.assertEqual((first["plan_id"], first["pass_rate"], first["flaky"]), (flaky, 50.0, True))
        self.assertEqual(first["fails_at"][0][1], 2)
        self.assertIn("step 1", first["fails_at"][0][0])
        self.assertEqual(s["causes"][0]["count"], 2)
        self.assertIsInstance(first["last_id"], int)

        time.sleep(1.1)                          # editing the plan starts its record of switches again
        r = self.c.put(f"/api/plans/{flaky}", json={"plan": dict(PLAN, name="Home page v2")})
        self.assertEqual(r.status_code, 200, r.text)
        self.runs(flaky, ["Products"])
        s = self.c.get("/api/analytics").json()
        self.assertEqual(s["flaky"], [])
        self.assertEqual(s["days"], 30)

    def test_analytics_are_per_project(self):
        pid = self.c.post("/api/plans", json={"plan": PLAN}).json()["id"]
        self.runs(pid, ["Products"])
        other = self.c.post("/api/projects", json={"name": "Other app"}).json()["id"]
        self.c.headers["X-Project"] = str(other)
        self.assertEqual(self.c.get("/api/analytics").json()["totals"]["runs"], 0)
        self.c.headers["X-Project"] = "1"
        self.assertEqual(self.c.get("/api/analytics").json()["totals"]["runs"], 1)
        self.assertEqual(self.c.get("/api/analytics?days=5000").json()["days"], 365)

    def test_teams(self):
        pid = self.c.post("/api/plans", json={"plan": PLAN}).json()["id"]
        self.runs(pid, ["Oops"])
        run_id = self.c.get("/api/runs").json()[0]["id"]
        with mock.patch.dict(os.environ, {"TB_TEAMS_WEBHOOK": ""}):
            del os.environ["TB_TEAMS_WEBHOOK"]
            self.assertFalse(self.c.get("/api/integrations").json()["teams"]["configured"])
            r = self.c.post(f"/api/runs/{run_id}/teams")
            self.assertEqual(r.status_code, 422)
            self.assertIn("TB_TEAMS_WEBHOOK", r.text)
        with mock.patch.dict(os.environ, {"TB_TEAMS_WEBHOOK": self.base + "/ok"}):
            self.assertTrue(self.c.get("/api/integrations").json()["teams"]["configured"])
            r = self.c.post(f"/api/runs/{run_id}/teams")
            self.assertEqual(r.status_code, 200, r.text)
            card = Hook.log[0]["attachments"][0]["content"]
            self.assertEqual(card["body"][0]["text"], "✖ Test Buddy")
            self.assertIn("Home page", card["body"][2]["facts"][0]["value"])
            self.assertIn("teams", self.c.get(f"/api/runs/{run_id}").json().get("integrations", {}))
            self.assertEqual(self.c.post("/api/integrations/teams/test").status_code, 200)
            self.assertIn("connected", Hook.log[1]["attachments"][0]["content"]["body"][0]["text"])
            actions = [a["action"] for a in self.c.get("/api/audit").json()]
            self.assertIn("share.teams", actions)
        with mock.patch.dict(os.environ, {"TB_TEAMS_WEBHOOK": self.base + "/bad"}):
            r = self.c.post(f"/api/runs/{run_id}/teams")
            self.assertEqual(r.status_code, 422)
            self.assertNotIn(self.base, r.text)

    def test_teams_test_message_is_for_admins(self):
        r = self.c.post("/api/users", json={"username": "tess", "role": "tester", "password": "tester words 4471",
                                            "projects": [1]})
        self.assertEqual(r.status_code, 201, r.text)
        tess = logged_in(self.app, "tess", "tester words 4471")
        with mock.patch.dict(os.environ, {"TB_TEAMS_WEBHOOK": self.base + "/ok"}):
            self.assertEqual(tess.post("/api/integrations/teams/test").status_code, 403)
        self.assertEqual(Hook.log, [])


if __name__ == "__main__":
    unittest.main()
