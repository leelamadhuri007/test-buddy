"""Test Buddy is not on PyPI, so nothing may tell people to install it by its bare name: anyone could register that name.

    cd engine
    python -m unittest tests.test_install_instructions
"""
import re
import subprocess
import sys
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[2]
COMMAND = re.compile(r"\b(?:pipx?|uv)\b[^\n`]*?\b(?:install|add)\b([^\n`]*)")        # up to the end of the line or `code`
NAME = re.compile(r"(?<![\w./-])(?<!-m )testbuddy(?:-web)?(?![\w./-])(?:\[[^\]]*\])?"
                  r"(?P<ours>\s*@\s*git\+https://github\.com/leelamadhuri007/test-buddy)?")


def from_pypi(line):
    """Does this line tell someone to install testbuddy by name only (so from PyPI)?"""
    return any(not name["ours"] for command in COMMAND.finditer(line) for name in NAME.finditer(command[1]))


class InstallInstructionTests(unittest.TestCase):

    def test_the_search_itself_works(self):
        for line in ("pip install testbuddy", 'pip install "testbuddy[claude]"', "pip install testbuddy[...]",
                     "Run `pip install testbuddy-web` first", "pipx install testbuddy", "uv pip install testbuddy",
                     'pip install \\"testbuddy[claude]\\"', "python -m pip install -U testbuddy==1.0"):
            self.assertTrue(from_pypi(line), line)
        for line in ('pip install "testbuddy[web] @ git+https://github.com/leelamadhuri007/test-buddy.git"',
                     "pip install -e engine[claude]", "pip install playwright && python -m testbuddy run",
                     "Never run `pip install` with only the name `testbuddy`"):
            self.assertFalse(from_pypi(line), line)

    def test_no_file_suggests_installing_testbuddy_from_pypi(self):
        try:
            listed = subprocess.run(["git", "ls-files"], cwd=ROOT, capture_output=True, text=True, check=True).stdout
        except (OSError, subprocess.CalledProcessError):
            self.skipTest("not a git checkout")
        found = []
        for name in listed.splitlines():
            path = ROOT / name
            if path.is_file() and path.name != Path(__file__).name and path.suffix not in (".png", ".lock"):
                for n, line in enumerate(path.read_text(encoding="utf-8", errors="replace").splitlines(), 1):
                    if len(line) < 2000 and from_pypi(line):
                        found.append(f"{name}:{n}: {line.strip()}")
        self.assertGreater(len(listed.splitlines()), 100)
        self.assertEqual(found, [])

    def test_the_claude_message_gives_the_supported_way(self):
        from testbuddy.ai.providers import AISetupError, ClaudeProvider
        with mock.patch.dict(sys.modules, {"anthropic": None}), self.assertRaises(AISetupError) as e:
            ClaudeProvider().ask_json("s", "p", {})
        self.assertIn("pip install -e engine[claude]", str(e.exception))
        self.assertNotIn("testbuddy[", str(e.exception))


if __name__ == "__main__":
    unittest.main()
