"""Stage 8: export plans as code, run tests in parallel, unique run folders.
The exported-code runs use the local Buddy Shop demo; website ones are skipped without Playwright's Chromium."""
import contextlib
import importlib.util
import io
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

from testbuddy.cli import main
from testbuddy.doctor import selenium_check, web_check
from testbuddy.export import FORMATS, ExportError, export_plan, formats_for
from testbuddy.plan import load_plan, plan_from_dict

EXAMPLES = Path(__file__).resolve().parents[1] / "examples"
BROWSER = web_check()["ok"] is True
CHROME = selenium_check()["ok"] is True and "Chrome" in selenium_check()["detail"]


def web(steps, url="http://127.0.0.1:1/demo-shop/"):
    return plan_from_dict({"name": "Odd \"name\" {x}", "platform": "web", "app": {"url": url}, "steps": steps})


class ExportTests(unittest.TestCase):
    def test_every_example_exports_to_every_fitting_format(self):
        count = 0
        for f in sorted(EXAMPLES.glob("*.json")):
            plan = load_plan(f)
            if all(s.action in ("check_accessibility", "check_speed", "load_test") for s in plan.steps):
                with self.assertRaises(ExportError, msg=f.name):            # only Test Buddy runs these
                    export_plan(plan, formats_for(plan.platform)[0]["id"])
                continue
            for fmt in formats_for(plan.platform):
                if fmt.get("styles"):
                    continue                    # the Cucumber zips: tested in test_stage14_5
                name, code = export_plan(plan, fmt["id"])
                self.assertTrue(name.endswith("." + fmt["ext"]))
                self.assertIn(plan.steps[0].summary(), code)
                if fmt["ext"] == "py":
                    compile(code, name, "exec")                       # valid Python
                elif fmt["ext"] == "java":
                    self.assertIn(f"public class {name[:-5]} ", code)
                else:
                    import yaml
                    self.assertEqual(len(list(yaml.safe_load_all(code))), 2)   # Maestro: config + commands
                count += 1
        self.assertGreaterEqual(count, 10)

    def test_wrong_or_unknown_format(self):
        plan = load_plan(EXAMPLES / "web-demo-cart.json")
        with self.assertRaises(ExportError) as e:
            export_plan(plan, "appium-java")
        self.assertIn("playwright-python", str(e.exception))
        with self.assertRaises(ExportError):
            export_plan(plan, "cobol")
        self.assertEqual({f["id"] for f in formats_for("api")}, {"api-python"})
        self.assertEqual(len(FORMATS), 11)             # Stage 14: two iPhone formats; 14.5: two Cucumber

    def test_secrets_stay_in_the_environment(self):
        os.environ["TB_EXPORT_SECRET"] = "s3cret-value-123"
        try:
            plan = web([{"action": "type", "target": "id=password", "value": "env:TB_EXPORT_SECRET"}])
            for fmt in ("playwright-python", "selenium-python", "selenium-java"):
                code = export_plan(plan, fmt)[1]
                self.assertIn('secret("TB_EXPORT_SECRET")', code)
                self.assertNotIn("s3cret-value-123", code)
            api = plan_from_dict({"name": "a", "platform": "api", "app": {"url": "http://x/"}, "steps": [
                {"action": "request", "target": "POST /login", "value": '{"password": "{{env:TB_EXPORT_SECRET}}"}'}]})
            code = export_plan(api, "api-python")[1]
            self.assertNotIn("s3cret-value-123", code)
            self.assertIn("TB_EXPORT_SECRET", code.split('"""')[1])         # named in the header
        finally:
            del os.environ["TB_EXPORT_SECRET"]

    def test_risky_steps_are_guarded(self):
        plan = web([{"action": "tap", "target": "id=placeOrderBtn"}, {"action": "tap", "target": "id=help"}])
        for fmt in ("playwright-python", "selenium-python", "selenium-java"):
            code = export_plan(plan, fmt)[1]
            self.assertEqual(code.count("// RISKY") + code.count("# RISKY"), 1, fmt)
            self.assertIn("TB_APPROVE_RISKY", code)

    def test_odd_text_in_locators_stays_valid(self):
        plan = web([{"action": "check", "target": 'text=Bob\'s "best" {deal}', "value": 'say "hi" {now}'},
                    {"action": "check_not_shown", "target": "css=a[title=\"x\"]"},
                    {"action": "press", "value": "Enter"}, {"action": "open", "value": "cart?x={y}"}])
        for fmt in ("playwright-python", "selenium-python"):
            name, code = export_plan(plan, fmt)
            compile(code, name, "exec")
        java = export_plan(plan, "selenium-java")[1]
        self.assertIn('"say \\"hi\\" {now}"', java)
        self.assertIn('new URL(new URL(driver.getCurrentUrl()), "cart?x={y}")', java)

    def test_cli_export(self):
        out = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, out, True)
        with contextlib.redirect_stdout(io.StringIO()) as text:
            self.assertEqual(main(["export", str(EXAMPLES / "api-demo-cart.json"), "--out", out]), 0)
            self.assertEqual(main(["export", str(EXAMPLES / "api-demo-cart.json"), "--out", out]), 3)   # no overwrite
            self.assertEqual(main(["export", str(EXAMPLES / "api-demo-cart.json"), "--out", out, "--force"]), 0)
            self.assertEqual(main(["export", str(EXAMPLES / "demo-cart.json"), "--to", "playwright-python",
                                   "--out", out]), 3)
        self.assertIn("already exists", text.getvalue())
        self.assertEqual([p.name for p in Path(out).iterdir()], ["test_api_log_in_and_add_a_backpack_to_the_cart.py"])


class ExportedPasswordCheckTests(unittest.TestCase):
    """Exported Selenium scripts switch off Chrome's breached-password check, and nothing else. No browser is started."""
    SETTING = "profile.password_manager_leak_detection"

    def setUp(self):
        self.plan = load_plan(EXAMPLES / "web-demo-cart.json")

    def python_options(self, browser, grid=""):
        """The options the exported Python script starts this browser with."""
        space = {"__name__": "exported"}
        exec(compile(export_plan(self.plan, "selenium-python")[1], "exported.py", "exec"), space)
        env = {k: v for k, v in os.environ.items() if k not in ("TB_GRID", "TB_HEADED")}
        env.update({"TB_BROWSER": browser, **({"TB_GRID": grid} if grid else {})})
        with mock.patch.dict(os.environ, env, clear=True), \
                mock.patch(f"selenium.webdriver.{'Remote' if grid else browser.capitalize()}") as launch:
            space["open_browser"]()
        launch.assert_called_once()
        return launch.call_args.kwargs["options"]

    @unittest.skipUnless(importlib.util.find_spec("selenium"), "Selenium is not installed")
    def test_python_chrome_has_only_this_setting(self):
        for grid in ("", "http://127.0.0.1:9"):
            opts = self.python_options("chrome", grid)
            self.assertEqual(opts.experimental_options, {"prefs": {self.SETTING: False}})
            self.assertEqual(opts.arguments, ["--headless=new"])           # as before: no profile, nothing else off

    @unittest.skipUnless(importlib.util.find_spec("selenium"), "Selenium is not installed")
    def test_python_edge_and_firefox_are_unchanged(self):
        edge, firefox = self.python_options("edge"), self.python_options("firefox")
        self.assertEqual((edge.experimental_options, edge.arguments), ({}, ["--headless=new"]))
        self.assertEqual(firefox.arguments, ["-headless"])
        self.assertNotIn("password_manager", str(firefox.to_capabilities()))

    def test_java_chrome_has_only_this_setting(self):
        code = export_plan(self.plan, "selenium-java")[1]
        self.assertEqual(code.count("import java.util.Map;"), 1)
        self.assertEqual(code.count("setExperimentalOption("), 1)
        self.assertEqual(code.count("password_manager"), 1)
        chrome = code.split("ChromeOptions o = new ChromeOptions();")[1].split("options = o;")[0]
        lines = [x.strip() for x in chrome.splitlines() if x.strip() and not x.strip().startswith("//")]
        self.assertEqual(lines, [f'o.setExperimentalOption("prefs", Map.of("{self.SETTING}", false));',
                                 'if (headless) o.addArguments("--headless=new");'])

    def test_other_exports_do_not_have_it(self):
        for f in sorted(EXAMPLES.glob("*.json")):
            plan = load_plan(f)
            for fmt in formats_for(plan.platform):
                if fmt["id"] in ("selenium-python", "selenium-java") or fmt.get("styles"):
                    continue
                with contextlib.suppress(ExportError):                     # checks only Test Buddy can run
                    self.assertNotIn(self.SETTING, export_plan(plan, fmt["id"])[1], f"{f.name} {fmt['id']}")


class ExportedCodeRunsTests(unittest.TestCase):
    """The exported files really run, and give the same results as Test Buddy."""

    @classmethod
    def setUpClass(cls):
        from testbuddy.demo_site import start
        cls.server, cls.url = start()
        cls.out = tempfile.mkdtemp()

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        shutil.rmtree(cls.out, ignore_errors=True)

    def run_export(self, example, fmt, **env):
        plan = load_plan(EXAMPLES / example)
        name, code = export_plan(plan, fmt)
        path = Path(self.out) / name
        path.write_text(code, encoding="utf-8")
        base = {k: v for k, v in os.environ.items() if k not in ("TB_APPROVE_RISKY", "TB_APPROVE_API_CHANGES")}
        base.update({"TB_WEB_PASSWORD": "buddy123", "TB_START_URL": self.url, "TB_BASE_URL": self.url + "api/", **env})
        return subprocess.run([sys.executable, "-I", str(path)], capture_output=True, text=True, env=base,
                              timeout=180)

    def test_api_export_passes_and_finds_the_bug(self):
        refused = self.run_export("api-demo-cart.json", "api-python")
        self.assertNotEqual(refused.returncode, 0)                       # its POST needs permission
        self.assertIn("TB_APPROVE_API_CHANGES", refused.stderr)
        good = self.run_export("api-demo-cart.json", "api-python", TB_APPROVE_API_CHANGES="yes")
        self.assertEqual(good.returncode, 0, good.stderr)
        self.assertIn("PASSED", good.stdout)
        bug = self.run_export("api-demo-quantity-bug.json", "api-python", TB_APPROVE_API_CHANGES="yes")
        self.assertNotEqual(bug.returncode, 0)
        self.assertIn("json=total is '24.5'", bug.stderr)

    def test_risky_api_step_is_not_sent_without_approval(self):
        plan = plan_from_dict({"name": "Checkout", "platform": "api", "app": {"url": self.url + "api/"}, "steps": [
            {"action": "request", "target": "POST /checkout", "value": "{}"}]})
        path = Path(self.out) / export_plan(plan, "api-python")[0]
        path.write_text(export_plan(plan, "api-python")[1], encoding="utf-8")
        env = {k: v for k, v in os.environ.items() if k != "TB_APPROVE_RISKY"}
        r = subprocess.run([sys.executable, "-I", str(path)], capture_output=True, text=True, env=env, timeout=60)
        self.assertNotEqual(r.returncode, 0)
        self.assertIn("RISKY step", r.stderr)
        self.assertIn("It was not run", r.stderr)

    @unittest.skipUnless(BROWSER, "Playwright with Chromium is not installed")
    def test_playwright_export_passes_and_finds_the_bug(self):
        good = self.run_export("web-demo-cart.json", "playwright-python")
        self.assertEqual(good.returncode, 0, good.stderr[-800:])
        bug = self.run_export("web-demo-broken-mug.json", "playwright-python")
        self.assertNotEqual(bug.returncode, 0)
        self.assertIn("testid=cart-count did not show", bug.stderr)

    @unittest.skipUnless(CHROME, "Selenium with Chrome is not available")
    def test_selenium_export_passes(self):
        good = self.run_export("web-demo-cart.json", "selenium-python", TB_BROWSER="chrome",
                               **({"TB_GRID": os.environ["TB_TEST_GRID"]} if os.environ.get("TB_TEST_GRID") else {}))
        self.assertEqual(good.returncode, 0, good.stderr[-800:])


class ParallelTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from testbuddy.demo_site import start
        cls.server, cls.url = start()

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()

    def setUp(self):
        self.out = tempfile.mkdtemp()

    def tearDown(self):
        shutil.rmtree(self.out, ignore_errors=True)

    def test_parallel_run_gives_the_same_results(self):
        junit = Path(self.out) / "junit.xml"
        copy = Path(self.out) / "copy-of-cart.json"                  # the same plan (same name) twice
        shutil.copy(EXAMPLES / "api-demo-cart.json", copy)
        runs = Path(self.out) / "runs"
        args = ["run", "--approve-api-changes", str(EXAMPLES / "api-demo-cart.json"), str(EXAMPLES / "api-demo-quantity-bug.json"),
                str(copy), "--server", self.url, "--out", str(runs), "--junit", str(junit), "--no-open"]
        os.environ["TB_WEB_PASSWORD"] = "buddy123"
        os.environ["TB_PLAN_VARIABLES"] = "TB_WEB_PASSWORD"
        try:
            with contextlib.redirect_stdout(io.StringIO()) as text:
                code = main(args + ["--parallel", "3"])
        finally:
            del os.environ["TB_WEB_PASSWORD"], os.environ["TB_PLAN_VARIABLES"]
        self.assertEqual(code, 1)                                    # the lamps bug fails
        out = text.getvalue()
        self.assertIn("Running up to 3 tests at the same time", out)
        self.assertIn("2 of 3 tests passed.", out)
        xml = junit.read_text(encoding="utf-8")
        self.assertEqual(xml.count("<testcase"), 3)
        folders = [p for p in runs.iterdir() if p.is_dir()]
        self.assertEqual(len(folders), 3)                            # the same plan twice: two folders
        for f in folders:
            self.assertTrue((f / "results.json").is_file())

    def test_same_plan_same_second_gets_its_own_folder(self):
        from testbuddy.drivers.fake import FakeDriver
        from testbuddy.runner import run_plan
        plan = plan_from_dict({"name": "same", "app": {"package": "x"}, "steps": [{"action": "check", "target": "id=a"}]})
        screen = {"start": "s", "screens": {"s": {"elements": [{"id": "a", "text": "A"}]}}}
        folders = {run_plan(plan, FakeDriver(screen), out_root=self.out, timeout=1).folder for _ in range(3)}
        self.assertEqual(len(folders), 3)

    def test_parallel_is_limited(self):
        with contextlib.redirect_stdout(io.StringIO()) as text:
            main(["run", "--approve-api-changes", str(EXAMPLES / "api-demo-cart.json"), "--server", self.url, "--out", self.out,
                  "--parallel", "50", "--no-open"])
        self.assertIn("Running up to 8 tests", text.getvalue())


if __name__ == "__main__":
    unittest.main()
