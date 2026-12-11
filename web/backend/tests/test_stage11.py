"""Stage 11 in the web app: the AI explorer, AI explanations and AI fixes. A scripted stand-in gives the AI's
answers and a fake device plays the app, so this proves what the web app does with answers (approvals, the device
lock, saving only after approval, rerun, undo, usage and audit), not how well a real model chooses. From
web/backend:

    ..\\..\\.venv\\Scripts\\python -m unittest discover -s tests -p "test_stage11.py" -v
"""
import json
import tempfile
import time
import unittest

from testbuddy.ai.providers import AIAnswer, AIError, AISetupError, MockProvider, Provider
from testbuddy.drivers.fake import FakeDriver
from testbuddy_web.app import create_app

from test_api import fake_doctor, logged_in

SHOP = {"start": "home", "screens": {
    "home": {"elements": [{"id": "login", "text": "Log in", "goto": "welcome"}]},
    "welcome": {"elements": [{"id": "hello", "text": "Welcome back"},
                             {"id": "order", "text": "Place order", "goto": "thanks"}]},
    "thanks": {"elements": [{"id": "done", "text": "Thank you"}]}}}
APP = "com.example.shop"
EMPTY = {"action": "", "target": "", "value": "", "description": ""}


def go(action, target="", value="", description=""):
    return {"thought": "next", "status": "continue", "name": "Shop", "message": "", "checks": [],
            "step": {"action": action, "target": target, "value": value, "description": description}}


def done(target, value=""):
    return {"thought": "reached", "status": "done", "step": EMPTY, "name": "Log in and greet", "message": "",
            "checks": [{"action": "check", "target": target, "value": value, "description": "Greeting shown"}]}


class Scripted(Provider):
    name, label, needs_model = "scripted", "Scripted stand-in", False

    def __init__(self, answers):
        super().__init__("scripted-1")
        self.answers = list(answers)

    def ask_json(self, system, prompt, schema, mock_answer=None, images=None):
        if not self.answers:
            raise AIError("no more scripted answers")
        return AIAnswer(self.answers.pop(0), self.name, self.model, False, 100, 20, 0.1, 0.002)


class Stage11Tests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.provider = None
        self.app = create_app(self.tmp.name, driver_factory=lambda p, s: FakeDriver(SHOP), doctor=fake_doctor,
                              ai_provider=self.get_provider)
        self.c = logged_in(self.app)

    def get_provider(self):
        if self.provider is None:
            raise AISetupError("AI is off: set TB_AI_PROVIDER.")
        return self.provider

    def tearDown(self):
        self.app.state.explorer.stop()
        self.until(lambda s: not s["active"])
        for t in self.app.state.manager.threads:
            t.join(20)
        self.tmp.cleanup()

    def until(self, ok, seconds=15):
        end = time.monotonic() + seconds
        while time.monotonic() < end:
            s = self.c.get("/api/ai/explore").json()
            if ok(s):
                return s
            time.sleep(0.05)
        self.fail(f"timed out: {s}")

    def audit(self):
        log = self.c.get("/api/audit").json()
        return log if isinstance(log, list) else log.get("entries", [])

    # ------------------------------------------------------------------ explorer

    def test_explore_reaches_the_goal_and_the_plan_can_be_saved(self):
        self.provider = Scripted([go("tap", "id=login", "", "Tap Log in"), done("id=hello", "Welcome back")])
        r = self.c.post("/api/ai/explore", json={"goal": "log in", "platform": "android", "package": APP})
        self.assertEqual(r.status_code, 202, r.text)
        s = self.until(lambda s: not s["active"])
        self.assertEqual(s["status"], "done", s["message"])
        self.assertEqual([x["action"] for x in s["plan"]["steps"]], ["tap", "check"])
        self.assertEqual(self.c.get("/api/ai/explore/screen.png").headers["content-type"], "image/png")
        self.assertEqual(self.c.get("/api/plans").json(), [])                       # nothing saved by itself
        saved = self.c.post("/api/plans", json={"plan": s["plan"]})
        self.assertEqual(saved.status_code, 201, saved.text)
        usage = self.c.get("/api/ai/status").json()["usage"]
        self.assertEqual(usage["requests"], 2)
        self.assertTrue(any(e["action"] == "ai.explore" for e in self.audit()))

    def test_a_risky_step_waits_for_the_person_and_holds_the_device(self):
        self.provider = Scripted([go("tap", "id=login"), go("tap", "id=order", "", "Order")])
        self.c.post("/api/ai/explore", json={"goal": "buy", "platform": "android", "package": APP})
        s = self.until(lambda s: s.get("approval"))
        self.assertIn("buys or orders", s["approval"]["reason"])
        self.assertIn("Place order", s["approval"]["description"])
        plan = self.c.post("/api/plans", json={"plan": {"name": "p", "app": {"package": APP},
                                                         "steps": [{"action": "tap", "target": "id=login"}]}}).json()
        self.assertEqual(self.c.post(f"/api/plans/{plan['id']}/run").status_code, 409)   # the device is in use
        again = self.c.post("/api/ai/explore", json={"goal": "x", "platform": "web", "url": "http://127.0.0.1/"})
        self.assertEqual(again.status_code, 409)
        self.c.post("/api/ai/explore/approval", json={"approve": False})
        s = self.until(lambda s: not s["active"])
        self.assertEqual(s["status"], "blocked")
        self.assertEqual(len(s["plan"]["steps"]), 1)                                 # the steps before it are kept
        self.assertEqual(self.c.post("/api/ai/explore/approval", json={"approve": True}).status_code, 409)
        self.assertEqual(self.c.post(f"/api/plans/{plan['id']}/run").status_code, 202)   # the device is free again

    def test_stop_and_bad_requests(self):
        self.assertEqual(self.c.post("/api/ai/explore", json={"goal": "x", "platform": "web"}).status_code, 422)
        r = self.c.post("/api/ai/explore", json={"goal": "x", "platform": "web", "url": "http://127.0.0.1/"})
        self.assertIn("AI is off", r.text)                                         # no provider set up
        self.provider = Scripted([go("tap", "id=login"), go("tap", "id=order")])
        self.c.post("/api/ai/explore", json={"goal": "buy", "platform": "android", "package": APP})
        self.until(lambda s: s.get("approval"))
        self.c.post("/api/ai/explore/stop")
        self.assertIn(self.until(lambda s: not s["active"])["status"], ("blocked", "stopped"))
        self.provider = MockProvider()
        self.c.post("/api/ai/explore", json={"goal": "log in", "platform": "android", "package": APP})
        s = self.until(lambda s: not s["active"])
        self.assertEqual((s["status"], s["mock"]), ("stuck", True))

    # ------------------------------------------------------------------ failed runs

    def failed_run(self, steps=None):
        plan = {"name": "Greet", "app": {"package": APP},
                "steps": steps or [{"action": "tap", "target": "id=logIn"},
                                   {"action": "check", "target": "id=hello", "value": "Welcome back"}]}
        p = self.c.post("/api/plans", json={"plan": plan}).json()
        run_id = self.c.post(f"/api/plans/{p['id']}/run").json()["run_id"]
        for t in self.app.state.manager.threads:
            t.join(20)
        self.assertEqual(self.c.get(f"/api/runs/{run_id}").json()["status"], "FAILED")
        return p, run_id

    def test_fix_is_saved_only_after_approval_runs_again_and_can_be_undone(self):
        p, run_id = self.failed_run()
        self.provider = Scripted([{"kind": "test_needs_update", "explanation": "The id is login now.",
                                   "changes": [{"step": 1, "change": "edit", "action": "", "target": "id=login",
                                                "value": "", "description": "", "why": "renamed"}]}])
        fix = self.c.post(f"/api/runs/{run_id}/ai/fix").json()
        self.assertEqual(fix["diff"][0]["after"], "Tap id=login")
        self.assertEqual(self.c.get(f"/api/plans/{p['id']}").json()["plan"]["steps"][0]["target"], "id=logIn")
        self.assertEqual(self.c.get(f"/api/runs/{run_id}/ai").json()["fix"]["diff"], fix["diff"])
        out = self.c.post(f"/api/runs/{run_id}/ai/fix/apply", json={}).json()
        self.assertEqual(out["plan"]["plan"]["steps"][0]["target"], "id=login")
        for t in self.app.state.manager.threads:
            t.join(20)
        self.assertEqual(self.c.get(f"/api/runs/{out['run_ids'][0]}").json()["status"], "PASSED")
        self.assertEqual(self.c.post(f"/api/runs/{run_id}/ai/fix/apply", json={}).status_code, 409)
        self.assertTrue(any(e["action"] == "plan.ai_fix" for e in self.audit()))
        self.assertEqual(self.c.post(f"/api/runs/{run_id}/ai/fix/undo").status_code, 200)
        self.assertEqual(self.c.get(f"/api/plans/{p['id']}").json()["plan"]["steps"][0]["target"], "id=logIn")
        self.assertEqual(self.c.post(f"/api/runs/{run_id}/ai/fix/undo").status_code, 409)

    def test_a_fix_that_changes_what_the_test_expects_needs_confirming(self):
        _, run_id = self.failed_run()
        self.provider = Scripted([{"kind": "test_needs_update", "explanation": "x", "changes": [
            {"step": 1, "change": "edit", "action": "", "target": "id=login", "value": "", "description": "", "why": ""},
            {"step": 2, "change": "edit", "action": "check", "target": "id=hello", "value": "Hi", "description": "",
             "why": ""}]}])
        fix = self.c.post(f"/api/runs/{run_id}/ai/fix").json()
        self.assertIn("changes what the test expects", fix["warnings"][0])
        self.assertEqual(self.c.post(f"/api/runs/{run_id}/ai/fix/apply", json={}).status_code, 422)
        self.assertEqual(self.c.post(f"/api/runs/{run_id}/ai/fix/apply", json={"accept_warnings": True}).status_code, 200)

    def test_a_fix_is_refused_when_the_plan_changed_after_it_was_proposed(self):
        p, run_id = self.failed_run()
        self.provider = Scripted([{"kind": "test_needs_update", "explanation": "x", "changes": [
            {"step": 1, "change": "edit", "action": "", "target": "id=login", "value": "", "description": "", "why": ""}]}])
        self.c.post(f"/api/runs/{run_id}/ai/fix")
        plan = self.c.get(f"/api/plans/{p['id']}").json()["plan"]
        plan["name"] = "Edited by a person"
        self.c.put(f"/api/plans/{p['id']}", json={"plan": plan})
        r = self.c.post(f"/api/runs/{run_id}/ai/fix/apply", json={})
        self.assertEqual(r.status_code, 409)
        self.assertEqual(self.c.get(f"/api/plans/{p['id']}").json()["plan"]["name"], "Edited by a person")

    def test_explain_is_kept_with_the_run_and_labelled(self):
        _, run_id = self.failed_run()
        self.provider = Scripted([{"summary": "The login button was not found.", "cause": "It is called login now.",
                                   "kind": "test_needs_update", "evidence": ["id=login is on the screen"],
                                   "next_steps": []}])
        e = self.c.post(f"/api/runs/{run_id}/ai/explain").json()
        self.assertEqual((e["label"], e["provider"], e["mock"]), ("Test needs updating", "scripted", False))
        self.assertEqual(self.c.get(f"/api/runs/{run_id}/ai").json()["explanation"]["summary"], e["summary"])
        self.provider = MockProvider()
        e = self.c.post(f"/api/runs/{run_id}/ai/explain").json()
        self.assertTrue(e["mock"])
        self.assertEqual(self.c.get("/api/ai/status").json()["usage"]["requests"], 1)  # mock answers are not counted
        p = self.c.post("/api/plans", json={"plan": {"name": "ok", "app": {"package": APP},
                                                      "steps": [{"action": "tap", "target": "id=login"}]}}).json()
        ok = self.c.post(f"/api/plans/{p['id']}/run").json()["run_id"]
        for t in self.app.state.manager.threads:
            t.join(20)
        self.assertEqual(self.c.post(f"/api/runs/{ok}/ai/explain").status_code, 422)  # nothing to explain


if __name__ == "__main__":
    unittest.main()
