"""Stage 12: accessibility, page speed and API load checks.

The rules are tested on their own (values, the test-server rule, Android rules on hand-written screens). The
website checks run axe-core in a real browser on the demo shop, which has one real accessibility problem; the load
test sends real requests to the demo API on this computer."""
import contextlib
import io
import os
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

from testbuddy import demo_site, quality
from testbuddy.bugreport import bug_report
from testbuddy.doctor import selenium_check, web_check
from testbuddy.drivers import driver_for
from testbuddy.drivers.fake import FakeDriver
from testbuddy.export import ExportError, export_plan
from testbuddy.plan import PlanError, plan_from_dict
from testbuddy.report import write_report
from testbuddy.runner import FAILED, PASSED, run_plan

BROWSER = web_check()["ok"] is True
CHROME = selenium_check()["ok"] is True and "Chrome" in selenium_check()["detail"]


def node(cls, x1, y1, x2, y2, **attrs):
    extra = " ".join(f'{k.replace("_", "-")}="{v}"' for k, v in attrs.items())
    return f'<node class="{cls}" bounds="[{x1},{y1}][{x2},{y2}]" {extra}/>'


def screen(*nodes):
    return "<hierarchy>" + "".join(nodes) + "</hierarchy>"


def problems(body):
    try:
        plan_from_dict(body)
    except PlanError as e:
        return str(e)
    return ""


WEB = {"name": "W", "platform": "web", "app": {"url": "http://127.0.0.1:1/"}}
API = {"name": "A", "platform": "api", "app": {"url": "http://127.0.0.1:1/api/"}}
APP = {"name": "M", "app": {"package": "com.example.shop"}}


class ValueTests(unittest.TestCase):
    def test_accessibility_value(self):
        self.assertEqual(quality.parse_a11y_value(""), ("serious", set()))
        self.assertEqual(quality.parse_a11y_value("moderate ignore:color-contrast,region"),
                         ("moderate", {"color-contrast", "region"}))
        self.assertEqual(quality.parse_a11y_value("ignore:a, b critical"), ("critical", {"a", "b"}))
        with self.assertRaises(quality.QualityError):
            quality.parse_a11y_value("very bad")

    def test_speed_value(self):
        self.assertEqual(quality.parse_speed_value("load<3000 cls<0.1 lcp<=2500"),
                         {"load": 3000, "cls": 0.1, "lcp": 2500})
        for bad in ("", "load>3000", "speed<3", "load<fast"):
            with self.assertRaises(quality.QualityError, msg=bad):
                quality.parse_speed_value(bad)

    def test_load_value(self):
        self.assertEqual(quality.parse_load_value(""), {"requests": 20, "at_once": 5, "errors": 0, "limits": {}})
        spec = quality.parse_load_value("requests=100 at_once=10 errors=2 p95<800 avg<300")
        self.assertEqual((spec["requests"], spec["at_once"], spec["errors"]), (100, 10, 2))
        self.assertEqual(spec["limits"], {"p95": 800, "avg": 300})
        for bad in ("requests=0", "requests=501", "at_once=11", "at_once=0", "p99<5", "lcp<100"):
            with self.assertRaises(quality.QualityError, msg=bad):
                quality.parse_load_value(bad)

    def test_load_tests_only_go_to_test_servers(self):
        ok = ["http://localhost:8000/", "http://127.0.0.1/api", "http://[::1]:5000/", "https://shop.test/",
              "https://api.localhost/", "https://staging.example.com/", "https://qa-api.example.com/",
              "https://api.dev.example.com/", "https://uat2.shop.example.co.uk/"]
        for url in ok:
            self.assertIsNone(quality.load_target_problem(url), url)
        refused = ["https://example.com/", "https://dev.to/", "https://test.com/", "https://www.google.com/",
                   "http://8.8.8.8/", "https://contest.example.com/", "https://devices.example.com/", "nohost"]
        for url in refused:
            self.assertIsNotNone(quality.load_target_problem(url), url)
        self.assertIsNone(quality.load_target_problem("https://perf.example.com/", "other.com, perf.example.com"))
        self.assertIn("Never load-test", quality.load_target_problem("https://example.com/"))

    def test_judge_level_and_ignore(self):
        issues = [{"rule": "a", "impact": "critical"}, {"rule": "b", "impact": "serious"},
                  {"rule": "c", "impact": "moderate"}, {"rule": "d", "impact": None}]
        failing, other = quality.judge(issues, "serious", {"a"})
        self.assertEqual([i["rule"] for i in failing], ["b"])
        self.assertEqual([i["rule"] for i in other], ["c", "d"])
        self.assertEqual(len(quality.judge(issues, "minor", set())[0]), 4)

    def test_wcag_names(self):
        self.assertEqual(quality._wcag(["wcag2aa", "wcag143"]), "WCAG 1.4.3 (AA)")
        self.assertEqual(quality._wcag(["wcag2a", "wcag412"]), "WCAG 4.1.2 (A)")
        self.assertEqual(quality._wcag(["wcag21aa", "wcag1410"]), "WCAG 1.4.10 (AA)")
        self.assertEqual(quality._wcag(["best-practice"]), "best practice")

    def test_typed_values_are_hidden_in_reported_html(self):
        html = '<input type="password" value="hunter2" id="pw"><input value=\'x\'>'
        out = quality._SECRET_HTML.sub(r'\1"…"', html)
        self.assertNotIn("hunter2", out)
        self.assertIn('id="pw"', out)

    def test_load_numbers(self):
        samples = [(200, float(ms)) for ms in range(1, 101)] + [(500, 5.0), (None, 9.0)]
        s = quality.load_stats(samples, 2.0)
        self.assertEqual((s["requests"], s["errors"], s["max"], s["min"]), (102, 2, 100, 1))
        self.assertEqual(s["statuses"], {"200": 100, "500": 1, "no answer": 1})
        self.assertEqual(s["per_second"], 51.0)
        self.assertTrue(45 <= s["p50"] <= 55 and 93 <= s["p95"] <= 98, s)
        broken = quality.load_verdict(s, {"errors": 0, "limits": {"max": 50}})
        self.assertEqual(len(broken), 2)
        self.assertIn("500: 1", broken[0])
        self.assertEqual(quality.load_verdict(s, {"errors": 2, "limits": {"max": 100}}), [])

    def test_load_keeps_to_at_once(self):
        now, most, lock = [0], [0], threading.Lock()

        def send():
            with lock:
                now[0] += 1
                most[0] = max(most[0], now[0])
            time.sleep(0.02)
            with lock:
                now[0] -= 1
            return 200, 20.0
        s = quality.run_load(send, {"requests": 30, "at_once": 3})
        self.assertEqual(s["requests"], 30)
        self.assertLessEqual(most[0], 3)
        self.assertGreaterEqual(most[0], 2)


class AndroidRuleTests(unittest.TestCase):
    def rules(self, xml, density=440):
        r = quality.android_accessibility(xml, density, "com.example.shop")
        return {i["rule"]: i for i in r["issues"]}, r

    def test_good_screen_has_no_problems(self):
        xml = screen(node("android.widget.Button", 0, 0, 400, 200, clickable="true", text="Log in"),
                     node("android.widget.EditText", 0, 200, 800, 400, clickable="true", hint="Email"),
                     node("android.widget.ImageView", 0, 400, 100, 500, content_desc="Logo"))
        found, r = self.rules(xml)
        self.assertEqual(found, {})
        self.assertEqual(r["notes"], [])

    def test_each_rule(self):
        xml = screen(
            node("android.widget.ImageButton", 0, 0, 300, 300, clickable="true",
                 resource_id="com.example.shop:id/menu"),                              # no name
            node("android.widget.EditText", 0, 300, 800, 450, clickable="true"),         # no label
            node("android.widget.ImageView", 0, 500, 200, 700),                          # no description
            node("android.widget.ImageButton", 900, 0, 966, 66, clickable="true",
                 content_desc="Sort"))                                                   # 24 dp at 440 dpi
        found, _ = self.rules(xml)
        self.assertEqual(found["button-name"]["impact"], "critical")
        self.assertEqual(found["button-name"]["nodes"][0]["target"], "id=menu")
        self.assertEqual(found["field-label"]["impact"], "serious")
        self.assertEqual(found["image-description"]["impact"], "minor")
        self.assertIn("24 × 24 dp", found["target-size"]["nodes"][0]["fix"])
        self.assertEqual(list(found)[0], "button-name")                     # worst first

    def test_button_named_by_text_inside(self):
        xml = screen(node("android.view.ViewGroup", 0, 0, 1080, 200, clickable="true"),
                     node("android.widget.TextView", 20, 20, 500, 180, text="Add to cart"))
        self.assertNotIn("button-name", self.rules(xml)[0])

    def test_password_field_needs_a_hint_not_its_text(self):
        xml = screen(node("android.widget.EditText", 0, 0, 800, 200, clickable="true", password="true",
                          text="secret"))
        self.assertIn("field-label", self.rules(xml)[0])

    def test_unknown_density_skips_size_and_says_so(self):
        xml = screen(node("android.widget.Button", 0, 0, 10, 10, clickable="true", text="x"))
        found, r = self.rules(xml, density=None)
        self.assertNotIn("target-size", found)
        self.assertIn("density", r["notes"][0])


class PlanTests(unittest.TestCase):
    def test_valid_steps(self):
        for body in (dict(WEB, steps=[{"action": "check_accessibility"},
                                      {"action": "check_accessibility", "target": "css=main", "value": "minor"},
                                      {"action": "check_speed", "value": "lcp<2500"}]),
                     dict(API, steps=[{"action": "load_test", "target": "GET /products", "value": "requests=5"},
                                      {"action": "load_test", "target": "HEAD /"}]),
                     dict(APP, steps=[{"action": "check_accessibility", "value": "critical ignore:target-size"}])):
            self.assertEqual(problems(body), "", body)

    def test_wrong_steps_are_explained(self):
        cases = [
            (dict(APP, steps=[{"action": "check_speed", "value": "load<1"}]), "only for websites"),
            (dict(WEB, steps=[{"action": "check_speed"}]), "at least one limit"),
            (dict(WEB, steps=[{"action": "check_accessibility", "target": "id=x"}]), "css="),
            (dict(APP, steps=[{"action": "check_accessibility", "target": "css=x"}]), "css="),
            (dict(WEB, steps=[{"action": "check_accessibility", "value": "awful"}]), "not understood"),
            (dict(API, steps=[{"action": "load_test", "target": "POST /cart"}]), "GET or HEAD"),
            (dict(API, steps=[{"action": "load_test", "target": "GET /p", "value": "requests=9999"}]), "from 1 to 500"),
            (dict(WEB, steps=[{"action": "load_test", "target": "GET /p"}]), "only for API tests"),
            (dict(API, steps=[{"action": "check_accessibility"}]), "check_accessibility"),
        ]
        for body, words in cases:
            self.assertIn(words, problems(body), body)

    def test_summaries(self):
        p = plan_from_dict(dict(WEB, steps=[{"action": "check_accessibility", "target": "css=main", "value": "moderate"},
                                            {"action": "check_speed", "value": "load<3000"}]))
        self.assertEqual(p.steps[0].summary(), "Check accessibility (moderate or worse fails) in css=main")
        self.assertEqual(p.steps[1].summary(), "Check the page speed: load<3000")

    def test_export_leaves_checks_out_and_says_so(self):
        body = dict(WEB, steps=[{"action": "check_accessibility"}, {"action": "tap", "target": "id=go"}])
        for fmt in ("playwright-python", "selenium-java"):
            name, code = export_plan(body, fmt)
            self.assertIn("Not exported (they run only in Test Buddy): step 1", code.splitlines()[0])
            self.assertNotIn("NotImplementedError", code)
            self.assertNotIn("UnsupportedOperationException", code)
        with self.assertRaises(ExportError):
            export_plan(dict(API, steps=[{"action": "load_test", "target": "GET /"}]), "api-python")


class FakeRunTests(unittest.TestCase):
    """A full run on a fake phone: the failing check, its details, diagnosis, report and bug report."""
    APP_SCREENS = {"start": "home", "screens": {"home": {"elements": [
        {"id": "title", "text": "Products"}, {"id": "menu", "text": ""}]}}}

    def run_plan(self, value="serious"):
        plan = plan_from_dict(dict(APP, steps=[{"action": "check", "target": "id=title", "value": "Products"},
                                               {"action": "check_accessibility", "value": value}]))
        self.out = tempfile.TemporaryDirectory()
        self.addCleanup(self.out.cleanup)
        return run_plan(plan, FakeDriver(self.APP_SCREENS), self.out.name)

    def test_unnamed_button_fails_with_details(self):
        r = self.run_plan()
        self.assertEqual(r.status, FAILED)
        s = r.steps[1]
        self.assertEqual(s.details["kind"], "accessibility")
        self.assertEqual(s.details["issues"][0]["rule"], "button-name")
        self.assertIn("density is not known", s.details["notes"][0])         # the fake phone has no density
        self.assertIn("critical", s.message)
        self.assertEqual(r.diagnosis["category"], "APP_BUG")
        self.assertNotIn("fix", str(r.diagnosis["suggestions"]))              # no "accept this value" fix
        self.assertIn("## Accessibility problems", bug_report(r))
        html = write_report(r).read_text(encoding="utf-8")
        self.assertIn("Buttons must have a name", html)

    def test_ignored_rule_passes(self):
        r = self.run_plan("serious ignore:button-name")
        self.assertEqual(r.status, PASSED, r.message)
        self.assertEqual(r.steps[1].details["ignored"], ["button-name"])


@contextlib.contextmanager
def demo():
    server, url = demo_site.start()
    try:
        yield url
    finally:
        server.shutdown()
        server.server_close()


class LoadTestRunTests(unittest.TestCase):
    def go(self, url, steps):
        plan = plan_from_dict(dict(API, app={"url": url}, steps=steps))
        with tempfile.TemporaryDirectory() as out:
            r = run_plan(plan, driver_for(plan), out)
            report = write_report(r).read_text(encoding="utf-8")
            return r, report

    def test_demo_api_under_load(self):
        with demo() as url:
            r, report = self.go(url + "api/", [
                {"action": "load_test", "target": "GET /products", "value": "requests=40 at_once=5 p95<2000"},
                {"action": "load_test", "target": "GET /fail", "value": "requests=6 at_once=2"}])
        self.assertEqual(r.status, FAILED)
        ok, bad = r.steps
        self.assertEqual(ok.status, PASSED, ok.message)
        self.assertEqual((ok.details["requests"], ok.details["errors"], ok.details["statuses"]), (40, 0, {"200": 40}))
        self.assertEqual(bad.status, FAILED)
        self.assertEqual(bad.details["statuses"], {"500": 6})
        self.assertIn("6 of 6 requests failed", bad.message)
        self.assertEqual(r.diagnosis["category"], "APP_BUG")
        self.assertIn("40 requests to GET", report)
        self.assertIn("## Load test", bug_report(r))

    def test_public_site_is_refused_before_any_request(self):
        """No internet needed: example.com 'resolves' to a public address and the start-up connection is faked,
        so only the load-test refusal itself is tested (it used to fail on a slow connection)."""
        import socket
        plan = plan_from_dict(dict(API, app={"url": "https://example.com/api/"},
                                   steps=[{"action": "load_test", "target": "GET /products"}]))
        driver = driver_for(plan)

        def public_dns(host, port, *a, **kw):
            return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("93.184.216.34", port))]
        with mock.patch.object(type(driver), "sender") as sender,                 mock.patch.dict(os.environ, {"TB_LOAD_TEST_HOSTS": ""}),                 mock.patch("socket.getaddrinfo", public_dns),                 mock.patch("socket.create_connection", return_value=contextlib.nullcontext()) as connect:
            with tempfile.TemporaryDirectory() as out:
                r = run_plan(plan, driver, out)
        self.assertEqual(connect.call_args[0][0], ("93.184.216.34", 443))   # only the checked address
        sender.assert_not_called()
        self.assertEqual(r.status, FAILED)
        self.assertIn("does not look like a test server", r.steps[0].message)
        self.assertEqual(r.diagnosis["category"], "ENVIRONMENT")

    def test_secrets_are_filled_and_masked(self):
        with demo() as url, mock.patch.dict(os.environ, {"TB_S12_TOKEN": "tok-123", "TB_PLAN_VARIABLES": "TB_S12_TOKEN"}):
            r, report = self.go(url + "api/", [{"action": "load_test", "target": "GET /products?t={{env:TB_S12_TOKEN}}",
                                                "value": "requests=2 at_once=1"}])
        self.assertEqual(r.status, PASSED, r.message)
        self.assertNotIn("tok-123", r.steps[0].details["url"])
        self.assertNotIn("tok-123", report)


@unittest.skipUnless(BROWSER, "Playwright with Chromium is not installed")
class WebsiteTests(unittest.TestCase):
    ENGINE = "playwright"

    def go(self, steps):
        with demo() as url:
            plan = plan_from_dict(dict(WEB, app={"url": url}, steps=steps))
            with tempfile.TemporaryDirectory() as out:
                r = run_plan(plan, driver_for(plan, web_engine=self.ENGINE), out)
                return r, write_report(r).read_text(encoding="utf-8")

    def test_speed_then_accessibility(self):
        r, report = self.go([
            {"action": "check_speed", "value": "load<10000 cls<0.25"},
            {"action": "check_accessibility", "target": "css=main", "value": "serious"},
            {"action": "check_accessibility", "value": "serious ignore:label-content-name-mismatch"},
            {"action": "check_accessibility", "value": "serious"}])
        speed, part, ignoring, whole = r.steps
        self.assertEqual(speed.status, PASSED, speed.message)
        self.assertIsNotNone(speed.details["load"])
        self.assertEqual(speed.details["limits"], {"load": 10000, "cls": 0.25})
        self.assertEqual(part.status, PASSED, part.message)
        self.assertEqual(ignoring.status, PASSED, ignoring.message)
        self.assertGreater(whole.details["rules_passed"], 10)
        self.assertEqual(whole.status, FAILED)
        issue = whole.details["issues"][0]
        self.assertEqual((issue["rule"], issue["impact"], issue["standard"]),
                         ("label-content-name-mismatch", "serious", "WCAG 2.5.3 (A)"))
        self.assertIn("#/cart", issue["nodes"][0]["target"])
        self.assertEqual(whole.details["engine"], f"axe-core {quality.AXE_VERSION}")
        self.assertEqual(r.diagnosis["category"], "APP_BUG")
        self.assertIn("visible text as part of their accessible name", report)
        self.assertIn("Page blocked", report.replace("time the page was blocked", "Page blocked"))

    def test_speed_limit_broken(self):
        r, _ = self.go([{"action": "check_speed", "value": "load<1"}])
        self.assertEqual(r.status, FAILED)
        self.assertIn("too slow: page load took", r.steps[0].message)
        self.assertEqual(r.diagnosis["category"], "SLOW")

    def test_part_of_page_that_does_not_exist(self):
        r, _ = self.go([{"action": "check_accessibility", "target": "css=#nothing-here"}])
        self.assertEqual(r.status, FAILED)
        self.assertIn("nothing on the page matches #nothing-here", r.steps[0].message)


@unittest.skipUnless(CHROME, "Selenium with Chrome is not available")
class SeleniumWebsiteTests(WebsiteTests):
    ENGINE = "selenium"


class ExampleTests(unittest.TestCase):
    def test_examples_are_valid(self):
        folder = Path(__file__).resolve().parents[1] / "examples"
        for name in ("quality-web-shop.json", "quality-api-load.json", "quality-app-accessibility.json"):
            from testbuddy.plan import load_plan
            self.assertTrue(load_plan(folder / name).steps, name)


if __name__ == "__main__":
    unittest.main()
