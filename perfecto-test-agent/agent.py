"""Perfecto test-code agent.

Describe a test action in plain English; the agent reads your Perfecto/Appium project,
writes the Java test and page-object code for it, and compiles it with Maven until it builds.

    python agent.py "add two products to the cart and check the cart total"
    python agent.py --dry-run "check the locked-out user error"   # show code, change nothing
    python agent.py                                             # interactive: one action per line
"""

from __future__ import annotations

import argparse
import difflib
import os
import shutil
import subprocess
import sys
import tempfile
from datetime import datetime
from pathlib import Path

import anthropic
from anthropic import beta_tool

MODEL = "claude-opus-5-5"
DEFAULT_PROJECT = Path(__file__).resolve().parent.parent / "perfecto-android-tests"

# What the agent may change. Everything else in the project is read-only to it.
WRITABLE_PREFIXES = ("src/test/java/",)
WRITABLE_FILES = ("testng.xml",)
PROTECTED_PREFIXES = ("src/test/java/com/example/base/",)  # Perfecto connection + config: never changed by the agent
SKIP_DIRS = {"target", ".git", ".idea", ".vscode", ".agent-backups"}
MAX_READ_BYTES = 200_000

SYSTEM_PROMPT = """\
You write automated mobile tests for a Java + Appium + TestNG project that runs on the Perfecto device cloud.
The user gives you one test action in plain English; you turn it into working code in their project.

How the project is organised:
- base/BaseTest.java opens a Perfecto Android device before each test and closes it after. Tests extend BaseTest
  and call step("...") before each logical step so it shows in the Perfecto report.
- pages/ holds one page object per screen. They extend BasePage, which has the helpers id("shortId"), text("..."),
  tap, type, textOf, waitFor, isShown, scrollTo("shortId"), hideKeyboard, plus header actions (openLoginFromMenu,
  openCart, cartCount).
- tests/TestData.java holds demo users and test data; tests/*Test.java hold the tests.
- testng.xml lists the test classes that run.
- app-elements.md lists every known screen and element id of the app under test.

How to work:
1. Read app-elements.md and the page and test files the action touches before writing anything.
2. Reuse existing page methods. Add a method to an existing page, or a new page class, only when the action needs it.
   Add the test to the test class it belongs with, or a new class (then add it to testng.xml).
3. Use only element ids from app-elements.md or the existing pages. If the action needs an element or screen that is
   not documented, do not guess an id: write the locator as id("TODO_findWithAppiumInspector") with a // TODO comment,
   and say so in your final answer.
4. Put test data in TestData. Never put real credentials, tokens or personal data in code; only the app's demo users.
5. Write whole files with write_file, then run compile_project. If it fails, fix the errors and compile again.
   The code must compile before you finish.
6. Keep changes focused on the requested action; don't refactor unrelated code.

Your final answer is short plain text (no Markdown headings): which files you changed and why, the new test method
name(s), the command to run them (mvn test -Dtest=ClassName#methodName), and any TODOs the user must fill in.
The full code is printed to the user separately, so don't repeat it.
"""


class Workspace:
    """The project folder the agent works in, with path checks and a record of what it changed."""

    def __init__(self, root: Path, backup_dir: Path | None):
        self.root = root.resolve()
        self.backup_dir = backup_dir  # where originals are copied before the first overwrite (None = don't)
        self.originals: dict[str, str | None] = {}  # rel path -> content before the first write (None = new file)

    def rel(self, path: str) -> str:
        p = (self.root / path.replace("\\", "/").lstrip("/")).resolve()
        if p != self.root and self.root not in p.parents:
            raise ValueError(f"'{path}' is outside the project folder.")
        return p.relative_to(self.root).as_posix()

    def is_writable(self, rel: str) -> bool:
        if rel.startswith(PROTECTED_PREFIXES):
            return False
        return (rel.startswith(WRITABLE_PREFIXES) and rel.endswith(".java")) or rel in WRITABLE_FILES


def make_tools(ws: Workspace):
    @beta_tool
    def list_files() -> str:
        """List the project's source, config and documentation files (build output is skipped)."""
        lines = []
        for dirpath, dirnames, filenames in os.walk(ws.root):
            dirnames[:] = sorted(d for d in dirnames if d not in SKIP_DIRS)
            for name in sorted(filenames):
                rel = (Path(dirpath) / name).relative_to(ws.root).as_posix()
                if rel.endswith((".java", ".xml", ".properties", ".md")):
                    lines.append(rel + ("  [writable]" if ws.is_writable(rel) else ""))
        return "\n".join(lines) or "(no files found)"

    @beta_tool
    def read_file(path: str) -> str:
        """Read a text file from the project.

        Args:
            path: Path relative to the project folder, e.g. src/test/java/com/example/pages/BasePage.java
        """
        try:
            rel = ws.rel(path)
        except ValueError as e:
            return f"Error: {e}"
        p = ws.root / rel
        if not p.is_file():
            return f"Error: {rel} does not exist. Use list_files to see what exists."
        if p.stat().st_size > MAX_READ_BYTES:
            return f"Error: {rel} is too large to read."
        return p.read_text(encoding="utf-8", errors="replace")

    @beta_tool
    def write_file(path: str, content: str) -> str:
        """Create or overwrite a file with the complete new content. Only Java files under src/test/java/ and
        testng.xml can be written.

        Args:
            path: Path relative to the project folder.
            content: The whole file content (not a fragment).
        """
        try:
            rel = ws.rel(path)
        except ValueError as e:
            return f"Error: {e}"
        if not ws.is_writable(rel):
            return (f"Error: {rel} is read-only for this agent. You may write .java files under src/test/java/ "
                    "(except the base/ package) and testng.xml.")
        p = ws.root / rel
        if rel not in ws.originals:
            ws.originals[rel] = p.read_text(encoding="utf-8") if p.exists() else None
            if ws.originals[rel] is not None and ws.backup_dir:
                saved = ws.backup_dir / rel
                saved.parent.mkdir(parents=True, exist_ok=True)
                saved.write_text(ws.originals[rel], encoding="utf-8")
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(content, encoding="utf-8")
        print(f"  - wrote {rel}")
        return f"Wrote {rel} ({len(content.splitlines())} lines)."

    @beta_tool
    def compile_project() -> str:
        """Compile the project's main and test code with Maven (mvn test-compile). Does not run tests or contact
        Perfecto. Returns 'BUILD OK' or the compiler errors."""
        mvn = shutil.which("mvn") or shutil.which("mvn.cmd")
        if not mvn:
            return "Error: Maven (mvn) is not on PATH, so the code can't be compiled here."
        print("  - compiling with Maven...")
        try:
            proc = subprocess.run(
                [mvn, "-q", "-B", "test-compile"], cwd=ws.root, capture_output=True,
                text=True, encoding="utf-8", errors="replace", timeout=600,
            )
        except subprocess.TimeoutExpired:
            return "Error: Maven took more than 10 minutes."
        if proc.returncode == 0:
            print("  - build OK")
            return "BUILD OK"
        out = (proc.stdout + proc.stderr).splitlines()
        errors = [line for line in out if "ERROR" in line or "error:" in line][:60]
        print("  - build failed, fixing...")
        return "BUILD FAILED\n" + "\n".join(errors or out[-60:])

    return [list_files, read_file, write_file, compile_project]


def show_changes(ws: Workspace, project: Path) -> None:
    for rel, before in ws.originals.items():
        after = (ws.root / rel).read_text(encoding="utf-8")
        print("\n" + "=" * 78)
        if before is None:
            print(f"NEW FILE: {rel}\n" + "=" * 78)
            print(after)
        else:
            print(f"CHANGED: {rel}\n" + "=" * 78)
            diff = difflib.unified_diff(before.splitlines(), after.splitlines(),
                                        f"a/{rel}", f"b/{rel}", lineterm="", n=3)
            print("\n".join(diff) or "(no difference)")


def run_action(client: anthropic.Anthropic, project: Path, action: str, dry_run: bool) -> None:
    tmp = None
    if dry_run:
        # Work on a throwaway copy so the real project is never touched, but compiling still works.
        tmp = Path(tempfile.mkdtemp(prefix="perfecto-agent-"))
        shutil.copytree(project, tmp / "project", ignore=shutil.ignore_patterns(*SKIP_DIRS))
        ws = Workspace(tmp / "project", backup_dir=None)
    else:
        ws = Workspace(project, backup_dir=project / ".agent-backups" / datetime.now().strftime("%Y%m%d-%H%M%S"))

    print(f"\nAction: {action}\n")
    runner = client.beta.messages.tool_runner(
        model=MODEL,
        max_tokens=16000,
        max_iterations=30,
        system=SYSTEM_PROMPT,
        tools=make_tools(ws),
        output_config={"effort": "high"},
        # If Claude Opus 5.5 declines a request, the API retries it on a suitable fallback model.
        betas=["server-side-fallback-2026-07-01"],
        fallbacks="default",
        messages=[{"role": "user", "content": action}],
    )

    final = None
    try:
        for message in runner:
            final = message
            for block in message.content:
                if block.type == "tool_use" and block.name in ("list_files", "read_file"):
                    target = block.input.get("path", "") if isinstance(block.input, dict) else ""
                    print(f"  - {block.name} {target}".rstrip())

        if final is not None and final.stop_reason == "refusal":
            print("\nThe model declined this request. Try rephrasing the action.")
        elif final is not None and final.stop_reason == "tool_use":
            print("\nStopped after the maximum number of steps. Review the changes below before using them.")

        if ws.originals:
            show_changes(ws, project)
        else:
            print("\n(No files were written.)")

        summary = "".join(b.text for b in (final.content if final else []) if b.type == "text").strip()
        if summary:
            print("\n" + "-" * 78 + "\n" + summary)

        if ws.backup_dir and ws.backup_dir.exists():
            print(f"\nBackups of the files as they were before: {ws.backup_dir}")
        if dry_run:
            print("\nDry run: your project was not changed.")
    finally:
        if tmp:
            shutil.rmtree(tmp, ignore_errors=True)


def main() -> int:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")  # Windows consoles default to cp1252
    parser = argparse.ArgumentParser(description="Generate Perfecto/Appium test code from a plain-English action.")
    parser.add_argument("action", nargs="*", help="The test action, e.g. 'add a product to the cart and remove it'")
    parser.add_argument("--project", type=Path, default=DEFAULT_PROJECT, help=f"Test project folder (default: {DEFAULT_PROJECT})")
    parser.add_argument("--dry-run", action="store_true", help="Show the code without changing the project")
    args = parser.parse_args()

    project = args.project.resolve()
    if not (project / "pom.xml").is_file():
        print(f"Can't find a Maven project at {project}. Use --project to point at it.")
        return 1

    client = anthropic.Anthropic()  # uses ANTHROPIC_API_KEY, or an `ant auth login` sign-in

    actions = [" ".join(args.action)] if args.action else None
    try:
        if actions:
            run_action(client, project, actions[0], args.dry_run)
        else:
            print("Perfecto test agent. Type a test action and press Enter (empty line to quit).")
            while True:
                try:
                    action = input("\nAction> ").strip()
                except EOFError:
                    break
                if not action:
                    break
                run_action(client, project, action, args.dry_run)
    except anthropic.AuthenticationError:
        print("\nNot signed in to the Claude API. Set ANTHROPIC_API_KEY (see README.md) and try again.")
        return 1
    except anthropic.PermissionDeniedError as e:
        print(f"\nThe API refused access: {e.message}")
        return 1
    except anthropic.RateLimitError:
        print("\nRate limited by the API even after retries. Wait a minute and try again.")
        return 1
    except anthropic.APIStatusError as e:
        print(f"\nAPI error {e.status_code}: {e.message}")
        return 1
    except anthropic.APIConnectionError:
        print("\nCouldn't reach the Claude API. Check your internet connection.")
        return 1
    except KeyboardInterrupt:
        print("\nStopped.")
        return 130
    return 0


if __name__ == "__main__":
    sys.exit(main())
