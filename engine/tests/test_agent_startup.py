"""test-agent/agent.py starts with the locked packages and fits the Claude package. No key, no network, no Claude call.

    cd engine
    python -m unittest tests.test_agent_startup
"""
import ast
import importlib.util
import inspect
import os
import re
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
AGENT = ROOT / "test-agent" / "agent.py"
HAS_CLAUDE = importlib.util.find_spec("anthropic") is not None


def packages(path):
    """The packages a script imports that are not part of Python."""
    tree = ast.parse(path.read_text(encoding="utf-8"), feature_version=(3, 11))
    names = {a.name for n in ast.walk(tree) if isinstance(n, ast.Import) for a in n.names}
    names |= {n.module for n in ast.walk(tree) if isinstance(n, ast.ImportFrom)}
    return {n.split(".")[0] for n in names} - sys.stdlib_module_names


class AgentLockTests(unittest.TestCase):

    def test_only_what_the_scripts_import_is_asked_for(self):
        self.assertEqual(packages(AGENT), {"anthropic"})
        self.assertEqual(packages(ROOT / "test-agent" / "test_buddy.py"), set())
        wanted = [line for line in (ROOT / "requirements" / "agent.in").read_text(encoding="utf-8").splitlines()
                  if line and not line.startswith("#")]
        self.assertEqual(wanted[0], "-r ../test-agent/requirements.txt")
        self.assertEqual([re.split(r"[<>=]", w)[0] for w in wanted[1:]], ["pip"])

    def test_the_agent_uses_the_versions_the_tests_run_with(self):
        def pins(name):
            return dict(re.findall(r"^([a-z0-9-]+)==(\S+)", (ROOT / "requirements" / name).read_text(encoding="utf-8"), re.M))
        agent, ci = pins("agent-py311.lock"), pins("ci-py311.lock")
        self.assertIn("anthropic", agent)
        self.assertEqual(agent, {name: ci.get(name) for name in agent})


@unittest.skipUnless(HAS_CLAUDE, "the Claude package is not installed")
class AgentStartupTests(unittest.TestCase):

    def run_agent(self, *args):
        env = {k: v for k, v in os.environ.items() if not k.startswith("ANTHROPIC_")}
        return subprocess.run([sys.executable, "-B", str(AGENT), *args], capture_output=True, text=True, encoding="utf-8",
                              env=env, timeout=120, stdin=subprocess.DEVNULL)

    def test_it_starts(self):
        done = self.run_agent("--help")
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertIn("--dry-run", done.stdout)

    def test_it_stops_plainly_without_a_project(self):
        with tempfile.TemporaryDirectory() as tmp:
            done = self.run_agent("--project", tmp, "a test")
        self.assertEqual(done.returncode, 1, done.stderr)
        self.assertIn("Can't find a Maven project", done.stdout)

    def test_the_claude_package_has_everything_it_uses(self):
        import anthropic
        tree = ast.parse(AGENT.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if isinstance(node, ast.Attribute) and isinstance(node.value, ast.Name) and node.value.id == "anthropic":
                self.assertTrue(hasattr(anthropic, node.attr), node.attr)
        call = next(n for n in ast.walk(tree) if isinstance(n, ast.Call) and getattr(n.func, "attr", "") == "tool_runner")
        accepted = inspect.signature(anthropic.Anthropic(api_key="not-a-key").beta.messages.tool_runner).parameters
        self.assertEqual({k.arg for k in call.keywords} - set(accepted), set())


if __name__ == "__main__":
    unittest.main()
