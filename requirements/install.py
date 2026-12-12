"""Install Test Buddy from the hashed lockfiles that match the running Python. See requirements/README.md.

    python requirements/install.py ci      engine with every extra + web backend with tests (CI "tests", "dependency-audit")
    python requirements/install.py web     web backend with tests, no Claude package (web\\setup.ps1)
    python requirements/install.py demo    engine with the visual and web extras only (CI "demo-plans")

Run it with the Python of the environment to install into. It picks requirements/<set>-py<version>.lock for that
Python, refuses a Python the set does not support, installs only the locked packages (every hash checked, wheels only,
nothing outside the lock), then Test Buddy's own packages from this repository without dependencies, then runs
"pip check". Uses only pip; no other tool is needed.
"""
import argparse
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
REQ = ROOT / "requirements"

# set -> (Test Buddy packages installed from this repository, [(lock file, lowest Python)]); highest Python first.
# Keep in step with LOCKS in requirements/lock.py.
SETS = {
    "ci": (["engine", "web/backend"], [("ci-py311.lock", (3, 11)), ("ci-py310.lock", (3, 10))]),
    "web": (["engine", "web/backend"], [("web-py311.lock", (3, 11)), ("web-py310.lock", (3, 10))]),
    "demo": (["engine"], [("demo-py311.lock", (3, 11)), ("demo-py310.lock", (3, 10)), ("demo-py39.lock", (3, 9))]),
}
CI_TESTED = (3, 11)   # the py311 locks hold the versions CI tests (on Python 3.12); older locks are not tested in CI


def pick_lock(name, python):
    for lock, lowest in SETS[name][1]:
        if python >= lowest:
            return REQ / lock, lowest
    lowest = SETS[name][1][-1][1]
    sys.exit(f"Python {python[0]}.{python[1]} is not supported for the '{name}' install: it needs Python "
             f"{lowest[0]}.{lowest[1]} or newer. Nothing was installed.")


def pip(*args):
    command = [sys.executable, "-m", "pip", *args]
    print("+ " + " ".join(command), flush=True)
    if subprocess.run(command, cwd=ROOT).returncode != 0:
        sys.exit(f"Failed: {' '.join(command)}")


LEGACY_WARNING = "\n".join([
    "",
    "!" * 100,
    "WARNING: Python 3.10 / 3.9 is a LEGACY COMPATIBILITY ENVIRONMENT with KNOWN UNRESOLVED VULNERABILITIES (for example",
    "in Pillow; the fixed releases need Python 3.11+). Not recommended for production or a hosted Test Buddy.",
    "Use Python 3.11 or newer. See requirements/README.md.",
    "!" * 100,
])


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("set", choices=sorted(SETS), help="which set of packages to install")
    parser.add_argument("--dry-run", action="store_true", help="only print which lock would be used")
    parser.add_argument("--quiet", action="store_true",
                        help="less pip output while installing (the lock line, warnings, errors and pip check stay)")
    args = parser.parse_args()

    python = sys.version_info[:2]
    lock, lowest = pick_lock(args.set, python)
    if not lock.is_file():
        sys.exit(f"{lock.relative_to(ROOT)} is missing. Nothing was installed.")
    note = "the CI-tested versions" if lowest >= CI_TESTED else "LEGACY: pinned and hashed, but NOT tested in CI"
    print(f"Python {python[0]}.{python[1]}: installing '{args.set}' from {lock.relative_to(ROOT).as_posix()} ({note})")
    legacy = lowest < CI_TESTED
    if legacy:
        print(LEGACY_WARNING, flush=True)
    if args.dry_run:
        return 0

    # --quiet: one -q for the two installs only (pip still prints its warnings and errors); never for pip check, and
    # the lock line and the legacy warning above and below are printed here, not by pip.
    quiet = ["--quiet"] if args.quiet else []
    # 1. Only the locked third-party packages: every file's hash must match, and only wheels (no package is built,
    #    so no unpinned build tools are fetched).
    pip("install", *quiet, "--no-input", "--require-hashes", "--only-binary", ":all:", "-r", str(lock))
    # 2. Test Buddy itself, editable, without dependencies (they all came from the lock) and with the locked
    #    setuptools as the build backend.
    editables = [x for path in SETS[args.set][0] for x in ("-e", str(ROOT / path))]
    pip("install", *quiet, "--no-input", "--no-deps", "--no-build-isolation", *editables)
    # 3. Every declared dependency is present in a compatible version (a dependency missing from the lock fails here).
    pip("check")
    if legacy:
        print(LEGACY_WARNING, flush=True)  # again at the end, so pip's output does not hide it
    return 0


if __name__ == "__main__":
    sys.exit(main())
