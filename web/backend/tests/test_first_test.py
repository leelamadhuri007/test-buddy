"""The empty dashboard's "Run your first test" button: its example passes in a real browser without any password or
setting, and the button itself, clicked in the built page. The button's tests are skipped where web/frontend/dist is
missing or older than its source (npm run build): GitHub's Linux job does not build the page, its Windows job does.

Run:  cd web/backend && python -m unittest discover -s tests -p test_first_test.py"""
from __future__ import annotations

import os
import re
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT / "web" / "backend"))

from testbuddy.doctor import web_check  # noqa: E402
from testbuddy_web.app import EXAMPLES, create_app  # noqa: E402

FRONTEND = ROOT / "web" / "frontend"
FIRST_TEST = re.search(r"FIRST_TEST = '(.+?)'", (FRONTEND / "src" / "pages" / "Dashboard.jsx").read_text(
    encoding="utf-8"))[1]
BUTTON = "Run your first test"
PASSWORD = "fresh words 5521"


def page_is_built() -> bool:
    built = FRONTEND / "dist" / "index.html"
    return built.is_file() and built.stat().st_mtime >= max(
        f.stat().st_mtime for f in (FRONTEND / "src").rglob("*") if f.is_file())


@unittest.skipUnless(web_check()["ok"] is True, "Playwright with Chromium is not installed")
class FirstTestCase(unittest.TestCase):
    """A real server on a free port, with an empty data folder, one admin and no TB_ settings at all."""
    websites_ready = True

    def setUp(self):
        import uvicorn
        from playwright.sync_api import sync_playwright
        tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(tmp.cleanup)
        env = mock.patch.dict(os.environ)
        env.start()
        self.addCleanup(env.stop)
        for name in [n for n in os.environ if n.upper().startswith("TB_")]:
            del os.environ[name]
        app = create_app(tmp.name, doctor=lambda url: [
            {"name": "Python", "ok": True, "detail": "3.12"},
            {"name": "Website testing (browser)", "ok": self.websites_ready, "detail": "Chromium"}])
        server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=0, log_level="error"))
        thread = threading.Thread(target=server.run, daemon=True)
        thread.start()
        self.addCleanup(thread.join, 20)
        self.addCleanup(setattr, server, "should_exit", True)
        deadline = time.monotonic() + 30
        while not server.started:
            self.assertLess(time.monotonic(), deadline, "the server did not start")
            time.sleep(0.05)
        self.url = f"http://127.0.0.1:{server.servers[0].sockets[0].getsockname()[1]}"
        p = sync_playwright().start()
        self.addCleanup(p.stop)
        browser = p.chromium.launch()
        self.addCleanup(browser.close)
        self.context = browser.new_context(base_url=self.url)
        self.api("post", "/api/auth/setup", {"username": "ada", "display_name": "Ada", "password": PASSWORD})

    def api(self, method: str, path: str, body=None):
        r = getattr(self.context.request, method)(path, headers={"X-TestBuddy": "1"}, **({"data": body} if body else {}))
        self.assertTrue(r.ok, (path, r.status, r.text()))
        return r.json()

    def finished(self, run_id: int) -> dict:
        deadline = time.monotonic() + 90
        while (run := self.api("get", f"/api/runs/{run_id}"))["status"] not in ("PASSED", "FAILED", "BLOCKED", "ERROR"):
            self.assertLess(time.monotonic(), deadline, run)
            time.sleep(0.3)
        return run

    def dashboard(self, context=None):
        page = (context or self.context).new_page()
        page.goto(self.url + "/", wait_until="networkidle")          # so that "no button" is not just "not yet"
        page.get_by_text("No runs yet.").or_(page.get_by_role("table")).first.wait_for()
        return page


class ExampleTests(FirstTestCase):
    def test_the_example_passes_without_any_password_or_setting(self):
        [example] = [e for e in self.api("get", "/api/examples") if e["name"] == FIRST_TEST]
        self.assertEqual(example["needs"], [])
        self.assertNotIn("env:", (EXAMPLES / example["file"]).read_text(encoding="utf-8"))
        plan = self.api("post", "/api/plans", {"plan": example["plan"]})
        run = self.finished(self.api("post", f"/api/plans/{plan['id']}/run")["run_id"])
        self.assertEqual((run["status"], [s["status"] for s in run["steps"]]), ("PASSED", ["PASSED"] * example["steps"]),
                         run["message"])


@unittest.skipUnless(page_is_built(), "the page is not built from this source (npm run build)")
class ButtonTests(FirstTestCase):
    def failing(self, page, path: str, message: str):
        page.route("**" + path, lambda route: route.fulfill(status=500, json={"detail": message})
                   if route.request.method == "POST" else route.continue_())              # reading still works

    def test_one_click_adds_and_runs_the_example_then_the_button_is_gone(self):
        page = self.dashboard()
        page.get_by_role("button", name=BUTTON).click()
        page.wait_for_url("**/runs/1")
        self.assertEqual(self.finished(1)["status"], "PASSED")
        page.get_by_text("All 7 steps passed.").first.wait_for()
        self.assertEqual([p["name"] for p in self.api("get", "/api/plans")], [FIRST_TEST])
        page = self.dashboard()
        self.assertEqual(page.get_by_role("button", name=BUTTON).count(), 0)
        page.get_by_role("link", name=FIRST_TEST).wait_for()          # its run is listed as usual

    def test_a_run_that_cannot_start_says_so_and_trying_again_adds_no_second_plan(self):
        page = self.dashboard()
        self.failing(page, "/api/plans/1/run", "The server is busy.")
        page.get_by_role("button", name=BUTTON).click()
        self.assertEqual(page.get_by_role("alert").inner_text(), "The server is busy.")
        page.get_by_text("but it did not start. Fix the problem above, then click the button again.").wait_for()
        page.unroute("**/api/plans/1/run")
        page.get_by_role("button", name=BUTTON).click()
        page.wait_for_url("**/runs/1")
        self.assertEqual(len(self.api("get", "/api/plans")), 1)
        self.assertEqual(self.finished(1)["status"], "PASSED")

    def test_the_retry_survives_a_refresh_after_the_plan_was_saved_but_not_run(self):
        page = self.dashboard()
        button = page.get_by_role("button", name=BUTTON)
        self.failing(page, "/api/plans/1/run", "The server is busy.")
        button.click()
        page.get_by_text("The server is busy.").wait_for()
        self.assertEqual((len(self.api("get", "/api/plans")), self.api("get", "/api/runs")), (1, []))
        page.get_by_role("link", name="Test plans", exact=True).first.click()        # leave the dashboard and return
        page.wait_for_url("**/plans")
        page.get_by_role("link", name="Dashboard", exact=True).click()
        button.wait_for(timeout=10_000)
        page.reload()
        button.wait_for(timeout=10_000)
        page.unroute("**/api/plans/1/run")
        button.click()
        page.wait_for_url("**/runs/1")
        self.assertEqual(self.finished(1)["status"], "PASSED")
        self.assertEqual(len(self.api("get", "/api/plans")), 1)
        self.assertEqual(self.dashboard().get_by_role("button", name=BUTTON).count(), 0)

    def test_other_problems_are_explained_and_add_nothing(self):
        page = self.dashboard()
        button = page.get_by_role("button", name=BUTTON)
        page.route("**/api/examples", lambda route: route.fulfill(json=[]))
        button.click()
        self.assertIn(f'the example "{FIRST_TEST}" is missing from engine/examples', page.get_by_role("alert").inner_text())
        page.unroute("**/api/examples")
        self.failing(page, "/api/plans", "The plan could not be saved.")
        button.click()
        page.get_by_text("The plan could not be saved.").wait_for()
        page.unroute("**/api/plans")
        page.route("**/api/examples", lambda route: route.abort())
        button.click()
        page.get_by_text("Cannot reach the Test Buddy server. Is it still running?").wait_for()
        self.assertEqual(page.get_by_text("but it did not start").count(), 0)
        self.assertTrue(button.is_enabled())
        self.assertEqual((self.api("get", "/api/plans"), self.api("get", "/api/runs")), ([], []))

    def test_only_an_empty_dashboard_of_someone_who_may_run_tests_has_it(self):
        self.api("post", "/api/users", {"username": "vic", "display_name": "Vic", "password": PASSWORD, "role": "viewer",
                                        "projects": [1]})
        viewer = self.context.browser.new_context(base_url=self.url)
        r = viewer.request.post("/api/auth/login", headers={"X-TestBuddy": "1"},
                                data={"username": "vic", "password": PASSWORD})
        self.assertTrue(r.ok, r.text())
        page = self.dashboard(viewer)
        page.get_by_text("Start by adding a test plan").wait_for()
        self.assertEqual(page.get_by_role("button", name=BUTTON).count(), 0)
        self.api("post", "/api/plans", {"plan": {"name": "mine", "platform": "api", "app": {"url": self.url + "/"},
                                                 "steps": [{"action": "request", "target": "GET /"}]}})
        page = self.dashboard()                                      # a plan of their own, not run yet
        self.assertEqual(page.get_by_role("button", name=BUTTON).count(), 0)


@unittest.skipUnless(page_is_built(), "the page is not built from this source (npm run build)")
class NotReadyTests(FirstTestCase):
    """Website testing is not set up on this computer: the way to fix it instead of a button that would fail."""
    websites_ready = False

    def test_it_links_to_what_is_missing(self):
        page = self.dashboard()
        page.get_by_text("First, website testing needs setting up on this computer").wait_for()
        self.assertEqual(page.get_by_role("button", name=BUTTON).count(), 0)
        page.get_by_role("link", name="see what is missing", exact=True).click()
        page.wait_for_url("**/devices")


if __name__ == "__main__":
    unittest.main()
