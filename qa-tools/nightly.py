"""Nightly regression without Copilot: run the scenarios, rerun failures once (flaky check), count the results,
compare with the previous night, refresh the dashboard. Standard library only. Nothing is sent anywhere.

    python qa-tools/nightly.py --tags "@Sanity" --name nightly-sanity
                                       [--project <folder with pom.xml>] [--extra "-Dtest=SmokeRunner"] [--device "Perfecto pool"]
                                       [--no-rerun] [--timeout 180]

Run it from the project root (the folder that contains qa-work/ and qa-tools/). Results go to
qa-work/regression/<yyyy-mm-dd>-<name>/ : regression-results.md (new failures first), run-results.md, the JSON reports
and the console logs (Perfecto security token cut out). In the morning: open qa-work/dashboard.html, or run
/qa-status, or /analyse-failures regression/<folder> in Copilot.

Schedule it (you do this yourself, once) with Windows Task Scheduler, e.g. every night at 02:00:
    schtasks /Create /TN "QA nightly sanity" /SC DAILY /ST 02:00 /TR "cmd /c cd /d <project root> &&
             python qa-tools\\nightly.py --tags @Sanity --name nightly-sanity"
The laptop must be on (not asleep) and your Windows session logged in for Perfecto and the PERFECTO_TOKEN variable.
"""
import argparse
import datetime
import json
import os
import re
import shutil
import subprocess
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
from results import TOKEN_RE, scenario_rows  # noqa: E402


def find_maven(project):
    for d in (project, os.path.dirname(os.path.abspath(project))):
        w = os.path.join(d, "mvnw.cmd" if os.name == "nt" else "mvnw")
        if os.path.exists(w):
            return w
    m = shutil.which("mvn")
    if not m:
        sys.exit("Neither a Maven wrapper (mvnw.cmd) nor mvn was found.")
    return m


def run_maven(mvn, project, args, log_path, timeout):
    cmd = [mvn, "test"] + args
    print("  " + " ".join(cmd))
    started = datetime.datetime.now()
    try:
        p = subprocess.run(cmd, cwd=project, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, timeout=timeout * 60,
                           shell=False)
        out = p.stdout.decode("utf-8", errors="replace")
    except subprocess.TimeoutExpired as e:
        out = (e.stdout or b"").decode("utf-8", errors="replace") + f"\n[nightly.py] stopped after {timeout} minutes\n"
    with open(log_path, "w", encoding="utf-8", newline="\n") as f:
        f.write(TOKEN_RE.sub(r"\1[REMOVED]", out))          # never keep the Perfecto token on disk
    print(f"  done in {(datetime.datetime.now() - started).seconds // 60} min, log: {log_path}")


def grab_json(project, dest):
    src = os.path.join(project, "target", "qa-run.json")
    if not os.path.exists(src):
        return False
    shutil.copyfile(src, dest)
    os.remove(src)                                        # so a later run that writes nothing is not mistaken
    return True


def previous_run(history_path, name, current_run):
    if not os.path.exists(history_path):
        return None, {}
    runs = {}
    pattern = re.compile(r"^regression/\d{4}-\d{2}-\d{2}-" + re.escape(name) + r"(-\d{4})?$")
    with open(history_path, encoding="utf-8") as f:
        for line in f:
            try:
                r = json.loads(line)
            except json.JSONDecodeError:
                continue
            run = r.get("run", "")
            if pattern.match(run) and run != current_run:
                runs.setdefault((r.get("date", ""), run), {})[r.get("tc") or r.get("scenario")] = r.get("result")
    if not runs:
        return None, {}
    key = max(runs)
    return key[1], runs[key]


def main():
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--tags", required=True)
    p.add_argument("--name", required=True)
    p.add_argument("--project", default=".", help="folder that contains pom.xml (default: current folder)")
    p.add_argument("--qa-work", default="qa-work")
    p.add_argument("--extra", default="", help="extra Maven arguments, e.g. -Dtest=SmokeRunner")
    p.add_argument("--device", default="")
    p.add_argument("--no-rerun", action="store_true")
    p.add_argument("--timeout", type=int, default=180, help="minutes per Maven run")
    argv = sys.argv[1:]
    for i in range(len(argv) - 1):                 # allow  --extra "-Dtest=X"  (a value that starts with "-")
        if argv[i] == "--extra":
            argv[i:i + 2] = [f"--extra={argv[i + 1]}", ""]
    a = p.parse_args([x for x in argv if x != ""])

    if not os.path.exists(os.path.join(a.project, "pom.xml")):
        sys.exit(f"No pom.xml in {a.project}: run from the project root, or pass --project <module folder>.")
    now = datetime.datetime.now()
    folder_name = f"{now:%Y-%m-%d}-{a.name}"
    folder = os.path.join(a.qa_work, "regression", folder_name)
    if os.path.exists(folder):
        folder_name += f"-{now:%H%M}"
        folder = os.path.join(a.qa_work, "regression", folder_name)
    os.makedirs(folder)
    run_name = f"regression/{folder_name}"
    mvn = find_maven(a.project)
    base = [f"-Dcucumber.filter.tags={a.tags}", "-Dcucumber.plugin=json:target/qa-run.json"] + a.extra.split()
    print(f"Nightly '{a.name}' -> {folder}")

    attempts, logs = [], []
    print("Full run:")
    log = os.path.join(folder, "console-attempt1.log")
    run_maven(mvn, a.project, base, log, a.timeout)
    logs.append(log)
    first = os.path.join(folder, "attempt1.json")
    if not grab_json(a.project, first):
        with open(os.path.join(folder, "regression-results.md"), "w", encoding="utf-8") as f:
            f.write(f"# Nightly {a.name} - {now:%Y-%m-%d %H:%M}\n\nTotals: run did not produce a report (build or "
                    f"setup problem). See `console-attempt1.log`.\nNew failures: unknown\n")
        sys.exit("No Cucumber JSON report: see console-attempt1.log (compile error, no device, wrong tags?).")
    attempts.append(first)

    failed = [r for r in scenario_rows(first) if r["status"] == "failed"]
    if failed and not a.no_rerun:
        print(f"Flaky check: rerunning {len(failed)} failed scenario(s) once")
        for i, r in enumerate(failed, 1):
            feature = r["feature"][5:] if r["feature"].startswith("file:") else r["feature"]
            log = os.path.join(folder, f"console-rerun{i}.log")
            run_maven(mvn, a.project, base + [f"-Dcucumber.features={feature}:{r['line']}"], log, a.timeout)
            logs.append(log)
            dest = os.path.join(folder, f"rerun{i}-{r['tc'] or r['line']}.json")
            if grab_json(a.project, dest):
                attempts.append(dest)

    hist = os.path.join(a.qa_work, "runs.jsonl")
    prev_name, prev = previous_run(hist, a.name, run_name)
    cmd = [sys.executable, os.path.join(HERE, "results.py"), "--out", os.path.join(folder, "run-results.md"),
           "--title", f"Nightly {a.name}", "--command", f"mvn test {' '.join(base)}", "--run-name", run_name,
           "--flaky-log", os.path.join(a.qa_work, "flaky-tests.md"), "--history", hist, "--device", a.device]
    for x in attempts:
        cmd += ["--attempt", x]
    for x in logs:
        cmd += ["--log", x]
    subprocess.run(cmd, check=True, stdout=subprocess.DEVNULL)

    now_res = {}
    with open(hist, encoding="utf-8") as f:
        for line in f:
            r = json.loads(line)
            if r.get("run") == run_name:
                now_res[r.get("tc") or r.get("scenario")] = r.get("result")
    groups = {"New failures": [], "Still failing": [], "Fixed": [], "Flaky": [], "New scenarios": []}
    for k, res in now_res.items():
        before = prev.get(k)
        if res == "FLAKY":
            groups["Flaky"].append(k)
        if prev and before is None:
            groups["New scenarios"].append(k)
        if res == "FAILED":
            groups["Still failing" if before == "FAILED" else "New failures"].append(k)
        elif res in ("PASSED", "FLAKY") and before == "FAILED":
            groups["Fixed"].append(k)
    totals = {k: sum(1 for v in now_res.values() if v == k) for k in ("PASSED", "FAILED", "FLAKY", "SKIPPED")}
    lines = [f"# Nightly {a.name} - {now:%Y-%m-%d %H:%M}", "",
             f"Totals: {len(now_res)} scenarios - passed {totals['PASSED']}, failed {totals['FAILED']}, "
             f"flaky {totals['FLAKY']}, skipped {totals['SKIPPED']}",
             f"New failures: {len(groups['New failures'])}" + (f" ({', '.join(groups['New failures'])})"
                                                               if groups["New failures"] else ""),
             f"Compared with: {prev_name or 'nothing (first run of this name)'}", f"Tags: `{a.tags}`",
             f"Device: {a.device or '(from the project configuration)'}", ""]
    for g, items in groups.items():
        lines.append(f"## {g} ({len(items)})")
        lines += [f"- {i}" for i in items] or ["- none"]
        lines.append("")
    lines += ["Details per scenario: `run-results.md`. Console logs: `console-*.log` (token removed).",
              f"Next: `/analyse-failures {run_name}` in Copilot for failures and flaky scenarios."]
    with open(os.path.join(folder, "regression-results.md"), "w", encoding="utf-8", newline="\n") as f:
        f.write("\n".join(lines) + "\n")
    subprocess.run([sys.executable, os.path.join(HERE, "dashboard.py"), a.qa_work], check=False,
                   stdout=subprocess.DEVNULL)
    print("\n".join(lines[:5]))
    print(f"Results: {os.path.join(folder, 'regression-results.md')}  Dashboard: {a.qa_work}/dashboard.html")


if __name__ == "__main__":
    main()
