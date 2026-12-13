"""Export a plan as code, for teams that keep their tests in a code repository or want to grow them by hand.

    export_plan(plan, "playwright-python") -> ("test_log_in.py", "...code...")

Formats (FORMATS): websites: playwright-python, selenium-python, selenium-java (TestNG); Android apps: appium-java
(TestNG; checked with io.appium:java-client 11.1 and Selenium 4.54), appium-python, maestro (a Maestro flow, see
maestro.py); iPhone apps: appium-java-ios, appium-python-ios (XCUITest); APIs: api-python (standard library only).

The exported test does what Test Buddy does, with the same locators, waits and checks. What stays the same:
- Secrets are never written into the code: env:NAME and {{env:NAME}} read the environment variable when it runs.
- Steps Test Buddy asks a person about (pay, order, delete...) are marked RISKY and refuse to run unless the
  environment variable TB_APPROVE_RISKY is "yes". Set it only in a test environment. API requests that can change
  data (POST, PUT, PATCH) are asked about too; TB_APPROVE_API_CHANGES=yes allows just those (deleting, paying and
  ordering still need TB_APPROVE_RISKY=yes).
What is not exported: screenshots, reports, the bug detective and healing (they belong to Test Buddy itself).
Python files work with pytest and also run on their own: python test_file.py
"""
from __future__ import annotations

import json
import re
from datetime import date

from .drivers.selenium_web import _css_string, _xpath_literal
from .locators import android_strategy, ios_strategy, parse_locator, predicate_string
from .plan import GESTURES, Plan, Step
from .safety import API_CHANGE, needs_approval

FORMATS = {
    "playwright-python": {"label": "Playwright (Python)", "platform": "web", "ext": "py"},
    "selenium-python": {"label": "Selenium (Python)", "platform": "web", "ext": "py"},
    "selenium-java": {"label": "Selenium (Java, TestNG)", "platform": "web", "ext": "java"},
    "appium-java": {"label": "Appium (Java, TestNG)", "platform": "android", "ext": "java"},
    "appium-python": {"label": "Appium (Python)", "platform": "android", "ext": "py"},
    "api-python": {"label": "API test (Python, no extra packages)", "platform": "api", "ext": "py"},
    "maestro": {"label": "Maestro flow (YAML)", "platform": "android", "ext": "yaml"},
    "appium-java-ios": {"label": "Appium iPhone (Java, TestNG)", "platform": "ios", "ext": "java"},
    "appium-python-ios": {"label": "Appium iPhone (Python)", "platform": "ios", "ext": "py"},
    "cucumber-java": {"label": "Cucumber feature + Java steps (zip)", "platform": "android", "ext": "zip",
                      "styles": True},
    "cucumber-java-ios": {"label": "Cucumber feature + Java steps, iPhone (zip)", "platform": "ios", "ext": "zip",
                          "styles": True},
}

_ENV = re.compile(r"\{\{\s*env:([A-Za-z_][A-Za-z0-9_]*)\s*\}\}")


class ExportError(ValueError):
    pass


def formats_for(platform: str) -> list[dict]:
    return [{"id": k, **v} for k, v in FORMATS.items() if v["platform"] == platform]


def export_plan(plan, fmt: str, base_dir=None, style: str = "plain", actor: str = "",
                _notes: list[str] | None = None) -> tuple[str, str | bytes]:
    """(file name, code). Raises ExportError when the format does not fit the plan. The plan may be a Plan or the
    plan's JSON; JSON with test data or made-up values is written with its first row and values chosen now.
    The Cucumber formats give a zip (bytes) of several files, in the step style named (a built-in one or a style
    file; see cucumber.py)."""
    if isinstance(plan, dict):
        from .plan import PlanError, plans_from_dict
        from .testdata import uses_test_data
        try:
            plans = plans_from_dict(plan, base_dir)
        except PlanError as e:
            raise ExportError(str(e)) from None
        if not uses_test_data(plan):
            return export_plan(plans[0], fmt, style=style, actor=actor)
        td = plans[0].extra.get("test_data") or {}
        lines = []
        if td.get("of"):
            lines.append(f"Test data: this file uses row 1 of {td['of']} of the plan's test data "
                         "(Test Buddy runs every row; copy the test for the others).")
        if td.get("made_up"):
            lines.append("Made-up values were chosen when this file was written: "
                         + ", ".join(f"{k} = {v}" for k, v in td["made_up"].items())
                         + ". Export again for new ones.")
        if FORMATS.get(fmt, {}).get("styles"):
            return export_plan(plans[0], fmt, style=style, actor=actor, _notes=lines)
        name, code = export_plan(plans[0], fmt)
        mark = "//" if name.endswith(".java") else "#"
        return name, "".join(f"{mark} {line}\n" for line in lines) + code
    from .testdata import uses_test_data
    if plan.source and uses_test_data(plan.source) and "test_data" not in plan.extra:
        return export_plan(plan.source, fmt, base_dir=plan.source_dir or base_dir,      # fill the data in first
                           style=style, actor=actor)
    info = FORMATS.get(fmt)
    if not info:
        raise ExportError(f"Unknown format '{fmt}'. Use one of: {', '.join(FORMATS)}.")
    if info["platform"] != plan.platform:
        fits = ", ".join(f["id"] for f in formats_for(plan.platform))
        raise ExportError(f"'{fmt}' is for {info['platform']} plans; this is a {plan.platform} plan. Use: {fits}.")
    quality = [(i, s) for i, s in enumerate(plan.steps, 1)
               if s.action in ("check_accessibility", "check_speed", "load_test")]
    if quality:                                  # these run only in Test Buddy: leave them out and say so
        import dataclasses
        rest = dataclasses.replace(plan, steps=[s for s in plan.steps if s.action not in
                                                ("check_accessibility", "check_speed", "load_test")])
        if not rest.steps:
            raise ExportError("This plan has only accessibility, speed or load checks. They run only in Test "
                              "Buddy and are not exported.")
        skipped = ("Not exported (they run only in Test Buddy): "
                   + "; ".join(f"step {i} ({s.summary()})" for i, s in quality))
        if info.get("styles"):
            return export_plan(rest, fmt, style=style, actor=actor, _notes=(_notes or []) + [skipped])
        name, code = export_plan(rest, fmt)
        mark = "//" if name.endswith(".java") else "#"
        return name, (f"{mark} Not exported (they run only in Test Buddy): "
                      + "; ".join(f"step {i} ({s.summary()})" for i, s in quality) + "\n" + code)
    if info.get("styles"):
        from .cucumber import StyleError, export_cucumber, load_style, zip_files
        from .locators import LocatorError
        try:
            folder, files = export_cucumber(plan, load_style(style, actor=actor), _notes)
        except (StyleError, LocatorError) as e:
            raise ExportError(str(e)) from None
        return folder + ".zip", zip_files(folder, files)
    words = re.findall(r"[A-Za-z0-9]+", plan.name) or ["plan"]
    if fmt == "maestro":
        from .maestro import MaestroError, plan_to_flow
        try:
            return "_".join(w.lower() for w in words)[:60] + ".yaml", plan_to_flow(plan)
        except MaestroError as e:
            raise ExportError(str(e)) from None
    if info["ext"] == "py":
        name = "test_" + "_".join(w.lower() for w in words)[:60] + ("_selenium" if fmt == "selenium-python" else "")
        if fmt == "appium-python-ios":
            return f"{name}.py", _appium_py(plan, name, ios=True)
        return f"{name}.py", {"playwright-python": _playwright_py, "selenium-python": _selenium_py,
                              "appium-python": _appium_py, "api-python": _api_py}[fmt](plan, name)
    cls = "".join(w[:1].upper() + w[1:] for w in words)[:60]
    cls = (cls if cls[0].isalpha() else "Plan" + cls) + "Test"
    if fmt == "appium-java-ios":
        return f"{cls}.java", _appium_java(plan, cls, ios=True)
    return f"{cls}.java", {"selenium-java": _selenium_java, "appium-java": _appium_java}[fmt](plan, cls)


# ---------------------------------------------------------------------------------------------- shared bits

def q(s: str) -> str:
    """A string literal that is valid in both Python and Java."""
    return json.dumps(s, ensure_ascii=False)


def _secret_names(plan: Plan) -> list[str]:
    names = []
    for s in plan.steps:
        if s.secret:
            names.append(s.value[4:])
        for text in (s.value, s.target, *s.headers.values()):
            names += _ENV.findall(text or "")
    for v in plan.headers.values():
        names += _ENV.findall(v)
    return list(dict.fromkeys(names))


def _header(plan: Plan, how_to_run: list[str], comment: str) -> list[str]:
    lines = [f"{plan.name}", "", f"Exported from Test Buddy on {date.today().isoformat()}. {len(plan.steps)} steps."]
    if plan.instruction:
        lines.append(f"What it tests: {plan.instruction}")
    lines += [""] + how_to_run
    secrets = _secret_names(plan)
    if secrets:
        lines.append(f"Secrets are read from environment variables (never written here): {', '.join(secrets)}.")
    if any(needs_approval(s) for s in plan.steps):
        lines.append("Steps marked RISKY only run when TB_APPROVE_RISKY=yes. Set it only in a test environment.")
        if any(needs_approval(s) == API_CHANGE for s in plan.steps):
            lines.append("API requests that can change data also run with TB_APPROVE_API_CHANGES=yes (test servers only).")
    return [comment + (" " + x if x else "") for x in lines]


def _risky(step: Step) -> str | None:
    return needs_approval(step)


# ---------------------------------------------------------------------------------------------- website locators

def _pw_locator(target: str) -> str:
    loc = parse_locator(target)
    v = loc.value
    if loc.kind == "id":
        base = f"page.locator({q(f'[id={_css_string(v)}]')})"
    elif loc.kind == "testid":
        base = f"page.locator({q(f'[data-testid={_css_string(v)}], [data-test={_css_string(v)}]')})"
    elif loc.kind == "text":
        base = f"page.get_by_text({q(v)}, exact=True)"
    elif loc.kind == "textcontains":
        base = f"page.get_by_text({q(v)})"
    elif loc.kind == "desc":
        s = _css_string(v)
        base = f"page.locator({q(f'[aria-label={s}], [placeholder={s}], [title={s}], img[alt={s}]')})"
    elif loc.kind == "css":
        base = f"page.locator({q(v)})"
    else:
        base = f"page.locator({q('xpath=' + v)})"
    return f"{base}.filter(visible=True).nth({loc.index - 1})"


def _se_selector(target: str) -> tuple[str, str, int]:
    """(By name, selector, index): the same selectors Test Buddy's Selenium driver uses."""
    loc = parse_locator(target)
    v = loc.value
    if loc.kind == "id":
        return "CSS_SELECTOR", f"[id={_css_string(v)}]", loc.index
    if loc.kind == "testid":
        return "CSS_SELECTOR", f"[data-testid={_css_string(v)}], [data-test={_css_string(v)}]", loc.index
    if loc.kind == "desc":
        s = _css_string(v)
        return "CSS_SELECTOR", f"[aria-label={s}], [placeholder={s}], [title={s}], img[alt={s}]", loc.index
    if loc.kind == "css":
        return "CSS_SELECTOR", v, loc.index
    if loc.kind in ("text", "textcontains"):
        lit = _xpath_literal(" ".join(v.split()))
        test = f"normalize-space(.)={lit}" if loc.kind == "text" else f"contains(normalize-space(.), {lit})"
        return "XPATH", f"//body//*[not(self::script or self::style)][{test} and not(*[{test}])]", loc.index
    return "XPATH", v, loc.index


# ---------------------------------------------------------------------------------------------- Python helpers

_PY_COMMON = '''
def secret(name):
    """A secret from an environment variable (never written in this file)."""
    value = os.environ.get(name)
    if not value:
        raise RuntimeError(f"Set the environment variable {name} first (it holds a secret this test types).")
    return value


def approve(step, why):
    """Test Buddy asks a person before this step. Here: only with TB_APPROVE_RISKY=yes (test environments only).
    A request that only can change data (POST, PUT, PATCH) is also allowed by TB_APPROVE_API_CHANGES=yes."""
    if why == "@API_CHANGE@" and os.environ.get("TB_APPROVE_API_CHANGES", "").lower() == "yes":
        return
    if os.environ.get("TB_APPROVE_RISKY", "").lower() != "yes":
        also = " (or TB_APPROVE_API_CHANGES=yes for plain API changes)" if why == "@API_CHANGE@" else ""
        raise RuntimeError(f"RISKY step '{step}' {why}. It was not run. Set TB_APPROVE_RISKY=yes{also} to allow it, "
                           "only in a test environment.")


def until(what, check, timeout=TIMEOUT):
    """Repeat check() until it returns True (or a value), else fail with what."""
    end, last = time.monotonic() + timeout, None
    while True:
        try:
            result = check()
            if result:
                return result
        except AssertionError as e:
            last = e
        if time.monotonic() >= end:
            raise AssertionError(str(last) if last else what)
        time.sleep(0.2)
'''.replace("@API_CHANGE@", API_CHANGE)


def _py_value(step: Step) -> str:
    return f"secret({q(step.value[4:])})" if step.secret else q(step.value)


def _py_step_lines(i: int, step: Step, body: list[str], indent: str) -> list[str]:
    out = [f"{indent}# {i}. {step.summary()}"]
    why = _risky(step)
    if why:
        out.append(f"{indent}approve({q(step.summary())}, {q(why)})        # RISKY")
    return out + [indent + line for line in body]


def _playwright_py(plan: Plan, name: str) -> str:
    head = _header(plan, ["Run:  pip install playwright pytest  and  python -m playwright install chromium",
                          f"      python -m pytest {name}.py    (or: python {name}.py)",
                          "Start page: TB_START_URL, if set, else the one below. Browser: TB_BROWSER=chromium (default),"
                          " firefox or webkit. TB_HEADED=1 shows the window."], "#")
    lines = ['"""' + head[0][2:]] + [x[2:] if x.startswith("# ") else "" for x in head[1:]] + ['"""']
    lines += ["import os", "import time", "from urllib.parse import urljoin", "",
              "from playwright.sync_api import sync_playwright", "",
              f"START_URL = os.environ.get(\"TB_START_URL\", {q(plan.url)})",
              "TIMEOUT = 10  # seconds to wait for an element", ""]
    lines += _PY_COMMON.strip("\n").split("\n")
    lines += ["", "", "def shown_text(loc):",
              '    loc.wait_for(state="visible", timeout=TIMEOUT * 1000)',
              '    if loc.evaluate("e => e.tagName") in ("INPUT", "TEXTAREA", "SELECT"):',
              "        return loc.input_value()",
              '    return " ".join(loc.inner_text().split())', "", "",
              f"def {name}():", "    with sync_playwright() as p:",
              '        browser = getattr(p, os.environ.get("TB_BROWSER", "chromium")).launch('
              'headless=not os.environ.get("TB_HEADED"))',
              '        page = browser.new_page(viewport={"width": 1280, "height": 800})',
              "        page.set_default_timeout(TIMEOUT * 1000)", "        try:",
              '            page.goto(START_URL, wait_until="load")']
    ind = " " * 12
    for i, s in enumerate(plan.steps, 1):
        a = s.action
        if a in ("tap", "type", "check", "check_not_shown"):
            L = _pw_locator(s.target)
        if a == "tap":
            body = [f"{L}.click()"]
        elif a == "type":
            body = [f"{L}.fill({_py_value(s)})"]
        elif a == "check" and s.value:
            body = [f"expected = {q(s.value)}",
                    f"until({q(s.target + ' did not show the expected text')}, lambda: shown_text({L}) == expected)"]
        elif a == "check":
            body = [f'{L}.wait_for(state="visible")']
        elif a == "check_not_shown":
            body = [f'until({q(s.target + " is still on the screen")}, lambda: {L}.count() == 0, timeout=3)']
        elif a == "scroll_to":
            body = [f"page.get_by_text({q(s.target)}, exact=True).first.scroll_into_view_if_needed()"]
        elif a == "back":
            body = ['page.go_back(wait_until="load")']
        elif a == "hide_keyboard":
            body = ["pass  # no on-screen keyboard in a desktop browser"]
        elif a == "wait":
            body = [f"time.sleep({float(s.value or 0)})"]
        elif a == "open":
            body = [f'page.goto(urljoin(page.url, {q(s.value)}), wait_until="load")']
        elif a == "press":
            body = [f"page.keyboard.press({q(s.value)})"]
        else:
            body = [f"raise NotImplementedError({q(a)})"]
        lines += _py_step_lines(i, s, body, ind)
    lines += ["        finally:", "            browser.close()", "", "",
              'if __name__ == "__main__":', f"    {name}()", '    print("PASSED")', ""]
    return "\n".join(lines)


def _selenium_py(plan: Plan, name: str) -> str:
    head = _header(plan, ["Run:  pip install selenium pytest",
                          f"      python -m pytest {name}.py    (or: python {name}.py)",
                          "Browser: TB_BROWSER=chrome (default), edge or firefox, installed on this computer. "
                          "TB_GRID=http://host:4444 runs it on a Selenium Grid. TB_START_URL changes the start page."],
                   "#")
    lines = ['"""' + head[0][2:]] + [x[2:] if x.startswith("# ") else "" for x in head[1:]] + ['"""']
    lines += ["import os", "import time", "from urllib.parse import urljoin", "",
              "from selenium import webdriver", "from selenium.webdriver.common.by import By",
              "from selenium.webdriver.common.keys import Keys", "",
              f"START_URL = os.environ.get(\"TB_START_URL\", {q(plan.url)})",
              "TIMEOUT = 10  # seconds to wait for an element", ""]
    lines += _PY_COMMON.strip("\n").split("\n")
    lines += ["", "", "def open_browser():",
              '    name = os.environ.get("TB_BROWSER", "chrome")',
              '    options = {"chrome": webdriver.ChromeOptions, "edge": webdriver.EdgeOptions,',
              '               "firefox": webdriver.FirefoxOptions}[name]()',
              '    if name == "chrome":',
              "        # Chrome's breached-password check can stop the page taking clicks after a login. Off only in the",
              "        # temporary profile of this test browser, never in your own Chrome.",
              '        options.add_experimental_option("prefs", {"profile.password_manager_leak_detection": False})',
              '    if not os.environ.get("TB_HEADED"):',
              '        options.add_argument("-headless" if name == "firefox" else "--headless=new")',
              '    if os.environ.get("TB_GRID"):',
              '        driver = webdriver.Remote(command_executor=os.environ["TB_GRID"], options=options)',
              "    else:",
              '        driver = {"chrome": webdriver.Chrome, "edge": webdriver.Edge, "firefox": webdriver.Firefox}'
              "[name](options=options)",
              "    driver.set_window_size(1280, 920)", "    return driver", "", "",
              "def find(driver, by, selector, index=1, timeout=TIMEOUT):",
              '    """The index-th visible element (1 = first), waiting up to timeout seconds."""',
              "    def visible():",
              "        found = [e for e in driver.find_elements(by, selector) if e.is_displayed()]",
              "        return found[index - 1] if len(found) >= index else None",
              '    return until(f"{selector} is not on the screen", visible, timeout)', "", "",
              "def shown_text(element):",
              '    if element.tag_name.lower() in ("input", "textarea", "select"):',
              '        return element.get_attribute("value") or ""',
              '    return " ".join((element.text or "").split())', "", "",
              f"def {name}():", "    driver = open_browser()", "    try:", "        driver.get(START_URL)"]
    ind = " " * 8
    keys = {"enter": "ENTER", "tab": "TAB", "escape": "ESCAPE", "backspace": "BACKSPACE", "space": "SPACE"}
    for i, s in enumerate(plan.steps, 1):
        a = s.action
        if a in ("tap", "type", "check", "check_not_shown"):
            by, sel, idx = _se_selector(s.target)
            F = f"find(driver, By.{by}, {q(sel)}, {idx})"
        if a == "tap":
            body = [f"element = {F}", 'driver.execute_script("arguments[0].scrollIntoView({block: \'center\'})", '
                    "element)", "element.click()"]
        elif a == "type":
            body = [f"element = {F}", "element.clear()", f"element.send_keys({_py_value(s)})"]
        elif a == "check" and s.value:
            body = [f"expected = {q(s.value)}",
                    f"until({q(s.target + ' did not show the expected text')}, lambda: shown_text({F}) == expected)"]
        elif a == "check":
            body = [F]
        elif a == "check_not_shown":
            by, sel, idx = _se_selector(s.target)
            body = [f'until({q(s.target + " is still on the screen")}, lambda: not [e for e in driver.find_elements('
                    f"By.{by}, {q(sel)}) if e.is_displayed()], timeout=3)"]
        elif a == "scroll_to":
            by, sel, idx = _se_selector("text=" + s.target)
            body = [f"element = find(driver, By.{by}, {q(sel)})",
                    'driver.execute_script("arguments[0].scrollIntoView({block: \'center\'})", element)']
        elif a == "back":
            body = ["driver.back()"]
        elif a == "hide_keyboard":
            body = ["pass  # no on-screen keyboard in a desktop browser"]
        elif a == "wait":
            body = [f"time.sleep({float(s.value or 0)})"]
        elif a == "open":
            body = [f"driver.get(urljoin(driver.current_url, {q(s.value)}))"]
        elif a == "press":
            k = keys.get(s.value.lower())
            body = [f"webdriver.ActionChains(driver).send_keys({'Keys.' + k if k else q(s.value)}).perform()"]
        else:
            body = [f"raise NotImplementedError({q(a)})"]
        lines += _py_step_lines(i, s, body, ind)
    lines += ["    finally:", "        driver.quit()", "", "",
              'if __name__ == "__main__":', f"    {name}()", '    print("PASSED")', ""]
    return "\n".join(lines)


def _appium_py(plan: Plan, name: str, ios: bool = False) -> str:
    head = _header(plan, ["Run:  pip install Appium-Python-Client pytest   (Appium server running: appium)",
                          f"      python -m pytest {name}.py    (or: python {name}.py)",
                          "TB_APPIUM (default http://127.0.0.1:4723), TB_UDID (a device id) and TB_APP (an .apk to "
                          "install) can be set."] if not ios else [
                          "Run on a Mac with Xcode and Appium's XCUITest driver (appium driver install xcuitest):",
                          "      pip install Appium-Python-Client pytest   then  appium  and",
                          f"      python -m pytest {name}.py    (or: python {name}.py)",
                          "TB_APPIUM (default http://127.0.0.1:4723), TB_IOS_DEVICE (simulator name, default iPhone 16),",
                          "TB_IOS_VERSION, TB_UDID (a real iPhone or simulator id) and TB_APP (a .app or .ipa) can be set."],
                   "#")
    lines = ['"""' + head[0][2:]] + [x[2:] if x.startswith("# ") else "" for x in head[1:]] + ['"""']
    lines += ["import os", "import time", "", "from appium import webdriver",
              "from appium.options.ios import XCUITestOptions" if ios else
              "from appium.options.android import UiAutomator2Options",
              "from appium.webdriver.common.appiumby import AppiumBy", "",
              f"{'BUNDLE_ID' if ios else 'APP_PACKAGE'} = {q(plan.app_package)}",
              "TIMEOUT = 10  # seconds to wait for an element", ""]
    lines += _PY_COMMON.strip("\n").split("\n")
    if ios:
        lines += ["", "", "def open_app():", "    options = XCUITestOptions()",
                  '    options.device_name = os.environ.get("TB_IOS_DEVICE", "iPhone 16")',
                  '    if os.environ.get("TB_IOS_VERSION"):',
                  '        options.platform_version = os.environ["TB_IOS_VERSION"]',
                  '    options.set_capability("appium:noReset", True)',
                  '    options.set_capability("appium:wdaLaunchTimeout", 240000)',
                  '    if os.environ.get("TB_APP"):',
                  '        options.app = os.environ["TB_APP"]',
                  "    else:",
                  "        options.bundle_id = BUNDLE_ID",
                  '    if os.environ.get("TB_UDID"):',
                  '        options.udid = os.environ["TB_UDID"]',
                  '    return webdriver.Remote(os.environ.get("TB_APPIUM", "http://127.0.0.1:4723"), options=options)']
    lines += [] if ios else ["", "", "def open_app():", "    options = UiAutomator2Options()",
              '    options.set_capability("appium:autoGrantPermissions", True)',
              '    options.set_capability("appium:appWaitActivity", "*")',
              '    options.set_capability("appium:noReset", True)',
              '    if os.environ.get("TB_APP"):',
              '        options.set_capability("appium:app", os.environ["TB_APP"])',
              "    else:",
              '        options.set_capability("appium:appPackage", APP_PACKAGE)',
              '    if os.environ.get("TB_UDID"):',
              '        options.set_capability("appium:udid", os.environ["TB_UDID"])',
              '    return webdriver.Remote(os.environ.get("TB_APPIUM", "http://127.0.0.1:4723"), options=options)']
    lines += ["", "", "def find(driver, by, selector, index=1, timeout=TIMEOUT):",
              "    def visible():",
              "        found = [e for e in driver.find_elements(by, selector) if e.is_displayed()]",
              "        return found[index - 1] if len(found) >= index else None",
              '    return until(f"{selector} is not on the screen", visible, timeout)', "", "",
              f"def {name}():", "    driver = open_app()", "    try:"]
    if any(s.action in GESTURES for s in plan.steps) and not ios:
        at = lines.index(f"def {name}():")
        lines[at:at] = _PY_GESTURES.strip("\n").split("\n") + ["", ""]
    ind = " " * 8

    def finder(target: str) -> tuple[str, str, str]:
        loc = parse_locator(target)
        how, sel = ios_strategy(loc) if ios else android_strategy(loc, plan.app_package)
        by = {"id": "ID", "-android uiautomator": "ANDROID_UIAUTOMATOR", "accessibility id": "ACCESSIBILITY_ID",
              "-ios predicate string": "IOS_PREDICATE", "-ios class chain": "IOS_CLASS_CHAIN", "xpath": "XPATH"}[how]
        return f"find(driver, AppiumBy.{by}, {q(sel)}, {loc.index})", by, sel

    for i, s in enumerate(plan.steps, 1):
        a = s.action
        if s.target and a not in ("scroll_to", "request"):
            F, by, sel = finder(s.target)
        if ios and a in _IOS_PY:
            body = _IOS_PY[a](s, F if s.target and a not in ("scroll_to",) else "", finder)
        elif a == "swipe":
            body = [f"swipe(driver, {q(s.value)}" + (f", {F})" if s.target else ")")]
        elif a == "long_press":
            body = [f'driver.execute_script("mobile: longClickGesture", {{"elementId": {F}.id, '
                    f'"duration": {int(float(s.value or 1) * 1000)}}})']
        elif a == "double_tap":
            body = [f'driver.execute_script("mobile: doubleClickGesture", {{"elementId": {F}.id}})']
        elif a == "drag":
            body = [f"drop = {finder(s.value)[0]}.rect",
                    f'driver.execute_script("mobile: dragGesture", {{"elementId": {F}.id, '
                    '"endX": drop["x"] + drop["width"] // 2, "endY": drop["y"] + drop["height"] // 2})']
        elif a == "pinch":
            where = f'{{"elementId": {F}.id}}' if s.target else "screen_area(driver)"
            body = [f'driver.execute_script("mobile: {"pinchOpenGesture" if s.value == "out" else "pinchCloseGesture"}", '
                    f'{{**{where}, "percent": 0.75}})']
        elif a == "tap":
            body = [f"{F}.click()"]
        elif a == "type":
            body = [f"element = {F}", "element.clear()", f"element.send_keys({_py_value(s)})"]
        elif a == "check" and s.value:
            body = [f"expected = {q(s.value)}",
                    f"until({q(s.target + ' did not show the expected text')}, lambda: {F}.text.strip() == expected)"]
        elif a == "check":
            body = [F]
        elif a == "check_not_shown":
            body = [f'until({q(s.target + " is still on the screen")}, lambda: not [e for e in driver.find_elements('
                    f"AppiumBy.{by}, {q(sel)}) if e.is_displayed()], timeout=3)"]
        elif a == "scroll_to":
            ui = ("new UiScrollable(new UiSelector().scrollable(true)).scrollIntoView(new UiSelector().text("
                  + json.dumps(s.target) + "))")
            body = [f"driver.find_element(AppiumBy.ANDROID_UIAUTOMATOR, {q(ui)})"]
        elif a == "back":
            body = ["driver.back()"]
        elif a == "hide_keyboard":
            body = ["try:", "    driver.hide_keyboard()", "except Exception:",
                    "    pass  # the keyboard was not open"]
        elif a == "wait":
            body = [f"time.sleep({float(s.value or 0)})"]
        else:
            body = [f"raise NotImplementedError({q(a)})"]
        lines += _py_step_lines(i, s, body, ind)
    lines += ["    finally:", "        driver.quit()", "", "",
              'if __name__ == "__main__":', f"    {name}()", '    print("PASSED")', ""]
    return "\n".join(lines)


def _api_py(plan: Plan, name: str) -> str:
    head = _header(plan, [f"Run:  python {name}.py    (or: python -m pytest {name}.py). Needs no extra packages.",
                          "TB_BASE_URL changes the API address."], "#")
    lines = ['"""' + head[0][2:]] + [x[2:] if x.startswith("# ") else "" for x in head[1:]] + ['"""']
    lines += ["import json", "import os", "import re", "import time", "import urllib.error", "import urllib.request",
              "from urllib.parse import urljoin", "",
              f"BASE_URL = os.environ.get(\"TB_BASE_URL\", {q(plan.url)})",
              f"HEADERS = {json.dumps(plan.headers, ensure_ascii=False)}",
              "TIMEOUT = 10", "saved = {}       # values saved by earlier steps: {{name}}", ""]
    lines += _PY_COMMON.strip("\n").split("\n")
    lines += ["", "", "def fill(text):",
              '    """{{name}} = a saved value, {{env:NAME}} = a secret from the environment."""',
              "    def sub(m):",
              "        if m.group(1):",
              "            return secret(m.group(2))",
              "        if m.group(2) not in saved:",
              '            raise AssertionError(f"{{{{{m.group(2)}}}}} has no value yet")',
              "        return saved[m.group(2)]",
              '    return re.sub(r"\\{\\{\\s*(env:)?([A-Za-z_][A-Za-z0-9_]*)\\s*\\}\\}", sub, text or "")',
              "", "", "def send(method, path, body=None, headers=None):",
              '    url = fill(path) if re.match(r"^https?://", path) else urljoin(BASE_URL, fill(path).lstrip("/"))',
              "    sent = {k: fill(v) for k, v in {**HEADERS, **(headers or {})}.items()}",
              '    data = fill(body).encode("utf-8") if body else None',
              "    if data:",
              '        sent.setdefault("Content-Type", "application/json")',
              '    sent.setdefault("Accept", "application/json")',
              "    request = urllib.request.Request(url, data=data, method=method, headers=sent)",
              "    start = time.monotonic()", "    try:",
              "        with urllib.request.urlopen(request, timeout=30) as r:",
              "            status, answer_headers, raw = r.status, dict(r.headers.items()), r.read()",
              "    except urllib.error.HTTPError as e:",
              "        status, answer_headers, raw = e.code, dict(e.headers.items()), e.read()",
              '    text = raw.decode("utf-8", errors="replace")', "    try:",
              "        parsed = json.loads(text) if text.strip() else None", "    except ValueError:",
              "        parsed = None",
              '    return {"status": status, "headers": answer_headers, "json": parsed,',
              '            "ms": round((time.monotonic() - start) * 1000)}', "", "",
              "def lookup(data, path):",
              '    """items[0].name, items.length ... (the same paths as in Test Buddy)."""',
              '    parts = [int(t[1:-1]) if t.startswith("[") else (int(t) if t.isdigit() else t)',
              '             for t in re.findall(r"[^.\\[\\]]+|\\[-?\\d+\\]", path.strip().lstrip("$").lstrip("."))]',
              "    cur = data", "    for i, part in enumerate(parts):",
              "        if isinstance(cur, list) and isinstance(part, int) and -len(cur) <= part < len(cur):",
              "            cur = cur[part]", "        elif isinstance(cur, dict) and str(part) in cur:",
              "            cur = cur[str(part)]",
              '        elif i == len(parts) - 1 and part == "length" and isinstance(cur, (list, str, dict)):',
              "            return len(cur)", "        else:", "            raise KeyError(path)", "    return cur",
              "", "", "def value_of(answer, target):",
              '    kind, _, path = target.partition("=")', '    if kind == "header":',
              "        for k, v in answer[\"headers\"].items():", "            if k.lower() == path.lower():",
              "                return v", "        raise KeyError(path)",
              '    value = lookup(answer["json"], path)',
              '    return value if isinstance(value, str) else json.dumps(value, ensure_ascii=False, '
              'separators=(",", ":"))', "", "",
              "def has(answer, target):", "    try:", "        value_of(answer, target)", "        return True",
              "    except (KeyError, TypeError):", "        return False", "", "",
              f"def {name}():", "    answer = None"]
    ind = " " * 4
    for i, s in enumerate(plan.steps, 1):
        a = s.action
        if a == "request":
            args = [q(s.method), q(s.path)]
            if s.value:
                args.append(q(s.value))
            if s.headers:
                args.append(("" if s.value else "None, ") + "headers=" + json.dumps(s.headers, ensure_ascii=False))
            body = [f"answer = send({', '.join(args)})"]
        elif a == "check_status":
            v = s.value.strip().lower()
            test = (f'str(answer["status"]).startswith({q(v[0])})' if v.endswith("xx")
                    else f'answer["status"] == {int(v)}')
            body = [f'assert {test}, f"status {{answer[\'status\']}}, expected {v}"']
        elif a == "check" and s.value:
            body = [f"expected = fill({q(s.value)})",
                    f"assert value_of(answer, {q(s.target)}) == expected, "
                    f"{q(s.target + ' is ')} + repr(value_of(answer, {q(s.target)}))"]
        elif a == "check":
            body = [f'assert has(answer, {q(s.target)}), {q("the answer has no " + s.target)}']
        elif a == "check_not_shown":
            body = [f'assert not has(answer, {q(s.target)}), {q("the answer has " + s.target + ", but it should not")}']
        elif a == "save":
            body = [f"saved[{q(s.value)}] = value_of(answer, {q(s.target)})"]
        elif a == "check_time":
            body = [f'assert answer["ms"] <= {int(s.value)}, f"the answer took {{answer[\'ms\']}} ms"']
        elif a == "wait":
            body = [f"time.sleep({float(s.value or 0)})"]
        else:
            body = [f"raise NotImplementedError({q(a)})"]
        lines += _py_step_lines(i, s, body, ind)
    lines += ["", "", 'if __name__ == "__main__":', f"    {name}()", '    print("PASSED")', ""]
    return "\n".join(lines)


# ---------------------------------------------------------------------------------------------- Java (TestNG)

_JAVA_HELPERS = '''
    static final Duration TIMEOUT = Duration.ofSeconds(10);

    /** A secret from an environment variable (never written in this file). */
    static String secret(String name) {
        String value = System.getenv(name);
        if (value == null || value.isEmpty()) {
            throw new IllegalStateException("Set the environment variable " + name + " first (it holds a secret this test types).");
        }
        return value;
    }

    /** Test Buddy asks a person before this step. Here: only with TB_APPROVE_RISKY=yes (test environments only). */
    static void approve(String step, String why) {
        if (!"yes".equalsIgnoreCase(System.getenv("TB_APPROVE_RISKY"))) {
            throw new IllegalStateException("RISKY step '" + step + "' " + why + ". It was not run. Set TB_APPROVE_RISKY=yes to allow it, only in a test environment.");
        }
    }

    /** The index-th visible element (1 = first), waiting up to TIMEOUT. */
    WebElement find(By by, int index) {
        return new WebDriverWait(driver, TIMEOUT).withMessage(by + " is not on the screen").until(d -> {
            List<WebElement> shown = d.findElements(by).stream().filter(WebElement::isDisplayed).toList();
            return shown.size() >= index ? shown.get(index - 1) : null;
        });
    }

    void checkNotShown(By by) {
        new WebDriverWait(driver, Duration.ofSeconds(3)).withMessage(by + " is still on the screen")
            .until(d -> d.findElements(by).stream().noneMatch(WebElement::isDisplayed));
    }

    void checkText(By by, int index, String expected) {
        new WebDriverWait(driver, TIMEOUT).ignoring(StaleElementReferenceException.class)
            .withMessage(by + " did not show \\"" + expected + "\\"")
            .until(d -> expected.equals(shownText(find(by, index))));
    }
'''


def _java_value(step: Step) -> str:
    return f"secret({q(step.value[4:])})" if step.secret else q(step.value)


def _java_steps(plan: Plan, step_body) -> list[str]:
    out = []
    for i, s in enumerate(plan.steps, 1):
        out.append(f"        // {i}. {s.summary()}")
        why = _risky(s)
        if why:
            out.append(f"        approve({q(s.summary())}, {q(why)});        // RISKY")
        out += ["        " + x for x in step_body(s)]
    return out


def _java_header(plan: Plan, run: list[str]) -> list[str]:
    head = _header(plan, run, " *")
    return ["/*"] + [x.rstrip() for x in head] + [" */"]


def _selenium_java(plan: Plan, cls: str) -> str:
    keys = {"enter": "ENTER", "tab": "TAB", "escape": "ESCAPE", "backspace": "BACK_SPACE", "space": "SPACE"}

    def by(target: str) -> tuple[str, int]:
        kind, sel, idx = _se_selector(target)
        return (f"By.cssSelector({q(sel)})" if kind == "CSS_SELECTOR" else f"By.xpath({q(sel)})"), idx

    def body(s: Step) -> list[str]:
        a = s.action
        if a in ("tap", "type", "check", "check_not_shown"):
            B, idx = by(s.target)
        if a == "tap":
            return [f"click(find({B}, {idx}));"]
        if a == "type":
            return [f"type(find({B}, {idx}), {_java_value(s)});"]
        if a == "check" and s.value:
            return [f"checkText({B}, {idx}, {q(s.value)});"]
        if a == "check":
            return [f"find({B}, {idx});"]
        if a == "check_not_shown":
            return [f"checkNotShown({B});"]
        if a == "scroll_to":
            B2, _ = by("text=" + s.target)
            return [f"((JavascriptExecutor) driver).executeScript(\"arguments[0].scrollIntoView({{block: 'center'}})\", "
                    f"find({B2}, 1));"]
        if a == "back":
            return ["driver.navigate().back();"]
        if a == "hide_keyboard":
            return ["// no on-screen keyboard in a desktop browser"]
        if a == "wait":
            return [f"Thread.sleep({int(float(s.value or 0) * 1000)});"]
        if a == "open":
            return [f"driver.get(new URL(new URL(driver.getCurrentUrl()), {q(s.value)}).toString());"]
        if a == "press":
            k = keys.get(s.value.lower())
            return [f"new Actions(driver).sendKeys({'Keys.' + k if k else q(s.value)}).perform();"]
        return [f"throw new UnsupportedOperationException({q(a)});"]

    lines = _java_header(plan, [
        "Run with TestNG and Selenium 4 (Maven: org.seleniumhq.selenium:selenium-java, org.testng:testng).",
        "Browser: TB_BROWSER=chrome (default), edge or firefox. TB_GRID=http://host:4444 runs it on a Selenium Grid.",
        "TB_START_URL changes the start page. TB_HEADED=1 shows the window."])
    lines += ["import java.net.URI;", "import java.net.URL;", "import java.time.Duration;", "import java.util.List;",
              "import java.util.Map;", "", "import org.openqa.selenium.By;", "import org.openqa.selenium.Dimension;",
              "import org.openqa.selenium.JavascriptExecutor;", "import org.openqa.selenium.Keys;",
              "import org.openqa.selenium.StaleElementReferenceException;", "import org.openqa.selenium.WebDriver;",
              "import org.openqa.selenium.WebElement;", "import org.openqa.selenium.chrome.ChromeDriver;",
              "import org.openqa.selenium.chrome.ChromeOptions;", "import org.openqa.selenium.edge.EdgeDriver;",
              "import org.openqa.selenium.edge.EdgeOptions;", "import org.openqa.selenium.firefox.FirefoxDriver;",
              "import org.openqa.selenium.firefox.FirefoxOptions;", "import org.openqa.selenium.interactions.Actions;",
              "import org.openqa.selenium.remote.AbstractDriverOptions;",
              "import org.openqa.selenium.remote.RemoteWebDriver;", "import org.openqa.selenium.support.ui.WebDriverWait;",
              "import org.testng.annotations.AfterMethod;", "import org.testng.annotations.BeforeMethod;",
              "import org.testng.annotations.Test;", "",
              f"public class {cls} {{", "",
              f"    static final String START_URL = System.getenv().getOrDefault(\"TB_START_URL\", {q(plan.url)});",
              "    WebDriver driver;"]
    lines += _JAVA_HELPERS.rstrip("\n").split("\n")
    lines += ["", "    static String shownText(WebElement e) {",
              "        String tag = e.getTagName().toLowerCase();",
              "        if (tag.equals(\"input\") || tag.equals(\"textarea\") || tag.equals(\"select\")) {",
              "            String v = e.getAttribute(\"value\");", "            return v == null ? \"\" : v;", "        }",
              "        return String.join(\" \", e.getText().trim().split(\"\\\\s+\"));", "    }", "",
              "    void click(WebElement e) {",
              "        ((JavascriptExecutor) driver).executeScript(\"arguments[0].scrollIntoView({block: 'center'})\", e);",
              "        e.click();", "    }", "",
              "    void type(WebElement e, String text) {", "        e.clear();", "        e.sendKeys(text);", "    }", "",
              "    @BeforeMethod", "    public void openBrowser() throws Exception {",
              "        String name = System.getenv().getOrDefault(\"TB_BROWSER\", \"chrome\");",
              "        boolean headless = System.getenv(\"TB_HEADED\") == null;",
              "        AbstractDriverOptions<?> options;",
              "        if (name.equals(\"firefox\")) {", "            FirefoxOptions o = new FirefoxOptions();",
              "            if (headless) o.addArguments(\"-headless\");", "            options = o;",
              "        } else if (name.equals(\"edge\")) {", "            EdgeOptions o = new EdgeOptions();",
              "            if (headless) o.addArguments(\"--headless=new\");", "            options = o;",
              "        } else {", "            ChromeOptions o = new ChromeOptions();",
              "            // Chrome's breached-password check can stop the page taking clicks after a login. Off only in",
              "            // the temporary profile of this test browser, never in your own Chrome.",
              "            o.setExperimentalOption(\"prefs\", Map.of(\"profile.password_manager_leak_detection\", false));",
              "            if (headless) o.addArguments(\"--headless=new\");", "            options = o;", "        }",
              "        String grid = System.getenv(\"TB_GRID\");",
              "        if (grid != null && !grid.isEmpty()) {",
              "            driver = new RemoteWebDriver(URI.create(grid).toURL(), options);",
              "        } else if (name.equals(\"firefox\")) {", "            driver = new FirefoxDriver((FirefoxOptions) options);",
              "        } else if (name.equals(\"edge\")) {", "            driver = new EdgeDriver((EdgeOptions) options);",
              "        } else {", "            driver = new ChromeDriver((ChromeOptions) options);", "        }",
              "        driver.manage().window().setSize(new Dimension(1280, 920));",
              "        driver.get(START_URL);", "    }", "",
              "    @AfterMethod(alwaysRun = true)", "    public void closeBrowser() {",
              "        if (driver != null) driver.quit();", "    }", "",
              "    @Test", f"    public void {_java_method(plan)}() throws Exception {{"]
    lines += _java_steps(plan, body)
    lines += ["    }", "}", ""]
    return "\n".join(lines)


def _java_method(plan: Plan) -> str:
    words = re.findall(r"[A-Za-z0-9]+", plan.name) or ["plan"]
    name = words[0].lower() + "".join(w[:1].upper() + w[1:].lower() for w in words[1:])
    return name if name[0].isalpha() else "test" + name


_PY_GESTURES = '''
def screen_area(driver):
    """The middle of the screen, away from the status bar and the navigation buttons."""
    size = driver.get_window_size()
    w, h = size["width"], size["height"]
    return {"left": w // 10, "top": h // 5, "width": w * 8 // 10, "height": h * 3 // 5}


def swipe(driver, direction, element=None):
    """Swipe the way the finger moves ("up" shows what is further down), on the element or the screen."""
    from selenium.webdriver.common.actions import interaction
    from selenium.webdriver.common.actions.action_builder import ActionBuilder
    from selenium.webdriver.common.actions.pointer_input import PointerInput
    if element is not None:
        r = element.rect
        area = {"left": r["x"], "top": r["y"], "width": r["width"], "height": r["height"]}
    else:
        area = screen_area(driver)
    cx, cy = area["left"] + area["width"] // 2, area["top"] + area["height"] // 2
    dx, dy = int(area["width"] * 0.35), int(area["height"] * 0.35)
    x1, y1, x2, y2 = {"up": (cx, cy + dy, cx, cy - dy), "down": (cx, cy - dy, cx, cy + dy),
                      "left": (cx + dx, cy, cx - dx, cy), "right": (cx - dx, cy, cx + dx, cy)}[direction]
    actions = ActionBuilder(driver, mouse=PointerInput(interaction.POINTER_TOUCH, "finger"))
    actions.pointer_action.move_to_location(x1, y1).pointer_down().pause(0.1)
    actions.pointer_action.move_to_location(x2, y2).pause(0.1).release()
    actions.perform()
'''

_JAVA_GESTURES = '''
    Map<String, Object> screenArea() {
        Dimension size = driver.manage().window().getSize();
        int w = size.getWidth(), h = size.getHeight();
        return new HashMap<>(Map.of("left", w / 10, "top", h / 5, "width", w * 8 / 10, "height", h * 3 / 5));
    }

    /** Swipe the way the finger moves ("up" shows what is further down), on the element or the screen. */
    void swipe(String direction, WebElement element) {
        int left, top, width, height;
        if (element != null) {
            Rectangle r = element.getRect();
            left = r.getX(); top = r.getY(); width = r.getWidth(); height = r.getHeight();
        } else {
            Map<String, Object> a = screenArea();
            left = (int) a.get("left"); top = (int) a.get("top"); width = (int) a.get("width"); height = (int) a.get("height");
        }
        int cx = left + width / 2, cy = top + height / 2, dx = (int) (width * 0.35), dy = (int) (height * 0.35);
        int[] p = switch (direction) {
            case "up" -> new int[] {cx, cy + dy, cx, cy - dy};
            case "down" -> new int[] {cx, cy - dy, cx, cy + dy};
            case "left" -> new int[] {cx + dx, cy, cx - dx, cy};
            default -> new int[] {cx - dx, cy, cx + dx, cy};
        };
        PointerInput finger = new PointerInput(PointerInput.Kind.TOUCH, "finger");
        Sequence move = new Sequence(finger, 0)
            .addAction(finger.createPointerMove(Duration.ZERO, PointerInput.Origin.viewport(), p[0], p[1]))
            .addAction(finger.createPointerDown(PointerInput.MouseButton.LEFT.asArg()))
            .addAction(new Pause(finger, Duration.ofMillis(100)))
            .addAction(finger.createPointerMove(Duration.ofMillis(450), PointerInput.Origin.viewport(), p[2], p[3]))
            .addAction(new Pause(finger, Duration.ofMillis(100)))
            .addAction(finger.createPointerUp(PointerInput.MouseButton.LEFT.asArg()));
        driver.perform(List.of(move));
    }

    /** The element's id for "mobile:" gestures (Appium java-client 11 elements are not RemoteWebElements). */
    String idOf(WebElement e) {
        try {
            return (String) e.getClass().getMethod("getId").invoke(e);
        } catch (ReflectiveOperationException ex) {
            throw new IllegalStateException("Cannot read the element id of " + e, ex);
        }
    }
'''


def _appium_java(plan: Plan, cls: str, ios: bool = False) -> str:
    def by(target: str) -> tuple[str, int]:
        loc = parse_locator(target)
        how, sel = ios_strategy(loc) if ios else android_strategy(loc, plan.app_package)
        fn = {"id": "id", "-android uiautomator": "androidUIAutomator", "accessibility id": "accessibilityId",
              "-ios predicate string": "iOSNsPredicateString", "-ios class chain": "iOSClassChain",
              "xpath": "xpath"}[how]
        return f"AppiumBy.{fn}({q(sel)})", loc.index

    def body(s: Step) -> list[str]:
        a = s.action
        if s.target and a != "scroll_to":
            B, idx = by(s.target)
        if ios and a in _IOS_JAVA:
            code = _IOS_JAVA[a](s, f"find({B}, {idx})" if s.target and a != "scroll_to" else "", by)
            return code if len(code) == 1 else ["{"] + ["    " + c for c in code] + ["}"]   # own variables
        if a == "swipe":
            return [f"swipe({q(s.value)}, " + (f"find({B}, {idx}));" if s.target else "null);")]
        if a == "long_press":
            return [f'driver.executeScript("mobile: longClickGesture", Map.of("elementId", idOf(find({B}, {idx})), '
                    f'"duration", {int(float(s.value or 1) * 1000)}));']
        if a == "double_tap":
            return [f'driver.executeScript("mobile: doubleClickGesture", Map.of("elementId", idOf(find({B}, {idx}))));']
        if a == "drag":
            B2, idx2 = by(s.value)
            return [f"Rectangle drop = find({B2}, {idx2}).getRect();",
                    f'driver.executeScript("mobile: dragGesture", Map.of("elementId", idOf(find({B}, {idx})), '
                    '"endX", drop.getX() + drop.getWidth() / 2, "endY", drop.getY() + drop.getHeight() / 2));']
        if a == "pinch":
            name = "pinchOpenGesture" if s.value == "out" else "pinchCloseGesture"
            where = (f'new HashMap<>(Map.of("elementId", idOf(find({B}, {idx}))))' if s.target else "screenArea()")
            return ["{", f"    Map<String, Object> args = {where};", '    args.put("percent", 0.75);',
                    f'    driver.executeScript("mobile: {name}", args);', "}"]
        if a == "tap":
            return [f"find({B}, {idx}).click();"]
        if a == "type":
            return [f"type(find({B}, {idx}), {_java_value(s)});"]
        if a == "check" and s.value:
            return [f"checkText({B}, {idx}, {q(s.value)});"]
        if a == "check":
            return [f"find({B}, {idx});"]
        if a == "check_not_shown":
            return [f"checkNotShown({B});"]
        if a == "scroll_to":
            ui = ("new UiScrollable(new UiSelector().scrollable(true)).scrollIntoView(new UiSelector().text("
                  + json.dumps(s.target) + "))")
            return [f"driver.findElement(AppiumBy.androidUIAutomator({q(ui)}));"]
        if a == "back":
            return ["driver.navigate().back();"]
        if a == "hide_keyboard":
            return ["try {", "    driver.hideKeyboard();", "} catch (WebDriverException e) {",
                    "    // the keyboard was not open", "}"]
        if a == "wait":
            return [f"Thread.sleep({int(float(s.value or 0) * 1000)});"]
        return [f"throw new UnsupportedOperationException({q(a)});"]

    lines = _java_header(plan, [
        "Run with TestNG and Appium (Maven: io.appium:java-client, checked with 11.1; org.testng:testng), with an Appium",
        "server running (appium) and an emulator or phone connected. TB_APPIUM (default http://127.0.0.1:4723),",
        "TB_UDID (a device id) and TB_APP (an .apk to install) can be set."] if not ios else [
        "Run with TestNG and Appium (Maven: io.appium:java-client, checked with 11.1; org.testng:testng) on a Mac with",
        "Xcode and Appium's XCUITest driver (appium driver install xcuitest), Appium running. TB_APPIUM (default",
        "http://127.0.0.1:4723), TB_IOS_DEVICE (simulator name, default iPhone 16), TB_IOS_VERSION, TB_UDID (a real",
        "iPhone or simulator id) and TB_APP (a .app or .ipa to install) can be set."])
    gestures = any(s.action in GESTURES for s in plan.steps) and not ios
    maps = ios and any(s.action in GESTURES or s.action == "scroll_to" for s in plan.steps)
    lines += ["import java.net.URI;", "import java.time.Duration;", "import java.util.List;"]
    lines += ["import java.util.HashMap;", "import java.util.Map;"] if gestures or maps else []
    lines += ["", "import io.appium.java_client.AppiumBy;", "import io.appium.java_client.ios.IOSDriver;",
              "import io.appium.java_client.ios.options.XCUITestOptions;", ""] if ios else [
              "", "import io.appium.java_client.AppiumBy;", "import io.appium.java_client.android.AndroidDriver;",
              "import io.appium.java_client.android.options.UiAutomator2Options;", ""]
    lines += ["import org.openqa.selenium.Rectangle;"] if ios and any(s.action == "drag" for s in plan.steps) else []
    lines += ["import org.openqa.selenium.Dimension;", "import org.openqa.selenium.Rectangle;",
              "import org.openqa.selenium.interactions.Pause;", "import org.openqa.selenium.interactions.PointerInput;",
              "import org.openqa.selenium.interactions.Sequence;"] if gestures else []
    lines += ["import org.openqa.selenium.By;", "import org.openqa.selenium.StaleElementReferenceException;",
              "import org.openqa.selenium.WebDriverException;", "import org.openqa.selenium.WebElement;",
              "import org.openqa.selenium.support.ui.WebDriverWait;", "",
              "import org.testng.annotations.AfterMethod;", "import org.testng.annotations.BeforeMethod;",
              "import org.testng.annotations.Test;", "",
              f"public class {cls} {{", "",
              f"    static final String {'BUNDLE_ID' if ios else 'APP_PACKAGE'} = {q(plan.app_package)};",
              "    IOSDriver driver;" if ios else "    AndroidDriver driver;"]
    lines += _JAVA_HELPERS.rstrip("\n").split("\n")
    if gestures:
        lines += _JAVA_GESTURES.rstrip("\n").split("\n")
    if ios and any(s.action in GESTURES for s in plan.steps):
        lines += _JAVA_IOS_ID.rstrip("\n").split("\n")
    lines += ["", "    static String shownText(WebElement e) {",
              "        String t = e.getText();" if ios else "        return e.getText().trim();"]
    lines += ["        if (t == null || t.isEmpty()) t = e.getAttribute(\"value\");  // text fields show their value",
              "        return t == null ? \"\" : t.trim();"] if ios else []
    lines += ["    }", "",
              "    void type(WebElement e, String text) {", "        e.clear();", "        e.sendKeys(text);", "    }", ""]
    if ios:
        lines += ["    @BeforeMethod", "    public void openApp() throws Exception {",
                  "        XCUITestOptions options = new XCUITestOptions()",
                  "            .setDeviceName(System.getenv().getOrDefault(\"TB_IOS_DEVICE\", \"iPhone 16\"))",
                  "            .setWdaLaunchTimeout(Duration.ofMinutes(4))",
                  "            .setNoReset(true);",
                  "        String version = System.getenv(\"TB_IOS_VERSION\");",
                  "        if (version != null && !version.isEmpty()) options.setPlatformVersion(version);",
                  "        String app = System.getenv(\"TB_APP\");",
                  "        if (app != null && !app.isEmpty()) options.setApp(app); else options.setBundleId(BUNDLE_ID);",
                  "        String udid = System.getenv(\"TB_UDID\");",
                  "        if (udid != null && !udid.isEmpty()) options.setUdid(udid);",
                  "        String server = System.getenv().getOrDefault(\"TB_APPIUM\", \"http://127.0.0.1:4723\");",
                  "        driver = new IOSDriver(URI.create(server).toURL(), options);", "    }", "",
                  "    @AfterMethod(alwaysRun = true)", "    public void closeApp() {",
                  "        if (driver != null) driver.quit();", "    }", "",
                  "    @Test", f"    public void {_java_method(plan)}() throws Exception {{"]
        lines += _java_steps(plan, body)
        lines += ["    }", "}", ""]
        return "\n".join(lines)
    lines += ["    @BeforeMethod", "    public void openApp() throws Exception {",
              "        UiAutomator2Options options = new UiAutomator2Options()",
              "            .autoGrantPermissions()",
              "            .setAppWaitActivity(\"*\")",
              "            .setNoReset(true);",
              "        String app = System.getenv(\"TB_APP\");",
              "        if (app != null && !app.isEmpty()) options.setApp(app); else options.setAppPackage(APP_PACKAGE);",
              "        String udid = System.getenv(\"TB_UDID\");",
              "        if (udid != null && !udid.isEmpty()) options.setUdid(udid);",
              "        String server = System.getenv().getOrDefault(\"TB_APPIUM\", \"http://127.0.0.1:4723\");",
              "        driver = new AndroidDriver(URI.create(server).toURL(), options);", "    }", "",
              "    @AfterMethod(alwaysRun = true)", "    public void closeApp() {",
              "        if (driver != null) driver.quit();", "    }", "",
              "    @Test", f"    public void {_java_method(plan)}() throws Exception {{"]
    lines += _java_steps(plan, body)
    lines += ["    }", "}", ""]
    return "\n".join(lines)


# ---------------------------------------------------------------------------------------------- iPhone (XCUITest)
# Steps that differ on iPhones. XCUITest's own "mobile:" commands; positions are points. Each returns code lines.

_BACK_CHAIN = "**/XCUIElementTypeNavigationBar/XCUIElementTypeButton[1]"


def _ios_text_predicate(text: str) -> str:
    v = predicate_string(text)
    return f"label == {v} OR value == {v}"


_IOS_PY = {
    "swipe": lambda s, F, finder: [f'driver.execute_script("mobile: swipe", {{"direction": {q(s.value)}'
                                   + (f', "elementId": {F}.id}})' if F else "})")],
    "long_press": lambda s, F, finder: [f'driver.execute_script("mobile: touchAndHold", {{"elementId": {F}.id, '
                                        f'"duration": {float(s.value or 1)}}})'],
    "double_tap": lambda s, F, finder: [f'driver.execute_script("mobile: doubleTap", {{"elementId": {F}.id}})'],
    "drag": lambda s, F, finder: [f"start, drop = {F}.rect, {finder(s.value)[0]}.rect",
                                  'driver.execute_script("mobile: dragFromToForDuration", {'
                                  '"fromX": start["x"] + start["width"] / 2, "fromY": start["y"] + start["height"] / 2, '
                                  '"toX": drop["x"] + drop["width"] / 2, "toY": drop["y"] + drop["height"] / 2, '
                                  '"duration": 1.0})'],
    "pinch": lambda s, F, finder: [f'driver.execute_script("mobile: pinch", {{'
                                   + ('"scale": 2.0, "velocity": 1.0' if s.value == "out" else
                                      '"scale": 0.5, "velocity": -1.0')
                                   + (f', "elementId": {F}.id}})' if F else "})")],
    "scroll_to": lambda s, F, finder: [f'driver.execute_script("mobile: scroll", {{"predicateString": '
                                       f'{q(_ios_text_predicate(s.target))}, "toVisible": True}})'],
    "back": lambda s, F, finder: [f"bar = driver.find_elements(AppiumBy.IOS_CLASS_CHAIN, {q(_BACK_CHAIN)})",
                                  "if bar:", "    bar[0].click()  # the navigation bar's back button",
                                  "else:", "    driver.back()"],
    "check": lambda s, F, finder: ([f"expected = {q(s.value)}",
                                    f"until({q(s.target + ' did not show the expected text')}, "
                                    f"lambda: ({F}.text or {F}.get_attribute('value') or '').strip() == expected)"]
                                   if s.value else [F]),
}

_JAVA_IOS_ID = '''
    /** The element's id for "mobile:" gestures (Appium java-client 11 elements are not RemoteWebElements). */
    String idOf(WebElement e) {
        try {
            return (String) e.getClass().getMethod("getId").invoke(e);
        } catch (ReflectiveOperationException ex) {
            throw new IllegalStateException("Cannot read the element id of " + e, ex);
        }
    }
'''


def _java_args(pairs: list[str]) -> str:
    return "Map.of(" + ", ".join(pairs) + ")"


_IOS_JAVA = {
    "swipe": lambda s, F, by: [f'driver.executeScript("mobile: swipe", '
                               + _java_args([f'"direction", {q(s.value)}'] + ([f'"elementId", idOf({F})'] if F else []))
                               + ");"],
    "long_press": lambda s, F, by: [f'driver.executeScript("mobile: touchAndHold", '
                                    + _java_args([f'"elementId", idOf({F})', f'"duration", {float(s.value or 1)}'])
                                    + ");"],
    "double_tap": lambda s, F, by: [f'driver.executeScript("mobile: doubleTap", '
                                    + _java_args([f'"elementId", idOf({F})']) + ");"],
    "drag": lambda s, F, by: [f"Rectangle start = {F}.getRect();",
                              "Rectangle drop = find({}, {}).getRect();".format(*by(s.value)),
                              'driver.executeScript("mobile: dragFromToForDuration", Map.of('
                              '"fromX", start.getX() + start.getWidth() / 2.0, "fromY", start.getY() + start.getHeight() / 2.0, '
                              '"toX", drop.getX() + drop.getWidth() / 2.0, "toY", drop.getY() + drop.getHeight() / 2.0, '
                              '"duration", 1.0));'],
    "pinch": lambda s, F, by: [f'driver.executeScript("mobile: pinch", '
                               + _java_args((['"scale", 2.0', '"velocity", 1.0'] if s.value == "out" else
                                             ['"scale", 0.5', '"velocity", -1.0'])
                                            + ([f'"elementId", idOf({F})'] if F else [])) + ");"],
    "scroll_to": lambda s, F, by: [f'driver.executeScript("mobile: scroll", Map.of("predicateString", '
                                   f'{q(_ios_text_predicate(s.target))}, "toVisible", true));'],
    "back": lambda s, F, by: [f"List<WebElement> bar = driver.findElements(AppiumBy.iOSClassChain({q(_BACK_CHAIN)}));",
                              "if (!bar.isEmpty()) bar.get(0).click();  // the navigation bar's back button",
                              "else driver.navigate().back();"],
}
