"""Regression tests for the QA findings: run startup, name validation and dashboard totals."""
import tempfile
import unittest
from unittest import mock

from fastapi.testclient import TestClient

from testbuddy.drivers.fake import FakeDriver
from testbuddy_web.app import create_app
from testbuddy_web.db import DatabaseUnavailable, now

from test_api import GOOD, SHOP, fake_doctor, logged_in


class BugRegressions(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.app = create_app(self.tmp.name, driver_factory=lambda p, s: FakeDriver(SHOP), doctor=fake_doctor)
        self.db = self.app.state.db
        self.manager = self.app.state.manager
        self.addCleanup(lambda: [t.join(10) for t in self.manager.threads])
        self.c = logged_in(self.app)

    def create_plan(self, body):
        r = self.c.post("/api/plans", json={"plan": body})
        self.assertEqual(r.status_code, 201, r.text)
        return r.json()["id"]

    def run_plan(self, pid):
        r = self.c.post(f"/api/plans/{pid}/run")
        self.assertEqual(r.status_code, 202, r.text)
        for t in self.manager.threads:
            t.join(10)
            self.assertFalse(t.is_alive())
        return self.db.get_run(r.json()["run_id"])

    def test_data_run_has_no_separate_metadata_write_to_fail(self):
        pid = self.create_plan(dict(GOOD, data=[{"label": "sample"}]))
        real = self.db.update_run

        def outage(run_id, **fields):
            if "test_data" in fields:
                raise DatabaseUnavailable("simulated metadata save outage")
            return real(run_id, **fields)

        with mock.patch.object(self.db, "update_run", side_effect=outage):
            r = self.run_plan(pid)
        self.assertEqual(r["status"], "PASSED")
        self.assertEqual(r["test_data"]["values"], {"label": "sample"})
        self.assertFalse(self.manager.busy())
        self.assertEqual(self.run_plan(pid)["status"], "PASSED")

    def test_failed_atomic_insert_leaves_no_queued_run_or_device_lock(self):
        pid = self.create_plan(dict(GOOD, data=[{"label": "sample"}]))
        with mock.patch.object(self.db, "create_run", side_effect=DatabaseUnavailable("simulated outage")):
            r = self.c.post(f"/api/plans/{pid}/run")
        self.assertEqual(r.status_code, 503, r.text)
        self.assertFalse(self.manager.busy())
        self.assertEqual(self.db.list_runs(), [])
        self.assertEqual(self.run_plan(pid)["status"], "PASSED")

    def test_thread_start_failure_marks_run_error_and_releases_device(self):
        pid = self.create_plan(GOOD)
        # Patch only the RunManager worker constructor, not the TestClient's own threads.
        with mock.patch("testbuddy_web.runs.threading.Thread") as worker:
            worker.return_value.start.side_effect = RuntimeError("cannot create worker")
            with self.assertRaisesRegex(RuntimeError, "cannot create worker"):
                self.manager.start(GOOD, pid)
        self.assertFalse(self.manager.busy())
        self.assertEqual(self.manager.threads, [])
        r, = self.db.list_runs()
        self.assertEqual(r["status"], "ERROR")
        self.assertIsNotNone(r["finished"])
        self.assertEqual(self.run_plan(pid)["status"], "PASSED")

    def test_non_string_names_are_rejected_consistently(self):
        pid = self.create_plan(GOOD)
        c = TestClient(self.app, headers={"X-TestBuddy": "1"}, cookies=self.c.cookies,
                       raise_server_exceptions=False)
        for name in ({"text": "bad"}, ["bad"], 42, True, False, None, "", "  "):
            with self.subTest(name=name):
                body = {"plan": dict(GOOD, name=name)}
                for response in (c.post("/api/plans/validate", json=body), c.post("/api/plans", json=body),
                                 c.put(f"/api/plans/{pid}", json=body)):
                    self.assertEqual(response.status_code, 422, response.text)
                    self.assertTrue(any("name" in error for error in response.json()["detail"]["errors"]))
        self.assertEqual(len(self.db.list_plans()), 1)
        self.assertEqual(self.db.get_plan(pid)["name"], GOOD["name"])
        self.assertEqual(c.post("/api/plans/validate", json={"plan": GOOD}).status_code, 200)

    def test_dashboard_full_project_totals_and_last_twenty_finished_runs(self):
        pid = self.db.first_project_id()
        other = self.db.create_project("Other project")
        # 501 completed rows: 481 passed, then ten passed, five failed, three blocked, two errors.
        completed = ["PASSED"] * 491 + ["FAILED"] * 5 + ["BLOCKED"] * 3 + ["ERROR"] * 2
        # Active runs can push all completed runs outside the old 500-row window.
        rows = [(pid, status) for status in completed + ["QUEUED"] * 501] + [(other, "FAILED")]
        with self.db._b.connect() as c:
            c.executemany("INSERT INTO runs (project_id, plan_name, status, created) VALUES (?,?,?,?)",
                          [(project, "seeded", status, now()) for project, status in rows])
        s = self.c.get("/api/summary").json()
        self.assertEqual(s["runs"], 501)
        self.assertEqual(s["by_status"], {"PASSED": 491, "FAILED": 5, "BLOCKED": 3, "ERROR": 2})
        self.assertEqual((s["pass_rate"], s["recent_count"]), (50, 20))
        self.assertEqual(len(s["recent"]), 8)
        self.assertEqual(s["last_run"]["status"], "QUEUED")
        self.assertTrue(all(r["status"] == "QUEUED" for r in s["recent"]))
        other_summary = self.c.get("/api/summary", headers={"X-Project": str(other)}).json()
        self.assertEqual((other_summary["runs"], other_summary["pass_rate"]), (1, 0))
