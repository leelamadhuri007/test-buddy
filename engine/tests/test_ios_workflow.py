"""The iphone-simulator check: what .github/workflows/ios.yml promises, and ios_ready.py, its "is the iPhone ready?" step.

There is no Mac here: a small fake stands in for Apple's simctl, and drivers.fake_xcuitest for Appium. This proves what
ios_ready.py does with their answers and that the workflow keeps its promises, not that a real simulator starts."""
import contextlib
import io
import json
import os
import plistlib
import re
import socket
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from testbuddy.drivers.fake_xcuitest import FakeXCUITestServer

sys.path.insert(0, str(Path(__file__).parent))
import ios_ready  # noqa: E402

ROOT = Path(__file__).resolve().parents[2]
UDID = "6BB964B5-D0D5-4AEB-AFAE-2F834031F90B"
SETTINGS = {"start": "main", "bundle_id": "com.apple.Preferences", "screens": {"main": {"elements": []}}}
DEMO_ID = "com.saucelabs.mydemo.app.ios"
DEMO = dict(SETTINGS, bundle_id=DEMO_ID)
LOOKUP_ERROR = f"Unknown device or simulator UDID: '{UDID}'"

# Answers like "xcrun simctl list devices -j": the n-th call gives the n-th line of answers.txt (then the last one again)
FAKE_SIMCTL = """
import json, pathlib, sys, time
here = pathlib.Path(__file__).parent
calls = here / "calls.txt"
n = len(calls.read_text().splitlines()) if calls.exists() else 0
with calls.open("a") as f:
    f.write(" ".join(sys.argv[1:]) + "\\n")
answers = (here / "answers.txt").read_text().splitlines()
answer = json.loads(answers[min(n, len(answers) - 1)])
time.sleep(answer.get("sleep", 0))
print(answer.get("out", ""))
print(answer.get("err", ""), file=sys.stderr)
sys.exit(answer.get("code", 0))
"""


def simulators(state: str, udid: str = UDID) -> dict:
    return {"out": json.dumps({"devices": {"com.apple.CoreSimulator.SimRuntime.iOS-26-5": [
        {"udid": udid, "name": "iPhone 17 Pro", "state": state}]}})}


class ReadyTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.folder = Path(folder.name)
        (self.folder / "simctl.py").write_text(FAKE_SIMCTL, encoding="utf-8")
        self.mac_says(simulators("Booted"))
        self.waits = []
        self.between_tries = lambda: None
        for name, value in (("SIMCTL", [sys.executable, str(self.folder / "simctl.py")]),
                            ("wait", self._wait)):
            patch = mock.patch.object(ios_ready, name, value)
            patch.start()
            self.addCleanup(patch.stop)

    def _wait(self, seconds):
        self.waits.append(seconds)
        self.between_tries()

    def mac_says(self, *answers):
        (self.folder / "answers.txt").write_text("\n".join(json.dumps(a) for a in answers), encoding="utf-8")

    def ready(self, url, *app):
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            code = ios_ready.main([url, UDID, *app])
        return code, out.getvalue()

    def demo_app(self, info=None) -> str:
        """A simulator build like the demo app's: a .app folder whose binary Info.plist names the app."""
        app = self.folder / "My Demo App.app"
        app.mkdir()
        if info is not False:
            (app / "Info.plist").write_bytes(plistlib.dumps(
                {"CFBundleIdentifier": DEMO_ID} if info is None else info, fmt=plistlib.FMT_BINARY))
        return str(app)

    def mac_calls(self):
        return (self.folder / "calls.txt").read_text().splitlines()

    @staticmethod
    def sessions(phone):
        return [(method, path) for method, path, _ in phone.calls if path in ("/session", "/session/ios-1")]

    def test_ready_at_once(self):
        with FakeXCUITestServer(SETTINGS) as (url, phone):
            code, out = self.ready(url)
        self.assertEqual(code, 0, out)
        self.assertIn("READY after 1 of 3 tries", out)
        self.assertEqual(self.waits, [])
        self.assertEqual(self.sessions(phone), [("POST", "/session"), ("DELETE", "/session/ios-1")])
        self.assertEqual((self.folder / "calls.txt").read_text().splitlines(), ["list devices -j"])
        self.assertEqual(phone.session_caps["appium:udid"], UDID)
        self.assertEqual(phone.session_caps["appium:bundleId"], "com.apple.Preferences")
        self.assertNotIn("appium:app", phone.session_caps)           # the demo app is left to the plans

    def test_ready_on_the_third_try_and_every_error_is_shown(self):
        with FakeXCUITestServer(dict(SETTINGS, refuse=LOOKUP_ERROR)) as (url, phone):
            def recover():
                if len(self.waits) == 2:
                    del phone.app["refuse"]
            self.between_tries = recover
            code, out = self.ready(url)
        self.assertEqual(code, 0, out)
        self.assertIn("READY after 3 of 3 tries", out)
        self.assertEqual(out.count(LOOKUP_ERROR), 2)
        self.assertEqual(out.count("::warning"), 2)                  # also shown on the run's page, though it passed
        self.assertEqual(len(self.sessions(phone)), 4)

    def test_never_ready(self):
        with FakeXCUITestServer(dict(SETTINGS, refuse=LOOKUP_ERROR)) as (url, phone):
            code, out = self.ready(url)
        self.assertEqual(code, 1)
        self.assertEqual(self.sessions(phone), [("POST", "/session")] * 3)
        self.assertEqual(out.count(LOOKUP_ERROR), 4)                 # each try, and again as the reason at the end
        self.assertIn("::error", out)
        self.assertNotIn("READY after", out)

    def test_the_macs_own_lookup_error_is_shown(self):
        """Appium hides why its lookup failed; this asks the Mac itself and repeats what it says."""
        self.mac_says({"code": 72, "err": "CoreSimulatorService connection became invalid"}, {"out": "not json"},
                      simulators("Booted", udid="another"))
        with FakeXCUITestServer(SETTINGS) as (url, phone):
            code, out = self.ready(url)
        self.assertEqual(code, 1)
        self.assertIn("exit code 72", out)
        self.assertIn("CoreSimulatorService connection became invalid", out)
        self.assertIn("not json", out)
        self.assertIn(f"does not list the simulator {UDID}", out)
        self.assertEqual(phone.calls, [])                            # Appium is not asked for a simulator that is not there

    def test_a_simulator_that_is_not_started_is_not_ready(self):
        self.mac_says(simulators("Shutdown"), simulators("Booting"), simulators("Booted"))
        with FakeXCUITestServer(SETTINGS) as (url, _):
            code, out = self.ready(url)
        self.assertEqual(code, 0, out)
        self.assertIn("is Shutdown, not Booted", out)
        self.assertIn("is Booting, not Booted", out)
        self.assertIn("READY after 3 of 3 tries", out)

    def test_a_lookup_without_an_answer_is_shown(self):
        self.mac_says(dict(simulators("Booted"), sleep=30))
        with mock.patch.object(ios_ready, "LOOKUP_LIMIT", 0.5), FakeXCUITestServer(SETTINGS) as (url, _):
            code, out = self.ready(url)
        self.assertEqual(code, 1)
        self.assertEqual(out.count("::warning"), 3)
        self.assertIn("no answer within 0.5 seconds", out)

    def test_an_app_that_did_not_open_is_not_ready(self):
        with FakeXCUITestServer(SETTINGS) as (url, phone):
            phone.running = False
            code, out = self.ready(url)
        self.assertEqual(code, 1)
        self.assertIn("the Settings app is not open", out)
        self.assertEqual(self.sessions(phone), [("POST", "/session"), ("DELETE", "/session/ios-1")] * 3)

    def test_no_second_try_while_appium_is_still_busy(self):
        """Appium goes on with a session nobody waits for, and a second one on the same iPhone would get in its way."""
        listener = socket.socket()
        self.addCleanup(listener.close)
        listener.bind(("127.0.0.1", 0))
        listener.listen(1)                                           # accepts, never answers
        with mock.patch.object(ios_ready, "SESSION_LIMIT", 0.5):
            code, out = self.ready(f"http://127.0.0.1:{listener.getsockname()[1]}")
        self.assertEqual(code, 1)
        self.assertEqual(self.waits, [])
        self.assertIn("Not trying again", out)

    def test_no_second_try_when_the_session_cannot_be_closed(self):
        with FakeXCUITestServer(SETTINGS) as (url, phone):
            def stuck(handler):
                handler._error("unknown error", "the session is stuck", 500)
            phone.running = False
            with mock.patch("testbuddy.drivers.fake_xcuitest._Handler.do_DELETE", stuck):
                code, out = self.ready(url)
        self.assertEqual(code, 1)
        self.assertIn("the Settings app is not open", out)           # the first problem is not lost
        self.assertEqual(self.waits, [])
        self.assertIn("the session is stuck", out)
        self.assertIn("Not trying again", out)

    def test_no_new_try_when_the_time_is_up(self):
        with mock.patch.object(ios_ready, "LAST_TRY_STARTS_BEFORE", 0), \
                FakeXCUITestServer(dict(SETTINGS, refuse=LOOKUP_ERROR)) as (url, phone):
            code, out = self.ready(url)
        self.assertEqual(code, 1)
        self.assertEqual(len(self.sessions(phone)), 1)
        self.assertIn("no time for another try", out)

    def test_appium_that_is_not_running(self):
        with socket.socket() as s:
            s.bind(("127.0.0.1", 0))
            url = f"http://127.0.0.1:{s.getsockname()[1]}"
        code, out = self.ready(url)
        self.assertEqual(code, 1)
        self.assertEqual(out.count("::warning"), 3)
        self.assertIn("cannot reach Appium", out)

    def test_a_message_of_several_lines_stays_one_github_message(self):
        self.mac_says({"code": 1, "err": "first line\nsecond line 100%"})
        code, out = self.ready("http://127.0.0.1:9")
        self.assertEqual(code, 1)
        self.assertIn("first line%0Asecond line 100%25", out)

    def test_the_demo_app_is_installed_and_opened(self):
        """CI gives the demo app: its slow first launch then happens here, where it may be tried again."""
        app = self.demo_app()
        with FakeXCUITestServer(DEMO) as (url, phone):
            code, out = self.ready(url, app)
        self.assertEqual(code, 0, out)
        self.assertIn("READY after 1 of 3 tries", out)
        self.assertEqual(self.mac_calls(), ["list devices -j", f"install {UDID} {app}"])
        self.assertIn("The Mac installed the app", out)
        self.assertEqual(phone.session_caps["appium:bundleId"], DEMO_ID)   # read from the app, not Settings
        self.assertEqual(phone.session_caps["appium:udid"], UDID)
        self.assertNotIn("appium:app", phone.session_caps)
        query = [body for method, path, body in phone.calls if path.endswith("/execute/sync")]
        self.assertEqual([q["args"] for q in query], [[{"bundleId": DEMO_ID}]])
        self.assertIn(f"Appium opened the app {DEMO_ID} and closed the session", out)
        self.assertEqual(self.sessions(phone), [("POST", "/session"), ("DELETE", "/session/ios-1")])

    def test_a_failed_install_is_tried_again(self):
        app = self.demo_app()
        self.mac_says(simulators("Booted"), {"code": 1, "err": "Failed to install the app"}, simulators("Booted"))
        with FakeXCUITestServer(DEMO) as (url, phone):
            code, out = self.ready(url, app)
        self.assertEqual(code, 0, out)
        self.assertIn("READY after 2 of 3 tries", out)
        self.assertIn("simctl could not install the app, exit code 1: Failed to install the app", out)
        self.assertEqual(out.count("::warning"), 1)
        self.assertEqual(self.sessions(phone), [("POST", "/session"), ("DELETE", "/session/ios-1")])  # only after it

    def test_an_install_without_an_answer_is_shown(self):
        app = self.demo_app()
        self.mac_says(simulators("Booted"), dict(simulators("Booted"), sleep=30))
        with mock.patch.object(ios_ready, "INSTALL_LIMIT", 0.5), FakeXCUITestServer(DEMO) as (url, phone):
            code, out = self.ready(url, app)
        self.assertEqual(code, 1)
        self.assertIn("did not install the app within 0.5 seconds", out)
        self.assertEqual(phone.calls, [])

    def test_a_demo_app_that_did_not_open_is_not_ready(self):
        app = self.demo_app()
        with FakeXCUITestServer(DEMO) as (url, phone):
            phone.running = False
            code, out = self.ready(url, app)
        self.assertEqual(code, 1)
        self.assertIn(f"the app {DEMO_ID} is not open", out)
        self.assertEqual(self.mac_calls().count(f"install {UDID} {app}"), 3)

    def test_an_app_that_cannot_be_used_stops_at_once(self):
        """Trying again cannot fix a wrong path or an app without an id: one clear error, nothing tried."""
        for info, says in ((False, "there is no app at"), ({"CFBundleName": "My Demo App"}, "names no app id")):
            with self.subTest(says=says):
                folder = tempfile.TemporaryDirectory()
                self.addCleanup(folder.cleanup)
                self.folder = Path(folder.name)
                (self.folder / "simctl.py").write_text(FAKE_SIMCTL, encoding="utf-8")
                self.mac_says(simulators("Booted"))
                app = self.demo_app(info)
                with mock.patch.object(ios_ready, "SIMCTL", [sys.executable, str(self.folder / "simctl.py")]), \
                        FakeXCUITestServer(DEMO) as (url, phone):
                    code, out = self.ready(url, app)
                self.assertEqual(code, 1)
                self.assertIn(says, out)
                self.assertEqual(out.count("::error"), 1)
                self.assertIn("The simulator was not tried", out)
                self.assertNotIn("Try 1", out)
                self.assertEqual(phone.calls, [])
                self.assertFalse((self.folder / "calls.txt").exists())
                self.assertEqual(self.waits, [])

    def test_an_unreadable_info_plist_stops_at_once(self):
        app = self.demo_app(False)
        (Path(app) / "Info.plist").write_bytes(b"not a plist")
        with FakeXCUITestServer(DEMO) as (url, phone):
            code, out = self.ready(url, app)
        self.assertEqual(code, 1)
        self.assertIn("cannot read", out)
        self.assertEqual(phone.calls, [])

    def test_wrong_use_is_an_error(self):
        for args in ([], ["http://127.0.0.1:4723"], ["http://127.0.0.1:4723", ""], ["http://127.0.0.1:4723", UDID, ""],
                     ["http://127.0.0.1:4723", UDID, "My Demo App.app", "more"]):
            with self.assertRaises(SystemExit) as e:
                ios_ready.main(args)
            self.assertNotIn(e.exception.code, (0, None))


class WorkflowTests(unittest.TestCase):
    def setUp(self):
        self.text = (ROOT / ".github" / "workflows" / "ios.yml").read_text(encoding="utf-8")
        steps = re.split(r"(?m)^      - ", self.text.partition("\n    steps:\n")[2])[1:]
        self.steps = {s.partition("\n")[0].removeprefix("name: "): s for s in steps}
        # what is run, without the comments
        self.code = "\n".join(re.sub(r"(^|\s)#.*", "", line) for line in self.text.splitlines())

    def step(self, words: str) -> str:
        found = [text for name, text in self.steps.items() if words in name]
        self.assertEqual(len(found), 1, f"{words}: {list(self.steps)}")
        return found[0]

    def limit(self, step: str) -> int:
        return int(re.search(r"(?m)^        timeout-minutes: (\d+)$", step).group(1))

    def test_the_order_of_the_steps(self):
        names = [n for n in self.steps if not n.startswith("uses: ")]
        self.assertEqual(names, [
            "Install Test Buddy, Appium and its iPhone driver", "Download the demo app (simulator build)",
            "Choose an iPhone simulator", "Build WebDriverAgent, Appium's helper app", "Start the iPhone simulator",
            "Start Appium", "Check the setup", "Check that the iPhone is ready", "Run the iPhone plans",
            "Collect diagnostics after a failure", "Keep the results"])

    def test_the_versions_are_pinned(self):
        install = self.step("Install Test Buddy")
        for name, version in (("APPIUM_VERSION", "4.1.0"), ("XCUITEST_DRIVER_VERSION", "13.10.0")):
            self.assertRegex(self.text, rf'(?m)^  {name}: "{re.escape(version)}"')
        self.assertIn('npm install -g "appium@$APPIUM_VERSION"\n', install)
        self.assertIn('appium driver install "xcuitest@$XCUITEST_DRIVER_VERSION"\n', install)
        self.assertEqual(self.code.count("npm install"), 1)
        self.assertEqual(self.code.count("appium driver install"), 1)
        self.assertNotIn("driver update", self.code)

    def test_the_helper_app_is_built_once_before_the_simulator_starts(self):
        build = self.step("Build WebDriverAgent")
        self.assertIn('appium driver run xcuitest build-wda --name "$TB_IOS_DEVICE" --sdk "$TB_IOS_VERSION"\n', build)
        self.assertEqual(self.code.count("build-wda"), 1)
        before = self.code.partition("build-wda")[0]
        self.assertNotIn("simctl boot", before)
        self.assertIn('"TB_IOS_DEVICE=', before)

    def test_the_simulator_is_started_once_and_appium_keeps_it(self):
        start = self.step("Start the iPhone simulator")
        self.assertIn('xcrun simctl boot "$TB_UDID"\n', start)
        self.assertIn('xcrun simctl bootstatus "$TB_UDID" -b\n', start)
        self.assertEqual(self.code.count("simctl boot "), 1)
        caps = re.search(r"--default-capabilities '([^']*)'", self.step("Start Appium")).group(1)
        self.assertEqual(json.loads(caps), {"appium:isHeadless": True, "appium:usePrebuiltWDA": True,
                                            "appium:showXcodeLog": True})

    def test_a_mac_without_an_iphone_simulator_says_so(self):
        self.assertIn('sys.exit("The Mac lists no iPhone simulator")\n', self.step("Choose an iPhone simulator"))

    def test_an_appium_that_does_not_answer_fails_its_step(self):
        self.assertRegex(self.step("Start Appium"), r"until curl -sf --max-time \d+ http://127\.0\.0\.1:4723/status; do\n"
                                                    r" +if \(\( SECONDS > 360 \)\); then\n(?: +.*\n)*? +exit 1\n")

    def test_the_readiness_check_comes_before_the_plans(self):
        self.assertIn('run: python tests/ios_ready.py http://127.0.0.1:4723 "$TB_UDID" "$TB_APP"\n', self.step("is ready"))
        self.assertEqual(self.code.count("ios_ready.py http"), 1)

    def test_the_readiness_check_opens_the_app_the_plans_test(self):
        """The demo app's slow first launch happens in the check (3 tries), not in a plan (1 run)."""
        ready, plans = self.step("is ready"), self.step("Run the iPhone plans")
        self.assertIn('"$TB_APP"', ready)
        self.assertIn('--app "$TB_APP"', plans)
        self.assertNotIn("Settings", ready)

    def test_each_plan_runs_exactly_once(self):
        plans = self.step("Run the iPhone plans")
        self.assertEqual(len(re.findall(r"python -m testbuddy run\b", self.code)), 1)
        for plan in ("examples/ios-demo-navigation.json", "examples/ios-demo-cart.json"):
            self.assertEqual(plans.count(plan), 1)
            self.assertEqual(self.code.count(plan), 1)
        self.assertNotRegex(plans, r"\b(for|while|until|retry|retries|rerun)\b")

    def test_the_plans_wait_long_enough_for_the_app_to_load(self):
        """Each plan restarts the app; on a slow Mac its loading screen stayed up over 30 s (15 December 2026)."""
        plans = self.step("Run the iPhone plans")
        self.assertEqual(re.findall(r"--timeout (\d+)", self.code), ["60"])
        self.assertIn("--timeout 60 --no-open", plans)

    def test_no_failure_is_hidden(self):
        allowed = self.step("Check the setup")
        self.assertIn("run: python -m testbuddy doctor", allowed)
        self.assertEqual(self.code.count("continue-on-error"), 1)
        self.assertIn("continue-on-error: true", allowed)
        self.assertNotRegex(self.code, r"\|\| *(true|:|echo)|set \+e|exit 0")
        self.assertEqual(re.findall(r"(?m)^\s+if: (.*)$", self.code), ["failure()", "always()"])
        self.assertIn("if: failure()", self.step("Collect diagnostics"))
        self.assertIn("if: always()", self.step("Keep the results"))

    def test_diagnostics_are_collected_only_after_a_failure(self):
        """Evidence for a failed check (what WebDriverAgent did), gathered by a step that cannot change the result."""
        step = self.step("Collect diagnostics")
        self.assertIn("        if: failure()\n", step)
        self.assertEqual(self.limit(step), 5)
        self.assertNotIn("continue-on-error", step)
        # only this step runs without bash -e, so that one failing command does not stop the others
        self.assertEqual(re.findall(r"(?m)^        shell: (.*)$", self.text), ["bash {0}"])
        self.assertIn("        shell: bash {0}\n", step)
        self.assertIn('if (( code )); then echo "(exit code $code)" >> "$OUT/$1"; fi\n', step)
        for evidence in ('log show --last 20m', 'process CONTAINS "WebDriverAgent"', "ps -axo", "lsof -nP -iTCP:8100",
                         "Library/Logs/DiagnosticReports", "*/WebDriverAgent-*/Logs/Test"):
            self.assertIn(evidence, step)
        self.assertNotRegex(re.sub(r"(^|\s)#.*", "", step), r"\bexit\b(?! code)")   # it never ends the job itself

    def test_the_diagnostics_are_kept(self):
        names = list(self.steps)
        self.assertEqual(names.index("Collect diagnostics after a failure") + 1, names.index("Keep the results"))
        self.assertIn('OUT="$RUNNER_TEMP/ios-diagnostics"\n', self.step("Collect diagnostics"))
        self.assertIn("            ${{ runner.temp }}/ios-diagnostics/\n", self.step("Keep the results"))

    def test_the_time_limits(self):
        self.assertEqual(re.findall(r"(?m)^    timeout-minutes: (\d+)$", self.text), ["60"])
        for name, text in self.steps.items():
            if not name.startswith("uses: "):
                self.assertLess(self.limit(text), 60, name)
        slowest = (ios_ready.LAST_TRY_STARTS_BEFORE + ios_ready.LOOKUP_LIMIT + ios_ready.INSTALL_LIMIT
                   + ios_ready.SESSION_LIMIT + 2 * ios_ready.CALL_LIMIT)
        self.assertLess(slowest, 60 * self.limit(self.step("is ready")))       # it ends by itself, and says why
        self.assertLess(ios_ready.WDA_LIMIT + ios_ready.LOOKUP_LIMIT, ios_ready.SESSION_LIMIT)

    def test_a_change_of_the_readiness_check_runs_it(self):
        self.assertEqual(self.text.count('      - "engine/tests/ios_ready.py"\n'), 2)

    def test_the_check_stays_optional(self):
        guide = (ROOT / "docs" / "branch-protection.md").read_text(encoding="utf-8")
        self.assertIn("Why `iphone-simulator` is not required:", guide)
        self.assertEqual(re.findall(r"(?m)^  ([a-z-]+):$", self.text.partition("\njobs:\n")[2]), ["iphone-simulator"])
        self.assertEqual(re.findall(r'"context": "([^"]*)"', guide), ["tests", "dependency-audit", "demo-plans"])
        self.assertIn("    paths:\n", self.text)                     # why it cannot be required

    def test_only_a_run_started_by_hand_can_use_another_mac(self):
        """macos-26 (Apple chip) is an experiment: pull requests and pushes keep the Intel Mac and the check's name."""
        triggers = self.text.partition("\non:\n")[2].partition("\npermissions:\n")[0]
        self.assertEqual(re.findall(r"(?m)^  ([a-z_]+):$", triggers), ["pull_request", "push", "workflow_dispatch"])
        automatic, _, by_hand = triggers.partition("  workflow_dispatch:\n")
        self.assertNotIn("inputs:", automatic)
        self.assertIn("        type: choice\n        default: macos-26-intel\n", by_hand)
        self.assertEqual(re.findall(r"(?m)^          - (.*)$", by_hand), ["macos-26-intel", "macos-26"])
        # without inputs, both fall back to what stands after ||
        self.assertEqual(re.findall(r"(?m)^    runs-on: (.*)$", self.text), ["${{ inputs.runner || 'macos-26-intel' }}"])
        self.assertEqual(re.findall(r"(?m)^    name: (.*)$", self.text), [
            "${{ inputs.runner && format('iphone-simulator ({0})', inputs.runner) || 'iphone-simulator' }}"])

    def test_the_actions_are_pinned(self):
        used = re.findall(r"uses: (.*)", self.text)
        self.assertEqual(len(used), 4)
        for action in used:
            self.assertRegex(action, r"^actions/[a-z-]+@[0-9a-f]{40}  # v\d+\.\d+\.\d+$")


if __name__ == "__main__":
    unittest.main()
