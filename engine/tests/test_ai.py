"""AI providers and the plan writer, against fake provider servers on this computer.

Each fake answers in the same format as the real service (Claude Messages API, OpenAI chat completions, Gemini
generateContent, Ollama /api/chat). Nothing is sent to the internet and no real key is used. These tests prove
Test Buddy builds the right requests and handles the answers; they do not prove a real model writes good plans."""
import contextlib
import io
import json
import os
import sys
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest import mock

from testbuddy import ai
from testbuddy.ai import planner, providers
from testbuddy.cli import main
from testbuddy.doctor import ai_check
from testbuddy.envfile import load_env
from testbuddy.plan import plan_from_dict

KEY = "sk-fake-secret-key-999"
URL = "http://127.0.0.1:8765/demo-shop/"


def step(action, target="", value="", description="", body_json="", headers=None):
    return {"action": action, "target": target, "value": value, "body_json": body_json,
            "headers": headers or [], "description": description}


GOOD_WEB = {
    "name": "Add a backpack to the cart", "instruction": "A logged-in user can add the Trail Backpack to the cart.",
    "steps": [step("type", "css=#email", "demo@example.com", "Type the email"),
              step("type", "css=#password", "env:TB_WEB_PASSWORD", "Type the password"),
              step("tap", "text=Log in", "", "Tap Log in"),
              step("tap", "testid=add-1", "", "Add the backpack"),
              step("check", "testid=cart-count", "1", "The cart shows 1 item")],
    "assumptions": ["The add button has testid add-1"], "questions": ["Set TB_WEB_PASSWORD"]}
GOOD_API = {
    "name": "API login", "instruction": "The demo user can log in and list products.",
    "steps": [step("request", "POST /login", "", "Log in",
                   body_json='{"email": "demo@example.com", "password": "{{env:TB_WEB_PASSWORD}}"}'),
              step("check_status", "", "200", "Login works"),
              step("save", "json=token", "token", "Keep the token"),
              step("request", "GET /cart", "", "Open the cart",
                   headers=[{"name": "Authorization", "value": "Bearer {{token}}"}]),
              step("check_status", "", "200", "The cart opens")],
    "assumptions": [], "questions": []}
BAD = {**GOOD_WEB, "steps": [step("fly", "text=Moon"), step("check", "", "", "no target")]}
RISKY = {**GOOD_WEB, "steps": GOOD_WEB["steps"] + [step("tap", "text=Place order", "", "Place the order")]}


class FakeAI(BaseHTTPRequestHandler):
    """Speaks the four providers' formats. answers: plans to give, in order. status: HTTP code to answer with."""
    log, answers, status = [], [], 200

    def log_message(self, *a):
        pass

    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers.get("Content-Length") or 0)) or b"{}")
        FakeAI.log.append({"path": self.path, "headers": {k.lower(): v for k, v in self.headers.items()}, "body": body})
        if FakeAI.status != 200:
            return self._send(FakeAI.status, {"error": {"type": "authentication_error",
                                                       "message": f"invalid x-api-key {KEY}"}})
        plan = json.dumps(FakeAI.answers.pop(0) if FakeAI.answers else GOOD_WEB)
        p = self.path.split("?")[0]
        if p == "/v1/messages":
            out = {"id": "msg_1", "type": "message", "role": "assistant", "model": body["model"],
                   "content": [{"type": "text", "text": plan}], "stop_reason": "end_turn", "stop_sequence": None,
                   "usage": {"input_tokens": 1000, "output_tokens": 500}}
        elif p == "/v1/chat/completions":
            out = {"model": body["model"], "choices": [{"message": {"content": plan}, "finish_reason": "stop"}],
                   "usage": {"prompt_tokens": 900, "completion_tokens": 400}}
        elif p.endswith(":generateContent"):
            out = {"candidates": [{"content": {"parts": [{"text": plan}]}, "finishReason": "STOP"}],
                   "usageMetadata": {"promptTokenCount": 800, "candidatesTokenCount": 300}}
        elif p == "/api/chat":
            out = {"model": body["model"], "message": {"role": "assistant", "content": plan},
                   "prompt_eval_count": 700, "eval_count": 200}
        else:
            return self._send(404, {"error": "unknown path"})
        self._send(200, out)

    def _send(self, code, data):
        raw = json.dumps(data).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)


class Base(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.server = ThreadingHTTPServer(("127.0.0.1", 0), FakeAI)
        cls.base = f"http://127.0.0.1:{cls.server.server_port}"
        threading.Thread(target=cls.server.serve_forever, daemon=True).start()

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.server.server_close()

    def setUp(self):
        FakeAI.log, FakeAI.answers, FakeAI.status = [], [], 200
        clean = {k: v for k, v in os.environ.items() if not k.startswith(("TB_AI", "ANTHROPIC", "OPENAI", "GEMINI", "OLLAMA"))}
        clean.update({"TB_OPENAI_URL": self.base + "/v1", "TB_GEMINI_URL": self.base + "/v1beta",
                      "OLLAMA_HOST": self.base, "ANTHROPIC_BASE_URL": self.base})
        p = mock.patch.dict(os.environ, clean, clear=True)
        p.start()
        self.addCleanup(p.stop)

    def use(self, provider, model="", key=""):
        os.environ["TB_AI_PROVIDER"] = provider
        if model:
            os.environ["TB_AI_MODEL"] = model
        if key:
            os.environ[key] = KEY


class ProviderTests(Base):
    def test_each_provider_builds_its_request_and_the_plan_passes_the_check(self):
        cases = [("claude", "", "ANTHROPIC_API_KEY", "/v1/messages", "authorization"),   # the SDK sends Bearer
                 ("openai", "gpt-test", "OPENAI_API_KEY", "/v1/chat/completions", "authorization"),
                 ("gemini", "gemini-test", "GEMINI_API_KEY", "/v1beta/models/gemini-test:generateContent", "x-goog-api-key"),
                 ("ollama", "llama3.1", "", "/api/chat", None)]
        for name, model, key, path, header in cases:
            with self.subTest(provider=name):
                FakeAI.log = []
                os.environ.pop("TB_AI_MODEL", None)
                self.use(name, model, key)
                d = ai.draft_plan("Log in and add the backpack", "web", {"url": URL})
                self.assertEqual(d.provider, name)
                self.assertFalse(d.mock)
                self.assertEqual(d.attempts, 1)
                self.assertEqual(len(d.plan["steps"]), 5)
                self.assertEqual(d.plan["platform"], "web")
                self.assertEqual(d.plan["app"], {"url": URL})
                plan_from_dict(d.plan)                                   # really valid
                req = FakeAI.log[-1]
                self.assertEqual(req["path"].split("?")[0], path)
                if header:
                    self.assertIn(KEY, req["headers"][header])          # the key goes only in its header
                self.assertNotIn(KEY, json.dumps(req["body"]))
                self.assertGreater(d.usage[0]["input_tokens"], 0)
                text = json.dumps(req["body"])
                self.assertIn("Log in and add the backpack", text)
                self.assertIn("env:NAME", text)                          # the no-invented-passwords rule is sent

    def test_claude_defaults_and_settings(self):
        self.use("claude", key="ANTHROPIC_API_KEY")
        d = ai.draft_plan("check the shop", "web", {"url": URL})
        body = FakeAI.log[-1]["body"]
        self.assertEqual(body["model"], "claude-opus-5-5")
        self.assertEqual(body["output_config"]["format"]["type"], "json_schema")
        self.assertEqual(body["fallbacks"], "default")
        self.assertIn("server-side-fallback-2026-07-01", FakeAI.log[-1]["headers"]["anthropic-beta"])
        self.assertEqual(d.usage[0]["cost_usd"], round((1000 * 4 + 500 * 20) / 1e6, 6))   # published price

    def test_ollama_gets_the_json_schema_and_costs_nothing(self):
        self.use("ollama", "llama3.1")
        d = ai.draft_plan("check the shop", "web", {"url": URL})
        body = FakeAI.log[-1]["body"]
        self.assertIs(body["stream"], False)
        self.assertEqual(body["format"]["required"], planner.SCHEMA["required"])
        self.assertEqual(d.usage[0]["cost_usd"], 0.0)

    def test_unknown_prices_are_not_guessed(self):
        self.use("openai", "gpt-test", "OPENAI_API_KEY")
        self.assertIsNone(ai.draft_plan("check", "web", {"url": URL}).usage[0]["cost_usd"])

    def test_api_plan_body_and_headers_are_converted(self):
        self.use("ollama", "llama3.1")
        FakeAI.answers = [GOOD_API]
        d = ai.draft_plan("log in through the API", "api", {"url": URL + "api/"})
        s = d.plan["steps"]
        self.assertEqual(s[0]["body"]["password"], "{{env:TB_WEB_PASSWORD}}")
        self.assertEqual(s[3]["headers"], {"Authorization": "Bearer {{token}}"})
        self.assertIn("request", FakeAI.log[-1]["body"]["messages"][0]["content"])   # API actions offered

    def test_a_bad_plan_is_sent_back_once_with_the_problems(self):
        self.use("ollama", "llama3.1")
        FakeAI.answers = [BAD, GOOD_WEB]
        d = ai.draft_plan("check the shop", "web", {"url": URL})
        self.assertEqual(d.attempts, 2)
        self.assertEqual(len(d.usage), 2)
        second = FakeAI.log[-1]["body"]["messages"][-1]["content"]
        self.assertIn("previous plan had these problems", second)
        self.assertIn("fly", second)

    def test_still_bad_after_the_correction_is_an_error_not_a_plan(self):
        self.use("ollama", "llama3.1")
        FakeAI.answers = [BAD, BAD]
        with self.assertRaises(ai.AIError) as e:
            ai.draft_plan("check the shop", "web", {"url": URL})
        self.assertIn("still has problems", str(e.exception))
        self.assertEqual(len(FakeAI.log), 2)                     # exactly one correction round

    def test_risky_steps_are_listed(self):
        self.use("ollama", "llama3.1")
        FakeAI.answers = [RISKY]
        d = ai.draft_plan("buy it", "web", {"url": URL})
        self.assertEqual(d.risky[0]["step"], 6)
        self.assertIn("order", d.risky[0]["reason"])

    def test_refused_key_is_explained_and_never_shown(self):
        for name, model, key in (("openai", "gpt-test", "OPENAI_API_KEY"), ("gemini", "g", "GEMINI_API_KEY"),
                                 ("claude", "", "ANTHROPIC_API_KEY")):
            with self.subTest(provider=name):
                os.environ.pop("TB_AI_MODEL", None)
                self.use(name, model, key)
                FakeAI.status = 401
                with self.assertRaises(ai.AIError) as e:
                    ai.draft_plan("check", "web", {"url": URL})
                self.assertNotIn(KEY, str(e.exception))
                self.assertRegex(str(e.exception), "(?i)key")

    def test_unreachable_ollama_says_how_to_fix_it(self):
        self.use("ollama", "llama3.1")
        os.environ["OLLAMA_HOST"] = "http://127.0.0.1:9"
        with self.assertRaises(ai.AIError) as e:
            ai.draft_plan("check", "web", {"url": URL})
        self.assertIn("ollama pull llama3.1", str(e.exception))

    def test_input_is_checked_before_anything_is_sent(self):
        self.use("ollama", "llama3.1")
        for request, platform, app in (("", "web", {"url": URL}), ("x" * 5000, "web", {"url": URL}),
                                       ("check", "windows", {}), ("check", "web", {"url": "file:///etc/passwd"})):
            with self.assertRaises(ai.AIError):
                ai.draft_plan(request, platform, app)
        self.assertEqual(FakeAI.log, [])


class SetupTests(Base):
    def test_off_by_default(self):
        s = ai.status()
        self.assertFalse(s["configured"])
        self.assertEqual(s["label"], "AI is off")
        with self.assertRaises(ai.AISetupError):
            ai.get_provider()
        self.assertIsNone(ai_check()["ok"])                      # off is fine: AI is optional

    def test_missing_settings_are_named(self):
        self.use("openai")
        self.assertEqual(ai.status()["missing"], ["OPENAI_API_KEY", "TB_AI_MODEL"])
        with self.assertRaises(ai.AISetupError) as e:
            ai.get_provider()
        self.assertIn("OPENAI_API_KEY", str(e.exception))
        self.assertIs(ai_check()["ok"], False)
        self.use("nonsense")
        self.assertFalse(ai.status()["configured"])

    def test_status_never_contains_a_key(self):
        for name, model, key in (("claude", "", "ANTHROPIC_API_KEY"), ("openai", "m", "OPENAI_API_KEY"),
                                 ("gemini", "m", "GEMINI_API_KEY")):
            self.use(name, model, key)
            self.assertTrue(ai.status()["configured"])
            self.assertNotIn(KEY, json.dumps(ai.status()) + json.dumps(ai_check()))

    def test_aliases(self):
        self.use("anthropic", key="ANTHROPIC_API_KEY")
        self.assertEqual(ai.get_provider().name, "claude")

    def test_mock_is_labelled_and_does_not_pretend(self):
        self.use("mock")
        s = ai.status()
        self.assertTrue(s["mock"])
        self.assertIn("No AI", s["note"])
        d = ai.draft_plan('Check that "Trail Backpack" is shown', "web", {"url": URL})
        self.assertTrue(d.mock)
        self.assertTrue(d.plan["name"].startswith("MOCK"))
        self.assertIn("not by AI", d.assumptions[0])
        self.assertEqual(d.plan["steps"][0]["target"], "text=Trail Backpack")
        self.assertEqual(FakeAI.log, [])                         # nothing sent anywhere
        plan_from_dict(d.plan)
        self.assertEqual(ai.draft_plan("anything", "api", {"url": URL}).plan["steps"][0]["action"], "request")

    def test_env_file_never_overrides_and_returns_only_names(self):
        with tempfile.TemporaryDirectory() as tmp:
            f = Path(tmp) / ".env"
            f.write_text('# comment\nTB_AI_PROVIDER=mock\nexport TB_AI_MODEL="m1"\nOPENAI_API_KEY=\nBROKEN\n',
                         encoding="utf-8")
            os.environ["TB_AI_MODEL"] = "already"
            self.assertEqual(load_env(f), ["TB_AI_PROVIDER"])
            self.assertEqual(os.environ["TB_AI_MODEL"], "already")
            self.assertNotIn("OPENAI_API_KEY", os.environ)       # empty values are skipped
            self.assertEqual(load_env(Path(tmp) / "missing.env"), [])


class CommandLineTests(Base):
    def run_cli(self, *args):
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            code = main(list(args))
        return code, out.getvalue()

    def test_ai_plan_writes_the_file_and_runs_nothing(self):
        self.use("ollama", "llama3.1")
        with tempfile.TemporaryDirectory() as tmp:
            target = Path(tmp) / "plan.json"
            code, out = self.run_cli("ai", "plan", "Log in and add the backpack", "--url", URL, "--out", str(target))
            self.assertEqual(code, 0, out)
            self.assertEqual(json.loads(target.read_text(encoding="utf-8"))["steps"][1]["value"], "env:TB_WEB_PASSWORD")
            self.assertIn("Please confirm", out)
            self.assertIn("review it", out)

    def test_ai_status_and_errors(self):
        code, out = self.run_cli("ai", "status")
        self.assertEqual(code, 0)
        self.assertIn("AI is off", out)
        code, out = self.run_cli("ai", "plan", "check", "--url", URL)
        self.assertEqual(code, 2)
        self.assertIn("TB_AI_PROVIDER", out)
        self.use("mock")
        code, out = self.run_cli("ai", "plan", '"Desk Lamp" is shown', "--url", URL)
        self.assertEqual(code, 0)
        self.assertIn("MOCK", out)
        self.assertIn("Nothing was run", out)


if __name__ == "__main__":
    unittest.main()


FAKE_COPILOT = Path(__file__).resolve().parent / "fakes" / "fake_copilot.py"


class CopilotTests(Base):
    """GitHub Copilot: the Copilot CLI (with a stand-in program) and copy and paste with Copilot Chat."""

    def setUp(self):
        super().setUp()
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.log = Path(self.tmp.name) / "call.json"
        os.environ["FAKE_COPILOT_LOG"] = str(self.log)
        p = mock.patch.object(providers.CopilotCLIProvider, "command",
                              lambda self: [sys.executable, str(FAKE_COPILOT)])
        p.start()
        self.addCleanup(p.stop)

    def test_copilot_cli_is_locked_down(self):
        self.use("github-copilot", "gpt-test")
        os.environ["COPILOT_ALLOW_ALL"] = "true"
        d = ai.draft_plan("Check the desk lamp is listed", "web", {"url": URL})
        self.assertEqual((d.provider, d.mock, d.plan["steps"][0]["target"]), ("copilot", False, "text=Desk Lamp"))
        self.assertIsNone(d.usage[0]["cost_usd"])                  # paid by the Copilot subscription: unknown
        call = json.loads(self.log.read_text(encoding="utf-8"))
        for flag in ("-s", "--no-ask-user", "--deny-tool=shell", "--deny-tool=write", "--deny-tool=url", "--model=gpt-test"):
            self.assertIn(flag, call["argv"])
        self.assertFalse(any(a.startswith("--allow") for a in call["argv"]))
        self.assertNotIn("desk lamp", " ".join(call["argv"]).lower())  # the prompt is never on the command line
        self.assertIn("Check the desk lamp is listed", call["stdin"])
        self.assertEqual(call["files"], [])                         # an empty folder, not the project
        self.assertNotEqual(Path(call["cwd"]).resolve(), Path.cwd().resolve())
        self.assertIsNone(call["allow_all"])                        # "allow everything" is never passed on
        self.assertFalse(Path(call["cwd"]).exists())                # and the folder is removed afterwards

    def test_copilot_cli_errors(self):
        self.use("copilot")
        os.environ["FAKE_COPILOT_MODE"] = "fail"
        with self.assertRaises(ai.AIError) as e:
            ai.draft_plan("check", "web", {"url": URL})
        self.assertIn("copilot login", str(e.exception))
        os.environ["TB_AI_MODEL"] = "gpt & del *"
        with self.assertRaises(ai.AISetupError):
            ai.draft_plan("check", "web", {"url": URL})

    def test_copilot_cli_not_installed(self):
        self.use("copilot")
        with mock.patch.object(providers.CopilotCLIProvider, "command", lambda self: None):
            self.assertFalse(ai.status()["configured"])
            self.assertIn("npm install -g @github/copilot", ai.status()["missing"][0])
            with self.assertRaises(ai.AISetupError):
                ai.get_provider()

    def test_copy_and_paste_works_with_ai_off(self):
        text = ai.paste_prompt("Check the desk lamp is listed", "web", {"url": URL})
        self.assertIn("Check the desk lamp is listed", text)
        self.assertIn("env:NAME", text)
        self.assertIn("```json", text)
        answer = "Sure! Here it is:\n```json\n" + json.dumps(GOOD_WEB) + "\n```\nLet me know."
        d = ai.plan_from_answer(answer, "add the backpack", "web", {"url": URL})
        self.assertEqual((d.provider, len(d.plan["steps"]), d.usage), ("chat", 5, []))
        self.assertEqual(d.questions, ["Set TB_WEB_PASSWORD"])
        self.assertEqual(ai.plan_from_answer(json.dumps(RISKY), "buy", "web", {"url": URL}).risky[0]["step"], 6)
        with self.assertRaises(ai.PasteProblem) as e:
            ai.plan_from_answer(json.dumps(BAD), "x", "web", {"url": URL})
        self.assertIn("fly", e.exception.fix_prompt)
        self.assertNotIn("The plan has problems", e.exception.fix_prompt)
        for junk in ("", "I cannot help with that.", "{not json}"):
            with self.assertRaises(ai.AIError):
                ai.plan_from_answer(junk, "x", "web", {"url": URL})
        self.assertEqual(FakeAI.log, [])                            # nothing was sent anywhere

    def test_copy_and_paste_command_line(self):
        with tempfile.TemporaryDirectory() as tmp:
            prompt_file, answer, plan_file = Path(tmp) / "p.txt", Path(tmp) / "a.txt", Path(tmp) / "plan.json"
            out = io.StringIO()
            with contextlib.redirect_stdout(out), contextlib.redirect_stderr(io.StringIO()):
                self.assertEqual(main(["ai", "prompt", "check the lamp", "--url", URL, "--out", str(prompt_file)]), 0)
            self.assertIn("check the lamp", prompt_file.read_text(encoding="utf-8"))
            answer.write_text("```json\n" + json.dumps(GOOD_WEB) + "\n```", encoding="utf-8")
            with contextlib.redirect_stdout(io.StringIO()) as o:
                self.assertEqual(main(["ai", "plan", "check the lamp", "--url", URL, "--answer-file", str(answer),
                                       "--out", str(plan_file)]), 0)
            self.assertIn("pasted from a chat", o.getvalue())
            self.assertEqual(len(json.loads(plan_file.read_text(encoding="utf-8"))["steps"]), 5)
            answer.write_text(json.dumps(BAD), encoding="utf-8")
            with contextlib.redirect_stdout(io.StringIO()) as o:
                self.assertEqual(main(["ai", "plan", "x", "--url", URL, "--answer-file", str(answer)]), 2)
            self.assertIn("Paste this back into the chat", o.getvalue())
