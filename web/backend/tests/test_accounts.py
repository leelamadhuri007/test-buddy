"""Stage 7: logins, roles, projects and the activity log. From web/backend:

    ..\\..\\.venv\\Scripts\\python -m unittest tests.test_accounts -v
"""
import sqlite3
import tempfile
from contextlib import contextmanager
import time
import unittest
from pathlib import Path
from unittest import mock

from fastapi.testclient import TestClient

from testbuddy.drivers.fake import FakeDriver
from testbuddy_web import __main__ as cli
from testbuddy_web import auth
from testbuddy_web.app import create_app
from testbuddy_web.db import Database

from test_api import ADMIN, GOOD, RISKY, SHOP, fake_doctor, logged_in

PW = {"tess": "tester words 4471", "vic": "viewer words 9902", "olga": "other words 3318"}


class AccountTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.app = create_app(self.tmp.name, driver_factory=lambda plan, s: FakeDriver(SHOP), doctor=fake_doctor)
        self.admin = logged_in(self.app)

    def tearDown(self):
        for t in self.app.state.manager.threads:
            t.join(10)
        self.tmp.cleanup()

    def add(self, name, role, projects=None):
        r = self.admin.post("/api/users", json={"username": name, "role": role, "password": PW[name],
                                                "projects": [1] if projects is None else projects})
        self.assertEqual(r.status_code, 201, r.text)
        return logged_in(self.app, name, PW[name])

    def wait(self, c, run_id, until=("PASSED", "FAILED", "BLOCKED", "ERROR")):
        for _ in range(400):
            r = c.get(f"/api/runs/{run_id}").json()
            if r["status"] in until:
                return r
            time.sleep(0.025)
        self.fail(f"run {run_id} stuck in {r['status']}")

    @contextmanager
    def db(self, path=None):
        """A connection to the app's own database, through its backend; with a path, a bare SQLite file (to build
        an old-format database before Test Buddy opens it)."""
        if path is None:
            with self.app.state.db._b.connect() as con:
                yield con
            return
        con = sqlite3.connect(path)
        try:
            with con:
                yield con
        finally:
            con.close()

    # ------------------------------------------------------------ no login, no access

    def test_everything_needs_login(self):
        anon = TestClient(self.app, headers={"X-TestBuddy": "1"})
        pid = self.admin.post("/api/plans", json={"plan": GOOD}).json()["id"]
        run_id = self.admin.post(f"/api/plans/{pid}/run").json()["run_id"]
        self.wait(self.admin, run_id)
        for method, url in [("GET", "/api/status"), ("GET", "/api/plans"), ("GET", f"/api/plans/{pid}"),
                            ("GET", "/api/runs"), ("GET", f"/api/runs/{run_id}"),
                            ("GET", f"/api/runs/{run_id}/files/report.html"), ("GET", "/api/settings"),
                            ("GET", "/api/users"), ("GET", "/api/audit"), ("POST", f"/api/plans/{pid}/run"),
                            ("DELETE", f"/api/plans/{pid}"), ("PUT", "/api/settings")]:
            self.assertEqual(anon.request(method, url, json={}).status_code, 401, url)
        self.assertEqual(self.admin.get(f"/api/plans/{pid}").status_code, 200)       # nothing was deleted
        self.assertEqual(anon.get("/demo-shop/").status_code, 200)                     # the demo website stays open
        self.assertEqual(anon.get("/").status_code in (200, 404), True)                # the page itself (login screen)

    def test_changes_need_the_page_header(self):
        bare = TestClient(self.app)
        bare.cookies = self.admin.cookies                                              # logged in, but no header
        r = bare.post("/api/plans", json={"plan": GOOD})
        self.assertEqual(r.status_code, 403)
        self.assertIn("Test Buddy page", r.json()["detail"])
        self.assertEqual(bare.post("/api/auth/login", json={"username": "admin", "password": ADMIN["password"]})
                         .status_code, 403)
        self.assertEqual(bare.get("/api/plans").status_code, 200)                      # reading is fine

    def test_cookie_is_httponly_and_strict(self):
        c = TestClient(self.app, headers={"X-TestBuddy": "1"})
        r = c.post("/api/auth/login", json={"username": "admin", "password": ADMIN["password"]})
        cookie = r.headers["set-cookie"].lower()
        for part in ("httponly", "samesite=strict", "path=/"):
            self.assertIn(part, cookie)

    # ------------------------------------------------------------ first account

    def test_setup_only_once(self):
        r = self.admin.post("/api/auth/setup", json={"username": "eve", "password": "another words 5512"})
        self.assertEqual(r.status_code, 409)
        self.assertEqual([u["username"] for u in self.admin.get("/api/users").json()], ["admin"])

    def test_setup_rules(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        app = create_app(tmp.name, doctor=fake_doctor)
        c = TestClient(app, headers={"X-TestBuddy": "1"})
        self.assertTrue(c.get("/api/auth/state").json()["setup_needed"])
        for body, why in [({"username": "ada", "password": "short"}, "10 characters"),
                          ({"username": "ada", "password": "password123"}, "guessable"),
                          ({"username": "ada", "password": "ada-is-great-99"}, "guessable"),
                          ({"username": "a b", "password": "fine words 77311"}, "Username")]:
            r = c.post("/api/auth/setup", json=body)
            self.assertEqual(r.status_code, 422, body)
            self.assertIn(why, r.text)
        remote = TestClient(app, headers={"X-TestBuddy": "1"}, client=("10.1.2.3", 5000))
        self.assertEqual(remote.post("/api/auth/setup", json={"username": "ada", "password": "fine words 77311"})
                         .status_code, 403)
        r = c.post("/api/auth/setup", json={"username": "Ada", "password": "fine words 77311"})
        self.assertEqual(r.status_code, 200)
        self.assertEqual(r.json()["user"]["username"], "ada")
        self.assertEqual(r.json()["user"]["role"], "admin")

    # ------------------------------------------------------------ passwords and sessions

    def test_passwords_and_tokens_are_not_stored(self):
        with self.db() as con:
            stored = con.execute("SELECT password_hash FROM users").fetchone()[0]
            tokens = [r[0] for r in con.execute("SELECT token_hash FROM sessions")]
        self.assertTrue(stored.startswith("scrypt$"))
        self.assertNotIn(ADMIN["password"], stored)
        cookie = self.admin.cookies.get(auth.COOKIE)
        self.assertNotIn(cookie, tokens)
        self.assertIn(auth.token_hash(cookie), tokens)

    def test_wrong_password_and_lockout(self):
        c = TestClient(self.app, headers={"X-TestBuddy": "1"})
        unknown = c.post("/api/auth/login", json={"username": "nobody", "password": "whatever words"})
        wrong = c.post("/api/auth/login", json={"username": "admin", "password": "whatever words"})
        self.assertEqual((unknown.status_code, wrong.status_code), (401, 401))
        self.assertEqual(unknown.json(), wrong.json())                     # does not reveal who has an account
        for _ in range(auth.MAX_FAILURES - 1):
            c.post("/api/auth/login", json={"username": "admin", "password": "whatever words"})
        r = c.post("/api/auth/login", json={"username": "admin", "password": ADMIN["password"]})
        self.assertEqual(r.status_code, 429)                                # locked even with the right password
        self.assertIn("Try again", r.json()["detail"])
        with self.db() as con:                                              # the lock runs out
            con.execute("UPDATE users SET locked_until=? WHERE username='admin'", (time.time() - 1,))
        self.assertEqual(c.post("/api/auth/login", json={"username": "admin", "password": ADMIN["password"]})
                         .status_code, 200)
        actions = [a["action"] for a in self.admin.get("/api/audit").json()]
        self.assertIn("login.failed", actions)
        self.assertIn("login.locked", actions)

    def test_logout_ends_the_session(self):
        old = self.admin.cookies.get(auth.COOKIE)
        self.assertEqual(self.admin.post("/api/auth/logout").status_code, 200)
        thief = TestClient(self.app, cookies={auth.COOKIE: old})
        self.assertEqual(thief.get("/api/plans").status_code, 401)

    def test_idle_session_expires(self):
        with self.db() as con:
            con.execute("UPDATE sessions SET last_seen=?", (time.time() - auth.SESSION_IDLE - 5,))
        self.assertEqual(self.admin.get("/api/plans").status_code, 401)
        with self.db() as con:
            self.assertEqual(con.execute("SELECT COUNT(*) FROM sessions").fetchone()[0], 0)

    def test_change_own_password_logs_out_other_sessions(self):
        other = logged_in(self.app)
        r = self.admin.post("/api/auth/password", json={"current": "wrong one 123456", "new": "fresh words 6620"})
        self.assertEqual(r.status_code, 422)
        r = self.admin.post("/api/auth/password", json={"current": ADMIN["password"], "new": "fresh words 6620"})
        self.assertEqual(r.status_code, 200)
        self.assertEqual(self.admin.get("/api/plans").status_code, 200)     # this session stays
        self.assertEqual(other.get("/api/plans").status_code, 401)          # the other one ends
        self.assertEqual(logged_in(self.app, "admin", "fresh words 6620").get("/api/plans").status_code, 200)

    def test_reset_password_command(self):
        for _ in range(auth.MAX_FAILURES):
            TestClient(self.app, headers={"X-TestBuddy": "1"}).post(
                "/api/auth/login", json={"username": "admin", "password": "whatever words"})
        with mock.patch("getpass.getpass", side_effect=["rescue words 8812", "rescue words 8812"]), \
                mock.patch("builtins.print"):
            self.assertEqual(cli.reset_password("admin", self.tmp.name), 0)
        with mock.patch("getpass.getpass", side_effect=["rescue words 8812", "different 99999"]), \
                mock.patch("builtins.print"):
            self.assertEqual(cli.reset_password("admin", self.tmp.name), 1)
        with mock.patch("builtins.print"):
            self.assertEqual(cli.reset_password("nobody", self.tmp.name), 1)
        with (mock.patch("testbuddy_web.app.DEFAULT_DATA", Path(self.tmp.name)), mock.patch("builtins.print"),
              mock.patch("getpass.getpass", side_effect=["rescue words 8812"] * 2)):
            self.assertEqual(cli.reset_password("admin", None), 0)      # no folder given: the app's own data folder
        self.assertEqual(self.admin.get("/api/plans").status_code, 401)     # old sessions ended
        c = logged_in(self.app, "admin", "rescue words 8812")               # and the lock is gone
        self.assertIn("user.reset_password", [a["action"] for a in c.get("/api/audit").json()])

    def test_create_admin_command(self):
        """The first admin from the server's command line (how a container is set up): the setup page's rules,
        only while there are no accounts, and the setup page still refuses visitors from elsewhere."""
        data = tempfile.TemporaryDirectory()
        self.addCleanup(data.cleanup)
        good = "fresh words 5521"
        with mock.patch("builtins.print"):
            for name, words, why in [("a b", [], "bad name"), ("ada", [good, "other words 1234"], "different"),
                                     ("ada", ["short"] * 2, "too short"), ("ada", ["password123"] * 2, "guessable")]:
                with self.subTest(why), mock.patch("getpass.getpass", side_effect=words):
                    self.assertEqual(cli.create_admin(name, data.name), 1)
            self.assertEqual(Database(Path(data.name) / "testbuddy.db").count_users(), 0)
            with mock.patch("getpass.getpass", side_effect=[good, good]):
                self.assertEqual(cli.create_admin("Ada", data.name), 0)
            with mock.patch("getpass.getpass") as asked:                    # set up now: refused, nothing asked
                self.assertEqual(cli.create_admin("bob", data.name), 1)
            asked.assert_not_called()
        app = create_app(data.name, driver_factory=lambda plan, s: FakeDriver(SHOP), doctor=fake_doctor)
        ada = logged_in(app, "ada", good)
        me = ada.get("/api/auth/state").json()["user"]
        self.assertEqual((me["username"], me["role"]), ("ada", "admin"))
        self.assertEqual([p["id"] for p in ada.get("/api/projects").json()], [1])
        self.assertIn("setup", [a["action"] for a in ada.get("/api/audit").json()])
        self.assertNotIn(good, (Path(data.name) / "testbuddy.db").read_bytes().decode("latin-1"))
        fresh = tempfile.TemporaryDirectory()                                 # a new server, seen through Docker
        self.addCleanup(fresh.cleanup)
        docker = TestClient(create_app(fresh.name, driver_factory=lambda plan, s: FakeDriver(SHOP), doctor=fake_doctor),
                            headers={"X-TestBuddy": "1"}, client=("172.17.0.1", 5000))
        self.assertEqual(docker.post("/api/auth/setup", json={"username": "eve", "password": good}).status_code, 403)

    def test_listen_address(self):
        """127.0.0.1 unless --host says otherwise (only a container listens on 0.0.0.0)."""
        data = tempfile.TemporaryDirectory()
        self.addCleanup(data.cleanup)
        for args, host in [([], "127.0.0.1"), (["--host", "0.0.0.0"], "0.0.0.0")]:
            with self.subTest(args), \
                    mock.patch("sys.argv", ["testbuddy_web", "--no-open", "--data-dir", data.name, *args]), \
                    mock.patch("uvicorn.run") as run, mock.patch("testbuddy.envfile.load_env"), \
                    mock.patch("testbuddy_web.app.create_app"), mock.patch("builtins.print"):
                cli.main()
            self.assertEqual(run.call_args.kwargs["host"], host)

    # ------------------------------------------------------------ roles

    def test_viewer_can_only_look(self):
        pid = self.admin.post("/api/plans", json={"plan": GOOD}).json()["id"]
        vic = self.add("vic", "viewer")
        self.assertEqual(vic.get("/api/plans").status_code, 200)
        self.assertEqual(vic.get(f"/api/plans/{pid}").status_code, 200)
        for method, url, body in [("POST", "/api/plans", {"plan": GOOD}), ("POST", f"/api/plans/{pid}/run", {}),
                                  ("PUT", f"/api/plans/{pid}", {"plan": GOOD}), ("DELETE", f"/api/plans/{pid}", None),
                                  ("POST", "/api/ai/draft", {"request": "x"}), ("POST", "/api/recorder/start", {}),
                                  ("POST", "/api/runs/1/approval", {"approve": True}), ("PUT", "/api/settings", {})]:
            r = vic.request(method, url, json=body)
            self.assertEqual(r.status_code, 403, url)
            self.assertIn("viewer", r.json()["detail"])

    def test_tester_cannot_manage(self):
        tess = self.add("tess", "tester")
        pid = tess.post("/api/plans", json={"plan": GOOD}).json()["id"]
        run_id = tess.post(f"/api/plans/{pid}/run").json()["run_id"]
        self.assertEqual(self.wait(tess, run_id)["status"], "PASSED")
        self.assertEqual(tess.get("/api/settings").status_code, 200)
        for method, url, body in [("PUT", "/api/settings", {"timeout": 5}), ("GET", "/api/users", None),
                                  ("POST", "/api/users", {"username": "x"}), ("PUT", "/api/users/1", {"role": "viewer"}),
                                  ("GET", "/api/audit", None), ("POST", "/api/projects", {"name": "X"}),
                                  ("POST", "/api/integrations/slack/test", {})]:
            self.assertEqual(tess.request(method, url, json=body).status_code, 403, url)

    def test_who_approved_is_logged(self):
        tess = self.add("tess", "tester")
        pid = tess.post("/api/plans", json={"plan": RISKY}).json()["id"]
        run_id = tess.post(f"/api/plans/{pid}/run").json()["run_id"]
        self.wait(tess, run_id, until=("WAITING_APPROVAL",))
        self.assertEqual(tess.post(f"/api/runs/{run_id}/approval", json={"approve": False}).status_code, 200)
        self.wait(tess, run_id)
        log = self.admin.get("/api/audit").json()
        block = next(a for a in log if a["action"] == "run.block")
        self.assertEqual((block["username"], block["target"]), ("tess", f"run {run_id}"))
        self.assertIn("placeOrderBtn", block["detail"])
        start = next(a for a in log if a["action"] == "run.start")
        self.assertEqual(start["username"], "tess")
        self.assertEqual(tess.get(f"/api/runs/{run_id}").json()["started_by"], "tess")
        self.assertFalse(any(PW["tess"] in str(a) for a in log))           # no password in the log

    def test_admin_safety_rules(self):
        me = self.admin.get("/api/auth/state").json()["user"]["id"]
        self.assertEqual(self.admin.put(f"/api/users/{me}", json={"role": "viewer"}).status_code, 422)
        self.assertEqual(self.admin.put(f"/api/users/{me}", json={"active": False}).status_code, 422)
        tess = self.add("tess", "tester")
        uid = next(u["id"] for u in self.admin.get("/api/users").json() if u["username"] == "tess")
        self.assertEqual(self.admin.post("/api/users", json={"username": "tess", "role": "viewer",
                                                             "password": "any words 33456"}).status_code, 409)
        self.assertEqual(self.admin.put(f"/api/users/{uid}", json={"active": False}).status_code, 200)
        self.assertEqual(tess.get("/api/plans").status_code, 401)            # switched off: logged out at once
        r = TestClient(self.app, headers={"X-TestBuddy": "1"}).post(
            "/api/auth/login", json={"username": "tess", "password": PW["tess"]})
        self.assertEqual(r.status_code, 401)
        self.admin.put(f"/api/users/{uid}", json={"active": True, "role": "admin"})
        tess = logged_in(self.app, "tess", PW["tess"])
        self.assertEqual(tess.put(f"/api/users/{me}", json={"role": "tester"}).status_code, 200)   # two admins
        self.assertEqual(tess.put(f"/api/users/{uid}", json={"role": "tester"}).status_code, 422)  # not own role
        self.assertIn("user.update", [a["action"] for a in tess.get("/api/audit").json()])

    # ------------------------------------------------------------ projects

    def test_projects_keep_work_apart(self):
        b = self.admin.post("/api/projects", json={"name": "Shop app"}).json()["id"]
        tess = self.add("tess", "tester", [1])
        olga = self.add("olga", "tester", [b])
        pid = tess.post("/api/plans", json={"plan": GOOD}).json()["id"]
        run_id = tess.post(f"/api/plans/{pid}/run").json()["run_id"]
        self.wait(tess, run_id)
        self.assertEqual([p["id"] for p in olga.get("/api/projects").json()], [b])
        self.assertEqual(olga.get("/api/plans").json(), [])
        self.assertEqual(olga.get("/api/runs").json(), [])
        self.assertEqual(olga.get("/api/summary").json()["runs"], 0)
        for method, url, body in [("GET", f"/api/plans/{pid}", None), ("PUT", f"/api/plans/{pid}", {"plan": GOOD}),
                                  ("DELETE", f"/api/plans/{pid}", None), ("POST", f"/api/plans/{pid}/run", {}),
                                  ("GET", f"/api/runs/{run_id}", None), ("GET", f"/api/runs?plan_id={pid}", None),
                                  ("GET", f"/api/runs/{run_id}/files/report.html", None),
                                  ("GET", f"/api/runs/{run_id}/visual", None),
                                  ("PUT", f"/api/plans/{pid}/baseline", {"run_id": run_id})]:
            self.assertEqual(olga.request(method, url, json=body).status_code, 404, url)   # as if it did not exist
        olga.headers["X-Project"] = "1"                                     # asking for a project she is not in:
        refused = olga.get("/api/plans")                                    # refused, not swapped for her own
        self.assertEqual(refused.status_code, 403)
        self.assertNotIn(str(pid), refused.text)
        self.assertEqual(olga.post("/api/plans", json={"plan": GOOD}).status_code, 403)
        del olga.headers["X-Project"]                                       # no choice: her own project
        self.assertEqual(olga.get("/api/plans").json(), [])
        mine = olga.post("/api/plans", json={"plan": GOOD}).json()
        self.assertEqual(mine["project_id"], b)
        self.assertEqual([p["id"] for p in tess.get("/api/plans").json()], [pid])
        self.admin.headers["X-Project"] = str(b)                            # admins can open every project
        self.assertEqual([p["id"] for p in self.admin.get("/api/plans").json()], [mine["id"]])
        self.assertEqual(self.admin.get(f"/api/plans/{pid}").status_code, 200)

    def test_person_without_projects(self):
        vic = self.add("vic", "viewer", [])
        r = vic.get("/api/plans")
        self.assertEqual(r.status_code, 403)
        self.assertIn("not in any project", r.json()["detail"])
        self.assertEqual(vic.get("/api/auth/state").json()["projects"], [])

    def test_project_management(self):
        self.assertEqual(self.admin.post("/api/projects", json={"name": "default PROJECT"}).status_code, 409)
        b = self.admin.post("/api/projects", json={"name": "Shop"}).json()["id"]
        self.assertEqual(self.admin.put(f"/api/projects/{b}", json={"name": "Shop app"}).json()["name"], "Shop app")
        self.admin.post("/api/plans", json={"plan": GOOD})                  # goes to the Default project
        self.assertEqual(self.admin.delete("/api/projects/1").status_code, 409)       # not empty
        self.assertEqual(self.admin.delete(f"/api/projects/{b}").status_code, 204)
        self.assertEqual(self.admin.post("/api/users", json={"username": "vic", "role": "viewer",
                                                             "password": PW["vic"], "projects": [99]}).status_code, 422)

    def test_old_data_moves_to_default_project(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        path = Path(tmp.name) / "testbuddy.db"
        with self.db(path) as con:                                          # a database from before projects
            con.executescript("""CREATE TABLE plans (id INTEGER PRIMARY KEY AUTOINCREMENT, name TEXT NOT NULL,
                body TEXT NOT NULL, created TEXT NOT NULL, updated TEXT NOT NULL);
                INSERT INTO plans (name, body, created, updated) VALUES ('Old', '{"name":"Old","steps":[]}',
                '2026-01-01T00:00:00', '2026-01-01T00:00:00');""")
        db = Database(path)
        self.assertEqual(db.list_projects()[0]["name"], "Default project")
        self.assertEqual(db.get_plan(1)["project_id"], db.first_project_id())
        Database(path)                                                      # opening again changes nothing
        self.assertEqual(len(db.list_projects()), 1)

    def test_status_and_settings_are_audited(self):
        self.admin.put("/api/settings", json={"timeout": 7})
        pid = self.admin.post("/api/plans", json={"plan": GOOD}).json()["id"]
        self.admin.delete(f"/api/plans/{pid}")
        actions = [a["action"] for a in self.admin.get("/api/audit").json()]
        for a in ("setup", "settings.change", "plan.create", "plan.delete"):
            self.assertIn(a, actions)


class PasswordRuleTests(unittest.TestCase):
    def test_hash_and_verify(self):
        h = auth.hash_password("correct words 5521")
        self.assertTrue(auth.verify_password("correct words 5521", h))
        self.assertFalse(auth.verify_password("correct words 5522", h))
        self.assertFalse(auth.verify_password("x", "not-a-hash"))
        self.assertNotEqual(h, auth.hash_password("correct words 5521"))   # random salt

    def test_needed_role(self):
        self.assertEqual(auth.needed_role("GET", "/api/plans"), "viewer")
        self.assertEqual(auth.needed_role("POST", "/api/plans"), "tester")
        self.assertEqual(auth.needed_role("GET", "/api/projects"), "viewer")
        self.assertEqual(auth.needed_role("POST", "/api/projects"), "admin")
        self.assertEqual(auth.needed_role("GET", "/api/users"), "admin")
        self.assertEqual(auth.needed_role("PUT", "/api/settings"), "admin")


if __name__ == "__main__":
    unittest.main()
