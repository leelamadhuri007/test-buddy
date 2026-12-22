"""CI results (JUnit, summary, exit codes), the multi-plan command line, and Jira / Slack against fake servers on
this computer. Nothing is sent to the internet."""
import base64
import contextlib
import io
import json
import os
import shutil
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest import mock

from testbuddy import ci, notify
from testbuddy.cli import main, with_server
from testbuddy.drivers import driver_for
from testbuddy.plan import plan_from_dict
from testbuddy.report import write_report
from testbuddy.runner import run_plan
from testbuddy.safety import preapproved_api_change

EXAMPLES = Path(__file__).resolve().parents[1] / "examples"
TOKEN = "jira-secret-token-123"


class Fake(BaseHTTPRequestHandler):
    """Slack webhook at /slack/ok and /slack/bad; Jira REST at /rest/... ("cloud" or "server" style)."""
    log, issues, style = [], {}, "cloud"

    def log_message(self, *a):
        pass

    def _send(self, code, data):
        body = data if isinstance(data, bytes) else json.dumps(data).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _record(self):
        n = int(self.headers.get("Content-Length") or 0)
        body = self.rfile.read(n) if n else b""
        Fake.log.append({"method": self.command, "path": self.path, "headers": dict(self.headers), "body": body})
        return body

    def _authorized(self):
        auth = self.headers.get("Authorization", "")
        return auth == "Bearer " + TOKEN or (auth.startswith("Basic ") and
                                             base64.b64decode(auth[6:]).decode().endswith(":" + TOKEN))

    def do_GET(self):
        self._record()
        if "/search" in self.path:
            if (self.style == "server") == self.path.startswith("/rest/api/3/"):
                return self._send(404, {"errorMessages": ["no such API"]})
            from urllib.parse import parse_qs, urlparse
            jql = parse_qs(urlparse(self.path).query)["jql"][0]
            found = [k for k, labels in Fake.issues.items() if any(f'"{lab}"' in jql for lab in labels if lab != "testbuddy")]
            return self._send(200, {"issues": [{"key": k} for k in found]})
        self._send(404, {})

    def do_POST(self):
        body = self._record()
        if self.path == "/slack/ok":
            return self._send(200, b"ok")
        if self.path == "/slack/bad":
            return self._send(404, b"no_service")
        if not self._authorized():
            return self._send(401, {"errorMessages": ["You are not authenticated."]})
        if self.path == "/rest/api/2/issue":
            key = f"QA-{len(Fake.issues) + 1}"
            Fake.issues[key] = json.loads(body)["fields"]["labels"]
            return self._send(201, {"key": key})
        if self.path.endswith("/attachments"):
            return self._send(200, [{"id": "1"}])
        self._send(404, {})


class CiNotifyTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from testbuddy.demo_site import start
        cls.shop, addr = start()
        cls.api = addr + "api/"
        cls.fake = ThreadingHTTPServer(("127.0.0.1", 0), Fake)
        threading.Thread(target=cls.fake.serve_forever, daemon=True).start()
        cls.base = f"http://127.0.0.1:{cls.fake.server_port}"
        cls.out = tempfile.mkdtemp()
        os.environ["TB_WEB_PASSWORD"] = "buddy123"
        os.environ["TB_PLAN_VARIABLES"] = "TB_WEB_PASSWORD"
        cls.failed = cls._run(cls, "api-demo-quantity-bug.json")
        cls.passed = cls._run(cls, "api-demo-cart.json")

    @classmethod
    def tearDownClass(cls):
        cls.shop.shutdown()
        cls.fake.shutdown()
        os.environ.pop("TB_WEB_PASSWORD", None)
        os.environ.pop("TB_PLAN_VARIABLES", None)
        shutil.rmtree(cls.out, ignore_errors=True)

    def _run(self, name):
        plan = plan_from_dict(json.loads((EXAMPLES / name).read_text(encoding="utf-8")))
        plan.url = self.api
        r = run_plan(plan, driver_for(plan), out_root=self.out, approve=preapproved_api_change)   # as --approve-api-changes
        write_report(r)
        return r

    def setUp(self):
        Fake.log, Fake.issues, Fake.style = [], {}, "cloud"
        self.env = mock.patch.dict(os.environ, {
            "TB_SLACK_WEBHOOK": self.base + "/slack/ok", "TB_JIRA_URL": self.base, "TB_JIRA_PROJECT": "QA",
            "TB_JIRA_TOKEN": TOKEN, "TB_JIRA_EMAIL": "qa@example.com"})
        self.env.start()
        for k in ("GITHUB_RUN_ID", "GITHUB_STEP_SUMMARY", "CI", "TB_RUN_URL"):
            os.environ.pop(k, None)

    def tearDown(self):
        self.env.stop()

    def sent(self):
        return b"".join(e["body"] for e in Fake.log).decode("utf-8", "replace") + json.dumps(
            [e["path"] for e in Fake.log])

    # ------------------------------------------------------------ CI files

    def test_expand_folders_patterns_and_duplicates(self):
        files = ci.expand([str(EXAMPLES), str(EXAMPLES / "api-*.json"), str(EXAMPLES / "demo-cart.json")])
        names = [f.name for f in files]
        self.assertEqual(len(names), len(set(names)))
        self.assertIn("api-demo-cart.json", names)
        self.assertEqual(with_server("http://127.0.0.1:8765/demo-shop/api/", "https://staging.example.com"),
                         "https://staging.example.com/demo-shop/api/")

    def test_junit_summary_and_exit_codes(self):
        entries = [{"file": "a.json", "name": "good", "result": self.passed},
                   {"file": "b.json", "name": "bug", "result": self.failed}]
        xml = ci.junit_xml(entries + [{"file": "c.json", "name": "broken", "result": None, "error": "bad <plan>"}])
        import xml.etree.ElementTree as ET
        suite = ET.fromstring(xml).find("testsuite")
        self.assertEqual((suite.get("tests"), suite.get("failures"), suite.get("errors")), ("3", "1", "1"))
        failure = suite.findall("testcase")[1].find("failure")
        self.assertEqual(failure.get("type"), "APP_BUG")
        self.assertIn("Expected: 49", failure.text)
        md = ci.markdown_summary(entries)
        self.assertIn("| ❌ failed |", md)
        self.assertIn("Likely app bug", md)
        self.assertEqual(ci.exit_code(entries[:1]), 0)
        self.assertEqual(ci.exit_code(entries), 1)
        self.assertEqual(ci.exit_code(entries + [{"file": "c", "name": "c", "result": None}]), 3)

    # ------------------------------------------------------------ Slack

    def test_slack_message(self):
        os.environ.update({"GITHUB_RUN_ID": "77", "GITHUB_REPOSITORY": "me/shop"})
        text = notify.slack_text([self.passed, self.failed], "Nightly")
        self.assertIn("*Nightly*: 1 passed, 1 failed", text)
        self.assertIn("Wrong value in the answer at step 7", text)
        self.assertIn("https://github.com/me/shop/actions/runs/77", text)
        notify.send_slack(text)
        self.assertEqual(json.loads(Fake.log[0]["body"])["text"], text)

    def test_slack_problems_are_clear_and_hide_the_address(self):
        os.environ["TB_SLACK_WEBHOOK"] = self.base + "/slack/bad"
        with self.assertRaises(notify.NotifyError) as e:
            notify.send_slack("x")
        self.assertIn("refused", str(e.exception))
        os.environ["TB_SLACK_WEBHOOK"] = "http://hooks.example.com/services/T0/B0/secretpart"
        with self.assertRaises(notify.NotifyError) as e:
            notify.send_slack("x")
        self.assertIn("https://", str(e.exception))
        os.environ["TB_SLACK_WEBHOOK"] = "https://127.0.0.1:9/services/secretpart"
        with self.assertRaises(notify.NotifyError) as e:
            notify.send_slack("x")
        self.assertNotIn("secretpart", str(e.exception))
        del os.environ["TB_SLACK_WEBHOOK"]
        with self.assertRaises(notify.NotifyError) as e:
            notify.send_slack("x")
        self.assertIn("TB_SLACK_WEBHOOK", str(e.exception))

    # ------------------------------------------------------------ Jira

    def test_jira_issue_with_evidence_and_no_duplicates(self):
        run = notify.load_run(self.failed.folder)
        info = notify.create_jira_issue(run)
        self.assertEqual((info["key"], info["duplicate"]), ("QA-1", False))
        self.assertEqual(info["url"], self.base + "/browse/QA-1")
        self.assertIn("07.http.txt", info["attached"])
        self.assertIn("bug-report.md", info["attached"])
        create = next(e for e in Fake.log if e["path"] == "/rest/api/2/issue")
        fields = json.loads(create["body"])["fields"]
        self.assertEqual((fields["project"]["key"], fields["issuetype"]["name"]), ("QA", "Bug"))
        self.assertTrue(fields["summary"].startswith("Wrong value in the answer at step 7"))
        self.assertIn("h2. Steps to reproduce", fields["description"])
        self.assertTrue(create["headers"]["Authorization"].startswith("Basic "))
        self.assertNotIn("buddy123", self.sent())
        again = notify.create_jira_issue(run)
        self.assertEqual((again["key"], again["duplicate"]), ("QA-1", True))
        self.assertEqual(sum(1 for e in Fake.log if e["path"] == "/rest/api/2/issue"), 1)
        with self.assertRaises(notify.NotifyError):
            notify.create_jira_issue(notify.load_run(self.passed.folder))

    def test_jira_server_style_and_errors(self):
        Fake.style = "server"
        del os.environ["TB_JIRA_EMAIL"]                         # personal access token
        info = notify.create_jira_issue(notify.load_run(self.failed.folder))
        self.assertEqual(info["key"], "QA-1")
        self.assertTrue(any(e["path"].startswith("/rest/api/2/search") for e in Fake.log))
        create = next(e for e in Fake.log if e["path"] == "/rest/api/2/issue")
        self.assertEqual(create["headers"]["Authorization"], "Bearer " + TOKEN)
        Fake.issues.clear()
        os.environ["TB_JIRA_TOKEN"] = "wrong"
        with self.assertRaises(notify.NotifyError) as e:
            notify.create_jira_issue(notify.load_run(self.failed.folder))
        self.assertIn("HTTP 401", str(e.exception))
        self.assertIn("TB_JIRA_TOKEN", str(e.exception))
        del os.environ["TB_JIRA_URL"]
        with self.assertRaises(notify.NotifyError) as e:
            notify.create_jira_issue(notify.load_run(self.failed.folder))
        self.assertIn("TB_JIRA_URL", str(e.exception))
        st = notify.status()
        self.assertFalse(st["jira"]["configured"])
        self.assertNotIn("wrong", json.dumps(st))

    def test_wiki_text_keeps_braces_and_brackets(self):
        self.assertEqual(notify.to_jira("Keep `json=items[0].id` as {{id}}"),
                         r"Keep {{json=items\[0\].id}} as \{\{id\}\}")

    def test_wiki_text(self):
        self.assertEqual(notify.to_jira("# T\n**Type:** x `id=a`\n1. one\n- two\n```\nlog\n```"),
                         "h1. T\n*Type:* x {{id=a}}\n# one\n* two\n{noformat}\nlog\n{noformat}")

    # ------------------------------------------------------------ the command line

    def cli(self, *args):
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            code = main(list(args))
        return code, buf.getvalue()

    def test_cli_sends_nothing_unless_asked(self):
        server = self.api.split("/demo-shop")[0]
        junit = Path(self.out) / "j" / "junit.xml"
        code, out = self.cli("run", "--approve-api-changes", str(EXAMPLES / "api-demo-*.json"), "--server", server, "--no-open",
                             "--out", self.out, "--junit", str(junit))
        self.assertEqual(code, 1)
        self.assertIn("1 of 2 tests passed.", out)
        self.assertTrue(junit.is_file())
        self.assertEqual(Fake.log, [])                             # no flags: nothing sent

    def test_cli_slack_and_jira_when_asked(self):
        server = self.api.split("/demo-shop")[0]
        summary = Path(self.out) / "gh-summary.md"
        os.environ["GITHUB_STEP_SUMMARY"] = str(summary)
        code, out = self.cli("run", "--approve-api-changes", str(EXAMPLES / "api-demo-*.json"), "--server", server, "--no-open",
                             "--out", self.out, "--slack", "--jira", "--title", "Nightly")
        self.assertEqual(code, 1)
        self.assertIn("Slack: summary sent.", out)
        self.assertIn("Jira: filed QA-1", out)
        self.assertEqual(sum(1 for e in Fake.log if e["path"] == "/slack/ok"), 1)
        self.assertEqual(sum(1 for e in Fake.log if e["path"] == "/rest/api/2/issue"), 1)    # only the app bug
        self.assertIn("Test Buddy results", summary.read_text(encoding="utf-8"))
        self.assertNotIn(TOKEN, out)
        code, out = self.cli("notify", "--status")
        self.assertIn("Jira: set up", out)
        self.assertNotIn(TOKEN, out)

    def test_cli_problems_do_not_change_the_result(self):
        os.environ["TB_SLACK_WEBHOOK"] = self.base + "/slack/bad"
        code, out = self.cli("run", "--approve-api-changes", str(EXAMPLES / "api-demo-cart.json"), "--server",
                             self.api.split("/demo-shop")[0], "--no-open", "--out", self.out, "--slack")
        self.assertEqual(code, 0)
        self.assertIn("Slack: not sent.", out)
        code, out = self.cli("run", "--approve-api-changes", str(Path(self.out) / "missing-*.json"))
        self.assertEqual(code, 3)


if __name__ == "__main__":
    unittest.main()
