r"""Stage 14 in the web app: iPhone plans (saved, run, recorded, exported) against the fake Appium XCUITest server on
this computer, and the iPhone website setting. No Mac and no real iPhone are involved. From web/backend:

    ..\..\.venv\Scripts\python -m unittest discover -s tests -p "test_stage14.py" -v
"""
import os
import tempfile
import time
import unittest

from testbuddy.drivers.fake_xcuitest import FakeXCUITestServer
from testbuddy_web.app import create_app

from test_api import fake_doctor, logged_in

SHOP = {"start": "login", "bundle_id": "com.example.shop", "pixels_per_point": 3, "screens": {
    "login": {"nav": "Log in", "elements": [
        {"type": "TextField", "name": "email", "placeholder": "Email"},
        {"type": "Button", "name": "login-btn", "label": "Log In", "goto": "products"}]},
    "products": {"nav": "Products", "back": "login", "elements": [
        {"type": "StaticText", "name": "title", "label": "Products"},
        {"type": "Button", "name": "add-1", "label": "Add To Cart", "sets": {"badge": "1"}},
        {"type": "StaticText", "name": "badge", "label": "0"}]}}}

PLAN = {"name": "iPhone cart", "platform": "ios", "app": {"bundle_id": "com.example.shop"},
        "steps": [{"action": "tap", "target": "id=login-btn"},
                  {"action": "tap", "target": "text=Add To Cart"},
                  {"action": "check", "target": "id=badge", "value": "1"}]}


class IPhoneWebTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.server = FakeXCUITestServer(dict(SHOP))                     # a copy: a test may change it
        self.url, self.phone = self.server.__enter__()
        self.app = create_app(self.tmp.name, doctor=fake_doctor)          # the real drivers
        self.c = logged_in(self.app)
        self.assertEqual(self.c.put("/api/settings", json={"appium_url": self.url}).status_code, 200)

    def tearDown(self):
        for t in self.app.state.manager.threads:
            t.join(30)
        self.c.post("/api/recorder/stop")
        self.server.__exit__(None, None, None)
        self.tmp.cleanup()

    def wait(self, run_id):
        for _ in range(1200):
            r = self.c.get(f"/api/runs/{run_id}").json()
            if r["status"] in ("PASSED", "FAILED", "BLOCKED", "ERROR"):
                return r
            time.sleep(0.05)
        self.fail("run stuck")

    def test_save_run_and_export_an_iphone_plan(self):
        r = self.c.post("/api/plans", json={"plan": PLAN})
        self.assertEqual(r.status_code, 201, r.text)
        pid = r.json()["id"]
        listed = next(p for p in self.c.get("/api/plans").json() if p["id"] == pid)
        self.assertEqual((listed["platform"], listed["app"]), ("ios", "com.example.shop"))
        run = self.wait(self.c.post(f"/api/plans/{pid}/run").json()["run_id"])
        self.assertEqual(run["status"], "PASSED", run.get("message"))
        self.assertEqual([f["id"] for f in self.c.get("/api/export-formats?platform=ios").json()],
                         ["appium-java-ios", "appium-python-ios", "cucumber-java-ios"])
        caps = next(b for m, p, b in self.phone.calls if p == "/session")["capabilities"]["alwaysMatch"]
        self.assertEqual((caps["platformName"], caps["appium:bundleId"]), ("iOS", "com.example.shop"))

    def test_bad_iphone_plan_is_refused(self):
        bad = dict(PLAN, app={"package": "com.example.shop"})
        r = self.c.post("/api/plans", json={"plan": bad})
        self.assertEqual(r.status_code, 422)
        self.assertIn("bundle_id", r.text)

    def test_recorder_on_an_iphone(self):
        s = self.c.post("/api/recorder/start", json={"platform": "ios", "package": "com.example.shop"})
        self.assertEqual(s.status_code, 200, s.text)
        s = s.json()
        self.assertEqual((s["platform"], s["width"], s["height"]), ("ios", 1170, 2532))
        boxes = {e["locator"]: e["box"] for e in s["elements"]}
        self.assertEqual(boxes["id=login-btn"], [60, 480, 1110, 612])          # points x 3 = screenshot pixels
        s = self.c.post("/api/recorder/action", json={"kind": "tap", "x": 300, "y": 500}).json()
        self.assertEqual(s["steps"][-1]["target"], "id=login-btn")
        s = self.c.post("/api/recorder/action", json={"kind": "back"}).json()
        self.assertEqual(s["steps"][-1]["action"], "back")
        r = self.c.post("/api/recorder/save", json={"name": "Recorded on iPhone"})
        self.assertEqual(r.status_code, 201, r.text)
        saved = self.c.get(f"/api/plans/{r.json()['id']}").json()["plan"]
        self.assertEqual((saved["platform"], saved["app"]), ("ios", {"bundle_id": "com.example.shop"}))

    def test_iphone_website_setting(self):
        self.assertEqual(self.c.put("/api/settings", json={"web_browser": "iphone"}).status_code, 200)
        self.assertEqual(self.c.get("/api/settings").json()["web_browser"], "iphone")
        self.assertEqual(self.c.put("/api/settings", json={"web_browser": "safari"}).status_code, 422)

    def test_ai_draft_for_an_iphone_app(self):
        with unittest.mock.patch.dict(os.environ, {"TB_AI_PROVIDER": "mock"}):
            r = self.c.post("/api/ai/draft", json={"request": "log in and check the products title",
                                                   "platform": "ios", "package": "com.example.shop"})
        self.assertEqual(r.status_code, 200, r.text)
        plan = r.json()["plan"]
        self.assertEqual((plan["platform"], plan["app"]), ("ios", {"bundle_id": "com.example.shop"}))

    def test_perfecto_cloud_settings_and_run(self):
        hub = self.url + "/nexperience/perfectomobile/wd/hub"
        self.phone.app["token"] = "web-fake-token"
        r = self.c.put("/api/settings", json={"cloud": "perfecto", "cloud_name": "my company/x"})
        self.assertEqual(r.status_code, 422)
        self.assertIn("not a Perfecto cloud name", r.text)
        self.assertEqual(self.c.put("/api/settings", json={"cloud": "nowhere"}).status_code, 422)
        r = self.c.put("/api/settings", json={"cloud": "perfecto", "cloud_name": "mycompany",
                                              "cloud_model": "iPhone.*", "app_path": "PRIVATE:shop.ipa"})
        self.assertEqual(r.status_code, 200, r.text)
        self.assertNotIn("token", " ".join(r.json()))                # the token is never a setting
        pid = self.c.post("/api/plans", json={"plan": PLAN}).json()["id"]
        with unittest.mock.patch.dict(os.environ, {"TB_PERFECTO_TOKEN": "", "PERFECTO_TOKEN": ""}):
            run = self.wait(self.c.post(f"/api/plans/{pid}/run").json()["run_id"])
            self.assertEqual(run["status"], "ERROR")
            self.assertIn("TB_PERFECTO_TOKEN", run["message"])
            cloud = next(c for c in self.c.get("/api/doctor").json()["checks"] if c["name"] == "Device cloud")
            self.assertFalse(cloud["ok"])
        with unittest.mock.patch.dict(os.environ, {"TB_PERFECTO_TOKEN": "web-fake-token", "TB_CLOUD_URL": hub}):
            run = self.wait(self.c.post(f"/api/plans/{pid}/run").json()["run_id"])
            self.assertEqual(run["status"], "PASSED", run.get("message"))
            cloud = next(c for c in self.c.get("/api/doctor").json()["checks"] if c["name"] == "Device cloud")
            self.assertTrue(cloud["ok"])
            self.assertNotIn("web-fake-token", cloud["detail"])
        self.assertEqual(run["device"]["cloud"], "Perfecto")
        caps = self.phone.session_caps
        self.assertEqual((caps["appium:app"], caps["perfecto:options"]["model"]), ("PRIVATE:shop.ipa", "iPhone.*"))
        self.assertNotIn("web-fake-token", str(self.c.get(f"/api/runs/{run['id']}").json()))


import unittest.mock  # noqa: E402  (used above)

if __name__ == "__main__":
    unittest.main()
