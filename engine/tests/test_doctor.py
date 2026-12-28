"""The readiness check's areas (what can be tested) and the doctor command. Made-up check results: no phone, browser,
Appium or network is used.

    python -m unittest tests.test_doctor -v
"""
import contextlib
import io
import json
import subprocess
import types
import unittest
from unittest import mock

from testbuddy import cli, doctor
from testbuddy.doctor import ANDROID_DRIVER, android_driver_check, areas, ready

LOCAL = "http://127.0.0.1:4723"
OTHER = "http://host.docker.internal:4723"
SECRET = "s3cret-value"
WEBSITE, SELENIUM = "Website testing (browser)", "Website testing (Selenium)"


def results(driver="ready", **changes):
    """Everything set up on a Mac, with changes: a row's new ok, (ok, detail), or "gone"."""
    rows = {"Python": (True, "3.12.10"), "Android device": (True, "Pixel"), "Appium server": (True, "running"),
            "Java": (True, "/usr/bin/java"), "iPhone apps": (True, "ready"), "Device cloud": (None, "off"),
            WEBSITE: (True, "Playwright with Chromium is ready"), SELENIUM: (True, "Selenium 4 with Chrome"),
            "AI provider": (None, "off")}
    for name, value in changes.items():
        name = {"python": "Python", "device": "Android device", "device_1": "Android device 1",
                "device_2": "Android device 2", "appium": "Appium server", "java": "Java", "iphone": "iPhone apps",
                "cloud": "Device cloud", "website": WEBSITE, "selenium": SELENIUM, "ai": "AI provider"}.get(name, name)
        if value == "gone":
            del rows[name]
        else:
            rows[name] = value if isinstance(value, tuple) else (value, rows.get(name, (None, "x"))[1])
    return [{"name": n, "ok": ok, "detail": detail} for n, (ok, detail) in rows.items()] + [
        {"name": ANDROID_DRIVER, "ok": True if driver == "ready" else None, "detail": "x", "status": driver}]


NO_ANDROID = {"device": "gone", "adb": (False, "not found"), "appium": False, "java": False, "iphone": None}


class AreasTests(unittest.TestCase):
    def of(self, rows, **settings):
        return {a["name"]: a for a in areas(rows, **{"appium_url": LOCAL, **settings})}

    def status(self, rows, **settings):
        return [self.of(rows, **settings)[n]["status"] for n in ("Websites", "APIs", "Android apps", "iPhone apps")]

    def test_everything_is_set_up(self):
        got = self.of(results())
        self.assertEqual(list(got), ["Websites", "APIs", "Android apps", "iPhone apps"])
        # iPhone: the tools are there, but no check opened an iPhone or simulator
        self.assertEqual(self.status(results()), ["ready", "ready", "ready", "unknown"])
        self.assertEqual(got["Android apps"]["detail"], "a device is connected, and Appium has its Android driver")

    def test_appiums_android_driver(self):
        missing = results(driver="setup")
        self.assertEqual(self.of(missing)["Android apps"], {"name": "Android apps", "status": "setup",
                                                            "detail": "needs Appium's Android driver"})
        self.assertTrue(ready(missing))                          # the exit code and the old API field stay the same
        for rows in (results(driver="unknown"), results()[:-1]):
            android = self.of(rows)["Android apps"]
            self.assertEqual(android["status"], "unknown")
            self.assertIn("could not be checked", android["detail"])
        self.assertEqual(self.status(missing)[0::3], ["ready", "unknown"])     # websites and iPhone: not affected
        # Appium on another computer or a device cloud: nothing here can be "missing"
        self.assertEqual(self.of(missing, appium_url=OTHER)["Android apps"]["status"], "unknown")
        self.assertEqual(self.of(results(driver="setup", cloud=True))["Android apps"]["status"], "unknown")

    def test_a_new_user_or_docker_without_android_tools(self):
        rows = results(**NO_ANDROID)
        self.assertFalse(ready(rows))
        self.assertEqual(self.status(rows), ["ready", "ready", "setup", "setup"])
        self.assertEqual(self.of(rows)["Android apps"]["detail"], "needs adb, Appium server, Java")
        self.assertEqual(self.of(rows)["iPhone apps"]["detail"],
                         "needs a Mac with Xcode and Appium's iPhone driver, Appium server")

    def test_android_without_a_website_browser(self):
        rows = results(website=None)
        self.assertTrue(ready(rows))                             # as before: a browser is optional there
        self.assertEqual(self.status(rows), ["setup", "ready", "ready", "unknown"])

    def test_one_of_two_phones_is_enough(self):
        rows = results(device="gone", device_1=True, device_2=False)
        self.assertFalse(ready(rows))
        self.assertEqual(self.of(rows)["Android apps"]["status"], "ready")
        self.assertEqual(self.of(results(device="gone", device_1=False, device_2=False))["Android apps"]["detail"],
                         "needs Android device")
        both = self.of(results(device="gone", device_1=True, device_2=True))["Android apps"]["detail"]
        self.assertIn("2 devices are ready: a run needs one chosen", both)

    def test_one_missing_tool_is_enough_for_android(self):
        for change, needed in (({"device": False}, "Android device"), ({"appium": False}, "Appium server"),
                               ({"java": False}, "Java")):
            with self.subTest(needed):
                area = self.of(results(**change))["Android apps"]
                self.assertEqual((area["status"], area["detail"]), ("setup", "needs " + needed))

    def test_ai_set_up_wrongly_does_not_stop_the_others(self):
        rows = results(ai=False)
        self.assertFalse(ready(rows))
        self.assertEqual(self.status(rows), ["ready", "ready", "ready", "unknown"])
        self.assertEqual(self.of(rows)["Optional extras"], {"name": "Optional extras", "status": "setup",
                                                            "detail": "needs AI provider"})
        self.assertNotIn("Optional extras", self.of(results(ai=True)))

    def test_an_old_python_stops_everything(self):
        self.assertEqual(self.status(results(python=False)), ["setup"] * 4)

    def test_a_device_cloud_is_never_called_ready(self):
        rows = results(**{**NO_ANDROID, "cloud": True})
        self.assertEqual(self.status(rows), ["ready", "ready", "unknown", "unknown"])
        self.assertIn("not contacted", self.of(rows)["Android apps"]["detail"])
        wrong = self.of(results(cloud=False))                    # the cloud is chosen, so the phone here is not used
        self.assertEqual(wrong["Android apps"]["detail"], "needs Device cloud")
        self.assertEqual(wrong["iPhone apps"]["status"], "setup")

    def test_appium_on_another_computer(self):
        docker = {**NO_ANDROID, "appium": True}                  # docs/docker.md: Appium outside the container
        self.assertEqual(self.status(results(**docker), appium_url=OTHER), ["ready", "ready", "unknown", "unknown"])
        self.assertEqual(self.status(results(**NO_ANDROID), appium_url=OTHER)[2:], ["setup", "setup"])
        # adb is here: a run looks for a device here first, and would stop
        self.assertEqual(self.of(results(device=False), appium_url=OTHER)["Android apps"]["detail"],
                         "needs Android device")

    def test_the_chosen_browser(self):
        rows = results(website=(True, "Playwright with Chromium and Firefox is ready"), selenium=None)
        for settings, status in (({}, "ready"), ({"browser": "firefox"}, "ready"), ({"browser": "iphone"}, "setup"),
                                 ({"web_engine": "selenium"}, "setup"),
                                 ({"web_engine": "selenium", "grid": "http://grid:4444"}, "unknown")):
            with self.subTest(settings):
                self.assertEqual(self.of(rows, **settings)["Websites"]["status"], status)
        self.assertEqual(self.of(results(), web_engine="selenium")["Websites"]["status"], "ready")
        self.assertEqual(self.of(results(), web_engine="selenium", browser="edge")["Websites"]["detail"],
                         "needs Edge for " + SELENIUM)

    def test_no_detail_or_address_gets_into_an_area(self):
        for ok in (True, False, None):
            rows = [{**c, "ok": ok, "detail": SECRET} for c in results()]
            for settings in ({}, {"web_engine": "selenium", "grid": f"http://me:{SECRET}@grid"},
                             {"appium_url": f"http://me:{SECRET}@mac:4723"}):
                self.assertNotIn(SECRET, json.dumps(areas(rows, **settings)))


class AndroidDriverTests(unittest.TestCase):
    """A stand-in for the appium program: what it prints, or how it fails."""

    def check(self, prints=b"{}", error=None, url=LOCAL, running=True, appium="appium.cmd"):
        def run(command, stdout, **options):
            self.assertEqual(command, ["appium.cmd", "driver", "list", "--installed", "--json"])
            self.assertTrue(options["timeout"] and options["check"] and not options.get("shell"))
            if error:
                raise error
            stdout.write(prints)
        with mock.patch.object(doctor.shutil, "which", return_value=appium), \
                mock.patch.object(doctor.subprocess, "run", side_effect=run) as self.run_:
            row = android_driver_check(url, running)
        self.assertEqual((row["name"], set(row)), (ANDROID_DRIVER, {"name", "ok", "detail", "status"}))
        self.assertIsNot(row["ok"], False)                       # never changes the exit code
        self.assertNotIn(SECRET, json.dumps(row))
        return row["status"], row["detail"]

    def test_installed(self):
        path = b'"installPath": "C:\\\\Users\\\\' + SECRET.encode() + b'"'
        self.assertEqual(self.check(b'{"uiautomator2": {"version": "10.6.0", ' + path + b"}}"),
                         ("ready", "UiAutomator2 10.6.0 is installed"))
        for odd in (b'{"uiautomator2": {"version": "' + SECRET.encode() + b' x"}}', b'{"uiautomator2": null}'):
            self.assertEqual(self.check(odd), ("ready", "UiAutomator2 is installed"))

    def test_missing(self):
        for prints in (b"{}", b'{"xcuitest": {"version": "12.0.0"}}'):
            status, detail = self.check(prints)
            self.assertEqual(status, "setup")
            self.assertIn("appium driver install uiautomator2", detail)
            self.assertIn("appium.cmd", detail)

    def test_cannot_tell(self):
        failed = subprocess.CalledProcessError(1, SECRET, SECRET.encode(), SECRET.encode())
        for answer in ({"prints": SECRET.encode()}, {"prints": b""}, {"prints": b"[]"}, {"prints": b"\xff\x81"},
                       {"error": failed}, {"error": subprocess.TimeoutExpired(SECRET, 30)}, {"error": OSError(SECRET)}):
            with self.subTest(answer):
                self.assertEqual(self.check(**answer),
                                 ("unknown", "could not be checked: Appium did not list its drivers"))

    def test_it_does_not_ask_when_the_answer_would_mean_nothing(self):
        for given, words in (({"url": OTHER}, "another computer"), ({"url": f"http://me:{SECRET}@mac:4723"}, "another"),
                             ({"running": False}, "once Appium is running"), ({"appium": None}, "not found on this")):
            with self.subTest(words):
                status, detail = self.check(**given)
                self.assertEqual(status, "unknown")
                self.assertIn(words, detail)
                self.assertNotIn("missing", detail)
                self.run_.assert_not_called()

    def test_its_place_in_the_list(self):
        with mock.patch.object(doctor.shutil, "which", return_value=None), \
                mock.patch.object(doctor.urllib.request, "urlopen", side_effect=OSError("no network in this test")):
            names = [row["name"] for row in doctor.checks(LOCAL)]
        self.assertEqual(names[:5], ["Python", "adb", "Appium server", ANDROID_DRIVER, "Java"])

    def test_a_device_cloud_does_not_use_this_computers_driver(self):
        for cloud in ({"TB_CLOUD": "perfecto", "TB_PERFECTO_CLOUD": "", "TB_CLOUD_URL": ""},      # set up wrongly
                      {"TB_CLOUD": "perfecto", "TB_PERFECTO_CLOUD": "demo", "TB_PERFECTO_TOKEN": SECRET}):
            with mock.patch.dict(doctor.os.environ, cloud), \
                    mock.patch.object(doctor.shutil, "which", return_value=None), \
                    mock.patch.object(doctor, "android_driver_check") as check, \
                    mock.patch.object(doctor.urllib.request, "urlopen", side_effect=OSError("no network in this test")):
                rows = doctor.checks(LOCAL)
            check.assert_not_called()
            self.assertNotIn(ANDROID_DRIVER, [row["name"] for row in rows])
            self.assertNotIn(SECRET, json.dumps(rows))

    def test_how_to_start_appium(self):
        for url, words in ((LOCAL, "appium --address 127.0.0.1"), (OTHER, "start Appium on that computer")):
            with mock.patch.object(doctor.shutil, "which", return_value=None), \
                    mock.patch.object(doctor.urllib.request, "urlopen", side_effect=OSError("no network in this test")):
                [row] = [r for r in doctor.checks(url) if r["name"] == "Appium server"]
            self.assertIs(row["ok"], False)
            self.assertIn(words, row["detail"])


class DoctorCommandTests(unittest.TestCase):
    def doctor(self, rows):
        out = io.StringIO()
        with mock.patch.object(cli, "checks", return_value=rows), contextlib.redirect_stdout(out):
            code = cli.cmd_doctor(types.SimpleNamespace(appium=LOCAL))
        return code, out.getvalue()

    def test_the_exit_code_is_the_old_one(self):
        for change in ({}, {"website": None}, NO_ANDROID, {"ai": False}, {"cloud": False}, {"python": False}):
            with self.subTest(change):
                rows = results(**change)
                old = 0 if all(c["ok"] is not False for c in rows) else 1
                self.assertEqual(self.doctor(rows)[0], old)

    def test_the_checks_are_listed_as_before(self):
        _, out = self.doctor(results(java=(False, "not found")))
        self.assertTrue(out.startswith("Test Buddy doctor\n  [ok] Python: 3.12.10\n"), out)
        self.assertIn("  [!!] Java: not found\n", out)
        self.assertIn("  [--] AI provider: off\n", out)

    def test_a_missing_android_driver(self):
        code, out = self.doctor(results(driver="setup"))
        self.assertEqual(code, 0)
        self.assertIn("  [--] Appium Android driver: ", out)
        self.assertIn("  Android apps: Needs setup (needs Appium's Android driver)\n", out)

    def test_the_summary(self):
        _, out = self.doctor(results(**NO_ANDROID))
        self.assertIn("What you can test\n  Websites: Ready (", out)
        self.assertIn("  Android apps: Needs setup (needs adb, Appium server, Java)\n", out)
        self.assertTrue(out.endswith("The areas marked Ready work now. Fix the items marked !! for the others.\n"), out)
        _, out = self.doctor(results())
        self.assertIn("  iPhone apps: Can't check from here (", out)
        self.assertTrue(out.endswith("Ready to run tests in the areas marked Ready.\n"), out)
        self.assertTrue(self.doctor(results(python=False))[1].endswith("Fix the items marked !! first.\n"))


if __name__ == "__main__":
    unittest.main()
