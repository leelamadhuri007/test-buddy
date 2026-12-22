"""Phase 1 security, the web app's side. From web/backend:

    ..\\..\\.venv\\Scripts\\python -m unittest discover -s tests -p test_security.py -v

Everything runs in-process against local test servers; nothing is sent to a real outside system.
"""
import http.server
import json
import logging
import os
import tempfile
import threading
import unittest
from pathlib import Path
from unittest import mock

from fastapi.routing import APIRoute
from fastapi.testclient import TestClient

from testbuddy.drivers.api import ApiDriver
from testbuddy.drivers.fake import FakeDriver
from testbuddy_web import app as app_module, auth
from testbuddy_web.app import create_app

from test_api import ADMIN, GOOD, SHOP, fake_doctor, logged_in

PW = {"vera": "viewer words 4410", "theo": "tester words 8823", "anna": "second admin 5521",
      "tina": "other tester 6634"}


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.app = create_app(self.tmp.name, driver_factory=lambda plan, s: FakeDriver(SHOP), doctor=fake_doctor)
        self.admin = logged_in(self.app)

    def tearDown(self):
        self.app.state.api_recorder.stop()
        for t in self.app.state.manager.threads:
            t.join(10)
        self.tmp.cleanup()

    def add(self, name, role, projects=(1,)):
        r = self.admin.post("/api/users", json={"username": name, "role": role, "password": PW[name],
                                                "projects": list(projects)})
        self.assertEqual(r.status_code, 201, r.text)
        return logged_in(self.app, name, PW[name])

    def anon(self):
        return TestClient(self.app, headers={"X-TestBuddy": "1"})


def api_routes(app):
    return {(m, r.path) for r in app.routes if isinstance(r, APIRoute) and r.path.startswith("/api/")
            for m in r.methods}


def example_path(template):
    return template.replace("{file_path:path}", "report.html").replace("{run_id}", "1").replace(
        "{plan_id}", "1").replace("{user_id}", "1").replace("{project_id}", "1")


class RouteRoleTests(Base):
    def test_every_route_has_an_explicit_role_and_nothing_else_is_listed(self):
        routes = api_routes(self.app)
        self.assertEqual(sorted(routes - set(auth.ROUTE_ROLES)), [], "routes without a role in auth.ROUTE_ROLES")
        self.assertEqual(sorted(set(auth.ROUTE_ROLES) - routes), [], "roles for routes that do not exist")
        self.assertTrue(set(auth.ROUTE_ROLES.values()) <= {auth.PUBLIC, auth.VIEWER, auth.TESTER, auth.ADMIN})

    def test_a_route_without_a_role_is_closed_even_to_admins(self):
        @self.app.get("/api/brand-new-thing")
        def brand_new():
            return {"secret": "should not be reachable"}
        self.app.router.routes.insert(0, self.app.router.routes.pop())          # before the page's catch-all
        r = self.admin.get("/api/brand-new-thing")
        self.assertEqual(r.status_code, 403)
        self.assertNotIn("secret", r.text)

    def test_unknown_addresses_and_methods(self):
        self.assertEqual(self.anon().get("/api/no-such-thing").status_code, 401)  # nothing revealed before login
        self.assertEqual(self.admin.get("/api/no-such-thing").status_code, 404)
        self.assertEqual(self.admin.delete("/api/status").status_code, 405)
        self.assertEqual(self.anon().delete("/api/status").status_code, 401)

    def test_every_route_refuses_lower_roles_before_doing_anything(self):
        viewer, tester = self.add("vera", "viewer"), self.add("theo", "tester")
        pid = self.admin.post("/api/plans", json={"plan": GOOD}).json()["id"]
        checked = 0
        for (method, template), role in sorted(auth.ROUTE_ROLES.items()):
            url = example_path(template)
            for client, rank in ((viewer, 0), (tester, 1)):
                if rank < auth.RANK.get(role, -1):
                    r = client.request(method, url, json={})
                    self.assertEqual(r.status_code, 403, f"{method} {template} as rank {rank}")
                    checked += 1
            if role != auth.PUBLIC:
                self.assertEqual(self.anon().request(method, url, json={}).status_code, 401, f"{method} {template}")
        self.assertGreater(checked, 50)
        self.assertEqual(self.admin.get(f"/api/plans/{pid}").status_code, 200)   # nothing was changed or deleted
        self.assertEqual(len(self.admin.get("/api/users").json()), 3)

    def test_dynamic_parts_are_checked_by_template(self):
        viewer = self.add("vera", "viewer")
        pid = self.admin.post("/api/plans", json={"plan": GOOD}).json()["id"]
        self.assertEqual(viewer.get(f"/api/plans/{pid}").status_code, 200)
        self.assertEqual(viewer.delete(f"/api/plans/{pid}").status_code, 403)
        self.assertEqual(viewer.put("/api/users/1", json={"role": "viewer"}).status_code, 403)
        self.assertEqual(viewer.get("/api/runs/1/files/..%2F..%2Ftestbuddy.db").status_code in (403, 404), True)


class LoginTests(Base):
    def test_unknown_usernames_lock_exactly_like_accounts(self):
        c = self.anon()
        for _ in range(auth.MAX_FAILURES):
            c.post("/api/auth/login", json={"username": "ghost", "password": "wrong words 1"})
            c.post("/api/auth/login", json={"username": "admin", "password": "wrong words 1"})
        ghost = c.post("/api/auth/login", json={"username": "ghost", "password": "wrong words 1"})
        real = c.post("/api/auth/login", json={"username": "admin", "password": "wrong words 1"})
        self.assertEqual((ghost.status_code, real.status_code), (429, 429))
        self.assertEqual(ghost.json(), real.json())                       # the answers reveal nothing

    def test_many_usernames_from_one_place_are_slowed_down(self):
        c = self.anon()
        limit = self.app.state.login_limiter.per_client
        for i in range(limit):
            r = c.post("/api/auth/login", json={"username": f"user{i}", "password": "wrong words 1"},
                       headers={"X-Forwarded-For": f"203.0.113.{i}"})            # never trusted
            self.assertEqual(r.status_code, 401)
        r = c.post("/api/auth/login", json={"username": "admin", "password": ADMIN["password"]},
                   headers={"X-Forwarded-For": "198.51.100.7"})
        self.assertEqual(r.status_code, 429)

    def test_a_new_login_ends_the_old_token(self):
        old = self.admin.cookies.get(auth.COOKIE)
        r = self.admin.post("/api/auth/login", json={"username": "admin", "password": ADMIN["password"]})
        self.assertEqual(r.status_code, 200)
        new = self.admin.cookies.get(auth.COOKIE)
        self.assertNotEqual(old, new)
        stale = self.anon()
        stale.cookies.set(auth.COOKIE, old)
        self.assertEqual(stale.get("/api/status").status_code, 401)
        self.assertEqual(self.admin.get("/api/status").status_code, 200)

    def test_changing_the_password_rotates_the_session_and_ends_the_others(self):
        other = logged_in(self.app)                                       # the same person on another computer
        old = self.admin.cookies.get(auth.COOKIE)
        r = self.admin.post("/api/auth/password", json={"current": ADMIN["password"], "new": "fresh words 90210"})
        self.assertEqual(r.status_code, 200, r.text)
        self.assertNotEqual(self.admin.cookies.get(auth.COOKIE), old)
        self.assertEqual(self.admin.get("/api/status").status_code, 200)  # this browser carries on
        stale = self.anon()
        stale.cookies.set(auth.COOKIE, old)
        self.assertEqual(stale.get("/api/status").status_code, 401)
        self.assertEqual(other.get("/api/status").status_code, 401)

    def test_switched_off_people_are_out_at_once(self):
        theo = self.add("theo", "tester")
        uid = [u for u in self.admin.get("/api/users").json() if u["username"] == "theo"][0]["id"]
        self.assertEqual(self.admin.put(f"/api/users/{uid}", json={"active": False}).status_code, 200)
        self.assertEqual(theo.get("/api/status").status_code, 401)
        again = self.anon().post("/api/auth/login", json={"username": "theo", "password": PW["theo"]})
        self.assertEqual(again.status_code, 401)

    def test_only_admins_manage_people(self):
        theo = self.add("theo", "tester")
        self.assertEqual(theo.post("/api/users", json={"username": "anna", "role": "admin",
                                                       "password": PW["anna"]}).status_code, 403)
        self.assertEqual(theo.put("/api/users/2", json={"role": "admin"}).status_code, 403)
        self.assertEqual(theo.get("/api/audit").status_code, 403)


class NetworkPolicyTests(Base):
    """Addresses typed into the web app follow the network destination policy (engine/testbuddy/netpolicy.py)."""

    def setUp(self):
        super().setUp()
        self.c = self.admin

    def test_api_recorder_refuses_metadata_and_internal_addresses_when_hosted(self):
        with mock.patch.dict(os.environ, {"TB_DEPLOYMENT": "hosted", "TB_ALLOWED_HOSTS": ""}):
            for url in ("http://169.254.169.254/latest/", "http://127.0.0.1:8000/api/", "http://10.0.0.5/"):
                r = self.c.post("/api/api-recorder/start", json={"url": url})
                self.assertEqual(r.status_code, 422, url)
                self.assertIn("not allowed", r.json()["detail"]["errors"][0])
                self.assertFalse(self.c.get("/api/api-recorder").json()["active"])

    def test_api_recorder_refuses_metadata_even_locally(self):
        with mock.patch.dict(os.environ, {"TB_DEPLOYMENT": "local"}):
            r = self.c.post("/api/api-recorder/start", json={"url": "http://169.254.169.254/latest/"})
        self.assertEqual(r.status_code, 422)
        self.assertIn("metadata", r.json()["detail"]["errors"][0])



class ProjectIsolationTests(Base):
    """Plans, runs, files, reports, AI help and analytics of a project are invisible to people outside it."""

    def setUp(self):
        super().setUp()
        self.p2 = self.admin.post("/api/projects", json={"name": "Secret project"}).json()["id"]
        self.own = self.add("theo", "tester", projects=(1,))
        other = dict(self.admin.headers)
        other["X-Project"] = str(self.p2)
        r = self.admin.post("/api/plans", json={"plan": GOOD}, headers={"X-Project": str(self.p2)})
        self.assertEqual(r.status_code, 201, r.text)
        self.plan2 = r.json()["id"]
        run = self.admin.post(f"/api/plans/{self.plan2}/run").json()["run_id"]
        for t in self.app.state.manager.threads:
            t.join(10)
        self.run2 = run

    def test_choosing_a_project_you_are_not_in_is_refused(self):
        for pid in (str(self.p2), "9999", "abc"):
            r = self.own.get("/api/plans", headers={"X-Project": pid})
            self.assertEqual(r.status_code, 403, pid)
            self.assertEqual(r.json()["detail"], "You cannot use this project. Choose one of your projects.")
        self.assertEqual(self.own.get("/api/plans", headers={"X-Project": "1"}).status_code, 200)
        self.assertEqual(self.own.get("/api/plans").status_code, 200)       # no header: their first project
        self.assertEqual(self.own.get("/api/analytics", headers={"X-Project": str(self.p2)}).status_code, 403)
        self.assertEqual(self.own.get("/api/summary", headers={"X-Project": str(self.p2)}).status_code, 403)

    def test_another_projects_things_answer_not_found(self):
        self.assertNotIn(self.plan2, [p["id"] for p in self.own.get("/api/plans").json()])
        self.assertNotIn(self.run2, [r["id"] for r in self.own.get("/api/runs").json()])
        for method, url in [("GET", f"/api/plans/{self.plan2}"), ("PUT", f"/api/plans/{self.plan2}"),
                            ("DELETE", f"/api/plans/{self.plan2}"), ("POST", f"/api/plans/{self.plan2}/run"),
                            ("GET", f"/api/plans/{self.plan2}/export?to=appium-java"), ("PUT", f"/api/plans/{self.plan2}/baseline"),
                            ("GET", f"/api/runs/{self.run2}"), ("GET", f"/api/runs/{self.run2}/files/report.html"),
                            ("GET", f"/api/runs/{self.run2}/files/results.json"),
                            ("GET", f"/api/runs/{self.run2}/bug-report"), ("GET", f"/api/runs/{self.run2}/visual"),
                            ("GET", f"/api/runs/{self.run2}/ai"), ("POST", f"/api/runs/{self.run2}/ai/explain"),
                            ("POST", f"/api/runs/{self.run2}/approval"), ("POST", f"/api/runs/{self.run2}/jira")]:
            r = self.own.request(method, url, json={"plan": GOOD, "approve": True, "run_id": self.run2})
            self.assertEqual(r.status_code, 404, f"{method} {url}: {r.status_code} {r.text[:100]}")
        r = self.own.post("/api/plans/run-many", json={"plan_ids": [self.plan2]})
        self.assertIn(r.status_code, (403, 404, 422))
        self.assertEqual(self.admin.get(f"/api/plans/{self.plan2}").status_code, 200)   # still there


class _Api(http.server.BaseHTTPRequestHandler):
    extra = {}                                       # path -> plain-text answer

    def do_GET(self):
        text = self.extra.get(self.path.split("?")[0])
        self.send_response(200)
        self.send_header("Content-Type", "text/plain" if text else "application/json")
        self.end_headers()
        self.wfile.write(text.encode() if text else b'{"ok": true}')

    def log_message(self, *a):
        pass


class LiveToolOwnershipTests(Base):
    """The recorder and the API recorder exist once per server: only whoever opened one sees and uses it."""

    def setUp(self):
        super().setUp()
        self.theo, self.tina = self.add("theo", "tester"), self.add("tina", "tester")
        self.httpd = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _Api)
        threading.Thread(target=self.httpd.serve_forever, daemon=True).start()
        self.api = f"http://127.0.0.1:{self.httpd.server_address[1]}/api/"

    def tearDown(self):
        self.app.state.recorder.stop() if hasattr(self.app.state, "recorder") else None
        self.httpd.shutdown()
        self.httpd.server_close()
        super().tearDown()

    def test_someone_elses_api_recording_is_hidden_and_closed(self):
        s = self.theo.post("/api/api-recorder/start", json={"url": self.api,
                                                             "headers": {"X-Trace": "theo-only"}})
        self.assertEqual(s.status_code, 200, s.text)
        self.theo.post("/api/api-recorder/send", json={"method": "GET", "path": "/orders"})
        seen = self.tina.get("/api/api-recorder").json()
        self.assertFalse(seen["active"])
        self.assertEqual(seen["in_use_by"], "theo")
        self.assertNotIn("theo-only", str(seen))
        self.assertNotIn(self.api, str(seen))
        self.assertIsNone(seen["answer"])
        for method, url, body in [("POST", "/api/api-recorder/start", {"url": self.api}),
                                  ("POST", "/api/api-recorder/send", {"method": "GET", "path": "/x"}),
                                  ("POST", "/api/api-recorder/check", {"kind": "status"}),
                                  ("PUT", "/api/api-recorder/steps", {"steps": []}),
                                  ("POST", "/api/api-recorder/undo", {}),
                                  ("POST", "/api/api-recorder/save", {"name": "stolen"}),
                                  ("POST", "/api/api-recorder/stop", {})]:
            r = self.tina.request(method, url, json=body)
            self.assertEqual(r.status_code, 409, f"{method} {url}")
            self.assertIn("theo is using this", r.text)
        mine = self.theo.get("/api/api-recorder").json()
        self.assertTrue(mine["active"])
        self.assertEqual(len(mine["steps"]), 1)                          # untouched by tina
        self.assertEqual(self.admin.post("/api/api-recorder/stop").status_code, 200)   # an admin can free it
        self.assertEqual(self.tina.post("/api/api-recorder/start", json={"url": self.api}).status_code, 200)

    def test_someone_elses_device_recording_is_hidden_and_closed(self):
        s = self.theo.post("/api/recorder/start", json={"package": "com.example.shop"})
        self.assertEqual(s.status_code, 200, s.text)
        self.assertEqual(self.theo.get("/api/recorder/screen.png").status_code, 200)
        seen = self.tina.get("/api/recorder").json()
        self.assertFalse(seen["active"])
        self.assertEqual((seen["steps"], seen["elements"], seen["package"]), ([], [], ""))
        self.assertEqual(self.tina.get("/api/recorder/screen.png").status_code, 404)
        for method, url, body in [("POST", "/api/recorder/action", {"kind": "back"}),
                                  ("PUT", "/api/recorder/steps", {"steps": []}),
                                  ("POST", "/api/recorder/undo", {}),
                                  ("POST", "/api/recorder/save", {"name": "stolen"}),
                                  ("POST", "/api/recorder/stop", {})]:
            self.assertEqual(self.tina.request(method, url, json=body).status_code, 409, f"{method} {url}")
        self.assertTrue(self.theo.get("/api/recorder").json()["active"])
        self.assertEqual(self.theo.post("/api/recorder/stop").status_code, 200)


    def test_answers_shown_while_recording_hide_secrets(self):
        _Api.extra = {"/api/plain": "token=dummy-secret-7Hq2&user=bob"}
        try:
            self.theo.post("/api/api-recorder/start", json={"url": self.api})
            refused = self.theo.post("/api/api-recorder/send",
                                     json={"method": "GET", "path": "/plain?api_key=dummy-secret-7Hq2"})
            self.assertEqual(refused.status_code, 422, refused.text)
            self.assertIn("{{env:NAME}}", refused.text)
            s = self.theo.post("/api/api-recorder/send", json={"method": "GET", "path": "/plain?page=1"}).json()
        finally:
            _Api.extra = {}
        self.assertNotIn("dummy-secret-7Hq2", str(s["answer"]))
        self.assertIn("user=bob", s["answer"]["text"])
        self.theo.post("/api/api-recorder/stop")


class PlanVariableTests(LiveToolOwnershipTests):
    """env:NAME in the web app: only names in TB_PLAN_VARIABLES, never the server's own secrets."""
    test_someone_elses_api_recording_is_hidden_and_closed = None         # only the servers of that class are used
    test_someone_elses_device_recording_is_hidden_and_closed = None
    test_answers_shown_while_recording_hide_secrets = None
    SECRET = "dummy-secret-7Hq2"

    def setUp(self):
        super().setUp()
        self.received = received = []
        real = _Api.do_GET

        def do_GET(handler):
            received.append(handler.path)
            real(handler)
        p = mock.patch.object(_Api, "do_GET", do_GET)
        p.start()
        self.addCleanup(p.stop)

    def env(self, listed, **values):
        return mock.patch.dict(os.environ, {"TB_PLAN_VARIABLES": listed, **values})

    def run_plan(self, plan):
        pid = self.theo.post("/api/plans", json={"plan": plan}).json()["id"]
        run = self.theo.post(f"/api/plans/{pid}/run").json()["run_id"]
        for t in self.app.state.manager.threads:
            t.join(20)
        return self.theo.get(f"/api/runs/{run}")

    def everything_saved(self) -> str:
        return "\n".join(p.read_bytes().decode("utf-8", "replace") for p in Path(self.tmp.name).rglob("*") if p.is_file())

    def test_a_run_with_a_refused_variable_opens_and_sends_nothing(self):
        api = {"name": "x", "platform": "api", "app": {"url": self.api},
               "steps": [{"action": "request", "target": "GET /x", "headers": {"X-A": "{{env:TB_JIRA_TOKEN}}"}}]}
        app = dict(GOOD, steps=[{"action": "type", "target": "id=pinET", "value": "env:TB_JIRA_TOKEN"}])
        drivers = []
        self.app.state.manager.driver_factory = lambda plan, s: drivers.append(
            ApiDriver(plan.url) if plan.platform == "api" else FakeDriver(SHOP)) or drivers[-1]
        with self.env("TB_JIRA_TOKEN", TB_JIRA_TOKEN=self.SECRET):
            for plan in (api, app):
                r = self.run_plan(plan)
                self.assertEqual(r.json()["status"], "FAILED", r.text)
                self.assertIn("may not be read by test plans", r.json()["steps"][0]["message"])
                bug = self.theo.get(f"/api/runs/{r.json()['id']}/bug-report")
                self.assertNotIn(self.SECRET, r.text + bug.text)
        self.assertEqual(len(drivers), 2)
        self.assertFalse(drivers[1].started)
        self.assertEqual(self.received, [])
        self.assertNotIn(self.SECRET, self.everything_saved())

    def test_an_allowed_password_is_hidden_in_live_progress_and_results(self):
        shop = {"start": "form", "screens": {"form": {"elements": [{"id": "nameET", "text": "", "editable": True}]}}}
        self.app.state.manager.driver_factory = lambda plan, s: FakeDriver(shop)
        live = []
        real = self.app.state.manager.db.update_run
        with self.env("TB_WEB_PASSWORD", TB_WEB_PASSWORD=self.SECRET), mock.patch.object(
                self.app.state.manager.db, "update_run", lambda *a, **kw: live.append(str((a, kw))) or real(*a, **kw)):
            r = self.run_plan(dict(GOOD, steps=[
                {"action": "type", "target": "id=nameET", "value": "env:TB_WEB_PASSWORD"},
                {"action": "check", "target": "id=nameET", "value": "other"}]))
        self.assertEqual([s["status"] for s in r.json()["steps"]], ["PASSED", "FAILED"])
        self.assertTrue(any("nameET" in x for x in live))
        self.assertNotIn(self.SECRET, r.text + "".join(live) + self.everything_saved())

    def test_the_api_recorder(self):
        a = "/api/api-recorder"
        self.theo.post(a + "/start", json={"url": self.api})
        with self.env("TB_JIRA_TOKEN,MY_VALUE", TB_JIRA_TOKEN=self.SECRET, MY_VALUE="mine-4410"):
            for body in ({"path": "/x?token={{env:TB_JIRA_TOKEN}}"}, {"path": "/x?token={{env:NOT_LISTED}}"},
                         {"path": "/x", "headers": {"X-A": "{{env:tb_jira_token}}"}},
                         {"path": "http://{{env:TB_JIRA_TOKEN}}.invalid/"}):
                r = self.theo.post(a + "/send", json={"method": "GET", **body})
                self.assertEqual(r.status_code, 422, r.text)
                self.assertIn("may not be read by test plans", r.text)
                self.assertNotIn(self.SECRET, r.text)
            self.assertEqual(self.received, [])
            with mock.patch.dict(_Api.extra, {"/api/echo": '{"said": "mine-4410"}'}):
                r = self.theo.post(a + "/send", json={"method": "GET", "path": "/echo?a={{env:MY_VALUE}}"})
            self.assertEqual(self.received, ["/api/echo?a=mine-4410"])
            r2 = self.theo.post(a + "/check", json={"kind": "field", "path": "said"})
            self.assertEqual(r2.status_code, 422)                          # not written into the plan
            self.assertNotIn("mine-4410", r.text + r2.text)

    def test_the_screen_recorder(self):
        d = FakeDriver({"start": "form", "screens": {"form": {"elements": [
            {"id": "nameET", "text": "", "editable": True}]}}})
        self.app.state.recorder.driver_factory = lambda plan, s: d
        s = self.theo.post("/api/recorder/start", json={"package": "com.example.shop"}).json()
        x1, y1, x2, y2 = s["elements"][0]["box"]
        spot = {"x": (x1 + x2) / 2, "y": (y1 + y2) / 2}
        with self.env("TB_JIRA_TOKEN,TB_WEB_PASSWORD", TB_JIRA_TOKEN=self.SECRET, TB_WEB_PASSWORD="pw-4410"):
            for name in ("TB_JIRA_TOKEN", "tb_jira_token", "NOT_LISTED"):
                r = self.theo.post("/api/recorder/action", json={"kind": "type", "value": f"env:{name}", **spot})
                self.assertEqual(r.status_code, 422, r.text)
                self.assertIn("may not be read by test plans", r.text)
            self.assertEqual(d.typed, {})
            r = self.theo.post("/api/recorder/action", json={"kind": "type", "value": "env:TB_WEB_PASSWORD", **spot})
            self.assertEqual(d.typed, {"nameET": "pw-4410"})
            check = self.theo.post("/api/recorder/action", json={"kind": "check_text", **spot})
        self.assertEqual(check.status_code, 422)                           # not written into the plan
        self.assertNotIn("pw-4410", r.text + check.text + self.theo.get("/api/recorder").text)
        self.theo.post("/api/recorder/stop")

    def test_nobody_can_change_the_list_in_the_app(self):
        with self.env(""):
            for body in ({"TB_PLAN_VARIABLES": "TB_JIRA_TOKEN"}, {"plan_variables": "TB_JIRA_TOKEN"}):
                self.admin.put("/api/settings", json=body)
                self.assertNotIn("JIRA_TOKEN", self.admin.get("/api/settings").text)
            plan = dict(GOOD, TB_PLAN_VARIABLES="TB_WEB_PASSWORD", env={"TB_PLAN_VARIABLES": "TB_WEB_PASSWORD"},
                        steps=[{"action": "type", "target": "id=nameET", "value": "env:TB_WEB_PASSWORD"}])
            self.assertEqual(self.run_plan(plan).json()["status"], "FAILED")
            self.assertEqual(os.environ["TB_PLAN_VARIABLES"], "")

    def test_an_imported_file(self):
        postman = {"info": {"name": "p", "schema": "https://schema.getpostman.com/json/collection/v2.1.0/collection.json"},
                   "item": [{"name": "a", "request": {"method": "GET", "url": self.api + "x",
                                                      "header": [{"key": "X-A", "value": "{{env:TB_JIRA_TOKEN}}"}]}}]}
        made = self.theo.post("/api/plans/import", json={"text": json.dumps(postman), "filename": "p.json"}).json()
        self.app.state.manager.driver_factory = lambda plan, s: ApiDriver(plan.url)
        with self.env("TB_JIRA_TOKEN", TB_JIRA_TOKEN=self.SECRET):
            run = self.theo.post(f"/api/plans/{made['plans'][0]['id']}/run").json()["run_id"]
            for t in self.app.state.manager.threads:
                t.join(20)
            r = self.theo.get(f"/api/runs/{run}")
        self.assertIn("may not be read by test plans", r.text)
        self.assertEqual(self.received, [])


class ExampleVariableTests(Base):
    """/api/examples tells testers and admins which variables a bundled example cannot read yet: names and a status,
    never a value, and never whether a variable plans may not read exists."""
    MARKER = "marker-pw-7f3Qz"

    def setUp(self):
        super().setUp()
        self.vera, self.theo = self.add("vera", "viewer"), self.add("theo", "tester")
        self.logged = []
        handler = logging.Handler(logging.DEBUG)
        handler.emit = lambda record: self.logged.append(record.getMessage())
        logging.getLogger().addHandler(handler)
        self.addCleanup(logging.getLogger().removeHandler, handler)

    def needs(self, client, **env):
        with mock.patch.dict(os.environ, env):
            r = client.get("/api/examples")
        self.assertEqual(r.status_code, 200)
        self.assertNotIn(self.MARKER, r.text)
        return {ex["file"]: ex.get("needs") for ex in r.json()}

    def test_the_status_of_the_demo_password_and_never_its_value(self):
        os.environ.pop("TB_WEB_PASSWORD", None)
        cases = [({"TB_PLAN_VARIABLES": ""}, "not allowed"),
                 ({"TB_PLAN_VARIABLES": "", "TB_WEB_PASSWORD": self.MARKER}, "not allowed"),
                 ({"TB_PLAN_VARIABLES": "TB_WEB_PASSWORD"}, "not set"),
                 ({"TB_PLAN_VARIABLES": "TB_WEB_PASSWORD", "TB_WEB_PASSWORD": self.MARKER}, "ok")]
        for env, status in cases:
            for client in (self.theo, self.admin):
                self.assertEqual(self.needs(client, **env)["web-demo-cart.json"],
                                 [{"name": "TB_WEB_PASSWORD", "status": status}], env)
        self.assertFalse([m for m in self.logged if self.MARKER in m])

    def test_viewers_get_no_needs_and_the_same_examples_otherwise(self):
        with mock.patch.dict(os.environ, {"TB_PLAN_VARIABLES": ""}):
            seen, tested = self.vera.get("/api/examples").json(), self.theo.get("/api/examples").json()
        self.assertTrue(seen)
        self.assertFalse([ex for ex in seen if "needs" in ex])
        self.assertEqual(seen, [{k: v for k, v in ex.items() if k != "needs"} for ex in tested])
        self.assertEqual({k for ex in seen for k in ex}, {"file", "name", "steps", "plan"})

    def test_only_the_variables_the_bundled_examples_read(self):
        needs = self.needs(self.theo, TB_PLAN_VARIABLES="")
        self.assertEqual({n["name"] for ns in needs.values() for n in ns}, {"TB_WEB_PASSWORD", "TB_DEMO_PASSWORD"})
        self.assertEqual(needs["web-demo-broken-mug.json"], [])
        self.assertEqual(needs["demo-cart.json"], [{"name": "TB_DEMO_PASSWORD", "status": "not allowed"}])

    def test_it_does_not_tell_whether_a_refused_variable_exists(self):
        with tempfile.TemporaryDirectory() as folder:
            Path(folder, "x.json").write_text(json.dumps({"name": "x", "platform": "web", "app": {"url": "https://x.test"},
                "steps": [{"action": "type", "target": "id=a", "value": "env:TB_JIRA_TOKEN"},
                          {"action": "type", "target": "id=b", "value": "env:MY_OWN_THING"}]}), encoding="utf-8")
            with mock.patch.object(app_module, "EXAMPLES", Path(folder)):
                os.environ.pop("TB_JIRA_TOKEN", None)
                os.environ.pop("MY_OWN_THING", None)
                answers = {json.dumps(self.needs(self.theo, **env)) for env in (
                    {"TB_PLAN_VARIABLES": "TB_JIRA_TOKEN"},
                    {"TB_PLAN_VARIABLES": "TB_JIRA_TOKEN", "TB_JIRA_TOKEN": self.MARKER, "MY_OWN_THING": self.MARKER})}
        self.assertEqual(answers, {json.dumps({"x.json": [{"name": "MY_OWN_THING", "status": "not allowed"},
                                                          {"name": "TB_JIRA_TOKEN", "status": "not allowed"}]})})

    def test_an_example_can_still_be_added(self):
        with mock.patch.dict(os.environ, {"TB_PLAN_VARIABLES": ""}):
            ex = next(e for e in self.theo.get("/api/examples").json() if e["file"] == "web-demo-cart.json")
            self.assertEqual(self.theo.post("/api/plans", json={"plan": ex["plan"]}).status_code, 201)


class AiUsageTests(Base):
    def test_server_wide_ai_totals_are_for_admins(self):
        theo = self.add("theo", "tester")
        self.assertIsNotNone(self.admin.get("/api/ai/status").json()["usage"])
        self.assertIsNone(theo.get("/api/ai/status").json()["usage"])


class CrossSiteTests(Base):
    """Requests that change something must come from the Test Buddy page itself."""

    def test_other_websites_are_refused(self):
        for headers in ({"Origin": "https://evil.example"}, {"Origin": "null"},
                        {"Sec-Fetch-Site": "cross-site"}, {"Sec-Fetch-Site": "same-site"},
                        {"Origin": "http://testserver.evil.example"}):
            r = self.admin.post("/api/plans", json={"plan": GOOD}, headers=headers)
            self.assertEqual(r.status_code, 403, headers)
            self.assertIn("Refused", r.text)
        self.assertEqual(self.admin.get("/api/plans").json(), [])          # nothing was created

    def test_login_from_another_site_is_refused(self):
        r = self.anon().post("/api/auth/login", json={"username": "admin", "password": ADMIN["password"]},
                             headers={"Origin": "https://evil.example", "Sec-Fetch-Site": "cross-site"})
        self.assertEqual(r.status_code, 403)

    def test_the_page_itself_and_plain_clients_still_work(self):
        same = {"Origin": "http://testserver", "Sec-Fetch-Site": "same-origin"}
        self.assertEqual(self.admin.post("/api/plans", json={"plan": GOOD}, headers=same).status_code, 201)
        self.assertEqual(self.admin.post("/api/plans", json={"plan": GOOD}).status_code, 201)   # no browser headers
        self.assertEqual(self.admin.get("/api/plans", headers={"Sec-Fetch-Site": "cross-site"}).status_code, 200)

    def test_forwarded_headers_do_not_make_another_site_trusted(self):
        r = self.admin.post("/api/plans", json={"plan": GOOD},
                            headers={"Origin": "https://evil.example", "X-Forwarded-Host": "evil.example",
                                     "X-Forwarded-Proto": "https", "Forwarded": "host=evil.example;proto=https"})
        self.assertEqual(r.status_code, 403)

    def test_trusted_origins_can_be_added(self):
        with mock.patch.dict(os.environ, {"TB_TRUSTED_ORIGINS": "https://testbuddy.qa.example"}):
            r = self.admin.post("/api/plans", json={"plan": GOOD}, headers={"Origin": "https://testbuddy.qa.example"})
        self.assertEqual(r.status_code, 201)

    def test_the_session_cookie(self):
        c = TestClient(self.app, headers={"X-TestBuddy": "1"})
        r = c.post("/api/auth/login", json={"username": "admin", "password": ADMIN["password"]})
        cookie = r.headers["set-cookie"].lower()
        for part in ("httponly", "samesite=strict", "path=/"):
            self.assertIn(part, cookie)
        self.assertNotIn("secure", cookie)                                 # plain http on this computer
        s = TestClient(self.app, base_url="https://testserver", headers={"X-TestBuddy": "1"})
        r = s.post("/api/auth/login", json={"username": "admin", "password": ADMIN["password"]})
        self.assertIn("secure", r.headers["set-cookie"].lower())


class HeaderTests(Base):
    def test_every_answer_has_the_protective_headers(self):
        for url in ("/api/status", "/api/plans", "/api/no-such-thing", "/demo-shop/", "/"):
            h = self.admin.get(url).headers
            self.assertEqual(h["x-content-type-options"], "nosniff", url)
            self.assertEqual(h["x-frame-options"], "DENY", url)
            self.assertEqual(h["referrer-policy"], "no-referrer", url)
            self.assertIn("frame-ancestors 'none'", h["content-security-policy"], url)
            self.assertNotIn("strict-transport-security", h, url)          # only over https
        h = self.anon().get("/api/status").headers                         # the guard's own 401 too
        self.assertEqual(h["x-content-type-options"], "nosniff")
        self.assertIn("no-store", self.admin.get("/api/plans").headers["cache-control"])

    def test_the_page_may_only_run_its_own_scripts(self):
        csp = self.admin.get("/api/status").headers["content-security-policy"]
        self.assertIn("script-src 'self';", csp)
        self.assertNotIn("unsafe-eval", csp)

    def test_run_files_are_sandboxed(self):
        pid = self.admin.post("/api/plans", json={"plan": GOOD}).json()["id"]
        run_id = self.admin.post(f"/api/plans/{pid}/run").json()["run_id"]
        for t in self.app.state.manager.threads:
            t.join(10)
        r = self.admin.get(f"/api/runs/{run_id}/files/report.html")
        self.assertEqual(r.status_code, 200)
        self.assertTrue(r.headers["content-security-policy"].startswith("sandbox"))
        self.assertIn("default-src 'none'", r.headers["content-security-policy"])

    def test_hsts_only_over_https(self):
        s = TestClient(self.app, base_url="https://testserver")
        self.assertIn("max-age", s.get("/api/auth/state").headers["strict-transport-security"])
        h = self.admin.get("/api/auth/state", headers={"X-Forwarded-Proto": "https"}).headers
        self.assertNotIn("strict-transport-security", h)



class PersistentLoginLimitTests(Base):
    """Login limits are kept in the database and counted before the password is checked (Phase 1.1)."""

    WRONG = {"password": "wrong guess 1234"}

    def burst(self, names):
        """Send wrong passwords for these names all at the same moment; the status codes."""
        import collections
        codes = collections.Counter()
        barrier = threading.Barrier(len(names))

        def one(name):
            c = self.anon()
            barrier.wait()
            codes[c.post("/api/auth/login", json={"username": name, **self.WRONG}).status_code] += 1
        threads = [threading.Thread(target=one, args=(n,)) for n in names]
        for th in threads:
            th.start()
        for th in threads:
            th.join()
        return codes

    def restart(self):
        """A new server process on the same data folder."""
        self.app.state.api_recorder.stop()
        self.app = create_app(self.tmp.name, driver_factory=lambda plan, s: FakeDriver(SHOP), doctor=fake_doctor)

    def test_attempts_at_the_same_moment_cannot_pass_the_account_lock(self):
        self.add("theo", "tester")
        codes = self.burst(["theo"] * 20)
        self.assertEqual(codes[401], auth.MAX_FAILURES, codes)           # only 5 passwords were checked
        self.assertEqual(codes[429], 20 - auth.MAX_FAILURES, codes)
        r = self.anon().post("/api/auth/login", json={"username": "theo", "password": PW["theo"]})
        self.assertEqual(r.status_code, 429)                              # locked, even with the right password

    def test_attempts_at_the_same_moment_cannot_pass_the_unknown_name_limit(self):
        codes = self.burst(["ghost"] * 20)
        self.assertEqual(codes[401], auth.MAX_FAILURES, codes)

    def test_attempts_at_the_same_moment_cannot_pass_the_client_limit(self):
        limit = self.app.state.login_limiter.per_client
        codes = self.burst([f"user{i}" for i in range(60)])
        self.assertEqual(codes[401], limit, codes)
        self.assertEqual(codes[429], 60 - limit, codes)

    def test_limits_survive_a_restart(self):
        self.add("theo", "tester")
        c = self.anon()
        for i in range(auth.MAX_FAILURES):
            c.post("/api/auth/login", json={"username": "theo", **self.WRONG})
            c.post("/api/auth/login", json={"username": "ghost", **self.WRONG})
        for i in range(self.app.state.login_limiter.per_client - 2 * auth.MAX_FAILURES):
            c.post("/api/auth/login", json={"username": f"user{i}", **self.WRONG})
        self.restart()
        c = self.anon()
        self.assertEqual(c.post("/api/auth/login", json={"username": "theo", "password": PW["theo"]}).status_code, 429)
        self.assertEqual(c.post("/api/auth/login", json={"username": "ghost", **self.WRONG}).status_code, 429)
        self.assertEqual(c.post("/api/auth/login", json={"username": "someone-new", **self.WRONG}).status_code, 429)

    def test_five_wrong_passwords_still_lock_an_account_and_a_right_one_resets(self):
        self.add("theo", "tester")
        c = self.anon()
        for _ in range(auth.MAX_FAILURES - 1):
            self.assertEqual(c.post("/api/auth/login", json={"username": "theo", **self.WRONG}).status_code, 401)
        self.assertEqual(c.post("/api/auth/login", json={"username": "theo", "password": PW["theo"]}).status_code, 200)
        for _ in range(auth.MAX_FAILURES - 1):                           # the count started over
            self.assertEqual(c.post("/api/auth/login", json={"username": "theo", **self.WRONG}).status_code, 401)
        self.assertEqual(c.post("/api/auth/login", json={"username": "theo", **self.WRONG}).status_code, 401)
        self.assertEqual(c.post("/api/auth/login", json={"username": "theo", "password": PW["theo"]}).status_code, 429)

    def test_limits_run_out_and_old_rows_are_cleaned_up(self):
        import time as real_time
        start = real_time.time()
        c = self.anon()
        with mock.patch("time.time", return_value=start):
            for _ in range(auth.MAX_FAILURES):
                c.post("/api/auth/login", json={"username": "ghost", **self.WRONG})
            self.assertEqual(c.post("/api/auth/login", json={"username": "ghost", **self.WRONG}).status_code, 429)
        self.assertGreater(self.app.state.db.login_attempt_rows(), 0)
        with mock.patch("time.time", return_value=start + auth.LOCK_SECONDS + 1):
            self.assertEqual(c.post("/api/auth/login", json={"username": "ghost", **self.WRONG}).status_code, 401)
        self.assertEqual(self.app.state.db.login_attempt_rows(), 2)       # only the new attempt (name + client)

    def test_nothing_readable_is_stored(self):
        self.anon().post("/api/auth/login", json={"username": "my secret words 77", **self.WRONG})
        with self.app.state.db._b.connect() as c:                       # the app's own database, through its backend
            rows = [tuple(r) for r in c.execute("SELECT kind, key FROM login_attempts")]
        self.assertTrue(rows)
        for kind, key in rows:
            self.assertRegex(key, r"^[0-9a-f]{64}$")
            self.assertNotIn("secret", key)
        self.assertNotIn("testclient", str(rows))


def link_dir(link, target):
    """A directory link: a symlink where allowed (Linux, macOS, Windows developer mode), else a Windows junction."""
    import subprocess
    try:
        os.symlink(target, link, target_is_directory=True)
    except OSError:
        r = subprocess.run(["cmd", "/c", "mklink", "/J", str(link), str(target)], capture_output=True, text=True)
        if r.returncode:
            raise AssertionError(f"could not make a directory link for the test: {r.stdout} {r.stderr}")


class AppFileTests(Base):
    """Only files in the app folders (<data>/apps/<project>/ and apps/shared/) are ever installed (Phase 1.1)."""

    APK = b"PK an android app"

    def setUp(self):
        super().setUp()
        self.made = []
        from pathlib import Path
        self.Path = Path
        self.app.state.api_recorder.stop()
        self.app = create_app(self.tmp.name, driver_factory=self.capture, doctor=fake_doctor)
        self.admin = logged_in(self.app)
        self.p2 = self.admin.post("/api/projects", json={"name": "Other"}).json()["id"]
        self.apps = Path(self.tmp.name) / "apps"
        self.outside = Path(self.tmp.name) / "elsewhere"
        self.outside.mkdir()

    def capture(self, plan, settings):
        self.made.append((plan.app_path, settings.get("app_path", "")))
        return FakeDriver(SHOP)

    def put(self, rel, data=APK):
        p = self.apps / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(data)
        return p

    def run_with(self, path, project=1, client=None):
        client = client or self.admin
        plan = dict(GOOD, app={**GOOD["app"], "path": path})
        pid = client.post("/api/plans", json={"plan": plan}, headers={"X-Project": str(project)}).json()["id"]
        rid = client.post(f"/api/plans/{pid}/run", headers={"X-Project": str(project)}).json()["run_id"]
        for t in self.app.state.manager.threads:
            t.join(10)
        return client.get(f"/api/runs/{rid}", headers={"X-Project": str(project)}).json()

    def test_apps_in_the_project_folder_are_used_by_name_or_full_path(self):
        apk = self.put("1/shop.apk")
        self.assertEqual(self.run_with("shop.apk")["status"], "PASSED")
        self.assertEqual(self.made[-1][0], str(apk.resolve()))
        self.assertEqual(self.run_with(str(apk))["status"], "PASSED")
        shared = self.put("shared/common.apk")
        self.assertEqual(self.run_with("common.apk")["status"], "PASSED")
        self.assertEqual(self.made[-1][0], str(shared.resolve()))

    def test_iphone_apps(self):
        ipa = self.put("1/Shop.ipa")
        sim = self.apps / "1" / "Shop.app"
        sim.mkdir(parents=True)
        (sim / "Info.plist").write_text("<plist/>", encoding="utf-8")
        from testbuddy_web.appfiles import checked
        self.assertEqual(checked("Shop.ipa", self.apps, 1), str(ipa.resolve()))
        self.assertEqual(checked("Shop.app", self.apps, 1), str(sim.resolve()))

    def refused(self, path, project=1):
        r = self.run_with(path, project)
        self.assertEqual(r["status"], "ERROR", path)
        self.assertIn("not", r["message"])
        self.assertEqual(len(self.made), 0, f"a driver was made for {path}")
        return r["message"]

    def test_paths_outside_the_app_folders_are_refused(self):
        (self.outside / "x.apk").write_bytes(self.APK)
        self.put("1/fine.apk")
        for path in ("../testbuddy.db", "..\testbuddy.db", "../elsewhere/x.apk", str(self.outside / "x.apk"),
                     os.path.join(self.tmp.name, "testbuddy.db"), "C:/Windows/win.ini", "/etc/passwd",
                     "shared/../../elsewhere/x.apk"):
            self.refused(path)

    def test_missing_and_forbidden_files_answer_the_same(self):
        (self.outside / "real.apk").write_bytes(self.APK)
        exists = self.refused(str(self.outside / "real.apk"))
        missing = self.refused(str(self.outside / "nothing.apk"))
        self.assertEqual(exists.replace("real.apk", "X"), missing.replace("nothing.apk", "X"))

    def test_links_cannot_lead_out_of_the_folder(self):
        (self.outside / "x.apk").write_bytes(self.APK)
        (self.apps / "1").mkdir(parents=True)
        link_dir(self.apps / "1" / "door", self.outside)
        self.refused("door/x.apk")
        sim = self.apps / "1" / "Leaky.app"
        sim.mkdir()
        link_dir(sim / "Frameworks", self.outside)                   # an .app folder with a link outside
        from testbuddy_web.appfiles import AppFileError, checked
        with self.assertRaises(AppFileError):
            checked("Leaky.app", self.apps, 1)

    def test_another_projects_apps_are_refused(self):
        theirs = self.put(f"{self.p2}/theirs.apk")
        self.refused("theirs.apk")
        self.refused(str(theirs))
        self.refused(f"../{self.p2}/theirs.apk")
        self.assertEqual(self.run_with("theirs.apk", project=self.p2)["status"], "PASSED")   # their own project

    def test_only_app_files_are_installed(self):
        self.put("1/notes.txt", b"hello")
        self.put("1/fake.apk", b"not a zip")
        self.put("1/empty.apk", b"")
        for name in ("notes.txt", "fake.apk", "empty.apk"):
            self.refused(name)

    def test_the_recorder_and_settings_use_the_same_rules(self):
        (self.outside / "x.apk").write_bytes(self.APK)
        r = self.admin.post("/api/recorder/start", json={"package": "com.example.shop", "app_path": str(self.outside / "x.apk")})
        self.assertEqual(r.status_code, 422, r.text)
        self.assertEqual(self.made, [])
        self.put("1/rec.apk")
        r = self.admin.post("/api/recorder/start", json={"package": "com.example.shop", "app_path": "rec.apk"})
        self.assertEqual(r.status_code, 200, r.text)
        self.admin.post("/api/recorder/stop")
        self.assertEqual(self.admin.put("/api/settings", json={"app_path": str(self.outside / "x.apk")}).status_code, 422)
        self.assertEqual(self.admin.put("/api/settings", json={"app_path": "rec.apk"}).status_code, 422)  # project 1's
        self.put("shared/all.apk")
        self.assertEqual(self.admin.put("/api/settings", json={"app_path": "all.apk"}).status_code, 200)

    def test_device_cloud_apps_are_passed_on(self):
        from testbuddy_web.appfiles import checked
        self.assertEqual(checked("PRIVATE:shop.apk", self.apps, 1, cloud=True), "PRIVATE:shop.apk")

class RealServer:
    """Test Buddy served by the real web server (uvicorn) on 127.0.0.1, as python -m testbuddy_web starts it, so
    forwarded headers are handled exactly as in use (the in-process TestClient skips that layer)."""

    def __init__(self, app, env):
        import time
        import uvicorn
        from testbuddy_web.__main__ import server_options
        self.server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=0, log_level="error",
                                                    **server_options(env)))
        self.thread = threading.Thread(target=self.server.run, daemon=True)
        self.thread.start()
        for _ in range(200):
            if self.server.started:
                break
            time.sleep(0.05)
        self.url = f"http://127.0.0.1:{self.server.servers[0].sockets[0].getsockname()[1]}"

    def get(self, path, headers=None):
        import urllib.request
        with urllib.request.urlopen(urllib.request.Request(self.url + path, headers=headers or {})) as r:
            return r.status, {k.lower(): v for k, v in r.headers.items()}

    def login(self, name, headers=None):
        import json as _json
        import urllib.error
        import urllib.request
        req = urllib.request.Request(self.url + "/api/auth/login", method="POST",
                                     data=_json.dumps({"username": name, "password": "wrong guess 1234"}).encode(),
                                     headers={"Content-Type": "application/json", "X-TestBuddy": "1", **(headers or {})})
        try:
            with urllib.request.urlopen(req) as r:
                return r.status
        except urllib.error.HTTPError as e:
            return e.code

    def close(self):
        self.server.should_exit = True
        self.thread.join(10)


class ProxyHeaderTests(Base):
    """X-Forwarded-Proto / X-Forwarded-For count only when they come from a proxy named in TB_TRUSTED_PROXIES."""

    def serve(self, env):
        s = RealServer(self.app, env)
        self.addCleanup(s.close)
        return s

    def test_server_options(self):
        from testbuddy_web.__main__ import server_options
        self.assertEqual(server_options({})["proxy_headers"], False)
        self.assertEqual(server_options({"FORWARDED_ALLOW_IPS": "*"})["proxy_headers"], False)
        self.assertEqual(server_options({"TB_TRUSTED_PROXIES": "10.0.0.5, 127.0.0.1"}),
                         {"proxy_headers": True, "forwarded_allow_ips": "10.0.0.5,127.0.0.1"})

    def test_untrusted_forwarded_headers_change_nothing(self):
        s = self.serve({})
        self.assertNotIn("strict-transport-security", s.get("/api/auth/state")[1])        # local http works
        self.assertNotIn("strict-transport-security", s.get("/api/auth/state", {"X-Forwarded-Proto": "https"})[1])
        codes = [s.login(f"probe{i}", {"X-Forwarded-For": f"203.0.113.{i}"}) for i in range(21)]
        self.assertEqual(codes[:20], [401] * 20)
        self.assertEqual(codes[20], 429)                     # a made-up address does not get a fresh budget

    def test_a_proxy_on_another_address_is_not_trusted(self):
        s = self.serve({"TB_TRUSTED_PROXIES": "10.9.9.9"})
        self.assertNotIn("strict-transport-security", s.get("/api/auth/state", {"X-Forwarded-Proto": "https"})[1])

    def test_a_trusted_proxy_gives_https_and_the_real_client(self):
        s = self.serve({"TB_TRUSTED_PROXIES": "127.0.0.1"})
        h = s.get("/api/auth/state", {"X-Forwarded-Proto": "https", "X-Forwarded-For": "198.51.100.7"})[1]
        self.assertIn("max-age", h["strict-transport-security"])
        self.assertNotIn("strict-transport-security", s.get("/api/auth/state")[1])        # plain http stays plain
        codes = [s.login(f"probe{i}", {"X-Forwarded-For": f"203.0.113.{i}"}) for i in range(21)]
        self.assertEqual(codes, [401] * 21)                  # different real clients, each with its own budget
        codes = [s.login(f"again{i}", {"X-Forwarded-For": "198.51.100.8"}) for i in range(21)]
        self.assertEqual(codes[20], 429)                     # one real client is still limited

if __name__ == "__main__":
    unittest.main()
