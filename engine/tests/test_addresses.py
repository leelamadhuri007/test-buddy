"""A login or token in the address of Appium, a Selenium Grid or a device cloud never reaches a message, a check or a
report. All values are made up, and nothing is contacted.

    ..\\.venv\\Scripts\\python -m unittest discover -s tests -p test_addresses.py -v
"""
import http.client
import io
import json
import tempfile
import unittest
import urllib.error
from pathlib import Path
from unittest import mock

from testbuddy import doctor
from testbuddy.ai.agents import explore
from testbuddy.cloud import CloudError, check_cloud_name, cloud_from, status
from testbuddy.drivers import DriverError
from testbuddy.drivers.android import AndroidDriver, _W3CError
from testbuddy.drivers.ios import IOSDriver
from testbuddy.drivers.selenium_web import SeleniumWebDriver
from testbuddy.plan import plan_from_dict
from testbuddy.redact import BAD_ADDRESS, MASK, address_secrets, mask_known, short_address
from testbuddy.report import write_report
from testbuddy.runner import run_plan

try:
    import selenium
except ImportError:
    selenium = None

SECRET = "made-up-Secret-4471"
HOST = "http://server.example:4723"
WITH_SECRET = {"login": f"http://me:{SECRET}@server.example:4723", "token as user": f"http://{SECRET}@server.example:4723",
               "query": f"{HOST}/?token={SECRET}", "path": f"{HOST}/{SECRET}/wd/hub",
               "fragment": f"{HOST}/#{SECRET}",
               "all": f"http://me:{SECRET}@server.example:4723/{SECRET}/wd/hub?key={SECRET}#{SECRET}"}
BAD = (f"http://me:{SECRET}/x@server.example:4723", f"http://me:12/{SECRET}@server.example", f"http://me:{SECRET}",
       f"http://[{SECRET}", f"http://server.example:4723/#me:{SECRET}@x", f"http://:{SECRET}@",
       f"http://server.example\\{SECRET}", f"http://server.example {SECRET}", f"http://server.example;{SECRET}",
       f"http://server.example/a {SECRET}", f"http://server..example/{SECRET}", f"{SECRET}://server.example",
       f"http://server.example\n{SECRET}")
LONG = "made-up-" + "0123456789" * 40            # longer than any message: only its start could be seen
OPEN = "testbuddy.drivers.android.urllib.request.urlopen"


class ShortAddressTests(unittest.TestCase):
    def test_only_the_server_is_left(self):
        for kind, url in WITH_SECRET.items():
            with self.subTest(kind):
                self.assertEqual(short_address(url), HOST)

    def test_ordinary_addresses_stay_as_they_are(self):
        for url in ("http://127.0.0.1:4723", "https://grid.example", "http://[::1]:4444", "http://localhost:4723", "",
                    "http://appium_1:4723", "http://my-mac.local:4723", "http://192.0.2.7:4723", "https://grid.example."):
            self.assertEqual(short_address(url), url)
            self.assertEqual(address_secrets(url), set())
        self.assertEqual(short_address("http://127.0.0.1:4723/wd/hub"), "http://127.0.0.1:4723")
        self.assertEqual(address_secrets("http://127.0.0.1:4723/wd/hub"), set())       # not a secret: results may say it
        for path in ("/wd/hub", "/selenium/wd/hub", "/nexperience/perfectomobile/wd/hub", "/grid"):
            self.assertEqual(address_secrets("https://server.example" + path), set(), path)
        self.assertEqual(short_address("127.0.0.1:4723"), "127.0.0.1:4723")

    def test_an_address_that_cannot_be_read_is_not_shown(self):
        for url in (*BAD, "http://"):
            with self.subTest(url):
                self.assertEqual(short_address(url), BAD_ADDRESS)
                self.assertEqual(address_secrets(url), set())

    def test_what_is_left_out_is_known_as_secret(self):
        for kind, url in WITH_SECRET.items():
            with self.subTest(kind):
                self.assertNotIn(SECRET, mask_known(f"no answer from {url}/session", address_secrets(url)))


    def test_every_part_and_form_is_known_as_secret(self):
        for url, said in ((f"http://{SECRET}:@server.example", SECRET), (f"http://{SECRET}:pw-55812@server.example", SECRET),
                          ("http://me:p%40ss-4471@server.example", "p@ss-4471"),
                          ("http://me:p%40ss-4471@server.example", "p%40ss-4471"),
                          ("http://us%2Fer-4471:x@server.example", "us/er-4471"),
                          (f"{HOST}/{SECRET}/wd/hub", SECRET), (f"{HOST}/a%20b-Secret-4471/wd/hub", "a b-Secret-4471"),
                          (f"{HOST}/#{SECRET}", SECRET), (f"{HOST}/#a%2Bb-4471", "a+b-4471"),
                          (f"{HOST}/?key=a%2Bb-4471", "a+b-4471"), (f"{HOST}/?key=a+b-4471", "a b-4471")):
            with self.subTest(url, said=said):
                self.assertEqual(mask_known(f"refused: {said}.", address_secrets(url)), f"refused: {MASK}.")


class CheckTests(unittest.TestCase):
    def rows(self, url, **answer):
        with mock.patch.object(doctor.shutil, "which", return_value=None), \
                mock.patch.object(doctor.sys, "platform", "win32"), \
                mock.patch.object(doctor, "web_check", lambda: {"name": "w", "ok": None, "detail": ""}), \
                mock.patch.object(doctor, "selenium_check", lambda: {"name": "s", "ok": None, "detail": ""}), \
                mock.patch.dict(doctor.os.environ, {"TB_CLOUD": ""}), \
                mock.patch.object(doctor.urllib.request, "urlopen", **answer):
            return {r["name"]: r["detail"] for r in doctor.checks(url)}

    def test_reachable_or_not(self):
        for kind, url in WITH_SECRET.items():
            for answer in ({"side_effect": lambda *a, **k: io.BytesIO(b'{"value": {"build": {"version": "3.1"}}}')},
                           {"side_effect": OSError(url)}):
                with self.subTest(kind):
                    rows = self.rows(url, **answer)
                    self.assertNotIn(SECRET, json.dumps(rows))
                    self.assertIn(HOST, rows["Appium server"])
                    self.assertIn(HOST, rows["iPhone apps"])

    def test_an_address_that_cannot_be_read(self):
        for url in BAD:
            with self.subTest(url):
                self.assertNotIn(SECRET, json.dumps(self.rows(url, side_effect=ValueError(url))))


class AppiumMessageTests(unittest.TestCase):
    def message(self, driver, **answer):
        with mock.patch(OPEN, **answer), self.assertRaises((DriverError, _W3CError)) as e:
            driver._call("POST", "/session", {})
        self.assertNotIn(SECRET, str(e.exception))
        return str(e.exception)

    def drivers(self, url):
        return AndroidDriver(server=url, check_device=False), IOSDriver(server=url)

    def test_no_message_repeats_it(self):
        for kind, url in WITH_SECRET.items():
            for driver in self.drivers(url):
                with self.subTest(kind, driver=type(driver).__name__):
                    for error in (OSError(f"no answer from {url}"), TimeoutError()):
                        self.assertIn(HOST, self.message(driver, side_effect=urllib.error.URLError(error)))
                    for error in (http.client.InvalidURL(f"nonnumeric port: '{SECRET}@x'"), ValueError(url)):
                        self.assertIn(HOST, self.message(driver, side_effect=error))
                    says = json.dumps({"value": {"error": "unknown command", "message": f"no route {url}/session"}})
                    self.assertIn("no route", self.message(driver, side_effect=lambda *a, **k: io.BytesIO(says.encode())))

    def test_a_secret_is_hidden_before_the_message_is_cut(self):
        for driver in self.drivers(f"{HOST}/{LONG}/wd/hub"):
            for before in range(0, 300, 23):
                with self.subTest(before):
                    said = json.dumps({"value": {"error": "x", "message": "." * before + f" {LONG} and more"}})
                    self.assert_no_part(self.message(driver, side_effect=lambda *a, **k: io.BytesIO(said.encode())))
        env = {"TB_CLOUD": "perfecto", "TB_CLOUD_URL": HOST, "TB_PERFECTO_TOKEN": LONG}         # the cloud's own token
        said = json.dumps({"value": {"error": "x", "message": f"bad token {LONG}"}})
        self.assert_no_part(self.message(AndroidDriver(cloud=cloud_from({}, env=env)),
                                         side_effect=lambda *a, **k: io.BytesIO(said.encode())))

    def assert_no_part(self, text):
        self.assertNotIn(LONG[:10], text)

    def test_an_error_without_a_message(self):
        for message in (None, "", "\n"):
            said = json.dumps({"value": {"error": "unknown error", "message": message}})
            self.message(self.drivers(HOST)[0], side_effect=lambda *a, **k: io.BytesIO(said.encode()))

    def test_the_real_invalid_url_error(self):
        driver = AndroidDriver(server=f"http://me:{SECRET}@127.0.0.1", check_device=False)    # fails before connecting
        with mock.patch.dict("os.environ", {"NO_PROXY": "*", "no_proxy": "*"}), self.assertRaises(DriverError) as e:
            driver._call("GET", "/status")
        self.assertIn("InvalidURL", str(e.exception))
        self.assertNotIn(SECRET, str(e.exception))

    def test_an_address_that_cannot_be_read_is_never_used(self):
        for url in BAD:
            for driver in self.drivers(url):
                with self.subTest(url), mock.patch(OPEN) as opened:
                    with self.assertRaisesRegex(DriverError, "Appium address is not valid") as e:
                        driver._call("GET", "/status")
                    self.assertNotIn(SECRET, str(e.exception))
                    opened.assert_not_called()

    def test_the_whole_address_is_still_used(self):
        for url in ("http://127.0.0.1:4723", WITH_SECRET["path"]):
            with mock.patch(OPEN, side_effect=lambda *a, **k: io.BytesIO(b'{"value": {"ready": true}}')) as opened:
                self.assertEqual(AndroidDriver(server=url + "/", check_device=False)._call("GET", "/status"), {"ready": True})
            self.assertEqual(opened.call_args[0][0].full_url, url + "/status")

    def test_a_run_and_its_report(self):
        plan = plan_from_dict({"name": "x", "app": {"package": "com.example"},
                               "steps": [{"action": "check", "target": "text=Hi"}]})
        for kind, url in WITH_SECRET.items():
            with self.subTest(kind), tempfile.TemporaryDirectory() as out, \
                    mock.patch(OPEN, side_effect=urllib.error.URLError(OSError(url))):
                r = run_plan(plan, AndroidDriver(server=url, check_device=False), out_root=out)
                write_report(r)
                self.assertEqual(r.status, "ERROR")
                self.assertIn(HOST, r.message)
                for f in Path(r.folder).rglob("*"):
                    if f.is_file():
                        self.assertNotIn(SECRET.encode(), f.read_bytes(), f.name)


@unittest.skipUnless(selenium, "selenium is not installed")
class GridMessageTests(unittest.TestCase):
    def start(self, grid, error=None):
        from selenium import webdriver
        with mock.patch.object(webdriver, "Remote", side_effect=error) as remote, \
                mock.patch.dict("os.environ", {"TB_DEPLOYMENT": ""}), self.assertRaises(DriverError) as e:
            SeleniumWebDriver("http://site.example", grid=grid).start()
        self.assertNotIn(SECRET, str(e.exception))
        return str(e.exception), remote

    def test_no_message_repeats_it(self):
        from selenium.common.exceptions import WebDriverException
        for kind, url in WITH_SECRET.items():
            path = url.split("server.example:4723")[1]
            for error in (OSError(f"Max retries exceeded with url: {path}/session"), WebDriverException(f"at {url}")):
                with self.subTest(kind, error=type(error).__name__):
                    text, remote = self.start(url, error)
                    self.assertIn(HOST, text)
                    self.assertEqual(remote.call_args.kwargs["command_executor"], url)       # used as given

    def test_an_address_that_cannot_be_read_is_never_used(self):
        for url in BAD:
            with self.subTest(url):
                text, remote = self.start(url)
                self.assertIn("Selenium Grid address is not valid", text)
                remote.assert_not_called()


    def test_errors_after_the_browser_started(self):
        """Opening the website, a later page, and a locator: hidden in the driver's own message, before it is cut."""
        from selenium import webdriver
        from selenium.common.exceptions import InvalidSelectorException, WebDriverException
        from testbuddy.locators import parse_locator
        for token in (SECRET, LONG):
            text = f"HTTPConnectionPool(host='server.example', port=4444): Max retries exceeded with url: /{token}/wd/hub"
            for error in (OSError(text), WebDriverException(text), WebDriverException("." * 180 + text)):
                browser = mock.MagicMock()
                d = SeleniumWebDriver("http://site.example", grid=f"http://server.example:4444/{token}/wd/hub")
                with self.subTest(len(token), error=type(error).__name__), mock.patch.object(d, "_check_address"), \
                        mock.patch.object(d, "_size_page"), mock.patch.object(webdriver, "Remote", return_value=browser), \
                        mock.patch.dict("os.environ", {"TB_DEPLOYMENT": ""}):
                    browser.get.side_effect = error
                    with self.assertRaises(DriverError) as start:
                        d.start()
                    d._d, browser.current_url = browser, "http://site.example"
                    browser.get.side_effect = WebDriverException(text)
                    with self.assertRaises(DriverError) as later:
                        d.open("/cart")
                    browser.find_elements.side_effect = InvalidSelectorException(text)
                    with self.assertRaises(DriverError) as locator:
                        d._visible(parse_locator("text=Hi"))
                    for e in (start, later, locator):
                        self.assertNotIn(token[:18], str(e.exception))
                    self.assertIn("Max retries", str(later.exception))


class ExplorerTests(unittest.TestCase):
    def test_no_live_message_shows_it(self):
        class Broken:
            secret_values = address_secrets(WITH_SECRET["path"])

            def start(self):
                raise DriverError(f"no answer from /{SECRET}/wd/hub/session")

            def screenshot(self):
                return b""

            def stop(self):
                seen.append("stopped")

        seen = []
        ex = explore("log in", "web", {"url": "http://site.example"}, Broken(), mock.Mock(),
                     on_update=lambda ex, png: seen.append(ex.message))
        self.assertEqual(seen, [f"Device problem: no answer from {MASK}/session", "stopped"])
        self.assertEqual((ex.status, ex.message), ("error", seen[0]))


class CloudAddressTests(unittest.TestCase):
    def env(self, url):
        return {"TB_CLOUD": "perfecto", "TB_CLOUD_URL": url, "TB_PERFECTO_TOKEN": "made-up-token"}

    def test_check_and_description(self):
        for kind, url in WITH_SECRET.items():
            with self.subTest(kind):
                self.assertNotIn(SECRET, cloud_from({}, env=self.env(url)).describe())
                row = status({}, env=self.env(url))
                self.assertIs(row["ok"], True)
                self.assertIn(HOST, row["detail"])
                self.assertNotIn(SECRET, row["detail"])
        for url in BAD:
            with self.subTest(url):
                self.assertNotIn(SECRET, status({}, env=self.env(url))["detail"])

    def test_messages(self):
        for kind, url in WITH_SECRET.items():
            cloud = cloud_from({}, env=self.env(url))
            for error in (urllib.error.URLError(OSError(url)), urllib.error.HTTPError(url, 401, url, {}, None)):
                with self.subTest(kind, error=type(error).__name__), mock.patch(OPEN, side_effect=error), \
                        self.assertRaises(DriverError) as e:
                    AndroidDriver(cloud=cloud)._call("GET", "/status")
                self.assertIn(HOST, str(e.exception))
                self.assertNotIn(SECRET, str(e.exception))

    def test_an_address_that_cannot_be_read_is_refused(self):
        for url in BAD:
            if url.startswith("http"):
                with self.subTest(url), self.assertRaisesRegex(CloudError, "TB_CLOUD_URL.* is not valid"):
                    cloud_from({}, env=self.env(url))

    def test_cloud_names(self):
        for name in ("mycompany", "My-Company-public", "mycompany.perfectomobile.com", "https://mycompany.perfectomobile.com",
                     "https://mycompany.perfectomobile.com/", "https://mycompany.app.perfectomobile.com", ""):
            check_cloud_name(name)
        address = "mycompany.perfectomobile.com"
        for name in (f"https://me:{SECRET}@{address}", f"{SECRET}@{address}", f"{address}/?token={SECRET}",
                     f"{address}?{SECRET}", f"{address}#{SECRET}", f"https://{address}/{SECRET}", f"mycompany.x:{SECRET}@y",
                     f"mycompany {SECRET}", f"mycompany\\{SECRET}", f"mycompany:{SECRET}", f"mycompany.{SECRET}.example",
                     f"mycompany\n{SECRET}", "mycompany\n"):
            with self.subTest(name), self.assertRaisesRegex(CloudError, "not a Perfecto cloud name") as e:
                check_cloud_name(name)
            self.assertNotIn(SECRET, str(e.exception))

    def test_an_address_given_as_the_cloud_name(self):
        env = {**self.env(""), "TB_PERFECTO_CLOUD": f"https://me:{SECRET}@mycompany.perfectomobile.com"}
        with self.assertRaisesRegex(CloudError, "not a Perfecto cloud name"):
            cloud_from({}, env=env)
        self.assertNotIn(SECRET, status({}, env=env)["detail"])


if __name__ == "__main__":
    unittest.main()
