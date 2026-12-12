"""Generate or check Test Buddy's Python lockfiles (requirements/*.lock). See requirements/README.md.

    python requirements/lock.py                      regenerate every lock; keeps the pinned versions where possible
    python requirements/lock.py --check              fail if a lock is missing, out of date or edited by hand (CI)
    python requirements/lock.py --upgrade-package X  move package X to its newest allowed version, on purpose

Uses uv at the version pinned in requirements/tools.in, run as "python -m uv" from the virtual environment that runs
this script. uv never downloads or installs a Python interpreter here, ignores uv config files on the machine, and keeps
its cache inside that virtual environment (unless UV_CACHE_DIR is set).
"""
import argparse
import os
import re
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
REQ = ROOT / "requirements"
INDEX_URL = "https://pypi.org/simple"
COMPILE_COMMAND = "python requirements/lock.py"
OWN_PACKAGES = ["testbuddy", "testbuddy-web"]   # installed from this repository, never from a lock

# input file -> [(lock file, lowest Python version the lock is for)]
# requirements/install.py picks the lock with the highest version that is not above the running Python.
LOCKS = {
    "ci.in": [("ci-py311.lock", "3.11"), ("ci-py310.lock", "3.10")],
    "web.in": [("web-py311.lock", "3.11"), ("web-py310.lock", "3.10")],
    "demo.in": [("demo-py311.lock", "3.11"), ("demo-py310.lock", "3.10"), ("demo-py39.lock", "3.9")],
    "tools.in": [("tools-py311.lock", "3.11")],
}


def pinned_uv_version():
    match = re.search(r"^uv==(\S+)", (REQ / "tools.in").read_text(encoding="utf-8"), re.M)
    if not match:
        sys.exit("requirements/tools.in has no 'uv==<version>' pin.")
    return match.group(1)


def uv_environment():
    env = os.environ.copy()
    for name in ("UV_INDEX_URL", "UV_EXTRA_INDEX_URL", "UV_INDEX", "UV_DEFAULT_INDEX", "UV_FIND_LINKS"):
        env.pop(name, None)                      # resolve from PyPI only, the same everywhere
    env["UV_PYTHON_DOWNLOADS"] = "never"         # only interpreters already installed; never fetch one
    env.setdefault("UV_CACHE_DIR", str(Path(sys.prefix) / "uv-cache"))
    env.setdefault("UV_PYTHON_INSTALL_DIR", str(Path(sys.prefix) / "uv-python"))
    env.setdefault("UV_TOOL_DIR", str(Path(sys.prefix) / "uv-tools"))
    return env


def run_uv(args, env):
    return subprocess.run([sys.executable, "-m", "uv", *args], cwd=ROOT, env=env)


def check_uv(env):
    want = pinned_uv_version()
    try:
        out = subprocess.run([sys.executable, "-m", "uv", "--version"], cwd=ROOT, env=env,
                             capture_output=True, text=True, check=True).stdout
    except (OSError, subprocess.CalledProcessError):
        sys.exit(f"uv is not installed in this environment ({sys.executable}). Install the pinned version:\n"
                 f"  {sys.executable} -m pip install --require-hashes -r requirements/tools-py311.lock\n"
                 f"or, the first time: {sys.executable} -m pip install uv=={want}")
    have = out.split()[1] if len(out.split()) > 1 else out.strip()
    if have != want:
        sys.exit(f"uv {have} is installed, but requirements/tools.in pins uv {want}. Install uv {want} first.")


def compile_lock(in_file, out_path, python_version, env, extra):
    args = ["pip", "compile", f"requirements/{in_file}", "--universal", "--python-version", python_version,
            "--generate-hashes", "--no-config", "--default-index", INDEX_URL, "--python", sys.executable,
            "--custom-compile-command", COMPILE_COMMAND, "--quiet", "-o", str(out_path)]
    for name in OWN_PACKAGES:
        args += ["--no-emit-package", name]
    return run_uv(args + extra, env).returncode


def normalised(path):
    return path.read_text(encoding="utf-8").replace("\r\n", "\n")


def parse_lock(text):
    """The lock's entries as a set of (name, version, marker, hashes); comments and layout are ignored."""
    entries, current = set(), None
    for line in text.splitlines() + [""]:
        match = re.match(r"^([A-Za-z0-9][A-Za-z0-9._-]*)==([^\s;\\]+)(?:\s*;\s*([^\\]+?))?\s*\\?\s*$", line)
        if match or not line.startswith(" "):
            if current:
                entries.add((current[0], current[1], current[2], frozenset(current[3])))
            current = [match.group(1).lower(), match.group(2), (match.group(3) or "").strip(), set()] if match else None
        elif current and "--hash=sha256:" in line:
            current[3].add(line.split("sha256:", 1)[1].strip(" \\"))
    return entries


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--check", action="store_true", help="only check that every lock is present and up to date")
    parser.add_argument("--upgrade-package", action="append", default=[], metavar="NAME",
                        help="allow this package to move to its newest allowed version (repeatable)")
    parser.add_argument("--constraint", action="append", default=[], metavar="FILE",
                        help="extra constraints file, e.g. to start from the versions a CI run tested")
    args = parser.parse_args()
    if args.check and (args.upgrade_package or args.constraint):
        parser.error("--check cannot be combined with --upgrade-package or --constraint")

    env = uv_environment()
    check_uv(env)
    extra = [x for name in args.upgrade_package for x in ("--upgrade-package", name)]
    extra += [x for path in args.constraint for x in ("-c", str(Path(path).resolve()))]

    known = {lock for targets in LOCKS.values() for lock, _ in targets}
    stray = sorted(p.name for p in REQ.glob("*.lock") if p.name not in known)
    problems = [f"{name}: not listed in requirements/lock.py (remove it or add it to LOCKS)" for name in stray]

    for in_file, targets in LOCKS.items():
        if not (REQ / in_file).is_file():
            problems.append(f"{in_file}: missing")
            continue
        for lock, python_version in targets:
            path = REQ / lock
            if not args.check:
                print(f"locking {lock} (Python >= {python_version}) from {in_file}")
                if compile_lock(in_file, path, python_version, env, extra) != 0:
                    problems.append(f"{lock}: uv could not resolve it (see the output above)")
                continue
            if not path.is_file():
                problems.append(f"{lock}: missing. Run: {COMPILE_COMMAND}")
                continue
            committed = parse_lock(normalised(path))
            with tempfile.TemporaryDirectory() as tmp:
                # Resolve again into a NEW file, so uv takes nothing (in particular no hashes) from the committed
                # lock. Its versions are passed as constraints, so only a real change shows: a dependency added or
                # removed in a pyproject.toml / *.in file, a version or marker edited by hand, or a wrong hash.
                pins = Path(tmp) / "pins.txt"
                pins.write_text("".join(f"{n}=={v}{' ; ' + m if m else ''}\n" for n, v, m, _ in committed), encoding="utf-8")
                fresh = Path(tmp) / lock
                if compile_lock(in_file, fresh, python_version, env, ["-c", str(pins)]) != 0:
                    problems.append(f"{lock}: does not match {in_file} / the pyproject.toml files (uv could not "
                                    f"resolve it with these pins; see the output above). Run: {COMPILE_COMMAND}")
                    continue
                regenerated = parse_lock(normalised(fresh))
            if committed != regenerated:
                for label, entries in (("only in the committed lock", committed - regenerated),
                                       ("only in a fresh resolution", regenerated - committed)):
                    for n, v, m, hashes in sorted(entries):
                        print(f"  {lock}: {label}: {n}=={v}{' ; ' + m if m else ''} ({len(hashes)} hashes)")
                problems.append(f"{lock}: out of date with {in_file} / the pyproject.toml files, or edited by hand. "
                                f"Run: {COMPILE_COMMAND}")
            else:
                print(f"ok  {lock}  ({len(committed)} pins, {sum(len(e[3]) for e in committed)} hashes re-checked)")

    if problems:
        print("\nLockfile problems:\n  " + "\n  ".join(problems), file=sys.stderr)
        return 1
    print("All lockfiles are present and up to date." if args.check else "Done. Review the changes with: git diff requirements/")
    return 0


if __name__ == "__main__":
    sys.exit(main())
