"""Results summary from Cucumber JSON reports: exact counts, names, failing steps and flaky detection (standard library only).

    python qa-tools/results.py --attempt <cucumber.json> [--attempt <rerun.json> ...]
                                       --out <run-results.md> --title "Run 2" --command "<mvn command>"
                                       [--run-name <STORY-ID or regression/folder>] [--log <console log> ...]
                                       [--flaky-log qa-work/flaky-tests.md] [--history qa-work/runs.jsonl]
                                       [--device "Pixel 7 / Android 14"]

--attempt     the first --attempt is the full run; later ones are the reruns of failed scenarios (copy each
              cucumber.json away before the next run overwrites it). A scenario that failed in the full run and
              passed in a rerun is FLAKY; failed in the run and every rerun = FAILED.
--out         run-results.md: the new run is added at the top (newest first); earlier runs are kept.
--log         console logs to search for Perfecto report links (the security token is cut out of every link).
--flaky-log   add/update FLAKY scenarios in the project-wide flaky log.
--history     append one JSON line per scenario (used by dashboard.py).
--device      the device this run used (multi-device runs: one results.py call per device).

To get a JSON report without changing the runner, add to the mvn command:
    -Dcucumber.plugin="json:target/qa-run.json"
"""
import argparse
import datetime
import json
import os
import re
import sys

TOKEN_RE = re.compile(r"([?&](?:securityToken|security-token|token|access_token|apiKey)=)[^&\s\"'<>]+", re.IGNORECASE)
LINK_RE = re.compile(r"https?://[^\s\"'<>)]*perfectomobile\.com[^\s\"'<>)]*", re.IGNORECASE)
TC_RE = re.compile(r'Testcase ID\s*"([^"]+)"', re.IGNORECASE)


def clean(url):
    return TOKEN_RE.sub(r"\1[REMOVED]", url)


def scenario_rows(path):
    with open(path, encoding="utf-8") as f:
        data = json.load(f)
    rows = []
    for feat in data:
        for el in feat.get("elements", []):
            if el.get("type") == "background":
                continue
            tags = [t["name"] for t in el.get("tags", [])]
            steps = el.get("before", []) + el.get("steps", []) + el.get("after", [])
            status, bad = "passed", None
            for st in steps:
                s = st.get("result", {}).get("status", "passed")
                if s != "passed":
                    status, bad = s, st
                    break
            name = el.get("name", "")
            tc = next((t[1:] for t in tags if re.match(r"@TC_", t)), None)
            m = TC_RE.search(name)
            tc = tc or (m.group(1) if m else "")
            title = name.split(" - ", 1)[1].rsplit(" - ", 1)[0] if name.count(" - ") >= 2 else name
            err = ""
            if bad is not None:
                err = (bad.get("result", {}).get("error_message") or "").strip().splitlines()
                err = err[0][:200] if err else ""
            links = sorted({clean(u) for u in LINK_RE.findall(json.dumps(el))})
            rows.append({"key": f"{feat.get('uri', '')}:{el.get('line', '')}", "tc": tc, "title": title,
                         "feature": feat.get("uri", ""), "line": el.get("line", ""), "status": status,
                         "step": "" if bad is None else (bad.get("keyword", "").strip() + " " + bad.get("name", "")).strip()
                         or "(hook)",
                         "error": err, "links": links,
                         "duration": sum(st.get("result", {}).get("duration", 0) or 0 for st in steps) / 1e9})
    return rows


def merge(attempts):
    first = scenario_rows(attempts[0])
    reruns = [{r["key"]: r for r in scenario_rows(p)} for p in attempts[1:]]
    out = []
    for r in first:
        tries = [r] + [rr[r["key"]] for rr in reruns if r["key"] in rr]
        if r["status"] == "passed":
            result = "PASSED"
        elif r["status"] in ("skipped", "pending"):
            result = "SKIPPED"
        elif r["status"] == "undefined":
            result = "UNDEFINED"
        elif len(tries) == 1:
            result = "FAILED (no rerun)"
        elif any(t["status"] == "passed" for t in tries[1:]):
            result = "FLAKY"
        else:
            same = all(t["step"] == r["step"] for t in tries[1:])
            result = "FAILED" + ("" if same else " (different steps)")
        r = dict(r, result=result, attempts=" -> ".join(t["status"] for t in tries),
                 links=sorted({u for t in tries for u in t["links"]}))
        out.append(r)
    return out


def md_cell(s):
    return str(s).replace("|", "\\|").replace("\n", " ")


def section(rows, title, command, logs, device=""):
    counts = {}
    for r in rows:
        k = r["result"].split(" ")[0]
        counts[k] = counts.get(k, 0) + 1
    log_links = []
    for lp in logs or []:
        with open(lp, encoding="utf-8", errors="replace") as f:
            log_links += [clean(u) for u in LINK_RE.findall(f.read())]
    lines = [f"## {title} - {datetime.datetime.now():%Y-%m-%d %H:%M}", "",
             f"- Command: `{command}`"] + ([f"- Device: {device}"] if device else []) + [
             f"- Totals: {len(rows)} scenarios - " + ", ".join(
                 f"{k.lower()} {counts.get(k, 0)}" for k in ("PASSED", "FAILED", "FLAKY", "SKIPPED", "UNDEFINED")),
             "- Counted by `results.py` from the Cucumber JSON report(s).", "",
             "| TC ID | Scenario | Result | Attempts | Duration | Failing step | Error | Perfecto report |",
             "|---|---|---|---|---|---|---|---|"]
    for r in rows:
        links = " ".join(f"[link]({u})" for u in r["links"]) or "-"
        lines.append(f"| {md_cell(r['tc'] or '-')} | {md_cell(r['title'])} | **{r['result']}** | {r['attempts']} | "
                     f"{r['duration']:.1f}s | {md_cell(r['step'])} | {md_cell(r['error'])} | {links} |")
    if log_links:
        lines += ["", "Perfecto report links found in the console log (token removed):"]
        lines += [f"- {u}" for u in dict.fromkeys(log_links)]
    return "\n".join(lines) + "\n"


def write_out(path, text):
    old = ""
    if os.path.exists(path):
        with open(path, encoding="utf-8") as f:
            old = f.read()
    if not old.strip():
        old = "# Run results\n\nNewest run first.\n"
    m = re.search(r"^## ", old, re.MULTILINE)
    new = old[:m.start()] + text + "\n" + old[m.start():] if m else old.rstrip() + "\n\n" + text
    os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
    with open(path, "w", encoding="utf-8", newline="\n") as f:
        f.write(new)


def update_flaky(path, rows, run_name):
    flaky = [r for r in rows if r["result"] == "FLAKY"]
    if not flaky:
        return
    header = ["# Flaky tests (whole project)", "",
              "Failed, then passed on the rerun. A scenario flaky 3 or more times needs a robustness fix.", "",
              "| Scenario | Times flaky | Last seen | Run | Failing step (failed attempt) | Error |", "|---|---|---|---|---|---|"]
    table = {}
    if os.path.exists(path):
        with open(path, encoding="utf-8") as f:
            for line in f:
                cells = [c.strip() for c in line.strip().strip("|").split("|")]
                if len(cells) == 6 and cells[1].isdigit():
                    table[cells[0]] = cells
    today = f"{datetime.date.today():%Y-%m-%d}"
    for r in flaky:
        key = md_cell(f"{r['tc']} - {r['title']}" if r["tc"] else r["title"])
        times = int(table[key][1]) + 1 if key in table else 1
        table[key] = [key, str(times), today, f"`{run_name}`", md_cell(f"`{r['step']}`"), md_cell(f"`{r['error']}`")]
    with open(path, "w", encoding="utf-8", newline="\n") as f:
        f.write("\n".join(header + ["| " + " | ".join(c) + " |" for c in table.values()]) + "\n")


def main():
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--attempt", action="append", required=True)
    p.add_argument("--out", required=True)
    p.add_argument("--title", default="Run")
    p.add_argument("--command", default="(not given)")
    p.add_argument("--run-name", default="")
    p.add_argument("--log", action="append")
    p.add_argument("--flaky-log")
    p.add_argument("--history")
    p.add_argument("--device", default="")
    a = p.parse_args()
    for path in a.attempt:
        if not os.path.exists(path):
            sys.exit(f"Report not found: {path}")
    rows = merge(a.attempt)
    text = section(rows, a.title, a.command, a.log, a.device)
    write_out(a.out, text)
    if a.flaky_log:
        update_flaky(a.flaky_log, rows, a.run_name or a.title)
    if a.history:
        os.makedirs(os.path.dirname(os.path.abspath(a.history)), exist_ok=True)
        with open(a.history, "a", encoding="utf-8", newline="\n") as f:
            for r in rows:
                f.write(json.dumps({"date": f"{datetime.datetime.now():%Y-%m-%d %H:%M}", "run": a.run_name or a.title,
                                    "title": a.title, "tc": r["tc"], "scenario": r["title"], "feature": r["feature"],
                                    "result": r["result"].split(" ")[0], "step": r["step"], "error": r["error"],
                                    "duration": round(r["duration"], 1), "line": r["line"],
                                    "device": a.device}) + "\n")
    print(text)


if __name__ == "__main__":
    main()
