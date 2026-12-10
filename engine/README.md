# Test Buddy engine

Runs a test plan on an Android device, one step at a time, and writes a report with a screenshot of every step.
This is the core that the AI agent will drive next: the AI writes the plan (and later decides each step); the
engine does the work on the device and records honest evidence.

Plain Python 3.9+, standard library only: nothing to install.

## Before a run

1. Start the Android emulator (Android Studio > Device Manager > Play) or connect a phone with USB debugging.
2. In a terminal, start Appium: `appium`
3. From this `engine` folder: `python -m testbuddy doctor`. Everything should say `ok`.

## Run the demo

The demo uses the free Sauce Labs My Demo App (`mda-2.3.0-27.apk`, see the main README). Its public test
password is read from an environment variable, never from the plan:

```powershell
$env:TB_DEMO_PASSWORD = "10203040"      # My Demo App's published demo password, not a real one
python -m testbuddy run examples/demo-cart.json --app C:\path\to\mda-2.3.0-27.apk
```

The report opens in your browser. It is saved in `runs/<date-time>-<name>/report.html`, with `results.json` and
the screenshots in `screens/` (keep the folder together, or zip it, to share it).

`examples/demo-cart-wrong.json` expects the cart badge to show 2 after adding one item: it must fail at step 11.
It proves the engine reports real failures instead of passing them.

## Commands

| Command | What it does |
|---|---|
| `python -m testbuddy doctor` | Checks Python, the Android device, Appium, Java and the Claude API key |
| `python -m testbuddy check <plan.json>` | Checks a plan without running it and lists its steps |
| `python -m testbuddy run <plan.json> [--app file.apk] [--udid emulator-5554] [--appium URL] [--timeout 10] [--out runs] [--no-open]` | Runs the plan. Exit code 0 passed, 1 failed, 2 blocked or device problem, 3 invalid plan |

## Plans

JSON with a name, the app package and steps. Actions: `tap`, `type`, `check` (shown, or exact text),
`check_not_shown`, `scroll_to`, `back`, `hide_keyboard`, `wait`. Locators: `id=`, `text=`, `textcontains=`,
`desc=`, `xpath=`, with `|2` for the second match. Full description: `testbuddy/plan.py`.

## Rules the engine always follows

- A step passes only if it did what it says and its check holds. On the first failure the run stops and the
  remaining steps are marked "not run". No retries that could hide an app failure.
- Steps that could pay, transfer, buy, delete or confirm something need a person to type `yes`; without that they
  are BLOCKED. When nobody is there to approve (e.g. a scheduled run), they are always blocked.
- A value `env:NAME` is read from an environment variable, typed on the device, and never written to the console,
  `results.json` or the report.
- The device session is always closed, also after errors. A device or Appium problem is reported as ERROR, not
  as a test failure.

## Bug detective, healing, visual comparison (no AI)

| File | What it does |
|---|---|
| `screen.py` | Reads a screen (page source) into elements; builds the most robust locator for an element |
| `diagnose.py` | Why did a run fail? App crash (with the phone's crash log), app bug, test needs updating, app too slow, setup problem, or needs a person. Says how sure it is and what to do |
| `heal.py` | An element was not found: suggests the most similar element on the screen. Never changes a test by itself |
| `visual.py` | Compares a screenshot with a baseline (needs Pillow); ignores the clock and navigation bars; boxes changes in red |
| `bugreport.py` | Bug report text (Markdown) with steps to reproduce, expected/actual, device and crash log. Nothing is sent |

After each step the runner waits until the screen stops changing, then takes the screenshot, and checks the phone's
crash log: a crash fails the step. Failed runs get a "What went wrong" section in the report and `bug-report.md`.

## Tests

```powershell
python -m unittest discover -s tests -v
```

36 tests on a fake device (no emulator needed): passing runs, wrong text, missing elements, risky steps blocked
and approved, secrets never saved, device errors, Back, the report, the screen reader and locators, healing, every
diagnosis category, the bug report and visual comparison.

## Status

Tested: the 36 automated tests; on an Android 11 emulator the demo plans (pass and deliberate failure), a real app crash, healing and visual comparison (see web/README.md).
Not yet: the AI planner (optional; Test Buddy works without it), real phones, iOS, other apps.
