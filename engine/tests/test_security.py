"""Phase 1 security: API approvals, the network destination policy, redirects and secret masking. From engine/:

    ..\\.venv\\Scripts\\python -m unittest tests.test_security -v

Everything runs against local test servers on 127.0.0.1 or with DNS answers replaced by mocks; nothing is sent to a
real outside system.
"""
import ast
import base64
import contextlib
import html
import http.server
import io
import json
import os
import re
import socket
import tempfile
import threading
import unittest
from dataclasses import asdict
from pathlib import Path
from unittest import mock
from urllib.parse import quote, quote_plus

from testbuddy import netpolicy
from testbuddy.apiimport import import_text
from testbuddy.bugreport import bug_report
from testbuddy.drivers import DriverError, StepFailed, driver_for
from testbuddy.drivers.api import ApiDriver
from testbuddy.drivers.fake import FakeDriver
from testbuddy.envfile import PlanVariableError, load_env, plan_variable, server_owned, variable_status
from testbuddy.maestro import flow_to_plan
from testbuddy.netpolicy import NetworkPolicyError, Policy, check_url
from testbuddy.plan import Step, plan_from_dict, plans_from_dict, PlanError
from testbuddy.redact import MASK, mask_known, mask_text, mask_url
from testbuddy.report import write_report
from testbuddy.runner import run_plan
from testbuddy.safety import API_CHANGE, needs_approval, preapproved_api_change

LOCAL = Policy("local", True, ())
LOCAL_NO_PRIVATE = Policy("local", False, ())
HOSTED = Policy("hosted", False, ())
DUMMY_SECRET = "dummy-secret-7Hq2"            # never a real key


# ------------------------------------------------------------------------------------------------ a local test server

class Server:
    """An HTTP server on 127.0.0.1 that records what it receives. routes: path -> (status, headers, body)."""

    def __init__(self, routes=None, host="127.0.0.1"):
        self.routes = routes or {}
        self.received = []
        outer = self

        class Handler(http.server.BaseHTTPRequestHandler):
            def _any(self):
                n = int(self.headers.get("Content-Length") or 0)
                body = self.rfile.read(n).decode() if n else ""
                outer.received.append({"method": self.command, "path": self.path, "headers": dict(self.headers),
                                       "body": body})
                status, headers, answer = outer.routes.get(self.path.split("?")[0], (200, {}, '{"ok": true}'))
                if callable(answer):
                    answer = answer(self)
                data = answer.encode()
                self.send_response(status)
                for k, v in headers.items():
                    self.send_header(k, v)
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)
            do_GET = do_POST = do_PUT = do_PATCH = do_DELETE = do_HEAD = do_OPTIONS = _any

            def log_message(self, *a):
                pass
        self.httpd = http.server.ThreadingHTTPServer((host, 0), Handler)
        self.url = f"http://{host}:{self.httpd.server_address[1]}"
        threading.Thread(target=self.httpd.serve_forever, daemon=True).start()

    def close(self):
        self.httpd.shutdown()
        self.httpd.server_close()


def api_plan(*steps, url="http://127.0.0.1:1"):
    return plan_from_dict({"name": "security", "platform": "api", "app": {"url": url}, "steps": list(steps)})


# ------------------------------------------------------------------------------------------------ approvals

class ApprovalTests(unittest.TestCase):
    def step(self, method, path="/items", action="request", **kw):
        return Step(action, f"{method} {path}", kw.get("value", ""), kw.get("description", ""))

    def test_reading_methods_need_no_approval(self):
        for m in ("GET", "HEAD", "OPTIONS"):
            self.assertIsNone(needs_approval(self.step(m)), m)

    def test_changing_methods_need_approval(self):
        for m in ("POST", "PUT", "PATCH", "DELETE"):
            self.assertTrue(needs_approval(self.step(m)), m)
        self.assertEqual(needs_approval(self.step("DELETE")), "deletes something")
        self.assertEqual(needs_approval(self.step("POST")), API_CHANGE)

    def test_risky_words_still_win(self):
        self.assertEqual(needs_approval(self.step("POST", "/checkout")), "buys or orders something")
        self.assertEqual(needs_approval(self.step("POST", "/payments", description="Pay the invoice")), "moves money")

    def test_unsupported_methods_are_refused_by_the_plan_check(self):
        for m in ("TRACE", "CONNECT", "PROPFIND", "FOO"):
            with self.assertRaises(PlanError, msg=m):
                api_plan({"action": "request", "target": f"{m} /items"})

    def test_load_tests_only_read(self):
        for m in ("POST", "PUT", "PATCH", "DELETE"):
            with self.assertRaises(PlanError, msg=m):
                api_plan({"action": "load_test", "target": f"{m} /items", "value": "requests=5"})
        api_plan({"action": "load_test", "target": "GET /items", "value": "requests=5"})

    def test_a_changing_load_test_would_need_approval(self):
        """Defence in depth: even if a load test with a changing method got past the plan check, it needs approval."""
        self.assertTrue(needs_approval(self.step("POST", action="load_test")))
        self.assertIsNone(needs_approval(self.step("GET", action="load_test")))

    def test_preapproval_covers_only_plain_api_changes(self):
        for m in ("POST", "PUT", "PATCH"):
            s = self.step(m)
            self.assertTrue(preapproved_api_change(s, needs_approval(s)), m)
        for s in (self.step("DELETE"), self.step("POST", "/checkout"), self.step("POST", description="Pay now")):
            self.assertFalse(preapproved_api_change(s, needs_approval(s)), s.target)


class ApprovalRunTests(unittest.TestCase):
    def setUp(self):
        self.server = Server()
        self.tmp = tempfile.TemporaryDirectory()

    def tearDown(self):
        self.server.close()
        self.tmp.cleanup()

    def run_with(self, method, approve):
        plan = api_plan({"action": "request", "target": "GET /a"}, {"action": "request", "target": f"{method} /b",
                                                                   "body": {"x": 1}}, url=self.server.url)
        asked = []

        def approver(step, reason):
            asked.append(reason)
            return approve
        with mock.patch.dict(os.environ, {"TB_DEPLOYMENT": "local"}):
            return run_plan(plan, ApiDriver(self.server.url), out_root=self.tmp.name, approve=approver), asked

    def test_a_refused_change_is_never_sent(self):
        for method in ("POST", "PUT", "PATCH", "DELETE"):
            self.server.received.clear()
            result, asked = self.run_with(method, False)
            self.assertEqual(result.status, "BLOCKED", method)
            self.assertEqual(result.steps[1].status, "BLOCKED")
            self.assertEqual(len(asked), 1)
            self.assertEqual([r["method"] for r in self.server.received], ["GET"], method)

    def test_an_approved_change_is_sent(self):
        for method in ("POST", "PUT", "PATCH", "DELETE"):
            self.server.received.clear()
            result, asked = self.run_with(method, True)
            self.assertEqual(result.status, "PASSED", method)
            self.assertEqual([r["method"] for r in self.server.received], ["GET", method])
            self.assertIn("approved", result.steps[1].message)


class CliPreapprovalTests(unittest.TestCase):
    """testbuddy run --approve-api-changes: plain POST/PUT/PATCH run without a person; DELETE and risky words do not."""

    def setUp(self):
        self.server = Server()
        self.tmp = tempfile.TemporaryDirectory()

    def tearDown(self):
        self.server.close()
        self.tmp.cleanup()

    def run_cli(self, steps, *flags):
        from testbuddy import cli
        plan = Path(self.tmp.name) / "plan.json"
        plan.write_text(json.dumps({"name": "ci", "platform": "api", "app": {"url": self.server.url},
                                    "steps": steps}), encoding="utf-8")
        junit = Path(self.tmp.name) / "junit.xml"
        with mock.patch("sys.stdin.isatty", return_value=False), mock.patch("builtins.print"):
            cli.main(["run", str(plan), "--no-open", "--out", str(Path(self.tmp.name) / "runs"), "--junit", str(junit), *flags])
        return junit.read_text(encoding="utf-8")

    def test_without_the_flag_changes_are_blocked(self):
        self.run_cli([{"action": "request", "target": "POST /items", "body": {"a": 1}}])
        self.assertEqual(self.server.received, [])

    def test_the_flag_approves_plain_changes_only(self):
        self.run_cli([{"action": "request", "target": "POST /items", "body": {"a": 1}},
                      {"action": "request", "target": "PUT /items/1", "body": {"a": 2}},
                      {"action": "request", "target": "PATCH /items/1", "body": {"a": 3}},
                      {"action": "request", "target": "DELETE /items/1"}], "--approve-api-changes")
        self.assertEqual([r["method"] for r in self.server.received], ["POST", "PUT", "PATCH"])
        self.server.received.clear()
        self.run_cli([{"action": "request", "target": "POST /checkout", "body": {"a": 1}}], "--approve-api-changes")
        self.assertEqual(self.server.received, [])


# ------------------------------------------------------------------------------------------------ the network policy

def fake_dns(*answers):
    """getaddrinfo that answers with these addresses, one call after another (the last one repeats)."""
    calls = []

    def getaddrinfo(host, port, *a, **kw):
        addr = answers[min(len(calls), len(answers) - 1)]
        calls.append(host)
        fam = socket.AF_INET6 if ":" in addr else socket.AF_INET
        return [(fam, socket.SOCK_STREAM, 6, "", (addr, port) if fam == socket.AF_INET else (addr, port, 0, 0))]
    getaddrinfo.calls = calls
    return getaddrinfo


class PolicyTests(unittest.TestCase):
    def refused(self, url, policy):
        with self.assertRaises(NetworkPolicyError, msg=url):
            check_url(url, policy)

    def test_local_mode_keeps_local_testing_working(self):
        for url in ("http://127.0.0.1:8765/demo-shop/", "http://[::1]:4723/", "http://10.0.2.2:3000/",
                    "http://192.168.1.20/api", "https://172.16.4.4/"):
            check_url(url, LOCAL)

    def test_local_mode_can_refuse_the_private_network(self):
        check_url("http://127.0.0.1:8000/", LOCAL_NO_PRIVATE)
        for url in ("http://10.0.0.5/", "http://192.168.1.1/", "http://[fd00::5]/"):
            self.refused(url, LOCAL_NO_PRIVATE)

    def test_hosted_mode_refuses_internal_addresses(self):
        for url in ("http://127.0.0.1/", "http://127.1.2.3:8080/", "http://[::1]/", "http://[::ffff:127.0.0.1]/",
                    "http://10.0.0.1/", "http://172.16.0.1/", "http://192.168.0.1/", "http://100.64.0.1/",
                    "http://[fc00::1]/", "http://[fd12:3456::1]/", "http://[fe80::1]/", "http://169.254.10.10/"):
            self.refused(url, HOSTED)

    def test_metadata_and_never_real_addresses_are_refused_everywhere(self):
        for policy in (LOCAL, HOSTED):
            for url in ("http://169.254.169.254/latest/meta-data/", "http://[fd00:ec2::254]/",
                        "http://metadata.google.internal/computeMetadata/v1/", "http://0.0.0.0:80/",
                        "http://224.0.0.1/", "http://255.255.255.255/", "http://[fe80::1%25eth0]/"):
                self.refused(url, policy)

    def test_public_addresses_are_allowed(self):
        for policy in (LOCAL, HOSTED):
            check_url("https://93.184.216.34/", policy)
            check_url("http://[2606:2800:220:1:248:1893:25c8:1946]/", policy)

    def test_bad_addresses(self):
        for url in ("ftp://example.com/", "file:///etc/passwd", "gopher://x/", "javascript:alert(1)",
                    "http://user:pass@93.184.216.34/", "http://93.184.216.34:99999/", "http://[::1/", "http:///x"):
            self.refused(url, LOCAL)

    def test_host_names_are_checked_by_what_they_resolve_to(self):
        with mock.patch("socket.getaddrinfo", fake_dns("127.0.0.1")):
            self.refused("http://looks-public.example/", HOSTED)
        with mock.patch("socket.getaddrinfo", fake_dns("169.254.169.254")):
            self.refused("http://innocent.example/", LOCAL)
        with mock.patch("socket.getaddrinfo", fake_dns("93.184.216.34")):
            self.assertEqual(check_url("http://public.example/", HOSTED), ["93.184.216.34"])

    def test_one_internal_answer_refuses_the_name(self):
        def two(host, port, *a, **kw):
            return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("93.184.216.34", port)),
                    (socket.AF_INET, socket.SOCK_STREAM, 6, "", ("10.0.0.7", port))]
        with mock.patch("socket.getaddrinfo", two):
            self.refused("http://mixed.example/", HOSTED)

    def test_the_admin_allowlist(self):
        policy = Policy("hosted", False, ("10.20.0.0/16", "api.qa.internal", "*.corp.test", "192.168.9.9"))
        check_url("http://10.20.3.4/", policy)
        check_url("http://192.168.9.9/", policy)
        self.refused("http://192.168.9.10/", policy)
        with mock.patch("socket.getaddrinfo", fake_dns("10.99.0.1")):
            check_url("http://api.qa.internal/", policy)
            check_url("http://svc.corp.test/", policy)
            self.refused("http://other.internal/", policy)

    def test_settings_come_from_the_environment(self):
        self.assertEqual(Policy.from_env({}).mode, "local")
        self.assertTrue(Policy.from_env({}).allow_private)
        self.assertFalse(Policy.from_env({"TB_ALLOW_PRIVATE_NETWORK": "0"}).allow_private)
        hosted = Policy.from_env({"TB_DEPLOYMENT": "hosted", "TB_ALLOW_PRIVATE_NETWORK": "1",
                                  "TB_ALLOWED_HOSTS": "a.test, 10.0.0.0/8"})
        self.assertEqual((hosted.mode, hosted.allow_private, hosted.allowed), ("hosted", False, ("a.test", "10.0.0.0/8")))
        self.assertEqual(Policy.from_env({"TB_DEPLOYMENT": "typo"}).mode, "hosted")      # unknown = the strict one


class DriverPolicyTests(unittest.TestCase):
    """The API driver obeys the policy when it connects, for every redirect too."""

    def setUp(self):
        self.a = Server()
        self.b = Server()

    def tearDown(self):
        self.a.close()
        self.b.close()

    def env(self, **kw):
        return mock.patch.dict(os.environ, {"TB_DEPLOYMENT": "local", "TB_ALLOWED_HOSTS": "",
                                            "TB_ALLOW_PRIVATE_NETWORK": "", **kw})

    def test_hosted_mode_refuses_the_server_itself(self):
        with self.env(TB_DEPLOYMENT="hosted"):
            d = ApiDriver(self.a.url)
            with self.assertRaises(DriverError):
                d.start()
            with self.assertRaises(DriverError) as e:
                d.request("GET", "/x")
        self.assertIn("not allowed", str(e.exception))
        self.assertEqual(self.a.received, [])

    def test_absolute_addresses_in_steps_are_checked(self):
        with self.env(TB_DEPLOYMENT="hosted", TB_ALLOWED_HOSTS="127.0.0.1"):
            d = ApiDriver(self.a.url)
            with self.assertRaises(DriverError):
                d.request("GET", "http://169.254.169.254/latest/meta-data/")

    def test_dns_rebinding_is_caught_when_connecting(self):
        """The name looks public when checked, then points at the server itself when connecting: refused."""
        port = self.a.httpd.server_address[1]
        dns = fake_dns("93.184.216.34", "127.0.0.1")
        with self.env(TB_DEPLOYMENT="hosted"), mock.patch("socket.getaddrinfo", dns):
            d = ApiDriver(f"http://rebind.example:{port}")
            with self.assertRaises(DriverError) as e:
                d.request("GET", "/secret")
        self.assertIn("127.0.0.1", str(e.exception))
        self.assertEqual(self.a.received, [])
        self.assertGreaterEqual(len(dns.calls), 2)

    def test_redirects_to_refused_addresses_are_not_followed(self):
        self.a.routes["/go"] = (302, {"Location": "http://10.1.2.3/internal"}, "")
        with self.env(TB_DEPLOYMENT="hosted", TB_ALLOWED_HOSTS="127.0.0.1"):
            d = ApiDriver(self.a.url)
            d.request("GET", "/go")
        self.assertEqual(d.last["status"], 302)            # the redirect is reported, not followed
        self.assertIn("redirect refused", d.last["body"] + str(d.last.get("note", "")))

    def test_credentials_do_not_follow_a_redirect_to_another_site(self):
        self.a.routes["/go"] = (302, {"Location": self.b.url + "/landed"}, "")
        self.a.routes["/same"] = (302, {"Location": "/landed"}, "")
        with self.env():
            d = ApiDriver(self.a.url, headers={"Authorization": "Bearer " + DUMMY_SECRET, "X-Api-Key": DUMMY_SECRET,
                                               "Cookie": "sid=" + DUMMY_SECRET, "X-Trace": "keep-me"})
            d.request("GET", "/go")
            d.request("GET", "/same")
        landed_b = self.b.received[0]["headers"]
        self.assertNotIn("Authorization", landed_b)
        self.assertNotIn("X-Api-Key", landed_b)
        self.assertNotIn("Cookie", landed_b)
        self.assertEqual(landed_b.get("X-Trace"), "keep-me")
        same = [r for r in self.a.received if r["path"] == "/landed"][0]["headers"]
        self.assertEqual(same.get("Authorization"), "Bearer " + DUMMY_SECRET)      # same site: kept

    def test_redirect_loops_stop(self):
        self.a.routes["/loop"] = (302, {"Location": "/loop"}, "")
        with self.env():
            d = ApiDriver(self.a.url)
            d.request("GET", "/loop")
        self.assertEqual(d.last["status"], 302)
        self.assertLessEqual(len(self.a.received), netpolicy.MAX_REDIRECTS + 1)

    def test_local_mode_still_reaches_local_servers(self):
        with self.env():
            d = ApiDriver(self.a.url)
            d.start()
            d.request("POST", "/items", '{"a": 1}')
        self.assertEqual(d.last["status"], 200)
        self.assertEqual(self.a.received[-1]["method"], "POST")


# ------------------------------------------------------------------------------------------------ secrets in evidence

class BrowserPolicyTests(unittest.TestCase):
    """Websites: the page address, where the browser lands, and (hosted) every request the page makes."""

    def test_browser_problem(self):
        for url in ("about:blank", "data:text/html,hi", "blob:http://127.0.0.1/x"):
            self.assertIsNone(netpolicy.browser_problem(url, HOSTED))
        self.assertIsNone(netpolicy.browser_problem("http://127.0.0.1:8765/", LOCAL))
        self.assertIn("not allowed", netpolicy.browser_problem("http://127.0.0.1:8765/", HOSTED))
        self.assertIn("metadata", netpolicy.browser_problem("http://169.254.169.254/latest/", LOCAL))
        self.assertIn("only http", netpolicy.browser_problem("file:///C:/Windows/win.ini", LOCAL))

    def test_the_request_guard(self):
        class Route:
            def __init__(self, url):
                self.request = type("R", (), {"url": url})()
                self.done = None

            def abort(self, code):
                self.done = ("abort", code)

            def continue_(self):
                self.done = ("continue",)
        blocked = []
        guard = netpolicy.browser_guard(Policy("hosted", False, ("127.0.0.1",)), lambda u, why: blocked.append(u))
        ok, meta, inner, data = (Route("http://127.0.0.1:8000/app.js"), Route("http://169.254.169.254/x"),
                                 Route("http://10.0.0.8/admin"), Route("data:image/png;base64,AA=="))
        for r in (ok, meta, inner, data):
            guard(r)
        self.assertEqual(ok.done, ("continue",))
        self.assertEqual(data.done, ("continue",))
        self.assertEqual(meta.done, ("abort", "blockedbyclient"))
        self.assertEqual(inner.done, ("abort", "blockedbyclient"))
        self.assertEqual(blocked, ["http://169.254.169.254/x", "http://10.0.0.8/admin"])

    def test_websites_are_checked_before_the_browser_starts(self):
        from testbuddy.drivers.web import WebDriver
        with mock.patch.dict(os.environ, {"TB_DEPLOYMENT": "hosted", "TB_ALLOWED_HOSTS": ""}):
            with self.assertRaises(DriverError) as e:
                WebDriver("http://127.0.0.1:1/")._check_address("http://127.0.0.1:1/")
        self.assertIn("not allowed", str(e.exception))

    def test_a_redirect_to_a_refused_address_is_blocked_in_the_browser(self):
        try:
            import playwright  # noqa: F401
        except ImportError:
            self.skipTest("Playwright is not installed")
        from testbuddy.drivers.web import WebDriver
        server = Server({"/": (302, {"Location": "http://169.254.169.254/latest/meta-data/"}, "")})
        try:
            with mock.patch.dict(os.environ, {"TB_DEPLOYMENT": "hosted", "TB_ALLOWED_HOSTS": "127.0.0.1"}):
                d = WebDriver(server.url + "/")
                try:
                    with self.assertRaises(DriverError):
                        d.start()
                    self.assertTrue(any("169.254.169.254" in e for e in d._errors), d._errors)
                finally:
                    d.stop()
        finally:
            server.close()


    def _browser(self, routes, url_path="/"):
        try:
            import playwright  # noqa: F401
        except ImportError:
            self.skipTest("Playwright is not installed")
        from testbuddy.drivers.web import WebDriver
        server = Server(routes)
        self.addCleanup(server.close)
        env = mock.patch.dict(os.environ, {"TB_DEPLOYMENT": "hosted", "TB_ALLOWED_HOSTS": "127.0.0.1"})
        env.start()
        self.addCleanup(env.stop)
        d = WebDriver(server.url + url_path)
        self.addCleanup(d.stop)
        return server, d

    def test_every_hop_of_a_redirect_chain_is_checked(self):
        server, d = self._browser({"/": (302, {"Location": "/next"}, ""),
                                   "/next": (302, {"Location": "http://10.255.0.9/admin"}, "")})
        with self.assertRaises(DriverError):
            d.start()
        self.assertTrue(any("10.255.0.9" in e for e in d._errors), d._errors)
        self.assertEqual([r["path"] for r in server.received], ["/", "/next"])

    def test_allowed_pages_still_work_through_the_proxy(self):
        page = "<html><body><h1 id=title>Shop</h1><img src='/logo.png'></body></html>"
        server, d = self._browser({"/": (302, {"Location": "/shop"}, ""),
                                   "/shop": (200, {"Content-Type": "text/html"}, page),
                                   "/logo.png": (200, {"Content-Type": "image/png"}, "")})
        d.start()
        self.assertTrue(d.current_url().endswith("/shop"))
        self.assertIn("/logo.png", [r["path"] for r in server.received])     # the page's own requests still load
        self.assertEqual(d._errors, [])


# ------------------------------------------------------------------------------------------------ secrets in evidence

class SecretMaskingTests(unittest.TestCase):
    def test_mask_url(self):
        out = mask_url(f"https://bob:{DUMMY_SECRET}@api.test/x?api_key={DUMMY_SECRET}&page=2&access_token=abc123")
        self.assertNotIn(DUMMY_SECRET, out)
        self.assertNotIn("abc123", out)
        self.assertIn("page=2", out)

    def test_mask_text(self):
        text = (f"password={DUMMY_SECRET}&user=bob\nAuthorization: Bearer {DUMMY_SECRET}\n"
                f'{{"client_secret": "{DUMMY_SECRET}"}}\nsession_id: {DUMMY_SECRET}\notp=123456')
        out = mask_text(text)
        self.assertNotIn(DUMMY_SECRET, out)
        self.assertNotIn("123456", out)
        self.assertIn("user=bob", out)

    def test_nothing_secret_reaches_the_run_folder(self):
        server = Server({
            "/login": (200, {"Set-Cookie": f"sid={DUMMY_SECRET}"},
                       json.dumps({"token": DUMMY_SECRET, "user": {"name": "Bob", "api_key": DUMMY_SECRET}})),
            "/plain": (200, {"Content-Type": "text/plain"},
                       f"token={DUMMY_SECRET}\nAuthorization: Bearer {DUMMY_SECRET}\nhello"),
            "/echo": (200, {"Content-Type": "text/plain"}, lambda h: "you sent " + h.headers.get("X-Env-Secret", "")),
        })
        tmp = tempfile.TemporaryDirectory()
        try:
            plan = api_plan(
                {"action": "request", "target": "POST /login", "body": {"email": "a@b.test", "password": DUMMY_SECRET}},
                {"action": "request", "target": f"GET /plain?api_key={DUMMY_SECRET}&page=1"},
                {"action": "request", "target": "GET /echo", "headers": {"X-Env-Secret": "{{env:TB_TEST_SECRET}}"}},
                {"action": "check", "target": "json=nothing", "value": "x"},
                url=server.url)
            with mock.patch.dict(os.environ, {"TB_TEST_SECRET": DUMMY_SECRET, "TB_DEPLOYMENT": "local",
                                              "TB_PLAN_VARIABLES": "TB_TEST_SECRET"}):
                result = run_plan(plan, ApiDriver(server.url, headers={"Authorization": "Bearer " + DUMMY_SECRET}),
                                  out_root=tmp.name, approve=lambda s, r: True)
            self.assertEqual([s.status for s in result.steps][:3], ["PASSED"] * 3)
            files = [p for p in Path(result.folder).rglob("*") if p.is_file()]
            self.assertTrue(any(p.name.endswith(".http.txt") for p in files))
            for p in files:
                self.assertNotIn(DUMMY_SECRET, p.read_bytes().decode("utf-8", "replace"), p.name)
        finally:
            server.close()
            tmp.cleanup()

    def test_error_messages_hide_secrets_in_addresses(self):
        with mock.patch.dict(os.environ, {"TB_DEPLOYMENT": "local"}):
            d = ApiDriver("http://127.0.0.1:1")
            with self.assertRaises(DriverError) as e:
                d.request("GET", f"/x?token={DUMMY_SECRET}")
        self.assertNotIn(DUMMY_SECRET, str(e.exception))


# ------------------------------------------------------------------------------ which variables a plan may read

REPO = Path(__file__).resolve().parents[2]
SERVER_SECRETS = ("TB_JIRA_TOKEN", "TB_DATABASE_URL", "TB_SLACK_WEBHOOK", "TB_TEAMS_WEBHOOK", "TB_PERFECTO_TOKEN",
                  "PERFECTO_TOKEN", "OPENAI_API_KEY", "ANTHROPIC_API_KEY", "GEMINI_API_KEY", "PGPASSWORD",
                  "POSTGRES_PASSWORD", "DATABASE_URL", "HTTPS_PROXY", "AWS_SECRET_ACCESS_KEY", "GITHUB_TOKEN",
                  "TB_PLAN_VARIABLES")
FORM = {"start": "form", "screens": {"form": {"elements": [
    {"id": "nameET", "text": "", "editable": True}, {"id": "title", "text": "Hello"}]}}}


def plan_env(listed="", **values):
    """The server's environment for one test: what plans may read, and (made-up) values."""
    return mock.patch.dict(os.environ, {"TB_DEPLOYMENT": "local", "TB_PLAN_VARIABLES": listed, **values})


def form_plan(*steps):
    return plan_from_dict({"name": "form", "app": {"package": "com.example.shop"}, "steps": list(steps)})


def settings_in_code(source: str) -> set[str]:
    """The names of environment variables a Python file mentions: every TB_... text, every text looked up in os.environ
    (also through another name for it, like env or e) and every text assigned to a name like key_env or TOKEN_ENV."""
    names, nodes = set(), list(ast.walk(ast.parse(source)))
    also = "|".join({"env", *(n.targets[0].id for n in nodes if isinstance(n, ast.Assign) and isinstance(
        n.targets[0], ast.Name) and ast.unparse(n.value).endswith("os.environ"))})
    env = rf"(\benviron|\b({also}))"
    for n in nodes:
        texts = []
        if isinstance(n, ast.Constant) and re.fullmatch(r"TB_[A-Z0-9_]+[A-Z0-9]", str(n.value)):
            texts = [n]
        elif isinstance(n, ast.Call) and re.search(env + r"\.(get|pop|setdefault)$|getenv$", ast.unparse(n.func)):
            texts = n.args[:1]
        elif isinstance(n, ast.Subscript) and re.search(env + "$", ast.unparse(n.value)):
            texts = [n.slice]
        elif isinstance(n, ast.Compare) and any(re.search(env + "$", ast.unparse(c)) for c in n.comparators):
            texts = [n.left]
        elif isinstance(n, ast.Assign) and re.search(r"_env(_\w+)?$", ast.unparse(n.targets[0]), re.I):
            texts = list(ast.walk(n.value))
        names |= {t.value for t in texts if isinstance(t, ast.Constant) and re.fullmatch(r"[A-Z][A-Z0-9_]+", str(t.value))}
    return names


class PlanVariablePolicyTests(unittest.TestCase):
    def refusal(self, name):
        with self.assertRaises(PlanVariableError, msg=name) as e:
            plan_variable(name)
        return str(e.exception)

    def test_nothing_may_be_read_unless_it_is_listed(self):
        with plan_env("", TB_WEB_PASSWORD="pw-1"):
            self.refusal("TB_WEB_PASSWORD")
            del os.environ["TB_PLAN_VARIABLES"]
            self.refusal("TB_WEB_PASSWORD")
        with plan_env(" TB_OTHER , TB_WEB_PASSWORD", TB_WEB_PASSWORD="pw-1", TB_WEB_PASSWORD2="pw-2"):
            self.assertEqual(plan_variable("TB_WEB_PASSWORD"), "pw-1")
            self.assertEqual(plan_variable("TB_OTHER"), "")                       # listed, not set
            for name in ("TB_WEB_PASSWORD2", "TB_WEB", "tb_web_password", " TB_WEB_PASSWORD", ""):
                self.refusal(name)
        with plan_env("*,TB_*,.*", TB_WEB_PASSWORD="pw-1"):                        # no patterns
            self.refusal("TB_WEB_PASSWORD")

    def test_server_secrets_are_refused_even_when_listed_in_any_case(self):
        for name in SERVER_SECRETS:
            for asked in (name, name.lower(), name.title()):
                with plan_env(f"{name},{asked}", **({} if name == "TB_PLAN_VARIABLES" else {name: "dummy"})):
                    self.refusal(asked)

    def test_test_accounts_names_can_be_listed(self):
        for name in ("TB_WEB_PASSWORD", "TB_DEMO_PASSWORD", "TB_APP_PASSWORD", "API_TOKEN", "API_PASSWORD",
                     "DEMO_PASSWORD", "TEST_PASSWORD", "QA_USER"):
            with plan_env(name, **{name: "value"}):
                self.assertEqual(plan_variable(name), "value")

    def test_the_answer_does_not_tell_whether_a_variable_exists(self):
        for name in ("TB_JIRA_TOKEN", "MY_OWN_THING"):
            for listed in ("", "TB_JIRA_TOKEN"):
                with plan_env(listed, **{name: "dummy"}):
                    there = self.refusal(name)
                    del os.environ[name]
                    self.assertEqual(self.refusal(name), there)

    def test_the_status_for_a_warning_never_holds_a_value(self):
        os.environ.pop("TB_NOT_THERE", None)
        with plan_env("TB_WEB_PASSWORD,TB_NOT_THERE", TB_WEB_PASSWORD="marker-pw-7f3"):
            self.assertEqual(variable_status("TB_WEB_PASSWORD"), "ok")
            self.assertEqual(variable_status("TB_NOT_THERE"), "not set")      # listed by the operator, empty
        with plan_env("", TB_WEB_PASSWORD="marker-pw-7f3"):
            self.assertEqual(variable_status("TB_WEB_PASSWORD"), "not allowed")
        with plan_env("TB_WEB_PASSWORD", TB_WEB_PASSWORD=""):
            self.assertEqual(variable_status("TB_WEB_PASSWORD"), "not set")    # empty counts as not set, as in a run

    def test_the_status_does_not_tell_whether_a_refused_variable_exists(self):
        refused = [(name, listed) for name in SERVER_SECRETS for listed in ("", name)] + [("MY_OWN_THING", "")]
        for name, listed in refused:        # own settings even when listed, other names when not listed
            with plan_env(listed, **({} if name == "TB_PLAN_VARIABLES" else {name: "dummy"})):
                there = variable_status(name)
                os.environ.pop(name, None)
                self.assertEqual((name, there, variable_status(name)), (name, "not allowed", "not allowed"))

    def test_the_same_rules_for_values_from_an_env_file(self):
        with tempfile.TemporaryDirectory() as d, mock.patch.dict(os.environ):
            for name in ("TB_PLAN_VARIABLES", "TB_JIRA_TOKEN", "TB_WEB_PASSWORD", "NOT_LISTED"):
                os.environ.pop(name, None)
            f = Path(d) / "made-up.env"
            f.write_text("TB_PLAN_VARIABLES=TB_WEB_PASSWORD,TB_JIRA_TOKEN\nTB_JIRA_TOKEN=dummy\nNOT_LISTED=dummy\n"
                         "TB_WEB_PASSWORD=pw-1\n", encoding="utf-8")
            load_env(f)
            self.assertEqual(plan_variable("TB_WEB_PASSWORD"), "pw-1")
            self.refusal("TB_JIRA_TOKEN")
            self.refusal("NOT_LISTED")

    def test_every_setting_in_the_code_is_protected(self):
        """A new setting that is not covered by envfile.OWN_NAMES / OWN_PREFIXES fails here."""
        names = set()
        for folder in ("engine/testbuddy", "web/backend/testbuddy_web"):
            for f in (REPO / folder).rglob("*.py"):
                names |= settings_in_code(f.read_text(encoding="utf-8"))
        names |= set(re.findall(r"^#? ?([A-Z][A-Z0-9_]+)=", (REPO / ".env.example").read_text(encoding="utf-8"), re.M))
        self.assertTrue({"TB_JIRA_TOKEN", "TB_DATABASE_URL", "OPENAI_API_KEY", "PERFECTO_TOKEN", "TB_TRUSTED_ORIGINS",
                         "TB_PLAN_VARIABLES", "HTTPS_PROXY", "CI_JOB_URL", "ANTHROPIC_AUTH_TOKEN"} <= names, names)       # the search works
        names.remove("TB_WEB_PASSWORD")                                             # .env.example: a test password
        self.assertEqual(sorted(n for n in names if not server_owned(n)), [])

    def test_the_search_finds_new_settings(self):
        found = settings_in_code('import os\nA = "TB_NEW_TOKEN"\nb = os.environ.get("NEW_KEY")\nc = os.environ["NEW_2"]\n'
                                 'd = os.getenv("NEW_3")\nclass P:\n    key_env = "NEW_4"\ne = "NEW_5" in os.environ\n'
                                 'f = os.environ\ng = f.get("NEW_6")\n')
        self.assertEqual(found, {"TB_NEW_TOKEN", "NEW_KEY", "NEW_2", "NEW_3", "NEW_4", "NEW_5", "NEW_6"})
        self.assertFalse(any(server_owned(n) for n in found))                       # so each would fail the test above


class PlanVariableRunTests(unittest.TestCase):
    def setUp(self):
        self.server = Server()
        self.addCleanup(self.server.close)
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.out = Path(tmp.name)

    def written(self) -> str:
        return "\n".join(p.read_bytes().decode("utf-8", "replace") for p in self.out.rglob("*") if p.is_file())

    def assert_refused(self, r, steps_before=0):
        self.assertEqual(r.status, "FAILED")
        self.assertIn("may not be read by test plans", r.steps[steps_before].message)
        self.assertEqual(r.diagnosis["category"], "ENVIRONMENT")
        write_report(r)
        self.assertNotIn(DUMMY_SECRET.lower(), (self.written() + bug_report(r)).lower())
        self.assertEqual(list(self.out.rglob("*.png")), [])

    # ---------------------------------------------------------------- refused

    def test_an_api_plan_sends_nothing(self):
        first = {"action": "request", "target": "GET /first"}
        for name in ("TB_JIRA_TOKEN", "tb_jira_token", "UNLISTED_VALUE"):
            v = "{{env:" + name + "}}"
            for where, step in {
                "path": {"action": "request", "target": f"GET /x/{v}"},
                "query": {"action": "request", "target": f"GET /x?a={v}"},
                "host": {"action": "request", "target": f"GET http://{v}.invalid/"},
                "header": {"action": "request", "target": "GET /x", "headers": {"X-A": f"Bearer {v}"}},
                "body": {"action": "request", "target": "POST /x", "body": {"a": [v]}},
                "check": {"action": "check", "target": "json=ok", "value": v},
                "load address": {"action": "load_test", "target": f"GET /x?a={v}", "value": "requests=2"},
                "load header": {"action": "load_test", "target": "GET /x", "value": "requests=2", "headers": {"A": v}},
            }.items():
                with self.subTest(where, name=name), plan_env("TB_JIRA_TOKEN,tb_jira_token", **{
                        "TB_JIRA_TOKEN": DUMMY_SECRET, "UNLISTED_VALUE": DUMMY_SECRET}), \
                        mock.patch("socket.getaddrinfo", side_effect=AssertionError("a name was looked up")), \
                        mock.patch.object(ApiDriver, "start", side_effect=AssertionError("it was started")):
                    r = run_plan(api_plan(first, step, url=self.server.url), ApiDriver(self.server.url), self.out,
                                 approve=lambda s, why: True)
                    self.assert_refused(r, steps_before=1)
                self.assertEqual(self.server.received, [])

    def test_headers_of_the_whole_plan(self):
        plan = plan_from_dict({"name": "h", "platform": "api", "steps": [{"action": "request", "target": "GET /x"}],
                               "app": {"url": self.server.url, "headers": {"X-A": "{{env:TB_JIRA_TOKEN}}"}}})
        with plan_env("", TB_JIRA_TOKEN=DUMMY_SECRET):
            self.assert_refused(run_plan(plan, driver_for(plan), self.out))
        self.assertEqual(self.server.received, [])

    def test_the_driver_refuses_too(self):
        """The check before the run is for a clean stop; this is the one nothing gets around."""
        v = "{{env:TB_JIRA_TOKEN}}"
        with plan_env("TB_JIRA_TOKEN", TB_JIRA_TOKEN=DUMMY_SECRET), \
                mock.patch("socket.getaddrinfo", side_effect=AssertionError("a name was looked up")):
            d = ApiDriver(self.server.url)
            for call in (lambda: d.fill(v), lambda: d.request("GET", f"/{v}"), lambda: d.request("POST", "/x", v),
                         lambda: d.request("GET", "http://example.invalid/", headers={"A": v}),
                         lambda: d.sender("GET", "http://example.invalid/", {"A": v}),
                         lambda: d.sender("GET", f"http://{v}.invalid/")):
                with self.assertRaises(StepFailed) as e:
                    call()
                self.assertNotIn(DUMMY_SECRET, str(e.exception))
            self.assertEqual(d.secret_values, set())
        self.assertEqual(self.server.received, [])

    def test_a_screen_plan_opens_and_types_nothing(self):
        for name in ("TB_JIRA_TOKEN", "UNLISTED_VALUE"):
            d = FakeDriver(FORM)
            with plan_env("TB_JIRA_TOKEN", **{name: DUMMY_SECRET}):
                r = run_plan(form_plan({"action": "check", "target": "id=title"},
                                       {"action": "type", "target": "id=nameET", "value": f"env:{name}"}), d, self.out)
            self.assert_refused(r, steps_before=1)
            self.assertFalse(d.started)
            self.assertEqual(d.typed, {})

    def test_data_rows_and_imported_plans(self):
        rows = {"name": "rows", "platform": "api", "app": {"url": self.server.url}, "data": [{"secret": "env:TB_JIRA_TOKEN"}],
                "steps": [{"action": "request", "target": "GET /x", "headers": {"X-A": "{{secret}}"}}]}
        postman = {"info": {"name": "p", "schema": "https://schema.getpostman.com/json/collection/v2.1.0/collection.json"},
                   "item": [{"name": "a", "request": {"method": "GET", "url": self.server.url + "/x",
                                                      "header": [{"key": "X-A", "value": "{{env:TB_JIRA_TOKEN}}"}]}}]}
        imported = import_text(json.dumps(postman), "p.json")[1]
        self.assertIn("env:TB_JIRA_TOKEN", json.dumps(imported))
        flow = flow_to_plan("appId: com.example.shop\n---\n- tapOn:\n    id: nameET\n- inputText: ${TB_JIRA_TOKEN}\n")[0]
        self.assertIn("env:TB_JIRA_TOKEN", json.dumps(flow))
        with plan_env("TB_JIRA_TOKEN", TB_JIRA_TOKEN=DUMMY_SECRET):
            for body in (rows, *imported):
                for plan in plans_from_dict(body):
                    self.assertEqual(run_plan(plan, driver_for(plan), self.out).status, "FAILED")
            d = FakeDriver(FORM)
            self.assertEqual(run_plan(plan_from_dict(flow), d, self.out).status, "FAILED")
        self.assertFalse(d.started)
        self.assertEqual(self.server.received, [])
        self.assertNotIn(DUMMY_SECRET, self.written())

    def test_the_command_line_and_the_mcp_server(self):
        from testbuddy.cli import main
        from testbuddy.mcp_server import Server as McpServer
        body = {"name": "x", "platform": "api", "app": {"url": self.server.url},
                "steps": [{"action": "request", "target": "GET /x?a={{env:TB_JIRA_TOKEN}}"}]}
        (self.out / "x.json").write_text(json.dumps(body), encoding="utf-8")
        with plan_env("TB_JIRA_TOKEN", TB_JIRA_TOKEN=DUMMY_SECRET):
            with contextlib.redirect_stdout(io.StringIO()) as text:
                code = main(["run", str(self.out / "x.json"), "--out", str(self.out / "cli"), "--no-open"])
            answer = McpServer(self.out).run_plan("x.json")
        self.assertEqual(code, 1)
        self.assertEqual(answer["status"], "FAILED")
        self.assertIn("may not be read", answer["steps"][0]["message"])
        self.assertEqual(self.server.received, [])
        self.assertNotIn(DUMMY_SECRET, text.getvalue() + json.dumps(answer) + self.written())

    # ---------------------------------------------------------------- the AI explorer

    def explore(self, *answers):
        from testbuddy.ai.agents import explore
        from testbuddy.ai.providers import AIAnswer, Provider
        none = {"action": "", "target": "", "value": "", "description": ""}

        class Scripted(Provider):
            name, label, needs_model, sees_images = "scripted", "Scripted", False, False
            prompts = []

            def ask_json(self, system, prompt, schema, mock_answer=None, images=None):
                self.prompts.append(system + prompt)
                step = todo.pop(0) if todo else None
                return AIAnswer({"thought": "", "status": "continue" if step else "stuck", "name": "", "message": "end",
                                 "checks": [], "step": {**none, **(step or {})}}, self.name, "m", False, 1, 1, 0.1, 0)
        todo, driver, ai = list(answers), FakeDriver(FORM), Scripted("m")
        ex = explore("fill the form", "android", {"package": "com.example.shop"}, driver, ai)
        return driver, "\n".join(ai.prompts), json.dumps(ex.to_dict())

    def test_the_explorer_types_no_refused_variable(self):
        with plan_env("TB_JIRA_TOKEN", TB_JIRA_TOKEN=DUMMY_SECRET):
            d, sent, shown = self.explore({"action": "type", "target": "id=nameET", "value": "env:TB_JIRA_TOKEN"})
        self.assertEqual(d.typed, {})
        self.assertIn("may not be read by test plans", shown)
        self.assertNotIn(DUMMY_SECRET, sent + shown)

    def test_the_explorer_does_not_tell_the_ai_a_typed_password(self):
        with plan_env("TB_WEB_PASSWORD", TB_WEB_PASSWORD=DUMMY_SECRET):
            d, sent, shown = self.explore({"action": "type", "target": "id=nameET", "value": "env:TB_WEB_PASSWORD"},
                                          {"action": "check", "target": "id=nameET", "value": "other"})
        self.assertEqual(d.typed["nameET"], DUMMY_SECRET)
        self.assertNotIn(DUMMY_SECRET, sent + shown)

    # ---------------------------------------------------------------- allowed, and hidden

    def test_an_allowed_password_is_used_and_hidden_everywhere_as_text(self):
        d, live = FakeDriver(FORM), []
        with plan_env("TB_WEB_PASSWORD", TB_WEB_PASSWORD=DUMMY_SECRET + "&\"<"):
            r = run_plan(form_plan({"action": "type", "target": "id=nameET", "value": "env:TB_WEB_PASSWORD"},
                                   {"action": "check", "target": "id=nameET", "value": "other"}), d, self.out,
                         on_step=lambda s: live.append(json.dumps(asdict(s))))
        self.assertEqual(d.typed["nameET"], DUMMY_SECRET + "&\"<")
        self.assertEqual([s.status for s in r.steps], ["PASSED", "FAILED"])
        self.assertIn(MASK, r.steps[1].actual)
        write_report(r)
        self.assertTrue(list(self.out.rglob("02.xml")))
        self.assertTrue(live)
        self.assertNotIn(DUMMY_SECRET, self.written() + bug_report(r) + "".join(live))

    def test_an_allowed_value_in_a_host_name_is_hidden_in_the_error(self):
        def no_dns(*a, **kw):
            raise socket.gaierror(socket.EAI_NONAME, "not known")
        for step in ({"action": "request", "target": "GET http://{{env:API_HOST}}.invalid/"},
                     {"action": "load_test", "target": "GET http://{{env:API_HOST}}.invalid/", "value": "requests=2"}):
            real = socket.getaddrinfo
            with plan_env("API_HOST", API_HOST=DUMMY_SECRET), mock.patch("socket.getaddrinfo", lambda host, *a, **kw: (
                    real if host == "127.0.0.1" else no_dns)(host, *a, **kw)):
                r = run_plan(api_plan(step, url=self.server.url), ApiDriver(self.server.url), self.out)
            self.assertNotEqual(r.status, "PASSED")
            write_report(r)
            self.assertNotIn(DUMMY_SECRET.lower(), (self.written() + bug_report(r)).lower())

    def test_which_forms_are_hidden(self):
        secret = "pä ss/\"&<word"
        for form in (secret, secret.upper(), html.escape(secret), json.dumps(secret)[1:-1], quote(secret, safe=""),
                     quote_plus(secret)):
            self.assertEqual(mask_known(f"[{form}]", {secret}), f"[{MASK}]")
        # A known limit, not a promise: other encodings pass. Refusing the variable is the protection.
        encoded = base64.b64encode(secret.encode()).decode()
        self.assertEqual(mask_known(encoded, {secret}), encoded)


class AiErrorMaskingTests(unittest.TestCase):
    def test_provider_errors_hide_keys(self):
        import urllib.error
        from testbuddy.ai.providers import AIError, _post_json
        server = Server({"/v1": (401, {"Content-Type": "application/json"},
                                 json.dumps({"error": {"message": f"bad key {DUMMY_SECRET}, Bearer {DUMMY_SECRET}x"}}))})
        try:
            with self.assertRaises(AIError) as e:
                _post_json(server.url + "/v1", {}, {"Authorization": "Bearer " + DUMMY_SECRET}, "Test", DUMMY_SECRET)
        finally:
            server.close()
        self.assertIn("HTTP 401", str(e.exception))
        self.assertNotIn(DUMMY_SECRET, str(e.exception))


class CiExportHelperTests(unittest.TestCase):
    """The CI Java export step fails when an export fails (it used to ignore every error with || true)."""

    def test_an_export_error_fails_the_step(self):
        import importlib.util
        from testbuddy.export import ExportError
        spec = importlib.util.spec_from_file_location("export_java_examples",
                                                      Path(__file__).with_name("export_java_examples.py"))
        helper = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(helper)
        here = os.getcwd()
        os.chdir(Path(__file__).resolve().parents[1])
        try:
            with tempfile.TemporaryDirectory() as d:
                self.assertEqual(helper.main(d), 0)
                self.assertTrue(list(Path(d).glob("*.java")))
                with mock.patch.object(helper, "export_plan", side_effect=ExportError("broken")):
                    self.assertEqual(helper.main(d), 1)
        finally:
            os.chdir(here)


class InfrastructureVsAppFailureTests(unittest.TestCase):
    """Connection problems are reported as ERROR (a setup problem), a server that does not answer in time as the
    API being too slow; both with local servers only, no internet."""

    def run_api(self, url, request_timeout=30.0, **env):
        plan = api_plan({"action": "request", "target": "GET /x"}, url=url)
        with mock.patch.dict(os.environ, {"TB_DEPLOYMENT": "local", **env}), tempfile.TemporaryDirectory() as out:
            return run_plan(plan, ApiDriver(url, request_timeout=request_timeout), out)

    def test_a_refused_connection_is_a_setup_problem(self):
        s = socket.socket()
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
        s.close()                                            # nothing listens there now
        r = self.run_api(f"http://127.0.0.1:{port}/")
        self.assertEqual(r.status, "ERROR")
        self.assertEqual(r.diagnosis["category"], "ENVIRONMENT")

    def test_an_unknown_host_name_is_a_setup_problem(self):
        def no_dns(*a, **kw):
            raise socket.gaierror(socket.EAI_NONAME, "not known")
        with mock.patch("socket.getaddrinfo", no_dns):
            r = self.run_api("http://no-such-host.test/")
        self.assertEqual(r.status, "ERROR")
        self.assertIn("could not be found", r.message)

    def test_a_server_that_never_answers_is_too_slow_not_a_crash(self):
        silent = socket.socket()
        silent.bind(("127.0.0.1", 0))
        silent.listen(5)                                     # accepts, never answers
        try:
            r = self.run_api(f"http://127.0.0.1:{silent.getsockname()[1]}/", request_timeout=1)
        finally:
            silent.close()
        self.assertEqual(r.status, "FAILED")
        self.assertIn("no answer", r.steps[0].message)
        self.assertEqual(r.diagnosis["category"], "SLOW")


# ------------------------------------------------------------------------------- browser traffic (Phase 1.1)

def mapped_dns(mapping):
    """getaddrinfo that answers made-up names from mapping (name -> address, or a list used one call after another)
    and looks everything else up for real (this computer's own names keep working for the browser drivers)."""
    real = socket.getaddrinfo
    calls = {}

    def getaddrinfo(host, port, *a, **kw):
        name = host.decode() if isinstance(host, bytes) else host
        if name in mapping:
            answers = mapping[name] if isinstance(mapping[name], list) else [mapping[name]]
            addr = answers[min(calls.get(name, 0), len(answers) - 1)]
            calls[name] = calls.get(name, 0) + 1
            fam = socket.AF_INET6 if ":" in addr else socket.AF_INET
            port = int(port or 0)
            return [(fam, socket.SOCK_STREAM, 6, "", (addr, port) if fam == socket.AF_INET else (addr, port, 0, 0))]
        return real(host, port, *a, **kw)
    getaddrinfo.calls = calls
    return getaddrinfo


def through_proxy(proxy_url, url, timeout=10):
    """GET url through a forward proxy (as a browser would); (status, body)."""
    import urllib.error
    import urllib.request
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({"http": proxy_url, "https": proxy_url}))
    try:
        with opener.open(url, timeout=timeout) as r:
            return r.status, r.read().decode("utf-8", "replace")
    except urllib.error.HTTPError as e:
        return e.code, e.read().decode("utf-8", "replace")


class CompanyProxy:
    """A stand-in for a company's proxy: answers every request itself and records what it was asked for."""

    def __init__(self):
        self.asked = []
        outer = self

        class Handler(http.server.BaseHTTPRequestHandler):
            def do_GET(self):
                outer.asked.append(f"{self.command} {self.path}")
                body = b"via the company proxy"
                self.send_response(200)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def do_CONNECT(self):
                outer.asked.append(f"CONNECT {self.path}")
                self.send_response(403)
                self.end_headers()

            def log_message(self, *a):
                pass
        self.httpd = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.url = f"http://127.0.0.1:{self.httpd.server_address[1]}"
        threading.Thread(target=self.httpd.serve_forever, daemon=True).start()

    def close(self):
        self.httpd.shutdown()
        self.httpd.server_close()


class ProxyDnsTests(unittest.TestCase):
    """The checking proxy every test browser uses: names are looked up once, every address is checked, and the
    connection goes to a checked address (IPv4 and IPv6, rebinding, local and hosted mode)."""

    def setUp(self):
        self.a = Server({"/": (200, {"Content-Type": "text/plain"}, "page A")})
        self.port = self.a.httpd.server_address[1]

    def tearDown(self):
        self.a.close()

    def proxy(self, mode, allowed=()):
        p = netpolicy.EgressProxy(Policy(mode, mode == "local", tuple(allowed)))
        self.addCleanup(p.close)
        return p

    def env(self, **kw):
        base = {"HTTP_PROXY": "", "HTTPS_PROXY": "", "http_proxy": "", "https_proxy": "", "NO_PROXY": "", "no_proxy": ""}
        return mock.patch.dict(os.environ, {**base, **kw})

    def test_address_kinds(self):
        local, hosted = Policy("local", True, ()), Policy("hosted", False, ())
        cases = [("93.184.216.34", None, None), ("2606:4700:4700::1111", None, None),          # public
                 ("10.1.2.3", None, "private"), ("192.168.1.5", None, "private"), ("fd12::1", None, "private"),
                 ("127.0.0.1", None, "loopback"), ("::1", None, "loopback"),
                 ("169.254.169.254", "metadata", "metadata"), ("fe80::1", "link-local", "link-local"),
                 ("::ffff:169.254.169.254", "metadata", "metadata"), ("::ffff:10.0.0.1", None, "private"),
                 ("0.0.0.0", "not a real", "not a real"), ("ff02::1", "not a real", "not a real")]
        for ip, local_why, hosted_why in cases:
            for policy, why in ((local, local_why), (hosted, hosted_why)):
                problem = netpolicy.address_problem(ip, policy)
                if why is None:
                    self.assertIsNone(problem, (ip, policy.mode))
                else:
                    self.assertIn(why, problem or "", (ip, policy.mode))

    def test_names_are_checked_by_what_they_point_to(self):
        dns = mapped_dns({"shop.test": "127.0.0.1", "meta.test": "169.254.169.254", "v6meta.test": "fe80::1",
                          "both.test": ["127.0.0.1"]})
        with self.env(), mock.patch("socket.getaddrinfo", dns):
            local = self.proxy("local")
            self.assertEqual(through_proxy(local.url, f"http://shop.test:{self.port}/"), (200, "page A"))
            for name in ("meta.test", "v6meta.test"):
                status, body = through_proxy(local.url, f"http://{name}:{self.port}/")
                self.assertEqual(status, 403, name)
                self.assertIn("Blocked by Test Buddy", body)
            hosted = self.proxy("hosted")
            self.assertEqual(through_proxy(hosted.url, f"http://shop.test:{self.port}/")[0], 403)   # loopback
        self.assertEqual(len(self.a.received), 1)

    def test_rebinding_cannot_reach_a_refused_address(self):
        """The name looks fine when first looked up, then points to the metadata address: the proxy connects only
        to what it checked, and looks the name up for each connection."""
        dns = mapped_dns({"rebind.test": ["127.0.0.1", "169.254.169.254"]})
        with self.env(), mock.patch("socket.getaddrinfo", dns):
            p = self.proxy("local")
            self.assertEqual(through_proxy(p.url, f"http://rebind.test:{self.port}/")[0], 200)
            self.assertEqual(through_proxy(p.url, f"http://rebind.test:{self.port}/")[0], 403)
        self.assertEqual(len(self.a.received), 1)

    def test_a_name_with_one_bad_address_is_refused(self):
        real = socket.getaddrinfo

        def mixed(host, port, *a, **kw):
            if host == "mixed.test":                     # one fine address and one refused address
                return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("127.0.0.1", int(port))),
                        (socket.AF_INET, socket.SOCK_STREAM, 6, "", ("169.254.169.254", int(port)))]
            return real(host, port, *a, **kw)
        with self.env(), mock.patch("socket.getaddrinfo", mixed):
            p = self.proxy("local")
            self.assertEqual(through_proxy(p.url, f"http://mixed.test:{self.port}/")[0], 403)
        self.assertEqual(self.a.received, [])

    def test_redirects_are_checked_hop_by_hop(self):
        self.a.routes["/go"] = (302, {"Location": "http://169.254.169.254/latest/meta-data/"}, "")
        self.a.routes["/fine"] = (302, {"Location": f"http://127.0.0.1:{self.port}/"}, "")
        with self.env():
            p = self.proxy("local")
            self.assertEqual(through_proxy(p.url, self.a.url + "/fine"), (200, "page A"))
            status, body = through_proxy(p.url, self.a.url + "/go")
        self.assertEqual(status, 403)
        self.assertIn("metadata", body)

    def test_a_company_proxy_is_used_in_local_mode_only(self):
        company = CompanyProxy()
        self.addCleanup(company.close)
        with self.env(HTTP_PROXY=company.url, http_proxy=company.url):
            local = self.proxy("local")
            self.assertEqual(through_proxy(local.url, "http://intranet.example/x")[1], "via the company proxy")
            self.assertEqual(through_proxy(local.url, self.a.url + "/"), (200, "page A"))        # this computer: direct
            self.assertEqual(through_proxy(local.url, "http://169.254.169.254/")[0], 403)       # still refused
            hosted = self.proxy("hosted", allowed=("127.0.0.1",))
            self.assertEqual(through_proxy(hosted.url, self.a.url + "/"), (200, "page A"))
        self.assertEqual(company.asked, ["GET http://intranet.example/x"])
        self.assertEqual(local.chained, ["intranet.example"])
        self.assertEqual(hosted.chained, [])


def _chrome_for_selenium() -> bool:
    try:
        from testbuddy.doctor import selenium_check
        c = selenium_check()
        return c["ok"] is True and "Chrome" in c["detail"]
    except Exception:
        return False


SELENIUM_CHROME = _chrome_for_selenium()


class BrowserTrafficTests(unittest.TestCase):
    """Real browsers (Selenium with Chrome, and Playwright) against servers on this computer: page A on 127.0.0.1
    (allowed), server B on 127.0.0.2 (this computer too: refused when hosted unless listed)."""

    def setUp(self):
        self.b = Server({"/landed": (200, {"Content-Type": "text/html"}, "<title>B</title>secret page")},
                        host="127.0.0.2")
        b = self.b.url
        self.a = Server({
            "/ok": (200, {"Content-Type": "text/html"}, "<title>A</title><p id=x>hello</p>"),
            "/bg": (200, {"Content-Type": "text/html"},
                    f"<title>A</title><img src='{b}/pixel.png'><script>fetch('{b}/beacon', {{mode: 'no-cors'}})"
                    ".catch(() => 0).finally(() => document.title = 'done')</script>"),
            "/go": (302, {"Location": f"{b}/landed"}, ""),
            "/meta": (302, {"Location": "http://169.254.169.254/latest/meta-data/"}, ""),
        })

    def tearDown(self):
        self.a.close()
        self.b.close()

    def env(self, mode, **kw):
        return mock.patch.dict(os.environ, {"TB_DEPLOYMENT": mode, "TB_ALLOWED_HOSTS": "127.0.0.1",
                                            "TB_ALLOW_PRIVATE_NETWORK": "", "HTTP_PROXY": "", "HTTPS_PROXY": "",
                                            "http_proxy": "", "https_proxy": "", **kw})

    def wait_title(self, d, want, seconds=10):
        import time
        end = time.time() + seconds
        while time.time() < end:
            if d._d.title in want:
                return d._d.title
            time.sleep(0.2)
        return d._d.title

    def selenium(self, url, **kw):
        if not SELENIUM_CHROME:
            self.skipTest("Selenium with Chrome is not available on this computer")
        from testbuddy.drivers.selenium_web import SeleniumWebDriver
        d = SeleniumWebDriver(url, browser="chrome", **kw)
        self.addCleanup(d.stop)
        return d

    def test_selenium_hosted_allows_the_listed_site(self):
        with self.env("hosted"):
            d = self.selenium(self.a.url + "/ok")
            d.start()
            self.assertEqual(d._d.title, "A")
            self.assertIsNotNone(d._proxy)

    def test_selenium_hosted_refuses_a_page_address(self):
        with self.env("hosted"):
            d = self.selenium(self.b.url + "/landed")
            with self.assertRaises(DriverError):
                d.start()
        self.assertEqual(self.b.received, [])

    def test_selenium_hosted_blocks_background_requests(self):
        with self.env("hosted"):
            d = self.selenium(self.a.url + "/bg")
            d.start()
            self.assertEqual(self.wait_title(d, ("done",)), "done")
        self.assertEqual(self.b.received, [])                       # neither the image nor the fetch arrived
        self.assertTrue(any("127.0.0.2" in e for e in d._errors), d._errors)

    def test_selenium_hosted_blocks_a_redirect(self):
        with self.env("hosted"):
            d = self.selenium(self.a.url + "/go")
            with self.assertRaises(DriverError):
                d.start()
        self.assertEqual(self.b.received, [])                       # the redirect hop never reached B

    def test_selenium_grid_is_refused_when_hosted(self):
        from testbuddy.drivers.selenium_web import SeleniumWebDriver
        with self.env("hosted"):
            with self.assertRaises(DriverError) as e:
                SeleniumWebDriver(self.a.url + "/ok", grid="http://127.0.0.1:4444").start()
        self.assertIn("Grid", str(e.exception))

    def test_selenium_local_mode_reaches_this_computer_but_not_metadata(self):
        with self.env("local", TB_ALLOWED_HOSTS=""):
            d = self.selenium(self.a.url + "/bg")
            d.start()
            self.assertEqual(self.wait_title(d, ("done",)), "done")
            self.assertIn("/beacon", [r["path"] for r in self.b.received])      # loopback is fine locally
            m = self.selenium(self.a.url + "/meta")
            with self.assertRaises(DriverError):
                m.start()

    def test_selenium_local_mode_checks_what_a_name_points_to(self):
        port = self.a.httpd.server_address[1]
        dns = mapped_dns({"shop.test": "127.0.0.1", "evil.test": "169.254.169.254"})
        with self.env("local", TB_ALLOWED_HOSTS=""), mock.patch("socket.getaddrinfo", dns):
            d = self.selenium(f"http://shop.test:{port}/ok")
            d.start()
            self.assertEqual(d._d.title, "A")
            with self.assertRaises(DriverError):
                d.open(f"http://evil.test:{port}/ok")
            d.stop()                                                # before the made-up names end
        self.assertIsNone(d._d, "Chrome still runs after the made-up names ended: a late request of it would look up "
                                "shop.test for real, and fail the offline run")

    def playwright(self, url, browser):
        try:
            import playwright  # noqa: F401
        except ImportError:
            self.skipTest("Playwright is not installed")
        from testbuddy.drivers.web import WebDriver
        d = WebDriver(url, browser=browser)
        self.addCleanup(d.stop)
        return d

    def check_playwright_background(self, browser):
        with self.env("hosted"):
            d = self.playwright(self.a.url + "/bg", browser)
            try:
                d.start()
            except DriverError as e:
                if "not installed" in str(e):
                    self.skipTest(f"Playwright's {browser} is not installed")
                raise
            d._run(lambda: d._page.wait_for_function("document.title === 'done'", timeout=10000))
        self.assertEqual(self.b.received, [])                       # neither the image nor the fetch arrived
        self.assertTrue(any("127.0.0.2" in e for e in d._errors), d._errors)

    def test_playwright_chromium_hosted_blocks_background_requests(self):
        self.check_playwright_background("chromium")

    def test_playwright_webkit_hosted_blocks_background_requests(self):
        self.check_playwright_background("webkit")

    def test_playwright_local_mode_blocks_a_redirect_to_metadata(self):
        with self.env("local", TB_ALLOWED_HOSTS=""):
            d = self.playwright(self.a.url + "/meta", "chromium")
            with self.assertRaises(DriverError):
                d.start()
            self.assertIsNotNone(d._proxy)
            self.assertTrue(any("169.254.169.254" in e for e in d._errors), d._errors)


class MetadataAlwaysRefusedTests(unittest.TestCase):
    """Cloud metadata services hand out the server's credentials: refused in every mode, whatever TB_ALLOWED_HOSTS
    lists (exact address, a network around it, everything, or the name)."""

    URLS = ("http://169.254.169.254/latest/meta-data/", "http://169.254.170.2/v2/credentials",
            "http://[fd00:ec2::254]/", "http://[::ffff:169.254.169.254]/", "http://100.100.100.200/",
            "http://metadata.google.internal/computeMetadata/v1/", "http://metadata.azure.com/")
    LISTS = ("169.254.169.254", "169.254.0.0/16", "0.0.0.0/0,::/0", "fd00:ec2::/32", "100.100.100.200",
             "metadata.google.internal,metadata.azure.com", "*.internal")

    def policies(self):
        for mode in ("local", "hosted"):
            for listed in self.LISTS:
                yield Policy.from_env({"TB_DEPLOYMENT": mode, "TB_ALLOWED_HOSTS": listed,
                                       "TB_ALLOW_PRIVATE_NETWORK": "yes"})

    def test_listing_never_allows_metadata(self):
        for policy in self.policies():
            for url in self.URLS:
                with self.assertRaises(NetworkPolicyError, msg=(policy, url)) as e:
                    check_url(url, policy, resolve=False)
                self.assertIn("always refused", str(e.exception))
                self.assertNotIn("TB_ALLOWED_HOSTS", str(e.exception))      # no advice that cannot work

    def test_a_listed_name_pointing_to_metadata_is_refused(self):
        policy = Policy.from_env({"TB_DEPLOYMENT": "hosted", "TB_ALLOWED_HOSTS": "api.staging.test"})
        with mock.patch("socket.getaddrinfo", mapped_dns({"api.staging.test": "169.254.169.254"})):
            with self.assertRaises(NetworkPolicyError) as e:
                check_url("http://api.staging.test/", policy)
        self.assertIn("metadata", str(e.exception))

    def test_other_listed_addresses_still_work(self):
        policy = Policy.from_env({"TB_DEPLOYMENT": "hosted", "TB_ALLOWED_HOSTS": "10.20.0.0/16,169.254.10.0/24"})
        self.assertEqual(check_url("http://10.20.3.4/", policy), ["10.20.3.4"])
        self.assertEqual(check_url("http://169.254.10.5/", policy), ["169.254.10.5"])   # other link-local: on purpose

    def test_the_browser_proxy_refuses_listed_metadata(self):
        proxy = netpolicy.EgressProxy(Policy.from_env({"TB_DEPLOYMENT": "hosted",
                                                       "TB_ALLOWED_HOSTS": "169.254.0.0/16"}))
        self.addCleanup(proxy.close)
        real, outside = socket.create_connection, []

        def only_local(address, *a, **kw):            # the test reaches the proxy; the proxy must not go out
            if address[0] != "127.0.0.1":
                outside.append(address)
                raise OSError("not in this test")
            return real(address, *a, **kw)
        with mock.patch("socket.create_connection", only_local):
            status, body = through_proxy(proxy.url, "http://169.254.169.254/latest/meta-data/")
        self.assertEqual(outside, [])
        self.assertEqual(status, 403)
        self.assertIn("metadata", body)

    def test_a_proxy_setting_cannot_open_metadata(self):
        """The administrator's proxy is connected to without checks, but never a metadata address."""
        policy = Policy.from_env({"TB_DEPLOYMENT": "hosted"})
        with mock.patch.dict(os.environ, {"HTTP_PROXY": "http://169.254.169.254:80",
                                          "http_proxy": "http://169.254.169.254:80"}), \
                mock.patch("socket.create_connection", side_effect=AssertionError("connected")):
            with self.assertRaises(NetworkPolicyError):
                netpolicy._connect_checked("169.254.169.254", 80, 5, None, policy)


class TestDataFileTests(unittest.TestCase):
    """A plan that is not a file (the web app's plans) may not name a data file: it would read the server's disk."""

    def test_plans_that_are_not_files_cannot_read_files(self):
        from testbuddy.testdata import DataError, load_rows
        with tempfile.TemporaryDirectory() as d:
            secret = Path(d) / "secret.csv"
            secret.write_text("user,city\nbob,Paris\n", encoding="utf-8")
            for name in (str(secret), "secret.csv", "../secret.csv"):
                with self.assertRaises(DataError, msg=name):
                    load_rows(name, None)
            self.assertEqual(load_rows("secret.csv", d), [{"user": "bob", "city": "Paris"}])   # CLI plans

if __name__ == "__main__":
    unittest.main()
