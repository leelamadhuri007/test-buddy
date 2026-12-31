"""Jira, Slack and Microsoft Teams. Nothing is ever sent on its own: only when a person asks (the --slack / --jira flags of
`testbuddy run`, `testbuddy notify`, or a button in the web app).

Setup is read from environment variables only; keys are never stored, printed or written to a report:

    Slack:  TB_SLACK_WEBHOOK      an incoming-webhook address (https://hooks.slack.com/services/...)
    Teams:  TB_TEAMS_WEBHOOK      a Teams Workflows "When a Teams webhook request is received" address (or an older
                                  incoming-webhook connector address); the message is an Adaptive Card
    Jira:   TB_JIRA_URL           https://yourcompany.atlassian.net (or your Jira server)
            TB_JIRA_PROJECT       project key, e.g. QA
            TB_JIRA_TOKEN         API token (Jira Cloud) or personal access token (Jira Server / Data Center)
            TB_JIRA_EMAIL         your Jira login email (Jira Cloud only; leave unset for a personal access token)
            TB_JIRA_ISSUE_TYPE    optional, default Bug

Jira issues are not duplicated: each issue gets a label made from the test, the failing step and the kind of
problem; if an open issue with that label exists, its key is returned instead of filing a new one.
"""
from __future__ import annotations

import base64
import hashlib
import json
import mimetypes
import os
import re
import urllib.error
import urllib.parse
import urllib.request
import uuid
from pathlib import Path

from .bugreport import bug_report

TIMEOUT = 20
FILE_FOR = ("APP_BUG", "APP_CRASH")          # what `run --jira` files by itself; a person can file any failure


class NotifyError(Exception):
    pass


# ---------------------------------------------------------------- reading runs

class _Obj(dict):
    __getattr__ = dict.get


def load_run(folder: str | Path) -> _Obj:
    """A finished run, read back from its folder (results.json), with attribute access like RunResult."""
    folder = Path(folder)
    try:
        data = json.loads((folder / "results.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        raise NotifyError(f"No results.json in {folder}: is that a Test Buddy run folder?") from None
    run = _Obj(data)
    run["steps"] = [_Obj(s) for s in data.get("steps", [])]
    run["folder"] = str(folder)
    return run


def failed_step(run):
    return next((s for s in run.steps if s.status in ("FAILED", "BLOCKED")), None)


def ci_link() -> str:
    """The CI build page: GitHub Actions, GitLab CI (CI_JOB_URL), Jenkins (BUILD_URL), or TB_RUN_URL for others."""
    if os.environ.get("TB_RUN_URL"):
        return os.environ["TB_RUN_URL"]
    e = os.environ
    if e.get("GITHUB_RUN_ID") and e.get("GITHUB_REPOSITORY"):
        return f"{e.get('GITHUB_SERVER_URL', 'https://github.com')}/{e['GITHUB_REPOSITORY']}/actions/runs/{e['GITHUB_RUN_ID']}"
    if e.get("GITLAB_CI") and e.get("CI_JOB_URL"):
        return e["CI_JOB_URL"]
    if e.get("JENKINS_URL") and e.get("BUILD_URL"):
        return e["BUILD_URL"]
    return ""


# ---------------------------------------------------------------- setup

def status() -> dict:
    """Which integrations are set up. Never returns a key or token."""
    e = os.environ
    slack_missing = [] if e.get("TB_SLACK_WEBHOOK") else ["TB_SLACK_WEBHOOK"]
    jira_missing = [n for n in ("TB_JIRA_URL", "TB_JIRA_PROJECT", "TB_JIRA_TOKEN") if not e.get(n)]
    jira_url = e.get("TB_JIRA_URL", "")
    teams_missing = [] if e.get("TB_TEAMS_WEBHOOK") else ["TB_TEAMS_WEBHOOK"]
    return {
        "slack": {"configured": not slack_missing, "missing": slack_missing},
        "teams": {"configured": not teams_missing, "missing": teams_missing},
        "jira": {"configured": not jira_missing, "missing": jira_missing,
                 "site": urllib.parse.urlparse(jira_url).netloc if jira_url else "",
                 "project": e.get("TB_JIRA_PROJECT", ""), "issue_type": e.get("TB_JIRA_ISSUE_TYPE", "Bug"),
                 "login": "email and API token (Jira Cloud)" if e.get("TB_JIRA_EMAIL") else
                          "personal access token (Jira Server / Data Center)"},
    }


def _check_address(url: str, what: str) -> str:
    u = urllib.parse.urlparse(url)
    local = u.hostname in ("127.0.0.1", "localhost", "::1")
    if u.scheme != "https" and not (u.scheme == "http" and local):
        raise NotifyError(f"The {what} address must start with https://")
    return url.rstrip("/")


def _http(method: str, url: str, body: bytes | None = None, headers: dict | None = None, hide: str = "") -> tuple:
    req = urllib.request.Request(url, data=body, method=method, headers={"User-Agent": "TestBuddy", **(headers or {})})
    try:
        with urllib.request.urlopen(req, timeout=TIMEOUT) as r:
            return r.status, r.read().decode("utf-8", "replace")
    except urllib.error.HTTPError as e:
        return e.code, e.read().decode("utf-8", "replace")
    except (urllib.error.URLError, OSError) as e:
        where = urllib.parse.urlparse(url).netloc
        raise NotifyError(f"Could not reach {where}: {getattr(e, 'reason', e)}".replace(hide or "\0", "•••")) from None


# ---------------------------------------------------------------- Slack

MARK = {"PASSED": "✔", "STOPPED": "■"}          # all others: ✖


def _overall(runs: list) -> str:
    """PASSED when all passed; STOPPED when nothing worse happened than a person stopping a run; else FAILED."""
    seen = {r.status for r in runs} - {"PASSED"}
    return "FAILED" if seen - {"STOPPED"} else "STOPPED" if seen else "PASSED"


def slack_text(runs: list, title: str = "") -> str:
    """One message for one or more runs: the totals, then each problem with its likely cause."""
    counts = {}
    for r in runs:
        counts[r.status] = counts.get(r.status, 0) + 1
    words = {"PASSED": "passed", "FAILED": "failed", "BLOCKED": "blocked", "ERROR": "could not run"}
    total = ", ".join(f"{n} {words.get(s, s.lower())}" for s, n in counts.items())
    icon = {"PASSED": ":white_check_mark:", "STOPPED": ":black_square_for_stop:"}
    lines = [f"{icon.get(_overall(runs), ':x:')} *{title or 'Test Buddy'}*: {total}"]
    for r in runs:
        if r.status == "PASSED":
            if len(runs) <= 10:
                lines.append(f"• :white_check_mark: {r.name}")
            continue
        d = r.diagnosis or {}
        s = failed_step(r)
        where = f" at step {s.number} ({s.summary})" if s else ""
        lines.append(f"• {icon.get(r.status, ':x:')} *{r.name}*: {r.status.lower()}{where}")
        if d.get("title"):
            lines.append(f"    {d.get('label', '')}: {d['title']}")
        elif r.message:
            lines.append(f"    {r.message}")
    link = ci_link()
    if link:
        lines.append(f"<{link}|Open the build>")
    return "\n".join(lines)[:3500]


def send_slack(text: str) -> None:
    hook = os.environ.get("TB_SLACK_WEBHOOK", "")
    if not hook:
        raise NotifyError("Slack is not set up: set TB_SLACK_WEBHOOK to an incoming-webhook address.")
    _check_address(hook, "Slack webhook")
    status_code, answer = _http("POST", hook, json.dumps({"text": text}).encode(),
                                {"Content-Type": "application/json"}, hide=hook)
    if status_code >= 300:
        raise NotifyError(f"Slack refused the message (HTTP {status_code}: {answer[:200]}). "
                          "Check that TB_SLACK_WEBHOOK is a current incoming-webhook address.")


# ---------------------------------------------------------------- Microsoft Teams

def teams_card(runs: list, title: str = "", text: str = "") -> dict:
    """An Adaptive Card message (what Teams Workflows and incoming webhooks accept) for one or more runs, or a
    plain text card when text is given."""
    body: list[dict] = []
    if text:
        body.append({"type": "TextBlock", "text": text, "wrap": True})
    else:
        counts: dict[str, int] = {}
        for r in runs:
            counts[r.status] = counts.get(r.status, 0) + 1
        words = {"PASSED": "passed", "FAILED": "failed", "BLOCKED": "blocked", "ERROR": "could not run"}
        overall = _overall(runs)
        body.append({"type": "TextBlock", "size": "Medium", "weight": "Bolder", "wrap": True,
                     "color": {"PASSED": "Good", "STOPPED": "Default"}.get(overall, "Attention"),
                     "text": f"{MARK.get(overall, '✖')} {title or 'Test Buddy'}"})
        body.append({"type": "TextBlock", "spacing": "None", "isSubtle": True, "wrap": True,
                     "text": ", ".join(f"{n} {words.get(s, s.lower())}" for s, n in counts.items())})
        facts = []
        for r in runs:
            if r.status == "PASSED":
                if len(runs) <= 10:
                    facts.append({"title": "✔ passed", "value": r.name})
                continue
            d, s = r.diagnosis or {}, failed_step(r)
            value = r.name + (f", step {s.number} ({s.summary})" if s else "")
            if d.get("title"):
                value += f". {d.get('label', '')}: {d['title']}"
            elif r.message:
                value += f". {r.message}"
            facts.append({"title": f"{MARK.get(r.status, '✖')} {r.status.lower()}", "value": value[:400]})
        if facts:
            body.append({"type": "FactSet", "facts": facts[:25]})
    card = {"$schema": "http://adaptivecards.io/schemas/adaptive-card.json", "type": "AdaptiveCard",
            "version": "1.4", "body": body, "msteams": {"width": "Full"}}
    link = ci_link()
    if link and not text:
        card["actions"] = [{"type": "Action.OpenUrl", "title": "Open the build", "url": link}]
    return {"type": "message", "attachments": [{"contentType": "application/vnd.microsoft.card.adaptive",
                                                "contentUrl": None, "content": card}]}


def send_teams(message: dict) -> None:
    hook = os.environ.get("TB_TEAMS_WEBHOOK", "")
    if not hook:
        raise NotifyError("Teams is not set up: set TB_TEAMS_WEBHOOK to the address of a Teams Workflows webhook "
                          "(or an incoming-webhook connector).")
    _check_address(hook, "Teams webhook")
    status_code, answer = _http("POST", hook, json.dumps(message).encode(), {"Content-Type": "application/json"},
                                hide=hook)
    if status_code >= 300 or "error" in answer[:200].lower():
        raise NotifyError(f"Teams refused the message (HTTP {status_code}: {answer[:200].replace(hook, '•••')}). "
                          "Check that TB_TEAMS_WEBHOOK is a current webhook address.")


# ---------------------------------------------------------------- Jira

def to_jira(markdown: str) -> str:
    """The bug report's Markdown as Jira wiki text."""
    out, code = [], False
    for line in markdown.splitlines():
        if line.startswith("```"):
            out.append("{noformat}")
            code = not code
            continue
        if code:
            out.append(line)
            continue
        line = re.sub(r"([{}\[\]])", r"\\\1", line)        # {{token}}, items[0]: not Jira markup
        m = re.match(r"^(#{1,6}) (.*)", line)
        if m:
            line = f"h{len(m.group(1))}. {m.group(2)}"
        line = re.sub(r"\*\*(.+?)\*\*", r"*\1*", line)
        line = re.sub(r"`([^`]+)`", r"{{\1}}", line)
        line = re.sub(r"^(\d+)\. ", "# ", line)
        line = re.sub(r"^- ", "* ", line)
        out.append(line)
    if code:
        out.append("{noformat}")
    return "\n".join(out)


def fingerprint(run) -> str:
    s = failed_step(run)
    d = run.diagnosis or {}
    raw = "|".join([run.name, str(s.number if s else ""), s.action if s else "", s.target if s else "",
                    d.get("category", run.status)])
    return "testbuddy-" + hashlib.sha1(raw.encode()).hexdigest()[:10]


def issue_fields(run) -> dict:
    d = run.diagnosis or {}
    summary = f"{d.get('title') or run.message or 'Test failed'}: {run.name}"
    report = bug_report(run)
    link = ci_link()
    if link:
        report += f"\n\nBuild: {link}\n"
    return {"summary": summary[:250], "description": to_jira(report)[:30000],
            "labels": ["testbuddy", fingerprint(run)]}


def _jira_setup() -> tuple[str, dict, str, str]:
    st = status()["jira"]
    if not st["configured"]:
        raise NotifyError(f"Jira is not set up: set {', '.join(st['missing'])}.")
    e = os.environ
    base = _check_address(e["TB_JIRA_URL"], "Jira")
    token = e["TB_JIRA_TOKEN"]
    if e.get("TB_JIRA_EMAIL"):
        auth = "Basic " + base64.b64encode(f"{e['TB_JIRA_EMAIL']}:{token}".encode()).decode()
    else:
        auth = "Bearer " + token
    return base, {"Authorization": auth, "Accept": "application/json"}, e["TB_JIRA_PROJECT"], token


def _jira_error(code: int, answer: str, token: str) -> str:
    try:
        data = json.loads(answer)
        msgs = list(data.get("errorMessages") or []) + [f"{k}: {v}" for k, v in (data.get("errors") or {}).items()]
        detail = "; ".join(msgs) or answer[:200]
    except ValueError:
        detail = answer[:200]
    hint = {401: " Check TB_JIRA_TOKEN (and TB_JIRA_EMAIL for Jira Cloud).",
            403: " Your Jira user may not be allowed to create issues in this project.",
            404: " Check TB_JIRA_URL and TB_JIRA_PROJECT."}.get(code, "")
    return f"Jira answered HTTP {code}: {detail}.{hint}".replace(token, "•••")


def find_open_issue(label: str) -> str:
    base, headers, project, token = _jira_setup()
    jql = f'project = "{project}" AND labels = "{label}" AND statusCategory != Done'
    q = urllib.parse.urlencode({"jql": jql, "fields": "key", "maxResults": 1})
    for path in ("/rest/api/3/search/jql", "/rest/api/2/search"):      # Jira Cloud, then Server / Data Center
        code, answer = _http("GET", f"{base}{path}?{q}", headers=headers, hide=token)
        if code in (404, 405, 410):
            continue
        if code >= 300:
            raise NotifyError(_jira_error(code, answer, token))
        issues = json.loads(answer).get("issues") or []
        return issues[0]["key"] if issues else ""
    return ""


def _attach(base: str, headers: dict, key: str, files: list[Path], token: str) -> list[str]:
    done = []
    for f in files:
        boundary = uuid.uuid4().hex
        ctype = mimetypes.guess_type(f.name)[0] or "application/octet-stream"
        body = (f"--{boundary}\r\nContent-Disposition: form-data; name=\"file\"; filename=\"{f.name}\"\r\n"
                f"Content-Type: {ctype}\r\n\r\n").encode() + f.read_bytes() + f"\r\n--{boundary}--\r\n".encode()
        code, answer = _http("POST", f"{base}/rest/api/2/issue/{key}/attachments", body,
                             {**headers, "X-Atlassian-Token": "no-check",
                              "Content-Type": f"multipart/form-data; boundary={boundary}"}, hide=token)
        if code < 300:
            done.append(f.name)
    return done


def evidence_files(run) -> list[Path]:
    s = failed_step(run)
    if not s or not run.folder:
        return []
    names = [s.screenshot, s.response, s.crash_log, "bug-report.md"]
    return [p for p in (Path(run.folder) / n for n in names if n) if p.is_file() and p.stat().st_size < 10_000_000]


def create_jira_issue(run) -> dict:
    """Files a Jira issue for a failed run, with its screenshot and evidence attached. Returns
    {key, url, duplicate, attached}."""
    if run.status == "PASSED":
        raise NotifyError("This run passed: there is nothing to report.")
    if run.status == "STOPPED":
        raise NotifyError("A person stopped this run: it is not a failure to report.")
    base, headers, project, token = _jira_setup()
    fields = issue_fields(run)
    existing = find_open_issue(fields["labels"][1])
    if existing:
        return {"key": existing, "url": f"{base}/browse/{existing}", "duplicate": True, "attached": []}
    body = {"fields": {"project": {"key": project}, "summary": fields["summary"],
                       "description": fields["description"], "labels": fields["labels"],
                       "issuetype": {"name": os.environ.get("TB_JIRA_ISSUE_TYPE") or "Bug"}}}
    code, answer = _http("POST", f"{base}/rest/api/2/issue", json.dumps(body).encode(),
                         {**headers, "Content-Type": "application/json"}, hide=token)
    if code >= 300:
        raise NotifyError(_jira_error(code, answer, token))
    key = json.loads(answer)["key"]
    attached = _attach(base, headers, key, evidence_files(run), token)
    return {"key": key, "url": f"{base}/browse/{key}", "duplicate": False, "attached": attached}


def should_file(run) -> bool:
    return run.status == "FAILED" and (run.diagnosis or {}).get("category") in FILE_FOR


def save_record(run, what: str, record: dict) -> None:
    """Remember in the run folder what was sent (shown in the web app), without any key."""
    if not run.folder:
        return
    f = Path(run.folder) / "integrations.json"
    try:
        data = json.loads(f.read_text(encoding="utf-8")) if f.is_file() else {}
    except ValueError:
        data = {}
    data[what] = record
    f.write_text(json.dumps(data, indent=2), encoding="utf-8")
