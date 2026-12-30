"""Command line (python is the one Test Buddy is installed in: .venv\\Scripts\\python on Windows, .venv/bin/python on
macOS and Linux, in the Test Buddy folder):

    python -m testbuddy doctor                     check this computer: adb, emulator/phone, Appium, Java, API key
    python -m testbuddy check examples/demo-cart.json      check a plan without running it
    python -m testbuddy demo-site                  serve the Buddy Shop demo website on http://127.0.0.1:8765/demo-shop/
    python -m testbuddy run examples/demo-cart.json [--appium http://127.0.0.1:4723] [--udid emulator-5554]
                                                    [--app path/to/app.apk] [--out runs] [--timeout 10] [--no-open]
    python -m testbuddy run plans/ --server https://staging.example.com --junit results.xml --summary summary.md
                                                    run every plan in a folder (or files, or plans/web-*.json)
                                                    [--slack] [--jira]   send a summary / file app bugs (only when given)
    python -m testbuddy run plans/ --parallel 4      website and API tests 4 at a time (app tests: one at a time)
    python -m testbuddy run plan.json --browser firefox            websites in Firefox (Playwright's own Firefox)
    python -m testbuddy run plan.json --cloud perfecto --cloud-name mycompany --cloud-model "Galaxy S.*" --app PRIVATE:app.apk
                                                    on Perfecto's phones (token from TB_PERFECTO_TOKEN)
    python -m testbuddy run plan.json --browser iphone             websites as an iPhone shows them (WebKit, Safari's
                                                    engine, with an iPhone's screen and touch; not a real iPhone)
    python -m testbuddy run plan.json --engine selenium --grid http://127.0.0.1:4444 --browser firefox
                                                    the browser runs on a Selenium Grid
    python -m testbuddy export plan.json --to playwright-python [--out test_plan.py]
                                                    the plan as code (see export.py for the formats)
    python -m testbuddy notify runs/<run folder> --slack --jira     send an earlier run, after looking at it
    python -m testbuddy notify --status             is Slack / Teams / Jira set up? (never shows keys)
    python -m testbuddy stats runs --days 30        pass rate, flaky tests and why tests fail
    python -m testbuddy mcp --root .                serve plans and runs to AI assistants (MCP, stdio)
    python -m testbuddy ai status                   which AI provider is set up (optional; never shows keys)
    python -m testbuddy ai prompt "..." --url ...   text to paste into GitHub Copilot Chat (nothing is sent)
    python -m testbuddy ai plan "..." --url ... --answer-file answer.txt --out plan.json   check the chat's answer
    python -m testbuddy ai plan "log in and add a backpack to the cart" --platform web --url http://... --out plan.json
                                                    the AI writes a plan for you to review; it is not run

Exit codes of run: 0 all passed, 1 a test failed, 2 blocked or could not run, 3 invalid plan.
"""
from __future__ import annotations

import argparse
import os
import sys
import json
import shutil
import threading
import webbrowser
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from .doctor import areas, checks, ready
from .drivers import driver_for
from .plan import PlanError, Step, app_file_exists, load_plan, load_plans
from .report import write_report
from .runner import BLOCKED, ERROR, FAILED, PASSED, run_plan
from .safety import preapproved_api_change

MAX_PARALLEL = 8
MARK = {PASSED: "PASS", FAILED: "FAIL", BLOCKED: "BLOCK", "SKIPPED": "skip", ERROR: "ERROR"}


def ask_approval(step: Step, reason: str) -> bool:
    if not sys.stdin.isatty():
        print(f"  ! Step '{step.summary()}' {reason}. No one to approve it here, so it is blocked.")
        return False
    try:
        answer = input(f"  ? Step '{step.summary()}' {reason}. Run it? Type yes to approve: ").strip().lower()
    except EOFError:                         # stdin closed: no one can answer, so it is not approved
        print(f"\n  ! No answer, so step '{step.summary()}' is blocked.")
        return False
    return answer == "yes"


def with_server(url: str, server: str) -> str:
    """https://staging.example.com + http://127.0.0.1:8765/demo-shop/api/ -> https://staging.example.com/demo-shop/api/"""
    from urllib.parse import urlparse
    s, u = urlparse(server if "://" in server else "https://" + server), urlparse(url)
    return u._replace(scheme=s.scheme, netloc=s.netloc).geturl()


def _notify_after(a, entries) -> None:
    """--slack / --jira: only when asked. Problems here never change the test result."""
    from . import notify
    results = [e["result"] for e in entries if e.get("result")]
    if a.slack and results:
        try:
            notify.send_slack(notify.slack_text(results, a.title))
            print("Slack: summary sent.")
        except notify.NotifyError as e:
            print(f"Slack: not sent. {e}")
    if getattr(a, "teams", False) and results:
        try:
            notify.send_teams(notify.teams_card(results, a.title))
            print("Teams: summary sent.")
        except notify.NotifyError as e:
            print(f"Teams: not sent. {e}")
    if a.jira:
        for r in results:
            if not notify.should_file(r):
                continue
            try:
                info = notify.create_jira_issue(notify.load_run(r.folder))
                notify.save_record(r, "jira", info)
                print(f"Jira: {'already open' if info['duplicate'] else 'filed'} {info['key']} for '{r.name}': {info['url']}")
            except notify.NotifyError as e:
                print(f"Jira: '{r.name}' not filed. {e}")


def cmd_run(a) -> int:
    from . import ci
    files = ci.expand(a.plan)
    if not files:
        print("No plans found: give plan files, a folder of plans, or a pattern like plans/*.json")
        return 3
    in_ci = bool(os.environ.get("CI"))
    parallel = max(1, min(int(getattr(a, "parallel", 1) or 1), MAX_PARALLEL))
    work = []                            # (file, plan) per test; a plan with test data is one test per row
    for path in files:
        try:
            work += [(path, plan) for plan in load_plans(path, seed=a.seed)]
        except PlanError as e:
            work.append((path, e))
    entries: list[dict | None] = [None] * len(work)
    device_jobs, other_jobs = [], []
    from .cloud import CloudError, cloud_from, is_repository_key
    try:
        cloud = cloud_from({"cloud": a.cloud, "cloud_name": a.cloud_name, "cloud_device": a.cloud_device,
                            "cloud_model": a.cloud_model, "cloud_os_version": a.cloud_os_version})
    except CloudError as e:
        print(e)
        return 3
    if cloud and any(not isinstance(p, PlanError) and p.platform in ("android", "ios") for _, p in work):
        print(f"Device cloud: {cloud.describe()}")
    for i, (path, plan) in enumerate(work):
        if isinstance(plan, PlanError):
            print(f"{path}: {plan}")
            entries[i] = {"file": str(path), "name": path.stem, "result": None, "error": str(plan)}
            continue
        if a.server and plan.platform in ("web", "api"):
            plan.url = with_server(plan.url, a.server)
        app_path = a.app or plan.app_path
        if app_path and not app_file_exists(app_path) and not (cloud and is_repository_key(app_path)):
            print(f"{path}: app file not found: {app_path}")
            entries[i] = {"file": str(path), "name": plan.name, "result": None,
                          "error": f"App file not found: {app_path}"}
            continue
        (other_jobs if plan.platform in ("web", "api") else device_jobs).append((i, path, plan, app_path))

    printing = threading.Lock()

    def run_one(i, path, plan, app_path) -> None:
        lines = []                       # in parallel, each test's lines are printed together when it ends
        say = print if parallel == 1 else lines.append
        driver = driver_for(plan, appium_url=a.appium, udid=a.udid, app_path=app_path, viewport=a.viewport,
                            headless=not a.headed, web_engine=a.engine, browser=a.browser, grid=a.grid, cloud=cloud)
        if parallel == 1:
            print(f"Running '{plan.name}' ({len(plan.steps)} steps) ...")
        else:
            with printing:
                print(f"Started '{plan.name}' ({len(plan.steps)} steps)")

        def show(res):
            say(f"  [{MARK.get(res.status, res.status):>5}] {res.number:>2}. {res.summary}")
            if res.status == FAILED:
                say(f"          {res.message}")

        def approve(step, reason):
            if getattr(a, "approve_api_changes", False) and preapproved_api_change(step, reason):
                say(f"          approved up front (--approve-api-changes): {step.summary()}")
                return True
            with printing:                   # one question at a time
                return ask_approval(step, reason)
        result = run_plan(plan, driver, out_root=a.out, timeout=a.timeout, approve=approve, on_step=show)
        report = write_report(result)
        say(f"Result: {result.status} - {result.message}")
        if result.diagnosis.get("title"):
            say(f"Why:    {result.diagnosis.get('label')}: {result.diagnosis['title']}")
        say(f"Report: {report.resolve()}")
        say("")
        if lines:
            with printing:
                print(f"Finished '{plan.name}':")
                for line in lines:
                    print(line)
        entries[i] = {"file": str(path), "name": plan.name, "result": result}
        if len(work) == 1 and not a.no_open and not in_ci:
            webbrowser.open(report.resolve().as_uri())

    def run_device_plans() -> None:      # one phone or emulator: its plans always run one after another
        for job in device_jobs:
            run_one(*job)

    if parallel == 1:
        for job in sorted(device_jobs + other_jobs):
            run_one(*job)
    else:
        print(f"Running up to {parallel} tests at the same time (app tests still one at a time on the device).")
        with ThreadPoolExecutor(max_workers=parallel) as pool:
            futures = ([pool.submit(run_device_plans)] if device_jobs else []) + [
                pool.submit(run_one, *job) for job in other_jobs]
            for f in futures:
                f.result()
    entries = [e for e in entries if e is not None]
    if len(entries) > 1:
        passed = sum(1 for e in entries if e.get("result") and e["result"].status == PASSED)
        print(f"{passed} of {len(entries)} tests passed.")
        for e in entries:
            r = e.get("result")
            print(f"  [{MARK.get(r.status, r.status) if r else 'INVALID':>7}] {e['name']}")
    if a.junit:
        Path(a.junit).parent.mkdir(parents=True, exist_ok=True)
        Path(a.junit).write_text(ci.junit_xml(entries), encoding="utf-8")
        print(f"JUnit results: {Path(a.junit).resolve()}")
    summary = ci.markdown_summary(entries)
    if a.summary:
        Path(a.summary).parent.mkdir(parents=True, exist_ok=True)
        Path(a.summary).write_text(summary, encoding="utf-8")
    if ci.write_step_summary(summary):
        print("Summary added to the GitHub Actions run page.")
    _notify_after(a, entries)
    return ci.exit_code(entries)


def cmd_notify(a) -> int:
    """Send an earlier run to Slack or Jira, after a person has looked at it."""
    from . import notify
    if a.status:
        st = notify.status()
        for name in ("slack", "teams", "jira"):
            s = st[name]
            print(f"{name.title()}: " + ("set up" if s["configured"] else f"not set up (missing {', '.join(s['missing'])})"))
        if st["jira"]["configured"]:
            j = st["jira"]
            print(f"  Jira site {j['site']}, project {j['project']}, issue type {j['issue_type']}, login with {j['login']}")
        return 0
    if not a.folder or not (a.slack or a.teams or a.jira):
        print("Give a run folder and --slack, --teams and/or --jira, or --status.")
        return 3
    code = 0
    try:
        run = notify.load_run(a.folder)
    except notify.NotifyError as e:
        print(e)
        return 3
    if a.slack:
        try:
            notify.send_slack(notify.slack_text([run], a.title))
            notify.save_record(run, "slack", {"sent": True})
            print("Slack: sent.")
        except notify.NotifyError as e:
            print(f"Slack: not sent. {e}")
            code = 1
    if a.teams:
        try:
            notify.send_teams(notify.teams_card([run], a.title))
            notify.save_record(run, "teams", {"sent": True})
            print("Teams: sent.")
        except notify.NotifyError as e:
            print(f"Teams: not sent. {e}")
            code = 1
    if a.jira:
        try:
            info = notify.create_jira_issue(run)
            notify.save_record(run, "jira", info)
            print(f"Jira: {'already open' if info['duplicate'] else 'filed'} {info['key']}: {info['url']}")
            if info["attached"]:
                print(f"  attached: {', '.join(info['attached'])}")
        except notify.NotifyError as e:
            print(f"Jira: not filed. {e}")
            code = 1
    return code


def cmd_check(a) -> int:
    try:
        plan = load_plan(a.plan)
        runs = load_plans(a.plan, seed=a.seed)
    except PlanError as e:
        print(e)
        return 3
    where = plan.url if plan.platform in ("web", "api") else f"app {plan.app_package or '(not set)'}"
    print(f"OK: '{plan.name}', {len(plan.steps)} steps, {where}")
    for i, s in enumerate(plan.steps, 1):
        print(f"  {i:>2}. {s.summary()}")
    td = runs[0].extra.get("test_data") or {}
    if td.get("of"):
        print(f"Test data: {td['of']} rows, so {td['of']} tests: " + "; ".join(r.name for r in runs[:5])
              + ("; ..." if len(runs) > 5 else ""))
    made_up = {k: v for r in runs for k, v in (r.extra.get("test_data") or {}).get("made_up", {}).items()}
    if made_up:
        print("Made-up values (new for each run), for example: " + ", ".join(f"{k} = {v}" for k, v in made_up.items()))
    return 0


def cmd_ai(a) -> int:
    from . import ai
    if a.what == "status":
        s = ai.status()
        print(f"AI provider: {s['label']}" + (f", model {s['model']}" if s["model"] else ""))
        if s["missing"]:
            print(f"  Missing: {', '.join(s['missing'])}")
        if s["note"]:
            print(f"  {s['note']}")
        return 0 if s["configured"] or not s["provider"] else 1
    if a.what in ("explain", "fix"):
        return _ai_failed_run(a, ai)
    if not a.request:
        print('Describe the test, for example:  testbuddy ai plan "log in and check the welcome text" --platform web --url https://...')
        return 3
    app = {"url": a.url} if a.platform in ("web", "api") else         {"bundle_id": a.package} if a.platform == "ios" else {"package": a.package}
    if a.platform in ("android", "ios") and a.app:
        app["path"] = a.app
    request = " ".join(a.request)
    if a.what == "explore":
        return _ai_explore(a, ai, request, app)
    if a.what == "prompt":                    # copy and paste: GitHub Copilot Chat or any AI chat; nothing is sent
        try:
            text = ai.paste_prompt(request, a.platform, app)
        except ai.AIError as e:
            print(e)
            return 2
        if a.out:
            Path(a.out).write_text(text, encoding="utf-8")
            print(f"Saved: {Path(a.out).resolve()}")
        else:
            print(text)
        print("Paste this into GitHub Copilot Chat (or any AI chat), save its answer to a file, then:\n"
              f'  testbuddy ai plan "{request[:40]}..." --answer-file answer.txt --out plan.json  (same --platform/--url)',
              file=sys.stderr)
        return 0
    try:
        if a.answer_file:
            d = ai.plan_from_answer(Path(a.answer_file).read_text(encoding="utf-8", errors="replace"), request,
                                    a.platform, app)
        else:
            d = ai.draft_plan(request, a.platform, app)
    except ai.PasteProblem as e:
        print(e)
        print("\nPaste this back into the chat to get a corrected plan:\n" + e.fix_prompt)
        return 2
    except (ai.AIError, OSError) as e:
        print(e)
        return 2
    if d.mock:
        print("MOCK: this plan was made by fixed rules, not by AI.")
    who = "pasted from a chat" if a.answer_file else f"by {d.provider} {d.model}"
    print(f"Plan '{d.plan['name']}' ({len(d.plan['steps'])} steps), {who}"
          + (f" after {d.attempts} tries" if d.attempts > 1 else ""))
    for i, s in enumerate(d.plan["steps"], 1):
        print(f"  {i:>2}. {s.get('description') or s['action']}   [{s['action']} {s.get('target', '')}"
              + (f" = {s['value']}" if s.get("value") else "") + "]")
    for title, items in (("Guesses", d.assumptions), ("Please confirm", d.questions)):
        if items:
            print(f"{title}:")
            for x in items:
                print(f"  - {x}")
    for r in d.risky:
        print(f"  ! Step {r['step']} {r['reason']}: it will ask for approval when the test runs.")
    tokens = sum(u["input_tokens"] + u["output_tokens"] for u in d.usage)
    cost = [u["cost_usd"] for u in d.usage]
    if d.usage:
        print(f"Tokens: {tokens}" + (f", about ${sum(cost):.4f}" if cost and None not in cost else ", cost unknown"))
    if a.out:
        Path(a.out).write_text(json.dumps(d.plan, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
        print(f"Saved: {Path(a.out).resolve()}  (review it, then: testbuddy run {a.out})")
    else:
        print("Not saved: add --out plan.json to save it. Nothing was run.")
    return 0


def _usage_line(usage: list[dict]) -> str:
    tokens = sum(u.get("input_tokens", 0) + u.get("output_tokens", 0) for u in usage)
    cost = [u.get("cost_usd") for u in usage]
    return f"AI requests: {len(usage)}, tokens: {tokens}" + (
        f", about ${sum(cost):.4f}" if cost and None not in cost else ", cost unknown")


def _ai_explore(a, ai, goal: str, app: dict) -> int:
    from .ai.agents import explore
    if a.platform == "api":
        print("The explorer works on Android and iPhone apps and websites. For APIs use: testbuddy ai plan ... "
              "--platform api")
        return 3
    if a.platform == "web" and not a.url.startswith(("http://", "https://")):
        print("Give the website address with --url https://...")
        return 3
    if a.platform in ("android", "ios") and not a.package and not a.app:
        print("Give the app package (iPhone: the bundle id) with --package, or the app file with --app.")
        return 3
    try:
        provider = ai.get_provider()
    except ai.AIError as e:
        print(e)
        return 2
    from .plan import Plan
    plan = (Plan(name="Explore", steps=[], platform="web", url=a.url) if a.platform == "web"
            else Plan(name="Explore", steps=[], app_package=a.package, app_path=app.get("path", ""),
                      platform=a.platform))
    driver = driver_for(plan, appium_url=a.appium, udid=a.udid, app_path=app.get("path", ""), headless=not a.headed)
    if provider.mock:
        print("MOCK: the mock provider is not AI and cannot explore an app; it only shows the screens work.")
    print(f"Exploring with {provider.label} {provider.model}: {goal}")
    shown = [0]

    def progress(ex, png):
        for e in ex.log[shown[0]:]:
            if e.get("outcome"):
                step = e.get("step") or {}
                what = step.get("description") or step.get("action") or e.get("status")
                if "checks" in step:
                    what = "final checks: " + "; ".join(c.get("description") or c.get("target", "") for c in step["checks"])
                print(f"  {e['turn']:>2}. {what}  ->  {e['outcome']}")
                print(f"      AI: {e['thought']}")
                shown[0] += 1
    ex = explore(goal, a.platform, app, driver, provider, approve=ask_approval, max_steps=a.max_steps,
                 on_update=progress)
    print({"done": "Goal reached.", "stuck": "The AI could not reach the goal.", "limit": "Step limit reached.",
           "blocked": "Stopped: a risky step was not approved.", "stopped": "Stopped.",
           "error": "Stopped by a problem."}.get(ex.status, ex.status) + (f" {ex.message}" if ex.message else ""))
    if ex.made_up:
        print("Made-up values used: " + ", ".join(f"{k}={v}" for k, v in ex.made_up.items()))
    print(_usage_line(ex.usage))
    if not ex.steps:
        print("No steps were recorded, so no plan was written.")
        return 1
    print(f"Plan '{ex.plan['name']}' ({len(ex.steps)} steps):")
    for i, s in enumerate(ex.steps, 1):
        print(f"  {i:>2}. {s.get('description') or s['action']}   [{s['action']} {s.get('target', '')}"
              + (f" = {s['value']}" if s.get("value") else "") + "]")
    if a.out:
        Path(a.out).write_text(json.dumps(ex.plan, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
        print(f"Saved: {Path(a.out).resolve()}  (review it, then: testbuddy run {a.out})")
    else:
        print("Not saved: add --out plan.json to save it.")
    return 0 if ex.status == "done" else 1


def _ai_failed_run(a, ai) -> int:
    from .ai.agents import explain, load_failure, propose_fix
    from .plan import read_plan_json
    if not a.request:
        print(f"Give the run folder, for example:  testbuddy ai {a.what} runs/20261210-160026-my-test --plan plan.json")
        return 3
    folder = Path(" ".join(a.request))
    if a.what == "fix" and not a.plan:
        print("Give the plan file the run used: --plan plan.json")
        return 3
    try:
        plan = read_plan_json(a.plan) if a.plan else {}
        failure = load_failure(folder, plan)
        if a.what == "explain":
            e = explain(failure)
        else:
            f = propose_fix(failure)
    except (ai.AIError, PlanError) as e:
        print(e)
        return 2
    if a.what == "explain":
        print(("MOCK (not AI): " if e.mock else f"Written by AI ({e.provider} {e.model}); check it against the evidence.\n")
              + f"{e.label}: {e.summary}\nWhy: {e.cause}")
        for title, items in (("Evidence", e.evidence), ("What to do", e.next_steps)):
            if items:
                print(title + ":")
                for x in items:
                    print(f"  - {x}")
        print(_usage_line(e.usage))
        return 0
    print(("MOCK (not AI): " if f.mock else f"Proposed by AI ({f.provider} {f.model}):\n") + f.explanation)
    print(_usage_line(f.usage))
    if not f.diff:
        print("No change proposed" + (" (the AI thinks the app is wrong, not the test)." if f.kind == "app_bug" else "."))
        return 1
    for d in f.diff:
        print(f"  Step {d['step']}: " + {"edit": f"{d['before']}  ->  {d['after']}",
                                          "insert_before": f"add before it: {d['after']}",
                                          "remove": f"remove: {d['before']}"}[d["change"]])
        if d["why"]:
            print(f"      because: {d['why']}")
    for w in f.warnings:
        print(f"  ! {w}")
    out = Path(a.out or a.plan)
    if not sys.stdin.isatty():
        print("Nothing was saved: run this in a terminal to approve the change.")
        return 1
    if input(f"Save the fixed plan to {out} and run it? Type yes to approve: ").strip().lower() != "yes":
        print("Not saved.")
        return 1
    if out.exists() and out.resolve() == Path(a.plan).resolve():
        backup = out.with_name(out.name + ".bak")
        backup.write_text(Path(a.plan).read_text(encoding="utf-8"), encoding="utf-8")
        print(f"The old plan is kept as {backup}")
    out.write_text(json.dumps(f.plan, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    print(f"Saved: {out.resolve()}. Running it again to check the fix ...")
    return main(["run", str(out), "--appium", a.appium] + (["--udid", a.udid] if a.udid else []))


def cmd_export(a) -> int:
    from .export import FORMATS, ExportError, export_plan, formats_for
    from .plan import read_plan_json
    if a.show_style:
        from .cucumber import STYLE_HELP, StyleError, load_style
        try:
            style = load_style(a.show_style, actor=a.actor)
        except StyleError as e:
            print(e)
            return 3
        print(json.dumps({k: v for k, v in style.items() if k not in ("label",)}, indent=2))
        print("\n" + STYLE_HELP, file=sys.stderr)
        return 0
    if not a.plan:
        print("Name the plan to export (or use --show-style).")
        return 3
    try:
        plan = load_plan(a.plan)
        data = read_plan_json(a.plan)
    except PlanError as e:
        print(f"{a.plan}: {e}")
        return 3
    fmt = a.to or (formats_for(plan.platform)[0]["id"])
    try:
        name, code = export_plan(data, fmt, base_dir=Path(a.plan).parent, style=a.style, actor=a.actor)
    except ExportError as e:
        print(e)
        return 3
    if isinstance(code, bytes):                    # Cucumber: several files, as a folder (or the zip itself)
        return _write_files(name, code, a, FORMATS[fmt]["label"])
    out = Path(a.out) if a.out else Path(name)
    if out.is_dir():
        out = out / name
    if out.exists() and not a.force:
        print(f"{out} already exists. Choose another --out, or add --force to replace it.")
        return 3
    out.write_text(code, encoding="utf-8")
    print(f"Wrote {out} ({FORMATS[fmt]['label']}). Read the comment at the top for how to run it.")
    return 0


def _write_files(name: str, blob: bytes, a, label: str) -> int:
    """A Cucumber export: --out x.zip writes the zip; otherwise its files go into a folder (default: the plan's)."""
    import io
    import zipfile
    if a.out.lower().endswith(".zip"):
        out = Path(a.out)
        if out.exists() and not a.force:
            print(f"{out} already exists. Choose another --out, or add --force to replace it.")
            return 3
        out.write_bytes(blob)
        print(f"Wrote {out} ({label}). Unzip it and read HOW-TO-RUN.md.")
        return 0
    folder = Path(a.out) if a.out else Path(name[:-4])
    with zipfile.ZipFile(io.BytesIO(blob)) as z:
        files = {n.split("/", 1)[1]: z.read(n) for n in z.namelist()}
    there = [p for p in files if (folder / p).exists()]
    if there and not a.force:
        print(f"{folder} already has {', '.join(there[:3])}{' ...' if len(there) > 3 else ''}. "
              "Choose another --out, or add --force to replace them.")
        return 3
    for p, data in files.items():
        (folder / p).parent.mkdir(parents=True, exist_ok=True)
        (folder / p).write_bytes(data)
    feature = next(p for p in files if p.endswith(".feature"))
    print(f"Wrote {len(files)} files to {folder} ({label}): {feature} and the Java code that runs it.\n"
          f"Read {folder / 'HOW-TO-RUN.md'} for how to add them to your project and run them.")
    return 0


def cmd_import(a) -> int:
    import re
    from .apiimport import ImportError_, import_text
    src = Path(a.flow)
    if not src.is_file():
        print(f"{src} was not found.")
        return 3
    try:
        kind, plans, notes = import_text(src.read_text(encoding="utf-8-sig"), src.name, base_url=a.url)
    except ImportError_ as e:
        print(f"{src}: {e}")
        return 3
    stem = re.sub(r"[-_.](postman_collection|openapi|swagger)$", "", src.stem, flags=re.I)
    if len(plans) == 1:
        targets = [Path(a.out) / (stem + ".json") if a.out and Path(a.out).is_dir()
                   else Path(a.out) if a.out else src.with_name(stem + ".json")]
    else:
        folder = Path(a.out) if a.out else src.parent
        if a.out and folder.suffix.lower() == ".json":
            print(f"This file makes {len(plans)} plans: give a folder for --out, not a file.")
            return 3
        folder.mkdir(parents=True, exist_ok=True)
        targets = [folder / (stem + "-" + (re.sub(r"[^a-z0-9]+", "-", p["name"].split(":")[-1].lower()).strip("-")
                                           or str(i)) + ".json") for i, p in enumerate(plans, 1)]
    existing = [t for t in targets if t.exists()]
    if existing and not a.force:
        print(f"{existing[0]} already exists. Choose another --out, or add --force to replace it.")
        return 3
    label = {"maestro": "a Maestro flow", "openapi": "an OpenAPI description", "postman": "a Postman collection"}[kind]
    print(f"Read {label}.")
    for plan, target in zip(plans, targets):
        target.write_text(json.dumps(plan, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
        rows = f", test data: {len(plan['data'])} row" if plan.get("data") else ""
        print(f"Wrote {target}: {len(plan['steps'])} steps{rows}.")
    for note in notes:
        print(f"  Note: {note}")
    print("Look at each plan, then check it: the command you just used, with  check <plan.json>  after testbuddy")
    return 0


def cmd_scan(a) -> int:
    """Accessibility and speed of one web page, or accessibility of an Android app's first screen."""
    from .plan import plan_from_dict
    if a.package:
        body = {"name": f"Scan {a.package}", "app": {"package": a.package},
                "steps": [{"action": "check_accessibility", "value": a.level}]}
    elif a.url.startswith(("http://", "https://")):
        body = {"name": f"Scan {a.url}", "platform": "web", "app": {"url": a.url},
                "steps": [{"action": "check_speed", "value": a.speed},            # first: the scan adds its own work
                          {"action": "check_accessibility", "value": a.level}]}
    else:
        print("Give a web address (https://...) or --package for an Android app.")
        return 3
    try:
        plan = plan_from_dict(body)
    except PlanError as e:
        print(e)
        return 3
    driver = driver_for(plan, appium_url=a.appium, udid=a.udid, headless=not a.headed, web_engine=a.engine)
    print(f"Scanning {a.package or a.url} ...")
    result = run_plan(plan, driver, a.out)
    for s in result.steps:
        d = s.details or {}
        print(f"  [{MARK.get(s.status, s.status):>5}] {s.summary}")
        if s.message:
            print(f"          {s.message}")
        if d.get("kind") == "speed":
            from .quality import SPEED_METRICS
            print("          " + ", ".join(f"{k} {d.get(k)}" for k in SPEED_METRICS if d.get(k) is not None))
        for i in d.get("issues", [])[:15]:
            print(f"          {i['impact']:>8}: {i['help']} ({i['count']}x, {i.get('standard', '')}) "
                  f"e.g. {i['nodes'][0]['target'] if i.get('nodes') else ''}")
        for note in d.get("notes", []):
            print(f"          {note}")
    report = write_report(result)
    print(f"Report: {report}")
    return 0 if result.status == PASSED else 1


def cmd_stats(a) -> int:
    """Pass rate, flaky tests and why tests fail, from the run folders on this computer."""
    import json as _json
    from . import analytics
    if not Path(a.folder).is_dir():
        print(f"No folder {a.folder}. Give the folder that holds your run folders (default: runs).")
        return 3
    s = analytics.summarize(analytics.records_from_folder(a.folder), days=a.days)
    print(_json.dumps(s, indent=2) if a.json else analytics.text_report(s))
    return 0


def cmd_mcp(a) -> int:
    """Serve Test Buddy to AI assistants over MCP (stdio). Only JSON goes to standard output."""
    from .mcp_server import Server, serve
    for stream in (sys.stdin, sys.stdout):
        stream.reconfigure(encoding="utf-8")
    server = Server(a.root, a.out, appium=a.appium, udid=a.udid)
    print(f"Test Buddy MCP server: plans under {server.root}, runs in {server.out}", file=sys.stderr)
    serve(server)
    return 0


def cmd_devices(a) -> int:
    from .devices import NONE_CONNECTED, list_devices
    if not shutil.which("adb"):
        print("adb was not found: install Android Studio (platform-tools) and add it to PATH.")
        return 2
    devices = list_devices()
    if not devices:
        print(NONE_CONNECTED)
        return 2
    for d in devices:
        mark = "ready    " if d.ready else "NOT READY"
        print(f"[{mark}] {d.udid:24} {d.label()}")
        if d.problem:
            print(f"            {d.problem}")
    ready = [d for d in devices if d.ready]
    if len(ready) > 1:
        print("Several devices are ready: choose one with  run ... --udid <id>")
    return 0 if ready else 2


def cmd_doctor(a) -> int:
    results = checks(a.appium)
    print("Test Buddy doctor")
    for c in results:
        mark = {True: "ok", False: "!!", None: "--"}[c["ok"]]
        print(f"  [{mark}] {c['name']}: {c['detail']}")
    print("What you can test")
    status = {"ready": "Ready", "setup": "Needs setup", "unknown": "Can't check from here"}
    summary = areas(results, appium_url=a.appium)
    for area in summary:
        print(f"  {area['name']}: {status[area['status']]} ({area['detail']})")
    good = ready(results)
    if good:
        print("Ready to run tests in the areas marked Ready.")
    elif any(area["status"] == "ready" for area in summary):
        print("The areas marked Ready work now. Fix the items marked !! for the others.")
    else:
        print("Fix the items marked !! first.")
    return 0 if good else 1


def cmd_demo_site(a) -> int:
    import time

    from .demo_site import start
    try:
        server, address = start(a.port)
    except OSError:
        print(f"Port {a.port} is in use (is the Test Buddy web app running? It serves the demo shop too).")
        return 1
    print(f"Buddy Shop demo website: {address}  (Ctrl+C to stop)")
    try:
        while True:
            time.sleep(1)
    except KeyboardInterrupt:
        server.shutdown()
    return 0


def _browser_choice(value: str) -> str:
    v = value.strip()
    if v.lower() in ("chrome", "edge", "firefox", "webkit", "safari", "iphone") or v.lower().startswith("iphone:"):
        return v if v.lower().startswith("iphone:") else v.lower()
    raise argparse.ArgumentTypeError("use chrome, edge, firefox, webkit or iphone (or iphone:'iPhone 13')")


def main(argv=None) -> int:
    for stream in (sys.stdout, sys.stderr):        # CI logs and redirected output: never crash on • or “”
        if not stream.isatty() and hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8", errors="replace")
    p = argparse.ArgumentParser(prog="testbuddy", description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = p.add_subparsers(dest="cmd", required=True)
    r = sub.add_parser("run", help="run test plans")
    r.add_argument("plan", nargs="+", help="plan files, folders of plans, or patterns like plans/*.json")
    r.add_argument("--server", default="", help="websites and APIs: test on this server instead, keeping each "
                   "plan's path, e.g. https://staging.example.com")
    r.add_argument("--junit", default="", help="write JUnit XML results here (for CI)")
    r.add_argument("--approve-api-changes", action="store_true",
                   help="APIs: approve POST, PUT and PATCH requests without asking (for CI against a test server). "
                        "Deleting, paying, ordering and confirming still need a person")
    r.add_argument("--summary", default="", help="write a Markdown summary here")
    r.add_argument("--slack", action="store_true", help="send a summary to Slack afterwards (TB_SLACK_WEBHOOK)")
    r.add_argument("--teams", action="store_true", help="send a summary to Microsoft Teams afterwards (TB_TEAMS_WEBHOOK)")
    r.add_argument("--jira", action="store_true", help="file a Jira issue for each likely app bug or crash (TB_JIRA_*)")
    r.add_argument("--title", default="", help="title of the Slack / Teams message, e.g. Nightly tests")
    r.add_argument("--appium", default="http://127.0.0.1:4723")
    r.add_argument("--udid", default="")
    r.add_argument("--cloud", default="", help="apps: run on a device cloud: perfecto (or TB_CLOUD); the token only "
                                               "from TB_PERFECTO_TOKEN")
    r.add_argument("--cloud-name", default="", help="Perfecto: the cloud name, <name>.perfectomobile.com "
                                                    "(or TB_PERFECTO_CLOUD)")
    r.add_argument("--cloud-device", default="", help="cloud: one device id (or TB_CLOUD_DEVICE)")
    r.add_argument("--cloud-model", default="", help="cloud: any device of this model, e.g. 'Galaxy S.*' "
                                                     "(or TB_CLOUD_MODEL)")
    r.add_argument("--cloud-os-version", default="", help="cloud: the Android or iOS version (or TB_CLOUD_OS_VERSION)")
    r.add_argument("--app", default="", help="app file to install (.apk; iPhone: .app or .ipa); default: the plan's app.path")
    r.add_argument("--out", default="runs")
    r.add_argument("--timeout", type=float, default=10.0, help="seconds to wait for an element")
    r.add_argument("--no-open", action="store_true", help="do not open the report in the browser")
    r.add_argument("--viewport", default="1280x800", help="websites: browser window size")
    r.add_argument("--headed", action="store_true", help="websites: show the browser window while testing")
    r.add_argument("--engine", choices=("playwright", "selenium"), default="playwright",
                   help="websites: Playwright (default) or Selenium")
    r.add_argument("--browser", type=_browser_choice, default="chrome",
                   help="websites: the browser. Playwright: chrome (its Chromium), firefox, webkit (Safari's "
                        "engine) or iphone (WebKit as an iPhone 15: its screen, touch and Safari's user agent; "
                        "iphone:'iPhone 13' for another model; not a real iPhone); Selenium: the installed chrome, "
                        "edge or firefox")
    r.add_argument("--grid", default="", help="websites with --engine selenium: run the browser on this Selenium "
                                              "Grid, e.g. http://127.0.0.1:4444")
    r.add_argument("--parallel", type=int, default=1, help=f"run up to this many website/API tests at the same "
                                                           f"time (1-{MAX_PARALLEL}); app tests stay one at a time")
    r.add_argument("--seed", default=None, help="made-up test values ({{fake:...}}): the same values every time")
    c = sub.add_parser("check", help="check a plan without running it")
    c.add_argument("plan")
    c.add_argument("--seed", default=None)
    d = sub.add_parser("doctor", help="check this computer is ready")
    d.add_argument("--appium", default="http://127.0.0.1:4723")
    n = sub.add_parser("notify", help="send an earlier run to Slack, Teams or Jira")
    n.add_argument("folder", nargs="?", default="")
    n.add_argument("--slack", action="store_true")
    n.add_argument("--teams", action="store_true")
    n.add_argument("--jira", action="store_true")
    n.add_argument("--status", action="store_true", help="show whether Slack and Jira are set up")
    n.add_argument("--title", default="")
    ai_p = sub.add_parser("ai", help="AI: provider status, or write a plan from a description")
    ai_p.add_argument("what", choices=("status", "plan", "prompt", "explore", "explain", "fix"))
    ai_p.add_argument("--answer-file", default="", help="plan: check an answer pasted from Copilot Chat (or any AI chat)")
    ai_p.add_argument("request", nargs="*", help="what to test, in words")
    ai_p.add_argument("--platform", choices=("android", "ios", "web", "api"), default="web")
    ai_p.add_argument("--url", default="", help="websites and APIs: the start address")
    ai_p.add_argument("--package", default="", help="Android: the app package; iPhone: the bundle id")
    ai_p.add_argument("--app", default="", help="Android: the app file (.apk); iPhone: .app (simulator) or .ipa")
    ai_p.add_argument("--out", default="", help="save the plan here (plan, explore: it is never run by them)")
    ai_p.add_argument("--plan", default="", help="explain, fix: the plan file the failed run used")
    ai_p.add_argument("--max-steps", type=int, default=20, help="explore: stop after this many actions")
    ai_p.add_argument("--appium", default="http://127.0.0.1:4723")
    ai_p.add_argument("--udid", default="")
    ai_p.add_argument("--headed", action="store_true", help="explore: show the browser window")
    m = sub.add_parser("import", help="turn an OpenAPI / Swagger file, a Postman collection or a Maestro flow "
                                      "into Test Buddy plans")
    m.add_argument("flow", help="the file to import")
    m.add_argument("--out", default="", help="plan file or folder to write (default: next to the file, .json)")
    m.add_argument("--url", default="", help="APIs: the address to test, instead of the one in the file")
    m.add_argument("--force", action="store_true", help="replace the file if it exists")
    sc = sub.add_parser("scan", help="accessibility and speed of a web page, or accessibility of an Android app")
    sc.add_argument("url", nargs="?", default="", help="the web page address")
    sc.add_argument("--package", default="", help="Android: scan this app's first screen instead")
    sc.add_argument("--level", default="serious", help="lowest accessibility impact that fails (default serious)")
    sc.add_argument("--speed", default="lcp<4000 cls<0.25 tbt<600",
                    help="speed limits (default: the 'poor' marks of Google's Core Web Vitals)")
    sc.add_argument("--engine", choices=("playwright", "selenium"), default="playwright")
    sc.add_argument("--headed", action="store_true")
    sc.add_argument("--appium", default="http://127.0.0.1:4723")
    sc.add_argument("--udid", default="")
    sc.add_argument("--out", default="runs")
    st = sub.add_parser("stats", help="pass rate, flaky tests and why tests fail, from earlier runs")
    st.add_argument("folder", nargs="?", default="runs", help="the folder with run folders (default: runs)")
    st.add_argument("--days", type=int, default=30, choices=range(1, 366), metavar="1-365")
    st.add_argument("--json", action="store_true", help="the numbers as JSON")
    m = sub.add_parser("mcp", help="serve Test Buddy to AI assistants (Model Context Protocol over stdio)")
    m.add_argument("--root", default=".", help="the project folder: plans are read only inside it (default: here)")
    m.add_argument("--out", default="runs", help="where run folders go, inside --root (default: runs)")
    m.add_argument("--appium", default="http://127.0.0.1:4723")
    m.add_argument("--udid", default="")
    sub.add_parser("devices", help="list connected Android emulators and phones, and what to fix")
    x = sub.add_parser("export", help="write a plan as code (Playwright, Selenium, Appium, Cucumber or a Python "
                                      "API test)")
    x.add_argument("plan", nargs="?", default="")
    x.add_argument("--to", default="", help="playwright-python, selenium-python, selenium-java, appium-java, "
                                            "appium-python, api-python, maestro, appium-java-ios, appium-python-ios, "
                                            "cucumber-java or cucumber-java-ios (default: the first that fits)")
    x.add_argument("--out", default="", help="file or folder to write (default: a name from the plan, here); "
                                             "Cucumber: a folder, or a name ending in .zip")
    x.add_argument("--force", action="store_true", help="replace the file if it exists")
    x.add_argument("--style", default="plain", help="Cucumber step style: plain, actor, or a style file (JSON)")
    x.add_argument("--actor", default="", help="Cucumber: who does the steps in the actor style, e.g. customer")
    x.add_argument("--show-style", default="", metavar="STYLE",
                   help="print a step style as JSON (a start for your own style file) and what each part means")
    s = sub.add_parser("demo-site", help="serve the Buddy Shop demo website")
    s.add_argument("--port", type=int, default=8765)
    from .envfile import load_env
    load_env()
    a = p.parse_args(argv)
    return {"run": cmd_run, "check": cmd_check, "doctor": cmd_doctor, "demo-site": cmd_demo_site, "export": cmd_export, "devices": cmd_devices, "import": cmd_import,
            "notify": cmd_notify, "ai": cmd_ai, "scan": cmd_scan, "stats": cmd_stats, "mcp": cmd_mcp}[a.cmd](a)
