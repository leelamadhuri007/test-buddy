"""Ending the server (testbuddy_web/shutdown.py): Ctrl+C and SIGTERM stop every run, recording and exploration, the
server waits until each has really ended, and nothing is called STOPPED before that. The phones are stand-ins: these
tests prove what Test Buddy does, not what a real phone does.

Run:  cd web/backend && python -m unittest discover -s tests -p test_shutdown.py"""
import io
import json
import os
import signal
import socket
import subprocess
import sys
import tempfile
import threading
import time
import unittest
import urllib.request
from contextlib import redirect_stdout
from http.cookiejar import CookieJar
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest import mock

from fastapi.testclient import TestClient

from testbuddy.doctor import selenium_check, web_check
from testbuddy.drivers import DriverError
from testbuddy.drivers.android import AndroidDriver
from testbuddy.drivers.fake import FakeDriver
from testbuddy.drivers.ios import IOSDriver
from testbuddy_web import __main__ as cli
from testbuddy_web import shutdown
from testbuddy_web.app import create_app, make_driver
from testbuddy_web.db import Database, DatabaseProblem

from test_api import ADMIN, GOOD, RISKY, SHOP, fake_doctor, logged_in
from test_stage11 import SHOP as AI_SHOP
from test_stage11 import Scripted, go
from test_stop_runs import WEB, Held

BACKEND = Path(__file__).resolve().parents[1]
sys.path.append(str(BACKEND.parents[1] / "engine" / "tests"))
WINDOWS = sys.platform == "win32"
BY_SERVER = "Stopped by the server shutting down"


class ShutdownTests(unittest.TestCase):
    """The app itself, with stand-in devices that wait until the test lets them."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(tmp.cleanup)
        self.next, self.used, self.provider = [], [], None

        def factory(plan, settings):
            d = self.next.pop(0) if self.next else Held()
            self.used.append(d)
            return d
        self.data = Path(tmp.name)
        self.app = create_app(tmp.name, driver_factory=factory, doctor=fake_doctor, ai_provider=lambda: self.provider)
        self.m, self.down, self.db = self.app.state.manager, self.app.state.shutdown, self.app.state.db
        self.c = logged_in(self.app)
        self.over, self.out = threading.Event(), io.StringIO()
        self.addCleanup(self.finish)

    def finish(self):
        for d in self.used + self.next:
            getattr(d, "go", threading.Event()).set()

    def close(self):
        """The server's end, in the background: self.over is set when the server would give back its data folder."""
        ready, end = threading.Event(), threading.Event()

        def serve():
            with redirect_stdout(self.out), TestClient(self.app):
                ready.set()
                end.wait(30)
            self.over.set()
        threading.Thread(target=serve, daemon=True).start()
        self.assertTrue(ready.wait(10))
        end.set()
        self.assertTrue(self.down._asked.wait(10))

    def held(self, what, body=GOOD):
        d = Held(what)
        self.next.append(d)
        return d, self.run_of(body, d)

    def run_of(self, body, reached=None, many=False):
        pid = self.c.post("/api/plans", json={"plan": body}).json()["id"]
        r = self.c.post("/api/plans/run-many", json={"plan_ids": [pid]}) if many else self.c.post(f"/api/plans/{pid}/run")
        self.assertEqual(r.status_code, 202, r.text)
        if reached:
            self.assertTrue(reached.reached.wait(10))
        return r.json()["runs"][0]["run_id"] if many else r.json()["run_id"]

    def until(self, ok, what="", seconds=15):
        end = time.monotonic() + seconds
        while not ok():
            self.assertLess(time.monotonic(), end, what or self.down.left())
            time.sleep(0.02)

    def row(self, run_id):
        r = self.db.get_run(run_id)
        return r["status"], r["message"]

    def test_every_kind_of_run_is_stopped_by_its_own_worker(self):
        phone, running = self.held("tap")
        queued = self.run_of(GOOD, many=True)                       # waits for the same phone
        site, opening = self.held("start", WEB)
        self.c.put("/api/settings", json={"parallel_runs": 1})
        waiting = self.run_of(WEB)                                  # waits for a free place
        self.close()
        self.until(lambda: self.row(queued)[0] == self.row(waiting)[0] == "STOPPED")
        self.assertEqual((self.row(running)[0], self.row(opening)[0]), ("RUNNING", "STARTING"))       # both still work
        self.assertFalse(self.over.is_set())
        phone.go.set()
        site.go.set()
        self.assertTrue(self.over.wait(15), self.down.left())
        self.assertEqual(self.row(running), ("STOPPED", f"{BY_SERVER} after 1 of 4 steps."))
        self.assertEqual(self.row(opening), ("STOPPED", f"{BY_SERVER} after 0 of 4 steps."))
        self.assertEqual(self.row(queued), ("STOPPED", f"{BY_SERVER} before it started."))
        self.assertEqual((phone.closed, site.closed, self.m.busy()), (1, 1, False))

    def test_a_run_waiting_for_an_approval(self):
        run_id = self.run_of(RISKY)
        self.until(lambda: self.row(run_id)[0] == "WAITING_APPROVAL")
        self.close()
        self.assertTrue(self.over.wait(15))
        self.assertEqual(self.row(run_id)[0], "STOPPED")

    def test_after_the_limit_it_warns_and_waits_and_nothing_is_called_stopped(self):
        d, run_id = self.held("tap")
        with mock.patch.object(shutdown, "WARN_EVERY", 0.3):
            self.close()
            self.until(lambda: self.out.getvalue().count("Still stopping after") >= 3)
            self.assertEqual((self.row(run_id)[0], self.over.is_set(), self.m.busy(), d.closed), ("RUNNING", False, True, 0))
            self.assertIn(f"Not closed yet: run {run_id}.", self.out.getvalue())
            d.go.set()
            self.assertTrue(self.over.wait(15))
        self.assertEqual(self.row(run_id)[0], "STOPPED")

    def test_a_run_that_was_already_closing_keeps_its_result(self):
        d, run_id = self.held("stop")
        self.close()
        self.assertFalse(self.over.wait(0.5))                       # its browser is still closing
        d.go.set()
        self.assertTrue(self.over.wait(15))
        self.assertEqual(self.row(run_id)[0], "PASSED")

    def test_nothing_new_starts(self):
        pid = self.c.post("/api/plans", json={"plan": GOOD}).json()["id"]
        d, _ = self.held("tap", WEB)
        self.provider = Scripted([])
        self.close()
        before = len(self.db.list_runs())
        for path, body in ((f"/api/plans/{pid}/run", None), ("/api/plans/run-many", {"plan_ids": [pid]}),
                           ("/api/recorder/start", {"package": "com.example.shop"}),
                           ("/api/ai/explore", {"goal": "log in", "platform": "android", "package": "com.example.shop"})):
            with self.subTest(path):
                r = self.c.post(path, json=body)
                self.assertEqual((r.status_code, "shutting down" in r.text), (503, True), r.text)
        self.assertEqual((len(self.db.list_runs()), len(self.used), self.m.busy()), (before, 1, False))

    def test_a_run_that_starts_at_the_same_moment_is_stopped_before_it_opens_anything(self):
        create = self.db.create_run

        def closing(*a, **k):                                       # after the first check, before the run is known
            run_id = create(*a, **k)
            self.m.close()
            return run_id
        with mock.patch.object(self.db, "create_run", closing):
            run_id = self.run_of(GOOD)
        self.until(lambda: self.row(run_id)[0] == "STOPPED")
        self.assertFalse(any(d.started for d in self.used))

    def test_many_starts_and_the_end_at_once_leave_nothing(self):
        pid = self.c.post("/api/plans", json={"plan": WEB}).json()["id"]
        codes, begin = [], threading.Barrier(9)

        def start():
            begin.wait()
            codes.append(self.c.post(f"/api/plans/{pid}/run").status_code)
        clicks = [threading.Thread(target=start) for _ in range(8)]
        [t.start() for t in clicks]
        begin.wait()
        self.m.close()
        [t.join(20) for t in clicks]
        self.until(lambda: not self.m.unfinished())
        self.assertLessEqual(set(codes), {202, 503})
        rows = [r["status"] for r in self.db.list_runs()]
        self.assertEqual(len(rows), codes.count(202))
        self.assertLessEqual(set(rows), {"STOPPED", "PASSED"})
        self.assertEqual((self.m.running(), sum(d.started and not d.stopped for d in self.used)), (0, 0))

    def test_a_close_without_an_answer_is_an_error_not_stopped(self):
        for what in ("a step", "an unexpected problem"):
            with self.subTest(what):
                self.m.closing = False
                d, run_id = self.held("tap", WEB)
                d.stop = mock.Mock(side_effect=DriverError("The browser did not answer in time."))
                self.m.close()
                with mock.patch.object(FakeDriver, "tap", side_effect=RuntimeError("boom") if "un" in what else None):
                    d.go.set()
                    self.until(lambda: not self.m.unfinished())
                status, message = self.row(run_id)
                self.assertEqual(status, "ERROR")
                self.assertIn(BY_SERVER, message)
                self.assertIn("The stop is not confirmed", message)
                saved = json.loads((Path(self.db.get_run(run_id)["folder"]) / "results.json").read_text(encoding="utf-8"))
                self.assertEqual(saved["status"], "ERROR")

    def test_a_browser_that_still_works_after_its_run_keeps_the_server(self):
        work = threading.Event()
        self.addCleanup(work.set)
        threading.Thread(target=work.wait, daemon=True, name="web-driver").start()       # as after a close timed out
        self.close()
        self.assertFalse(self.over.wait(0.5))
        self.assertEqual(self.down.left(), ["a browser that does not answer"])
        work.set()
        self.assertTrue(self.over.wait(10))

    # ------------------------------------------------------------ recordings and explorations

    def test_an_open_recording_is_closed(self):
        d = Held("stop")
        self.next.append(d)
        self.assertEqual(self.c.post("/api/recorder/start", json={"package": "com.example.shop"}).status_code, 200)
        self.close()
        self.assertTrue(d.reached.wait(10))
        self.assertEqual((self.over.is_set(), self.m.busy(), self.down.left()), (False, True, ["the recording"]))
        d.go.set()
        self.assertTrue(self.over.wait(10))
        self.assertEqual((d.closed, self.m.busy()), (1, False))

    def test_a_recording_that_is_opening_is_waited_for_and_closed(self):
        d = Held("start")
        self.next.append(d)
        t = threading.Thread(target=self.c.post, args=("/api/recorder/start",), kwargs={"json": {"package": "com.example.shop"}})
        t.start()
        self.assertTrue(d.reached.wait(10))
        self.close()
        self.assertFalse(self.over.wait(0.5))
        d.go.set()
        self.assertTrue(self.over.wait(10))
        t.join(10)
        self.assertEqual((d.closed, self.m.busy()), (1, False))

    def test_a_recording_that_does_not_open_or_close_is_not_left_or_hidden(self):
        d = Held()
        d.screenshot = d.start = mock.Mock(side_effect=DriverError("no"))
        self.next.append(d)
        self.assertEqual(self.c.post("/api/recorder/start", json={"package": "com.example.shop"}).status_code, 422)
        self.assertEqual((d.closed, self.m.busy()), (1, False))             # it may have opened a browser already
        d = Held()
        self.next.append(d)
        self.c.post("/api/recorder/start", json={"package": "com.example.shop"})
        d.stop = mock.Mock(side_effect=DriverError("no answer"))
        self.close()
        self.assertTrue(self.over.wait(10))
        self.assertIn("The recording: closing it failed", self.out.getvalue())

    def explore(self, answers):
        self.provider = Scripted(answers)
        d = Held("tap" if len(answers) == 1 else "")
        FakeDriver.__init__(d, AI_SHOP)
        self.next.append(d)
        r = self.c.post("/api/ai/explore", json={"goal": "log in", "platform": "android", "package": "com.example.shop"})
        self.assertEqual(r.status_code, 202, r.text)
        return d

    def test_an_exploration_ends_after_its_current_step(self):
        d = self.explore([go("tap", "id=login")])
        self.assertTrue(d.reached.wait(10))
        self.close()
        self.assertFalse(self.over.wait(0.5))
        self.assertEqual(self.down.left(), ["the AI exploration"])
        d.go.set()
        self.assertTrue(self.over.wait(10))
        self.assertEqual((self.app.state.explorer.state()["status"], d.closed, self.m.busy()), ("stopped", 1, False))

    def test_an_exploration_that_waits_for_an_approval(self):
        d = self.explore([go("tap", "id=login"), go("tap", "id=order", description="Place the order")])
        self.until(lambda: self.app.state.explorer.state().get("approval"))
        d.stop_problem = "The browser may still be open."
        self.close()
        self.assertTrue(self.over.wait(10))
        self.assertNotIn(("tap", "id=order"), [a[:2] for a in d.actions])
        self.assertIn("Warning: The browser may still be open.", self.app.state.explorer.state()["message"])

    # ------------------------------------------------------------ phones (a stand-in for Appium) and load tests

    def serve(self, answer):
        class Site(BaseHTTPRequestHandler):
            def do(self):
                self.rfile.read(int(self.headers.get("Content-Length") or 0))
                code, body, headers = answer(self.command, self.path)
                data = json.dumps(body).encode()
                self.send_response(code)
                for k, v in {**headers, "Content-Length": len(data)}.items():
                    self.send_header(k, str(v))
                self.end_headers()
                self.wfile.write(data)
            do_GET = do_POST = do_DELETE = do

            def log_message(self, *a):
                pass
        s = ThreadingHTTPServer(("127.0.0.1", 0), Site)
        threading.Thread(target=s.serve_forever, daemon=True).start()
        self.addCleanup(s.server_close)
        self.addCleanup(s.shutdown)
        return f"http://127.0.0.1:{s.server_address[1]}"

    def test_a_phone_that_is_opening_is_waited_for_then_its_session_is_closed(self):
        for name in ("android", "ios"):
            with self.subTest(name):
                opening, let, calls = threading.Event(), threading.Event(), []

                def appium(method, path):
                    calls.append((method, path))
                    if (method, path) == ("POST", "/session"):
                        opening.set()
                        let.wait(15)
                        return 200, {"value": {"sessionId": "mine", "capabilities": {}}}, {}
                    return 200, {"value": None}, {}
                url = self.serve(appium)
                self.next.append(AndroidDriver(url, app_package="com.example.shop", check_device=False)
                                 if name == "android" else IOSDriver(url, bundle_id="com.example.shop"))
                self.m.closing = False
                run_id = self.run_of({**GOOD, "platform": name, "app": {"bundle_id": "com.example.shop"} if name == "ios"
                                      else GOOD["app"]})
                self.assertTrue(opening.wait(10))
                self.m.close()
                time.sleep(0.3)
                self.assertEqual((self.row(run_id)[0], self.m.busy(), calls), ("STARTING", True, [("POST", "/session")]))
                let.set()
                self.until(lambda: not self.m.unfinished())
                self.assertEqual(self.row(run_id)[0], "STOPPED")
                self.assertIn(("DELETE", "/session/mine"), calls)
                self.until(lambda: not self.m.busy())

    def test_a_phone_that_does_not_close_stays_reserved_until_its_session_ends(self):
        def appium(method, path):
            if method == "DELETE":
                return 500, {"value": {"error": "unknown error", "message": "stuck"}}, {}
            return 200, {"value": {"sessionId": "mine", "capabilities": {}} if path == "/session" else None}, {}
        self.next.append(AndroidDriver(self.serve(appium), app_package="com.example.shop", check_device=False, idle_timeout=2))
        run_id = self.run_of({**GOOD, "steps": [{"action": "wait", "value": "20"}]})
        self.until(lambda: self.row(run_id)[0] == "RUNNING")
        self.close()
        self.until(lambda: not self.m.unfinished())
        status, message = self.row(run_id)
        self.assertEqual(status, "STOPPED")                         # its worker has ended; what may be open is said
        self.assertIn("Warning: The device session could not be closed", message)
        self.assertEqual((self.m.busy(), self.over.is_set()), (True, False))
        self.assertEqual(self.down.left(), ["a phone whose session may still be open"])
        self.assertTrue(self.over.wait(10))
        self.assertFalse(self.m.busy())

    def test_a_load_test_sends_nothing_more(self):
        sent, four, let = [], threading.Event(), threading.Event()

        def site(method, path):
            if path != "/load":
                return 200, "", {}
            sent.append(path)
            if len(sent) == 4:
                four.set()
            let.wait(15)
            return 302, "", {"Location": "/load"}
        url = self.serve(site)
        self.next.append(make_driver(__import__("testbuddy.plan", fromlist=["x"]).plan_from_dict(
            body := {"name": "Load", "platform": "api", "app": {"url": url}, "steps": [
                {"action": "load_test", "target": "GET /load", "value": "requests=300 at_once=4"}]}), {}))
        run_id = self.run_of(body)
        self.assertTrue(four.wait(10))
        self.close()
        self.assertFalse(self.over.wait(0.5))                       # four are on their way
        let.set()
        self.assertTrue(self.over.wait(15))
        time.sleep(0.5)
        self.assertEqual((len(sent), self.row(run_id)[0]), (4, "STOPPED"))
        self.assertEqual(self.db.get_run(run_id)["steps"][0]["message"], "Stopped after 4 of 300 requests.")


# Starts the server in a terminal of its own and presses Ctrl+C there for every line it reads. Windows sends Ctrl+C to
# every program of the terminal, so the server's helpers get it too, as when a person presses it.
TERMINAL = """
import ctypes, os, subprocess, sys, threading
k = ctypes.windll.kernel32
k.SetConsoleCtrlHandler(None, False)
p = subprocess.Popen(sys.argv[1:], stdin=subprocess.DEVNULL)
k.SetConsoleCtrlHandler(None, True)
def keys():
    for _ in sys.stdin:
        k.GenerateConsoleCtrlEvent(0, 0)
threading.Thread(target=keys, daemon=True).start()
code = p.wait()
sys.stdout.flush()
os._exit(code)
"""
# SIGTERM as Docker sends it: to the server only. Windows has none, so there the server raises it itself.
TERM = """
import runpy, signal, sys, threading
def wait():
    for _ in sys.stdin:
        signal.raise_signal(signal.SIGTERM)
threading.Thread(target=wait, daemon=True).start()
sys.argv[0] = "testbuddy_web"
runpy.run_module("testbuddy_web", run_name="__main__")
"""


class RealServerTests(unittest.TestCase):
    """python -m testbuddy_web in its own terminal, with real browsers, a temporary data folder and a real Ctrl+C."""

    @classmethod
    def setUpClass(cls):
        if web_check()["ok"] is not True:
            raise unittest.SkipTest("Playwright with Chromium is not installed")
        cls.selenium = "Chrome" in selenium_check()["detail"]

    def setUp(self):
        tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(tmp.cleanup)
        self.data = Path(tmp.name) / "data"
        self.log = Path(tmp.name) / "log.txt"

        class Site(BaseHTTPRequestHandler):
            def do_GET(self):
                self.send_response(200)
                self.send_header("Content-Type", "text/html")
                self.end_headers()
                self.wfile.write(b"<title>x</title><button id=a>A</button>")

            def log_message(self, *a):
                pass
        site = ThreadingHTTPServer(("127.0.0.1", 0), Site)
        threading.Thread(target=site.serve_forever, daemon=True).start()
        self.addCleanup(site.server_close)
        self.addCleanup(site.shutdown)
        self.site = f"http://127.0.0.1:{site.server_address[1]}/"

    def start(self, how="ctrl+c"):
        with socket.socket() as s:
            s.bind(("127.0.0.1", 0))
            self.port = s.getsockname()[1]
        args = ["--no-open", "--port", str(self.port), "--data-dir", str(self.data)]
        extra = {}
        if how == "term":
            cmd = [sys.executable, "-c", TERM, *args]
        elif WINDOWS:
            hidden = subprocess.STARTUPINFO(dwFlags=subprocess.STARTF_USESHOWWINDOW, wShowWindow=subprocess.SW_HIDE)
            cmd = [sys.executable, "-c", TERMINAL, sys.executable, "-m", "testbuddy_web", *args]
            extra = {"creationflags": subprocess.CREATE_NEW_CONSOLE, "startupinfo": hidden}
        else:
            cmd, extra = [sys.executable, "-m", "testbuddy_web", *args], {"start_new_session": True}
        env = {k: v for k, v in os.environ.items() if not k.upper().startswith("TB_")}
        env.update(TB_ENV_FILE=str(self.data / "no.env"), PYTHONIOENCODING="utf-8")
        with open(self.log, "wb") as log:
            self.p = subprocess.Popen(cmd, cwd=BACKEND, env=env, stdin=subprocess.PIPE, stdout=log, stderr=log, **extra)
        self.addCleanup(self.p.wait, 30)
        self.addCleanup(self.p.stdin.close)
        self.addCleanup(self.kill)
        self.how = how
        self.opener = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(CookieJar()))
        end = time.monotonic() + 120
        while True:
            try:
                self.api("GET", "/api/auth/state")
                break
            except OSError:
                self.assertTrue(self.p.poll() is None and time.monotonic() < end, self.log.read_text(errors="replace"))
                time.sleep(0.1)
        self.api("POST", "/api/auth/setup", ADMIN)

    def kill(self):
        """Only if a test failed: this server and what it started."""
        if self.p.poll() is None:
            if WINDOWS:
                subprocess.run(["taskkill", "/F", "/T", "/PID", str(self.p.pid)], capture_output=True, timeout=30)
            else:
                os.killpg(self.p.pid, signal.SIGKILL)

    def api(self, method, path, body=None):
        r = urllib.request.Request(f"http://127.0.0.1:{self.port}{path}", method=method, headers={
            "X-TestBuddy": "1", "Content-Type": "application/json"}, data=json.dumps(body).encode() if body else None)
        with self.opener.open(r, timeout=30) as answer:
            return json.loads(answer.read())

    def signal(self):
        if WINDOWS or self.how == "term":
            self.p.stdin.write(b"\n")
            self.p.stdin.flush()
        else:
            os.killpg(self.p.pid, signal.SIGINT)                    # as a terminal does

    def browsers(self):
        """One run in each engine, waiting for an element that never comes: {run: ...} and the programs."""
        runs = []
        for engine in ("playwright", *(("selenium",) if self.selenium else ())):
            # the first one must still be waiting when the second browser has opened
            self.api("PUT", "/api/settings", {"web_engine": engine, "timeout": 40 if engine == "playwright" else 8})
            plan = {"name": engine, "platform": "web", "app": {"url": self.site},
                    "steps": [{"action": "tap", "target": "id=a"}, {"action": "tap", "target": "id=never"}]}
            pid = self.api("POST", "/api/plans", {"plan": plan})["id"]
            runs.append(self.api("POST", f"/api/plans/{pid}/run")["run_id"])
            end = time.monotonic() + 60
            while (r := self.api("GET", f"/api/runs/{runs[-1]}"))["status"] != "RUNNING" or r.get("current_step") != 2:
                self.assertTrue(r["status"] in ("QUEUED", "STARTING", "RUNNING") and time.monotonic() < end, r)
                time.sleep(0.05)
        if not WINDOWS:
            return runs, {}
        from test_browser_job import family
        programs = family(self.p.pid)
        self.assertIn("chrome-headless-shell.exe", programs.values())
        self.assertEqual("chromedriver.exe" in programs.values(), self.selenium)
        return runs, programs

    def nothing_left(self, programs):
        if WINDOWS:
            from test_browser_job import gone
            self.assertEqual(gone(programs), {})

    def rows(self, runs):
        db = Database(self.data / "testbuddy.db")
        return [(r["status"], r["message"]) for r in map(db.get_run, runs)]

    def locked(self) -> bool:
        try:
            cli.lock_data_folder(self.data).close()
            return False
        except DatabaseProblem:
            return True

    def test_one_ctrl_c_closes_every_browser_and_saves_every_run(self):
        self.start()
        runs, programs = self.browsers()
        self.signal()
        while self.p.poll() is None:                                # locked until the program has ended
            rows, locked = self.rows(runs), self.locked()
            if any(status == "RUNNING" for status, _ in rows):
                self.assertTrue(locked or self.p.poll() is not None)
            time.sleep(0.1)
        self.assertEqual(self.p.returncode, 0, self.log.read_text(errors="replace"))
        for i, (status, message) in enumerate(self.rows(runs)):
            self.assertEqual((status, BY_SERVER in message), ("STOPPED", True), message)
            if WINDOWS or i == 0:                                   # elsewhere Ctrl+C also ends ChromeDriver, which is said
                self.assertNotIn("Warning", message)
        self.nothing_left(programs)
        self.assertFalse(self.locked())

    def test_a_second_ctrl_c_ends_it_at_once_and_nothing_is_called_stopped(self):
        self.start()
        runs, programs = self.browsers()
        self.signal()
        end = time.monotonic() + 10
        while "Waiting for:" not in self.log.read_text(errors="replace") and time.monotonic() < end:
            time.sleep(0.02)
        self.assertTrue(self.locked())
        before = self.rows(runs)
        self.assertIn("RUNNING", [status for status, _ in before])
        self.signal()
        self.assertEqual(self.p.wait(10), 130)
        self.nothing_left(programs)
        self.assertFalse(self.locked())
        self.assertIn("ended before everything was closed", self.log.read_text(errors="replace"))
        after = self.rows(runs)
        Database(self.data / "testbuddy.db").stop_unfinished_runs()              # what the next start does first
        for (status, _), (then, message) in zip(after, self.rows(runs)):
            if status == "RUNNING":                                 # nobody saw its end
                self.assertEqual(then, "ERROR")
                self.assertIn("may still be in use", message)
        self.assertIn("ERROR", [status for status, _ in self.rows(runs)])

    def test_sigterm_as_docker_sends_it(self):
        self.start("term")
        runs, programs = self.browsers()
        self.signal()
        time.sleep(0.5)
        self.signal()                                               # a second SIGTERM does not end it by force
        try:
            self.p.wait(240)                                        # there is no limit; a slow computer needs its time
        except subprocess.TimeoutExpired:
            self.fail(f"not ended: {self.rows(runs)}\n{self.log.read_text(errors='replace')}")
        self.assertNotIn("ended before everything was closed", self.log.read_text(errors="replace"))
        self.assertEqual([status for status, _ in self.rows(runs)], ["STOPPED"] * len(runs))
        self.nothing_left(programs)


if __name__ == "__main__":
    unittest.main()
