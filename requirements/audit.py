"""Vulnerability audit of Test Buddy's Python dependencies with pip-audit. See requirements/README.md.

    python requirements/audit.py --requirements installed.txt --all-locks     (CI: fails the required check)

--all-locks audits every lockfile in requirements/lock.py's LOCKS, whatever Python it is for: no lockfile is left out.

--requirements audits a pinned requirements file (e.g. "pip freeze" of what CI installed). --locks audits every
version pinned in the matching lockfiles, whatever Python or operating system an entry is for (pip-audit on the
lockfile itself would skip entries for other Pythons and platforms). Every finding is printed with its advisory ID,
aliases, severity (looked up in the OSV database), package, version, fixed versions and the lockfiles that pin it.
Nothing is ignored or suppressed, except the reviewed, temporary exceptions in ACCEPTED below: each is printed as
ACCEPTED with its reason, and only for its exact package, version and advisory while no fixed release exists.
Exit status: 0 = no known vulnerability (apart from ACCEPTED ones), 1 = vulnerabilities found, 2 = the audit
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

# Temporary, reviewed exceptions: (package, exact version, advisory ID) -> why it is accepted. An exception applies
# only to that one advisory of that one version, and only while the advisory has no fixed release: once one exists,
# the finding fails the audit again until the package is upgraded and the entry removed. See requirements/README.md
# ("Temporary exception"); a test lists the allowed entries, so a new one cannot be added without review.
ACCEPTED = {
    ("pillow", "13.0.0", "GHSA-rr9w-vmjp-9cg9"): (
        "CVE-2026-137940: Pillow's ImageMath integer division and modulo can crash Python (moderate; local, needs "
        "user interaction, availability only). Test Buddy never uses ImageMath (a test checks). No fixed Pillow "
        "release exists yet: remove this exception when one does."),
}


def accepted(finding):
    """The reason this finding is a temporary, reviewed exception, else None: exact package, version and advisory
    (its ID or an alias), and only while no fixed release exists."""
    if finding["fix"]:
        return None
    for advisory in [finding["id"], *finding["aliases"]]:
        reason = ACCEPTED.get((canonical(finding["package"]), finding["version"], advisory))
        if reason:
            return reason
    return None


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
    parser.add_argument("--all-locks", action="store_true", help="audit every lockfile (requirements/lock.py's LOCKS)")
    parser.add_argument("--summary", metavar="FILE", default=os.environ.get("GITHUB_STEP_SUMMARY"),
                        help="also append a Markdown report to FILE (default: $GITHUB_STEP_SUMMARY in GitHub Actions)")
    args = parser.parse_args()
    if not args.requirements and not args.locks and not args.all_locks:
        parser.error("give --requirements, --all-locks and/or --locks")
    patterns = args.locks + (["*.lock"] if args.all_locks else [])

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

    title = f"Dependency audit: {audited} package versions checked" + (f" from {len(lockfiles)} lockfiles" if lockfiles else "") + \
        (f" + {len(args.requirements)} requirements file(s)" if args.requirements else "")
    print("=" * 100 + "\n" + title)
    print("Lockfiles: " + (", ".join(lockfiles) or "none") + "\n" + "=" * 100)
    unique = {}
    for f in findings:
        unique.setdefault((f["package"], f["version"], f["id"]), f)
    found = sorted(unique.values(), key=lambda f: (f["package"].lower(), f["version"], f["id"]))
    for f in found:
        f["severity"] = severity(f["id"], f["aliases"])
        f["accepted"] = accepted(f)
    rows = [f for f in found if not f["accepted"]]
    allowed = [f for f in found if f["accepted"]]
    for f in rows:
        print(f"{f['package']}=={f['version']}  {f['id']}  severity: {f['severity']}\n"
              f"    aliases: {', '.join(f['aliases']) or '-'}\n"
              f"    fixed in: {', '.join(f['fix']) or 'no fixed release'}\n"
              f"    pinned in: {f['where']}")
        if accepted({**f, "fix": []}):
            print("    a fixed release exists, so its temporary exception no longer applies: upgrade the package "
                  "and remove the exception from ACCEPTED in requirements/audit.py")
    for f in allowed:
        print(f"ACCEPTED (temporary exception, does not fail the audit): {f['package']}=={f['version']}  {f['id']}  "
              f"severity: {f['severity']}\n"
              f"    aliases: {', '.join(f['aliases']) or '-'}\n"
              f"    fixed in: no fixed release\n"
              f"    pinned in: {f['where']}\n"
              f"    why accepted: {f['accepted']}")
    used = {(canonical(f["package"]), f["version"], a) for f in allowed for a in [f["id"], *f["aliases"]]}
    for key in ACCEPTED:
        if key not in used:
            print(f"note: the exception for {key[0]}=={key[1]} {key[2]} matched nothing in this audit; once that "
                  "version is no longer pinned anywhere, remove it from ACCEPTED in requirements/audit.py")
    packages = sorted({(f["package"], f["version"]) for f in rows})
    also = f" ({len(allowed)} temporarily accepted, listed above)" if allowed else ""
    if rows:
        print("=" * 100 + f"\n{len(rows)} known vulnerabilities in {len(packages)} package versions: "
              + ", ".join(f"{p}=={v}" for p, v in packages) + also)
    elif allowed:
        print(f"No known vulnerabilities found, apart from {len(allowed)} temporarily accepted (listed above).")
    else:
        print("No known vulnerabilities found.")

    if args.summary:
        with open(args.summary, "a", encoding="utf-8") as out:
            out.write(f"### {title}\n\n")
            if rows:
                out.write("| Package | Version | Advisory | Aliases | Severity | Fixed in | Pinned in |\n|---|---|---|---|---|---|---|\n")
                for f in rows:
                    out.write(f"| {f['package']} | {f['version']} | {f['id']} | {', '.join(f['aliases'])} | "
                              f"{f['severity']} | {', '.join(f['fix']) or 'no fixed release'} | {f['where']} |\n")
                out.write(f"\n**{len(rows)} known vulnerabilities in {len(packages)} package versions.**\n\n")
            else:
                out.write("No known vulnerabilities found" + (", apart from the temporarily accepted ones below.\n\n"
                                                             if allowed else ".\n\n"))
            if allowed:
                out.write("**Temporarily accepted (reviewed exceptions in requirements/audit.py):**\n\n"
                          "| Package | Version | Advisory | Aliases | Severity | Why accepted |\n|---|---|---|---|---|---|\n")
                for f in allowed:
                    out.write(f"| {f['package']} | {f['version']} | {f['id']} | {', '.join(f['aliases'])} | "
                              f"{f['severity']} | {f['accepted']} |\n")
                out.write("\n")
    if _osv_failures:
        print("=" * 100 + f"\nINCOMPLETE: the severity of {len(_osv_failures)} advisories could not be looked up in OSV "
              "(listed above as LOOKUP FAILED):\n  " + "\n  ".join(_osv_failures), file=sys.stderr)
        return 2
    return 1 if rows else 0


if __name__ == "__main__":
    sys.exit(main())
