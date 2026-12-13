# Test Buddy: AI helpers for Android test automation (Appium + TestNG)

A practice kit for Android mobile test automation, plus AI helpers that write the test code for you.

**Which helper should I use?**
- You have **GitHub Copilot** (no Claude): see [Using GitHub Copilot](#using-github-copilot). No Python needed.
- You have a free **claude.ai** account: use **Test Buddy**.
- You have **Claude API credits**: use the **Agent**.

| Folder | What it is |
|---|---|
| [`android-tests`](android-tests) | Java 17 + Maven + Appium + TestNG tests (Page Object Model) for the Sauce Labs **My Demo App**. Runs on a free local Android emulator, or on the Perfecto device cloud. |
| [`test-agent`](test-agent) | Helpers that turn a plain-English test idea into Java test code for that project. |
| [`live-mode`](live-mode) | **Live mode**: the AI drives the app on a device (emulator or Perfecto) step by step, then writes the test from what worked. Android; iOS added but not yet tested on a device. |
| [`web`](web) | **Test Buddy web app** (new): create test plans, run them on the emulator and watch live, approve risky steps, run history. Runs on your computer. |
| [`engine`](engine) | **Test Buddy engine** (new): runs a test plan on an Android emulator step by step and writes a report with a screenshot of every step. The base for the AI agent. |
| [`qa-tools`](qa-tools) | Python scripts for the QA workflow: result counting with flaky detection, step and locator checks, locator healing, visual comparison, accessibility, Jira/Xray exports, dashboard, nightly runs. |

## The helpers

- **Test Buddy** (`test_buddy.py`): free. You copy the request into the free claude.ai chat and copy the
  answer back. It checks that the code compiles before it saves anything. See
  [TEST-BUDDY.md](test-agent/TEST-BUDDY.md).
- **Agent** (`agent.py`): fully automatic, through the Claude API (needs a Claude Console account with
  credits). See [test-agent/README.md](test-agent/README.md).
- **GitHub Copilot** (no Claude needed): `android-tests/.github/copilot-instructions.md` gives
  Copilot the same rules, and `.github/prompts/new-test.prompt.md` adds a `/new-test` command in VS Code.
  Use Copilot Chat in Agent mode.
- **Live mode** (`live-mode/LiveDevice.java`, Java only): instead of writing code from documentation, the AI
  tries the scenario on a real device, one tap at a time, checks the results, and writes the test from the
  recorded actions. Works with Copilot (`/live-test` prompt) or Claude. See [LIVE-MODE.md](live-mode/LIVE-MODE.md).

The helpers only change test code (`src/test/java/` and `testng.xml`) and back up every file before changing it.

## Set up the tests (everyone)

1. Install Java 17, Maven, Android Studio (for the emulator) and Appium 2+ with the `uiautomator2` driver.
   Python is only needed for Test Buddy (3.11 or newer, 3.12 recommended) and the Agent (3.12 or newer). Test Buddy's
   Python packages are installed from hashed lockfiles: see [requirements/README.md](requirements/README.md).
2. Download the demo app `mda-2.3.0-27.apk` from
   https://github.com/saucelabs/my-demo-app-android/releases and set its path in
   `android-tests/src/test/resources/config.properties` (`localApp=`).
3. Start an Android emulator and `appium`, then in `android-tests` run `mvn test`. All tests should pass.

## Using GitHub Copilot

Works in VS Code (GitHub Copilot extension) and IntelliJ (GitHub Copilot plugin). No Claude, no Python.

1. Open the **`android-tests`** folder itself in VS Code (File > Open Folder), not the folder above it.
   Copilot only finds the `.github` folder when it is at the top of the opened folder.
2. Open Copilot Chat (`Ctrl+Alt+I`) and set the mode dropdown to **Agent**.
3. Type `/new-test`, then your idea in plain English, for example:
   `add 2 products to the cart and check the cart badge shows 2`
4. Copilot reads `app-elements.md` and the page classes, writes the test, and asks before running
   `mvn test-compile`. Allow it, let it fix any errors, then click **Keep** to save the changes.
5. Run the test with the green ▶ next to `@Test`, or `mvn test -Dtest=ClassName#methodName`.

Copilot follows the rules in `.github/copilot-instructions.md` automatically: only documented element ids
(a `TODO_findWithAppiumInspector` placeholder instead of guessing), page objects, `step("...")` before each
step, test data in `TestData`, no real credentials. Always review its changes before keeping them.

**IntelliJ:** Copilot reads the instructions file automatically. If `/new-test` is not offered, open
`.github/prompts/new-test.prompt.md`, copy its text into Copilot Chat (Agent mode) and replace the
`${input:idea...}` line with your idea.

**Your own app:** fill `app-elements.md` with your app's screens and element ids (find them with Appium
Inspector), set `appPackage` and the app path in `config.properties`, and ask Copilot to create page classes
for your screens. Use test builds and test accounts only.

## Using Test Buddy (free claude.ai)

Write a new test with Test Buddy:
   ```powershell
   cd test-agent
   py -3.12 -m venv .venv
   .\.venv\Scripts\python.exe test_buddy.py "add 2 products to the cart and check the cart badge shows 2"
   ```

Details are in each folder's README.

## Notes

- Security settings for the Test Buddy engine and web app (local and shared use):
  [docs/security-configuration.md](docs/security-configuration.md).
- Never put a Perfecto security token, Claude API key or password in these files. The project reads the
  Perfecto token from the `PERFECTO_TOKEN` environment variable.
- `CartTest.highestAndTwoLowestPricedProductsShowThreeInCartBadge` is disabled on purpose: in My Demo App
  2.3.0, tapping "Sauce Labs Bike Light" opens a blank browser instead of the product page.
- A personal learning project. Not affiliated with Perforce (Perfecto), Sauce Labs or Anthropic.

## License

Open source under the MIT License, see [LICENSE](LICENSE). You are free to use, copy, change and share it.
Contributions and issue reports are welcome.
