"""Stopping a run (runner.StopSignal), without a real phone: the phones here are a stand-in for Appium on this
computer, so these tests prove what Test Buddy sends, not what a real device does with it.

Run:  cd engine && python -m unittest discover -s tests -p test_stop_run.py"""
import json
import tempfile
import threading
import time
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from testbuddy import notify, quality
from testbuddy.analytics import summarize
from testbuddy.doctor import selenium_check, web_check
from testbuddy.drivers import DriverError
from testbuddy.drivers.android import AndroidDriver
from testbuddy.drivers.api import ApiDriver
from testbuddy.drivers.fake import FakeDriver
from testbuddy.drivers.ios import IOSDriver
from testbuddy.drivers.selenium_web import SeleniumWebDriver
from testbuddy.drivers.web import WebDriver
from testbuddy.plan import plan_from_dict
from testbuddy.report import write_report
from testbuddy.runner import StopSignal, run_plan

APP = {"start": "home", "screens": {"home": {"elements": [{"id": "a", "text": "A"}, {"id": "buy", "text": "Place Order"}]}}}


def plan(*steps, **app):
    return plan_from_dict({"name": "Stop me", "app": app or {"package": "com.example.shop"}, "steps": list(steps)})


TAP = {"action": "tap", "target": "id=a"}


class Case(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.out, self.stop = tmp.name, StopSignal()

    def run_it(self, body, driver, **kw):
        result = run_plan(body, driver, out_root=self.out, timeout=1, stop=self.stop, **kw)
        saved = json.loads((Path(result.folder) / "results.json").read_text(encoding="utf-8"))
        self.assertEqual((saved["status"], saved["message"]), (result.status, result.message))
        self.assertTrue(write_report(result))
        return result

    def serve(self, handler):
        server = ThreadingHTTPServer(("127.0.0.1", 0), handler)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        return f"http://127.0.0.1:{server.server_address[1]}"


class SignalTests(unittest.TestCase):
    def test_asked_once_again_and_too_late(self):
        s = StopSignal()
        self.assertEqual((s.request("tess"), s.request("admin"), s.by, s.end(), s.request("x")),
                         (True, False, "tess", True, None))
        late = StopSignal()
        self.assertFalse(late.end())
        self.assertIsNone(late.request("tess"))
        self.assertFalse(late.requested())                        # the result stays what it was

    def test_stop_and_end_at_the_same_moment_always_agree(self):
        for _ in range(300):
            s, got, go = StopSignal(), {}, threading.Barrier(2)

            def ask():
                go.wait()
                got["asked"] = s.request()
            t = threading.Thread(target=ask)
            t.start()
            go.wait()
            ended_stopped = s.end()
            t.join()
            self.assertEqual(got["asked"] is True, ended_stopped)


class RunnerTests(Case):
    def test_before_it_opens_nothing_is_opened(self):
        self.stop.request("tess")
        d = FakeDriver(APP)
        r = self.run_it(plan(TAP), d)
        self.assertEqual((r.status, r.message, d.started), ("STOPPED", "Stopped by tess after 0 of 1 steps.", False))

    def test_the_step_in_progress_finishes_and_the_next_does_not_start(self):
        d = FakeDriver(APP)
        r = self.run_it(plan(TAP, TAP, TAP), d, on_step=lambda s: self.stop.request("tess"))
        self.assertEqual([s.status for s in r.steps], ["PASSED", "SKIPPED", "SKIPPED"])
        self.assertEqual((r.status, r.message, d.stopped), ("STOPPED", "Stopped by tess after 1 of 3 steps.", True))
        self.assertEqual(r.diagnosis, {})
        self.assertFalse((Path(r.folder) / "bug-report.md").exists())
        self.assertIn("Stopped by tess", (Path(r.folder) / "report.html").read_text(encoding="utf-8"))

    def test_during_the_last_step_or_a_step_that_then_fails_it_is_still_stopped(self):
        for target, step in (("id=a", "PASSED"), ("id=missing", "FAILED")):
            with self.subTest(step):
                self.stop = StopSignal()
                d = FakeDriver(APP)
                tap = d.tap
                d.tap = lambda *a: (self.stop.request("tess"), tap(*a))
                r = self.run_it(plan({"action": "tap", "target": target}), d)
                self.assertEqual((r.status, r.steps[0].status, r.diagnosis), ("STOPPED", step, {}))
                self.assertIn("after 1 of 1 steps", r.message)

    def test_a_stop_after_the_end_changes_nothing(self):
        d = FakeDriver(APP)
        d.stop = lambda: self.assertIsNone(self.stop.request("tess"))      # while the browser is closing
        self.assertEqual(self.run_it(plan(TAP), d).status, "PASSED")

    def test_a_risky_step_approved_at_the_same_moment_never_runs(self):
        d = FakeDriver(APP)
        r = self.run_it(plan({"action": "tap", "target": "id=buy", "description": "place the order"}), d,
                        approve=lambda step, why: self.stop.request("tess"))              # approved: True
        self.assertEqual((r.status, r.steps[0].status, d.actions), ("STOPPED", "SKIPPED", []))

    def test_a_pause_ends_early(self):
        threading.Timer(0.2, self.stop.request).start()
        t0 = time.monotonic()
        r = self.run_it(plan({"action": "wait", "value": "30"}), FakeDriver(APP))
        self.assertLess(time.monotonic() - t0, 5)
        self.assertEqual((r.status, r.steps[0].status, r.steps[0].message), ("STOPPED", "SKIPPED", "Stopped during this pause."))

    def test_a_failed_clean_up_is_said_and_without_an_answer_it_is_not_called_stopped(self):
        for problem, status in (("raises", "ERROR"), ("noted", "STOPPED")):
            with self.subTest(problem):
                self.stop = StopSignal()
                d = FakeDriver(APP)
                if problem == "raises":
                    d.stop = mock.Mock(side_effect=DriverError("The browser did not answer in time."))
                else:
                    d.stop_problem = "The browser may still be open."
                r = self.run_it(plan(TAP, TAP), d, on_step=lambda s: self.stop.request())
                self.assertEqual((r.status, self.stop.unconfirmed), (status, problem == "raises"))
                self.assertIn("The stop is not confirmed: " if problem == "raises" else "Warning: ", r.message)
                self.assertIn("still be open", r.message)

    def test_a_run_nobody_stopped_is_as_before(self):
        d = FakeDriver(APP)
        self.assertEqual(run_plan(plan(TAP), d, out_root=self.out).message, "All 1 steps passed.")
        d.stop_problem = "The browser may still be open."
        r = run_plan(plan(TAP), d, out_root=self.out)
        self.assertEqual((r.status, r.message), ("PASSED", "All 1 steps passed. Warning: The browser may still be open."))
        d.stop = mock.Mock(side_effect=DriverError("no answer"))
        with self.assertRaises(DriverError):
            run_plan(plan(TAP), d, out_root=self.out)


class LoadTests(Case):
    def test_no_request_starts_after_the_stop(self):
        test, sent, lock = self, [], threading.Lock()

        class Site(BaseHTTPRequestHandler):
            def do_GET(self):
                if self.path != "/load":
                    self.send_response(200)
                    self.end_headers()
                    return
                with lock:
                    sent.append(1)
                    if len(sent) == 4:                       # all four at once are on their way: stop now
                        test.stop.request("tess")
                test.stop.wait(10)
                self.send_response(200)
                self.end_headers()

            def log_message(self, *a):
                pass
        url = self.serve(Site)
        body = plan_from_dict({"name": "Load", "platform": "api", "app": {"url": url}, "steps": [
            {"action": "load_test", "target": "GET /load", "value": "requests=500 at_once=4 p95<1"},
            {"action": "request", "target": "GET /after"}]})
        t0 = time.monotonic()
        r = self.run_it(body, ApiDriver(url))
        self.assertLess(time.monotonic() - t0, 20)
        self.assertEqual(len(sent), 4)
        self.assertEqual([s.status for s in r.steps], ["SKIPPED", "SKIPPED"])      # too few answers to judge
        self.assertEqual((r.status, r.steps[0].message), ("STOPPED", "Stopped after 4 of 500 requests."))

    def test_a_redirect_is_not_followed_after_the_stop(self):
        test, sent = self, []

        class Site(BaseHTTPRequestHandler):
            def do_GET(self):
                sent.append(self.path)
                if self.path == "/load":
                    test.stop.request("tess")                # while this answer is on its way
                    self.send_response(302)
                    self.send_header("Location", "/next")
                else:
                    self.send_response(200)
                self.send_header("Content-Length", "0")
                self.end_headers()

            def log_message(self, *a):
                pass
        url = self.serve(Site)
        body = plan_from_dict({"name": "Load", "platform": "api", "app": {"url": url}, "steps": [
            {"action": "load_test", "target": "GET /load", "value": "requests=50 at_once=1"}]})
        r = self.run_it(body, ApiDriver(url))
        self.assertEqual([p for p in sent if p != "/"], ["/load"])
        self.assertEqual((r.status, r.steps[0].message), ("STOPPED", "Stopped after 1 of 50 requests."))
        self.assertEqual(r.steps[0].details["statuses"], {"302": 1})               # what it really answered
        sent.clear()
        ApiDriver(url).sender("GET", "/load")()
        self.assertEqual(sent, ["/load", "/next"])                                 # without a stop: as before

    def test_a_slow_answer_is_waited_for(self):
        test, ended = self, []

        class Site(BaseHTTPRequestHandler):
            def do_GET(self):
                self.send_response(200)
                self.send_header("Content-Length", "4")
                self.end_headers()
                if self.path == "/load":
                    test.stop.request("tess")
                    for _ in range(4):
                        time.sleep(0.25)
                        self.wfile.write(b"x")
                    ended.append(1)

            def log_message(self, *a):
                pass
        url = self.serve(Site)
        body = plan_from_dict({"name": "Load", "platform": "api", "app": {"url": url}, "steps": [
            {"action": "load_test", "target": "GET /load", "value": "requests=50 at_once=1"}]})
        r = self.run_it(body, ApiDriver(url))
        self.assertEqual((ended, r.steps[0].details["statuses"]), ([1], {"200": 1}))

    def test_stopped_before_the_first_request(self):
        send = mock.Mock()
        self.assertEqual(quality.run_load(send, {"requests": 50, "at_once": 5}, lambda: True)["requests"], 0)
        send.assert_not_called()


class PhoneTests(Case):
    """Appium's side is a stand-in: opening waits until the test lets it, and every call is written down."""

    def appium(self, close=(200, {"value": None})):
        opening, let_open, calls = threading.Event(), threading.Event(), []

        class Appium(BaseHTTPRequestHandler):
            def answer(self):
                self.rfile.read(int(self.headers.get("Content-Length") or 0))
                calls.append((self.command, self.path))
                code, body = 200, {"value": None}
                if (self.command, self.path) == ("POST", "/session"):
                    opening.set()
                    let_open.wait(10)
                    body = {"value": {"sessionId": "mine", "capabilities": {}}}
                elif self.command == "DELETE":
                    code, body = close
                data = json.dumps(body).encode()
                self.send_response(code)
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)
            do_GET = do_POST = do_DELETE = answer

            def log_message(self, *a):
                pass
        return self.serve(Appium), opening, let_open, calls

    def drivers(self, url):
        return {"android": AndroidDriver(url, app_package="com.example.shop", check_device=False),
                "ios": IOSDriver(url, bundle_id="com.example.shop")}

    def test_while_opening_it_waits_then_closes_its_own_session_only(self):
        for name in ("android", "ios"):
            with self.subTest(name):
                self.stop = StopSignal()
                url, opening, let_open, calls = self.appium()
                got = {}
                t = threading.Thread(target=lambda: got.update(r=self.run_it(
                    plan({"action": "wait", "value": "0.1"}), self.drivers(url)[name])))
                t.start()
                self.assertTrue(opening.wait(10))
                self.stop.request("tess")
                time.sleep(0.3)
                self.assertTrue(t.is_alive())                       # not abandoned: it has no session id yet
                self.assertEqual(calls, [("POST", "/session")])
                let_open.set()
                t.join(20)
                self.assertEqual((got["r"].status, got["r"].steps[0].status), ("STOPPED", "SKIPPED"))
                self.assertEqual([c for c in calls if c[0] == "DELETE"], [("DELETE", "/session/mine")])

    def test_a_session_that_does_not_close_is_said(self):
        lost = {"value": {"error": "unknown error", "message": "stuck"}}
        gone = {"value": {"error": "invalid session id", "message": "closed already"}}
        for close, warned in (((500, lost), True), ((404, gone), False)):
            with self.subTest(warned=warned):
                self.stop = StopSignal()
                url, _, let_open, calls = self.appium(close)
                let_open.set()
                d = self.drivers(url)["android"]
                r = self.run_it(plan({"action": "wait", "value": "0.1"}, {"action": "wait", "value": "0.1"}),
                                d, on_step=lambda s: self.stop.request())
                self.assertEqual(d.in_use_for, 300 if warned else 0)       # how long the server keeps the phone
                self.assertEqual(r.status, "STOPPED")
                self.assertEqual("may stay in use until Appium closes it after 300 seconds" in r.message, warned, r.message)
                self.assertEqual(calls.count(("DELETE", "/session/mine")), 1)

    def test_a_session_that_may_open_later_keeps_the_phone_reserved(self):
        d = self.drivers("http://127.0.0.1:1")["ios"]
        with mock.patch("urllib.request.urlopen", side_effect=TimeoutError()), self.assertRaises(DriverError):
            d.start()
        self.assertEqual(d.in_use_for, 300)

    def test_an_opening_that_is_given_up_keeps_its_warning(self):
        d = FakeDriver(APP)

        def start():
            self.stop.request("tess")
            raise DriverError("Appium did not open the app. Appium may still open the app later.")
        d.start = start
        r = self.run_it(plan(TAP), d)
        self.assertEqual(r.status, "STOPPED")
        self.assertIn("may still open the app later", r.message)


class BrowserCloseTests(unittest.TestCase):
    def test_a_browser_whose_driver_program_is_gone_is_noted(self):
        d = SeleniumWebDriver("http://127.0.0.1:1/")                # not Windows: there the job object ends it
        d._d = mock.Mock(**{"service.process.poll.return_value": 1})       # quit() would report success
        d.stop()
        self.assertIn("may still be open", d.stop_problem)

    def test_a_browser_that_does_not_close_is_noted(self):
        broken = mock.Mock(**{"close.side_effect": OSError("x"), "quit.side_effect": OSError("x")})
        web = WebDriver("http://127.0.0.1:1/")
        web._run(lambda: None)                                      # its worker thread, without a browser
        web._browser = broken
        selenium = SeleniumWebDriver("http://127.0.0.1:1/")
        selenium._d = broken
        for d in (web, selenium):
            d.stop()
            self.assertIn("may still be open", d.stop_problem)


@unittest.skipUnless(web_check()["ok"] is True, "Playwright with Chromium is not installed")
class RealBrowserTests(Case):
    """Real browsers on a small page of this computer: after a stop, the browser program has really ended."""

    def setUp(self):
        super().setUp()

        class Site(BaseHTTPRequestHandler):
            def do_GET(self):
                self.send_response(200)
                self.send_header("Content-Type", "text/html")
                self.end_headers()
                self.wfile.write(b"<title>x</title><button id=a>A</button>")

            def log_message(self, *a):
                pass
        self.url = self.serve(Site)

    def stopped(self, driver):
        body = plan_from_dict({"name": "Browser", "platform": "web", "app": {"url": self.url}, "steps": [TAP, TAP]})
        kept = {}

        def on_step(step):
            kept["browser"] = getattr(driver, "_browser", None) or driver._d
            self.stop.request("tess")
        r = self.run_it(body, driver, on_step=on_step)
        self.assertEqual((r.status, [s.status for s in r.steps]), ("STOPPED", ["PASSED", "SKIPPED"]), r.message)
        self.assertNotIn("Warning", r.message)
        return kept["browser"]

    def test_playwright(self):
        self.assertFalse(self.stopped(WebDriver(self.url)).is_connected())

    @unittest.skipUnless("Chrome" in selenium_check()["detail"], "Selenium with Chrome is not available")
    def test_selenium(self):
        self.assertIsNotNone(self.stopped(SeleniumWebDriver(self.url)).service.process.poll())


class CountingTests(unittest.TestCase):
    def run_of(self, status):
        return SimpleNamespace(status=status, name="T", message="Stopped by tess.", diagnosis={}, steps=[], folder="")

    def test_a_stopped_run_is_not_a_failure_in_the_numbers_or_messages(self):
        today = time.strftime("%Y-%m-%dT%H:%M:%S")
        rec = [{"key": "a", "name": "A", "status": s, "started": today, "seconds": 1, "failed_summary": "", "cause": ""}
               for s in ("PASSED", "STOPPED")]
        totals = summarize(rec)["totals"]
        self.assertEqual((totals["runs"], totals["pass_rate"], totals["FAILED"]), (1, 100, 0))
        text = notify.slack_text([self.run_of("PASSED"), self.run_of("STOPPED")])
        self.assertNotIn(":x:", text)
        self.assertIn(":x:", notify.slack_text([self.run_of("STOPPED"), self.run_of("FAILED")]))
        body = notify.teams_card([self.run_of("STOPPED")])["attachments"][0]["content"]["body"]
        self.assertEqual((body[0]["color"], body[2]["facts"][0]["title"]), ("Default", "■ stopped"))
        with self.assertRaises(notify.NotifyError):
            notify.create_jira_issue(self.run_of("STOPPED"))


if __name__ == "__main__":
    unittest.main()
