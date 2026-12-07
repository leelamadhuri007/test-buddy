"""Free test-code helper: no API key, no credits.

It does the same job as agent.py, but the AI part happens in the free Claude chat at claude.ai,
and you carry the text across with copy and paste:

    1. You describe a test.  The helper builds one message with your project's code and copies it.
    2. You paste it into claude.ai, send it, and copy Claude's answer (the Copy button under it).
    3. The helper reads the answer, compiles it in a scratch copy, shows you the changes,
       and saves them into your project when you say yes (originals are backed up first).

    python test_buddy.py "sort products by price high to low and check the first price is the highest"
    python test_buddy.py --dry-run "..."     # check and show the code, but don't save it
    python test_buddy.py                     # asks you for the test

Only Python's standard library is used, so there's nothing to install.
"""

from __future__ import annotations

import argparse
import difflib
import os
import re
import shutil
import subprocess
import sys
import tempfile
from datetime import datetime
from pathlib import Path

DEFAULT_PROJECT = Path(__file__).resolve().parent.parent / "perfecto-android-tests"
WORK_DIR = Path(__file__).resolve().parent / "test-buddy-files"  # prompt.txt / answer.txt live here
CHAT_URL = "https://claude.ai/new"
MAX_FIX_ROUNDS = 3

# Same limits as agent.py: what Claude's answer may change.
WRITABLE_PREFIXES = ("src/test/java/",)
WRITABLE_FILES = ("testng.xml",)
PROTECTED_PREFIXES = ("src/test/java/com/example/base/",)  # device connection + config: never changed
SKIP_DIRS = {"target", ".git", ".idea", ".vscode", ".agent-backups"}
CONTEXT_SUFFIXES = (".java", ".md", ".xml")
CONTEXT_SKIP = {"README.md", "pom.xml"}

INSTRUCTIONS = """\
You write automated mobile tests for a Java + Appium + TestNG project (Page Object Model). I will paste the
project's files below. Turn my test idea into working code in this project.

How the project is organised:
- base/BaseTest.java opens an Android device before each test and closes it after. Tests extend BaseTest and call
  step("...") before each logical step.
- pages/ holds one page object per screen. They extend BasePage, which has the helpers id("shortId"), text("..."),
  tap, type, textOf, waitFor, isShown, scrollTo("shortId"), hideKeyboard, plus header actions (openLoginFromMenu,
  openCart, cartCount).
- tests/TestData.java holds demo users and test data; tests/*Test.java hold the tests.
- testng.xml lists the test classes that run.
- app-elements.md lists every known screen and element id of the app under test.

Rules:
1. Reuse existing page methods. Add a page method, or a new page class, only when the test needs it. Add the test
   to the test class it belongs with, or a new class (then also add it to testng.xml).
2. Use only element ids from app-elements.md or the existing pages. If the test needs an element that is not
   documented, do not guess: write id("TODO_findWithAppiumInspector") with a // TODO comment and say so.
3. Put test data in TestData. Only the app's demo users; never real credentials or personal data.
4. You may change only .java files under src/test/java/ (but NOT the base/ package) and testng.xml.
5. Keep changes focused on my test idea; don't refactor unrelated code.

ANSWER FORMAT (important: a program reads your answer, so follow it exactly).
For every file you create or change, give the COMPLETE file (never a fragment or "..."), like this:

===FILE: src/test/java/com/example/pages/ExamplePage.java===
```java
(the whole file)
```
===END FILE===

After the files, finish with:

===SUMMARY===
Two or three plain sentences: what you changed, the new test method name, and any TODOs.
===END SUMMARY===

Write nothing else outside these blocks.
"""

FIX_TEMPLATE = """\
Your code doesn't compile. These are the compiler errors:

{errors}

Please send the corrected files again, complete, in exactly the same ===FILE: ...=== / ===END FILE=== format,
followed by the ===SUMMARY=== block.
"""


# ---------------------------------------------------------------- clipboard

def copy_to_clipboard(text: str) -> bool:
    try:
        if sys.platform == "win32":
            # Set-Clipboard keeps every character intact (clip.exe would add a stray byte-order mark).
            WORK_DIR.mkdir(exist_ok=True)
            tmp = WORK_DIR / "clipboard.txt"
            tmp.write_text(text, encoding="utf-8")
            path = str(tmp).replace("'", "''")
            subprocess.run(["powershell", "-NoProfile", "-Command",
                            f"Set-Clipboard -Value (Get-Content -Raw -Encoding UTF8 -LiteralPath '{path}')"],
                           check=True, capture_output=True)
            tmp.unlink(missing_ok=True)
            return True
        if sys.platform == "darwin":
            subprocess.run(["pbcopy"], input=text.encode("utf-8"), check=True)
            return True
        import tkinter
        root = tkinter.Tk()
        root.withdraw()
        root.clipboard_clear()
        root.clipboard_append(text)
        root.update()
        root.destroy()
        return True
    except Exception:
        return False


def read_clipboard() -> str:
    try:
        import tkinter
        root = tkinter.Tk()
        root.withdraw()
        text = root.clipboard_get()
        root.destroy()
        return text
    except Exception:
        pass
    if sys.platform == "win32":
        try:
            out = subprocess.run(
                ["powershell", "-NoProfile", "-Command",
                 "[Console]::OutputEncoding=[Text.Encoding]::UTF8; Get-Clipboard -Raw"],
                capture_output=True, check=True)
            return out.stdout.decode("utf-8", errors="replace")
        except Exception:
            pass
    return ""


# ---------------------------------------------------------------- project files

def rel_path(root: Path, path: str) -> str:
    p = (root / path.strip().replace("\\", "/").lstrip("/")).resolve()
    if p != root and root not in p.parents:
        raise ValueError(f"'{path}' is outside the project folder")
    return p.relative_to(root).as_posix()


def is_writable(rel: str) -> bool:
    if rel.startswith(PROTECTED_PREFIXES):
        return False
    return (rel.startswith(WRITABLE_PREFIXES) and rel.endswith(".java")) or rel in WRITABLE_FILES


def context_files(project: Path) -> list[str]:
    files = []
    for dirpath, dirnames, filenames in os.walk(project):
        dirnames[:] = sorted(d for d in dirnames if d not in SKIP_DIRS and not d.startswith("."))
        for name in sorted(filenames):
            if name.endswith(CONTEXT_SUFFIXES) and name not in CONTEXT_SKIP:
                files.append((Path(dirpath) / name).relative_to(project).as_posix())
    # The element guide first, then pages, then tests: the order Claude needs them in.
    order = lambda r: (0 if r.endswith(".md") else 1 if "/base/" in r else 2 if "/pages/" in r else 3, r)
    return sorted(files, key=order)


def build_prompt(project: Path, action: str) -> str:
    parts = [INSTRUCTIONS, f"MY TEST IDEA: {action}\n", "PROJECT FILES:"]
    for rel in context_files(project):
        text = (project / rel).read_text(encoding="utf-8", errors="replace")
        lang = "java" if rel.endswith(".java") else "xml" if rel.endswith(".xml") else "markdown"
        note = "" if is_writable(rel) else "  (read-only)"
        parts.append(f"\n--- {rel}{note} ---\n```{lang}\n{text.rstrip()}\n```")
    parts.append(f"\nREMINDER: answer only with ===FILE=== blocks and the ===SUMMARY=== block. Test idea: {action}")
    return "\n".join(parts)


# ---------------------------------------------------------------- reading Claude's answer

FILE_RE = re.compile(r"===\s*FILE:\s*(.+?)\s*===\s*\n(.*?)\n[ \t]*===\s*END FILE\s*===", re.DOTALL)
SUMMARY_RE = re.compile(r"===\s*SUMMARY\s*===\s*\n(.*?)(?:\n\s*===\s*END SUMMARY\s*===|$)", re.DOTALL)
FENCE_RE = re.compile(r"^\s*```[\w+-]*[ \t]*\n(.*?)\n\s*```\s*$", re.DOTALL)


def parse_answer(answer: str, project: Path) -> tuple[dict[str, str], str, list[str]]:
    """Returns ({rel path: new content}, summary, problems)."""
    files, problems = {}, []
    answer = answer.replace("\r\n", "\n")
    for raw_path, body in FILE_RE.findall(answer):
        raw_path = raw_path.strip().strip("`*")
        fenced = FENCE_RE.match(body)
        content = (fenced.group(1) if fenced else body).strip("\n") + "\n"
        try:
            rel = rel_path(project, raw_path)
        except ValueError as e:
            problems.append(str(e))
            continue
        if not is_writable(rel):
            problems.append(f"{rel} is read-only for this helper, so that change was ignored")
            continue
        if "..." in content and len(content) < 200:
            problems.append(f"{rel} looks like a fragment, not a whole file, so it was ignored")
            continue
        files[rel] = content
    m = SUMMARY_RE.search(answer)
    return files, (m.group(1).strip() if m else ""), problems


# ---------------------------------------------------------------- compile, diff, save

def compile_with(project: Path, files: dict[str, str]) -> tuple[bool, str]:
    mvn = shutil.which("mvn") or shutil.which("mvn.cmd")
    if not mvn:
        return False, "Maven (mvn) is not on PATH, so the code can't be compiled."
    tmp = Path(tempfile.mkdtemp(prefix="test-buddy-"))
    try:
        copy = tmp / "project"
        shutil.copytree(project, copy, ignore=shutil.ignore_patterns(*SKIP_DIRS))
        for rel, content in files.items():
            (copy / rel).parent.mkdir(parents=True, exist_ok=True)
            (copy / rel).write_text(content, encoding="utf-8")
        print("  compiling in a scratch copy (your project isn't touched)...")
        proc = subprocess.run([mvn, "-q", "-B", "test-compile"], cwd=copy, capture_output=True,
                              text=True, encoding="utf-8", errors="replace", timeout=600)
        if proc.returncode == 0:
            return True, ""
        lines = (proc.stdout + proc.stderr).splitlines()
        prefixes = ("/" + copy.as_posix() + "/", str(copy) + os.sep, copy.as_posix() + "/")  # longest first
        errors = []
        for ln in lines:
            if "ERROR" not in ln and "error:" not in ln:
                continue
            for pre in prefixes:
                ln = ln.replace(pre, "")
            if ln.strip() in ("[ERROR]", "") or any(s in ln for s in ("Help 1", "-e switch", "-X switch",
                                                                       "For more information", "Failed to execute goal")):
                continue
            errors.append(ln)
        return False, "\n".join(errors[:40] or lines[-40:])
    except subprocess.TimeoutExpired:
        return False, "Maven took more than 10 minutes."
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def show_changes(project: Path, files: dict[str, str]) -> None:
    for rel, after in files.items():
        p = project / rel
        print("\n" + "=" * 78)
        if not p.exists():
            print(f"NEW FILE: {rel}\n" + "=" * 78 + "\n" + after)
            continue
        before = p.read_text(encoding="utf-8")
        print(f"CHANGED: {rel}\n" + "=" * 78)
        diff = difflib.unified_diff(before.splitlines(), after.splitlines(), f"a/{rel}", f"b/{rel}", lineterm="", n=3)
        print("\n".join(diff) or "(no difference)")


def save(project: Path, files: dict[str, str]) -> Path:
    backup = project / ".agent-backups" / datetime.now().strftime("%Y%m%d-%H%M%S")
    for rel, content in files.items():
        p = project / rel
        if p.exists():
            (backup / rel).parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(p, backup / rel)
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(content, encoding="utf-8")
        print(f"  saved {rel}")
    return backup


# ---------------------------------------------------------------- the copy-paste loop

def ask(prompt: str) -> str:
    try:
        return input(prompt).strip()
    except EOFError:
        return "q"


def hand_over(text: str, what: str, first: bool) -> None:
    WORK_DIR.mkdir(exist_ok=True)
    prompt_file = WORK_DIR / "prompt.txt"
    prompt_file.write_text(text, encoding="utf-8")
    copied = copy_to_clipboard(text)
    print("\n" + "-" * 78)
    if copied:
        print(f"STEP 1: {what} is copied to your clipboard.")
    else:
        print(f"STEP 1: open {prompt_file} and copy everything in it (Ctrl+A, Ctrl+C).")
    if first:
        print(f"STEP 2: open {CHAT_URL} , paste with Ctrl+V and press Enter.")
    else:
        print("STEP 2: paste it into the SAME claude.ai chat (Ctrl+V) and press Enter.")
    print("STEP 3: when Claude has finished, click the Copy button under its answer.")
    print("STEP 4: come back here and just press Enter. Do NOT paste the answer here: the helper reads it")
    print("        from the clipboard by itself.")
    print("-" * 78)


def get_answer(answer_file: Path | None) -> str | None:
    while True:
        if answer_file:
            reply = ask("Press Enter to read the answer file (q to quit): ")
            if reply.lower() == "q":
                return None
            return answer_file.read_text(encoding="utf-8", errors="replace")
        reply = ask("Copied Claude's answer? Just press Enter, don't paste (f = use a file instead, q = quit): ")
        if reply.lower() == "q":
            return None
        if reply.lower() == "f":
            WORK_DIR.mkdir(exist_ok=True)
            f = WORK_DIR / "answer.txt"
            f.write_text("", encoding="utf-8")
            if sys.platform == "win32":
                subprocess.Popen(["notepad", str(f)])
            print(f"Paste Claude's whole answer into {f}, save it (Ctrl+S), close Notepad.")
            ask("Then press Enter here: ")
            return f.read_text(encoding="utf-8", errors="replace")
        text = read_clipboard()
        if "===FILE:" in text.replace("=== FILE:", "===FILE:"):
            return text
        print("The clipboard doesn't hold Claude's answer yet. Use the Copy button under Claude's reply, then try again.")


def run(project: Path, action: str, dry_run: bool, answer_file: Path | None) -> int:
    hand_over(build_prompt(project, action), "Your request (with your project's code)", first=True)
    for round_no in range(MAX_FIX_ROUNDS + 1):
        answer = get_answer(answer_file)
        if answer is None:
            print("Stopped. Nothing was changed.")
            return 1
        files, summary, problems = parse_answer(answer, project)
        for p in problems:
            print(f"  note: {p}")
        if not files:
            print("\nNo files found in that answer. Check you copied Claude's whole reply with the Copy button,"
                  " or ask Claude to 'use the ===FILE=== answer format', then try again.")
            continue
        print(f"\nRead {len(files)} file(s) from Claude's answer.")
        ok, errors = compile_with(project, files)
        if ok:
            print("  build OK")
            show_changes(project, files)
            if summary:
                print("\n" + "-" * 78 + "\n" + summary)
            if dry_run:
                print("\nDry run: your project was not changed.")
                return 0
            if ask("\nSave these changes into your project? (y/n): ").lower() not in ("y", "yes"):
                print("Not saved. Your project was not changed.")
                return 0
            backup = save(project, files)
            if backup.exists():
                print(f"Backups of the files as they were before: {backup}")
            print("Done. Run the test with the mvn command from the summary above.")
            return 0
        print("  build FAILED:\n" + errors)
        if round_no == MAX_FIX_ROUNDS:
            break
        hand_over(FIX_TEMPLATE.format(errors=errors), "A message asking Claude to fix the errors", first=False)
    print(f"\nStill not compiling after {MAX_FIX_ROUNDS} fixes. Nothing was saved. Try describing the test differently.")
    return 1


def main() -> int:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")  # Windows consoles default to cp1252
    parser = argparse.ArgumentParser(description="Write test code with the free claude.ai chat (copy and paste, no API key).")
    parser.add_argument("action", nargs="*", help="The test idea, e.g. 'sort products by price high to low'")
    parser.add_argument("--project", type=Path, default=DEFAULT_PROJECT, help=f"Test project folder (default: {DEFAULT_PROJECT})")
    parser.add_argument("--dry-run", action="store_true", help="Check and show the code, but don't save it")
    parser.add_argument("--answer-file", type=Path, help="Read Claude's answer from this file instead of the clipboard")
    args = parser.parse_args()

    project = args.project.resolve()
    if not (project / "pom.xml").is_file():
        print(f"Can't find a Maven project at {project}. Use --project to point at it.")
        return 1
    action = " ".join(args.action).strip() or ask("Describe the test you want: ")
    if not action or action.lower() == "q":
        return 1
    try:
        return run(project, action, args.dry_run, args.answer_file)
    except KeyboardInterrupt:
        print("\nStopped. Nothing was changed.")
        return 130


if __name__ == "__main__":
    sys.exit(main())
