"""Stopping a run in the web app: every state it can be in, who may do it, other runs left alone, and the button in the
built page (skipped where web/frontend/dist is missing or older than its source, like test_first_test.py).
The phones are stand-ins: these tests prove who holds the device lock, not what a real phone does.

Run:  cd web/backend && python -m unittest discover -s tests -p test_stop_runs.py"""
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

from testbuddy.drivers import DriverError
from testbuddy.drivers.fake import FakeDriver
from testbuddy.safety import needs_approval
from testbuddy_web.app import create_app
from testbuddy_web.db import DatabaseUnavailable

from test_accounts import PW
from test_api import GOOD, RISKY, SHOP, fake_doctor, logged_in
from test_first_test import FirstTestCase, page_is_built

ENDED = ("PASSED", "FAILED", "BLOCKED", "ERROR", "STOPPED")
WEB = {"name": "Website", "platform": "web", "app": {"url": "http://127.0.0.1:1/"}, "steps": GOOD["steps"]}


class Held(FakeDriver):
    """A device or browser whose opening, first tap and closing wait until the test lets them."""

    def __init__(self, hold=""):
        super().__init__(SHOP)
        self.hold, self.reached, self.go, self.closed = hold, threading.Event(), threading.Event(), 0

    def _wait(self, what):
        if self.hold == what:
            self.reached.set()
            self.go.wait(20)

    def start(self):
        self._wait("start")
        return super().start()

    def tap(self, *a):
        self._wait("tap")
        return super().tap(*a)

    def stop(self):
        self.closed += 1
        self._wait("stop")
        super().stop()


class StopTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.next, self.used = [], []                       # the drivers of the coming runs, in order; else a plain one

        def factory(plan, settings):
            d = self.next.pop(0) if self.next else Held()
            self.used.append(d)
            return d
        self.app = create_app(tmp.name, driver_factory=factory, doctor=fake_doctor)
        self.m = self.app.state.manager
        self.admin = logged_in(self.app)
        self.addCleanup(self.finish)

    def finish(self):
        for d in self.used + self.next:
            d.go.set()
        for t in self.m.threads:
            t.join(15)
            self.assertFalse(t.is_alive())
        self.assertEqual((self.m.busy(), self.m.running(), self.m._stops), (False, 0, {}))       # everything given back

    def add(self, name, role, projects=(1,)):
        r = self.admin.post("/api/users", json={"username": name, "role": role, "password": PW[name], "projects": list(projects)})
        self.assertEqual(r.status_code, 201, r.text)
        return logged_in(self.app, name, PW[name])

    def start(self, body, c=None, many=False):
        c = c or self.admin
        pid = c.post("/api/plans", json={"plan": body}).json()["id"]
        r = c.post("/api/plans/run-many", json={"plan_ids": [pid]}) if many else c.post(f"/api/plans/{pid}/run")
        self.assertEqual(r.status_code, 202, r.text)
        return r.json()["runs"][0]["run_id"] if many else r.json()["run_id"]

    def get(self, run_id, c=None):
        return (c or self.admin).get(f"/api/runs/{run_id}").json()

    def wait(self, run_id, *until):
        end = time.monotonic() + 15
        while (r := self.get(run_id))["status"] not in (until or ENDED):
            self.assertLess(time.monotonic(), end, r)
            time.sleep(0.02)
        return r

    def stop(self, run_id, c=None):
        return (c or self.admin).post(f"/api/runs/{run_id}/stop")

    def held(self, what, body=GOOD, c=None):
        d = Held(what)
        self.next.append(d)
        run_id = self.start(body, c)
        self.assertTrue(d.reached.wait(10))
        return d, run_id

    # ------------------------------------------------------------ the states

    def test_running(self):
        for body in (GOOD, WEB):
            with self.subTest(body["name"]):
                d, run_id = self.held("tap", body)
                self.assertTrue(self.get(run_id)["can_stop"])
                self.assertEqual(self.stop(run_id).json(), {"stopping": True})
                r = self.get(run_id)
                self.assertEqual((r["status"], r["stopping"], r["can_stop"]), ("RUNNING", True, False))
                d.go.set()
                r = self.wait(run_id)
                self.assertEqual((r["status"], r["message"]), ("STOPPED", "Stopped by admin after 1 of 4 steps."))
                self.assertEqual([s["status"] for s in r["steps"]], ["PASSED"] + ["SKIPPED"] * 3)
                self.assertEqual((d.closed, r["diagnosis"], bool(r["finished"])), (1, None, True))
                self.assertIn("Stopped", self.admin.get(f"/api/runs/{run_id}/files/report.html").text)

    def test_starting_waits_for_the_device_and_keeps_it_until_closed(self):
        d, run_id = self.held("start")
        self.assertEqual(self.get(run_id)["status"], "STARTING")
        self.stop(run_id)
        time.sleep(0.2)
        self.assertTrue(self.m.busy())                              # nobody else gets a phone that is still opening
        self.assertEqual((self.get(run_id)["stopping"], d.closed), (True, 0))
        d.go.set()
        self.assertEqual((self.wait(run_id)["status"], d.closed, d.actions), ("STOPPED", 1, []))

    def test_waiting_for_approval(self):
        run_id = self.start(RISKY)
        self.wait(run_id, "WAITING_APPROVAL")
        self.stop(run_id)
        r = self.wait(run_id)
        self.assertEqual([s["status"] for s in r["steps"]], ["PASSED", "SKIPPED", "SKIPPED"])
        self.assertEqual((r["status"], r["approval"]), ("STOPPED", None))
        self.assertNotIn("placeOrderBtn", str(self.used[0].actions))

    def test_stop_just_before_the_approval_is_asked_for(self):
        run_id = {}

        def asks(step):
            why = needs_approval(step)
            if why:
                self.m.stop(run_id["is"], "admin")
            return why
        d, run_id["is"] = self.held("tap", RISKY)
        with mock.patch("testbuddy.runner.needs_approval", asks):
            d.go.set()
            t0 = time.monotonic()
            self.assertEqual(self.wait(run_id["is"])["status"], "STOPPED")
        self.assertLess(time.monotonic() - t0, 10)                  # not the 10 minutes an approval may take
        self.assertNotIn("placeOrderBtn", str(d.actions))

    def test_approving_after_the_stop_is_refused(self):
        run_id = self.start(RISKY)
        self.wait(run_id, "WAITING_APPROVAL")
        self.m._stops[run_id].request("admin")                      # asked, and the run has not noticed yet
        self.assertEqual(self.admin.post(f"/api/runs/{run_id}/approval", json={"approve": True}).status_code, 409)
        self.m._approvals[run_id][0].set()
        self.assertEqual(self.wait(run_id)["status"], "STOPPED")

    # ------------------------------------------------------------ waiting, and the device lock

    def test_a_waiting_phone_run_does_not_free_the_device_of_another(self):
        d, first = self.held("tap")
        second, third = self.start(GOOD, many=True), self.start(GOOD, many=True)
        self.stop(second)
        r = self.wait(second)
        self.assertEqual((r["status"], r["message"], r["folder"]), ("STOPPED", "Stopped by admin before it started.", None))
        time.sleep(0.7)                                             # longer than the third run's next look at the lock
        self.assertTrue(self.m.busy())
        self.assertEqual((self.get(first)["status"], self.get(third)["status"], len(self.used)), ("RUNNING", "QUEUED", 1))
        self.assertEqual(self.admin.post("/api/recorder/start", json={"package": "com.example.shop"}).status_code, 409)
        d.go.set()
        self.assertEqual((self.wait(first)["status"], self.wait(third)["status"]), ("PASSED", "PASSED"))

    def test_a_waiting_website_run_and_the_places_stay_counted(self):
        self.admin.put("/api/settings", json={"parallel_runs": 1})
        d, first = self.held("tap", WEB)
        second, third = self.start(WEB), self.start(WEB)
        t0 = time.monotonic()
        self.stop(second)
        self.assertEqual(self.wait(second)["status"], "STOPPED")
        self.assertLess(time.monotonic() - t0, 3)                   # woken, not at its next look 5 seconds later
        self.assertEqual((self.m.running(), self.get(third)["status"]), (1, "QUEUED"))
        d.go.set()
        self.assertEqual((self.wait(first)["status"], self.wait(third)["status"]), ("PASSED", "PASSED"))

    def test_stopping_one_leaves_the_other_running(self):
        a, one = self.held("tap", WEB)
        b, two = self.held("tap", WEB)
        self.stop(one)
        a.go.set()
        self.assertEqual(self.wait(one)["status"], "STOPPED")
        self.assertEqual((self.get(two)["status"], self.get(two)["stopping"], b.closed), ("RUNNING", False, 0))
        b.go.set()
        self.assertEqual((self.wait(two)["status"], a.closed, b.closed), ("PASSED", 1, 1))

    # ------------------------------------------------------------ who may

    def test_only_who_started_it_or_an_admin(self):
        tess, olga, vic = self.add("tess", "tester"), self.add("olga", "tester"), self.add("vic", "viewer")
        d, run_id = self.held("tap", GOOD, tess)
        for c in (olga, vic):
            self.assertFalse(self.get(run_id, c)["can_stop"])
            self.assertEqual(self.stop(run_id, c).status_code, 403)
        self.assertFalse(self.get(run_id)["stopping"])
        self.assertTrue(self.get(run_id, tess)["can_stop"])
        self.assertEqual(self.stop(run_id, tess).status_code, 200)
        d.go.set()
        self.assertIn("by tess", self.wait(run_id)["message"])
        d, run_id = self.held("tap", GOOD, tess)
        self.assertEqual(self.stop(run_id).status_code, 200)         # an admin
        d.go.set()
        self.assertIn("by admin", self.wait(run_id)["message"])

    def test_another_project_answers_not_found_even_to_who_started_it(self):
        tess = self.add("tess", "tester")
        d, run_id = self.held("tap", GOOD, tess)
        other = self.admin.post("/api/projects", json={"name": "Other"}).json()["id"]
        olga = self.add("olga", "tester", [other])
        self.assertEqual(self.stop(run_id, olga).status_code, 404)
        self.assertEqual(self.stop(999, olga).json(), self.stop(run_id, olga).json())
        uid = next(u["id"] for u in self.admin.get("/api/users").json() if u["username"] == "tess")
        self.admin.put(f"/api/users/{uid}", json={"projects": [other]})
        self.assertEqual(self.stop(run_id, tess).status_code, 404)
        self.assertFalse(self.m.stopping(run_id))
        d.go.set()
        self.assertEqual(self.wait(run_id)["status"], "PASSED")

    # ------------------------------------------------------------ twice, too late, and problems

    def test_many_clicks_at_once_are_one_stop(self):
        d, run_id = self.held("tap")
        codes, go = [], threading.Barrier(6)

        def click():
            go.wait()
            codes.append(self.stop(run_id).status_code)
        clicks = [threading.Thread(target=click) for _ in range(6)]
        [t.start() for t in clicks]
        [t.join() for t in clicks]
        self.assertEqual(codes, [200] * 6)
        d.go.set()
        self.wait(run_id)
        log = [a for a in self.admin.get("/api/audit").json() if a["action"] == "run.stop"]
        self.assertEqual([(a["username"], a["target"]) for a in log], [("admin", f"run {run_id}")])

    def test_too_late_while_closing_and_after(self):
        d, run_id = self.held("stop")                               # all steps passed, the browser is closing
        self.assertEqual(self.stop(run_id).status_code, 409)
        d.go.set()
        self.assertEqual(self.wait(run_id)["status"], "PASSED")
        self.m.threads[-1].join(10)
        self.assertEqual(self.stop(run_id).status_code, 409)
        self.assertEqual((self.get(run_id)["can_stop"], self.get(run_id)["stopping"]), (False, False))

    def test_a_clean_up_without_an_answer_is_an_error_and_the_next_run_can_start(self):
        d, run_id = self.held("tap")
        d.stop = mock.Mock(side_effect=DriverError("The browser did not answer in time."))
        self.stop(run_id)
        d.go.set()
        r = self.wait(run_id)
        self.assertEqual(r["status"], "ERROR")                       # it may still work: never called stopped
        self.assertIn("The stop is not confirmed: ", r["message"])
        self.assertEqual(self.admin.get(f"/api/runs/{run_id}/files/report.html").status_code, 200)
        self.assertEqual(self.wait(self.start(GOOD, many=True))["status"], "PASSED")

    def test_an_unexpected_problem_during_a_stop_is_stopped_with_a_report(self):
        d, run_id = self.held("tap")
        self.stop(run_id)
        d.tap = None
        with mock.patch.object(FakeDriver, "tap", side_effect=RuntimeError("click: timeout")):
            d.go.set()
            r = self.wait(run_id)
        self.assertEqual(r["status"], "STOPPED")
        self.assertIn("click: timeout", r["message"])
        self.assertEqual(self.admin.get(f"/api/runs/{run_id}/files/report.html").status_code, 200)

    def test_without_a_stop_an_unexpected_problem_is_still_an_error(self):
        with mock.patch.object(FakeDriver, "tap", side_effect=RuntimeError("click: timeout")):
            self.assertEqual(self.wait(self.start(GOOD))["status"], "ERROR")

    def test_a_database_that_is_away_does_not_keep_the_device(self):
        d, run_id = self.held("tap")
        self.stop(run_id)
        with mock.patch.object(self.app.state.db, "update_run", side_effect=DatabaseUnavailable("away")):
            d.go.set()
            self.m.threads[-1].join(10)
        self.assertEqual((self.m.busy(), d.closed), (False, 1))

    # ------------------------------------------------------------ the numbers

    def test_stopped_runs_are_not_failures_and_a_restart_keeps_them(self):
        pid = self.admin.post("/api/plans", json={"plan": GOOD}).json()["id"]
        self.wait(self.admin.post(f"/api/plans/{pid}/run").json()["run_id"])
        before = [self.admin.get(u).json() for u in ("/api/summary", "/api/analytics")]
        d, run_id = self.held("tap")
        self.stop(run_id)
        d.go.set()
        self.wait(run_id)
        after = [self.admin.get(u).json() for u in ("/api/summary", "/api/analytics")]
        for key in ("runs", "pass_rate", "recent_count", "by_status"):
            self.assertEqual(after[0][key], before[0][key], key)
        self.assertEqual(after[1]["totals"], before[1]["totals"])
        self.assertEqual(after[1]["flaky"], [])
        self.assertEqual(after[0]["last_run"]["status"], "STOPPED")          # still in the list of runs
        self.app.state.db.stop_unfinished_runs()
        self.assertEqual(self.get(run_id)["status"], "STOPPED")


SLOW = {"name": "Slow", "platform": "api", "app": {"url": "http://127.0.0.1:1/"},
        "steps": [{"action": "wait", "value": "30"}, {"action": "wait", "value": "30"}]}


@unittest.skipUnless(page_is_built(), "the page is not built from this source (npm run build)")
class StopPageTests(FirstTestCase):
    """The button, clicked in the built page of a real server. The plan only waits; its address is the server's own."""

    def run_slow(self):
        body = {**SLOW, "app": {"url": self.url + "/"}}
        plan = self.api("post", "/api/plans", {"plan": body})
        return self.api("post", f"/api/plans/{plan['id']}/run")["run_id"]

    def opened(self, run_id, context=None):
        page = (context or self.context).new_page()
        self.asked = []
        page.goto(f"{self.url}/runs/{run_id}")
        page.get_by_text("Step 1 of 2").wait_for()
        return page

    def test_cancel_then_stop_and_the_numbers(self):
        run_id = self.run_slow()
        page = self.opened(run_id)
        button = page.get_by_role("button", name="Stop")
        page.once("dialog", lambda d: (self.asked.append(d.message), d.dismiss()))
        button.click()
        self.assertIn("is not undone", self.asked[0])
        self.assertFalse(self.api("get", f"/api/runs/{run_id}")["stopping"])
        page.once("dialog", lambda d: d.accept())
        button.click()
        page.get_by_text("Stopped by ada after 0 of 2 steps.").wait_for()
        self.assertEqual(page.get_by_role("button", name="Stop").count(), 0)
        page.get_by_role("button", name="Run again").wait_for()
        page.get_by_role("link", name="Open report").wait_for()

    def test_stopping_is_shown_and_survives_a_refresh(self):
        run_id = self.run_slow()
        page = self.opened(run_id)

        def still_stopping(route):                                 # a run that needs a while to close its browser
            r = route.fetch()
            route.fulfill(json={**r.json(), "status": "RUNNING", "stopping": True, "can_stop": False})
        page.route(f"**/api/runs/{run_id}", still_stopping)
        for _ in range(2):
            button = page.get_by_role("button", name="Stopping…")
            button.wait_for()
            self.assertTrue(button.is_disabled())
            page.get_by_text("Stopping: the current step finishes first").wait_for()
            page.reload()
        page.unroute_all(behavior="ignoreErrors")
        self.api("post", f"/api/runs/{run_id}/stop")

    def test_a_refused_stop_is_said_and_others_have_no_button(self):
        run_id = self.run_slow()
        page = self.opened(run_id)
        page.route("**/stop", lambda route: route.fulfill(status=409, json={"detail": "This run is already finishing or finished."}))
        page.once("dialog", lambda d: d.accept())
        page.get_by_role("button", name="Stop").click()
        page.get_by_text("already finishing or finished").wait_for()
        self.api("post", "/api/users", {"username": "tess", "role": "tester", "password": PW["tess"], "projects": [1]})
        other = self.context.browser.new_context(base_url=self.url)
        other.request.post("/api/auth/login", headers={"X-TestBuddy": "1"}, data={"username": "tess", "password": PW["tess"]})
        self.assertEqual(self.opened(run_id, other).get_by_role("button", name="Stop").count(), 0)
        self.api("post", f"/api/runs/{run_id}/stop")


if __name__ == "__main__":
    unittest.main()
