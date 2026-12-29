"""E5.2 M2b-2 PR 3: a database that cannot be reached answers 503 (never 401 or a bare 500), shows nothing about the
server, and the commands stop with one line; NUL characters in what people send are refused (400) the same way on
SQLite and PostgreSQL. Here on SQLite, with the outage made up; postgres_tests.py does the same on a real server.
From web/backend:

    ..\\..\\.venv\\Scripts\\python -m unittest tests.test_database_errors -v
"""
import io
import sqlite3
import tempfile
import time
import unittest
from contextlib import redirect_stderr
from unittest import mock

from fastapi.testclient import TestClient

from testbuddy.drivers.fake import FakeDriver
from testbuddy_web import __main__ as cli
from testbuddy_web import accounts
from testbuddy_web import db as dbmod
from testbuddy_web.app import create_app
from testbuddy_web.db import DatabaseProblem, DatabaseUnavailable
from testbuddy_web.runs import DATABASE_PROBLEM

from test_api import GOOD, SHOP, fake_doctor, logged_in

# what an outage message from postgres.py looks like: it names the server, which no answer may show
OUTAGE = "Test Buddy cannot reach its PostgreSQL database (TB_DATABASE_URL) at db.example:5432/tb: connection refused"
HIDDEN = ("db.example", "5432", "TB_DATABASE_URL", "connection refused", "PostgreSQL", "s3cret")
HEADERS = ("x-content-type-options", "referrer-policy", "x-frame-options", "content-security-policy",
           "cross-origin-opener-policy", "permissions-policy")


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.app = create_app(self.tmp.name, driver_factory=lambda plan, s: FakeDriver(SHOP), doctor=fake_doctor)
        self.db = self.app.state.db
        self.c = logged_in(self.app)
        accounts._outage_logged["at"] = None                       # every test starts with no outage logged

    def tearDown(self):
        for t in self.app.state.manager.threads:
            t.join(10)
        self.tmp.cleanup()

    def rows(self, sql, *args):
        with self.db._b.connect() as c:
            return [tuple(r) for r in c.execute(sql, args).fetchall()]

    def outage(self):
        """Every database call fails as an unreachable server's would."""
        return mock.patch.object(self.db._b, "connect", side_effect=DatabaseUnavailable(OUTAGE))

    def assert_unavailable(self, r):
        self.assertEqual(r.status_code, 503, r.text)
        self.assertEqual(r.json(), {"detail": accounts.UNAVAILABLE})
        self.assertEqual(r.headers["retry-after"], "30")
        self.assertEqual(r.headers["cache-control"], "no-store")
        for name in HEADERS:                                       # the security headers too
            self.assertIn(name, r.headers)
        shown = r.text + str(r.headers)
        for secret in HIDDEN:
            self.assertNotIn(secret, shown)


class UnavailableTests(Base):
    def test_a_logged_in_request_answers_503_from_the_guard_not_401(self):
        with self.outage():
            r = self.c.get("/api/plans")                           # the guard looks the session up first
        self.assert_unavailable(r)
        self.assertEqual(self.c.get("/api/plans").status_code, 200)  # back: the same session works

    def test_a_route_answers_503(self):
        with mock.patch.object(self.db, "list_plans", side_effect=DatabaseUnavailable(OUTAGE)):
            r = self.c.get("/api/plans")                           # session found; the route's own call fails
        self.assert_unavailable(r)

    def test_public_routes_answer_503(self):
        anon = TestClient(self.app, headers={"X-TestBuddy": "1"})
        with self.outage():
            self.assert_unavailable(anon.get("/api/auth/state"))     # also the Docker health check
            r = anon.post("/api/auth/login", json={"username": "admin", "password": "blue kettle 7781"})
        self.assert_unavailable(r)
        self.assertNotIn("set-cookie", r.headers)                   # no session made
        self.assertEqual(anon.get("/api/auth/state").json()["user"], None)

    def test_a_write_while_unavailable_changes_nothing(self):
        before = self.rows("SELECT COUNT(*) FROM plans")
        with self.outage():
            self.assert_unavailable(self.c.post("/api/plans", json={"plan": GOOD}))
        self.assertEqual(self.rows("SELECT COUNT(*) FROM plans"), before)

    def test_other_database_errors_stay_a_plain_500(self):
        c = TestClient(self.app, headers={"X-TestBuddy": "1"}, raise_server_exceptions=False,
                       cookies=self.c.cookies)
        with mock.patch.object(self.db, "list_plans", side_effect=sqlite3.IntegrityError("UNIQUE failed: s3cret")):
            r = c.get("/api/plans")
        self.assertEqual(r.status_code, 500)
        self.assertNotIn("s3cret", r.text)
        with self.assertRaises(ZeroDivisionError):                 # a programming error is not hidden as a 503
            with mock.patch.object(self.db, "list_plans", side_effect=ZeroDivisionError):
                self.c.get("/api/plans")

    def test_the_outage_is_logged_once_every_30_seconds_without_details(self):
        with self.outage(), self.assertLogs("testbuddy_web", "WARNING") as logged:
            self.c.get("/api/plans")
            self.c.get("/api/plans")                                # within 30 seconds: no second line
        self.assertEqual(len(logged.records), 1)
        for secret in HIDDEN:
            self.assertNotIn(secret, logged.output[0])
        accounts._outage_logged["at"] = time.monotonic() - accounts.OUTAGE_LOG_EVERY
        with self.outage(), self.assertLogs("testbuddy_web", "WARNING") as logged:
            self.c.get("/api/plans")                                # 30 seconds later: logged again
        self.assertEqual(len(logged.records), 1)


class RunMessageTests(Base):
    def run_with_failing_save(self, error):
        real = self.db.update_run

        def update_run(run_id, **fields):
            if fields.get("status") == "STARTING":
                raise error
            return real(run_id, **fields)
        pid = self.c.post("/api/plans", json={"plan": GOOD}).json()["id"]
        with mock.patch.object(self.db, "update_run", side_effect=update_run):
            run_id = self.c.post(f"/api/plans/{pid}/run").json()["run_id"]
            for t in self.app.state.manager.threads:
                t.join(10)
        return self.db.get_run(run_id)

    def test_a_database_error_in_a_run_is_shown_without_its_text(self):
        for error in (DatabaseUnavailable(OUTAGE), sqlite3.OperationalError("disk I/O error at /srv/s3cret")):
            with self.subTest(type(error).__name__):
                run = self.run_with_failing_save(error)
                self.assertEqual((run["status"], run["message"]), ("ERROR", DATABASE_PROBLEM))

    def test_other_run_errors_keep_their_message(self):
        run = self.run_with_failing_save(ValueError("the app crashed"))
        self.assertEqual((run["status"], run["message"]), ("ERROR", "Test Buddy problem: the app crashed"))

    def test_a_nul_in_a_run_message_is_saved_as_a_replacement_character(self):
        run_id = self.db.create_run(None, "nul", [])
        self.db.update_run(run_id, message="the app said a\x00b", folder="f\x00")
        run = self.db.get_run(run_id)
        self.assertEqual((run["message"], run["folder"]), ("the app said a\ufffdb", "f\ufffd"))

    def test_driver_errors_are_recognised_without_loading_psycopg(self):
        self.assertTrue(dbmod.is_database_error(sqlite3.Error("x")))
        self.assertTrue(dbmod.is_database_error(DatabaseUnavailable("x")))
        self.assertFalse(dbmod.is_database_error(ValueError("x")))
        fake = type("OperationalError", (Exception,), {"__module__": "psycopg.errors"})
        self.assertTrue(dbmod.is_database_error(type("QueryCanceled", (fake,), {})("x")))


class NulTests(Base):
    def refused(self, r):
        self.assertEqual(r.status_code, 400, r.text)
        self.assertEqual(r.json(), {"detail": accounts.NUL_REFUSED})

    def test_nul_in_json_is_refused_and_nothing_is_stored(self):
        plan = lambda **extra: {"plan": {**GOOD, **extra}}         # noqa: E731
        cases = [("POST", "/api/plans", plan(name="a\x00b")),                          # top level
                 ("POST", "/api/plans", plan(steps=[{**GOOD["steps"][0], "value": "x\x00"}])),   # nested
                 ("POST", "/api/plans", plan(**{"key\x00": 1})),                        # a key
                 ("POST", "/api/projects", {"name": "p\x00q"}),
                 ("POST", "/api/users", {"username": "nul", "role": "viewer", "password": "nul words 5512\x00",
                                         "projects": [1]}),
                 ("PUT", "/api/settings", {"cloud_name": "c\x00"})]
        before = [self.rows(f"SELECT COUNT(*) FROM {t}") for t in ("plans", "projects", "users", "settings", "audit")]
        for method, url, body in cases:
            with self.subTest(url=url, body=str(body)[:60]):
                self.refused(self.c.request(method, url, json=body))
        # sent as the \u0000 escape (what json= does) and as text the route would decode the same way
        self.refused(self.c.post("/api/plans", content=b'{"plan": {"name": "a\\u0000b"}}',
                                 headers={"content-type": "application/json"}))
        after = [self.rows(f"SELECT COUNT(*) FROM {t}") for t in ("plans", "projects", "users", "settings", "audit")]
        self.assertEqual(after, before)

    def test_a_login_with_nul_is_refused_before_it_counts(self):
        anon = TestClient(self.app, headers={"X-TestBuddy": "1"})
        self.refused(anon.post("/api/auth/login", json={"username": "ad\x00min", "password": "x"}))
        self.assertEqual(self.rows("SELECT COUNT(*) FROM login_attempts"), [(0,)])
        self.assertEqual(self.rows("SELECT COUNT(*) FROM audit WHERE action LIKE 'login.%'"), [(0,)])

    def test_nul_in_the_query_or_path_is_refused(self):
        self.refused(self.c.get("/api/plans?search=a%00b"))
        self.refused(self.c.get("/api/plans/1%00"))

    def test_clean_bodies_reach_the_route_unchanged(self):
        name = "Plan ü 😀 \u0001 \\u0000 \"quoted\""                # a control character and the text \u0000 are fine
        r = self.c.post("/api/plans", json={"plan": {**GOOD, "name": name}})
        self.assertEqual(r.status_code, 201, r.text)
        self.assertEqual(self.c.get(f"/api/plans/{r.json()['id']}").json()["name"], name)

    def test_bodies_that_are_not_json_are_left_to_the_route(self):
        bad = self.c.post("/api/plans", content=b'{"plan": ', headers={"content-type": "application/json"})
        self.assertEqual(bad.status_code, 422)
        raw = self.c.post("/api/plans", content=b'{"plan": {"name": "a\x00b"}}',     # a raw NUL is not valid JSON
                          headers={"content-type": "application/json"})
        self.assertEqual(raw.status_code, 422)
        self.assertEqual(self.rows("SELECT COUNT(*) FROM plans WHERE name LIKE 'a%b'"), [(0,)])

    def test_the_demo_shop_is_not_checked(self):
        r = self.c.post("/demo-shop/api/cart", content=b'{"x": "\\u0000"}',
                        headers={"content-type": "application/json"})
        self.assertNotEqual(r.text, '{"detail":"' + accounts.NUL_REFUSED.replace("\\", "\\\\") + '"}')


class StartupTests(unittest.TestCase):
    def main(self, *args, **patches):
        """python -m testbuddy_web <args> with create_app or open_database replaced: (exit code, stderr text)."""
        err = io.StringIO()
        data = tempfile.TemporaryDirectory()                      # never the real web/data
        self.addCleanup(data.cleanup)
        with mock.patch("sys.argv", ["testbuddy_web", "--no-open", "--data-dir", data.name, *args]), \
                mock.patch("testbuddy.envfile.load_env"), mock.patch("uvicorn.run") as run, \
                mock.patch("webbrowser.open") as browser, mock.patch("getpass.getpass") as asked, \
                mock.patch("builtins.print", wraps=print), redirect_stderr(err):
            with mock.patch(*patches["target"]):
                try:
                    cli.main()
                    code = 0
                except SystemExit as done:
                    code = done.code
        self.ran, self.browser, self.asked = run.called, browser.called, asked.called
        return code, err.getvalue()

    def test_database_problems_stop_the_server_with_one_line(self):
        for error, shown in ((DatabaseUnavailable(OUTAGE), cli.UNREACHABLE),       # names the server: not shown
                             (DatabaseProblem("TB_DATABASE_URL is set, but this version can only use SQLite."),
                              "TB_DATABASE_URL is set, but this version can only use SQLite.")):
            with self.subTest(type(error).__name__):
                code, err = self.main(target=("testbuddy_web.app.create_app", mock.Mock(side_effect=error)))
                self.assertEqual(code, 2)
                self.assertEqual(err, f"Test Buddy cannot start: {shown}\n")   # one line, no traceback
                self.assertFalse(self.ran or self.browser)
                for secret in ("db.example", "5432", "/tb", "connection refused", "PostgreSQL", "s3cret"):
                    self.assertNotIn(secret, err)

    def test_the_commands_stop_with_one_line_before_asking_for_a_password(self):
        for command in ("--create-admin", "--reset-password"):
            with self.subTest(command):
                code, err = self.main(command, "ada", target=("testbuddy_web.db.open_database",
                                                              mock.Mock(side_effect=DatabaseUnavailable(OUTAGE))))
                self.assertEqual((code, err), (2, f"The command stopped: {cli.UNREACHABLE}\n"))
                self.assertFalse(self.asked)

    def test_other_errors_keep_their_traceback(self):
        with self.assertRaises(ZeroDivisionError):
            self.main(target=("testbuddy_web.app.create_app", mock.Mock(side_effect=ZeroDivisionError)))

    def test_an_unreachable_postgresql_through_open_database_stops_with_the_fixed_line(self):
        """Since M2d-1 open_database() really builds the PostgreSQL backend (here replaced, failing as postgres.py
        does): the server and both commands stop with the fixed line, never the server's address."""
        data = tempfile.mkdtemp()
        env = {"TB_DATABASE_URL": "postgresql://ada:s3cret@db.example:5432/tb"}
        for args, prefix in (((), "Test Buddy cannot start"), (("--create-admin", "ada"), "The command stopped"),
                             (("--reset-password", "ada"), "The command stopped")):
            with self.subTest(args), mock.patch.dict("os.environ", env):
                code, err = self.main(*args, "--data-dir", data, target=(
                    "testbuddy_web.postgres.PostgresBackend", mock.Mock(side_effect=DatabaseUnavailable(OUTAGE))))
                self.assertEqual((code, err), (2, f"{prefix}: {cli.UNREACHABLE}\n"))
                self.assertFalse(self.ran or self.browser or self.asked)
        self.assertIsInstance(DatabaseProblem("x"), RuntimeError)            # still a RuntimeError, as before


if __name__ == "__main__":
    unittest.main()
