# Test Buddy

Test Buddy runs automated tests and shows you what happened, step by step. A test is a list of plain steps ("open
Log in", "type the email", "check the cart shows 1"). You start from a ready-made example, record one by clicking,
or write one in a form. Press **Run** and Test Buddy carries the steps out on a website, an API or an Android app.
Every run gets a report with a screenshot of every step, the expected and actual value of every check, and a
plain-English reason when something fails.

It runs on your own computer, in your browser, at `http://127.0.0.1:8765`. It is not reachable from other
computers. Website and API tests need no phone, emulator, Java or AI.

## Quick start (Windows)

On a Mac or Linux, see [Quick start (macOS and Linux)](#quick-start-macos-and-linux).

Your first test runs on **Buddy Shop**, a small demo website that comes with Test Buddy.

**1. Install the two programs Test Buddy needs**, then open a **new** PowerShell window:
- **Python 3.11 or newer** (3.12 recommended) from [python.org](https://www.python.org/downloads/). Tick *Add
  python.exe to PATH* in its installer.
- **Node.js 20.19 or newer in version 20, or 22.12 or newer**, from [nodejs.org](https://nodejs.org/). The LTS
  version is a good choice.

**2. Set up Test Buddy.** In the PowerShell window, go to the repository folder (the folder with this README) and
run:

```powershell
powershell -ExecutionPolicy Bypass -File web\setup.ps1
```

This takes several minutes. It installs only into this folder (`.venv` and `web\frontend\node_modules`) and
downloads a test browser once. pip may print warning blocks marked `!!` that say *Editable installation*: they are
harmless. Setup has worked when it shows `Done. Start Test Buddy with:` and the commands of steps 3 and 4. If it stops
with an error, see the table in [web/README.md](web/README.md#one-time-setup).

**3. Set the demo password, in the same window, before you start Test Buddy:**

```powershell
$env:TB_WEB_PASSWORD = "buddy123"
$env:TB_PLAN_VARIABLES = "TB_WEB_PASSWORD"
```

The demo login reads its password from `TB_WEB_PASSWORD`. `buddy123` is Buddy Shop's public demo password, not a real
one. `TB_PLAN_VARIABLES` lists the only variables test plans may read. A running Test Buddy never sees variables set
later, and these lines last only for this window: set them again each time you start Test Buddy in a new window.

**4. Start Test Buddy**, in the same window:

```powershell
.venv\Scripts\python -m testbuddy_web
```

The page opens in your browser. Keep the window open while you use Test Buddy. Press Ctrl+C in it to stop Test Buddy:
it first closes the browsers and phones of tests that are running ([details](web/README.md#stopping-test-buddy)).

**5. Create the first account.** On the first start, the page asks you to **Create the first account**: a username
and a password of at least 10 characters. This account is the administrator (admin) and can add other people later.

To see a test right away, click **▶ Run your first test** on the dashboard. It adds a small example to your test plans
and runs it; it needs no password. The next steps run a longer example that logs in.

**6. Add the website demo.** Click **Test plans** in the menu. Under **Examples**, find **Website: log in and add a
backpack to the cart** and click **Add to my plans**.

**7. Run it.** Click **▶ Run** next to the plan. The steps tick off live. After a few seconds the run shows
**Passed** and "All 13 steps passed."

**8. Look at the results.** The run page shows every step with its screenshot, and the expected and actual value of
every check. **Open report** opens the full report. Each run is also saved on this computer in
`web\data\runs\<date-time>-<plan name>\`: `report.html`, `results.json`, and the screenshots in `screens\`. A failed run
also gets `bug-report.md`.

**If the test fails at step 4, "Enter the demo password"**, with *the environment variable TB_WEB_PASSWORD may not be
read by test plans*, Test Buddy was started without the two lines of step 3. Press Ctrl+C in its window, run those
two lines, start Test Buddy again, and click **▶ Run again**. Your account and plans are kept.

**Next:** [web/README.md](web/README.md) explains every page: recording tests, importing OpenAPI and Postman files,
the optional AI agent, settings and accounts.

## Quick start (macOS and Linux)

Meant for **macOS 14 or newer** and **Ubuntu 22.04 or newer**, but not tested on all of them. Other Linux systems:
best effort. Alpine Linux is not supported. This setup is new: its GitHub checks are meant for Ubuntu 22.04 and 24.04 and
macOS 26 only, and nobody has tried it yet on a real, newly configured personal Mac or Linux computer.

The steps are the same as on Windows; only the commands differ. Install **Python 3.11 or newer** (3.12 recommended) and
**Node.js 20.19 or newer in version 20, or 22.12 or newer** (step 1), then open a new terminal window in the repository
folder (the folder with this README) and set up Test Buddy (step 2), without `sudo`:

```sh
sh web/setup.sh
```

The Python environment and the project's packages go into this folder. The test browser goes into your own browser cache:
`~/.cache/ms-playwright` on Linux, `~/Library/Caches/ms-playwright` on macOS.

If it stops with an error, it says what to do; see also [web/README.md](web/README.md#setup-on-macos-and-linux). Then set
the demo password and start Test Buddy in the same window (steps 3 and 4):

```sh
export TB_WEB_PASSWORD="buddy123"
export TB_PLAN_VARIABLES="TB_WEB_PASSWORD"
.venv/bin/python -m testbuddy_web
```

Go on with **step 5** [above](#quick-start-windows): create the first account. Your runs are saved in `web/data/runs/`.

## Which part do I need?

| You want to | Use | You also need |
|---|---|---|
| Test a website | The Test Buddy web app (Quick start above), or the [engine](engine/README.md) from the command line | Nothing more: setup downloads the test browser |
| Test an API (JSON over HTTP) | The same | Nothing more |
| Test an Android app | The same, with an emulator or a phone | An Android emulator or phone, Appium, Java: see the [Android setup guide](docs/android-setup.md) |
| Test an iPhone app | The same, through a Mac | A Mac with Xcode: see [iPhone apps](engine/README.md#iphone-apps) |
| Learn to write Java test code (Appium + TestNG) | The [Java practice project](#the-java-practice-project-android-tests) in `android-tests` | Java 17, Maven, Android Studio, Appium |

## Two different things called "Test Buddy"

- **Test Buddy** (this page, the `web` and `engine` folders) is the app that runs tests. The Quick start is for it.
- **The `test_buddy.py` helper** (the `test-agent` folder) is a separate script. It writes **Java** test code for the
  practice project, with your help through the free claude.ai chat. It does not run the Test Buddy app, and the app
  does not need it. See [TEST-BUDDY.md](test-agent/TEST-BUDDY.md).

## Android apps

Android tests run in the same Test Buddy app, with more setup than websites. **New to this? Follow the
[Android setup guide](docs/android-setup.md)**, step by step from a Windows computer without Android tools to the first
passing test. In short, you need:

1. An **Android emulator** (Android Studio > Device Manager) or a **phone** with USB debugging on: see
   [Before a run](engine/README.md#before-a-run) and [Real phones](engine/README.md#real-phones) in the engine guide.
2. **Appium** with the `uiautomator2` driver, running in its own terminal: `appium.cmd --address 127.0.0.1`. A new
   installation needs a newer Node.js than Test Buddy (see the guide). An Appium that already works can stay as it is.
3. **The app file** (`.apk`): copy it into `web\data\apps\shared\` (make the folder if it is not there), then give its
   file name in **Devices & settings**. The examples use the free Sauce Labs My Demo App, `mda-2.3.0-27.apk`, from
   https://github.com/saucelabs/my-demo-app-android/releases.
4. The Android examples read My Demo App's public demo password: before starting Test Buddy, also set
   `$env:TB_DEMO_PASSWORD = "10203040"` and list both names:
   `$env:TB_PLAN_VARIABLES = "TB_WEB_PASSWORD,TB_DEMO_PASSWORD"`.

**Devices & settings > Is this computer ready?** shows what you can test: *Ready*, *Needs setup* or *Can't check from
here*, for websites, APIs, Android apps and iPhone apps. Until Android is set up, **Android apps** says *Needs setup*
and names what is missing. Website and API tests work without it.

## All folders

| Folder | What it is |
|---|---|
| [`web`](web) | **Test Buddy web app**: create test plans, run them and watch them live, approve risky steps, run history. Runs on your computer. |
| [`engine`](engine) | **Test Buddy engine**: runs a test plan on a website, an API or an Android device step by step and writes a report with a screenshot of every step. The web app uses it; it also has a command line. |
| [`android-tests`](android-tests) | The Java practice project: Java 17 + Maven + Appium + TestNG tests (Page Object Model) for the Sauce Labs **My Demo App**. Runs on a free local Android emulator, or on the Perfecto device cloud. |
| [`test-agent`](test-agent) | Helpers that turn a plain-English test idea into Java test code for the practice project. |
| [`live-mode`](live-mode) | **Live mode**: the AI drives the app on a device (emulator or Perfecto) step by step, then writes the Java test from what worked. Android; iOS added but not yet tested on a device. |
| [`qa-tools`](qa-tools) | Python scripts for the QA workflow: result counting with flaky detection, step and locator checks, locator healing, visual comparison, accessibility, Jira/Xray exports, dashboard, nightly runs. |

## The Java practice project (`android-tests`)

Only for writing and running Java test code. The Test Buddy app above does not need it.

**Which code-writing helper should I use?**
- You have **GitHub Copilot** (no Claude): see [Using GitHub Copilot](#using-github-copilot). No Python needed.
- You have a free **claude.ai** account: use the **`test_buddy.py` helper**.
- You have **Claude API credits**: use the **Agent**.

**The helpers:**

- **The `test_buddy.py` helper**: free. You copy the request into the free claude.ai chat and copy the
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

**Set up the practice project:**

1. Install Java 17, Maven, Android Studio (for the emulator) and Appium 2+ with the `uiautomator2` driver.
   Python is only needed for the `test_buddy.py` helper (3.11 or newer, 3.12 recommended) and the Agent (the same).
   Their Python packages are installed from hashed lockfiles: see [requirements/README.md](requirements/README.md).
2. Download the demo app `mda-2.3.0-27.apk` from
   https://github.com/saucelabs/my-demo-app-android/releases and set its path in
   `android-tests/src/test/resources/config.properties` (`localApp=`).
3. Start an Android emulator and Appium (`appium.cmd --address 127.0.0.1`), then in `android-tests` run `mvn test`. All tests should pass.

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

## Using the `test_buddy.py` helper (free claude.ai)

Write a new Java test for the practice project with the helper:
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
