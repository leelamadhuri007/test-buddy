"""Trend and device sections for dashboard.py (standard library only). Input: the runs.jsonl history rows."""
import glob
import html
import os
import re

GOOD, WARN, BAD, NEUTRAL = "#0aac23", "#fbb315", "#dc3c3d", "#9c9c9c"
ICON = {"PASSED": ("✓", GOOD, "Passed"), "FLAKY": ("↻", WARN, "Flaky"), "FAILED": ("✕", BAD, "Failed"),
        "SKIPPED": ("–", NEUTRAL, "Skipped"), "UNDEFINED": ("?", NEUTRAL, "Undefined")}


def esc(s):
    return html.escape(str(s if s is not None else ""))


def badge(result):
    icon, color, label = ICON.get(result, ("–", NEUTRAL, result or "Not run"))
    return f'<span class="badge"><i style="background:{color}"></i>{icon} {esc(label)}</span>'


def scen(r):
    return r.get("tc") or r.get("scenario", "")


# ------------------------------------------------------------------ pass rate over time

def pass_rate_chart(runs):
    """runs: [((date, run, title, device), rows)] oldest first. One line, one point per run."""
    pts = []
    for (date, run, title, device), rows in runs[-20:]:
        counted = [r for r in rows if r.get("result") in ("PASSED", "FLAKY", "FAILED")]
        if counted:
            ok = sum(1 for r in counted if r["result"] == "PASSED")
            pts.append((100 * ok / len(counted), f"{title}{' on ' + device if device else ''}, {date}: "
                        f"{ok} of {len(counted)} passed ({100 * ok / len(counted):.0f}%); flaky and failed count as "
                        "not passed", date))
    if len(pts) < 2:
        return '<p class="muted">The pass-rate trend appears after two or more recorded runs.</p>'
    W, H, L, R, T, B = 640, 200, 40, 16, 12, 28
    xs = [L + i * (W - L - R) / (len(pts) - 1) for i in range(len(pts))]
    ys = [T + (100 - v) * (H - T - B) / 100 for v, _, _ in pts]
    grid = "".join(f'<line x1="{L}" x2="{W - R}" y1="{T + (100 - g) * (H - T - B) / 100:.1f}" '
                   f'y2="{T + (100 - g) * (H - T - B) / 100:.1f}" class="grid"/>'
                   f'<text x="{L - 6}" y="{T + (100 - g) * (H - T - B) / 100 + 4:.1f}" class="ax" '
                   f'text-anchor="end">{g}%</text>' for g in (0, 50, 100))
    line = " ".join(f"{x:.1f},{y:.1f}" for x, y in zip(xs, ys))
    dots = "".join(f'<circle cx="{x:.1f}" cy="{y:.1f}" r="4.5" class="dot"/>'
                   f'<rect x="{x - 14:.1f}" y="{T}" width="28" height="{H - T - B}" fill="transparent" '
                   f'data-tip="{esc(tip)}"/>' for x, y, (_, tip, _) in zip(xs, ys, pts))
    labels = f'<text x="{xs[0]:.1f}" y="{H - 8}" class="ax">{esc(pts[0][2][:10])}</text>' \
             f'<text x="{xs[-1]:.1f}" y="{H - 8}" class="ax" text-anchor="end">{esc(pts[-1][2][:10])}</text>'
    last = f'<text x="{xs[-1] - 8:.1f}" y="{ys[-1] - 10:.1f}" class="val" text-anchor="end">{pts[-1][0]:.0f}%</text>'
    rows = "".join(f"<tr><td>{esc(t)}</td><td class=num>{v:.0f}%</td></tr>" for v, t, _ in reversed(pts))
    return (f'<svg viewBox="0 0 {W} {H}" class="trend" role="img" aria-label="Pass rate per run">{grid}'
            f'<line x1="{L}" x2="{W - R}" y1="{H - B}" y2="{H - B}" class="base"/>'
            f'<polyline points="{line}" class="ln"/>{dots}{labels}{last}</svg>'
            f'<details><summary>Table view</summary><table><thead><tr><th>Run</th><th class=num>Pass rate</th></tr>'
            f'</thead><tbody>{rows}</tbody></table></details>')


# ------------------------------------------------------------------ most failing / slowest

def most_failing(history, top=10):
    stats = {}
    for r in history:
        s = stats.setdefault(scen(r), {"key": scen(r), "name": r.get("scenario", ""), "runs": 0, "FAILED": 0,
                                       "FLAKY": 0, "step": {}})
        s["runs"] += 1
        if r.get("result") in ("FAILED", "FLAKY"):
            s[r["result"]] += 1
            if r.get("step"):
                s["step"][r["step"]] = s["step"].get(r["step"], 0) + 1
    worst = sorted((v for v in stats.values() if v["FAILED"] or v["FLAKY"]),
                   key=lambda v: (-(v["FAILED"] + v["FLAKY"]) / v["runs"], -v["FAILED"]))[:top]
    if not worst:
        return '<p class="muted">No failures recorded.</p>'
    rows = []
    for v in worst:
        k = v["key"]
        bad = v["FAILED"] + v["FLAKY"]
        step = max(v["step"], key=v["step"].get) if v["step"] else ""
        bar = (f'<div class="mini"><div style="width:{100 * v["FAILED"] / v["runs"]:.0f}%;background:{BAD}" '
               f'data-tip="{v["FAILED"]} failed of {v["runs"]} runs"></div><div style="width:'
               f'{100 * v["FLAKY"] / v["runs"]:.0f}%;background:{WARN}" data-tip="{v["FLAKY"]} flaky of {v["runs"]} runs">'
               f'</div></div>')
        rows.append(f"<tr><td>{esc(k)}<div class=muted>{esc(v['name'])}</div></td><td class=num>{bad} of {v['runs']}"
                    f"</td><td>{bar}<span class=muted>✕ {v['FAILED']} failed, ↻ {v['FLAKY']} flaky</span></td>"
                    f"<td>{esc(step)}</td></tr>")
    return ('<table><thead><tr><th>Scenario</th><th class=num>Not passed</th><th>Failed / flaky</th>'
            f'<th>Most common failing step</th></tr></thead><tbody>{"".join(rows)}</tbody></table>')


def slowest(history, top=10):
    d = {}
    for r in history:
        if isinstance(r.get("duration"), (int, float)) and r.get("result") in ("PASSED", "FLAKY", "FAILED"):
            d.setdefault(scen(r), [r.get("scenario", ""), []])[1].append(r["duration"])
    if not d:
        return '<p class="muted">No durations yet (recorded by results.py from now on).</p>'
    items = sorted(((k, n, sum(v) / len(v), max(v), len(v)) for k, (n, v) in d.items()), key=lambda x: -x[2])[:top]
    longest = max(i[2] for i in items) or 1
    rows = "".join(f'<tr><td>{esc(k)}<div class=muted>{esc(n)}</div></td><td class=num>{avg:.1f}s</td>'
                   f'<td class=num>{mx:.1f}s</td><td class=num>{cnt}</td><td><div class="mini"><div style="width:'
                   f'{100 * avg / longest:.0f}%;background:var(--series-1)" data-tip="{esc(k)}: average {avg:.1f}s over '
                   f'{cnt} run(s)"></div></div></td></tr>' for k, n, avg, mx, cnt in items)
    return ('<table><thead><tr><th>Scenario</th><th class=num>Average</th><th class=num>Slowest</th>'
            f'<th class=num>Runs</th><th></th></tr></thead><tbody>{rows}</tbody></table>')


# ------------------------------------------------------------------ failures by cause

CAUSES = [("Script defect", r"script"), ("App defect", r"app"), ("Environment / data", r"environment|data|env\b"),
          ("Flaky", r"flaky"), ("Unclear", r"unclear")]


def causes(root):
    counts = {c: 0 for c, _ in CAUSES}
    files = glob.glob(os.path.join(root, "*", "failure-analysis.md")) + \
        glob.glob(os.path.join(root, "regression", "*", "failure-analysis.md"))
    for f in files:
        with open(f, encoding="utf-8", errors="replace") as fh:
            header = None
            for line in fh:
                cells = [c.strip() for c in line.strip().strip("|").split("|")]
                if not line.startswith("|"):
                    header = None
                    continue
                low = [c.lower() for c in cells]
                if "class" in low:
                    header = low.index("class")
                    continue
                if header is None or set(line.strip()) <= set("|-: ") or header >= len(cells):
                    continue
                text = re.sub(r"[*`]", "", cells[header]).lower()
                for c, pat in CAUSES:
                    if re.search(pat, text):
                        counts[c] += 1
                        break
    total = sum(counts.values())
    if not total:
        return '<p class="muted">No classified failures yet (from failure-analysis.md files).</p>'
    rows = "".join(f'<div class="crow"><div class="clab">{esc(c)}</div><div class="cbar"><div style="width:'
                   f'{100 * n / total:.0f}%" data-tip="{esc(c)}: {n} of {total} classified failures"></div></div>'
                   f'<div class="cval">{n}</div></div>' for c, n in counts.items())
    return f'<div class="causes">{rows}</div><p class="muted">From {len(files)} failure-analysis.md file(s).</p>'


# ------------------------------------------------------------------ devices

def device_matrix(history, run=None):
    """Latest result per scenario and device. -> (html, markdown) ; ('', '') when fewer than 2 devices."""
    rows = [r for r in history if r.get("device") and (run is None or r.get("run") == run)]
    devices = sorted({r["device"] for r in rows})
    if len(devices) < 2:
        return "", ""
    latest, names = {}, {}
    for r in rows:
        latest[(scen(r), r["device"])] = r
        names[scen(r)] = r.get("scenario", "")
    scenarios = sorted(names)
    head = "".join(f"<th>{esc(d)}</th>" for d in devices)
    body, md = [], ["| Scenario | " + " | ".join(devices) + " | Note |", "|---|" + "---|" * (len(devices) + 1)]
    for s in scenarios:
        res = [latest.get((s, d), {}).get("result", "") for d in devices]
        note = ""
        if any(x in ("FAILED", "FLAKY") for x in res) and any(x == "PASSED" for x in res):
            note = "fails only on: " + ", ".join(d for d, x in zip(devices, res) if x in ("FAILED", "FLAKY"))
        body.append(f"<tr><td>{esc(s)}<div class=muted>{esc(names[s])}</div></td>" +
                    "".join(f"<td>{badge(x)}</td>" for x in res) + f"<td>{esc(note)}</td></tr>")
        md.append(f"| {s} {names[s]} | " + " | ".join(x or "not run" for x in res) + f" | {note} |")
    html_out = (f'<table><thead><tr><th>Scenario</th>{head}<th>Note</th></tr></thead><tbody>{"".join(body)}</tbody>'
                '</table><p class="muted">Latest result per scenario on each device. "Fails only on" points to a '
                'device-specific problem (screen size, OS version, device settings).</p>')
    return html_out, "\n".join(md) + "\n"


CSS = """
.trend{width:100%;max-width:720px;height:auto}.trend .grid{stroke:var(--grid);stroke-width:1}
.trend .base{stroke:var(--baseline);stroke-width:1}.trend .ax{fill:var(--text-secondary);font-size:11px}
.trend .ln{fill:none;stroke:var(--series-1);stroke-width:2}.trend .dot{fill:var(--series-1);stroke:var(--surface-1);
stroke-width:2}.trend .val{fill:var(--text-primary);font-size:12px;font-weight:600}
.mini{display:flex;gap:2px;height:10px;width:160px;background:var(--grid);border-radius:3px;overflow:hidden;
margin-bottom:3px}.mini div{height:100%}
.causes .crow{display:grid;grid-template-columns:150px 1fr 40px;gap:10px;align-items:center;margin:6px 0}
.causes .cbar{height:18px;background:var(--grid);border-radius:4px;overflow:hidden}
.causes .cbar div{height:100%;background:var(--series-1);border-radius:0 4px 4px 0}
.causes .cval{text-align:right;font-variant-numeric:tabular-nums}
details summary{cursor:pointer;color:var(--text-secondary);font-size:12px;margin-top:8px}
.grid2{display:grid;grid-template-columns:repeat(auto-fit,minmax(420px,1fr));gap:14px}
"""
