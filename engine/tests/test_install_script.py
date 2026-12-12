"""requirements/install.py, with pip replaced by a recorder (nothing is installed) and the Python version simulated,
so the Python 3.10 warning and the Python 3.9 refusal are checked on any computer.

    cd engine
    python -m unittest tests.test_install_script
"""
import contextlib
import importlib.util
import io
import subprocess
import sys
import types
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[2]
SCRIPT = ROOT / "requirements" / "install.py"


def load_install():
    spec = importlib.util.spec_from_file_location("tb_requirements_install", SCRIPT)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class InstallScriptTests(unittest.TestCase):

    def setUp(self):
        self.install = load_install()

    def run_script(self, *args, python=(3, 12), returncode=0):
        """Run install.main() as `python requirements/install.py <args>` on a simulated Python.
        Returns (exit code or message, printed text, the pip commands and how they were run)."""
        calls = []

        def fake_run(command, **kwargs):
            calls.append((command, kwargs))
            return subprocess.CompletedProcess(command, returncode)

        fake_sys = types.SimpleNamespace(version_info=(*python, 0, "final", 0), executable=sys.executable,
                                         exit=sys.exit)
        out = io.StringIO()
        with mock.patch.object(self.install, "sys", fake_sys), \
                mock.patch.object(self.install.subprocess, "run", fake_run), \
                mock.patch.object(sys, "argv", ["install.py", *args]), \
                contextlib.redirect_stdout(out):
            try:
                result = self.install.main()
            except SystemExit as e:
                result = e.code
        return result, out.getvalue(), calls

    @staticmethod
    def pip_args(calls):
        return [command[3:] for command, _ in calls]            # after: python -m pip

    # ---------------------------------------------------------------- --quiet

    def test_quiet_reaches_both_installs_but_not_pip_check(self):
        result, _, calls = self.run_script("web", "--quiet")
        self.assertEqual(result, 0)
        installs, check = self.pip_args(calls)[:2], self.pip_args(calls)[2]
        self.assertEqual(len(calls), 3)
        for args in installs:
            self.assertEqual(args[0], "install")
            self.assertEqual(args.count("--quiet"), 1)         # one -q: pip's warnings and errors still shown
            self.assertNotIn("-qq", args)
        self.assertEqual(check, ["check"])                    # pip check is never quieted

    def test_without_quiet_the_commands_are_unchanged(self):
        """CI runs install.py ci / demo without --quiet: exactly the commands from before the option existed."""
        for name in ("ci", "web", "demo"):
            result, _, calls = self.run_script(name)
            self.assertEqual(result, 0)
            args = self.pip_args(calls)
            self.assertFalse(any("--quiet" in a or "-q" in a for a in args), args)
            lock = str(ROOT / "requirements" / f"{name}-py311.lock")
            self.assertEqual(args[0], ["install", "--no-input", "--require-hashes", "--only-binary", ":all:",
                                       "-r", lock])
            self.assertEqual(args[1][:4], ["install", "--no-input", "--no-deps", "--no-build-isolation"])
            self.assertEqual(args[2], ["check"])

    def test_pip_output_is_never_captured_or_hidden(self):
        """pip writes straight to the screen: its warnings, errors and the pip check result cannot be swallowed."""
        _, _, calls = self.run_script("web", "--quiet")
        for _, kwargs in calls:
            for stream in ("stdout", "stderr", "capture_output"):
                self.assertNotIn(stream, kwargs)

    def test_a_failing_pip_still_stops_the_install_in_quiet_mode(self):
        result, _, calls = self.run_script("web", "--quiet", returncode=1)
        self.assertEqual(len(calls), 1)                       # stopped at the first failure
        self.assertIn("Failed:", str(result))

    def test_the_lock_line_is_printed_in_quiet_mode(self):
        _, printed, _ = self.run_script("web", "--quiet")
        self.assertIn("Python 3.12: installing 'web' from requirements/web-py311.lock (the CI-tested versions)",
                      printed)
        self.assertNotIn("LEGACY", printed)

    # ---------------------------------------------------------------- legacy Python (simulated)

    def test_python_310_warning_before_and_after_even_when_quiet(self):
        for args in (("web",), ("web", "--quiet")):
            result, printed, calls = self.run_script(*args, python=(3, 10))
            self.assertEqual(result, 0)
            self.assertIn("requirements/web-py310.lock (LEGACY: pinned and hashed, but NOT tested in CI)", printed)
            self.assertEqual(printed.count(self.install.LEGACY_WARNING), 2, args)
            self.assertIn("KNOWN UNRESOLVED VULNERABILITIES", printed)
            self.assertEqual(len(calls), 3)
            self.assertEqual(self.pip_args(calls)[2], ["check"])

    def test_python_39_is_refused_for_web_before_anything_is_installed(self):
        for args in (("web",), ("web", "--quiet"), ("ci", "--quiet")):
            result, _, calls = self.run_script(*args, python=(3, 9))
            self.assertEqual(calls, [], args)
            self.assertIn("is not supported", str(result))
            self.assertIn("Nothing was installed", str(result))

    def test_python_39_demo_uses_its_legacy_lock_with_the_warning(self):
        result, printed, _ = self.run_script("demo", "--quiet", python=(3, 9))
        self.assertEqual(result, 0)
        self.assertIn("requirements/demo-py39.lock", printed)
        self.assertEqual(printed.count(self.install.LEGACY_WARNING), 2)

    # ---------------------------------------------------------------- dry run and options

    def test_dry_run_installs_nothing_with_or_without_quiet(self):
        for args in (("web", "--dry-run"), ("web", "--dry-run", "--quiet")):
            result, printed, calls = self.run_script(*args)
            self.assertEqual(result, 0)
            self.assertEqual(calls, [])
            self.assertIn("web-py311.lock", printed)

    def test_dry_run_on_python_310_still_warns(self):
        _, printed, calls = self.run_script("web", "--dry-run", "--quiet", python=(3, 10))
        self.assertEqual(calls, [])
        self.assertEqual(printed.count(self.install.LEGACY_WARNING), 1)   # once: nothing to scroll it away

    def test_unknown_options_are_still_refused(self):
        with contextlib.redirect_stderr(io.StringIO()):
            result, _, calls = self.run_script("web", "--bogus")
        self.assertEqual(result, 2)                           # argparse's usage error
        self.assertEqual(calls, [])

    def test_help_mentions_quiet(self):
        text = subprocess.run([sys.executable, str(SCRIPT), "--help"], capture_output=True, text=True, check=True)
        self.assertIn("--quiet", text.stdout)
        self.assertIn("--dry-run", text.stdout)


if __name__ == "__main__":
    unittest.main()
