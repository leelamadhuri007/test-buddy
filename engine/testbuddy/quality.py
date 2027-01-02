"""Accessibility, speed and load checks (Stage 12). No AI, nothing sent anywhere but to the app under test.

Steps:
    check_accessibility   websites: axe-core (vendor/axe.min.js) on the page, or on target css=...;
                          Android and iPhone: Test Buddy's rules on the screen's elements (labels, field names, touch
                          size: 48 dp on Android, 44 pt on iPhone).
                          value: the lowest impact that fails the test (default serious) and optional
                          ignore:rule-a,rule-b. Example: "serious ignore:color-contrast".
    check_speed           websites: the last page load, from the browser's own measurements.
                          value: limits, e.g. "load<3000 lcp<2500 cls<0.1 tbt<300" (ms; cls has no unit).
    load_test             APIs: target "GET /path" sent many times, a few at once.
                          value: "requests=50 at_once=5 p95<800 avg<400 max<2000 errors=0" (all optional).
                          Only test servers (see load_target_problem): it must never be used to flood a site.
"""
from __future__ import annotations

import json
import re
import statistics
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from urllib.parse import urlparse

from .drivers import StepStopped

AXE_FILE = Path(__file__).parent / "vendor" / "axe.min.js"
AXE_VERSION = "4.14.1"
IMPACTS = ["minor", "moderate", "serious", "critical"]
AXE_TAGS = ["wcag2a", "wcag2aa", "wcag21a", "wcag21aa", "wcag22aa", "best-practice"]
MAX_NODES = 5                      # examples kept per problem
MAX_ISSUES = 60

SPEED_METRICS = {"load": "page load", "dcl": "page ready (DOMContentLoaded)", "ttfb": "first byte",
                 "fcp": "first content shown", "lcp": "largest content shown", "cls": "layout shift",
                 "tbt": "time the page was blocked"}
LOAD_LIMITS = {"avg": "average", "p50": "median", "p95": "95% of requests", "max": "slowest"}
MAX_REQUESTS, MAX_AT_ONCE = 500, 10
TEST_LABELS = re.compile(r"(^|[.-])(staging|stage|dev|develop|test|testing|qa|uat|sandbox|preview|demo)([.-]|\d|$)")


class QualityError(ValueError):
    """A check's value is written wrongly."""


# ---------------------------------------------------------------- parsing (used by the plan check)


def parse_a11y_value(value: str) -> tuple[str, set[str]]:
    level, ignore = "serious", set()
    for word in (value or "").replace(",", " , ").split():
        if word == ",":
            continue
        if word.lower().startswith("ignore:"):
            ignore |= {r for r in word[7:].split(",") if r}
        elif word.lower() in IMPACTS:
            level = word.lower()
        elif ignore and re.fullmatch(r"[a-z0-9-]+", word):          # ignore:a, b
            ignore.add(word)
        else:
            raise QualityError(f"'{word}' is not understood: write the lowest level that fails the test "
                               f"({', '.join(IMPACTS)}) and optionally ignore:rule-a,rule-b")
    return level, ignore


def _limits(value: str, names: dict, what: str) -> dict[str, float]:
    out = {}
    for word in (value or "").split():
        m = re.fullmatch(r"([a-z0-9]+)(<=?)(\d+(?:\.\d+)?)", word.lower())
        if not m or m.group(1) not in names:
            raise QualityError(f"'{word}' is not a {what} limit. Write name<number with these names: "
                               + ", ".join(names))
        out[m.group(1)] = float(m.group(3))
    return out


def parse_speed_value(value: str) -> dict[str, float]:
    limits = _limits(value, SPEED_METRICS, "speed")
    if not limits:
        raise QualityError("give at least one limit, e.g. load<3000 lcp<2500 cls<0.1 (milliseconds; cls has no unit)")
    return limits


def parse_load_value(value: str) -> dict:
    spec = {"requests": 20, "at_once": 5, "errors": 0, "limits": {}}
    rest = []
    for word in (value or "").split():
        m = re.fullmatch(r"(requests|at_once|errors)=(\d+)", word.lower())
        if m:
            spec[m.group(1)] = int(m.group(2))
        else:
            rest.append(word)
    spec["limits"] = _limits(" ".join(rest), LOAD_LIMITS, "load test")
    if not 1 <= spec["requests"] <= MAX_REQUESTS:
        raise QualityError(f"requests must be from 1 to {MAX_REQUESTS}")
    if not 1 <= spec["at_once"] <= MAX_AT_ONCE:
        raise QualityError(f"at_once must be from 1 to {MAX_AT_ONCE}")
    return spec


def load_target_problem(url: str, allowed: str = "") -> str | None:
    """Why a load test may not be sent to this address, or None. Allowed: this computer, private test names
    (.localhost, .test, .local), names with a test label (staging., qa-, dev...), or hosts listed in
    TB_LOAD_TEST_HOSTS (comma separated)."""
    host = (urlparse(url).hostname or "").lower()
    if not host:
        return "the address has no host"
    if host in ("localhost", "::1") or host.startswith("127.") or host.endswith((".localhost", ".test", ".local")):
        return None
    if any(host == h.strip().lower() for h in allowed.split(",") if h.strip()):
        return None
    sub = host.split(".")[:-2]                  # the label must be a sub-name: dev.to or test.com are real sites
    if sub and not re.fullmatch(r"[\d.]+", host) and TEST_LABELS.search(".".join(sub)):
        return None
    return (f"{host} does not look like a test server. Load tests are only sent to this computer, to names with a "
            f"test label (staging, dev, test, qa, uat, sandbox, preview, demo) or to hosts listed in "
            f"TB_LOAD_TEST_HOSTS. Never load-test a site you do not run.")


# ---------------------------------------------------------------- results


def judge(issues: list[dict], level: str, ignore: set[str]) -> tuple[list[dict], list[dict]]:
    """(problems that fail the test, problems that are only reported)."""
    floor = IMPACTS.index(level)
    failing, other = [], []
    for i in issues:
        if i["rule"] in ignore:
            continue
        (failing if IMPACTS.index(i.get("impact") or "minor") >= floor else other).append(i)
    return failing, other


def _sort(issues: list[dict]) -> list[dict]:
    return sorted(issues, key=lambda i: (-IMPACTS.index(i.get("impact") or "minor"), -i.get("count", 0)))[:MAX_ISSUES]


# ---------------------------------------------------------------- websites: axe-core


_AXE_RUN = """async () => {
  const scope = %s;
  if (scope && !document.querySelector(scope)) return {error: 'nothing on the page matches ' + scope};
  const r = await axe.run(scope || document, {runOnly: {type: 'tag', values: %s}, resultTypes: ['violations']});
  const short = (s, n) => (s || '').length > n ? s.slice(0, n - 1) + '…' : (s || '');
  return {url: r.url, passes: r.passes.length, incomplete: r.incomplete.length,
    issues: r.violations.filter(v => !v.tags.includes('experimental')).map(v => ({rule: v.id, impact: v.impact, help: v.help, url: v.helpUrl,
      tags: v.tags.filter(t => /^wcag\\d|best-practice/.test(t)), count: v.nodes.length,
      nodes: v.nodes.slice(0, %d).map(n => ({target: n.target.join(' '), html: short(n.html, 220),
                                             fix: short(n.failureSummary, 400)}))}))};
}"""

_SECRET_HTML = re.compile(r'(\svalue=)("[^"]*"|\'[^\']*\')', re.I)


def _wcag(tags: list[str]) -> str:
    """wcag21aa + wcag143 -> 'WCAG 1.4.3 (AA)'."""
    sc = next((t[4:] for t in tags if re.fullmatch(r"wcag\d{3,4}", t)), "")
    levels = [t for t in tags if re.fullmatch(r"wcag2\d?a{1,2}", t)]
    level = "AA" if any(t.endswith("aa") for t in levels) else "A" if levels else ""
    if sc:
        return f"WCAG {sc[0]}.{sc[1]}.{sc[2:]}" + (f" ({level})" if level else "")
    return "best practice" if "best-practice" in tags else ""


def web_accessibility(driver, scope: str = "") -> dict:
    if not AXE_FILE.is_file():
        raise QualityError("axe-core is missing (testbuddy/vendor/axe.min.js): reinstall Test Buddy")
    if not driver.eval_js("async () => typeof window.axe === 'object'"):
        driver.run_js(AXE_FILE.read_text(encoding="utf-8"))
    raw = driver.eval_js(_AXE_RUN % (json.dumps(scope or None), json.dumps(AXE_TAGS), MAX_NODES))
    if not isinstance(raw, dict):
        raise QualityError("the accessibility check gave no result")
    if raw.get("error"):
        raise QualityError(raw["error"])
    issues = []
    for v in raw.get("issues") or []:
        for n in v.get("nodes") or []:
            n["html"] = _SECRET_HTML.sub(r'\1"…"', n.get("html", ""))     # typed values never reach the report
        issues.append({**v, "standard": _wcag(v.get("tags") or [])})
    return {"engine": f"axe-core {AXE_VERSION}", "url": raw.get("url", ""), "issues": _sort(issues),
            "rules_passed": raw.get("passes", 0), "needs_review": raw.get("incomplete", 0)}


# ---------------------------------------------------------------- Android: Test Buddy's rules


def android_accessibility(xml: str, density: int | None = None, package: str = "") -> dict:
    """Android and iPhone screens (iPhone positions are points, so density 160 = no scaling)."""
    from .screen import best_locator, parse
    els = [e for e in parse(xml) if e.area > 0]
    scale = (density or 0) / 160 if density else 0
    found: dict[str, dict] = {}

    def add(rule, impact, help_, standard, el, fix):
        try:
            where = best_locator(el, els, package)
        except ValueError:
            where = f"{el.cls.split('.')[-1]} at [{el.x1},{el.y1}][{el.x2},{el.y2}]"
        i = found.setdefault(rule, {"rule": rule, "impact": impact, "help": help_, "standard": standard, "url": "",
                                    "tags": [], "count": 0, "nodes": []})
        i["count"] += 1
        if len(i["nodes"]) < MAX_NODES:
            i["nodes"].append({"target": where, "html": f"{el.cls.split('.')[-1]}"
                               + (f" id={el.short_id}" if el.short_id else ""), "fix": fix})

    def labelled_inside(el) -> bool:
        return any(o is not el and (o.text or o.desc) and o.x1 >= el.x1 and o.y1 >= el.y1 and o.x2 <= el.x2
                   and o.y2 <= el.y2 for o in els)
    for e in els:
        kind = e.cls.split(".")[-1]
        if e.editable:
            if not (e.text or e.desc or e.hint) or e.password and not (e.desc or e.hint):
                if e.ios:
                    add("field-label", "serious", "Text fields must have a label or placeholder", "WCAG 1.3.1, 4.1.2 (A)",
                        e, "Give the field an accessibilityLabel or a placeholder, so VoiceOver says what to type.")
                    continue
                add("field-label", "serious", "Text fields must have a label or hint", "WCAG 1.3.1, 4.1.2 (A)", e,
                    "Give the field a hint (android:hint) or a label (android:labelFor / contentDescription), so a "
                    "screen reader says what to type.")
        elif e.clickable and not (e.text or e.desc) and not labelled_inside(e):
            add("button-name", "critical", "Buttons must have a name a screen reader can say", "WCAG 4.1.2 (A)", e,
                "Add an accessibilityLabel (or visible text) to this button." if e.ios else
                "Add android:contentDescription (or visible text) to this button.")
        elif "Image" in kind and not e.desc and not e.clickable and not (e.ios and not e.rid):
            add("image-description", "minor", "Images should have a description, unless they are decoration",
                "WCAG 1.1.1 (A)", e, "Add an accessibilityLabel, or set isAccessibilityElement = false if it is "
                "decoration." if e.ios else "Add contentDescription, or mark it as decoration "
                "(importantForAccessibility=\"no\").")
        if e.clickable and scale:
            w, h = (e.x2 - e.x1) / scale, (e.y2 - e.y1) / scale
            least, unit = (44, "pt") if e.ios else (48, "dp")
            if min(w, h) < least:
                add("target-size", "moderate", f"Touch targets should be at least {least} × {least} {unit}",
                    ("Apple guideline" if e.ios else "Android guideline") + "; WCAG 2.5.8 (AA) asks for at least 24",
                    e, f"This one is {w:.0f} × {h:.0f} {unit}: make it (or its touch area) larger.")
    notes = [] if scale else ["The screen density is not known here, so touch-target sizes were not checked."]
    ios = any(e.ios for e in els)
    return {"engine": f"Test Buddy rules for {'iPhone' if ios else 'Android'}", "issues": _sort(list(found.values())),
            "notes": notes,
            "elements": len(els)}


def accessibility_message(result: dict, failing: list[dict], other: list[dict], level: str) -> str:
    if not failing:
        rest = f"; {sum(i['count'] for i in other)} smaller problem(s) reported" if other else ""
        return f"no {level} or worse accessibility problems{rest}"
    top = failing[0]
    n = sum(i["count"] for i in failing)
    return (f"{n} accessibility problem(s) at {level} or worse, e.g. {top['impact']}: {top['help']}"
            + (f" ({top['nodes'][0]['target']})" if top.get("nodes") else ""))


# ---------------------------------------------------------------- websites: speed

SPEED_JS = """async () => {
  const nav = performance.getEntriesByType('navigation')[0];
  const seen = (type) => new Promise(done => {
    try {
      const list = [];
      const po = new PerformanceObserver(l => list.push(...l.getEntries()));
      po.observe({type, buffered: true});
      setTimeout(() => { po.disconnect(); done(list) }, 80);
    } catch (e) { done(null) }
  });
  const [lcp, shifts, tasks] = await Promise.all([seen('largest-contentful-paint'), seen('layout-shift'), seen('longtask')]);
  const fcpE = performance.getEntriesByName('first-contentful-paint')[0];
  const fcp = fcpE ? fcpE.startTime : null;
  const res = performance.getEntriesByType('resource');
  const r = (x) => x == null ? null : Math.round(x);
  const loadEnd = nav && nav.loadEventEnd > 0 ? nav.loadEventEnd : Infinity;   // page load + 5 s, like speed tools
  return {
    url: location.href,
    load: nav && nav.loadEventEnd > 0 ? r(nav.loadEventEnd) : null,
    dcl: nav && nav.domContentLoadedEventEnd > 0 ? r(nav.domContentLoadedEventEnd) : null,
    ttfb: nav ? r(nav.responseStart) : null,
    fcp: r(fcp),
    lcp: lcp && lcp.length ? r(lcp[lcp.length - 1].startTime) : null,
    cls: shifts ? Math.round(shifts.filter(s => !s.hadRecentInput).reduce((a, s) => a + s.value, 0) * 1000) / 1000 : null,
    tbt: tasks && fcp != null ? r(tasks.filter(t => t.startTime >= fcp && t.startTime < loadEnd + 5000).reduce((a, t) => a + Math.max(0, t.duration - 50), 0)) : (tasks ? 0 : null),
    requests: res.length + 1,
    kilobytes: Math.round((res.reduce((a, x) => a + (x.transferSize || 0), 0) + (nav ? nav.transferSize || 0 : 0)) / 1024)
  };
}"""


def measure_speed(driver) -> dict:
    data = driver.eval_js(SPEED_JS)
    if not isinstance(data, dict):
        raise QualityError("the browser gave no speed measurements")
    return data


def speed_verdict(data: dict, limits: dict) -> tuple[list[str], list[str]]:
    """(broken limits, not measured) in plain words."""
    broken, missing = [], []
    for k, lim in limits.items():
        v = data.get(k)
        if v is None:
            missing.append(SPEED_METRICS[k])
        elif v > lim:
            unit = "" if k == "cls" else " ms"
            broken.append(f"{SPEED_METRICS[k]} took {v:g}{unit}, more than {lim:g}{unit}" if k != "cls"
                          else f"layout shift is {v:g}, more than {lim:g}")
    return broken, missing


def show_limits(limits: dict) -> str:
    return ", ".join(f"{k} ≤ {v:g}{'' if k == 'cls' else ' ms'}" for k, v in limits.items())


# ---------------------------------------------------------------- APIs: load test


def load_stats(samples: list[tuple[int | None, float]], seconds: float) -> dict:
    """samples: (status or None for no answer, ms)."""
    times = sorted(ms for _, ms in samples)
    errors = [s for s, _ in samples if s is None or s >= 400]
    statuses: dict[str, int] = {}
    for s, _ in samples:
        key = str(s) if s is not None else "no answer"
        statuses[key] = statuses.get(key, 0) + 1

    def pct(p):
        if not times:
            return 0
        k = max(0, min(len(times) - 1, int(round(p / 100 * len(times) + 0.5)) - 1))
        return round(times[k])
    return {"requests": len(samples), "errors": len(errors), "statuses": statuses,
            "avg": round(statistics.fmean(times)) if times else 0, "p50": pct(50), "p95": pct(95),
            "max": round(times[-1]) if times else 0, "min": round(times[0]) if times else 0,
            "seconds": round(seconds, 2), "per_second": round(len(samples) / seconds, 1) if seconds else 0}


def run_load(send, spec: dict, stopped=lambda: False) -> dict:
    """send() -> (status or None, ms). Runs spec['requests'] calls, spec['at_once'] at a time. stopped() is asked
    before every one: once true, no further request is sent and only those on their way are waited for (send() does not
    follow their redirects)."""
    t0 = time.monotonic()
    with ThreadPoolExecutor(max_workers=spec["at_once"]) as pool:
        samples = list(pool.map(lambda _: None if stopped() else send(), range(spec["requests"])))
    return load_stats([s for s in samples if s is not None], time.monotonic() - t0)


def load_verdict(stats: dict, spec: dict) -> list[str]:
    broken = []
    if stats["errors"] > spec["errors"]:
        bad = ", ".join(f"{k}: {v}" for k, v in stats["statuses"].items() if k == "no answer" or int(k) >= 400)
        broken.append(f"{stats['errors']} of {stats['requests']} requests failed ({bad}), more than {spec['errors']}")
    for k, lim in spec["limits"].items():
        if stats[k] > lim:
            broken.append(f"{LOAD_LIMITS[k]} took {stats[k]} ms, more than {lim:g} ms")
    return broken


# ---------------------------------------------------------------- running a step


def run_step(step, driver, res, fail, stopped=lambda: False) -> None:
    """Perform a check_accessibility / check_speed / load_test step. fail(message) raises the step failure;
    stopped() tells a load test that a person stopped the run."""
    import os
    if step.action == "check_accessibility":
        level, ignore = parse_a11y_value(step.value)
        res.expected = f"no {level} or worse problems" + (f" (ignoring {', '.join(sorted(ignore))})" if ignore else "")
        if hasattr(driver, "eval_js"):
            scope = ""
            if step.target:
                kind, _, val = step.target.partition("=")
                if kind != "css":
                    fail("on websites the target of check_accessibility is css=... (a part of the page), or empty")
                scope = val
            try:
                result = web_accessibility(driver, scope)
            except QualityError as e:
                fail(f"the accessibility check could not run: {e}")
        else:
            density = None
            if hasattr(driver, "display_density"):
                try:
                    density = driver.display_density()
                except Exception:
                    density = None
            package = getattr(driver, "app_package", "") or getattr(driver, "package", "")
            result = android_accessibility(driver.page_source(), density, package)
        failing, other = judge(result["issues"], level, ignore)
        result.update(level=level, ignored=sorted(ignore), failing=len(failing))
        res.details = {"kind": "accessibility", **result}
        res.actual = (f"{sum(i['count'] for i in failing)} problem(s) at {level} or worse, "
                      f"{sum(i['count'] for i in other)} smaller")
        msg = accessibility_message(result, failing, other, level)
        if failing:
            fail(msg)
        res.message = msg
    elif step.action == "check_speed":
        limits = parse_speed_value(step.value)
        if not hasattr(driver, "eval_js"):
            fail("check_speed is for websites")
        try:
            data = measure_speed(driver)
        except QualityError as e:
            fail(str(e))
        broken, missing = speed_verdict(data, limits)
        res.details = {"kind": "speed", "limits": limits, **data}
        res.expected = show_limits(limits)
        res.actual = ", ".join(f"{k} {data.get(k)}" for k in limits)
        if broken:
            fail("too slow: " + "; ".join(broken))
        if missing:
            fail("this browser did not report " + ", ".join(missing) + ": use the Playwright engine (Chromium) "
                 "for these, or leave them out")
        res.message = "within the limits"
    elif step.action == "load_test":
        spec = parse_load_value(step.value)
        url = driver.url_for(step.path)
        problem = load_target_problem(url, os.environ.get("TB_LOAD_TEST_HOSTS", ""))
        if problem:
            fail(problem)
        stats = run_load(driver.sender(step.method, step.path, step.headers, stopped=stopped), spec, stopped)
        res.details = {"kind": "load", "method": step.method, "url": driver.mask(url), "at_once": spec["at_once"],
                       "limits": spec["limits"], "allowed_errors": spec["errors"], **stats}
        res.expected = ", ".join([f"at most {spec['errors']} failed"] +
                                 [f"{k} ≤ {v:g} ms" for k, v in spec["limits"].items()])
        res.actual = (f"{stats['errors']} failed; avg {stats['avg']} ms, p95 {stats['p95']} ms, max {stats['max']} ms "
                      f"({stats['per_second']}/s)")
        if stats["requests"] < spec["requests"]:             # too few to judge the limits by
            raise StepStopped(f"Stopped after {stats['requests']} of {spec['requests']} requests.")
        broken = load_verdict(stats, spec)
        if broken:
            fail("; ".join(broken))
        res.message = f"{stats['requests']} requests, {spec['at_once']} at a time: within the limits"
