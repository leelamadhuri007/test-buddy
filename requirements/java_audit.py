"""Vulnerability audit of the Java packages Test Buddy uses and gives to customers. See requirements/README.md.

    python requirements/java_audit.py          (CI: fails the required check dependency-audit)

Maven (3.9, with Java 17 or newer) works out every package, the indirect ones too, of:
- the three Maven projects in PROJECTS;
- the two dependency lists customers are told to copy: the Cucumber export and live mode (SNIPPETS).
Each exact version is looked up in OSV (osv.dev), which includes the GitHub advisories. Every finding is printed with
its advisory ID, aliases (CVE), severity, package, version, fixed versions and where it is used. Nothing is ignored.

Exit status: 0 = no known vulnerability, 1 = vulnerabilities found, 2 = the audit is incomplete (Maven or OSV failed, a
project or snippet was not found, an answer from OSV is not in the expected form, OSV does not report a package that is
known to be vulnerable): also a failure, an incomplete audit never passes. One limit: OSV gives the same answer for a
package without known vulnerabilities and for a package it has never heard of. Temporary network problems are tried again a few times (requirements/download.py).
"""
import json
import os
import re
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import audit  # noqa: E402  (requirements/audit.py: advisory details and severity from OSV)
import download  # noqa: E402  (requirements/download.py: Maven and downloads with a limited retry)

ROOT = Path(__file__).resolve().parents[1]
PROJECTS = ("android-tests", "engine/tests/cucumber-check", "engine/tests/java-export")
SNIPPETS = {"Cucumber export (customers)": ("engine/testbuddy/cucumber.py", r'^_POM = """(.*?)"""'),
            "live mode (customers)": ("live-mode/LiveDevice.java", r'String CUKE_POM = """(.*?)"""')}
OSV_BATCH = "https://api.osv.dev/v1/querybatch"
TREE = "org.apache.maven.plugins:maven-dependency-plugin:3.7.0:tree"       # the version cucumber-check uses
KNOWN_BAD = ("org.apache.logging.log4j:log4j-core", "2.14.1")               # Log4Shell: OSV must report it, every time
PROJECT = """<project xmlns="http://maven.apache.org/POM/4.0.0">
<modelVersion>4.0.0</modelVersion><groupId>testbuddy</groupId><artifactId>snippet</artifactId><version>1.0</version>
<dependencies>
{}
</dependencies></project>
"""


def poms(tmp):
    """{where: pom.xml} of everything to audit; each snippet is put in an otherwise empty project."""
    found = {name: ROOT / name / "pom.xml" for name in PROJECTS}
    for number, (name, (file, pattern)) in enumerate(SNIPPETS.items()):
        match = re.search(pattern, (ROOT / file).read_text(encoding="utf-8"), re.S | re.M)
        if not match or "<dependency>" not in match[1]:
            raise download.Failed(f"the dependency list of {name} was not found in {file}")
        found[name] = Path(tmp) / f"snippet-{number}" / "pom.xml"
        found[name].parent.mkdir()
        found[name].write_text(PROJECT.format(match[1]), encoding="utf-8")
    return found


def resolved(pom, tmp):
    """{(group:artifact, version)} of every package Maven would use for this project, direct and indirect."""
    out = Path(tmp) / "tree.json"
    out.unlink(missing_ok=True)
    download.maven(["-q", "-B", "-f", str(pom), TREE, "-DoutputType=json", f"-DoutputFile={out}"])
    if not out.is_file():
        raise download.Failed(f"Maven wrote no package list for {pom}")
    packages, waiting = set(), json.loads(out.read_text(encoding="utf-8")).get("children", [])
    while waiting:
        node = waiting.pop()
        packages.add((f"{node['groupId']}:{node['artifactId']}", node["version"]))
        waiting += node.get("children", [])
    if not packages:
        raise download.Failed(f"Maven found no packages for {pom}")
    return packages


def checked(answer, packages):
    """OSV's results, one per package and in the same order; Failed unless every one has the form OSV documents: {} for
    nothing known, otherwise "vulns" (each with an "id") and/or "next_page_token"."""
    results = answer.get("results") if isinstance(answer, dict) else None
    if not isinstance(results, list) or len(results) != len(packages):
        raise download.Failed(f"OSV did not answer all {len(packages)} questions: {str(answer)[:200]}")
    for (name, version), result in zip(packages, results):
        good = isinstance(result, dict) and result.keys() <= {"vulns", "next_page_token"}
        if good and "vulns" in result:
            good = isinstance(result["vulns"], list) and all(
                isinstance(v, dict) and isinstance(v.get("id"), str) and v["id"] for v in result["vulns"])
        if good and "next_page_token" in result:
            good = isinstance(result["next_page_token"], str) and bool(result["next_page_token"])
        if not good:
            raise download.Failed(f"OSV's answer for {name} {version} is not usable: {str(result)[:200]}")
    return results


def known_vulnerabilities(packages):
    """{(package, version): [advisory ID]} from OSV, for the vulnerable ones."""
    found = {}
    waiting = [((name, version), None) for name, version in sorted({*packages, KNOWN_BAD})]
    for _ in range(50):                                     # a long answer comes in pages
        if not waiting:
            break
        now, waiting = waiting[:500], waiting[500:]
        queries = [{"package": {"ecosystem": "Maven", "name": name}, "version": version,
                    **({"page_token": page} if page else {})} for (name, version), page in now]
        answer = json.loads(download.fetch(OSV_BATCH, json.dumps({"queries": queries}).encode()))
        for (package, _page), result in zip(now, checked(answer, [package for package, _ in now])):
            found.setdefault(package, []).extend(v["id"] for v in result.get("vulns", []))
            if "next_page_token" in result:
                waiting.append((package, result["next_page_token"]))
    if waiting:
        raise download.Failed("OSV's answer does not end")
    if not found.get(KNOWN_BAD):
        raise download.Failed(f"OSV reports nothing for {' '.join(KNOWN_BAD)}, which is known to be vulnerable: its answer "
                              "cannot be trusted")
    return {package: ids for package, ids in found.items() if ids and package in packages}


def finding(package, version, advisory):
    """The details of one advisory, as a table row."""
    record = audit.osv_record(advisory) or {}
    aliases = record.get("aliases") or []
    fixed = [event["fixed"] for affected in record.get("affected") or []
             if (affected.get("package") or {}).get("name") == package
             for r in affected.get("ranges") or [] for event in r.get("events") or [] if "fixed" in event]
    return {"package": package, "version": version, "id": advisory, "aliases": ", ".join(aliases) or "-",
            "severity": audit.severity(advisory, aliases), "fix": ", ".join(dict.fromkeys(fixed)) or "no fixed release"}


def report(used, rows):
    title = f"Java dependency audit: {len(used)} package versions checked from {len(PROJECTS)} projects and {len(SNIPPETS)} customer snippets"
    lines, table = [], []
    for f in rows:
        where = ", ".join(sorted(used[f["package"], f["version"]]))
        lines.append(f"{f['package']}:{f['version']}  {f['id']}  severity: {f['severity']}\n    aliases: {f['aliases']}\n"
                     f"    fixed in: {f['fix']}\n    used by: {where}")
        table.append(f"| {f['package']} | {f['version']} | {f['id']} | {f['aliases']} | {f['severity']} | {f['fix']} | {where} |")
    end = (f"{len(rows)} known vulnerabilities in {len({(f['package'], f['version']) for f in rows})} Java package versions."
           if rows else "No known vulnerabilities found in the Java packages.")
    print("\n".join(["=" * 100, title, "=" * 100, *lines, end]))
    if os.environ.get("GITHUB_STEP_SUMMARY"):
        head = ["| Package | Version | Advisory | Aliases | Severity | Fixed in | Used by |", "|---|---|---|---|---|---|---|"]
        with open(os.environ["GITHUB_STEP_SUMMARY"], "a", encoding="utf-8") as out:
            out.write("\n".join([f"### {title}", "", *(head + table + [""] if rows else []), end, "", ""]))


def main():
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    used = {}
    try:
        with tempfile.TemporaryDirectory() as tmp:
            for where, pom in poms(tmp).items():
                packages = resolved(pom, tmp)
                print(f"{where}: {len(packages)} packages", flush=True)
                for package in packages:
                    used.setdefault(package, set()).add(where)
        vulnerable = known_vulnerabilities(set(used))
    except (download.Failed, OSError, ValueError, KeyError) as error:
        print(f"java audit: INCOMPLETE, so it fails: {type(error).__name__}: {error}", file=sys.stderr)
        return 2
    rows = [finding(*package, advisory) for package, ids in sorted(vulnerable.items()) for advisory in sorted(set(ids))]
    report(used, rows)
    if audit._osv_failures:
        print("java audit: INCOMPLETE: the details of these advisories could not be looked up in OSV:\n  "
              + "\n  ".join(audit._osv_failures), file=sys.stderr)
        return 2
    return 1 if rows else 0


if __name__ == "__main__":
    sys.exit(main())
