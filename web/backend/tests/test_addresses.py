"""Who can see the addresses of Appium, a Selenium Grid and a device cloud: a login or token in one stays with admins,
and out of the activity log, checks and messages. All values are made up, and nothing is contacted.

    ..\\..\\.venv\\Scripts\\python -m unittest discover -s tests -p test_addresses.py -v
"""
import os
import tempfile
import time
import unittest
import urllib.error
from unittest import mock

from testbuddy import doctor
from testbuddy.cloud import cloud_from
from testbuddy.drivers import DriverError
from testbuddy.redact import BAD_ADDRESS, address_secrets
from testbuddy_web.app import create_app, make_driver

from test_api import logged_in

SECRET = "made-up-Secret-4471"
HOST = "http://server.example:4723"
REFUSED = (f"http://me:{SECRET}@server.example:4723", f"http://{SECRET}@server.example:4723",
           f"{HOST}/?token={SECRET}", f"{HOST}/#{SECRET}", f"http://me:{SECRET}/x@server.example",
           f"http://server.example:{SECRET}", f"ftp://{SECRET}", SECRET, f"http://[{SECRET}",
           f"http://server.example\\{SECRET}", f"http://server.example {SECRET}", f"http://server.example;{SECRET}",
           f"http://server.example/a {SECRET}", f"http://server..example/{SECRET}")
PATH = f"{HOST}/{SECRET}/wd/hub"                 # may be saved: a server can need its path
ADDRESSES = ("appium_url", "selenium_grid")
APP = {"name": "app", "app": {"package": "com.example"}, "steps": [{"action": "check", "target": "text=Hi"}]}


class AddressTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(self.tmp.cleanup)
        env = mock.patch.dict(os.environ, {"TB_CLOUD": "", "TB_PERFECTO_TOKEN": "", "PERFECTO_TOKEN": "",
                                           "TB_AI_PROVIDER": "mock"})
        env.start()
        self.addCleanup(env.stop)
        self.factory = make_driver
        self.app = create_app(self.tmp.name, driver_factory=lambda plan, s: self.factory(plan, s))
        self.admin = logged_in(self.app)
        self.others = {}
        for role in ("viewer", "tester"):
            body = {"username": role, "role": role, "password": "other words 3318", "projects": [1]}
            self.assertEqual(self.admin.post("/api/users", json=body).status_code, 201)
            self.others[role] = logged_in(self.app, role, body["password"])

    def everyone(self):
        return {"admin": self.admin, **self.others}.items()

    def log(self):
        return [a["detail"] for a in self.admin.get("/api/audit").json() if a["action"] == "settings.change"]

    def test_a_login_or_token_is_refused_and_not_repeated(self):
        before = self.admin.get("/api/settings").json()
        for key in ADDRESSES:
            for url in REFUSED:
                with self.subTest(key, url=url):
                    r = self.admin.put("/api/settings", json={key: url})
                    self.assertEqual(r.status_code, 422, r.text)
                    self.assertNotIn(SECRET, r.text)
        self.assertEqual(self.admin.get("/api/settings").json(), before)
        self.assertEqual(self.log(), [])

    def test_ordinary_addresses_work_as_before(self):
        for url in ("http://127.0.0.1:4444", "https://server.example/wd/hub", "http://[::1]:4444", "http://grid_1:4444",
                    "http://my-mac.local:4723/selenium/wd/hub", ""):
            for key in ADDRESSES:
                with self.subTest(key, url=url):
                    r = self.admin.put("/api/settings", json={key: f" {url} "})
                    self.assertEqual((r.status_code, r.json()[key]), (200, url))
        self.admin.put("/api/settings", json={"appium_url": "http://192.0.2.7:4723"})
        self.assertEqual(self.log()[0], "appium_url=http://192.0.2.7:4723")
        for name, c in self.everyone():
            self.assertEqual(c.get("/api/settings").json()["appium_url"], "http://192.0.2.7:4723", name)

    def test_a_token_in_the_path_is_for_admins_only(self):
        for key in ADDRESSES:
            self.assertEqual(self.admin.put("/api/settings", json={key: PATH}).status_code, 200)
            self.assertEqual(self.admin.get("/api/settings").json()[key], PATH)       # admins edit it
            self.assertEqual(self.app.state.db.settings()[key], PATH)                 # and runs use it
            for role, c in self.others.items():
                with self.subTest(key, role=role):
                    r = c.get("/api/settings")
                    self.assertEqual(r.json()[key], HOST)
                    self.assertNotIn(SECRET, r.text)
                    self.assertEqual(c.put("/api/settings", json={key: HOST}).status_code, 403)
        self.assertEqual(self.log(), [f"selenium_grid={HOST}", f"appium_url={HOST}"])

    def test_values_and_log_entries_from_before(self):
        for url in REFUSED[:5]:
            with self.subTest(url):
                self.app.state.db.save_settings({k: url for k in ADDRESSES})
                self.app.state.db.add_audit("admin", "settings.change", "",
                                            f"appium_url={url}, udid=emulator-5554, selenium_grid={url}")
                for c in self.others.values():
                    self.assertNotIn(SECRET, c.get("/api/settings").text)
                self.assertNotIn(SECRET, str(self.log()))
                self.assertIn("udid=emulator-5554", self.log()[0])

    CLOUD = "mycompany.perfectomobile.com"

    def test_only_a_cloud_name_can_be_saved(self):
        for cloud in ("", "perfecto"):                       # also while the cloud is not used
            for name in (f"https://me:{SECRET}@{self.CLOUD}", f"{self.CLOUD}/?token={SECRET}", f"{self.CLOUD}#{SECRET}",
                         f"https://{self.CLOUD}/{SECRET}", f"mycompany.x:{SECRET}@y", f"mycompany {SECRET}"):
                with self.subTest(name, cloud=cloud):
                    r = self.admin.put("/api/settings", json={"cloud": cloud, "cloud_name": name})
                    self.assertEqual(r.status_code, 422, r.text)
                    self.assertIn("not a Perfecto cloud name", r.text)
                    self.assertNotIn(SECRET, r.text)
        self.assertEqual(self.log(), [])
        self.assertEqual(self.app.state.db.settings()["cloud_name"], "")
        for name in ("mycompany", self.CLOUD, f"https://{self.CLOUD}", ""):
            with self.subTest(name):
                r = self.admin.put("/api/settings", json={"cloud_name": f" {name} "})
                self.assertEqual((r.status_code, r.json()["cloud_name"]), (200, name))
                for role, c in self.everyone():
                    self.assertEqual(c.get("/api/settings").json()["cloud_name"], name, role)
                self.assertEqual(self.log()[0], f"cloud_name={name}")

    def test_a_cloud_name_from_before(self):
        """It is hidden, but not changed: it keeps working until an admin corrects it."""
        old = f"https://{self.CLOUD}/?token={SECRET}"
        db = self.app.state.db
        db.save_settings({"cloud": "perfecto", "cloud_name": old})
        db.add_audit("admin", "settings.change", "", f"cloud=perfecto, cloud_name={old}, cloud_device=A1")
        for role, c in self.others.items():
            r = c.get("/api/settings")
            self.assertEqual(r.json()["cloud_name"], f"https://{self.CLOUD}", role)
            self.assertNotIn(SECRET, r.text)
        self.assertEqual(self.log(), [f"cloud=perfecto, cloud_name=https://{self.CLOUD}, cloud_device=A1"])
        db.add_audit("admin", "settings.change", "", f"cloud_name={old}, x={SECRET}, cloud_device=A1")
        self.assertEqual(self.log()[0], f"cloud_name={BAD_ADDRESS}, cloud_device=A1")     # a comma in the value
        self.assertEqual(self.admin.get("/api/settings").json()["cloud_name"], old)
        self.assertEqual(self.admin.put("/api/settings", json={"cloud_name": old}).status_code, 422)
        self.assertEqual(self.admin.put("/api/settings", json={"timeout": 20}).status_code, 200)
        self.assertEqual(db.settings()["cloud_name"], old)
        with mock.patch.dict(os.environ, {"TB_PERFECTO_TOKEN": "made-up-token", "TB_CLOUD_URL": ""}):
            self.assertEqual(cloud_from(db.settings()).url, f"https://{self.CLOUD}/nexperience/perfectomobile/wd/hub")

    def test_the_explorer_never_shows_it_while_the_browser_closes(self):
        seen, tester = [], self.others["tester"]

        class Broken:
            secret_values = address_secrets(PATH)

            def start(self):
                raise DriverError(f"Max retries exceeded with url: /{SECRET}/wd/hub/session")

            def screenshot(self):
                return b""

            def stop(self):                                  # what a person sees at this moment
                seen.append(tester.get("/api/ai/explore").text)

        self.factory = lambda plan, s: Broken()
        r = tester.post("/api/ai/explore", json={"goal": "log in", "platform": "android", "package": "com.example"})
        self.assertEqual(r.status_code, 202, r.text)
        for _ in range(400):
            if seen and not tester.get("/api/ai/explore").json()["active"]:
                break
            time.sleep(0.025)
        self.assertIn("Max retries", seen[0])
        self.assertNotIn(SECRET, seen[0])

    def test_checks(self):
        plain = {"name": "x", "ok": None, "detail": ""}
        cloud = {"TB_CLOUD": "perfecto", "TB_CLOUD_URL": PATH, "TB_PERFECTO_TOKEN": "made-up-token"}
        for url in (PATH, *REFUSED):
            self.app.state.db.save_settings({k: url for k in ADDRESSES})
            for env in ({}, cloud):
                with mock.patch.dict(os.environ, env), mock.patch.object(doctor.shutil, "which", return_value=None), \
                        mock.patch.object(doctor, "web_check", lambda: plain), \
                        mock.patch.object(doctor, "selenium_check", lambda: plain), \
                        mock.patch.object(doctor.urllib.request, "urlopen", side_effect=OSError(url)):
                    for name, c in self.everyone():
                        with self.subTest(url, who=name, cloud=bool(env)):
                            r = c.get("/api/doctor")
                            self.assertEqual(r.status_code, 200)
                            self.assertNotIn(SECRET, r.text)

    def run_message(self):
        pid = self.admin.post("/api/plans", json={"plan": APP}).json()["id"]
        rid = self.admin.post(f"/api/plans/{pid}/run").json()["run_id"]
        for _ in range(400):
            r = self.others["viewer"].get(f"/api/runs/{rid}")
            if r.json()["status"] == "ERROR":
                self.assertNotIn(SECRET, r.text)
                self.assertNotIn(SECRET, self.others["viewer"].get("/api/runs").text)
                return r.json()["message"]
            time.sleep(0.025)
        self.fail(r.text)

    def test_a_run_that_cannot_reach_appium(self):
        for url in (PATH, *REFUSED[:5]):
            with self.subTest(url), mock.patch("testbuddy.drivers.android.shutil.which", return_value=None), \
                    mock.patch("testbuddy.drivers.android.urllib.request.urlopen",
                               side_effect=urllib.error.URLError(OSError(url))):
                self.app.state.db.save_settings({"appium_url": url})
                self.assertIn("Device problem", self.run_message())

    def test_errors_of_other_programs(self):
        class Broken:
            """A driver whose library repeats the address in its own error."""
            error = RuntimeError
            secret_values = address_secrets(PATH)

            def start(self):
                raise self.error(f"Max retries exceeded with url: /{SECRET}/wd/hub/session")

            def stop(self):
                pass

        self.factory = lambda plan, s: Broken()
        self.assertIn("Test Buddy problem: Max retries", self.run_message())
        tester = self.others["tester"]
        r = tester.post("/api/recorder/start", json={"package": "com.example"})
        self.assertEqual(r.status_code, 422, r.text)
        self.assertIn("Max retries", r.text)
        self.assertNotIn(SECRET, r.text)
        for Broken.error in (RuntimeError, DriverError):
            r = tester.post("/api/ai/explore", json={"goal": "log in", "platform": "android", "package": "com.example"})
            self.assertEqual(r.status_code, 202, r.text)
            for _ in range(400):
                r = tester.get("/api/ai/explore")
                if not r.json()["active"]:
                    break
                time.sleep(0.025)
            self.assertIn("Max retries", r.json()["message"])
            self.assertNotIn(SECRET, r.text)


if __name__ == "__main__":
    unittest.main()
