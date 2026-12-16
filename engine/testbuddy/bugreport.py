"""Bug report text (Markdown) for a failed run, ready to paste into Jira, GitHub or an email. Nothing is sent
anywhere: a person reads it, attaches the screenshots and files it."""
from __future__ import annotations

from pathlib import Path

PLATFORM_NAMES = {"android": "Android", "ios": "iOS", "web": "Web", "api": "API"}


def bug_report(result, diagnosis: dict | None = None) -> str:
    d = diagnosis or getattr(result, "diagnosis", None) or {}
    steps = result.steps
    failed = next((s for s in steps if s.status in ("FAILED", "BLOCKED")), None)
    n = failed.number if failed else len(steps)
    title = d.get("title") or result.message
    lines = [f"# {title}: {result.name}", ""]
    if d:
        lines += [f"**Type:** {d.get('label', '')} ({d.get('sure', 'likely')})", "", d.get("explanation", ""), ""]
    device = result.device or {}
    # a device that never started recorded nothing: fall back to the plan's platform (old runs have none)
    platform = device.get("platform") or PLATFORM_NAMES.get(getattr(result, "platform", None) or "", "unknown")
    if platform == "API":
        env = [f"- API: {device.get('url', 'unknown')}"]
    elif platform == "Web":
        env = [f"- Website: {device.get('url', 'unknown')}", f"- Browser: {device.get('browser', 'unknown')}",
               f"- Window: {device.get('screen', 'unknown')}"]
    else:
        env = [f"- App: {device.get('app') or getattr(result, 'app_package', '') or 'unknown'}",
               f"- Device: {device.get('model') or device.get('device') or 'unknown'}"
               f" ({platform} {device.get('os_version', '')}".rstrip() + ")",
               f"- Screen: {device.get('screen', 'unknown')}"]
    lines += ["## Environment", "", *env, f"- Run: {result.started} (Test Buddy)", "",
              "## Steps to reproduce", ""]
    for s in steps[:n]:
        detail = f" (`{s.action} {s.target}" + (f" = {s.value}" if s.value else "") + "`)"
        mark = "  ← fails here" if failed and s.number == n else ""
        lines.append(f"{s.number}. {s.summary}{detail}{mark}")
    lines.append("")
    if failed:
        lines += ["## Expected", "", failed.expected or f"Step {n} works: {failed.summary}.", "",
                  "## Actual", "", failed.actual and f"{failed.actual}. {failed.message}" or failed.message, ""]
    if failed and failed.crash_log:
        try:
            log = (Path(result.folder) / failed.crash_log).read_text(encoding="utf-8", errors="replace")
            lines += ["## Crash log", "", "```", "\n".join(log.splitlines()[:40]), "```", ""]
        except OSError:
            pass
    evidence = failed and (failed.response or (failed.page_source if failed.page_source.endswith(".txt") else ""))
    if not evidence and failed:
        req = next((s for s in reversed(steps[:n]) if s.action == "request" and s.response), None)
        evidence = req.response if req else ""
    if evidence:
        try:
            text = (Path(result.folder) / evidence).read_text(encoding="utf-8", errors="replace")
            lines += ["## Request and answer", "", "Secrets are masked (•••).", "", "```",
                      "\n".join(text.splitlines()[:80]), "```", ""]
        except OSError:
            pass
    web_errors = [f"- Step {s.number}: {e}" for s in steps[:n] for e in (getattr(s, "page_errors", None) or [])]
    if web_errors:
        lines += ["## Website errors", "", *web_errors[:20], ""]
    d = (getattr(failed, "details", None) or {}) if failed else {}
    if d.get("kind") == "accessibility":
        lines += [f"## Accessibility problems ({d.get('engine', '')})", ""]
        for i in d.get("issues", [])[:30]:
            lines.append(f"- **{i.get('impact')}**: {i.get('help')} ({i.get('rule')}, {i.get('standard', '')}, "
                         f"{i.get('count')} place(s)){' ' + i['url'] if i.get('url') else ''}")
            lines += [f"  - `{x.get('target')}`: {x.get('fix', '')}".rstrip() for x in i.get("nodes", [])[:3]]
        lines.append("")
    elif d.get("kind") == "speed":
        from .quality import SPEED_METRICS
        lines += ["## Speed (measured by the browser)", ""]
        lines += [f"- {label}: {d.get(k)}{'' if k == 'cls' or d.get(k) is None else ' ms'}"
                  + (f" (limit {d['limits'][k]:g})" if k in d.get("limits", {}) else "")
                  for k, label in SPEED_METRICS.items()]
        lines.append("")
    elif d.get("kind") == "load":
        lines += ["## Load test", "", f"- {d.get('requests')} requests to {d.get('method')} {d.get('url')}, "
                  f"{d.get('at_once')} at a time, in {d.get('seconds')}s",
                  f"- average {d.get('avg')} ms, median {d.get('p50')} ms, 95% within {d.get('p95')} ms, "
                  f"slowest {d.get('max')} ms",
                  "- answers: " + ", ".join(f"{k}: {v}" for k, v in (d.get("statuses") or {}).items()), ""]
    files = [f for f in ([failed.screenshot, failed.page_source, failed.crash_log, failed.response] if failed else [])
             if f]
    files = list(dict.fromkeys(files))
    if n > 1 and steps[n - 2].screenshot:
        files.insert(0, steps[n - 2].screenshot)
    lines += ["## Attachments", "", "From the run folder " + f"`{Path(result.folder).name}`:", ""]
    lines += [f"- {f}" for f in files] + ["- report.html (all steps with screenshots)", ""]
    lines += ["Values typed from secrets are not included."]
    return "\n".join(lines) + "\n"
