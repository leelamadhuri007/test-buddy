"""Vulnerability audit of Test Buddy's Python dependencies with pip-audit. See requirements/README.md.

    python requirements/audit.py --requirements installed.txt --tier required     (CI: fails the required check)
    python requirements/audit.py --tier legacy                                     (CI: legacy report)

--tier required audits every lockfile for Python 3.11+, --tier legacy every lockfile for an older Python (the list
of lockfiles and their Pythons is requirements/lock.py's LOCKS, so each lockfile is in exactly one tier).

--requirements audits a pinned requirements file (e.g. "pip freeze" of what CI installed). --locks audits every
version pinned in the matching lockfiles, whatever Python or operating system an entry is for (pip-audit on the
lockfile itself would skip entries for other Pythons and platforms). Every finding is printed with its advisory ID,
aliases, severity (looked up in the OSV database), package, version, fixed versions and the lockfiles that pin it.
Nothing is ignored or suppressed. Exit status: 0 = no known vulnerability, 1 = vulnerabilities found, 2 = the audit
is incomplete (pip-audit failed or skipped a package, a lockfile is missing, a severity lookup failed): also a
failure, an incomplete audit never passes.

Run it with a Python that has pip-audit installed (CI: the tools environment from requirements/tools-py311.lock).
"""
import argparse
import fnmatch
import json
import os
import re
import subprocess
import sys
import tempfile
import urllib.error
import urllib.request
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import lock  # noqa: E402  (requirements/lock.py: the list of lockfiles and the lockfile reader)

OSV_URL = "https://api.osv.dev/v1/vulns/"
LEGACY_NOTE = ("LEGACY COMPATIBILITY ENVIRONMENTS (Python 3.10 / 3.9): pinned and hashed, NOT tested in CI, with "
               "known unresolved vulnerabilities. The fixed releases need Python 3.11+ (or 3.10+). Not recommended "
               "for production or a hosted (SaaS) Test Buddy: use Python 3.11 or newer.")


REQUIRED_FROM = (3, 11)  # lockfiles for this Python and newer are in the required tier


def tier_locks(tier):
    """Lockfile names of a tier, from requirements/lock.py's LOCKS."""
    chosen = []
    for targets in lock.LOCKS.values():
        for name, python in targets:
            required = tuple(int(x) for x in python.split(".")) >= REQUIRED_FROM
            if required == (tier == "required"):
                chosen.append(name)
    return chosen


def lock_pins(patterns):
    """{(name, version): [lockfiles]} for every entry of every lockfile whose name matches a pattern."""
    pins = {}
    names = [name for targets in lock.LOCKS.values() for name, _ in targets]
    chosen = [n for n in names if any(fnmatch.fnmatch(n, p) for p in patterns)]
    if patterns and not chosen:
        print(f"audit: no lockfile matches {patterns}", file=sys.stderr)
        sys.exit(2)
    for name in chosen:
        path = lock.REQ / name
        if not path.is_file():
            print(f"audit: {name} is missing", file=sys.stderr)
            sys.exit(2)
        for pkg, version, _, _ in lock.parse_lock(lock.normalised(path)):
            pins.setdefault((pkg, version), []).append(name)
    return pins, chosen


def canonical(name):
    return re.sub(r"[-_.]+", "-", name).lower()


def run_pip_audit(requirement_file, tmp):
    out = Path(tmp) / (Path(requirement_file).stem + "-audit.json")
    command = [sys.executable, "-m", "pip_audit", "-r", str(requirement_file), "--no-deps", "--disable-pip",
               "--format", "json", "--output", str(out), "--progress-spinner", "off"]
    result = subprocess.run(command, capture_output=True, text=True, encoding="utf-8", errors="replace")
    if result.returncode not in (0, 1) or not out.is_file():
        print(f"audit: pip-audit could not run on {requirement_file} (exit {result.returncode}):\n"
              f"{result.stdout}\n{result.stderr}", file=sys.stderr)
        sys.exit(2)
    data = json.loads(out.read_text(encoding="utf-8"))
    # every pinned requirement must have been checked: one that pip-audit left out is an incomplete audit
    wanted = {canonical(line.split("==")[0]) for line in Path(requirement_file).read_text(encoding="utf-8").splitlines()
              if "==" in line and not line.lstrip().startswith("#")}
    checked = {canonical(d["name"]) for d in data.get("dependencies", [])}
    if not wanted or wanted - checked:
        print(f"audit: pip-audit did not check {sorted(wanted - checked) or 'anything'} from {requirement_file}",
              file=sys.stderr)
        sys.exit(2)
    skipped = [d for d in data.get("dependencies", []) if d.get("skip_reason")]
    if skipped:
        print("audit: pip-audit could not check: " + ", ".join(f"{d['name']} ({d['skip_reason']})" for d in skipped),
              file=sys.stderr)
        sys.exit(2)
    return data.get("dependencies", []), len(data.get("dependencies", []))


_osv_cache = {}


_osv_failures = []
_osv_down = False


def osv_record(advisory):
    """The OSV record, None if OSV has no record of this ID; a lookup that fails is recorded (incomplete audit)."""
    global _osv_down
    if advisory not in _osv_cache and _osv_down:
        _osv_failures.append(f"{advisory}: not looked up, OSV unreachable")
        _osv_cache[advisory] = None
    if advisory not in _osv_cache:
        record = None
        for attempt in range(3):
            try:
                with urllib.request.urlopen(OSV_URL + advisory, timeout=20) as response:
                    record = json.load(response)
                break
            except urllib.error.HTTPError as error:
                if error.code == 404:
                    break
                failure = f"{advisory}: HTTP {error.code}"
            except Exception as error:  # noqa: BLE001  (network error)
                failure = f"{advisory}: {error}"
        else:
            _osv_failures.append(failure)
            if "HTTP" not in failure:  # unreachable: the remaining lookups fail fast, and are listed as failed
                _osv_down = True
        _osv_cache[advisory] = record
    return _osv_cache[advisory]


def severity(vuln_id, aliases):
    """Severity from OSV: the GitHub advisory rating (LOW / MODERATE / HIGH / CRITICAL) where one exists, with the
    CVSS vector when the advisory has one; otherwise the CVSS vector alone; otherwise 'unknown'."""
    ids = list(dict.fromkeys([a for a in aliases if a.startswith("GHSA-")] + [vuln_id] + list(aliases)))
    rating, vector = None, None
    for advisory in ids:
        record = osv_record(advisory)
        if not record:
            continue
        rating = rating or (record.get("database_specific") or {}).get("severity")
        scores = [s.get("score") for s in record.get("severity") or [] if s.get("score")]
        vector = vector or (scores[0] if scores else None)
        if rating and vector:
            break
    if rating:
        return f"{rating.upper()} ({vector})" if vector else rating.upper()
    if vector:
        return f"CVSS {vector}"
    if any(f.split(":")[0] in ids for f in _osv_failures):
        return "LOOKUP FAILED (see below)"
    return "unknown (no rating in OSV)"


def main():
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--requirements", action="append", default=[], metavar="FILE",
                        help="a pinned requirements file to audit, e.g. pip freeze output (repeatable)")
    parser.add_argument("--locks", action="append", default=[], metavar="GLOB",
                        help="audit every version pinned in the lockfiles matching GLOB, e.g. '*-py311.lock' (repeatable)")
    parser.add_argument("--tier", choices=["required", "legacy"],
                        help="audit every lockfile of a tier: required = Python 3.11+, legacy = older Pythons; "
                             "legacy also labels the report as legacy compatibility environments")
    parser.add_argument("--summary", metavar="FILE", default=os.environ.get("GITHUB_STEP_SUMMARY"),
                        help="also append a Markdown report to FILE (default: $GITHUB_STEP_SUMMARY in GitHub Actions)")
    args = parser.parse_args()
    if not args.requirements and not args.locks and not args.tier:
        parser.error("give --requirements, --tier and/or --locks")
    args.legacy = args.tier == "legacy"
    patterns = args.locks + (tier_locks(args.tier) if args.tier else [])

    pins, lockfiles = lock_pins(patterns)
    findings, audited = [], 0
    with tempfile.TemporaryDirectory() as tmp:
        sources = [(Path(f), {}) for f in args.requirements]
        # pip-audit accepts each package only once per file: one file per "round" of versions
        by_name = {}
        for (pkg, version) in pins:
            by_name.setdefault(pkg, []).append(version)
        for i in range(max((len(v) for v in by_name.values()), default=0)):
            path = Path(tmp) / f"lock-pins-{i + 1}.txt"
            path.write_text("".join(f"{p}=={sorted(v)[i]}\n" for p, v in sorted(by_name.items()) if len(v) > i),
                            encoding="utf-8")
            sources.append((path, pins))
        for path, where in sources:
            deps, count = run_pip_audit(path, tmp)
            audited += count
            label = path.name if where else f"{path}"
            for dep in deps:
                for vuln in dep.get("vulns", []):
                    locks_with_it = where.get((dep["name"].lower(), dep["version"])) if where else None
                    findings.append({
                        "package": dep["name"], "version": dep["version"], "id": vuln["id"],
                        "aliases": vuln.get("aliases") or [], "fix": vuln.get("fix_versions") or [],
                        "where": ", ".join(sorted(set(locks_with_it))) if locks_with_it else label,
                    })

    title = ("Legacy Python 3.10 / 3.9 lockfiles" if args.legacy else "Required audit") + \
        f": {audited} package versions checked" + (f" from {len(lockfiles)} lockfiles" if lockfiles else "") + \
        (f" + {len(args.requirements)} requirements file(s)" if args.requirements else "")
    print("=" * 100 + "\n" + title)
    if args.legacy:
        print(LEGACY_NOTE)
    print("Lockfiles: " + (", ".join(lockfiles) or "none") + "\n" + "=" * 100)
    unique = {}
    for f in findings:
        unique.setdefault((f["package"], f["version"], f["id"]), f)
    rows = sorted(unique.values(), key=lambda f: (f["package"].lower(), f["version"], f["id"]))
    for f in rows:
        f["severity"] = severity(f["id"], f["aliases"])
        print(f"{f['package']}=={f['version']}  {f['id']}  severity: {f['severity']}\n"
              f"    aliases: {', '.join(f['aliases']) or '-'}\n"
              f"    fixed in: {', '.join(f['fix']) or 'no fixed release'}\n"
              f"    pinned in: {f['where']}")
    packages = sorted({(f["package"], f["version"]) for f in rows})
    if rows:
        print("=" * 100 + f"\n{len(rows)} known vulnerabilities in {len(packages)} package versions: "
              + ", ".join(f"{p}=={v}" for p, v in packages))
        if args.legacy:
            print(LEGACY_NOTE)
    else:
        print("No known vulnerabilities found.")

    if args.summary:
        with open(args.summary, "a", encoding="utf-8") as out:
            out.write(f"### {title}\n\n")
            if args.legacy:
                out.write(f"> **{LEGACY_NOTE}**\n\n")
            if rows:
                out.write("| Package | Version | Advisory | Aliases | Severity | Fixed in | Pinned in |\n|---|---|---|---|---|---|---|\n")
                for f in rows:
                    out.write(f"| {f['package']} | {f['version']} | {f['id']} | {', '.join(f['aliases'])} | "
                              f"{f['severity']} | {', '.join(f['fix']) or 'no fixed release'} | {f['where']} |\n")
                out.write(f"\n**{len(rows)} known vulnerabilities in {len(packages)} package versions.**\n\n")
            else:
                out.write("No known vulnerabilities found.\n\n")
    if rows and args.legacy and os.environ.get("GITHUB_ACTIONS") == "true":
        # an annotation on the run, so the legacy findings show on the pull request and are never hidden
        print(f"::warning title=Legacy Python 3.10/3.9 lockfiles::{len(rows)} known unresolved vulnerabilities in "
              + ", ".join(f"{p}=={v}" for p, v in packages) + ". Not recommended for production or hosted use.")
    if _osv_failures:
        print("=" * 100 + f"\nINCOMPLETE: the severity of {len(_osv_failures)} advisories could not be looked up in OSV "
              "(listed above as LOOKUP FAILED):\n  " + "\n  ".join(_osv_failures), file=sys.stderr)
        return 2
    return 1 if rows else 0


if __name__ == "__main__":
    sys.exit(main())
