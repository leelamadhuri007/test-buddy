# Test Buddy: free test helper (no API key, no credits)

`test_buddy.py` writes test code for the `perfecto-android-tests` project using the **free Claude chat at
claude.ai**. You carry the text between the helper and the chat with copy and paste. It costs nothing; you only
need a free claude.ai account.

| | `agent.py` | `test_buddy.py` |
|---|---|---|
| Needs | Claude Console account + paid API credits | free claude.ai account |
| Works by itself | yes | you copy and paste twice per test |
| Compiles and checks the code | yes | yes |
| Shows the changes, backs up and saves | yes | yes (asks before saving) |

## What you need

- **Python 3** (any recent version). Nothing else to install for the helper: it uses only Python's built-in parts.
- **Java 17 and Maven**, to compile the code (the same ones the tests use).
- A **free claude.ai account**.

Keep the two folders side by side, like this:

```
some-folder\
    perfecto-test-agent\      <- this folder (the helper)
    perfecto-android-tests\   <- the test project
```

## How to use it

Open a terminal in this folder and run (on Windows use `python`, or `py` if `python` isn't found):

```
python test_buddy.py "sort products by price high to low and check the first price is the highest"
```

Then follow what it prints:

1. **It copies your request** (your test idea plus your project's code) to the clipboard.
2. Open **https://claude.ai/new**, paste with **Ctrl+V**, and press **Enter**.
3. When Claude has finished, click the **Copy** button under its answer. Use the button rather than selecting
   the text, so the formatting is kept.
4. Go back to the terminal and just press **Enter**. **Don't paste the answer into the terminal**: the helper
   reads it from the clipboard by itself. (Pasting makes PowerShell try to run the Java code as commands, which
   only prints a lot of red errors.)
5. The helper **compiles the code in a scratch copy**, then shows you what will change.
   - If it doesn't compile, it copies a "please fix these errors" message for you. Paste it into the **same**
     chat, copy the new answer, and press Enter again (up to 3 times).
6. Type **y** to save. Your original files are backed up in `perfecto-android-tests\.agent-backups\` first.
7. Run the new test with the `mvn test -Dtest=...` command from the summary.

Options:
- `--dry-run`: check and show the code, but don't save it.
- If copying from the clipboard doesn't work, type **f** at the prompt. Notepad opens; paste Claude's answer there,
  save, close, and press Enter.

## Tips

- **Check the expected values yourself**, on the phone or in Appium Inspector. Claude can't see the app, so it
  only knows what you tell it and what is in `app-elements.md`.
- Keep `app-elements.md` up to date with the IDs you find in Appium Inspector. Missing IDs make Claude write
  `TODO_findWithAppiumInspector` placeholders.
- The free plan has a daily message limit. Each test usually takes 1 message, or 2 if the code needs a fix.
- The helper sends your project's test code to claude.ai. Use it only with practice projects, or with code your
  company allows you to share with AI tools.

## What it can change

The same as `agent.py`: only `.java` files under `src/test/java/` (never the `base/` package, which holds the
device connection) and `testng.xml`. Anything else in Claude's answer is ignored and reported.
