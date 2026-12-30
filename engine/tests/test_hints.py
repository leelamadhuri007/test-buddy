"""Commands in messages: right for the computer Test Buddy runs on (Windows, macOS or Linux; the systems are pretended).

    cd engine
    python -m unittest discover -s tests -p test_hints.py -v
"""
import ast
import importlib.util
import re
import sys
import types
import unittest
from pathlib import Path
from unittest import mock

from testbuddy import hints
from testbuddy.apiimport import ImportError_, parse
from testbuddy.cucumber import export_cucumber, load_style
from testbuddy.diagnose import _environment, diagnose
from testbuddy.doctor import selenium_check, web_check
from testbuddy.drivers import DriverError
from testbuddy.drivers.web import WebDriver
from testbuddy.maestro import MaestroError, flow_to_plan
from testbuddy.plan import load_plan

ROOT = Path(__file__).resolve().parents[2]
WINDOWS, UNIX = ".venv\\Scripts\\python", ".venv/bin/python"
SYSTEMS = (("win32", WINDOWS), ("darwin", UNIX), ("linux", UNIX))


def on(platform, prefix="/home/someone/test-buddy/.venv"):
    return mock.patch.object(hints, "sys", types.SimpleNamespace(platform=platform, prefix=prefix))


def tip(message):
    [suggestion] = _environment(message)["suggestions"]
    return suggestion["text"]


class HintTests(unittest.TestCase):

    def test_python_and_variables_on_each_system(self):
        for platform, python in SYSTEMS:
            with self.subTest(platform), on(platform):
                self.assertEqual(hints.python(), python)
                self.assertEqual(hints.set_variable("TB_X"),
                                 '$env:TB_X = "..."' if platform == "win32" else 'export TB_X="..."')

    def test_outside_the_projects_venv_it_is_just_python(self):
        for platform, _ in SYSTEMS:                    # /opt/venv is the one in the Docker image
            with self.subTest(platform), on(platform, "/opt/venv"):
                self.assertEqual(hints.python(), "python")


class MessageTests(unittest.TestCase):

    def test_a_missing_browser_names_that_browser(self):
        for platform, python in SYSTEMS:
            for browser in ("chromium", "firefox", "webkit"):
                with self.subTest(platform=platform, browser=browser), on(platform):
                    found = _environment("Could not open the website http://127.0.0.1/: the browser is not installed: "
                                         f"in the Test Buddy folder run  {python} -m playwright install {browser}")
                    self.assertEqual(found["title"], "The test browser is not installed")
                    self.assertEqual(found["suggestions"], [
                        {"text": f"In the Test Buddy folder run:  {python} -m playwright install {browser}"}])

    def test_an_unnamed_browser_is_chromium(self):
        with on("linux"):
            self.assertTrue(tip("the browser is not installed").endswith(f"{UNIX} -m playwright install chromium"))

    @unittest.skipUnless(importlib.util.find_spec("playwright"), "Playwright is not installed")
    def test_the_driver_names_the_browser_and_the_detective_understands_it(self):
        """The real error of a browser that was never downloaded, through to the tip."""
        from playwright.sync_api import Error
        for browser, device, needed in (("chromium", "", "chromium"), ("firefox", "", "firefox"),
                                        ("chromium", "iPhone 15", "webkit")):
            with self.subTest(browser=browser, device=device), on("darwin"):
                pw = mock.MagicMock(devices={"iPhone 15": {"default_browser_type": "webkit", "viewport": {}}})
                getattr(pw, needed).launch.side_effect = Error("Executable doesn't exist at /somewhere")
                driver = WebDriver("http://127.0.0.1/", browser=browser, device=device)
                with mock.patch("playwright.sync_api.sync_playwright") as start, \
                        mock.patch("testbuddy.drivers.web.netpolicy.EgressProxy") as proxy, \
                        self.assertRaises(DriverError) as e:
                    proxy.return_value.url = "http://127.0.0.1:9"
                    start.return_value.start.return_value = pw
                    driver._start()
                self.assertIn("the browser is not installed: in the Test Buddy folder run  "
                              f"{UNIX} -m playwright install {needed}", str(e.exception))
                self.assertIn(f"{UNIX} -m playwright install {needed}", tip(str(e.exception)))

    def test_a_missing_playwright_is_installed_before_its_browser(self):
        for platform, python in SYSTEMS:
            for driver, browser in ((WebDriver("http://127.0.0.1/"), "chromium"),
                                    (WebDriver("http://127.0.0.1/", browser="firefox"), "firefox"),
                                    (WebDriver("http://127.0.0.1/", device="iPhone 15"), "webkit")):
                with self.subTest(platform=platform, browser=browser), on(platform):
                    with mock.patch.dict(sys.modules, {"playwright.sync_api": None}), self.assertRaises(DriverError) as e:
                        driver._start()
                    self.assertTrue(str(e.exception).startswith("Playwright is not installed: "))
                    self.assertEqual(tip(str(e.exception)), f"In the Test Buddy folder run:  {python} -m pip install "
                                     f"playwright  then  {python} -m playwright install {browser}")

    def test_a_variable_that_is_not_set(self):
        step = types.SimpleNamespace(number=1, status="FAILED", action="type", summary="Type", screenshot="", crash_log="",
                                     message="the environment variable TB_HINT is not set (it holds the value to type)")
        result = types.SimpleNamespace(status="FAILED", steps=[step], message="", folder="", app_package="", device={})
        for platform, _ in SYSTEMS:
            with self.subTest(platform), on(platform), mock.patch.dict("os.environ", {"TB_HINT": "hunter2-secret"}):
                found = diagnose(result)
                command = '$env:TB_HINT = "..."' if platform == "win32" else 'export TB_HINT="..."'
                self.assertEqual(found["suggestions"], [
                    {"text": f"In the terminal that starts Test Buddy:  {command}  then start it again."}])
                self.assertNotIn("hunter2-secret", str(found))

    def test_missing_packages(self):
        for platform, python in SYSTEMS:
            with self.subTest(platform), on(platform), mock.patch.dict(
                    sys.modules, {"playwright.sync_api": None, "selenium": None, "yaml": None}):
                self.assertIn(f"{python} -m pip install playwright  then  {python} -m playwright install chromium",
                              web_check()["detail"])
                self.assertIn(f"{python} -m pip install selenium", selenium_check()["detail"])
                with self.assertRaises(MaestroError) as maestro:
                    flow_to_plan("appId: x")
                self.assertIn(f"{python} -m pip install pyyaml", str(maestro.exception))
                with self.assertRaises(ImportError_) as api:
                    parse("openapi: 3.0.0")
                self.assertIn(f'{python} -m pip install -e "engine[maestro]"', str(api.exception))

    def test_the_cucumber_guide_has_both_forms(self):
        """The exported files may be used on another computer."""
        _, files = export_cucumber(load_plan(ROOT / "engine" / "examples" / "demo-cart.json"), load_style("plain"))
        guide = files["HOW-TO-RUN.md"]
        self.assertIn('```powershell\n$env:TB_DEMO_PASSWORD = "<the value>"\n```', guide)
        self.assertIn('```sh\nexport TB_DEMO_PASSWORD="<the value>"\n```', guide)


class NoWindowsOnlyTextTests(unittest.TestCase):

    def test_a_page_with_a_windows_command_has_the_other_form_too(self):
        """The page may be open on another computer than Test Buddy's, so it shows both."""
        checked = 0
        for page in (ROOT / "web" / "frontend" / "src").rglob("*.jsx"):
            text = page.read_text(encoding="utf-8")
            with self.subTest(page.name):
                names = set(re.findall(r"(?:\$env:|setx )([A-Z][A-Z_]+)", text))
                for name in names:
                    self.assertRegex(text, rf"export [^\n]*\b{name}=")
                if "Scripts" in text:
                    self.assertIn(UNIX, text)
                if "setx" in text:
                    self.assertIn("export", text)
                self.assertNotRegex(text, r"(?<![\w/\\])python -m|(?<!-m )pip install|C:\\")
            checked += len(names)
        self.assertGreater(checked, 8)

    def test_messages_name_the_right_python_and_quote_the_brackets(self):
        """Text in the code that people read, so not docstrings, and not export.py: its files run in people's own projects."""
        found = []
        for file in [*(ROOT / "engine" / "testbuddy").rglob("*.py"), *(ROOT / "web" / "backend" / "testbuddy_web").rglob("*.py")]:
            if file.name == "export.py":
                continue
            tree = ast.parse(file.read_text(encoding="utf-8"))
            docs = {id(n.value) for n in ast.walk(tree) if isinstance(n, ast.Expr)}
            for n in ast.walk(tree):
                if isinstance(n, ast.Constant) and isinstance(n.value, str) and id(n) not in docs and re.search(
                        r"\bpython3? -m|(?<!-m )pip install|(?<![\"\w])engine\[|\.venv\\Scripts\\python -m", n.value):
                    found.append(f"{file.name}:{n.lineno}: {n.value[:80]}")
        self.assertEqual(found, [])


if __name__ == "__main__":
    unittest.main()
