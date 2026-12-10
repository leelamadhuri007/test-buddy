"""QA dashboard: one offline HTML page from everything in qa-work/ (standard library only).

    python qa-tools/dashboard.py qa-work [--out qa-work/dashboard.html]

Reads: qa-work/runs.jsonl (written by results.py --history), every story folder (test-cases.csv, test-cases.md,
bugs/BUG-*.md, test-report.md), qa-work/regression/*/ and qa-work/flaky-tests.md.
Shows: headline numbers, results per run (chart + table), per story the acceptance-criteria coverage and latest
results, open bugs, flaky scenarios, regression runs. Open the HTML file in a browser; it needs no internet.
"""
import argparse
import csv
import datetime
import glob
import html
import json
import os
import re
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import trends  # noqa: E402

STATUS = {"PASSED": ("Passed", "#0aac23", "✓"), "FLAKY": ("Flaky", "#fbb315", "↻"),
          "FAILED": ("Failed", "#dc3c3d", "✕"), "SKIPPED": ("Skipped", "#9c9c9c", "–"),
          "UNDEFINED": ("Undefined", "#9c9c9c", "?")}
UNRELIABLE = " ⚠ unreliable"
ORDER = ["PASSED", "FLAKY", "FAILED", "SKIPPED", "UNDEFINED"]


def esc(s):
    return html.escape(str(s if s is not None else ""))


def read(path):
    with open(path, encoding="utf-8-sig", errors="replace") as f:
        return f.read()


def load_history(root):
    path = os.path.join(root, "runs.jsonl")
    rows = []
    if os.path.exists(path):
        for line in read(path).splitlines():
            if line.strip():
                try:
                    rows.append(json.loads(line))
                except json.JSONDecodeError:
                    pass
    return rows


def runs_of(history):
    runs = {}
    for r in history:
        key = (r.get("date", ""), r.get("run", ""), r.get("title", ""), r.get("device", ""))
        runs.setdefault(key, []).append(r)
    return [(k, v) for k, v in sorted(runs.items())]


def latest_by_tc(history):
    out = {}
    for r in history:
        if r.get("tc"):
            out[r["tc"]] = r
    return out


def stories(root):
    out = []
    for d in sorted(glob.glob(os.path.join(root, "*", ""))):
        name = os.path.basename(os.path.normpath(d))
        if name in ("regression", "runs") or not (os.path.exists(os.path.join(d, "test-cases.csv")) or
                                                    os.path.exists(os.path.join(d, "test-cases.md"))):
            continue
        tcs = []
        if os.path.exists(os.path.join(d, "test-cases.csv")):
            with open(os.path.join(d, "test-cases.csv"), encoding="utf-8-sig", newline="") as f:
                for row in csv.DictReader(f):
                    low = {k.strip().lower(): (v or "").strip() for k, v in row.items() if k}
                    tcs.append({"tc": low.get("tc id", ""), "title": low.get("title", ""),
                                "acs": re.findall(r"AC\d+", low.get("ac ref", "")),
                                "priority": low.get("priority", ""), "automate": low.get("automate", "")})
        manual = {}
        if os.path.exists(os.path.join(d, "test-cases.md")):
            text = read(os.path.join(d, "test-cases.md"))
            for m in re.finditer(r"^###\s+(\S+).*?^\|\s*Status\s*\|\s*([^|]+)\|", text, re.MULTILINE | re.DOTALL):
                manual[m.group(1)] = m.group(2).strip()
        bugs = []
        for b in sorted(glob.glob(os.path.join(d, "bugs", "BUG-*.md"))):
            t = read(b)
            title = re.search(r"^#\s+(.+)$", t, re.MULTILINE)
            sev = re.search(r"\|\s*Severity[^|]*\|\s*\**([A-Za-z]+)", t)
            key = re.search(r"Jira key:\s*([A-Z][A-Z0-9]+-\d+)", t)
            closed = re.search(r"Status:\s*(closed|fixed|resolved|done)", t, re.IGNORECASE)
            bugs.append({"file": os.path.relpath(b, root), "title": title.group(1) if title else os.path.basename(b),
                         "severity": sev.group(1) if sev else "", "jira": key.group(1) if key else "",
                         "open": not closed})
        rec = ""
        if os.path.exists(os.path.join(d, "test-report.md")):
            m = re.search(r"Recommendation[^\n]*\n+\**\s*(Not ready|Ready with known issues|Ready)", read(
                os.path.join(d, "test-report.md")), re.IGNORECASE)
            rec = m.group(1) if m else "see report"
        out.append({"name": name, "tcs": tcs, "manual": manual, "bugs": bugs, "recommendation": rec})
    return out


def flaky_rows(root):
    path = os.path.join(root, "flaky-tests.md")
    rows = []
    if os.path.exists(path):
        for line in read(path).splitlines():
            cells = [c.strip() for c in line.strip().strip("|").split("|")]
            if len(cells) >= 4 and cells[1].isdigit():
                rows.append({"scenario": cells[0], "times": int(cells[1]), "last": cells[2], "run": cells[3].strip("`")})
    return rows


def regressions(root):
    out = []
    for d in sorted(glob.glob(os.path.join(root, "regression", "*", "")), reverse=True):
        f = os.path.join(d, "regression-results.md")
        if os.path.exists(f):
            t = read(f)
            tot = re.search(r"Totals:\s*([^\n]+)", t)
            new = re.search(r"New failures:\s*([^\n]+)", t)
            out.append({"name": os.path.basename(os.path.normpath(d)), "totals": tot.group(1) if tot else "",
                        "new": new.group(1) if new else ""})
    return out


def badge(result):
    label, color, icon = STATUS.get(result, (result or "Not run", "#9c9c9c", "–"))
    return f'<span class="badge"><i style="background:{color}"></i>{icon} {esc(label)}</span>'


def run_chart(runs):
    if not runs:
        return '<p class="muted">No runs recorded yet. Runs appear here when results.py is used with --history.</p>'
    bars = []
    for (date, run, title, device), rows in runs[-12:]:
        title = f"{title} ({device})" if device else title
        counts = {k: sum(1 for r in rows if r.get("result") == k) for k in ORDER}
        total = sum(counts.values()) or 1
        segs = []
        for k in ORDER:
            if not counts[k]:
                continue
            label, color, icon = STATUS[k]
            pct = 100 * counts[k] / total
            ink = "#0b0b0b" if k == "FLAKY" else "#ffffff"
            txt = f"{icon} {counts[k]}" if pct >= 9 else ""
            segs.append(f'<div class="seg" style="width:{pct:.2f}%;background:{color};color:{ink}" '
                        f'data-tip="{esc(title)} ({esc(run)}), {esc(date)}: {counts[k]} {label.lower()} of {total}">'
                        f'{txt}</div>')
        bars.append(f'<div class="row"><div class="lab" title="{esc(run)}">{esc(title)}<br><span>{esc(date)}</span></div>'
                    f'<div class="bar">{"".join(segs)}</div><div class="tot">{total}</div></div>')
    legend = "".join(f'<span class="badge"><i style="background:{STATUS[k][1]}"></i>{STATUS[k][2]} {STATUS[k][0]}</span>'
                     for k in ORDER[:3])
    return f'<div class="legend">{legend}</div><div class="chart">{"".join(bars)}</div>'


def build(root):
    history = load_history(root)
    runs = runs_of(history)
    latest = latest_by_tc(history)
    st = stories(root)
    flaky = flaky_rows(root)
    regs = regressions(root)
    n_tc = sum(len(s["tcs"]) for s in st)
    last_results = [r["result"] for r in latest.values()]
    passed = sum(1 for r in last_results if r == "PASSED")
    rate = f"{100 * passed / len(last_results):.0f}%" if last_results else "-"
    open_bugs = sum(1 for s in st for b in s["bugs"] if b["open"])
    unreliable = sum(1 for f in flaky if f["times"] >= 3)

    tiles = [("Stories", len(st), ""), ("Test cases", n_tc, ""),
             ("Latest pass rate", rate, f"{passed} of {len(last_results)} automated scenarios, latest result each"),
             ("Open bugs", open_bugs, ""), ("Flaky scenarios", len(flaky), f"{unreliable} flaky 3+ times" if flaky else "")]
    tiles_html = "".join(f'<div class="tile"><div class="k">{esc(k)}</div><div class="v">{esc(v)}</div>'
                         f'<div class="s">{esc(s)}</div></div>' for k, v, s in tiles)

    run_rows = "".join(
        f"<tr><td>{esc(d)}</td><td>{esc(t)}{' (' + esc(dev) + ')' if dev else ''}</td><td>{esc(r)}</td>" +
        "".join(f"<td class=num>{sum(1 for x in rows if x.get('result') == k)}</td>" for k in ORDER[:3]) +
        f"<td class=num>{len(rows)}</td></tr>" for (d, r, t, dev), rows in reversed(runs))

    dev_table, _ = trends.device_matrix(history)
    device_html = f'<h2>Devices</h2><div class="card">{dev_table}</div>' if dev_table else ""
    run_rows = run_rows or '<tr><td colspan=7 class="muted">No runs recorded</td></tr>'
    story_html = []
    for s in st:
        acs = {}
        for t in s["tcs"]:
            for ac in t["acs"] or ["(none)"]:
                acs.setdefault(ac, []).append(t)
        ac_rows = []
        for ac, tcs in sorted(acs.items()):
            cells = []
            state = "Not tested"
            for t in tcs:
                auto = latest.get(t["tc"], {}).get("result", "")
                man = s["manual"].get(t["tc"], "")
                cells.append(f"<div>{esc(t['tc'])}: manual <b>{esc(man or 'Not run')}</b>, automated "
                             f"{badge(auto) if auto else '<b>not run</b>'}</div>")
                if auto == "FAILED" or man.lower().startswith("fail"):
                    state = "Failing"
                elif state != "Failing" and (auto == "PASSED" or man.lower().startswith("pass")):
                    state = "Passing"
            color = {"Passing": STATUS["PASSED"][1], "Failing": STATUS["FAILED"][1]}.get(state, "#9c9c9c")
            icon = {"Passing": "✓", "Failing": "✕"}.get(state, "–")
            word = {"Passing": "Covered, passing", "Failing": "Failing"}.get(state, "Not tested")
            mark = f'<span class="badge"><i style="background:{color}"></i>{icon} {word}</span>'
            ac_rows.append(f"<tr><td>{esc(ac)}</td><td>{mark}</td><td>{''.join(cells)}</td></tr>")
        bug_rows = "".join(f"<tr><td>{esc(b['jira'] or 'not filed')}</td><td>{esc(b['title'])}</td>"
                           f"<td>{esc(b['severity'])}</td><td>{'Open' if b['open'] else 'Closed'}</td></tr>"
                           for b in s["bugs"]) or '<tr><td colspan=4 class="muted">No bugs</td></tr>'
        story_html.append(
            f'<section class="card"><h3>{esc(s["name"])} <span class="muted">- {len(s["tcs"])} test cases'
            f'{" - recommendation: " + esc(s["recommendation"]) if s["recommendation"] else ""}</span></h3>'
            f'<table><thead><tr><th>Acceptance criterion</th><th>Status</th><th>Test cases (latest results)</th></tr>'
            f'</thead><tbody>{"".join(ac_rows)}</tbody></table>'
            f'<h4>Bugs</h4><table><thead><tr><th>Jira</th><th>Summary</th><th>Severity</th><th>Status</th></tr></thead>'
            f'<tbody>{bug_rows}</tbody></table></section>')

    flaky_html = "".join(f"<tr><td>{esc(f['scenario'])}</td><td class=num>{f['times']}"
                         f"{UNRELIABLE if f['times'] >= 3 else ''}</td><td>{esc(f['last'])}</td>"
                         f"<td>{esc(f['run'])}</td></tr>" for f in sorted(flaky, key=lambda x: -x["times"])) \
        or '<tr><td colspan=4 class="muted">No flaky scenarios</td></tr>'
    reg_html = "".join(f"<tr><td>{esc(r['name'])}</td><td>{esc(r['totals'])}</td><td>{esc(r['new'])}</td></tr>"
                       for r in regs) or '<tr><td colspan=3 class="muted">No regression runs</td></tr>'

    return f"""<!DOCTYPE html>
<html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">
<title>QA dashboard</title>
<style>
.viz-root{{color-scheme:light;--surface-1:#ffffff;--surface-2:#f6f6f6;--text-primary:#191919;--text-secondary:#666666;
--grid:#e7e7e7;--baseline:#c2c2c2;--series-1:#257de0;--ring:rgba(11,11,11,0.10)}}
@media (prefers-color-scheme:dark){{.viz-root{{color-scheme:dark;--surface-1:#191919;--surface-2:#222222;
--text-primary:#efefef;--text-secondary:#9c9c9c;--grid:#303030;--baseline:#474747;--series-1:#338ced;
--ring:rgba(255,255,255,0.10)}}}}
*{{box-sizing:border-box}}body{{margin:0}}
.viz-root{{background:var(--surface-2);color:var(--text-primary);font:14px/1.45 system-ui,Segoe UI,sans-serif;
min-height:100vh;padding:24px}}
h1{{font-size:22px;margin:0 0 4px}}h2{{font-size:16px;margin:28px 0 10px}}h3{{font-size:15px;margin:0 0 10px}}
h4{{font-size:13px;margin:14px 0 6px;color:var(--text-secondary)}}
.muted,.s{{color:var(--text-secondary);font-weight:400}}
.tiles{{display:grid;grid-template-columns:repeat(auto-fit,minmax(170px,1fr));gap:12px;margin-top:16px}}
.tile,.card{{background:var(--surface-1);border:1px solid var(--ring);border-radius:10px;padding:14px 16px}}
.tile .k{{color:var(--text-secondary);font-size:12px}}.tile .v{{font-size:28px;font-weight:600;margin:2px 0}}
.tile .s{{font-size:12px}}
.card{{margin-bottom:14px}}
table{{border-collapse:collapse;width:100%}}th,td{{text-align:left;padding:6px 8px;border-bottom:1px solid var(--grid);
vertical-align:top}}th{{font-size:12px;color:var(--text-secondary);font-weight:600}}td.num{{text-align:right;
font-variant-numeric:tabular-nums}}
.badge{{display:inline-flex;align-items:center;gap:5px;white-space:nowrap;margin-right:10px}}
.badge i{{width:10px;height:10px;border-radius:3px;display:inline-block}}
.legend{{margin-bottom:10px}}
.chart .row{{display:grid;grid-template-columns:200px 1fr 40px;gap:10px;align-items:center;margin:6px 0}}
.chart .lab{{font-size:12px;overflow:hidden;text-overflow:ellipsis}}.chart .lab span{{color:var(--text-secondary)}}
.chart .bar{{display:flex;gap:2px;height:24px}}
.chart .seg{{height:100%;border-radius:4px;font-size:12px;font-weight:600;display:flex;align-items:center;
justify-content:center;min-width:3px;cursor:default}}
.chart .tot{{font-size:12px;color:var(--text-secondary);text-align:right}}
#tip{{position:fixed;pointer-events:none;background:var(--surface-1);color:var(--text-primary);border:1px solid var(--ring);
border-radius:6px;padding:6px 9px;font-size:12px;box-shadow:0 2px 8px rgba(0,0,0,.15);display:none;z-index:9}}
{trends.CSS}</style></head>
<body><div class="viz-root">
<h1>QA dashboard</h1>
<div class="muted">Generated {datetime.datetime.now():%Y-%m-%d %H:%M} from <code>{esc(os.path.abspath(root))}</code>
 by dashboard.py. Numbers come from the qa-work files and results.py run history.</div>
<div class="tiles">{tiles_html}</div>

<h2>Results per run</h2>
<div class="card">{run_chart(runs)}
<h4>Table view</h4><table><thead><tr><th>Date</th><th>Run</th><th>Story / regression</th><th class=num>Passed</th>
<th class=num>Flaky</th><th class=num>Failed</th><th class=num>Total</th></tr></thead><tbody>{run_rows}</tbody></table></div>

<h2>Trends</h2>
<div class="grid2">
<div class="card"><h3>Pass rate per run</h3>{trends.pass_rate_chart(runs)}</div>
<div class="card"><h3>Failures by cause</h3>{trends.causes(root)}</div>
</div>
<div class="card"><h3>Scenarios that fail most</h3>{trends.most_failing(history)}</div>
<div class="card"><h3>Slowest scenarios</h3>{trends.slowest(history)}</div>
{device_html}
<h2>Stories</h2>{''.join(story_html) or '<p class="muted">No stories in qa-work.</p>'}

<h2>Flaky scenarios</h2><div class="card"><table><thead><tr><th>Scenario</th><th class=num>Times flaky</th>
<th>Last seen</th><th>Run</th></tr></thead><tbody>{flaky_html}</tbody></table></div>

<h2>Regression runs</h2><div class="card"><table><thead><tr><th>Run</th><th>Totals</th><th>New failures</th></tr>
</thead><tbody>{reg_html}</tbody></table></div>
</div>
<div id="tip" role="tooltip"></div>
<script>
const tip=document.getElementById('tip');
document.querySelectorAll('[data-tip]').forEach(el=>{{
  el.addEventListener('mousemove',e=>{{tip.textContent=el.dataset.tip;tip.style.display='block';
    tip.style.left=Math.min(e.clientX+12,innerWidth-tip.offsetWidth-8)+'px';tip.style.top=(e.clientY+14)+'px';}});
  el.addEventListener('mouseleave',()=>tip.style.display='none');
}});
</script></body></html>
"""


def main():
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("root", nargs="?", default="qa-work")
    p.add_argument("--out")
    p.add_argument("--devices-md", help="also write the scenario x device table (markdown) to this file")
    p.add_argument("--run", help="with --devices-md: only this run name (e.g. HKSEG-101)")
    a = p.parse_args()
    if a.devices_md:
        _, md = trends.device_matrix(load_history(a.root), a.run)
        with open(a.devices_md, "w", encoding="utf-8", newline="\n") as f:
            f.write("# Results per device\n\n" + (md or "Fewer than 2 devices in the run history.\n"))
        print(f"Device table written: {os.path.abspath(a.devices_md)}")
    out = a.out or os.path.join(a.root, "dashboard.html")
    with open(out, "w", encoding="utf-8", newline="\n") as f:
        f.write(build(a.root))
    print(f"Dashboard written: {os.path.abspath(out)}")


if __name__ == "__main__":
    main()
