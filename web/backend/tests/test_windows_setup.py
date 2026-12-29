r"""web/setup.ps1, the Windows setup, and what it does when something is missing, too old or broken. From web/backend:

    ..\..\.venv\Scripts\python -m unittest discover -s tests -p "test_windows_setup.py" -v

Nothing is downloaded and this repository's own .venv and node_modules are never touched: each test copies the script into
a new temporary folder and runs it there, the documented way, with only fake programs on the PATH. python, node and npm
are all one small fake, compiled here, that writes down how it was called and gives the answer the test chose. One test
also makes a real, temporary .venv, to ask a real pip. Those tests need Windows; the checks of the script's text, of the
guide and of the GitHub workflow that runs the real setup (.github/workflows/windows.yml) run everywhere.
"""
import importlib.util
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
SETUP = ROOT / "web" / "setup.ps1"
FRONTEND = ROOT / "web" / "frontend"

# Writes "program <tab> folder it ran in <tab> arguments" to FAKE_LOG. The first line of FAKE_RULES whose text is in
# "program arguments" gives the exit code and the output; no such line: exit code 0, no output.
FAKE = r"""
using System; using System.IO;
class Fake {
    static int Main(string[] args) {
        string me = System.Reflection.Assembly.GetExecutingAssembly().Location, said = string.Join(" ", args);
        File.AppendAllText(Environment.GetEnvironmentVariable("FAKE_LOG"),
                           me + "\t" + Environment.CurrentDirectory + "\t" + said + "\n");
        int code = 0;
        foreach (string line in File.ReadAllLines(Environment.GetEnvironmentVariable("FAKE_RULES"))) {
            string[] rule = line.Split('|');
            if ((me + " " + said).Contains(rule[0])) {
                code = int.Parse(rule[1]);
                if (rule[2] != "") Console.WriteLine(rule[2]);
                break;
            }
        }
        if (code == 0 && said.StartsWith("-m venv ")) {          // like the real one: makes a python.exe
            string scripts = Path.Combine(args[2], "Scripts");
            Directory.CreateDirectory(scripts);
            File.Copy(me, Path.Combine(scripts, "python.exe"));
        }
        return code;
    }
}
"""


class SetupTextTests(unittest.TestCase):
    """What can be checked on every computer."""

    def setUp(self):
        self.text = SETUP.read_text(encoding="utf-8")

    def test_the_web_packages_come_from_the_lockfile(self):
        self.assertIn("npm ci ", self.text)
        self.assertNotIn("npm install", self.text)

    def test_the_script_asks_the_question_that_is_tested_here(self):
        self.assertIn(f"& $venvPython {PIP_CHECK} |", self.text)

    def test_the_guide_explains_the_folder_names_powershell_cannot_open(self):
        guide = (ROOT / "web" / "README.md").read_text(encoding="utf-8")
        for words in ("The specified wildcard character pattern is not valid", "`[QA-2026]`", "`QA-2026`"):
            self.assertIn(words, guide)

    def test_the_node_versions_are_the_ones_the_build_tools_support(self):
        """If this fails after an update of the web packages: change the check in setup.ps1 and web/README.md too."""
        packages = json.loads((FRONTEND / "package-lock.json").read_text(encoding="utf-8"))["packages"]
        for name in ("vite", "@vitejs/plugin-react"):
            self.assertEqual(packages[f"node_modules/{name}"]["engines"]["node"], "^20.19.0 || >=22.12.0", name)
        self.assertIn("^20.19.0 || >=22.12.0", self.text)

    def test_the_guide_names_the_same_versions(self):
        guide = (ROOT / "web" / "README.md").read_text(encoding="utf-8")
        for words in ("Python 3.11 or newer", "20.19", "22.12"):
            self.assertIn(words, guide)
        self.assertNotIn("Node.js 20+", guide + self.text)

    def test_the_script_is_plain_ascii(self):
        self.assertTrue(self.text.isascii(), "Windows PowerShell 5.1 misreads other characters in a file without a BOM")


class WorkflowTests(unittest.TestCase):
    """.github/workflows/windows.yml, the real setup on GitHub: it cannot pass by accident, and stays apart from the
    checks that main requires."""
    CHECKS = ("windows-python-312", "windows-python-311", "windows-browsers", "windows-engine")

    def setUp(self):
        folder = ROOT / ".github" / "workflows"
        self.text = (folder / "windows.yml").read_text(encoding="utf-8")
        self.linux = (folder / "test-buddy.yml").read_text(encoding="utf-8")
        self.jobs = dict(re.findall(r"(?ms)^  ([a-z-]+):\n(.*?)(?=^  \S|\Z)", self.text.partition("\njobs:\n")[2]))

    def test_only_the_pinned_actions_of_the_other_workflow(self):
        used = re.findall(r"uses: (.*)", self.text)
        self.assertEqual(len(used), self.text.count("uses:"))
        for action in used:
            self.assertRegex(action, r"^actions/[a-z-]+@[0-9a-f]{40}  # v\d+\.\d+\.\d+$")
            self.assertIn(f"uses: {action}\n", self.linux)

    def test_the_machine_and_both_pythons(self):
        self.assertEqual(re.findall(r"runs-on: (\S+)", self.text), ["windows-2025"] * 3)
        self.assertEqual(re.findall(r"check: (\S+), python: \"(\S+)\"", self.text),
                         [("windows-python-312", "3.12"), ("windows-python-311", "3.11")])
        self.assertEqual(self.text.count("permissions:"), 1)
        self.assertIn("\npermissions:\n  contents: read\n\n", self.text)

    def test_the_real_setup_runs_with_the_command_of_the_guide(self):
        command = "powershell -ExecutionPolicy Bypass -File web\\setup.ps1"
        self.assertIn(f"\n{command}\n", (ROOT / "web" / "README.md").read_text(encoding="utf-8"))
        self.assertEqual(self.text.count(f"        shell: cmd\n        run: {command}\n"), 2)
        check = r"run: .venv\Scripts\python web\backend\tests\check_windows_setup.py --python ${{ matrix.python }}"
        self.assertEqual(self.text.count(check), 2)

    def test_no_problem_is_hidden_or_tried_again(self):
        for words in ("continue-on-error", "|| true", "SilentlyContinue", "|| exit 0", "retry"):
            self.assertNotIn(words, self.text)
        self.assertEqual(re.findall(r"if: (.*)", self.text), ["matrix.again"] * 2)          # only the second setup

    def test_the_engine_tests_it_runs(self):
        """The whole engine suite runs in its own check, without the flaky test_selenium_export_passes."""
        self.assertEqual(re.findall(r"offline_guard\.py ?(.*)", self.text), ["test_security.py", ""])
        self.assertEqual(re.findall(r"no_skips\.py (.*)", self.text),
                         ["12 test_web.py SeleniumEdgeRunTests SeleniumFirefoxRunTests"])
        self.assertEqual(re.findall(r"full_suite\.py ?(.*)", self.text), ["499"])
        self.assertNotIn("unittest", self.text)                  # it calls skipped tests a success

    def test_the_browser_tests_get_the_chromium_they_need(self):
        """They are skipped without Playwright's Chromium, also the ones in Edge and Firefox."""
        self.assertEqual(re.findall(r"run: (python .*)", self.jobs["windows-browsers"]), [
            "python requirements/install.py web --quiet",
            "python -m playwright install chromium",
            r"python tests\no_skips.py 12 test_web.py SeleniumEdgeRunTests SeleniumFirefoxRunTests"])

    def test_the_whole_engine_suite_gets_everything_it_needs(self):
        """Every browser, its driver, and the Java packages: without one of them, tests would be skipped."""
        job = self.jobs["windows-engine"]
        self.assertIn('python-version: "3.12"\n', job)
        commands = ["python requirements/install.py ci --quiet", "python -m playwright install chromium firefox webkit",
                    "python requirements/download.py maven-cache ~/.m2/repository", r"python tests\full_suite.py 499"]
        self.assertEqual(re.findall(r"run: (python .*)", job), commands)
        for variable, driver in (("SE_CHROMEDRIVER", r"ChromeDriver\chromedriver.exe"),
                                 ("SE_EDGEDRIVER", r"EdgeDriver\msedgedriver.exe"),
                                 ("SE_GECKODRIVER", r"GeckoDriver\geckodriver.exe")):
            self.assertIn(f"          {variable}: C:\\SeleniumWebDrivers\\{driver}\n", job)
            self.assertIn(f'"C:\\SeleniumWebDrivers\\{driver}"', job)                      # looked for before the tests

    def test_the_maven_files_are_kept_and_checked_before_maven_runs(self):
        job = self.jobs["windows-engine"]
        self.assertEqual(self.text.count("uses: actions/cache@"), 1)
        cache = job[job.index("uses: actions/cache@"):].partition("      - ")[0]
        self.assertEqual(cache.partition("with:\n")[2], (
            "          path: ~/.m2/repository\n"                                             # Maven's files only
            "          key: maven-engine-${{ runner.os }}-${{ hashFiles('engine/tests/cucumber-check/pom.xml') }}\n"
            "          restore-keys: maven-engine-${{ runner.os }}-\n"))
        self.assertTrue((ROOT / "engine" / "tests" / "cucumber-check" / "pom.xml").is_file())
        self.assertNotIn("maven-engine-", self.linux)
        self.assertNotIn("cache-hit", self.text)                              # no step is left out because of the cache
        order = [job.index(step) for step in ("uses: actions/cache@", "download.py maven-cache ", "download.py maven -q",
                                              "full_suite.py")]
        self.assertEqual(order, sorted(order))

    def test_maven_runs_with_the_commands_of_the_other_workflow(self):
        """In bash: Windows PowerShell 5.1 takes -Dname.with=dots apart and writes text files in another encoding."""
        commands = ("        run: |\n"
                    "          python ../../../requirements/download.py maven -q -B dependency:build-classpath "
                    "-Dmdep.outputFile=cp.txt\n"
                    '          echo "TB_CUCUMBER_CLASSPATH=$(cat cp.txt)" >> "$GITHUB_ENV"\n')
        self.assertIn(commands, self.linux)
        self.assertIn("        working-directory: engine/tests/cucumber-check\n        shell: bash\n" + commands,
                      self.jobs["windows-engine"])
        self.assertEqual(self.text.count("shell: bash"), 1)
        self.assertNotRegex(self.text, r"(?m)^ *(run: )?mvn (?!--version)")                  # always with download.py

    def test_its_checks_have_their_own_names_and_are_documented_as_optional(self):
        guide = (ROOT / "docs" / "branch-protection.md").read_text(encoding="utf-8")
        for check in self.CHECKS:
            self.assertRegex(self.text, rf"(check: {check},|(?m:^  {check}:$))")
            self.assertNotIn(check, self.linux)
            self.assertRegex(guide, rf"(?m)^\| `{check}` \| Windows \(`windows\.yml`\) \| .* \| \*\*no\*\*: .* \|$")
        command = guide.partition("## Setup with the GitHub CLI")[2]
        self.assertTrue(command)
        self.assertNotIn("windows-", command)


class NoSkipsTests(unittest.TestCase):
    """engine/tests/no_skips.py: skipped or missing browser tests fail the check instead of passing it."""

    def run_it(self, count, body, *names):
        with tempfile.TemporaryDirectory() as tmp:
            (Path(tmp) / "tests").mkdir()
            (Path(tmp) / "tests" / "test_x.py").write_text("import unittest\n" + body, encoding="utf-8")
            r = subprocess.run([sys.executable, ROOT / "engine" / "tests" / "no_skips.py", str(count), "test_x.py",
                                *(names or ("Edge", "Firefox"))], cwd=tmp, capture_output=True, text=True, timeout=60)
        return r.returncode, r.stderr

    EDGE = "class Edge(unittest.TestCase):\n    def test_a(self): pass\n    def test_b(self): pass\n"
    FIREFOX = "class Firefox(Edge): pass\n"

    def test_all_ran(self):
        self.assertEqual(self.run_it(4, self.EDGE + self.FIREFOX)[0], 0)
        self.assertEqual(self.run_it(2, self.EDGE + self.FIREFOX, "Edge")[0], 0)

    def test_skipped_tests_fail(self):
        everything = "@unittest.skip('no Chromium')\n" + self.EDGE + self.FIREFOX            # as it was on GitHub
        one_browser = self.EDGE + "@unittest.skip('no Firefox')\n" + self.FIREFOX
        while_starting = self.EDGE + "class Firefox(Edge):\n    @classmethod\n    def setUpClass(cls):\n" \
                                     "        raise unittest.SkipTest('no Firefox')\n"
        one_test = self.EDGE + "class Firefox(Edge):\n    def test_b(self): self.skipTest('no Firefox')\n"
        for body, why in ((everything, "no Chromium"), (one_browser, "no Firefox"), (while_starting, "no Firefox"),
                          (one_test, "no Firefox")):
            with self.subTest(body):
                code, printed = self.run_it(4, body)
                self.assertEqual(code, 1, printed)
                self.assertRegex(printed, f"NO SKIPS: skipped: .*{why}")

    def test_missing_and_failing_tests_fail(self):
        code, printed = self.run_it(4, self.EDGE)                                            # a class was renamed
        self.assertEqual((code, "NO SKIPS: 2 tests ran, not 4" in printed), (1, True), printed)
        self.assertEqual(self.run_it(2, self.EDGE.replace("test_b(self): pass", "test_b(self): self.fail()"))[0], 1)
        self.assertEqual(self.run_it(4, "import nothing_like_this\n" + self.EDGE + self.FIREFOX)[0], 1)


class FullSuiteTests(unittest.TestCase):
    """engine/tests/full_suite.py: the whole suite, in which nothing is skipped, missing or left out unnoticed. Run on a
    small made-up suite that has the same special tests as the real one."""
    SCRIPT = ROOT / "engine" / "tests" / "full_suite.py"

    def setUp(self):
        spec = importlib.util.spec_from_file_location("full_suite", self.SCRIPT)
        self.script = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(self.script)
        self.files = {"test_ordinary.py": "class Ordinary(unittest.TestCase):\n    def test_a(self): pass\n"}
        classes = {}
        for name in sorted(self.script.MAY_SKIP):
            file, cls, test = name.split(".")
            classes.setdefault((file, cls), []).append(f"    def {test}(self): self.skipTest('not here')\n")
        file, cls, test = self.script.LEFT_OUT.split(".")
        classes[file, cls] = [f"    def {test}(self): self.fail('it ran')\n", "    def test_other(self): pass\n"]
        for (file, cls), tests in classes.items():
            body = f"class {cls}(unittest.TestCase):\n" + "".join(tests)
            self.files[f"{file}.py"] = self.files.get(f"{file}.py", "") + body
        self.count = 3 + len(self.script.MAY_SKIP)

    def run_it(self, count=None):
        with tempfile.TemporaryDirectory() as tmp:
            (Path(tmp) / "tests").mkdir()
            for name, body in self.files.items():
                (Path(tmp) / "tests" / name).write_text("import unittest\n" + body, encoding="utf-8")
            r = subprocess.run([sys.executable, self.SCRIPT, str(count or self.count)], cwd=tmp, capture_output=True,
                               text=True, timeout=60)
        return r.returncode, r.stderr

    def fails(self, why, count=None):
        code, printed = self.run_it(count)
        self.assertEqual(code, 1, printed)
        self.assertRegex(printed, f"(?m)^FULL SUITE: PROBLEM: {why}")

    def test_everything_as_expected(self):
        code, printed = self.run_it()
        self.assertEqual(code, 0, printed)
        self.assertIn(f"FULL SUITE: left out on purpose: {self.script.LEFT_OUT}", printed)
        self.assertIn(f"FULL SUITE: {self.count} found, 1 left out, 2 passed, 0 failed, 9 skipped", printed)
        self.assertNotIn("it ran", printed)
        self.files["test_new.py"] = self.files["test_ordinary.py"]                           # a new test is no problem
        self.assertEqual(self.run_it()[0], 0)

    def test_exactly_these_nine_may_be_skipped(self):
        self.assertEqual(sorted(self.script.MAY_SKIP), [
            "test_stage9.OnDeviceTests.test_exported_flows_run_in_maestro",
            "test_stage9.OnDeviceTests.test_gesture_example_passes",
            "test_web.SeleniumGridRunTests.test_demo_cart_plan_passes",
            "test_web.SeleniumGridRunTests.test_grid_is_named_in_the_result",
            "test_web.SeleniumGridRunTests.test_javascript_error_is_diagnosed_as_app_bug",
            "test_web.SeleniumGridRunTests.test_missing_website_is_environment_problem",
            "test_web.SeleniumGridRunTests.test_open_press_back_and_password_never_read",
            "test_web.SeleniumGridRunTests.test_renamed_element_gets_heal_suggestion",
            "test_web.SeleniumGridRunTests.test_server_error_is_recorded"])

    def test_any_other_skip_fails(self):
        ordinary = self.files["test_ordinary.py"]
        for body in ("@unittest.skip('no browser')\n" + ordinary,
                     ordinary.replace("pass", "self.skipTest('no browser')"),
                     ordinary + "    @classmethod\n    def setUpClass(cls): raise unittest.SkipTest('no browser')\n",
                     ordinary.replace("pass", "\n        with self.subTest(1): self.skipTest('no browser')"),
                     "raise unittest.SkipTest('no browser')\n"):                             # the whole file
            with self.subTest(body):
                self.files["test_ordinary.py"] = body
                self.fails("skipped: .*no browser")

    def test_a_file_that_does_not_load_fails_before_the_tests_run(self):
        self.files["test_broken.py"] = "import nothing_like_this\n"
        self.fails("not loaded: .*\\n(.*\\n)*.*nothing_like_this")
        self.assertNotIn("test_ordinary", self.run_it()[1])

    def test_files_that_use_another_test_file_load(self):
        """As the real test_java_audit.py and test_java_versions.py do: the suite's folder is on Python's path."""
        self.files["test_uses_another.py"] = "from tests.test_ordinary import Ordinary as Again\n"
        code, printed = self.run_it(self.count + 1)
        self.assertEqual(code, 0, printed)

    def test_missing_tests_fail(self):
        self.fails(f"{self.count} tests found, not at least {self.count + 1}", self.count + 1)
        for name in (self.script.LEFT_OUT, sorted(self.script.MAY_SKIP)[0]):                 # renamed
            with self.subTest(name):
                before, file = dict(self.files), name.split(".")[0] + ".py"
                self.files[file] = self.files[file].replace(name.split(".")[2], "test_renamed")
                self.fails(f"no longer there: {name}")
                self.files = before

    def test_failing_tests_fail(self):
        self.files["test_ordinary.py"] = self.files["test_ordinary.py"].replace("pass", "self.fail('a real bug')")
        code, printed = self.run_it()
        self.assertEqual((code, "a real bug" in printed, " 1 failed, 9 skipped" in printed), (1, True, True), printed)


PIP_CHECK = "-m pip install --dry-run --no-index --disable-pip-version-check pip"


def only_looks(said):
    """Is this one of the checks at the start, which change nothing?"""
    return "sys.version_info" in said or said in ("--version", PIP_CHECK)


@unittest.skipUnless(os.name == "nt", "setup.ps1 is for Windows")
class SetupRunTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        windows = Path(os.environ["SystemRoot"])
        cls.powershell = windows / "System32" / "WindowsPowerShell" / "v1.0" / "powershell.exe"
        cls.system_path = [windows / "System32", cls.powershell.parent]
        cls.build = tempfile.TemporaryDirectory()
        cls.addClassCleanup(cls.build.cleanup)
        source, cls.fake = Path(cls.build.name) / "fake.cs", Path(cls.build.name) / "fake.exe"
        source.write_text(FAKE, encoding="utf-8")
        r = subprocess.run([cls.powershell, "-NoProfile", "-NonInteractive", "-Command",
                            f"Add-Type -Path '{source}' -OutputAssembly '{cls.fake}' -OutputType ConsoleApplication"],
                           capture_output=True, text=True, timeout=120)
        if not cls.fake.is_file():
            raise RuntimeError(f"the fake program could not be compiled: {r.stdout}{r.stderr}")

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = Path(tmp.name).resolve()
        self.make_repository("Test Buddy")
        self.bin = self.tmp / "bin"
        for name in ("python", "node", "npm"):
            self.put_fake(self.bin / f"{name}.exe")

    def make_repository(self, name):
        self.repo = self.tmp / name
        (self.repo / "web" / "frontend").mkdir(parents=True)
        shutil.copy(SETUP, self.repo / "web" / "setup.ps1")
        shutil.copy(FRONTEND / "package-lock.json", self.repo / "web" / "frontend" / "package-lock.json")
        data = self.repo / "web" / "data"
        data.mkdir()
        (data / "testbuddy.db").write_text("my plans", encoding="utf-8")

    def put_fake(self, path):
        path.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy(self.fake, path)

    def setup_script(self, *rules, node="v24.1.0", python=(0, "python")):
        """Run setup.ps1 as the guide says. rules: (text in the command, exit code, output), tried first.
        Returns (exit code, everything printed, without any spaces and line breaks), and fills self.calls."""
        log, rule_file = self.tmp / "calls.txt", self.tmp / "rules.txt"
        log.write_text("", encoding="utf-8")
        rules = [*rules, ("sys.version_info", *python), ("--version", 0, node)]
        rule_file.write_text("".join(f"{text}|{code}|{said}\n" for text, code, said in rules), encoding="utf-8")
        env = {k: v for k, v in os.environ.items() if k.upper() not in ("PATH", "PSMODULEPATH")}
        env.update(PATH=os.pathsep.join(map(str, [self.bin, *self.system_path])), FAKE_LOG=str(log),
                   FAKE_RULES=str(rule_file))
        r = subprocess.run([self.powershell, "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass",
                            "-File", r"web\setup.ps1"], cwd=self.repo, env=env, stdin=subprocess.DEVNULL,
                           capture_output=True, text=True, errors="replace", timeout=120)
        self.calls = [line.split("\t") for line in log.read_text(encoding="utf-8").splitlines()]
        for program, _, _ in self.calls:
            self.assertTrue(Path(program).resolve().is_relative_to(self.tmp), f"a real program was started: {program}")
        return r.returncode, self.squeeze(r.stdout + r.stderr)

    @staticmethod
    def squeeze(text):                                   # PowerShell breaks error messages anywhere, also inside words
        return re.sub(r"\s+", "", text)

    def arguments(self):
        return [said for _, _, said in self.calls]

    def assert_stops(self, result, *words):
        """It failed with this explanation, before anything was installed, and the user's data is still there."""
        code, printed = result
        self.assertEqual(code, 1, printed)
        for text in words:
            self.assertIn(self.squeeze(text), printed)
        for said in self.arguments():
            self.assertTrue(only_looks(said), f"it went on with: {said}")
        self.assert_data_kept()

    def assert_data_kept(self):
        self.assertEqual((self.repo / "web" / "data" / "testbuddy.db").read_text(encoding="utf-8"), "my plans")

    def assert_complete(self, result):
        code, printed = result
        self.assertEqual(code, 0, printed)
        self.assertIn(self.squeeze("""Done. Start Test Buddy with:
            $env:TB_WEB_PASSWORD = "buddy123"
            $env:TB_PLAN_VARIABLES = "TB_WEB_PASSWORD"
            .venv\\Scripts\\python -m testbuddy_web
            The two $env lines are for the website example"""), printed)
        self.assertIn(self.squeeze("Next: create your account on the page that opens, then run the website example"), printed)
        installs = [(Path(program).name, said) for program, _, said in self.calls
                    if not only_looks(said) and not said.startswith("-m venv")]
        frontend = self.repo / "web" / "frontend"
        self.assertEqual(installs, [
            ("python.exe", rf"{self.repo}\requirements\install.py web --quiet"),
            ("python.exe", "-m playwright install chromium"),
            ("npm.exe", f"ci --prefix {frontend} --no-fund --no-audit"),
            ("npm.exe", f"run build --prefix {frontend}")])
        # Full paths only: the folder the programs start in does not matter, and is never PowerShell's own.
        self.assertEqual({folder.lower() for _, folder, _ in self.calls}, {os.environ["SystemRoot"].lower()})
        in_venv = [p for p, _, said in self.calls if "install.py" in said or "playwright" in said]
        self.assertEqual(set(in_venv), {str(self.repo / ".venv" / "Scripts" / "python.exe")})
        self.assert_data_kept()

    # ---------------------------------------------------------------- it works

    def test_a_first_setup_and_then_a_second(self):
        self.assert_complete(self.setup_script())
        self.assertEqual(sum(said.startswith("-m venv") for said in self.arguments()), 1)
        self.assert_complete(self.setup_script())
        self.assertFalse(any(said.startswith("-m venv") for said in self.arguments()), "the .venv was made again")

    def test_the_warning_blocks_are_explained_before_they_appear_and_not_hidden(self):
        code, printed = self.setup_script(("install.py", 0, "!! Editable installation. !!"))
        self.assertEqual(code, 0, printed)
        note = printed.index(self.squeeze("are expected in this step and harmless"))
        self.assertLess(note, printed.index(self.squeeze("!! Editable installation. !!")))

    def test_folder_names_with_square_brackets_and_spaces(self):
        # Not [QA-2026]: PowerShell itself cannot open a script there (see the guide).
        for name in ("work [2026]", "[qa]", "a [a-b] c"):
            with self.subTest(name):
                self.make_repository(name)
                self.assert_complete(self.setup_script())
                self.assert_complete(self.setup_script())        # now with a .venv

    # ---------------------------------------------------------------- Python

    def test_no_python(self):
        (self.bin / "python.exe").unlink()
        self.assert_stops(self.setup_script(), "Python was not found. Install Python 3.12")

    def test_python_too_old(self):
        self.assert_stops(self.setup_script(python=(1, "python")), "older than 3.11. Install Python 3.12")
        self.assertFalse((self.repo / ".venv").exists())

    def test_the_microsoft_store_shortcut_is_not_python(self):
        (self.bin / "python.exe").unlink()
        store = self.tmp / "Microsoft" / "WindowsApps"
        self.put_fake(store / "python.exe")
        self.system_path = [store, *self.system_path]
        for code in (9009, 1, 0):                                # whatever exit code Windows gives it
            for said in ("", "Python was not found; run without arguments to install from the Microsoft Store"):
                with self.subTest(code=code, said=said):
                    self.assert_stops(self.setup_script(python=(code, said)), "Python is not installed",
                                      "shortcut to the Microsoft Store", "App execution aliases")
        with self.subTest("a Python really installed from the Microsoft Store"):
            self.assert_complete(self.setup_script())

    def test_a_python_that_does_not_work(self):
        result = self.setup_script(python=(3, ""))
        self.assert_stops(result, str(self.bin / "python.exe"), "does not work")
        self.assertNotIn(self.squeeze("Microsoft Store"), result[1])

    # ---------------------------------------------------------------- an existing .venv

    def test_an_incomplete_venv_is_explained_and_left_alone(self):
        leftover = self.repo / ".venv" / "Lib" / "leftover.txt"
        leftover.parent.mkdir(parents=True)
        leftover.write_text("x", encoding="utf-8")
        self.assert_stops(self.setup_script(), ".venv folder is incomplete", "Delete the folder",
                          str(self.repo / ".venv"), "Your data (web\\data) is not in that folder")
        self.assertEqual(self.calls, [])
        self.assertTrue(leftover.is_file())

    def test_a_venv_with_an_old_or_removed_python(self):
        self.put_fake(self.repo / ".venv" / "Scripts" / "python.exe")
        for python in ((1, "python"), (103, "")):
            with self.subTest(python):
                self.assert_stops(self.setup_script(python=python),
                                  "uses a Python older than 3.11, or one that was removed")
        self.assertTrue((self.repo / ".venv" / "Scripts" / "python.exe").is_file())

    def test_a_venv_without_a_working_pip_is_explained_and_left_alone(self):
        python = self.repo / ".venv" / "Scripts" / "python.exe"
        self.put_fake(python)
        leftover = self.repo / ".venv" / "Lib" / "site-packages" / "leftover.txt"
        leftover.parent.mkdir(parents=True)
        leftover.write_text("x", encoding="utf-8")
        for said in ("", "ERROR: No matching distribution found for pip"):
            with self.subTest(said):
                self.assert_stops(self.setup_script((PIP_CHECK, 1, said)), ".venv folder is incomplete",
                                  "its pip is missing or does not work", "Delete the folder", str(self.repo / ".venv"),
                                  "Your data (web\\data) is not in that folder")
                self.assertIn([str(python), PIP_CHECK], [[program, text] for program, _, text in self.calls])
                self.assertTrue(python.is_file() and leftover.is_file())
        self.assert_complete(self.setup_script())                # the same .venv with a pip that works is used
        self.assertTrue(leftover.is_file())

    def test_the_pip_check_with_a_real_pip(self):
        """The fake cannot show that the question is the right one: ask a real .venv, whole and then damaged."""
        venv = self.tmp / "real"
        subprocess.run([sys.executable, "-m", "venv", venv], check=True, capture_output=True, timeout=300)
        packages = venv / "Lib" / "site-packages"

        def answer():
            before = sorted(p for p in packages.rglob("*") if "__pycache__" not in p.parts)
            r = subprocess.run([venv / "Scripts" / "python.exe", *PIP_CHECK.split()], cwd=os.environ["SystemRoot"],
                               stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=120)
            self.assertEqual(sorted(p for p in packages.rglob("*") if "__pycache__" not in p.parts), before)
            return r.returncode

        self.assertEqual(answer(), 0)
        for part in (next(packages.glob("pip-*.dist-info")), packages / "pip" / "_internal" / "operations",
                     packages / "pip"):
            with self.subTest(missing=part.name):
                part.rename(self.tmp / "away")
                self.assertNotEqual(answer(), 0)
                (self.tmp / "away").rename(part)
        self.assertEqual(answer(), 0)

    # ---------------------------------------------------------------- Node.js

    def test_node_versions(self):
        for version in ("v20.19.0", "v20.20.1", "v22.12.0", "v22.23.5", "v23.0.0", "v24.22.3", "v26.13.1"):
            with self.subTest(version):
                self.assert_complete(self.setup_script(node=version))
        for version in ("v8.17.0", "v18.20.8", "v20.0.0", "v20.18.3", "v21.7.3", "v22.0.0", "v22.11.0"):
            with self.subTest(version):
                self.assert_stops(self.setup_script(node=version), f"Node.js {version} is not supported", "20.19",
                                  "22.12")

    def test_node_or_npm_missing_or_broken(self):
        self.assert_stops(self.setup_script(node="something else"), "The Node.js on this computer does not work")
        self.assert_stops(self.setup_script(("--version", 1, "v24.1.0")), "The Node.js on this computer does not work")
        (self.bin / "npm.exe").unlink()
        self.assert_stops(self.setup_script(), "npm was not found, although it comes with Node.js")
        (self.bin / "node.exe").unlink()
        self.assert_stops(self.setup_script(), "Node.js was not found")
        self.assertFalse((self.repo / ".venv").exists(), "a .venv was made before Node.js was checked")

    # ---------------------------------------------------------------- a step fails

    def test_a_step_that_fails_stops_the_setup(self):
        for step, message in (("-m venv", "Creating the Python environment (.venv) failed"),
                              ("install.py", "Installing the Python packages failed"),
                              ("npm.exe ci", "Installing the web interface packages (npm ci) failed"),
                              ("npm.exe run build", "Building the web interface failed")):
            with self.subTest(step):
                code, printed = self.setup_script((step, 7, ""))
                self.assertEqual(code, 1, printed)
                self.assertIn(self.squeeze(message), printed)
                for words in ("Done. Start", "Next: create your account"):
                    self.assertNotIn(self.squeeze(words), printed)
                program, _, said = self.calls[-1]
                self.assertIn(step, f"{program} {said}", "it went on after the step that failed")
                self.assert_data_kept()

    def test_without_the_test_browser_the_setup_goes_on(self):
        result = self.setup_script(("playwright", 1, ""))
        self.assert_complete(result)
        self.assertIn(self.squeeze("The Playwright browser could not be downloaded"), result[1])
        reminder = self.squeeze("The test browser was not downloaded (step 2/4)")
        self.assertIn(reminder, result[1].partition(self.squeeze("Next: create your account"))[2])   # the last words
        self.assertNotIn(reminder, self.setup_script()[1])                                          # only when it failed


if __name__ == "__main__":
    unittest.main()
