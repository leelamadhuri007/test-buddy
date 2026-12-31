"""HTML report of a run: result, plain-English reason, device, and every step with its screenshot.

report.html is written into the run folder next to results.json and screens/; open it in any browser. Keep the
folder together (zip it to share)."""
from __future__ import annotations

import html
from pathlib import Path

from .runner import BLOCKED, ERROR, FAILED, PASSED, SKIPPED, STOPPED, RunResult

STATUS = {PASSED: ("#0aac23", "✓", "Passed"), FAILED: ("#dc3c3d", "✕", "Failed"),
          BLOCKED: ("#fbb315", "!", "Blocked"), ERROR: ("#f18a59", "!", "Error"),
          STOPPED: ("#666666", "■", "Stopped"), SKIPPED: ("#9c9c9c", "–", "Not run")}


def esc(s: object) -> str:
    return html.escape(str(s if s is not None else ""))


def badge(status: str) -> str:
    color, icon, label = STATUS.get(status, ("#9c9c9c", "?", status))
    ink = "#0b0b0b" if status == BLOCKED else "#ffffff"
    return f'<span class="badge" style="background:{color};color:{ink}">{icon} {esc(label)}</span>'


def data_html(td: dict) -> str:
    """The test data row and made-up values of this run (secrets are only env:NAME references)."""
    if not td:
        return ""
    parts = []
    if td.get("of"):
        vals = ", ".join(f"{k} = {v}" for k, v in (td.get("values") or {}).items())
        parts.append(f"Test data row {td.get('row')} of {td.get('of')}" + (f": {vals}" if vals else ""))
    if td.get("made_up"):
        parts.append("Made-up values: " + ", ".join(f"{k} = {v}" for k, v in td["made_up"].items()))
    return "".join(f'<div class="muted">{esc(p)}</div>' for p in parts)


def details_html(d: dict) -> str:
    """Accessibility problems, speed measurements or load test numbers of a step."""
    if not d:
        return ""
    kind = d.get("kind")
    if kind == "accessibility":
        rows = []
        for i in d.get("issues", []):
            where = "".join(f"<div><code>{esc(n.get('target'))}</code> {esc(n.get('fix', ''))[:300]}</div>"
                            for n in i.get("nodes", [])[:3])
            link = f' <a href="{esc(i["url"])}" target="_blank" rel="noreferrer">how to fix</a>' if i.get("url") else ""
            rows.append(f"<tr><td>{esc(i.get('impact'))}</td><td>{esc(i.get('help'))}{link}<div class=muted>"
                        f"{esc(i.get('rule'))} &middot; {esc(i.get('standard', ''))} &middot; {i.get('count')} "
                        f"place(s)</div></td><td>{where}</td></tr>")
        notes = "".join(f"<div class=muted>{esc(x)}</div>" for x in d.get("notes", []))
        head = (f"<div class=muted>{esc(d.get('engine'))}"
                + (f" &middot; {d.get('rules_passed')} rules passed" if d.get("rules_passed") is not None else "")
                + (f" &middot; {d.get('needs_review')} need a person to check" if d.get("needs_review") else "")
                + "</div>")
        if not rows:
            return f'<div class="details">{head}<div>No accessibility problems found.</div>{notes}</div>'
        return (f'<div class="details">{head}<table class="issues"><tr><th>Impact</th><th>Problem</th>'
                f'<th>Where</th></tr>{"".join(rows)}</table>{notes}</div>')
    if kind == "speed":
        from .quality import SPEED_METRICS
        cells = "".join(f"<tr><td>{esc(label)}</td><td>{'not measured' if d.get(k) is None else esc(d.get(k))}"
                        f"{'' if k == 'cls' or d.get(k) is None else ' ms'}</td><td>"
                        f"{('limit ' + format(d['limits'][k], 'g')) if k in d.get('limits', {}) else ''}</td></tr>"
                        for k, label in SPEED_METRICS.items())
        return (f'<div class="details"><table class="issues">{cells}</table><div class=muted>{d.get("requests")} '
                f'requests, {d.get("kilobytes")} KB, {esc(d.get("url", ""))}</div></div>')
    if kind == "load":
        st = ", ".join(f"{esc(k)}: {v}" for k, v in (d.get("statuses") or {}).items())
        return (f'<div class="details"><div>{d.get("requests")} requests to {esc(d.get("method"))} '
                f'{esc(d.get("url"))}, {d.get("at_once")} at a time, in {d.get("seconds")}s '
                f'({d.get("per_second")} per second)</div><div>Average {d.get("avg")} ms &middot; median '
                f'{d.get("p50")} ms &middot; 95% within {d.get("p95")} ms &middot; slowest {d.get("max")} ms</div>'
                f'<div>Answers: {st} &middot; failed: {d.get("errors")}</div></div>')
    return ""


def write_report(result: RunResult) -> Path:
    folder = Path(result.folder)
    c = result.counts()
    device = ", ".join(f"{k}: {v}" for k, v in result.device.items()) or "unknown (the device did not start)"
    steps = []
    for s in result.steps:
        check = ""
        if s.expected or s.actual:
            check = (f'<div class="kv"><span>Expected</span>{esc(s.expected)}</div>'
                     f'<div class="kv"><span>Actual</span>{esc(s.actual)}</div>')
        shot = (f'<a href="{esc(s.screenshot)}" target="_blank"><img src="{esc(s.screenshot)}" loading="lazy" '
                f'alt="Screen after step {s.number}"></a>' if s.screenshot else '<div class="noshot">no screenshot</div>')
        if s.response:
            try:
                head = "\n".join((folder / s.response).read_text(encoding="utf-8").splitlines()[:30])
            except OSError:
                head = ""
            shot = (f'<pre class="http">{esc(head)}</pre><a href="{esc(s.response)}" target="_blank">'
                    f'request and answer</a>')
        elif result.device.get("platform") == "API":
            shot = ""
        src = (f' &middot; <a href="{esc(s.page_source)}">screen source (XML)</a>'
               if s.page_source and s.page_source.endswith(".xml") else "")
        steps.append(
            f'<li class="step {s.status.lower()}"><div class="num">{s.number}</div><div class="body">'
            f'<div class="head">{badge(s.status)}<b>{esc(s.summary)}</b></div>'
            f'<div class="meta">{esc(s.action)} {esc(s.target)}{(" = " + esc(s.value)) if s.value else ""}'
            f'{f" &middot; {s.seconds:.1f}s" if s.seconds else ""}{src}</div>'
            f'{check}{f"<div class=msg>{esc(s.message)}</div>" if s.message else ""}'
            + "".join(f"<div class=msg>⚠ {esc(e)}</div>" for e in (s.page_errors or []))
            + details_html(getattr(s, "details", {}) or {}) + '</div>'
            f'<div class="shot">{shot if s.status != SKIPPED else ""}</div></li>')
    diag = ""
    d = result.diagnosis or {}
    if result.status == FAILED or (d and result.status == ERROR):
        from .bugreport import bug_report
        (folder / "bug-report.md").write_text(bug_report(result), encoding="utf-8")
    if d:
        tips = "".join(f"<li>{esc(s.get('text', ''))}</li>" for s in d.get("suggestions", []))
        diag = (f'<div class="card diag"><div class="muted">What went wrong</div>'
                f'<h2 style="font-size:16px;margin:4px 0">{esc(d.get("title", ""))}</h2>'
                f'<div><span class="tag">{esc(d.get("label", ""))}</span> <span class="muted">{esc(d.get("sure", ""))}'
                f'</span></div><p>{esc(d.get("explanation", ""))}</p>'
                + (f"<b>What to do</b><ul>{tips}</ul>" if tips else "")
                + ('<p class="muted">Bug report text: <a href="bug-report.md">bug-report.md</a></p>'
                   if (folder / "bug-report.md").exists() else "") + "</div>")
    start = folder / "screens" / "00-start.png"
    start_html = (f'<figure class="start"><img src="screens/00-start.png" alt="Screen when the app opened">'
                  f'<figcaption>App opened</figcaption></figure>' if start.exists() else "")
    page = f"""<!DOCTYPE html>
<html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">
<title>{esc(result.name)} - Test Buddy report</title>
<style>
:root{{color-scheme:light;--bg:#f6f6f6;--card:#ffffff;--text:#191919;--muted:#666666;--line:#e7e7e7}}
@media (prefers-color-scheme:dark){{:root{{color-scheme:dark;--bg:#191919;--card:#222222;--text:#efefef;
--muted:#9c9c9c;--line:#303030}}}}
body{{margin:0;background:var(--bg);color:var(--text);font:14px/1.5 system-ui,Segoe UI,sans-serif}}
main{{max-width:980px;margin:0 auto;padding:24px}}
.card{{background:var(--card);border:1px solid var(--line);border-radius:10px;padding:16px 18px;margin-bottom:16px}}
h1{{font-size:20px;margin:6px 0}}.muted{{color:var(--muted)}}
pre.http{{font:11px/1.4 ui-monospace,Consolas,monospace;white-space:pre-wrap;word-break:break-all;max-height:260px;
overflow:auto;background:var(--bg);border:1px solid var(--line);border-radius:6px;padding:8px;margin:0 0 4px}}
.badge{{display:inline-block;border-radius:6px;padding:1px 8px;font-size:12px;font-weight:600;margin-right:8px;
white-space:nowrap}}
.big .badge{{font-size:15px;padding:3px 12px}}
.counts span{{margin-right:16px}}
ol{{list-style:none;padding:0;margin:0}}
.step{{display:grid;grid-template-columns:32px 1fr 140px;gap:12px;padding:12px 0;border-top:1px solid var(--line)}}
.step:first-child{{border-top:0}}.step.skipped{{opacity:.55}}
.num{{font-weight:700;color:var(--muted);text-align:right}}
.meta{{color:var(--muted);font-size:12px;font-family:ui-monospace,Consolas,monospace;word-break:break-all}}
.kv{{font-size:13px}}.kv span{{display:inline-block;width:70px;color:var(--muted)}}
.msg{{margin-top:4px;font-size:13px}}
.details{{margin-top:6px;font-size:13px}} .details .muted,.muted{{color:#777;font-size:12px}}
table.issues{{border-collapse:collapse;margin-top:4px;width:100%}} table.issues td,table.issues th{{border:1px solid #ddd;padding:4px 6px;text-align:left;vertical-align:top}}
.failed .msg{{color:#dc3c3d;font-weight:600}}
.shot img,.start img{{width:140px;border:1px solid var(--line);border-radius:6px;display:block}}
.noshot{{font-size:12px;color:var(--muted)}}
.start{{margin:0}}.start figcaption{{font-size:12px;color:var(--muted)}}
.top{{display:flex;gap:20px;justify-content:space-between}}
.diag{{border-left:4px solid #dc3c3d}}.tag{{display:inline-block;border:1px solid var(--line);border-radius:6px;
padding:0 8px;font-size:12px;font-weight:600}}
</style></head><body><main>
<div class="card top"><div>
<div class="muted">Test Buddy report</div>
<h1>{esc(result.name)}</h1>
{f'<div class="muted">Request: {esc(result.instruction)}</div>' if result.instruction else ''}
{data_html(result.test_data)}
<p class="big">{badge(result.status)} {esc(result.message)}</p>
<div class="counts muted"><span>{c[PASSED]} passed</span><span>{c[FAILED]} failed</span><span>{c[BLOCKED]} blocked</span>
<span>{c[SKIPPED]} not run</span><span>{result.seconds:.0f}s</span></div>
<div class="muted">Device: {esc(device)}</div>
<div class="muted">Started {esc(result.started)} &middot; finished {esc(result.finished)}</div>
</div>{start_html}</div>
{diag}
<div class="card"><h2 style="font-size:16px;margin:0 0 6px">Steps</h2><ol>{''.join(steps)}</ol></div>
<p class="muted">Results: <a href="results.json">results.json</a>. Screenshots are taken after each step.
Values typed from environment variables are never shown.</p>
</main></body></html>
"""
    out = folder / "report.html"
    out.write_text(page, encoding="utf-8")
    return out
