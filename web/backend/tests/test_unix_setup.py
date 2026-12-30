"""web/setup.sh, the macOS and Linux setup, and what it does when something is missing, too old or broken. From web/backend:

    ../../.venv/bin/python -m unittest discover -s tests -p "test_unix_setup.py" -v

Nothing is downloaded and this repository's own .venv, node_modules, web/data and .env are never touched: each test copies
the script into a new temporary folder and runs it there, the documented way. The PATH has only fake programs, all one
small shell script that writes down how it was called and gives the answer the test chose. Those tests need macOS or Linux;
the checks of the script's text, of the guides and of the GitHub workflow that runs the real setup
(.github/workflows/unix-setup.yml) run everywhere.
"""
import os
import re
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
SETUP = ROOT / "web" / "setup.sh"
SH = "/bin/sh"                                            # dash on Ubuntu, a very old bash on macOS
PIP_CHECK = "-m pip install --dry-run --no-index --disable-pip-version-check pip"

# Adds "program, folder it ran in, arguments" to FAKE_LOG (arguments may have line breaks, hence the odd separators). The
# first line of FAKE_RULES whose text is in "program arguments" gives the exit code and the output; no such line: exit code
# 0, no output. INT as the code: as if the user pressed Ctrl+C.
FAKE = r"""#!/bin/sh
printf '%s\037%s\037%s\036' "$0" "$PWD" "$*" >> "$FAKE_LOG"
code=0
while IFS='|' read -r text answer said; do
    case "$0 $*" in *"$text"*)
        code=$answer
        [ -z "$said" ] || printf '%s\n' "$said"
        break ;;
    esac
done < "$FAKE_RULES"
if [ "$code" = INT ]; then kill -INT "$PPID"; exit 130; fi
case "$code $*" in "0 -m venv "*) /bin/mkdir -p "$3/bin" && /bin/cp "$0" "$3/bin/python" ;; esac     # like the real one
exit "$code"
"""
PROGRAMS = ("uname", "id", "sw_vers", "ldd", "xcode-select", "python3", "node", "npm")


class SetupTextTests(unittest.TestCase):
    """What can be checked on every computer."""

    def setUp(self):
        self.text = SETUP.read_text(encoding="utf-8")
        self.windows = (ROOT / "web" / "setup.ps1").read_text(encoding="utf-8")

    def test_it_asks_for_the_same_versions_as_the_windows_setup(self):
        question = "import sys; print('python'); sys.exit(sys.version_info < (3, 11))"
        for words in (question, "^20.19.0 || >=22.12.0", PIP_CHECK, "about 440 MB"):
            self.assertIn(words, self.text)
            self.assertIn(words, self.windows)

    def test_the_same_four_steps_as_the_windows_setup(self):
        steps = re.findall(r'^ *echo "(\d/4 .*)"$', self.text, re.M)
        self.assertEqual(len(steps), 4)
        self.assertEqual(steps, re.findall(r'Write-Host "(\d/4 .*)"', self.windows))

    def test_the_packages_come_from_the_lockfiles(self):
        self.assertIn('requirements/install.py" web --quiet', self.text)
        self.assertIn("npm ci ", self.text)
        for words in ("npm install", "npm i ", "curl", "wget"):
            self.assertNotIn(words, self.text)

    def test_it_deletes_nothing_and_never_uses_sudo_itself(self):
        code = "\n".join(line for line in self.text.splitlines() if not line.lstrip().startswith("#"))
        self.assertNotRegex(code, r"(?m)(^|[;&|(]) *(rm|rmdir|mv|unlink|chmod|chown|sudo|su) ")
        self.assertNotIn("--clear", code)

    def test_linux_line_endings_also_in_a_copy_made_on_windows(self):
        self.assertNotIn(b"\r", SETUP.read_bytes())
        self.assertIn("\n*.sh text eol=lf\n", (ROOT / ".gitattributes").read_text(encoding="utf-8"))
        self.assertTrue(self.text.startswith("#!/bin/sh\n"))
        self.assertTrue(self.text.isascii())

    def test_the_guides_have_its_command_versions_and_systems(self):
        for name in ("README.md", "web/README.md"):
            with self.subTest(name):
                guide = (ROOT / name).read_text(encoding="utf-8")
                for words in ("```sh\nsh web/setup.sh\n```\n", "macOS 14 or newer", "Ubuntu 22.04 or newer",
                              "best effort", "Alpine"):
                    self.assertIn(words, guide)


class WorkflowTests(unittest.TestCase):
    """.github/workflows/unix-setup.yml, the real setup on GitHub: it cannot pass by accident, and stays apart from the
    checks that main requires."""
    CHECKS = [("setup-linux", "ubuntu-24.04", "3.12", "true"), ("setup-linux-python-311", "ubuntu-22.04", "3.11", "false"),
              ("setup-mac-apple", "macos-26", "3.12", "true"), ("setup-mac-intel", "macos-26-intel", "3.11", "false")]

    def setUp(self):
        folder = ROOT / ".github" / "workflows"
        self.text = (folder / "unix-setup.yml").read_text(encoding="utf-8")
        self.required = (folder / "test-buddy.yml").read_text(encoding="utf-8")

    def test_the_machines_and_pythons(self):
        self.assertEqual(re.findall(r'check: (\S+), runner: (\S+), python: "(\S+)", again: (\w+)', self.text), self.CHECKS)
        self.assertEqual(re.findall(r"runs-on: (.*)", self.text), ["${{ matrix.runner }}"])

    def test_only_the_pinned_actions_of_the_other_workflow_and_no_rights(self):
        used = re.findall(r"uses: (.*)", self.text)
        self.assertEqual(len(used), 3)
        for action in used:
            self.assertRegex(action, r"^actions/[a-z-]+@[0-9a-f]{40}  # v\d+\.\d+\.\d+$")
            self.assertIn(f"uses: {action}\n", self.required)
        self.assertEqual(self.text.count("permissions:"), 1)
        self.assertIn("\npermissions:\n  contents: read\n\n", self.text)
        self.assertNotIn("secrets.", self.text)

    def test_the_real_setup_runs_with_the_command_of_the_guide(self):
        self.assertEqual(self.text.count("        run: sh web/setup.sh\n"), 2)
        check = "run: .venv/bin/python web/backend/tests/check_windows_setup.py --python ${{ matrix.python }}\n"
        self.assertEqual(self.text.count(check), 2)

    def test_no_problem_is_hidden_or_tried_again(self):
        for words in ("continue-on-error", "|| true", "|| exit 0", "retry", "sudo"):
            self.assertNotIn(words, self.text)
        self.assertEqual(re.findall(r"if: (.*)", self.text), ["matrix.again"] * 2)          # only the second setup

    def test_no_test_may_be_skipped_there(self):
        """The counts in the workflow are the numbers of tests there are now."""
        runs = re.findall(r"no_skips\.py (\d+) (\S+) (\S+)", self.text)
        self.assertEqual([run[1:] for run in runs], [("test_unix_setup.py", "test_unix_setup"),
                                                     ("test_first_test.py", "test_first_test")])
        for count, file, _ in runs:
            tests = unittest.defaultTestLoader.discover(str(Path(__file__).parent), pattern=file)
            self.assertEqual(int(count), tests.countTestCases(), file)

    def test_its_checks_are_documented_as_optional(self):
        guide = (ROOT / "docs" / "branch-protection.md").read_text(encoding="utf-8")
        command = guide.partition("## Setup with the GitHub CLI")[2]
        self.assertTrue(command)
        for check, *_ in self.CHECKS:
            self.assertRegex(guide, rf"(?m)^\| `{check}` \| macOS and Linux setup \(`unix-setup\.yml`\) \| .* \| \*\*no\*\*: .* \|$")
            self.assertNotIn(check, self.required)
            self.assertNotIn(check, command)


def only_looks(said):
    """Is this one of the checks at the start, which change nothing?"""
    return said in ("-s", "-u", "-p", "-productVersion", "--version", PIP_CHECK) or "sys.version_info" in said \
        or said == "-c import ensurepip, venv"


@unittest.skipUnless(os.name == "posix", "setup.sh is for macOS and Linux")
class SetupRunTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = Path(tmp.name).resolve()
        self.make_repository("Test Buddy")
        self.bin = self.tmp / "bin"
        for name in PROGRAMS:
            self.put_fake(self.bin / name)

    @staticmethod
    def shown(path):
        """The path as the script prints it."""
        return str(path)

    def make_repository(self, name):
        self.repo = self.tmp / name
        self.venv_python = self.repo / ".venv" / "bin" / "python"
        (self.repo / "web" / "frontend").mkdir(parents=True)
        shutil.copy(SETUP, self.repo / "web" / "setup.sh")
        (self.repo / "web" / "data").mkdir()
        self.mine = {self.repo / "web" / "data" / "testbuddy.db": "my plans", self.repo / ".env": "MY_SETTING=1"}
        for path, text in self.mine.items():
            path.write_text(text, encoding="utf-8")

    def put_fake(self, path):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(FAKE.encode())
        path.chmod(0o755)

    def setup_script(self, *rules, system="Linux", node="v24.1.0", python=(0, "python"), command="web/setup.sh", cwd=None):
        """Run setup.sh as the guide says. rules: (text in the command, exit code, output), tried first.
        Returns (exit code, everything printed), and fills self.calls."""
        log, rule_file = self.tmp / "calls.txt", self.tmp / "rules.txt"
        log.write_bytes(b"")
        rules = [*rules, ("sys.version_info <", *python), ("sys.version_info[:2]", 0, "python3.12-venv"),
                 ("node --version", 0, node), ("uname -s", 0, system), ("id -u", 0, "501"),
                 ("sw_vers", 0, "26.1"), ("ldd --version", 0, "ldd (GNU libc) 2.39")]
        rule_file.write_bytes("".join(f"{text}|{code}|{said}\n" for text, code, said in rules).encode())
        env = {**os.environ, "PATH": str(self.bin), "FAKE_LOG": str(log), "FAKE_RULES": str(rule_file)}
        r = subprocess.run([SH, command], cwd=cwd or self.repo, env=env, stdin=subprocess.DEVNULL, capture_output=True,
                           text=True, errors="replace", timeout=60)
        self.calls = [call.split("\037") for call in log.read_text(encoding="utf-8").split("\036")[:-1]]
        for program, _, _ in self.calls:
            self.assertTrue(program.startswith(self.shown(self.tmp)), f"a real program was started: {program}")
        self.assert_mine_kept()
        return r.returncode, r.stdout + r.stderr

    def arguments(self):
        return [said for _, _, said in self.calls]

    def assert_mine_kept(self):
        for path, text in self.mine.items():
            self.assertEqual(path.read_text(encoding="utf-8"), text)

    def assert_stops(self, result, *words):
        """It failed with this explanation, before anything was made or installed."""
        code, printed = result
        self.assertEqual(code, 1, printed)
        self.assertIn("Setup stopped: ", printed)
        for text in words:
            self.assertIn(text, printed)
        self.assertNotIn("1/4", printed)
        for said in self.arguments():
            self.assertTrue(only_looks(said), f"it went on with: {said}")

    def assert_complete(self, result):
        code, printed = result
        self.assertEqual(code, 0, printed)
        self.assertIn('\nDone. Start Test Buddy with:\n'
                      '  export TB_WEB_PASSWORD="buddy123"\n'
                      '  export TB_PLAN_VARIABLES="TB_WEB_PASSWORD"\n'
                      '  .venv/bin/python -m testbuddy_web\n', printed)
        self.assertIn("Next: create your account on the page that opens", printed)
        python, repo = self.shown(self.venv_python), self.shown(self.repo)
        installs = [[program, said] for program, _, said in self.calls
                    if not only_looks(said) and not said.startswith("-m venv") and "chromium.launch" not in said]
        self.assertEqual(installs, [
            [python, f"{repo}/requirements/install.py web --quiet"],
            [python, "-m playwright install chromium"],
            [self.shown(self.bin / "npm"), f"ci --prefix {repo}/web/frontend --no-fund --no-audit"],
            [self.shown(self.bin / "npm"), f"run build --prefix {repo}/web/frontend"]])

    # ---------------------------------------------------------------- it works

    def test_a_first_setup_and_then_a_second(self):
        for system in ("Linux", "Darwin"):
            with self.subTest(system):
                self.make_repository(f"on {system}")
                result = self.setup_script(system=system)
                self.assert_complete(result)
                self.assertNotIn("WARNING", result[1])
                venvs = [[program, said] for program, _, said in self.calls if said.startswith("-m venv")]
                self.assertEqual(venvs, [[self.shown(self.bin / "python3"), f"-m venv {self.shown(self.repo)}/.venv"]])
                mine = self.repo / ".venv" / "mine.txt"
                mine.write_text("x", encoding="utf-8")
                self.assert_complete(self.setup_script(system=system))
                self.assertFalse(any(said.startswith("-m venv") for said in self.arguments()), "the .venv was made again")
                self.assertTrue(mine.is_file())

    def test_folder_names_with_spaces_and_other_characters(self):
        for name in ("my own  folder", "work [2026]", "it's $HOME & co"):
            with self.subTest(name):
                self.make_repository(name)
                self.assert_complete(self.setup_script())
                self.assert_complete(self.setup_script())

    def test_started_from_another_folder(self):
        self.put_fake(self.venv_python)
        self.assert_complete(self.setup_script(command="setup.sh", cwd=self.repo / "web"))
        self.assert_complete(self.setup_script(command="Test Buddy/web/setup.sh", cwd=self.tmp))
        self.assertEqual({folder for _, folder, said in self.calls if not only_looks(said)}, {self.shown(self.repo)})

    def test_the_warning_blocks_are_explained_before_they_appear_and_not_hidden(self):
        code, printed = self.setup_script(("install.py", 0, "!! Editable installation. !!"))
        self.assertEqual(code, 0, printed)
        self.assertLess(printed.index("are expected in this step and harmless"), printed.index("!! Editable installation. !!"))

    # ---------------------------------------------------------------- the system and the user

    def test_sudo_is_refused_and_explained(self):
        for system in ("Linux", "Darwin"):
            self.assert_stops(self.setup_script(("id -u", 0, "0"), system=system), "do not run it with sudo or as root",
                              "belong to the administrator", "without sudo:  sh web/setup.sh")
        self.assertFalse((self.repo / ".venv").exists())

    def test_other_systems_are_refused(self):
        self.assert_stops(self.setup_script(system="MINGW64_NT-10.0"), "On Windows, run: powershell", "web\\setup.ps1")
        self.assert_stops(self.setup_script(("ldd --version", 1, "musl libc (x86_64)")), "Alpine", "not supported")

    def test_an_old_macos_is_warned_about(self):
        self.put_fake(self.venv_python)
        result = self.setup_script(("sw_vers", 0, "13.7.1"), system="Darwin")
        self.assert_complete(result)
        self.assertIn("WARNING: macOS 13.7.1 is not supported", result[1])
        self.assertNotIn("WARNING", self.setup_script(("sw_vers", 0, "14.0"), system="Darwin")[1])

    # ---------------------------------------------------------------- Python

    def test_no_python(self):
        (self.bin / "python3").unlink()
        self.assert_stops(self.setup_script(), "Python was not found. Install Python 3.12", "sudo apt install python3")
        self.assert_stops(self.setup_script(system="Darwin"), "Python was not found. Install Python 3.12 from python.org")

    def test_python_too_old(self):
        self.assert_stops(self.setup_script(python=(1, "python")), f"({self.shown(self.bin / 'python3')}) is older than 3.11")
        self.assertFalse((self.repo / ".venv").exists())

    def test_a_python_that_does_not_work(self):
        for code in (0, 1, 127):
            self.assert_stops(self.setup_script(python=(code, "")), self.shown(self.bin / "python3"), "does not work")

    def test_a_newer_python_next_to_an_old_or_broken_one_is_used(self):
        self.put_fake(self.bin / "python3.13")
        for first in ((1, "python"), (127, "")):
            with self.subTest(first):
                code, printed = self.setup_script(("python3 -c import sys; print", *first), ("-m venv", 7, ""))
                self.assertEqual(code, 1, printed)
                self.assertEqual([Path(p).name for p, _, said in self.calls if said.startswith("-m venv")], ["python3.13"])

    def test_apples_stand_in_is_not_started(self):
        script = self.repo / "web" / "setup.sh"
        text = script.read_text(encoding="utf-8")
        self.assertIn("/usr/bin/python3", text)
        script.write_bytes(text.replace("/usr/bin/python3", self.shown(self.bin / "python3")).encode())
        self.assert_stops(self.setup_script(("xcode-select", 2, ""), system="Darwin"), "only Apple's stand-in", "python.org")
        self.assertNotIn("python3", [Path(program).name for program, _, _ in self.calls])
        self.assert_complete(self.setup_script(system="Darwin"))                              # with Apple's tools

    def test_the_venv_part_of_python_is_missing(self):
        self.assert_stops(self.setup_script(("import ensurepip", 1, "")), "its venv part is missing",
                          "sudo apt install python3.12-venv")
        self.assertFalse((self.repo / ".venv").exists())

    # ---------------------------------------------------------------- an existing .venv

    def test_an_incomplete_venv_is_explained_and_left_alone(self):
        leftover = self.repo / ".venv" / "Scripts" / "python.exe"                            # also a copy from Windows
        leftover.parent.mkdir(parents=True)
        leftover.write_text("x", encoding="utf-8")
        self.assert_stops(self.setup_script(), ".venv folder is incomplete", f"Delete the folder {self.shown(self.repo)}/.venv",
                          "Your data (web/data) is not in that folder")
        self.assertTrue(leftover.is_file())

    def test_a_venv_with_an_old_or_removed_python(self):
        words = "uses a Python older than 3.11, or one that was removed"
        self.put_fake(self.venv_python)
        self.assert_stops(self.setup_script(python=(1, "python")), words, "Delete the folder")
        self.assertTrue(self.venv_python.is_file())
        self.venv_python.unlink()
        self.venv_python.symlink_to(self.tmp / "removed")
        self.assert_stops(self.setup_script(), words, "Delete the folder")
        self.assertTrue(self.venv_python.is_symlink())

    def test_a_venv_without_a_working_pip_is_explained_and_left_alone(self):
        self.put_fake(self.venv_python)
        self.assert_stops(self.setup_script((PIP_CHECK, 1, "")), "its pip is missing or does not work", "Delete the folder")
        self.assertIn([self.shown(self.venv_python), PIP_CHECK], [[program, said] for program, _, said in self.calls])
        self.assertTrue(self.venv_python.is_file())
        self.assert_complete(self.setup_script())                # the same .venv with a pip that works is used

    # ---------------------------------------------------------------- Node.js

    def test_node_versions(self):
        self.put_fake(self.venv_python)
        for version in ("v20.19.0", "v20.20.1", "v22.12.0", "v22.23.5", "v23.0.0", "v24.22.3", "v26.13.1"):
            with self.subTest(version):
                self.assert_complete(self.setup_script(node=version))
        for version in ("v8.17.0", "v18.20.8", "v20.0.0", "v20.18.3", "v21.7.3", "v22.0.0", "v22.11.0"):
            with self.subTest(version):
                self.assert_stops(self.setup_script(node=version), f"Node.js {version} is not supported", "20.19", "22.12")

    def test_node_or_npm_missing_or_broken(self):
        for said in ("", "something else", "v24", "vx.y.z", "24.1.0"):
            with self.subTest(said):
                self.assert_stops(self.setup_script(node=said), "the Node.js on this computer does not work")
        self.assert_stops(self.setup_script(("node --version", 1, "v24.1.0")), "the Node.js on this computer does not work")
        (self.bin / "npm").unlink()
        self.assert_stops(self.setup_script(), "npm was not found, although it comes with Node.js")
        (self.bin / "node").unlink()
        self.assert_stops(self.setup_script(), "Node.js was not found")
        self.assertFalse((self.repo / ".venv").exists(), "a .venv was made before Node.js was checked")

    # ---------------------------------------------------------------- a step fails

    def test_a_step_that_fails_or_is_interrupted_stops_the_setup(self):
        for step, message in (("-m venv", "creating the Python environment (.venv) failed"),
                              ("install.py", "installing the Python packages failed"),
                              ("npm ci", "installing the web interface packages (npm ci) failed"),
                              ("npm run build", "building the web interface failed")):
            for code, words in ((7, message), ("INT", "it was interrupted. Run it again to finish")):
                with self.subTest(step, code=code):
                    self.make_repository(f"stops {len(list(self.tmp.iterdir()))}")
                    result, printed = self.setup_script((step, code, ""))
                    self.assertEqual(result, 1, printed)
                    self.assertIn(f"Setup stopped: {words}", printed)
                    self.assertNotIn("Done. Start", printed)
                    program, _, said = self.calls[-1]
                    self.assertIn(step, f"{program} {said}", "it went on after the step that failed")

    def test_without_the_test_browser_the_setup_goes_on(self):
        self.put_fake(self.venv_python)
        result = self.setup_script(("playwright install", 1, ""))
        self.assert_complete(result)
        self.assertIn("The Playwright browser could not be downloaded", result[1])
        self.assertIn("The test browser was not downloaded (step 2/4)", result[1].partition("WARNING")[2])
        self.assertFalse(any("chromium.launch" in said for said in self.arguments()))

    def test_a_test_browser_that_does_not_start_is_explained(self):
        self.put_fake(self.venv_python)
        broken = ("chromium.launch", 1, "libnss3.so is missing")
        result = self.setup_script(broken)
        self.assert_complete(result)
        for words in ("libnss3.so is missing", "was downloaded but does not start",
                      ".venv/bin/python -m playwright install-deps chromium", "Selenium"):
            self.assertIn(words, result[1])
        self.assertFalse(any("install-deps" in said for said in self.arguments()), "it asked for administrator rights itself")
        result = self.setup_script(broken, system="Darwin")
        self.assert_complete(result)
        self.assertIn("was downloaded but does not start", result[1])
        self.assertNotIn("install-deps", result[1])


if __name__ == "__main__":
    unittest.main()
