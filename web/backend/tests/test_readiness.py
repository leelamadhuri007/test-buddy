"""GET /api/doctor: the old fields stay as they were, and areas says what can be tested. Made-up check results.

    ..\\..\\.venv\\Scripts\\python -m unittest discover -s tests -p test_readiness.py -v
"""
import os
import tempfile
import unittest
from unittest import mock

from fastapi.testclient import TestClient

from test_api import logged_in
from testbuddy_web.app import create_app

ROWS = [{"name": "Python", "ok": True, "detail": "3.12.10"},
        {"name": "adb", "ok": False, "detail": "not found"},
        {"name": "Appium server", "ok": False, "detail": "not reachable"},
        {"name": "Java", "ok": False, "detail": "not found"},
        {"name": "iPhone apps", "ok": None, "detail": "optional"},
        {"name": "Device cloud", "ok": None, "detail": "off"},
        {"name": "Website testing (browser)", "ok": True, "detail": "Playwright with Chromium is ready"},
        {"name": "Website testing (Selenium)", "ok": None, "detail": "not installed"},
        {"name": "AI provider", "ok": None, "detail": "off"}]
TOKEN = "web-fake-token"


class ReadinessTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(self.tmp.cleanup)
        env = mock.patch.dict(os.environ, {"TB_CLOUD": "", "TB_PERFECTO_TOKEN": "", "PERFECTO_TOKEN": ""})
        env.start()
        self.addCleanup(env.stop)
        self.app = create_app(self.tmp.name, doctor=lambda url: [dict(row) for row in ROWS])
        self.c = logged_in(self.app)

    def doctor(self):
        r = self.c.get("/api/doctor")
        self.assertEqual(r.status_code, 200, r.text)
        return r.json()

    def status(self):
        return {a["name"]: a["status"] for a in self.doctor()["areas"]}

    def test_the_old_fields_are_the_same(self):
        d = self.doctor()
        self.assertEqual(set(d), {"ready", "checks", "areas"})
        self.assertIs(d["ready"], False)
        others = [c for c in d["checks"] if c["name"] != "Device cloud"]
        self.assertEqual(others, [c for c in ROWS if c["name"] != "Device cloud"])
        self.assertEqual((d["checks"][-1]["name"], d["checks"][-1]["ok"]), ("Device cloud", None))

    def test_websites_and_apis_are_ready_without_android(self):
        self.assertEqual(self.status(), {"Websites": "ready", "APIs": "ready", "Android apps": "setup",
                                         "iPhone apps": "setup"})
        for area in self.doctor()["areas"]:
            self.assertEqual(set(area), {"name", "status", "detail"})

    def test_the_settings_are_used(self):
        self.assertEqual(self.c.put("/api/settings", json={"web_browser": "firefox"}).status_code, 200)
        self.assertEqual(self.status()["Websites"], "setup")
        r = self.c.put("/api/settings", json={"web_browser": "chrome", "web_engine": "selenium"})
        self.assertEqual(r.status_code, 200, r.text)
        self.assertEqual(self.status()["Websites"], "setup")
        r = self.c.put("/api/settings", json={"selenium_grid": "http://127.0.0.1:4444"})
        self.assertEqual(r.status_code, 200, r.text)
        self.assertEqual(self.status()["Websites"], "unknown")
        self.assertNotIn("4444", str(self.doctor()["areas"]))

    def test_appiums_android_driver(self):
        rows = [{"name": n, "ok": True, "detail": "x"} for n in ("Python", "Android device", "Appium server", "Java")]
        for status, ok, android in (("ready", True, "ready"), ("setup", None, "setup"), ("unknown", None, "unknown")):
            driver = {"name": "Appium Android driver", "ok": ok, "detail": "x", "status": status}
            with self.subTest(status), tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
                self.c = logged_in(create_app(tmp, doctor=lambda url: [*map(dict, rows), dict(driver)]))
                d = self.doctor()
                self.assertIs(d["ready"], True)                  # as before E6.4: a missing driver never changes it
                self.assertIn(driver, d["checks"])
                self.assertEqual(self.status()["Android apps"], android)
                # Appium on another computer: its driver is never called missing
                r = self.c.put("/api/settings", json={"appium_url": "http://192.0.2.7:4723"})
                self.assertEqual(r.status_code, 200, r.text)
                self.assertEqual(self.status()["Android apps"], "unknown")
                self.assertNotIn("192.0.2.7", str(self.doctor()["areas"]))

    def test_a_device_cloud_leaves_out_this_computers_driver(self):
        driver = {"name": "Appium Android driver", "ok": None, "detail": "x", "status": "setup"}
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
            self.c = logged_in(create_app(tmp, doctor=lambda url: [*map(dict, ROWS), dict(driver)]))
            self.assertIn(driver, self.doctor()["checks"])
            r = self.c.put("/api/settings", json={"cloud": "perfecto", "cloud_name": "mycompany"})
            self.assertEqual(r.status_code, 200, r.text)
            self.assertNotIn(driver["name"], [c["name"] for c in self.doctor()["checks"]])

    def test_a_device_cloud_and_its_token(self):
        r = self.c.put("/api/settings", json={"cloud": "perfecto", "cloud_name": "mycompany"})
        self.assertEqual(r.status_code, 200, r.text)
        self.assertEqual(self.status()["Android apps"], "setup")             # the token is missing
        with mock.patch.dict(os.environ, {"TB_PERFECTO_TOKEN": TOKEN}):
            self.assertEqual(self.status()["Android apps"], "unknown")       # set, but the cloud was not contacted
            text = self.c.get("/api/doctor").text
        self.assertNotIn(TOKEN, text)
        self.assertNotIn("mycompany", str(self.doctor()["areas"]))

    def test_it_still_needs_a_login(self):
        self.assertEqual(TestClient(self.app, headers={"X-TestBuddy": "1"}).get("/api/doctor").status_code, 401)


if __name__ == "__main__":
    unittest.main()
