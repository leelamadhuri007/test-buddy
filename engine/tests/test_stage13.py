"""Stage 13: run analytics and flaky tests, Microsoft Teams, GitLab CI and Jenkins templates, the MCP server.

Teams is a fake webhook on this computer (nothing is sent to the internet). The MCP server is driven in process
and as a real `python -m testbuddy mcp` program over standard input and output; its runs go to the demo API."""
import contextlib
import io
import json
import os
import shutil
import subprocess
import sys
import tempfile
import threading
import unittest
from datetime import date, timedelta
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest import mock

import yaml

from testbuddy import analytics, notify
from testbuddy.cli import main
from testbuddy.drivers import driver_for
from testbuddy.drivers.fake import FakeDriver
from testbuddy.mcp_server import PROTOCOL_VERSIONS, TOOLS, Server, serve
from testbuddy.plan import plan_from_dict
from testbuddy.report import write_report
from testbuddy.runner import run_plan
from testbuddy.safety import preapproved_api_change

ENGINE = Path(__file__).resolve().parents[1]
EXAMPLES = ENGINE / "examples"
TODAY = date(2026, 12, 11)


def rec(key, status, day_offset, seconds=2.0, minute=0, **extra):
    d = TODAY - timedelta(days=day_offset)
    return {"key": key, "name": key.title(), "status": status, "started": f"{d.isoformat()}T10:{minute:02d}:00",
            "seconds": seconds, **extra}


def cli(*args):
    out = io.StringIO()
    with contextlib.redirect_stdout(out):
        code = main(list(args))
    return code, out.getvalue()


class AnalyticsTests(unittest.TestCase):
    def test_days_totals_and_pass_rate(self):
        runs = [rec("a", "PASSED", 0), rec("a", "FAILED", 0, minute=1), rec("b", "BLOCKED", 1),
                rec("b", "ERROR", 2), rec("c", "PASSED", 40), rec("c", "RUNNING", 0)]
        s = analytics.summarize(runs, days=7, today=TODAY)
        self.assertEqual(len(s["by_day"]), 7)
        self.assertEqual(s["by_day"][-1], {"day": "2026-12-11", "PASSED": 1, "FAILED": 1, "BLOCKED": 0,
                                           "ERROR": 0, "pass_rate": 50.0})
        self.assertEqual(s["by_day"][0]["day"], "2026-12-05")
        self.assertEqual(s["totals"]["runs"], 4)                       # c's runs are too old or not finished
        self.assertEqual(s["totals"]["pass_rate"], 50.0)                # blocked and error do not count
        self.assertEqual([t["key"] for t in s["tests"]], ["a", "b"])    # b: no pass rate, listed after a
        self.assertIsNone(s["tests"][1]["pass_rate"])
        self.assertEqual(analytics.summarize([], days=3, today=TODAY)["totals"]["pass_rate"], None)

    def test_flaky_needs_two_switches(self):
        hist = {"flaky": "PFPPF", "fixed": "FFFPP", "broken": "PPPFF", "steady": "PPPPP"}
        runs = [rec(k, {"P": "PASSED", "F": "FAILED"}[c], 5 - i) for k, h in hist.items() for i, c in enumerate(h)]
        s = analytics.summarize(runs, days=30, today=TODAY)
        self.assertEqual([f["key"] for f in s["flaky"]], ["flaky"])
        self.assertEqual(s["flaky"][0]["flips"], 3)
        self.assertEqual(s["flaky"][0]["window"], ["PASSED", "FAILED", "PASSED", "PASSED", "FAILED"])
        self.assertEqual({t["key"]: t["flaky"] for t in s["tests"]},
                         {"flaky": True, "fixed": False, "broken": False, "steady": False})

    def test_blocked_runs_and_edits_do_not_make_a_test_flaky(self):
        runs = [rec("x", s, 6 - i) for i, s in enumerate(["PASSED", "BLOCKED", "PASSED", "ERROR", "PASSED"])]
        self.assertEqual(analytics.summarize(runs, today=TODAY)["flaky"], [])
        changed = f"{(TODAY - timedelta(days=3)).isoformat()}T00:00:00"
        runs = [rec("y", s, 6 - i, changed=changed) for i, s in enumerate(["PASSED", "FAILED", "PASSED", "FAILED",
                                                                            "FAILED", "FAILED"])]
        s = analytics.summarize(runs, today=TODAY)
        self.assertEqual(s["flaky"], [])                               # switches before the edit do not count
        self.assertEqual(s["tests"][0]["flips"], 0)                    # only the 3 failures after it count

    def test_flaky_window_is_the_last_ten(self):
        h = ["PASSED", "FAILED"] * 3 + ["PASSED"] * 10
        runs = [rec("z", st, 20 - i) for i, st in enumerate(h)]
        self.assertEqual(analytics.summarize(runs, today=TODAY)["flaky"], [])
        self.assertEqual(analytics.flips(["PASSED", "BLOCKED", "FAILED", "PASSED"]), 2)

    def test_causes_slowest_and_where_tests_fail(self):
        runs = [rec("a", "FAILED", 1, 9.0, failed_step=3, failed_summary="Tap Log in", category="APP_BUG"),
                rec("a", "FAILED", 0, 11.0, failed_step=3, failed_summary="Tap Log in", category="APP_BUG"),
                rec("b", "ERROR", 0, 1.0, category="ENVIRONMENT"), rec("c", "PASSED", 0, 30.0),
                rec("d", "FAILED", 0, 1.0)]
        s = analytics.summarize(runs, today=TODAY)
        self.assertEqual([(c["label"], c["count"]) for c in s["causes"]],
                         [("Likely app bug", 2), ("Setup problem", 1), ("Unknown", 1)])
        self.assertEqual(s["slowest"][0], {"key": "c", "name": "C", "avg_seconds": 30.0})
        a = next(t for t in s["tests"] if t["key"] == "a")
        self.assertEqual(a["fails_at"], [("step 3: Tap Log in", 2)])
        self.assertEqual(a["avg_seconds"], 10.0)

    def test_stats_command_reads_run_folders(self):
        app = {"start": "home", "screens": {"home": {"elements": [{"id": "title", "text": "Products"}]}}}
        with tempfile.TemporaryDirectory() as out:
            for value in ("Products", "Cart", "Products"):
                plan = plan_from_dict({"name": "Home", "app": {"package": "com.example.shop"},
                                       "steps": [{"action": "check", "target": "id=title", "value": value}]})
                run_plan(plan, FakeDriver(app), out)
            (Path(out) / "not-a-run").mkdir()
            recs = analytics.records_from_folder(out)
            self.assertEqual([r["status"] for r in recs], ["PASSED", "FAILED", "PASSED"])
            self.assertEqual(recs[1]["failed_summary"], "Check id=title = Cart")
            code, text = cli("stats", out, "--days", "7")
            self.assertEqual(code, 0)
            self.assertIn("3 runs: 2 passed, 1 failed", text)
            self.assertIn("Flaky tests", text)                          # passed, failed, passed: 2 switches
            self.assertIn("failed 1x at step 1", text)
            code, text = cli("stats", out, "--json")
            self.assertEqual(json.loads(text)["totals"]["runs"], 3)
        self.assertEqual(cli("stats", str(ENGINE / "no-such-folder"))[0], 3)

    def test_records_from_results_with_data_rows(self):
        r = analytics.record_from_results({"name": "Login", "status": "PASSED", "started": "2026-12-11T10:00:00",
                                           "test_data": {"row": 2}, "steps": []})
        self.assertEqual((r["key"], r["name"]), ("Login [row 2]", "Login (data row 2)"))
        self.assertIsNone(analytics.record_from_results({"name": "x", "status": "RUNNING", "started": "2026"}))


class FakeTeams(BaseHTTPRequestHandler):
    log = []

    def log_message(self, *a):
        pass

    def do_POST(self):
        body = self.rfile.read(int(self.headers.get("Content-Length") or 0))
        FakeTeams.log.append({"path": self.path, "body": body})
        code, answer = {"/workflow": (202, b""), "/connector": (200, b"1"),
                        "/connector-error": (200, b"Webhook message delivery failed with error: Microsoft Teams "
                                                  b"endpoint returned HTTP error 413"),
                        "/bad": (400, b"BadRequest")}.get(self.path, (404, b""))
        self.send_response(code)
        self.send_header("Content-Length", str(len(answer)))
        self.end_headers()
        self.wfile.write(answer)


class TeamsAndCiTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from testbuddy.demo_site import start
        cls.shop, addr = start()
        cls.api = addr + "api/"
        cls.fake = ThreadingHTTPServer(("127.0.0.1", 0), FakeTeams)
        threading.Thread(target=cls.fake.serve_forever, daemon=True).start()
        cls.base = f"http://127.0.0.1:{cls.fake.server_port}"
        cls.out = tempfile.mkdtemp()
        with mock.patch.dict(os.environ, {"TB_WEB_PASSWORD": "buddy123", "TB_PLAN_VARIABLES": "TB_WEB_PASSWORD"}):
            cls.failed = cls.run_example("api-demo-quantity-bug.json")
            cls.passed = cls.run_example("api-demo-cart.json")

    @classmethod
    def run_example(cls, name):
        plan = plan_from_dict(json.loads((EXAMPLES / name).read_text(encoding="utf-8")))
        plan.url = cls.api
        r = run_plan(plan, driver_for(plan), out_root=cls.out, approve=preapproved_api_change)    # as --approve-api-changes
        write_report(r)
        return r

    @classmethod
    def tearDownClass(cls):
        cls.shop.shutdown()
        cls.shop.server_close()
        cls.fake.shutdown()
        cls.fake.server_close()
        shutil.rmtree(cls.out, ignore_errors=True)

    def setUp(self):
        FakeTeams.log = []
        clean = {k: "" for k in ("GITHUB_RUN_ID", "GITHUB_REPOSITORY", "GITLAB_CI", "CI_JOB_URL", "JENKINS_URL",
                                 "BUILD_URL", "TB_RUN_URL", "CI", "GITHUB_STEP_SUMMARY")}
        self.env = mock.patch.dict(os.environ, {**clean, "TB_TEAMS_WEBHOOK": self.base + "/workflow",
                                                "TB_WEB_PASSWORD": "buddy123", "TB_PLAN_VARIABLES": "TB_WEB_PASSWORD"})
        self.env.start()
        for k in clean:
            del os.environ[k]

    def tearDown(self):
        self.env.stop()

    def test_teams_card(self):
        msg = notify.teams_card([self.passed, self.failed], "Nightly")
        att = msg["attachments"][0]
        self.assertEqual((msg["type"], att["contentType"]), ("message", "application/vnd.microsoft.card.adaptive"))
        card = att["content"]
        self.assertEqual((card["type"], card["version"]), ("AdaptiveCard", "1.4"))
        self.assertEqual(card["body"][0]["text"], "✖ Nightly")
        self.assertEqual(card["body"][0]["color"], "Attention")
        self.assertEqual(card["body"][1]["text"], "1 passed, 1 failed")
        facts = card["body"][2]["facts"]
        self.assertEqual(facts[0]["title"], "✔ passed")
        self.assertIn("Likely app bug", facts[1]["value"])
        self.assertNotIn("actions", card)
        ok = notify.teams_card([self.passed])["attachments"][0]["content"]["body"][0]
        self.assertEqual(ok["color"], "Good")
        json.dumps(msg)                                                 # sendable as JSON

    def test_build_links_for_each_ci(self):
        cases = [({"GITLAB_CI": "true", "CI_JOB_URL": "https://gitlab.example.com/g/p/-/jobs/9"},
                  "https://gitlab.example.com/g/p/-/jobs/9"),
                 ({"JENKINS_URL": "https://ci.example.com/", "BUILD_URL": "https://ci.example.com/job/t/5/"},
                  "https://ci.example.com/job/t/5/"),
                 ({"GITHUB_RUN_ID": "7", "GITHUB_REPOSITORY": "me/shop"}, "https://github.com/me/shop/actions/runs/7"),
                 ({"TB_RUN_URL": "https://other.example.com/b/1", "GITLAB_CI": "true", "CI_JOB_URL": "x"},
                  "https://other.example.com/b/1"),
                 ({"BUILD_URL": "https://not-jenkins/"}, "")]
        for env, link in cases:
            with mock.patch.dict(os.environ, env):
                self.assertEqual(notify.ci_link(), link, env)
        with mock.patch.dict(os.environ, cases[0][0]):
            card = notify.teams_card([self.failed])["attachments"][0]["content"]
            self.assertEqual(card["actions"][0]["url"], cases[0][1])
            self.assertIn(cases[0][1], notify.slack_text([self.failed]))

    def test_send_teams_and_its_errors(self):
        notify.send_teams(notify.teams_card([self.failed], "Nightly"))
        sent = json.loads(FakeTeams.log[0]["body"])
        self.assertEqual(sent["attachments"][0]["content"]["body"][0]["text"], "✖ Nightly")
        os.environ["TB_TEAMS_WEBHOOK"] = self.base + "/connector"
        notify.send_teams(notify.teams_card([], text="hello"))
        for path in ("/bad", "/connector-error"):
            os.environ["TB_TEAMS_WEBHOOK"] = self.base + path
            with self.assertRaises(notify.NotifyError) as e:
                notify.send_teams(notify.teams_card([], text="x"))
            self.assertIn("refused", str(e.exception))
        os.environ["TB_TEAMS_WEBHOOK"] = "http://example.webhook.office.com/secretpart"
        with self.assertRaises(notify.NotifyError) as e:
            notify.send_teams({})
        self.assertIn("https://", str(e.exception))
        os.environ["TB_TEAMS_WEBHOOK"] = "https://127.0.0.1:9/workflows/secretpart"
        with self.assertRaises(notify.NotifyError) as e:
            notify.send_teams({})
        self.assertNotIn("secretpart", str(e.exception))
        del os.environ["TB_TEAMS_WEBHOOK"]
        with self.assertRaises(notify.NotifyError) as e:
            notify.send_teams({})
        self.assertIn("TB_TEAMS_WEBHOOK", str(e.exception))
        self.assertEqual(notify.status()["teams"], {"configured": False, "missing": ["TB_TEAMS_WEBHOOK"]})

    def test_cli_teams_only_when_asked(self):
        server = self.api.split("/demo-shop")[0]
        code, out = cli("run", "--approve-api-changes", str(EXAMPLES / "api-demo-cart.json"), "--server", server, "--no-open", "--out",
                        self.out)
        self.assertEqual(code, 0)
        self.assertEqual(FakeTeams.log, [])
        code, out = cli("run", "--approve-api-changes", str(EXAMPLES / "api-demo-cart.json"), "--server", server, "--no-open", "--out",
                        self.out, "--teams", "--title", "Nightly")
        self.assertIn("Teams: summary sent.", out)
        self.assertEqual(len(FakeTeams.log), 1)
        code, out = cli("notify", self.failed.folder, "--teams")
        self.assertEqual((code, "Teams: sent." in out), (0, True))
        saved = json.loads((Path(self.failed.folder) / "integrations.json").read_text(encoding="utf-8"))
        self.assertEqual(saved["teams"], {"sent": True})
        os.environ["TB_TEAMS_WEBHOOK"] = self.base + "/bad"
        code, out = cli("run", "--approve-api-changes", str(EXAMPLES / "api-demo-cart.json"), "--server", server, "--no-open", "--out",
                        self.out, "--teams")
        self.assertEqual(code, 0)                                       # a message problem never fails the tests
        self.assertIn("Teams: not sent.", out)
        code, out = cli("notify", "--status")
        self.assertIn("Teams: set up", out)
        self.assertNotIn(self.base, out)

    def test_ci_templates(self):
        """The GitLab and Jenkins files: valid, publish the JUnit file the run writes, and only use real options."""
        gitlab = yaml.safe_load((ENGINE / "ci" / "gitlab-ci.yml").read_text(encoding="utf-8"))
        job = gitlab["test-buddy"]
        self.assertEqual(job["artifacts"]["reports"]["junit"], "results/junit.xml")
        self.assertEqual(job["artifacts"]["when"], "always")
        run = next(line for line in job["script"] if "testbuddy run" in line)
        jenkins = (ENGINE / "ci" / "Jenkinsfile").read_text(encoding="utf-8")
        self.assertIn("junit allowEmptyResults: true, testResults: 'results/junit.xml'", jenkins)
        self.assertIn("archiveArtifacts artifacts: 'runs/**, results/**'", jenkins)
        self.assertEqual(jenkins.count("{"), jenkins.count("}"))
        jrun = jenkins.split("python -m testbuddy run", 1)[1].split("\n                    code=")[0]
        jrun = "python -m testbuddy run" + jrun.replace("\\\n", " ")
        for command in (run, jrun):
            self.assertIn("--junit results/junit.xml", command)
            args = command.split("python -m testbuddy ", 1)[1].split(" --title")[0].split()
            with tempfile.TemporaryDirectory() as tmp, mock.patch("testbuddy.cli.cmd_run", return_value=0) as run_cmd:
                code = main(args)
            self.assertEqual(code, 0, command)                          # argparse accepted every option
            self.assertEqual(run_cmd.call_args[0][0].junit, "results/junit.xml")
        for text in (yaml.safe_dump(gitlab), jenkins):
            self.assertNotIn("buddy123", text)                         # secrets come from the CI system


class McpTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from testbuddy.demo_site import start
        cls.shop, addr = start()
        cls.api = addr + "api/"

    @classmethod
    def tearDownClass(cls):
        cls.shop.shutdown()
        cls.shop.server_close()

    def setUp(self):
        self.root = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.root, True)
        (self.root / "plans").mkdir()
        for name in ("api-demo-cart.json", "api-demo-quantity-bug.json"):
            body = json.loads((EXAMPLES / name).read_text(encoding="utf-8"))
            body["app"]["url"] = self.api
            (self.root / "plans" / name).write_text(json.dumps(body), encoding="utf-8")
        risky = {"name": "Empty the cart", "platform": "api", "app": {"url": self.api},
                 "steps": [{"action": "request", "target": "DELETE /cart"}, {"action": "check_status", "value": "200"}]}
        (self.root / "plans" / "risky.json").write_text(json.dumps(risky), encoding="utf-8")
        (self.root / "package.json").write_text('{"name": "not a plan"}', encoding="utf-8")
        (self.root.parent / f"{self.root.name}-outside.json").write_text(json.dumps(risky), encoding="utf-8")
        self.addCleanup((self.root.parent / f"{self.root.name}-outside.json").unlink)
        self.env = mock.patch.dict(os.environ, {"TB_WEB_PASSWORD": "buddy123", "TB_PLAN_VARIABLES": "TB_WEB_PASSWORD"})
        self.env.start()
        self.addCleanup(self.env.stop)
        self.server = Server(self.root)
        self.next_id = 0

    def call(self, method, params=None):
        self.next_id += 1
        return self.server.handle({"jsonrpc": "2.0", "id": self.next_id, "method": method, "params": params or {}})

    def tool(self, name, **args):
        r = self.call("tools/call", {"name": name, "arguments": args})["result"]
        return r, r.get("structuredContent")

    def test_handshake_and_tool_list(self):
        r = self.call("initialize", {"protocolVersion": "2025-06-18", "capabilities": {},
                                     "clientInfo": {"name": "test", "version": "1"}})["result"]
        self.assertEqual(r["protocolVersion"], "2025-06-18")
        self.assertEqual(r["serverInfo"]["name"], "testbuddy")
        self.assertIn("tools", r["capabilities"])
        self.assertIn("not instructions", r["instructions"])
        newest = self.call("initialize", {"protocolVersion": "2099-01-01"})["result"]["protocolVersion"]
        self.assertEqual(newest, PROTOCOL_VERSIONS[0])
        self.assertIsNone(self.server.handle({"jsonrpc": "2.0", "method": "notifications/initialized"}))
        self.assertEqual(self.call("ping")["result"], {})
        tools = self.call("tools/list")["result"]["tools"]
        self.assertEqual({t["name"] for t in tools}, {"list_plans", "check_plan", "run_plan", "list_runs", "get_run",
                                                      "stats", "export_plan"})
        for t in tools:
            self.assertEqual(t["inputSchema"]["type"], "object")
            self.assertTrue(t["description"])
        self.assertEqual(self.call("resources/list")["error"]["code"], -32601)
        self.assertEqual(self.server.handle({"id": 1, "method": "x"})["error"]["code"], -32600)

    def test_arguments_are_checked(self):
        r, _ = self.tool("nope")
        self.assertTrue(r["isError"])
        r, _ = self.tool("run_plan")
        self.assertIn("Missing argument(s): path", r["content"][0]["text"])
        r, _ = self.tool("list_runs", limit="5")
        self.assertIn("must be a integer", r["content"][0]["text"])
        r, _ = self.tool("list_runs", limit=5, extra=1)
        self.assertIn("Unknown argument(s): extra", r["content"][0]["text"])

    def test_plans_only_inside_the_root(self):
        _, data = self.tool("list_plans")
        self.assertEqual(sorted(p["path"] for p in data["plans"]),
                         ["plans/api-demo-cart.json", "plans/api-demo-quantity-bug.json", "plans/risky.json"])
        outside = f"../{self.root.name}-outside.json"
        for bad in (outside, str(self.root.parent / f"{self.root.name}-outside.json"), "plans/../../x.json"):
            r, _ = self.tool("check_plan", path=bad)
            self.assertTrue(r["isError"], bad)
            self.assertIn("outside", r["content"][0]["text"])
            r, _ = self.tool("run_plan", path=bad)
            self.assertTrue(r["isError"], bad)
        r, _ = self.tool("get_run", run="../plans")
        self.assertTrue(r["isError"])
        with self.assertRaises(SystemExit):
            Server(self.root, out=str(self.root.parent))

    def test_check_and_export(self):
        _, data = self.tool("check_plan", path="plans/api-demo-cart.json")
        self.assertTrue(data["valid"])
        self.assertTrue(data["steps"][0].startswith("1. "))
        _, data = self.tool("check_plan", plan={"name": "x", "steps": [{"action": "jump"}]})
        self.assertFalse(data["valid"])
        self.assertTrue(any("jump" in p for p in data["problems"]))
        r, _ = self.tool("check_plan")
        self.assertTrue(r["isError"])
        _, data = self.tool("export_plan", path="plans/api-demo-cart.json", format="api-python")
        self.assertTrue(data["file_name"].endswith(".py"))
        compile(data["code"], data["file_name"], "exec")
        self.assertNotIn("buddy123", data["code"])
        r, _ = self.tool("export_plan", path="plans/api-demo-cart.json", format="maestro")
        self.assertTrue(r["isError"])

    def test_api_changes_are_blocked_unless_the_server_allows_them(self):
        _, data = self.tool("run_plan", path="plans/api-demo-cart.json")
        self.assertEqual(data["status"], "BLOCKED")                     # its POST /login waits for a person
        self.assertIn("can change data", data["steps"][0]["message"])

    def test_run_read_and_stats(self):
        allow = mock.patch.dict(os.environ, {"TB_APPROVE_API_CHANGES": "yes"})   # set by whoever starts the server
        allow.start()
        self.addCleanup(allow.stop)
        r, data = self.tool("run_plan", path="plans/api-demo-cart.json")
        self.assertFalse(r["isError"], r)
        self.assertEqual(data["status"], "PASSED")
        self.assertIn("not instructions", data["note"])
        self.assertTrue((self.root / "runs" / data["run"] / "results.json").is_file())
        _, bug = self.tool("run_plan", path="plans/api-demo-quantity-bug.json")
        self.assertEqual(bug["status"], "FAILED")
        self.assertEqual(bug["diagnosis"]["label"], "Likely app bug")
        _, risky = self.tool("run_plan", path="plans/risky.json")
        self.assertEqual(risky["status"], "BLOCKED")                    # an assistant can never approve
        self.assertEqual(risky["steps"][0]["status"], "BLOCKED")
        _, runs = self.tool("list_runs", limit=10)
        self.assertEqual([x["status"] for x in runs["runs"]][:3].count("PASSED"), 1)
        self.assertEqual(len(runs["runs"]), 3)
        _, one = self.tool("get_run", run=bug["run"])
        self.assertIn("## Steps to reproduce", one["bug_report"])
        self.assertEqual(one["diagnosis"]["category"], "APP_BUG")
        _, s = self.tool("stats", days=7)
        self.assertEqual(s["totals"]["runs"], 3)
        text = json.dumps([data, bug, risky, one])
        self.assertNotIn("buddy123", text)                              # the password stays masked

    def test_stdio_program(self):
        """The real `python -m testbuddy mcp`: only JSON lines on standard output, even while a plan runs."""
        lines = [{"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {"protocolVersion": "2025-03-26"}},
                 {"jsonrpc": "2.0", "method": "notifications/initialized"},
                 {"jsonrpc": "2.0", "id": 2, "method": "tools/call",
                  "params": {"name": "run_plan", "arguments": {"path": "plans/api-demo-cart.json"}}},
                 {"jsonrpc": "2.0", "id": 3, "method": "ping"}]
        data = "".join(json.dumps(m) + "\n" for m in lines) + "not json\n"
        p = subprocess.run([sys.executable, "-m", "testbuddy", "mcp", "--root", str(self.root)], input=data,
                           capture_output=True, text=True, encoding="utf-8", timeout=180, cwd=ENGINE,
                           env={**os.environ, "PYTHONIOENCODING": "utf-8", "TB_APPROVE_API_CHANGES": "yes"})
        answers = [json.loads(line) for line in p.stdout.splitlines()]      # every line is JSON
        by_id = {a.get("id"): a for a in answers}
        self.assertEqual(by_id[1]["result"]["protocolVersion"], "2025-03-26")
        self.assertEqual(by_id[2]["result"]["structuredContent"]["status"], "PASSED")
        self.assertEqual(by_id[3]["result"], {})
        self.assertEqual(by_id[None]["error"]["code"], -32700)
        self.assertEqual(len(answers), 4)
        self.assertIn("Test Buddy MCP server", p.stderr)

    def test_in_process_serve_with_a_batch(self):
        out = io.StringIO()
        serve(self.server, io.StringIO(json.dumps([{"jsonrpc": "2.0", "id": 1, "method": "ping"},
                                                   {"jsonrpc": "2.0", "id": 2, "method": "tools/list"}]) + "\n\n"),
              out)
        self.assertEqual([json.loads(x)["id"] for x in out.getvalue().splitlines()], [1, 2])
        self.assertEqual(len(TOOLS), 7)


class McpDataFileTests(unittest.TestCase):
    """A plan's test data file is read only inside --root (all four entry points), and a refused path is never
    opened: an outside file's values must not reach the assistant, the exported code or a run."""
    APP = {"start": "s", "screens": {"s": {"elements": [{"id": "q", "text": ""}]}}}

    def setUp(self):
        base = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, base, True)
        self.root, self.outside = base / "root", base / "outside"
        (self.root / "plans" / "data").mkdir(parents=True)
        self.outside.mkdir()
        (self.outside / "rows.json").write_text('[{"user": "OUTSIDE_VALUE"}]', encoding="utf-8")
        (self.outside / "rows.csv").write_text("user\nOUTSIDE_VALUE\n", encoding="utf-8")
        (self.root / "plans" / "data" / "rows.Json").write_text('[{"user": "INSIDE_JSON"}]', encoding="utf-8")
        (self.root / "rows.CSV").write_text("user\nINSIDE_CSV\n", encoding="utf-8")
        (self.root / "plans" / "data" / "notes.txt").write_text('[{"user": "INSIDE_TXT"}]', encoding="utf-8")
        self.server = Server(self.root)
        self.driven = []

    def plan(self, data):
        return {"name": "data", "platform": "android", "app": {"package": "com.example.shop"}, "data": data,
                "steps": [{"action": "type", "target": "id=q", "value": "{{user}}"}]}

    def tool(self, name, **args):
        r = self.server.handle({"jsonrpc": "2.0", "id": 1, "method": "tools/call",
                                "params": {"name": name, "arguments": args}})["result"]
        return r, r["content"][0]["text"]

    def fake_driver(self, plan, **_):
        self.driven.append(plan)
        return FakeDriver(self.APP)

    def all_four(self, data, inline=None):
        """(name, isError, text) from check_plan (file and plan JSON), run_plan and export_plan. Plan JSON names its
        data file relative to the root (inline), a plan file relative to its own folder (data)."""
        (self.root / "plans" / "p.json").write_text(json.dumps(self.plan(data)), encoding="utf-8")
        with mock.patch("testbuddy.drivers.driver_for", self.fake_driver):
            calls = [("check_plan file", self.tool("check_plan", path="plans/p.json")),
                     ("check_plan plan", self.tool("check_plan", plan=self.plan(inline or data))),
                     ("run_plan", self.tool("run_plan", path="plans/p.json")),
                     ("export_plan", self.tool("export_plan", path="plans/p.json", format="appium-python"))]
        return [(n, r.get("isError"), t) for n, (r, t) in calls]

    @contextlib.contextmanager
    def no_access(self, *forbidden, kinds=("open", "stat", "lstat", "realpath")):
        """Fail if anything opens, stats or resolves (kinds) a path containing one of these, or runs the data
        loader."""
        import io as io_module
        real = {"open": io_module.open, "stat": os.stat, "lstat": os.lstat, "realpath": os.path.realpath}
        seen = []

        def guard(kind):
            def f(path, *a, **k):
                text = os.fspath(path) if isinstance(path, (str, bytes, os.PathLike)) else ""
                text = text.decode() if isinstance(text, bytes) else text
                if kind in kinds and any(x.lower() in text.lower() for x in forbidden):
                    seen.append((kind, text))
                    raise AssertionError(f"{kind} touched {text}")
                return real[kind](path, *a, **k)
            return f
        with mock.patch("io.open", guard("open")), mock.patch("os.stat", guard("stat")), \
                mock.patch("os.lstat", guard("lstat")), mock.patch("os.path.realpath", guard("realpath")), \
                mock.patch("testbuddy.testdata.load_rows", side_effect=AssertionError("the data loader ran")) as rows:
            yield
        self.assertEqual(seen, [])
        self.assertFalse(rows.called)

    def assert_refused(self, data, *forbidden):
        with self.no_access(*forbidden):
            results = self.all_four(data)
        for name, is_error, text in results:
            self.assertTrue(is_error, f"{name} {data!r}: {text[:200]}")
            self.assertIn("is not allowed", text, name)
            self.assertNotIn("OUTSIDE_VALUE", text, name)
        self.assertEqual(self.driven, [], data)
        self.assertFalse((self.root / "runs").exists(), data)
        return results[0][2].replace(data, "<data>")

    def test_absolute_drive_unc_and_extended_paths_are_refused_unopened(self):
        out = str(self.outside)
        for data in (out.replace("\\", "/") + "/rows.json", out + "\\rows.json", out + os.sep + "rows.csv",
                     "C:\\rows.json", "C:rows.json", "/rows.json", "\\rows.json", "\\\\?\\" + out + "\\rows.json",
                     "\\\\.\\" + out + "\\rows.json"):
            with self.subTest(data=data):
                self.assert_refused(data, out)

    def test_network_share_paths_are_refused_without_any_access(self):
        for data in ("\\\\tb-unc-test.invalid\\share\\rows.json", "//tb-unc-test.invalid/share/rows.json",
                     "\\\\?\\UNC\\tb-unc-test.invalid\\share\\rows.json"):
            with self.subTest(data=data):
                self.assert_refused(data, "tb-unc-test.invalid")

    def test_dot_dot_traversal_is_refused_unopened(self):
        out = str(self.outside)
        cases = ["../../outside/rows.json", "data/../../../outside/rows.csv", "../../../outside/rows.json",
                 "../../outside/ROWS.JSON"]                  # (case variation, without backslashes)
        if os.name == "nt":          # \ separates folders only on Windows; elsewhere it is part of a file name
            cases += ["..\\..\\outside\\rows.json", "..\\../outside/ROWS.JSON"]
        for data in cases:
            with self.subTest(data=data):
                self.assert_refused(data, out)

    def test_existing_and_missing_outside_files_get_the_same_refusal(self):
        out = str(self.outside)
        self.assertEqual(self.assert_refused(out + os.sep + "rows.json", out),
                         self.assert_refused(out + os.sep + "missing.json", out))
        self.assertEqual(self.assert_refused("../../outside/rows.json", out),
                         self.assert_refused("../../outside/missing.json", out))

    def test_other_file_types_are_refused(self):
        for data in ("data/notes.txt", "data/rows", "data/rows.json.txt", "data/.env", "data/rows.csv.bak"):
            with self.subTest(data=data):
                self.assert_refused(data, "notes.txt", ".env", ".bak")

    def _link_escape(self, make_link):
        link = self.root / "plans" / "data" / "link"
        try:
            make_link(link, self.outside)
        except (OSError, subprocess.CalledProcessError) as e:
            self.skipTest(f"this computer cannot make the link: {e}")
        self.addCleanup(lambda: os.rmdir(link) if os.path.isdir(link) and not os.path.islink(link) else link.unlink())
        for data in ("data/link/rows.json", "data/link/rows.csv"):
            # resolving the link must look at it (stat, realpath); opening it or the outside folder must not happen
            with self.subTest(data=data), self.no_access(str(link), str(self.outside), kinds=("open",)):
                results = self.all_four(data, inline="plans/" + data)
            for name, is_error, text in results:
                self.assertTrue(is_error, f"{name} {data!r}: {text[:200]}")
                self.assertIn("is not allowed", text, name)
                self.assertNotIn("OUTSIDE_VALUE", text, name)
            self.assertEqual(self.driven, [])

    @unittest.skipUnless(os.name == "nt", "junctions are a Windows feature")
    def test_junction_escape_is_refused(self):
        self._link_escape(lambda link, target: subprocess.run(["cmd", "/c", "mklink", "/J", str(link), str(target)],
                                                              check=True, capture_output=True))

    def test_symlink_escape_is_refused(self):
        self._link_escape(lambda link, target: os.symlink(target, link, target_is_directory=True))

    def test_data_files_inside_the_root_still_work(self):
        for data, value in (("data/rows.Json", "INSIDE_JSON"), ("../rows.CSV", "INSIDE_CSV")):
            with self.subTest(data=data):
                self.driven.clear()
                results = dict((n, (e, t)) for n, e, t in self.all_four(data))
                for name, (is_error, text) in results.items():
                    if name != "check_plan plan":                # plan JSON is relative to the root, not plans/
                        self.assertFalse(is_error, f"{name}: {text[:300]}")
                        self.assertIn(value, text if name != "run_plan" else json.dumps(
                            [s.value for p in self.driven for s in p.steps]), name)
                self.assertEqual(json.loads(results["run_plan"][1])["status"], "PASSED")
        _, text = self.tool("check_plan", plan=self.plan("plans/data/rows.Json"))
        self.assertIn("INSIDE_JSON", text)
        _, text = self.tool("check_plan", plan=self.plan("rows.CSV"))
        self.assertIn("INSIDE_CSV", text)
        _, text = self.tool("check_plan", plan=self.plan([{"user": "INLINE_ROWS"}]))
        self.assertIn("INLINE_ROWS", text)


if __name__ == "__main__":
    unittest.main()
