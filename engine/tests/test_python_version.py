"""One minimum Python everywhere (3.11), and nothing left behind for older ones. No network, nothing is installed.

    cd engine
    python -m unittest tests.test_python_version
"""
import contextlib
import importlib.util
import io
import re
import sys
import tempfile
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

    def run_audit(self, *args, vulnerable=(), locks=None, vulns=None):
        """vulns: {package: [pip-audit vulnerability records]}, for every version of that package."""
        audit, seen = load("audit"), []

        def fake_pip_audit(path, tmp):
            deps = []
            for line in Path(path).read_text(encoding="utf-8").splitlines():
                name, version = line.split("==")
                seen.append((name, version))
                found = [{"id": "TEST-1", "aliases": [], "fix_versions": ["99"]}] if name in vulnerable else []
                deps.append({"name": name, "version": version, "vulns": found + (vulns or {}).get(name, [])})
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


class TemporaryExceptionTests(unittest.TestCase):
    """The one reviewed, temporary exception (Pillow's ImageMath crash, GHSA-rr9w-vmjp-9cg9): accepted for that exact
    advisory of that exact version while it has no fixed release, and visible; nothing else gets through."""

    GHSA, CVE = "GHSA-rr9w-vmjp-9cg9", "CVE-2026-137940"
    IMAGEMATH = {"id": CVE, "aliases": [GHSA], "fix_versions": []}
    run_audit = AuditTests.run_audit

    def test_this_exact_advisory_is_accepted_and_shown(self):
        for record in (self.IMAGEMATH, {"id": self.GHSA, "aliases": [self.CVE], "fix_versions": []}):
            result, printed, _ = self.run_audit("--all-locks", vulns={"pillow": [record]})
            self.assertEqual(result, 0, printed)
            self.assertIn("ACCEPTED (temporary exception, does not fail the audit): pillow==13.0.0", printed)
            self.assertIn(self.GHSA, printed)
            self.assertIn("why accepted: CVE-2026-137940", printed)
            self.assertIn("No known vulnerabilities found, apart from 1 temporarily accepted", printed)

    def test_another_pillow_advisory_still_fails(self):
        other = {"id": "GHSA-aaaa-bbbb-cccc", "aliases": ["CVE-2026-1"], "fix_versions": []}
        result, printed, _ = self.run_audit("--all-locks", vulns={"pillow": [self.IMAGEMATH, other]})
        self.assertEqual(result, 1, printed)
        self.assertIn("pillow==13.0.0  GHSA-aaaa-bbbb-cccc  severity: HIGH", printed)
        self.assertIn("1 known vulnerabilities in 1 package versions: pillow==13.0.0 (1 temporarily accepted", printed)

    def test_other_packages_still_fail_even_with_the_same_advisory_id(self):
        for vulns in ({"urllib3": [self.IMAGEMATH]}, {"urllib3": [{"id": "PYSEC-1", "aliases": [], "fix_versions": []}]}):
            result, printed, _ = self.run_audit("--all-locks", vulns=vulns)
            self.assertEqual(result, 1, printed)
            self.assertNotIn("ACCEPTED (", printed)

    def test_another_pillow_version_still_fails(self):
        with tempfile.TemporaryDirectory() as folder:
            pins = Path(folder) / "installed.txt"
            pins.write_text("pillow==12.2.0\n", encoding="utf-8")
            result, printed, _ = self.run_audit("--requirements", str(pins), vulns={"pillow": [self.IMAGEMATH]})
        self.assertEqual(result, 1, printed)
        self.assertIn("pillow==12.2.0  CVE-2026-137940", printed)

    def test_it_ends_when_a_fixed_release_exists(self):
        fixed = {**self.IMAGEMATH, "fix_versions": ["13.0.1"]}
        result, printed, _ = self.run_audit("--all-locks", vulns={"pillow": [fixed]})
        self.assertEqual(result, 1, printed)
        self.assertIn("a fixed release exists, so its temporary exception no longer applies", printed)

    def test_it_cannot_become_a_general_bypass(self):
        audit = load("audit")
        self.assertEqual(set(audit.ACCEPTED), {("pillow", "13.0.0", self.GHSA)})   # a new entry needs review here
        for package, version, advisory in audit.ACCEPTED:
            self.assertRegex(version, r"^\d+(\.\d+)*$")                          # an exact version, no range
            self.assertRegex(advisory, r"^GHSA(-[23456789cfghjmpqrvwx]{4}){3}$")  # one advisory, no pattern
            self.assertNotRegex(package, r"[*?\[\]]")
        self.assertNotIn("ignore-vuln", (REQ / "audit.py").read_text(encoding="utf-8"))  # pip-audit's own bypass

    def test_test_buddy_does_not_use_imagemath(self):
        """The reason for the exception: if Test Buddy starts using ImageMath, the exception must go."""
        users = []
        for folder in ("engine", "web", "requirements", "test-agent", "qa-tools"):
            for path in (ROOT / folder).rglob("*.py"):
                if {"node_modules", "__pycache__"} & set(path.parts) or path.name in ("audit.py", Path(__file__).name):
                    continue
                if re.search(r"\bImageMath\b", path.read_text(encoding="utf-8", errors="replace")):
                    users.append(str(path.relative_to(ROOT)))
        self.assertEqual(users, [])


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
