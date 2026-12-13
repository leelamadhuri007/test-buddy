"""One minimum Python everywhere (3.11), and nothing left behind for older ones. No network, nothing is installed.

    cd engine
    python -m unittest tests.test_python_version
"""
import contextlib
import importlib.util
import io
import re
import sys
import tomllib
import types
import unittest
from pathlib import Path
from unittest import mock

from testbuddy import doctor

ROOT = Path(__file__).resolve().parents[2]
REQ = ROOT / "requirements"
MINIMUM = (3, 11)


def load(name):
    """A script from requirements/, loaded without leaving 'lock' or the folder behind for other tests."""
    spec = importlib.util.spec_from_file_location(f"tb_requirements_{name}", REQ / f"{name}.py")
    module = importlib.util.module_from_spec(spec)
    with mock.patch.object(sys, "path", list(sys.path)), mock.patch.dict(sys.modules):
        spec.loader.exec_module(module)
    return module


class OneMinimumTests(unittest.TestCase):

    def test_the_packages_declare_it_without_an_upper_limit(self):
        for project in ("engine", "web/backend"):
            data = tomllib.loads((ROOT / project / "pyproject.toml").read_text(encoding="utf-8"))
            self.assertEqual(data["project"]["requires-python"], ">=3.11", project)

    def test_the_locks_and_the_installer_use_it(self):
        lock, install = load("lock"), load("install")
        for in_file, targets in lock.LOCKS.items():
            self.assertEqual([python for _, python in targets], ["3.11"], in_file)
        for name, (_, targets) in install.SETS.items():
            self.assertEqual([python for _, python in targets], [MINIMUM], name)
            self.assertEqual([file for file, _ in targets], [file for file, _ in lock.LOCKS[f"{name}.in"]], name)

    def test_no_lockfile_is_left_out_of_the_list(self):
        listed = {name for targets in load("lock").LOCKS.values() for name, _ in targets}
        self.assertEqual({p.name for p in REQ.glob("*.lock")}, listed)

    def test_the_setup_script_checks_it(self):
        self.assertIn("sys.version_info < (3, 11)", (ROOT / "web" / "setup.ps1").read_text(encoding="utf-8"))

    def test_doctor_checks_it(self):
        for python, ok in (((3, 9), False), ((3, 10), False), ((3, 11), True), ((3, 12), True), ((3, 14), True)):
            fake = types.SimpleNamespace(version_info=(*python, 1, "final", 0), platform=sys.platform,
                                         version=f"{python[0]}.{python[1]}.1 (x)")
            with mock.patch.object(doctor, "sys", fake), mock.patch.object(doctor.shutil, "which", return_value=None), \
                    mock.patch.object(doctor.urllib.request, "urlopen", side_effect=OSError("no network in this test")):
                row = doctor.checks()[0]
            self.assertEqual((row["name"], row["ok"]), ("Python", ok), python)
            self.assertEqual("needs Python 3.11 or newer" in row["detail"], not ok, python)


class AuditTests(unittest.TestCase):
    """requirements/audit.py with pip-audit and the advisory database replaced: nothing can be left out or hidden."""

    def run_audit(self, *args, vulnerable=(), locks=None):
        audit, seen = load("audit"), []

        def fake_pip_audit(path, tmp):
            deps = []
            for line in Path(path).read_text(encoding="utf-8").splitlines():
                name, version = line.split("==")
                seen.append((name, version))
                vulns = [{"id": "TEST-1", "aliases": [], "fix_versions": ["99"]}] if name in vulnerable else []
                deps.append({"name": name, "version": version, "vulns": vulns})
            return deps, len(deps)

        out = io.StringIO()
        with mock.patch.object(audit, "run_pip_audit", fake_pip_audit), \
                mock.patch.object(audit, "severity", lambda *a: "HIGH"), \
                mock.patch.object(audit.lock, "LOCKS", audit.lock.LOCKS if locks is None else locks), \
                mock.patch.object(sys, "argv", ["audit.py", *args]), \
                mock.patch.dict("os.environ", {"GITHUB_STEP_SUMMARY": ""}), \
                contextlib.redirect_stdout(out), contextlib.redirect_stderr(out):
            try:
                result = audit.main()
            except SystemExit as e:
                result = e.code
        return result, out.getvalue(), seen

    def test_all_locks_checks_every_pin_of_every_lock(self):
        result, printed, seen = self.run_audit("--all-locks")
        self.assertEqual(result, 0, printed)
        pins = set()
        for path in REQ.glob("*.lock"):
            self.assertIn(path.name, printed)
            pins |= set(re.findall(r"^([A-Za-z0-9._-]+)==([^\s;\\]+)", path.read_text(encoding="utf-8"), re.M))
        self.assertGreater(len(pins), 50)
        self.assertEqual(set(seen), {(n.lower(), v) for n, v in pins})

    def test_a_vulnerability_fails_and_is_shown(self):
        result, printed, _ = self.run_audit("--all-locks", vulnerable=("pillow",))
        self.assertEqual(result, 1)
        self.assertIn("TEST-1  severity: HIGH", printed)
        self.assertIn("1 known vulnerabilities", printed)

    def test_nothing_to_audit_is_a_failure_not_an_all_clear(self):
        result, printed, _ = self.run_audit("--all-locks", locks={})
        self.assertEqual(result, 2)
        self.assertNotIn("No known vulnerabilities", printed)

    def test_the_old_legacy_report_is_gone(self):
        self.assertEqual(self.run_audit("--tier", "legacy")[0], 2)             # not a silent success


class WorkflowTests(unittest.TestCase):
    """The GitHub checks that main requires keep their names, and the audit cannot be made optional."""

    def setUp(self):
        self.text = (ROOT / ".github" / "workflows" / "test-buddy.yml").read_text(encoding="utf-8")

    def test_tests_and_demo_plans_run_on_both_pythons(self):
        for check in ("tests", "demo-plans"):
            self.assertRegex(self.text, rf'check: {check}, python: "3\.12"')
            self.assertRegex(self.text, rf'check: {check}-python-311, python: "3\.11"')
        self.assertRegex(self.text, r"(?m)^  dependency-audit:$")

    def test_no_check_is_allowed_to_fail_quietly(self):
        self.assertNotIn("continue-on-error", self.text)
        self.assertIn("--all-locks", self.text)


if __name__ == "__main__":
    unittest.main()
