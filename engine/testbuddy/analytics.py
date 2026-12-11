"""Run analytics (Stage 13): pass rate over time, each test's record, flaky tests, why tests fail, slow tests.
No AI. Works on plain run records, so the command line (run folders) and the web app (its database) share it.

A run record is a dict:
    key        what identifies the test: the plan (and its test data row); runs with the same key are compared
    name       the test's name, as shown
    status     PASSED FAILED BLOCKED ERROR (others, like RUNNING, are left out)
    started    ISO time "2026-12-11T09:29:31"
    seconds    how long it took
    failed_step, failed_summary   the first failed step (failed runs)
    category   the diagnosis category (APP_BUG, TEST_PROBLEM, SLOW, ENVIRONMENT...)
    changed    optional: when the plan was last edited (ISO); earlier runs do not count for flakiness

Flaky: among the test's last FLAKY_WINDOW passed / failed runs since the plan last changed, the result switched
between passed and failed at least FLAKY_FLIPS times. A test that failed once and then was fixed switches once,
so it is not called flaky. BLOCKED and ERROR runs (approvals, device problems) never count either way.
"""
from __future__ import annotations

import json
from datetime import date, datetime, timedelta
from pathlib import Path

FINISHED = ("PASSED", "FAILED", "BLOCKED", "ERROR")
FLAKY_WINDOW = 10
FLAKY_FLIPS = 2
CATEGORY_LABELS = {"APP_CRASH": "App crash", "APP_BUG": "Likely app bug", "TEST_PROBLEM": "Test needs updating",
                   "SLOW": "Too slow", "ENVIRONMENT": "Setup problem", "NEEDS_LOOK": "Needs a person to look",
                   "UNKNOWN": "Unknown"}


def _day(iso: str) -> date | None:
    try:
        return datetime.fromisoformat(str(iso)[:19]).date()
    except (TypeError, ValueError):
        return None


def _rate(passed: int, failed: int) -> float | None:
    """Pass rate over passed and failed runs only (blocked and error runs say nothing about the app)."""
    return round(100 * passed / (passed + failed), 1) if passed + failed else None


def flips(results: list[str]) -> int:
    """How often the result switched between PASSED and FAILED (oldest first)."""
    pf = [s for s in results if s in ("PASSED", "FAILED")]
    return sum(1 for a, b in zip(pf, pf[1:]) if a != b)


def summarize(runs: list[dict], days: int = 30, today: date | None = None) -> dict:
    today = today or date.today()
    first = today - timedelta(days=days - 1)
    runs = [r for r in runs if r.get("status") in FINISHED and _day(r.get("started")) is not None]
    runs.sort(key=lambda r: str(r["started"]))
    window = [r for r in runs if first <= _day(r["started"]) <= today]

    by_day = {first + timedelta(days=i): {"PASSED": 0, "FAILED": 0, "BLOCKED": 0, "ERROR": 0} for i in range(days)}
    for r in window:
        by_day[_day(r["started"])][r["status"]] += 1
    totals = {s: sum(d[s] for d in by_day.values()) for s in FINISHED}

    tests: dict[str, dict] = {}
    for r in runs:                                     # all runs, oldest first: flakiness may need older ones
        t = tests.setdefault(r["key"], {"key": r["key"], "name": r.get("name") or r["key"], "history": [],
                                        "changed": r.get("changed") or ""})
        t["history"].append(r)
        t["name"] = r.get("name") or t["name"]
    plans, flaky = [], []
    for t in tests.values():
        recent = [r for r in t["history"] if first <= _day(r["started"]) <= today]
        if not recent:
            continue
        since = [r for r in t["history"] if not t["changed"] or str(r["started"]) >= t["changed"]]
        last = [r["status"] for r in since if r["status"] in ("PASSED", "FAILED")][-FLAKY_WINDOW:]
        n_flips = flips(last)
        p = sum(r["status"] == "PASSED" for r in recent)
        f = sum(r["status"] == "FAILED" for r in recent)
        secs = [r["seconds"] for r in recent if r.get("seconds")]
        failed_at: dict[str, int] = {}
        for r in recent:
            if r["status"] == "FAILED" and r.get("failed_summary"):
                where = f"step {r.get('failed_step')}: {r['failed_summary']}"
                failed_at[where] = failed_at.get(where, 0) + 1
        row = {"key": t["key"], "name": t["name"], "runs": len(recent), "passed": p, "failed": f,
               "other": len(recent) - p - f, "pass_rate": _rate(p, f),
               "avg_seconds": round(sum(secs) / len(secs), 1) if secs else None,
               "last_status": recent[-1]["status"], "last_run": recent[-1]["started"],
               "last_id": recent[-1].get("id"), "recent": [r["status"] for r in recent][-20:],
               "flips": n_flips, "flaky": n_flips >= FLAKY_FLIPS,
               "fails_at": sorted(failed_at.items(), key=lambda kv: -kv[1])[:3]}
        plans.append(row)
        if row["flaky"]:
            flaky.append({**row, "window": last})
    plans.sort(key=lambda r: (r["pass_rate"] if r["pass_rate"] is not None else 101, -r["runs"]))
    flaky.sort(key=lambda r: -r["flips"])

    causes: dict[str, int] = {}
    for r in window:
        if r["status"] in ("FAILED", "ERROR"):
            c = r.get("category") or "UNKNOWN"
            causes[c] = causes.get(c, 0) + 1
    slowest = sorted((p for p in plans if p["avg_seconds"]), key=lambda p: -p["avg_seconds"])[:5]
    return {
        "days": days, "from": first.isoformat(), "to": today.isoformat(),
        "totals": {**totals, "runs": len(window), "pass_rate": _rate(totals["PASSED"], totals["FAILED"])},
        "by_day": [{"day": d.isoformat(), **c, "pass_rate": _rate(c["PASSED"], c["FAILED"])}
                   for d, c in by_day.items()],
        "tests": plans, "flaky": flaky,
        "causes": [{"category": c, "label": CATEGORY_LABELS.get(c, c), "count": n}
                   for c, n in sorted(causes.items(), key=lambda kv: -kv[1])],
        "slowest": [{"key": p["key"], "name": p["name"], "avg_seconds": p["avg_seconds"]} for p in slowest],
    }


# ---------------------------------------------------------------- reading run folders (command line)


def record_from_results(data: dict, folder: str = "") -> dict | None:
    """A run record from a run folder's results.json."""
    if data.get("status") not in FINISHED or not data.get("started"):
        return None
    failed = next((s for s in data.get("steps", []) if s.get("status") == "FAILED"), None)
    row = (data.get("test_data") or {}).get("row")
    name = data.get("name") or Path(folder).name
    return {"key": name + (f" [row {row}]" if row else ""), "name": name + (f" (data row {row})" if row else ""),
            "status": data["status"], "started": data["started"], "seconds": data.get("seconds"),
            "failed_step": failed.get("number") if failed else None,
            "failed_summary": failed.get("summary") if failed else "",
            "category": (data.get("diagnosis") or {}).get("category", ""), "folder": folder}


def records_from_folder(root: str | Path) -> list[dict]:
    out = []
    for f in sorted(Path(root).glob("*/results.json")):
        try:
            rec = record_from_results(json.loads(f.read_text(encoding="utf-8")), str(f.parent))
        except (OSError, ValueError):
            continue
        if rec:
            out.append(rec)
    return out


def text_report(s: dict) -> str:
    """The summary as plain text for the terminal."""
    t = s["totals"]
    rate = "—" if t["pass_rate"] is None else f"{t['pass_rate']}%"
    lines = [f"Test Buddy: {s['from']} to {s['to']} ({s['days']} days)",
             f"  {t['runs']} runs: {t['PASSED']} passed, {t['FAILED']} failed, {t['BLOCKED']} blocked, "
             f"{t['ERROR']} could not run. Pass rate {rate} (passed and failed runs only)."]
    if s["flaky"]:
        lines.append(f"\nFlaky tests (switched between passed and failed {FLAKY_FLIPS}+ times in their last "
                     f"{FLAKY_WINDOW} results):")
        for f in s["flaky"]:
            lines.append(f"  {f['name']}: {f['flips']} switches, {''.join(x[0] for x in f['window'])}")
    if s["tests"]:
        lines.append("\nTests (worst first):")
        for p in s["tests"][:20]:
            r = "—" if p["pass_rate"] is None else f"{p['pass_rate']:.0f}%"
            lines.append(f"  {r:>5}  {p['name']}: {p['runs']} run{'' if p['runs'] == 1 else 's'}, last {p['last_status'].lower()}"
                         + (f", avg {p['avg_seconds']}s" if p["avg_seconds"] else "")
                         + (" [flaky]" if p["flaky"] else ""))
            for where, n in p["fails_at"]:
                lines.append(f"         failed {n}x at {where}")
    if s["causes"]:
        lines.append("\nWhy runs failed: " + ", ".join(f"{c['label']} {c['count']}" for c in s["causes"]))
    if s["slowest"]:
        lines.append("Slowest: " + ", ".join(f"{p['name']} {p['avg_seconds']}s" for p in s["slowest"]))
    return "\n".join(lines)
