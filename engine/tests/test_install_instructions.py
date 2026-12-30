"""Test Buddy is not on PyPI, so nothing may tell people to install it by its bare name: anyone could register that name.
Also: the Quick start in README.md names only commands, files, examples and buttons that exist, and the guides' links work.

    cd engine
    python -m unittest tests.test_install_instructions
"""
import json
import re
import subprocess
import tempfile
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
        self.assertIn('pip install -e "engine[claude]"', str(e.exception))      # quoted: zsh reads [...] as a pattern
        self.assertNotIn("testbuddy[", str(e.exception))


HEADING = re.compile(r"^#+ +(.+?) *$", re.M)
LINK = re.compile(r"\[[^\]]*\]\(([^)\s]+)\)")


def anchor(heading):
    """GitHub's anchor for a heading: lower case, punctuation dropped, spaces become dashes."""
    return re.sub(r"[^\w\- ]", "", heading.lower()).replace(" ", "-")


def broken_links(guide):
    """Relative links in a guide whose file, folder or #heading does not exist."""
    found = []
    for target in LINK.findall(guide.read_text(encoding="utf-8")):
        if re.match(r"[a-z]+:", target):                  # https:, mailto: ...
            continue
        name, _, part = target.partition("#")
        path = (guide.parent / name).resolve() if name else guide
        if not path.exists():
            found.append(target)
        elif part and (path.is_dir() or part not in {anchor(h) for h in
                                                     HEADING.findall(path.read_text(encoding="utf-8"))}):
            found.append(target)
    return found


class QuickStartTests(unittest.TestCase):
    """README.md's Quick start is what a new user follows to the first passing test, word for word."""

    def setUp(self):
        readme = (ROOT / "README.md").read_text(encoding="utf-8")
        self.quick = readme.partition("\n## Quick start (Windows)\n")[2].partition("\n## ")[0]
        self.assertIn("Create the first account", self.quick)
        self.commands = re.findall(r"```powershell\n(.*?)```", self.quick, re.S)

    def test_the_commands_in_order(self):
        self.assertEqual("".join(self.commands).splitlines(), [
            "powershell -ExecutionPolicy Bypass -File web\\setup.ps1",
            '$env:TB_WEB_PASSWORD = "buddy123"',
            '$env:TB_PLAN_VARIABLES = "TB_WEB_PASSWORD"',
            ".venv\\Scripts\\python -m testbuddy_web"])

    def test_the_setup_script_and_its_versions(self):
        script = (ROOT / "web" / "setup.ps1").read_text(encoding="utf-8")
        self.assertIn('"Done. Start Test Buddy with:"', script)
        self.assertIn("Done. Start Test Buddy with:", self.quick)
        self.assertIn("(3, 11)", script)
        for words in ("Python 3.11 or newer", "20.19", "22.12"):
            self.assertIn(words, self.quick)

    def test_setup_ends_with_the_commands_of_the_quick_start(self):
        ending = (ROOT / "web" / "setup.ps1").read_text(encoding="utf-8").partition('"Done. Start Test Buddy with:"')[2]
        self.assertEqual(re.findall(r"Write-Host '  (.+)'", ending), "".join(self.commands).splitlines()[1:])

    def test_macos_and_linux_have_the_same_steps_with_their_own_commands(self):
        script = (ROOT / "web" / "setup.sh").read_text(encoding="utf-8")
        unix = (ROOT / "README.md").read_text(encoding="utf-8").partition("\n## Quick start (macOS and Linux)\n")[2]
        commands = "".join(re.findall(r"```sh\n(.*?)```", unix.partition("\n## ")[0], re.S)).splitlines()
        self.assertEqual(commands, ["sh web/setup.sh", 'export TB_WEB_PASSWORD="buddy123"',
                                    'export TB_PLAN_VARIABLES="TB_WEB_PASSWORD"', ".venv/bin/python -m testbuddy_web"])
        ending = script.partition('"Done. Start Test Buddy with:"')[2]
        self.assertEqual(re.findall(r"echo '  (.+)'", ending), commands[1:])

    def test_setup_and_its_guide_give_the_same_download_size(self):
        sizes = [re.findall(r"about (\d+) MB", (ROOT / "web" / name).read_text(encoding="utf-8"))
                 for name in ("setup.ps1", "README.md")]
        self.assertEqual(len(sizes[0]), 1)
        self.assertEqual(sizes[0], sizes[1])

    def test_the_module_it_starts(self):
        module = re.search(r"python -m (\w+)", self.commands[-1])[1]
        self.assertTrue((ROOT / "web" / "backend" / module / "__main__.py").is_file(), module)

    def test_the_example_and_the_variable_it_reads(self):
        name = re.search(r"find \*\*(.+?)\*\* and click", self.quick, re.S)[1].replace("\n", " ")
        plans = [json.loads(f.read_text(encoding="utf-8")) for f in (ROOT / "engine" / "examples").glob("*.json")]
        plan = next((p for p in plans if p.get("name") == name), None)
        self.assertIsNotNone(plan, f"no example called {name!r} in engine/examples")
        self.assertEqual(plan["platform"], "web")
        self.assertIn(f"All {len(plan['steps'])} steps passed.", self.quick)
        self.assertIn("env:TB_WEB_PASSWORD", json.dumps(plan))
        self.assertIn('"buddy123"', (ROOT / "engine" / "examples" / "web-demo" / "index.html").read_text(encoding="utf-8"))

    def test_the_buttons_and_pages_it_names(self):
        pages = "".join(f.read_text(encoding="utf-8") for f in (ROOT / "web" / "frontend" / "src").rglob("*.jsx"))
        named = [" ".join(b.split()) for b in re.findall(r"\*\*(.+?)\*\*", self.quick, re.S)]   # bold may wrap
        for words in ("Create the first account", "▶ Run your first test", "Test plans", "Examples", "Add to my plans",
                      "▶ Run", "Open report", "▶ Run again"):
            self.assertIn(words, named)
            self.assertIn(words, pages)

    def test_the_guides_link_only_to_what_exists(self):
        for guide in (ROOT / "README.md", ROOT / "web" / "README.md", ROOT / "docs" / "android-setup.md"):
            self.assertEqual(broken_links(guide), [], guide.name)

    def test_the_android_guide_is_linked(self):
        for guide in ("README.md", "web/README.md", "engine/README.md"):
            self.assertIn("docs/android-setup.md)", (ROOT / guide).read_text(encoding="utf-8"), guide)
        page = (ROOT / "web" / "frontend" / "src" / "pages" / "Devices.jsx").read_text(encoding="utf-8")
        self.assertIn("'https://github.com/leelamadhuri007/test-buddy/blob/main/docs/android-setup.md'", page)
        self.assertIn("href={ANDROID_GUIDE}", page)

    def test_the_link_check_itself_works(self):
        self.assertEqual(anchor("The Java practice project (`android-tests`)"), "the-java-practice-project-android-tests")
        with tempfile.TemporaryDirectory() as folder:
            folder = Path(folder)
            (folder / "engine").mkdir()
            (folder / "README.md").write_text("# Test Buddy\n\n## Quick start (Windows)\n", encoding="utf-8")
            guide = folder / "guide.md"
            guide.write_text("[a](README.md#quick-start-windows) [b](README.md#no-such-part) [c](missing.md) "
                             "[d](https://example.test/x) [e](engine) [f](#test-buddy) [g](engine#x)", encoding="utf-8")
            self.assertEqual(broken_links(guide), ["README.md#no-such-part", "missing.md", "#test-buddy", "engine#x"])


class AndroidGuideTests(unittest.TestCase):
    """docs/android-setup.md: its commands are safe to paste into PowerShell, and name only what exists."""

    def setUp(self):
        self.guide = (ROOT / "docs" / "android-setup.md").read_text(encoding="utf-8")
        blocks = re.findall(r"```powershell\n(.*?)```", self.guide, re.S)
        self.commands = [line.strip() for line in "".join(blocks).splitlines()]
        self.pages = "".join(f.read_text(encoding="utf-8") for f in (ROOT / "web" / "frontend" / "src").rglob("*.jsx"))

    def test_powershell_can_run_them_and_appium_stays_on_this_computer(self):
        for command in self.commands:
            self.assertNotRegex(command, r"^(appium|npm)(\s|$)", "PowerShell may refuse it without .cmd")
            self.assertNotRegex(command, r"(?i)setx\s+path", "setx can cut off a long PATH")
        servers = [c for c in self.commands if re.match(r"appium\.cmd( -|$)", c)]
        self.assertEqual(servers, ["appium.cmd --address 127.0.0.1"])
        for command in ("npm.cmd install -g appium", "appium.cmd driver install uiautomator2",
                        "appium.cmd driver doctor uiautomator2", "adb devices"):
            self.assertIn(command, self.commands)

    def test_the_testbuddy_commands(self):
        from testbuddy import cli
        source = Path(cli.__file__).read_text(encoding="utf-8")
        used = re.findall(r"python -m testbuddy (\w+)", "\n".join(self.commands))
        self.assertEqual(used, ["devices", "doctor"])
        for name in used:
            self.assertIn(f'add_parser("{name}"', source)
        self.assertIn(".venv\\Scripts\\python -m testbuddy_web", self.commands)

    def test_the_ready_line_is_the_one_shown(self):
        from testbuddy.doctor import ANDROID_DRIVER, areas
        rows = [{"name": n, "ok": True, "detail": ""} for n in ("Android device", "Appium server", "Java")]
        rows += [{"name": ANDROID_DRIVER, "ok": True, "detail": "", "status": "ready"},
                 {"name": "Device cloud", "ok": None, "detail": ""}]
        [android] = [a for a in areas(rows) if a["name"] == "Android apps"]
        self.assertEqual(android["status"], "ready")
        self.assertIn(f"  Android apps: Ready ({android['detail']})\n", self.guide)
        self.assertIn(f"**{ANDROID_DRIVER}**", self.guide)

    def test_the_example_its_variables_and_the_app(self):
        plan = json.loads((ROOT / "engine" / "examples" / "demo-cart.json").read_text(encoding="utf-8"))
        self.assertIn(f"**{plan['name']}**", self.guide)
        self.assertIn(f"All {len(plan['steps'])} steps passed.", " ".join(self.guide.split()))
        self.assertIn("env:TB_DEMO_PASSWORD", json.dumps(plan))
        self.assertIn('$env:TB_PLAN_VARIABLES = "TB_WEB_PASSWORD,TB_DEMO_PASSWORD"', self.commands)
        self.assertIn("mda-2.3.0-27.apk", (ROOT / "README.md").read_text(encoding="utf-8"))
        self.assertIn("mda-2.3.0-27.apk", self.guide)

    def test_the_buttons_and_messages_it_names(self):
        for words in ("App file (.apk)", "Save settings", "Use this device", "Add to my plans", "▶ Run"):
            self.assertIn(words, self.guide)
            self.assertIn(words, self.pages)
        from testbuddy import diagnose
        source = Path(diagnose.__file__).read_text(encoding="utf-8")
        for title in ("Appium's Android driver is not installed", "Appium cannot find the Android SDK",
                      "Appium cannot find Java"):
            self.assertIn(f"*{title}*", self.guide)
            self.assertIn(f'"{title}"', source)

    def test_phone_and_emulator_are_separate(self):
        phone = self.guide.partition("\n### 2A: A real phone\n")[2].partition("\n### ")[0]
        emulator = self.guide.partition("\n### 2B: An emulator\n")[2].partition("\n## ")[0]
        self.assertIn("USB debugging", phone)
        self.assertNotIn("Virtual Device", phone)
        self.assertIn("Virtual Device Manager", emulator)
        self.assertNotIn("USB", emulator)


if __name__ == "__main__":
    unittest.main()
