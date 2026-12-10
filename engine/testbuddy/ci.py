"""Results for CI systems: a JUnit XML file (read by GitHub Actions, GitLab, Jenkins, Azure DevOps) and a short
Markdown summary (shown on the GitHub Actions run page when GITHUB_STEP_SUMMARY is set)."""
from __future__ import annotations

import glob
import os
from pathlib import Path
from xml.sax.saxutils import escape, quoteattr


def expand(paths: list[str]) -> list[Path]:
    """Plan files from files, folders (every *.json inside, not recursive) and patterns like plans/web-*.json."""
    out: list[Path] = []
    for p in paths:
        if any(ch in p for ch in "*?["):
            out += [Path(x) for x in sorted(glob.glob(p))]
        elif Path(p).is_dir():
            out += sorted(Path(p).glob("*.json"))
        else:
            out.append(Path(p))
    seen, unique = set(), []
    for p in out:
        key = str(p.resolve()).lower()
        if key not in seen:
            seen.add(key)
            unique.append(p)
    return unique


def junit_xml(entries: list[dict]) -> str:
    """entries: {file, name, result (RunResult or None), error (text when the plan could not run)}."""
    cases, failures, errors, skipped, total_time = [], 0, 0, 0, 0.0
    for e in entries:
        r = e.get("result")
        seconds = r.seconds if r else 0.0
        total_time += seconds
        head = f'  <testcase classname={quoteattr("testbuddy." + Path(e["file"]).stem)} name={quoteattr(e["name"])} ' \
               f'time="{seconds:.2f}"'
        if r is None:
            errors += 1
            cases.append(f'{head}>\n    <error message={quoteattr(e.get("error", "invalid plan")[:500])}/>\n  </testcase>')
            continue
        d = r.diagnosis or {}
        failed = next((s for s in r.steps if s.status in ("FAILED", "BLOCKED")), None)
        detail = [r.message]
        if d.get("title"):
            detail.append(f"{d.get('label', '')}: {d['title']}")
            if d.get("explanation"):
                detail.append(d["explanation"])
        if failed and (failed.expected or failed.actual):
            detail.append(f"Expected: {failed.expected}\nActual: {failed.actual}")
        if r.folder:
            detail.append(f"Report: {Path(r.folder) / 'report.html'}")
        body = escape("\n".join(x for x in detail if x))
        if r.status == "PASSED":
            cases.append(f"{head}/>")
        elif r.status == "FAILED":
            failures += 1
            cases.append(f'{head}>\n    <failure message={quoteattr(r.message[:500])} type={quoteattr(d.get("category", "FAILED"))}>'
                         f'{body}</failure>\n  </testcase>')
        elif r.status == "BLOCKED":
            skipped += 1
            cases.append(f'{head}>\n    <skipped message={quoteattr(r.message[:500])}/>\n  </testcase>')
        else:
            errors += 1
            cases.append(f'{head}>\n    <error message={quoteattr(r.message[:500])} type={quoteattr(d.get("category", "ERROR"))}>'
                         f'{body}</error>\n  </testcase>')
    return ('<?xml version="1.0" encoding="UTF-8"?>\n'
            f'<testsuites name="Test Buddy" tests="{len(entries)}" failures="{failures}" errors="{errors}" '
            f'skipped="{skipped}" time="{total_time:.2f}">\n'
            f'<testsuite name="Test Buddy" tests="{len(entries)}" failures="{failures}" errors="{errors}" '
            f'skipped="{skipped}" time="{total_time:.2f}">\n' + "\n".join(cases) + "\n</testsuite>\n</testsuites>\n")


ICON = {"PASSED": "✅", "FAILED": "❌", "BLOCKED": "⛔", "ERROR": "⚠️"}


def markdown_summary(entries: list[dict]) -> str:
    counts: dict[str, int] = {}
    for e in entries:
        s = e["result"].status if e.get("result") else "INVALID"
        counts[s] = counts.get(s, 0) + 1
    lines = ["## Test Buddy results", "",
             " · ".join(f"{ICON.get(s, '⚠️')} {n} {s.lower()}" for s, n in counts.items()), "",
             "| Result | Test | Steps | Why |", "|---|---|---|---|"]
    for e in entries:
        r = e.get("result")
        if r is None:
            lines.append(f"| ⚠️ invalid | {e['name']} | | {e.get('error', '').splitlines()[0][:200]} |")
            continue
        c = r.counts()
        d = r.diagnosis or {}
        why = f"{d.get('label')}: {d.get('title')}" if d.get("title") else r.message
        cell = lambda t: str(t).replace("|", "\\|").replace("\n", " ")
        lines.append(f"| {ICON.get(r.status, '')} {r.status.lower()} | {cell(r.name)} | {c['PASSED']}/{len(r.steps)} | {cell(why)} |")
    return "\n".join(lines) + "\n"


def exit_code(entries: list[dict]) -> int:
    """3 a plan is invalid, 2 blocked or could not run, 1 a test failed, 0 all passed."""
    statuses = {e["result"].status if e.get("result") else "INVALID" for e in entries}
    if "INVALID" in statuses:
        return 3
    if statuses & {"BLOCKED", "ERROR"}:
        return 2
    return 1 if "FAILED" in statuses else 0


def write_step_summary(text: str) -> bool:
    target = os.environ.get("GITHUB_STEP_SUMMARY")
    if not target:
        return False
    with open(target, "a", encoding="utf-8") as f:
        f.write(text)
    return True
