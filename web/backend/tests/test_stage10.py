"""Stage 10 in the web app: importing OpenAPI / Postman files, test data tables, one run per data row. From
web/backend:

    ..\\..\\.venv\\Scripts\\python -m unittest tests.test_stage10 -v
"""
import json
import tempfile
import unittest
from pathlib import Path

from testbuddy.drivers.fake import FakeDriver
from testbuddy_web.app import create_app

from test_api import fake_doctor, logged_in

EXAMPLES = Path(__file__).resolve().parents[3] / "engine" / "examples"
SCREEN = {"start": "home", "screens": {"home": {"elements": [{"id": "title", "text": "Hello"},
                                                             {"id": "name", "text": ""}]}}}
DATA_PLAN = {"name": "Greeting", "app": {"package": "com.example"},
             "data": [{"where": "title", "words": "Hello"}, {"where": "title", "words": "Goodbye"}],
             "steps": [{"action": "type", "target": "id=name", "value": "{{fake:name}}"},
                       {"action": "check", "target": "id={{where}}", "value": "{{words}}"}]}


class Stage10Tests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.app = create_app(self.tmp.name, driver_factory=lambda p, s: FakeDriver(SCREEN), doctor=fake_doctor)
        self.c = logged_in(self.app)

    def tearDown(self):
        self.wait()
        self.tmp.cleanup()

    def wait(self):
        for t in self.app.state.manager.threads:
            t.join(20)

    def test_import_openapi(self):
        text = (EXAMPLES / "import" / "buddy-shop.openapi.yaml").read_text(encoding="utf-8")
        r = self.c.post("/api/plans/import", json={"text": text, "filename": "shop.yaml",
                                                   "url": "https://staging.example.com/api"})
        self.assertEqual(r.status_code, 201, r.text)
        body = r.json()
        self.assertEqual(body["kind"], "openapi")
        self.assertEqual([(p["name"], p["rows"]) for p in body["plans"]],
                         [("Buddy Shop API: products", 1), ("Buddy Shop API: cart", 0)])
        self.assertTrue(any("API_TOKEN" in n for n in body["notes"]))
        plan = self.c.get(f"/api/plans/{body['plans'][0]['id']}").json()["plan"]
        self.assertEqual(plan["app"]["url"], "https://staging.example.com/api/")
        self.assertEqual(plan["data"], [{"productId": 2}])
        log = self.c.get("/api/audit").json()
        entries = log if isinstance(log, list) else log.get("entries", [])
        self.assertTrue(any(e.get("action") == "plan.import" and "openapi, 2 plans" in e.get("detail", "")
                            for e in entries))

    def test_import_postman_and_maestro_and_bad_files(self):
        text = (EXAMPLES / "import" / "buddy-shop.postman_collection.json").read_text(encoding="utf-8")
        body = self.c.post("/api/plans/import", json={"text": text, "filename": "x.json"}).json()
        self.assertEqual((body["kind"], len(body["plans"])), ("postman", 2))
        flow = self.c.post("/api/plans/import", json={"text": "appId: com.x\n---\n- tapOn: \"Go\"\n",
                                                      "filename": "go.yaml"}).json()
        self.assertEqual((flow["kind"], flow["plans"][0]["name"]), ("maestro", "go"))
        bad = self.c.post("/api/plans/import", json={"text": '{"hello": 1}'})
        self.assertEqual(bad.status_code, 422)
        self.assertIn("none of them", bad.json()["detail"]["errors"][0])
        self.assertEqual(self.c.post("/api/plans/import", json={"text": text, "url": "ftp://x"}).status_code, 422)

    def test_viewers_cannot_import(self):
        self.c.post("/api/users", json={"username": "vic", "role": "viewer", "password": "viewer words 9902",
                                        "projects": [1]})
        vic = logged_in(self.app, "vic", "viewer words 9902")
        self.assertEqual(vic.post("/api/plans/import", json={"text": "{}"}).status_code, 403)

    def test_load_a_data_file(self):
        r = self.c.post("/api/test-data/parse", json={"text": "user,qty\na@example.com,2\n", "filename": "d.csv"})
        self.assertEqual(r.json(), {"rows": [{"user": "a@example.com", "qty": 2}]})
        bad = self.c.post("/api/test-data/parse", json={"text": "user,password\na,hunter2\n", "filename": "d.csv"})
        self.assertEqual(bad.status_code, 422)
        self.assertIn("looks like a secret", bad.json()["detail"]["errors"][0])

    def test_plan_with_bad_data_is_not_saved(self):
        plan = {**DATA_PLAN, "data": [{"where": "title", "password": "hunter2"}]}
        r = self.c.post("/api/plans", json={"plan": plan})
        self.assertEqual(r.status_code, 422)
        errors = " ".join(r.json()["detail"]["errors"])
        self.assertIn("looks like a secret", errors)
        r = self.c.post("/api/plans", json={"plan": {**DATA_PLAN, "steps": [
            {"action": "check", "target": "id=title", "value": "{{missing}}"}]}})
        self.assertIn("{{missing}} has no value", " ".join(r.json()["detail"]["errors"]))
        r = self.c.post("/api/plans", json={"plan": {**DATA_PLAN, "data": "users.csv"}})
        self.assertIn("paste the rows into the plan", " ".join(r.json()["detail"]["errors"]))

    def test_one_run_per_row(self):
        pid = self.c.post("/api/plans", json={"plan": DATA_PLAN}).json()["id"]
        r = self.c.post(f"/api/plans/{pid}/run").json()
        self.assertEqual(len(r["run_ids"]), 2)
        self.assertEqual(r["run_id"], r["run_ids"][0])
        self.wait()
        runs = [self.c.get(f"/api/runs/{i}").json() for i in r["run_ids"]]
        self.assertEqual([(x["plan_name"], x["status"]) for x in runs],
                         [("Greeting [row 1: Hello]", "PASSED"), ("Greeting [row 2: Goodbye]", "FAILED")])
        self.assertEqual(runs[1]["test_data"]["values"], {"where": "title", "words": "Goodbye"})
        self.assertIn("fake:name", runs[0]["test_data"]["made_up"])
        typed = runs[0]["steps"][0]["value"]
        self.assertEqual(typed, runs[0]["test_data"]["made_up"]["fake:name"])
        # row 1 passes and row 2 fails every time: that is not flaky
        self.assertFalse(self.c.get(f"/api/plans/{pid}").json()["flaky"])
        many = self.c.post("/api/plans/run-many", json={"plan_ids": [pid]}).json()
        self.assertEqual(len(many["runs"]), 2)
        self.wait()
        self.assertFalse(next(p for p in self.c.get("/api/plans").json() if p["id"] == pid)["flaky"])

    def test_examples_with_a_data_file_get_their_rows(self):
        ex = {e["file"]: e for e in self.c.get("/api/examples").json()}
        rows = ex["data-api-prices.json"]["plan"]["data"]
        self.assertEqual(len(rows), 4)
        self.assertEqual(rows[3]["name"], "Broken Mug")
        r = self.c.post("/api/plans", json={"plan": ex["data-api-prices.json"]["plan"]})
        self.assertEqual(r.status_code, 201, r.text)

    def test_export_with_test_data(self):
        pid = self.c.post("/api/plans", json={"plan": DATA_PLAN}).json()["id"]
        code = self.c.get(f"/api/plans/{pid}/export?to=appium-python").text
        self.assertTrue(code.startswith("# Test data: this file uses row 1 of 2"))
        self.assertIn("Made-up values were chosen when this file was written", code)
        self.assertNotIn("{{where}}", code)
        json.dumps(code)


if __name__ == "__main__":
    unittest.main()
