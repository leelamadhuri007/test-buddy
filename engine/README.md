# Test Buddy engine

Runs a test plan on an Android device or a website, one step at a time, and writes a report with a screenshot of
every step.
This is the core that the AI agent will drive next: the AI writes the plan (and later decides each step); the
engine does the work on the device and records honest evidence.

Python 3.11 or newer (3.12 recommended). Android tests need only the standard library. Optional: `pip install -e engine[visual]`
(Pillow, visual comparison) and `pip install -e engine[web]` then `python -m playwright install chromium`
(website tests).
To work on Test Buddy itself with the exact, hash-checked versions CI uses: `python requirements/install.py ci`
(see [requirements/README.md](../requirements/README.md)).

## Before a run

Android tools not installed yet? Follow the [Android setup guide](../docs/android-setup.md) first.

1. Start the Android emulator (Android Studio > Device Manager > Play), or connect a real phone (see "Real phones"
   below). `python -m testbuddy devices` lists what is connected and what to fix.
2. In a terminal, start Appium: `appium --address 127.0.0.1` (in Windows PowerShell: `appium.cmd --address 127.0.0.1`)
3. From this `engine` folder: `python -m testbuddy doctor`. Under **What you can test**, *Android apps*
   should say `Ready`.

## Run the demo

The demo uses the free Sauce Labs My Demo App (`mda-2.3.0-27.apk`, see the main README). Its public test
password is read from an environment variable, never from the plan:

```powershell
$env:TB_DEMO_PASSWORD = "10203040"      # My Demo App's published demo password, not a real one
$env:TB_PLAN_VARIABLES = "TB_DEMO_PASSWORD"      # the variables plans may read, separated by commas
python -m testbuddy run examples/demo-cart.json --app C:\path\to\mda-2.3.0-27.apk
```

The report opens in your browser. It is saved in `runs/<date-time>-<name>/report.html`, with `results.json` and
the screenshots in `screens/` (keep the folder together, or zip it, to share it).

`examples/demo-cart-wrong.json` expects the cart badge to show 2 after adding one item: it must fail at step 11.
It proves the engine reports real failures instead of passing them.

## Commands

| Command | What it does |
|---|---|
| `python -m testbuddy doctor` | Checks Python, the Android device, Appium and its Android driver (installed, missing or not checkable from here), Java, iPhone tools, website browsers, the device cloud and the AI provider, then says what you can test: websites, APIs, Android apps, iPhone apps (`Ready`, `Needs setup` or `Can't check from here`). Exit code 1 when any check is marked `!!`, even if other areas are ready |
| `python -m testbuddy check <plan.json>` | Checks a plan without running it and lists its steps |
| `python -m testbuddy run <plans...> [--app file.apk] [--udid emulator-5554] [--appium URL] [--timeout 10] [--out runs] [--no-open]` | Runs plan files, folders of plans or patterns (`plans/web-*.json`). Exit code 0 all passed, 1 a test failed, 2 blocked or could not run, 3 invalid plan |
| `... run plans/ --server https://staging.example.com` | Websites and APIs: the same plans on another server (each plan keeps its path) |
| `... run plans/ --parallel 4` | Website and API plans run up to 4 at the same time (at most 8). Android plans still run one after another on the device. Results and JUnit stay in the order of the files |
| `python -m testbuddy export <plan.json> --to selenium-java [--out folder] [--force]` | Writes the plan as code (see "Export as code" below). Nothing is run |
| `python -m testbuddy import <file> [--out folder] [--url https://...] [--force]` | Turns an OpenAPI / Swagger file, a Postman collection or a Maestro flow into plans (see "Importing" below). Nothing is run |
| `... run plan.json --seed 7` | Made-up test values (`{{fake:email}}`...) are the same every time (see "Test data") |
| `... run plans/ --junit results/junit.xml --summary summary.md` | Results for CI. In GitHub Actions the summary also appears on the run page |
| `... run plans/ --slack --jira --title "Nightly"` | Afterwards: a summary to Slack, and a Jira issue for each likely app bug or crash. Only with these flags |
| `python -m testbuddy notify <run folder> --slack --jira` | Sends an earlier run, after a person has looked at it (Jira: any failure) |
| `python -m testbuddy notify --status` | Is Slack / Teams / Jira set up? Never shows keys |
| `... run plans/ --teams` / `notify <run folder> --teams` | A summary card to a Microsoft Teams channel. Only with the flag |
| `python -m testbuddy stats [runs] [--days 30] [--json]` | Pass rate per day and per test, flaky tests, why runs failed, slowest tests (see "Analytics") |
| `python -m testbuddy mcp --root <project folder>` | Serves Test Buddy to AI assistants over MCP (see "MCP server") |
| `python -m testbuddy scan https://staging.example.com/ [--level serious] [--speed "lcp<4000"] [--engine selenium]` | Speed and accessibility of one web page, no plan needed. `scan --package com.x.app` checks an Android app's first screen. A report like a run's |

## Plans

JSON with a name, the app package and steps. Actions: `tap`, `type`, `check` (shown, or exact text),
`check_not_shown`, `scroll_to`, `back`, `hide_keyboard`, `wait`, and the gestures `swipe` (value up, down, left
or right: the way the finger moves; optionally on an element), `long_press` (optional seconds), `double_tap`,
`drag` (target onto the element in value) and `pinch` (out = zoom in, in = zoom out). Locators: `id=`, `text=`,
`textcontains=`, `desc=`, `xpath=`, with `|2` for the second match. When a text or label matches several elements
and no `|2` is given, taps and presses pick the first one that can be tapped (the "Login" button, not a "Login"
title). Full description: `testbuddy/plan.py`. `examples/demo-gestures.json` swipes through the demo app and long
presses a product.

## Test data

A plan can run once for each row of a table: `"data"` is a list of rows, or the name of a `.csv` / `.json` file
next to the plan. `{{column}}` anywhere in the plan (typed text, checks, locators, request paths, bodies and
headers) becomes that row's value; each row is its own test, with its own report and JUnit entry, named like
`Log in [row 2: alice@example.com]`. In a JSON body a whole-value `"{{qty}}"` stays a number.

```json
{"name": "Who can log in", "platform": "web", "app": {"url": "https://staging.example.com/"},
 "data": [{"email": "demo@example.com", "password": "env:DEMO_PASSWORD", "message": "Hi, demo"},
          {"email": "{{fake:email}}",   "password": "env:DEMO_PASSWORD", "message": "Wrong email or password"}],
 "steps": [{"action": "type", "target": "id=email", "value": "{{email}}"},
           {"action": "type", "target": "id=password", "value": "{{password}}"},
           {"action": "tap", "target": "id=login"},
           {"action": "check", "target": "id=message", "value": "{{message}}"}]}
```

- **Secrets never go in the table.** A column named like a password, token, key, secret, PIN or OTP must hold
  `env:NAME` (read from that environment variable when the step runs, never saved; list NAME in `TB_PLAN_VARIABLES`)
  or `{{fake:password}}`;
  anything else is refused before the run.
- **Made-up values** work anywhere, with or without a table: `{{fake:email}}`, `name`, `first_name`, `last_name`,
  `phone`, `number`, `uuid`, `word`, `text`, `date`, `today`, `city`, `address`, `zip`, `company`, `password`.
  The same one twice in a run is the same value (sign up, then check the greeting); `{{fake:email:2}}` is a second
  one. Values are new for every run and written in the results and report, so a failure can be repeated;
  `"seed": 7` in the plan or `--seed 7` makes them the same every time. E-mails use example.com and phone numbers
  555-01xx, so a made-up value never reaches a real person.
- `check` shows how many tests a plan makes and an example of the made-up values. Exported code uses the first
  row and values chosen at export time (a comment at the top says so).
- Examples: `examples/data-api-prices.json` (+ `data-api-prices.csv`: 4 products, two of which find the demo API's
  deliberate bugs) and `examples/data-web-login.json` (the right login, a made-up email, a made-up password).

## Importing OpenAPI, Postman and Maestro

`python -m testbuddy import <file>` (or **Import OpenAPI, Postman or Maestro** on the web app's Test plans page)
reads the file, says what it is, writes plans and lists everything it could not convert. Nothing is sent anywhere
and nothing is run: look at the plans, fill in what the notes ask for, then run them.

- **OpenAPI 3 / Swagger 2** (YAML or JSON): one plan per tag, one request per operation in the document's order
  (deletes last: they need approval), each followed by a check of the documented success status and of up to 3
  documented answer fields. Path and required query values come from the document's examples into the plan's
  test data, so you change them in one place. Bodies come from the examples, or are built from the schema with
  made-up values (an email field gets `{{fake:email}}`). Bearer / OAuth security becomes the header
  `Authorization: Bearer {{env:API_TOKEN}}` and API keys `{{env:API_KEY}}`, only on the plans that need them.
  `--url` tests another server than the one in the file.
- **Postman collections** (v2.0 / v2.1): one plan per top-level folder, requests in order. `{{baseUrl}}` becomes the
  plan's address and other variables its test data; Postman's `{{$randomEmail}}`-style values become
  `{{fake:...}}`. Simple test scripts are converted: `pm.response.to.have.status(200)`,
  `pm.expect(jsonData.x).to.eql(...)` / `.to.exist`, `pm.expect(pm.response.responseTime).to.be.below(2000)`
  and `pm.environment.set("token", jsonData.token)` (a save step); a request without a status check gets "2xx".
  Other script lines, pre-request scripts and form or file bodies are listed in the notes.
- **Passwords, tokens and keys are never copied** from the file: login passwords become `{{env:API_PASSWORD}}`,
  sign-up passwords `{{fake:password}}`, secret-looking variables `env:NAME`. The notes say which environment
  variables to set; also list their names in `TB_PLAN_VARIABLES`.
- **Maestro flows**: see "Export as code" below.
- Try it: `examples/import/buddy-shop.openapi.yaml` and `examples/import/buddy-shop.postman_collection.json` describe
  the demo API.

## Real phones

Any Android phone works like the emulator. Once: Settings > About phone > tap **Build number** 7 times, then
Settings > Developer options > **USB debugging** on. Plug the phone in and tap **Allow** on "Allow USB debugging?"
(tick "Always allow"). Phones over Wi-Fi (wireless debugging, `adb connect`) work too.

Before every run Test Buddy checks the device with adb and says in plain words what to do: phone not connected,
waiting for Allow, offline, several devices connected (choose one with `--udid`), or an app install the phone
refused (for example "Install via USB" switched off on Xiaomi phones, or an older build of the app already
installed). Results say whether they ran on an emulator or a real phone.

## iPhone apps

An iPhone plan has `"platform": "ios"` and `"app": {"bundle_id": "com.example.app"}` (and optionally `"path"`: a
`.app` for the simulator or an `.ipa` for a real iPhone, to install it; `--app` does the same). The same steps work
(tap, type, check, check_not_shown, scroll_to, back, hide_keyboard, wait, the gestures, check_accessibility).
Locators: `id=` is the accessibility identifier, `text=` the visible label or value, `desc=` the accessibility
label, `textcontains=`; and two iPhone-only ones: `predicate=` (an iOS predicate string, for example
`predicate=type == "XCUIElementTypeButton" AND label BEGINSWITH "Add"`) and `chain=` (an iOS class chain, for
example `chain=**/XCUIElementTypeCell[1]`). `back` taps the navigation bar's back button, or swipes in from the
left edge when there is none. Accessibility uses Apple's 44 × 44 pt touch-target size.

**Apple only lets XCUITest run on a Mac with Xcode.** `drivers/ios.py` talks to an Appium server with the XCUITest
driver (`appium driver install xcuitest`): on a Mac next to Test Buddy, on a Mac elsewhere (`--appium
http://mac:4723`) or at a device cloud. Optional settings: `TB_IOS_START_TIMEOUT` (seconds Test Buddy waits for the app to open, default 600; the first start on a simulator builds Appium's WebDriverAgent, which can take longer on a slow Mac; Appium itself hangs up after 600 seconds unless started with `--keep-alive-timeout 1800`), `TB_IOS_DEVICE` (simulator name, default iPhone 16),
`TB_IOS_VERSION`, `--udid` (a simulator or a real iPhone), or `"device"` / `"os_version"` in the plan's `app`.
A real iPhone also needs WebDriverAgent signed with your Apple developer team (Appium's `xcodeOrgId` /
`xcodeSigningId`); Test Buddy explains this when the session cannot start. A crash shows as "the app is no longer
running" (iOS keeps the crash report on the phone or the Mac).

**When opening the app takes too long** (Android or iPhone), Test Buddy stops waiting, but Appium may still finish
opening it. Test Buddy never received that session's id, so it cannot close it, and it never closes a session it
cannot tell apart from someone else's. Appium closes the session itself after the idle time Test Buddy sent
(`appium:newCommandTimeout`, 300 seconds); the message says how long.

Without a Mac: `.github/workflows/ios.yml` runs the iPhone examples (`examples/ios-demo-*.json`, the free Sauce Labs
My Demo App, simulator build 2.3.0) on GitHub's macOS machines (free for public repositories), with Appium's
XCUITest driver on a real iPhone simulator. Results, screenshots and Appium's log are kept as the run's artifact.
On Windows, the tests use `drivers/fake_xcuitest.py`, a fake Appium XCUITest server playing a made-up shop: it
checks Test Buddy's side (what is sent, how answers are read), not Apple's.

## Device cloud: Perfecto

Android and iPhone plans can run on Perfecto's real phones instead of this computer's Appium. Perfecto signs and
runs iPhone tests itself, so no Mac is needed. Nothing about the cloud goes in a plan:

```
setx TB_PERFECTO_TOKEN "..."          # the security token: ONLY this environment variable, never a file or setting
python -m testbuddy run plans\cart.json --cloud perfecto --cloud-name mycompany --cloud-model "Galaxy S.*" --app PRIVATE:my-app.apk
```

| Setting | Command line | Environment variable | Web app (Devices & settings) |
|---|---|---|---|
| Turn it on | `--cloud perfecto` | `TB_CLOUD=perfecto` | App tests run on: Perfecto |
| Cloud name (`<name>.perfectomobile.com`) | `--cloud-name` | `TB_PERFECTO_CLOUD` (or the full address in `TB_CLOUD_URL`) | Perfecto cloud name |
| Security token | (none) | `TB_PERFECTO_TOKEN`, or `PERFECTO_TOKEN` (the name live mode uses) | (none: set it where the web app runs) |
| One device | `--cloud-device` | `TB_CLOUD_DEVICE` | Device id |
| Any device of a model | `--cloud-model` | `TB_CLOUD_MODEL` | Device model |
| OS version | `--cloud-os-version` | `TB_CLOUD_OS_VERSION` | OS version |
| Anything else Perfecto needs | (none) | `TB_CLOUD_CAPS` (JSON, e.g. `{"perfecto:options": {"appiumVersion": "2.19.0"}}`) | (none) |

- **The app:** the key of the app in Perfecto's repository (`PRIVATE:my-app.apk`, `PUBLIC:Demo.ipa`) as the plan's
  `path`, `--app` or the App file setting, or nothing for an app already installed on the device.
- **The token** is sent only to the cloud, is blanked out (`***`) of any error, and never appears in results,
  reports or settings. A refused token says so plainly. `doctor` and the web app's readiness check show whether
  the cloud is set up, never the token.
- **Your company's Perfecto account:** using Test Buddy on it, with company apps, needs the company's approval.
  Keep the cloud name and app keys in settings and environment variables on the work computer, not in this
  repository.
- Test Buddy follows Perfecto's documentation (`perfecto:options` with `securityToken`, `scriptName`, `model`;
  `appium:deviceName` for a device id; the hub `https://<name>.perfectomobile.com/nexperience/perfectomobile/wd/hub`).
  It has only been tried against a fake cloud here, not real Perfecto. If Perfecto asks for something else
  (for example which Appium version), add it with `TB_CLOUD_CAPS`.
- The exported code (Export as code) still targets a local Appium; it does not include the Perfecto settings yet.
- **When opening the app takes too long:** Perfecto may still open it after Test Buddy stopped waiting. Test Buddy
  cannot close that session (it never received its id), so the device stays in use until Perfecto ends it, by
  Perfecto's own rules. Whether Perfecto follows `appium:newCommandTimeout` is not confirmed, so Test Buddy promises
  no time: check your open sessions in Perfecto.

## Rules the engine always follows

- A step passes only if it did what it says and its check holds. On the first failure the run stops and the
  remaining steps are marked "not run". No retries that could hide an app failure.
- Steps that could pay, transfer, buy, delete or confirm something need a person to type `yes`; without that they
  are BLOCKED. When nobody is there to approve (e.g. a scheduled run), they are always blocked.
- A run stopped by a person (in the web app) is STOPPED, never FAILED, and does not count in the pass rate. The action
  in progress finishes, a load test sends no further request, and the browser or device is closed as usual. A phone
  that is still opening is waited for (this can take minutes): Appium cannot cancel that safely.
- A value `env:NAME` is read from an environment variable, typed on the device, and not written as text to the console,
  `results.json` or the report. A screenshot shows what the screen shows.
- Plans can read only the variables listed in `TB_PLAN_VARIABLES` (empty by default), never Test Buddy's own settings
  and secrets. A plan that names another one stops before anything is opened or sent. See
  [security-configuration.md](../docs/security-configuration.md#tb_plan_variables).
- The device session is always closed, also after errors. A device or Appium problem is reported as ERROR, not
  as a test failure.
- API requests that can change data (POST, PUT, PATCH) need approval like risky taps; DELETE always does. GET, HEAD
  and OPTIONS do not. For unattended runs (CI), approve only these plain API changes with `run --approve-api-changes`
  (or `TB_APPROVE_API_CHANGES=yes` for the MCP server and exported Python API tests); steps whose words say pay,
  delete, transfer... stay blocked.
- Where tests may connect (API requests, redirects, website pages; set these on the computer that runs Test Buddy):

  | Variable | Meaning |
  |---|---|
  | `TB_DEPLOYMENT` | `local` (default): this computer and your network are allowed, cloud metadata addresses never. `hosted` (any other value too): only public addresses, plus the ones below |
  | `TB_ALLOWED_HOSTS` | comma-separated host names or IPs that are allowed even when private (e.g. a staging server). Cloud metadata addresses (169.254.169.254, metadata.google.internal ...) stay refused even when listed |
  | `TB_ALLOW_PRIVATE_NETWORK` | local mode only: `0` refuses the private network (this computer stays allowed). Ignored in hosted mode, where only `TB_ALLOWED_HOSTS` opens a private address |

  Redirects are checked hop by hop (at most 5), and passwords, tokens and cookies are not sent on to another site.
  Every security setting, with local and hosted examples: [docs/security-configuration.md](../docs/security-configuration.md).
  Website tests (Playwright and Selenium, in both modes) send all browser traffic through a small checking proxy
  that Test Buddy starts on 127.0.0.1: pages, redirect hops, images, scripts and background requests. Each name is
  looked up once and the browser connects only to an address that was checked, so a name that changes its answer
  (DNS rebinding) cannot reach a refused address. Refused requests are listed in the run's errors.
  Tested with real browsers (`engine/tests/test_security.py`): Selenium with Chrome, Playwright Chromium and
  Playwright WebKit. Selenium with Edge or Firefox and Playwright Firefox are set up the same way but are not
  covered by these tests yet.
  - Company proxy: in `local` mode, when this computer must use a proxy (`HTTPS_PROXY` / `HTTP_PROXY`, or the
    Windows / macOS proxy settings; `NO_PROXY` respected), the checking proxy forwards through it. That proxy looks
    names up itself, so then only the name (and addresses written as numbers) can be checked. `hosted` mode never
    uses a company proxy: it connects itself so every address is checked.
  - Selenium Grid: its browsers run on other computers and cannot use the checking proxy. A Grid is refused in
    `hosted` mode; in `local` mode only the page address after each navigation is checked.
- Secrets in evidence: header, JSON field and address parameter values named like passwords, tokens, keys, cookies,
  sessions, PINs or OTPs, Bearer/Basic values, passwords in addresses, and every `env:NAME` value the run used, are
  shown as `•••` in results, reports, saved requests and answers, and error messages.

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

## Website testing

A website plan has `"platform": "web"` and `"app": {"url": "https://..."}`. The same steps work (tap, type, check,
back, scroll_to, wait), plus `open` (go to an address or path) and `press` (a key such as Enter). Extra locators:
`testid=` (data-testid) and `css=`; `desc=` finds aria-label, placeholder, title or image alt text.
`drivers/web.py` uses Playwright with Chromium in the background (headless; `--headed` shows the window).
`--browser firefox` uses Playwright's Firefox instead (one-time download: `python -m playwright install firefox`).
`--browser webkit` uses Playwright's WebKit, the engine inside Safari, and **`--browser iphone`** opens the site the
way an iPhone 15 shows it: WebKit with the phone's screen size and pixel density, touch (taps are finger taps) and
Safari's browser name, so the site shows its phone layout (`--browser "iphone:iPhone 13"` for another model). This
is an emulation on this computer, **not Safari on a real iPhone** (no iOS, no iOS keyboard), and results say so.
One-time download: `python -m playwright install webkit`. Selenium cannot do this (Playwright only).

**Selenium instead of Playwright** (for example on a work laptop where Selenium is already used, or where the
Playwright browser cannot be downloaded): `pip install -e engine[selenium]`, then add
`--engine selenium --browser chrome` (or `edge` or `firefox`) to `run`. `drivers/selenium_web.py` uses the browser
installed on the computer; Selenium Manager finds or fetches the matching driver.
**Selenium Grid**: add `--grid http://grid-host:4444` and the browsers run on the Grid instead (the Grid must offer
the browser you choose, and must be able to reach the website). If the Grid is not running the run says so as a
setup problem. Plans, locators, the recorder,
website errors, healing and visual comparison work the same; screenshots match Playwright's (same 1280x800 page
area), so a baseline taken with one engine can be compared with the other.

JavaScript errors and server errors (HTTP 5xx) during a step are recorded with the step; the bug detective treats
them like an app crash on a phone (likely app bug), and the bug report lists them. (Firefox has no browser log
for Selenium: there Test Buddy watches for JavaScript and server errors with a small script in the page.)

Known limit: on the Windows laptop used for testing, Playwright's own Firefox would not start (Windows reports
a missing `mozglue` part; Playwright says "spawn UNKNOWN"), so Test Buddy shows a clear message and Firefox is
tested on GitHub's Linux machines instead. Selenium with an installed Firefox does not have this problem.

## Export as code

`python -m testbuddy export <plan.json> --to <format>` (or **Export as code** in the web app's plan editor) writes
a plan as a normal test file your team can keep in its own project. Nothing is run and no AI is used.

| Format | For | Run it with |
|---|---|---|
| `playwright-python` | websites | `python test_x.py` or pytest |
| `selenium-python` | websites | `python test_x.py` or pytest; `TB_BROWSER=chrome/edge/firefox`, `TB_GRID=` for a Grid |
| `selenium-java` | websites | TestNG + selenium-java 4 (Maven) |
| `appium-java` | Android apps | TestNG + io.appium:java-client (checked with 11.1), an Appium server |
| `appium-python` | Android apps | Appium-Python-Client, an Appium server |
| `maestro` | Android apps | `maestro test -e TB_DEMO_PASSWORD=... flow.yaml` (Maestro CLI, checked with 2.13) |
| `appium-java-ios` | iPhone apps | TestNG + io.appium:java-client (checked with 11.1), Appium with XCUITest on a Mac |
| `appium-python-ios` | iPhone apps | Appium-Python-Client, Appium with XCUITest on a Mac |
| `api-python` | APIs | `python test_x.py`, Python standard library only |
| `cucumber-java` | Android apps | a zip or folder: the feature file and the Java steps, hooks and runner (Cucumber 7 or 8, TestNG, java-client 11.1) |
| `cucumber-java-ios` | iPhone apps | the same for iPhone apps (Appium with XCUITest on a Mac, or Perfecto) |

The same rules come along: secrets are read from environment variables (the file lists which), risky steps stop
unless `TB_APPROVE_RISKY=yes` is set (only in a test environment), `TB_START_URL` / `TB_BASE_URL` point the file at
another server, and each step has its plain-English summary as a comment. The exported file has no healing, bug
detective or report: those stay in Test Buddy.

**Maestro** ([maestro.dev](https://maestro.dev)) works both ways. `--to maestro` writes a flow: the same steps,
the app started with its data cleared, screen swipes as the same finger movement, risky steps stopped by an
`assertTrue` unless `-e TB_APPROVE_RISKY=yes`. Maestro has no drag, pinch or xpath, so those plans are refused
with the reason. `python -m testbuddy import flow.yaml [--out plan.json]` (or **Import OpenAPI, Postman or
Maestro** on the web app's Test plans page) turns a flow into a plan: tapOn, inputText (into the field tapped before),
assertVisible / assertNotVisible, scroll, scrollUntilVisible, swipe, back, hideKeyboard, longPressOn, doubleTapOn
and waitForAnimationToEnd; `${NAME}` becomes `env:NAME`. Other commands (runFlow, takeScreenshot...) are listed,
never dropped silently. Reading flows needs PyYAML: `pip install -e engine[maestro]`.

### Cucumber, in your team's wording

`--to cucumber-java` (or `cucumber-java-ios`) writes a folder (or, with `--out name.zip`, a zip) to copy into a
Maven project: the `.feature` file, `Steps.java` (one step definition per kind of step), `Elements.java` (each
element the feature names, by a readable name such as "Login button", and its locator), `MobileActions.java`,
`Hooks.java` (opens the app on a local Appium server or on Perfecto with `-Dtarget=perfecto`), a TestNG runner,
the dependencies to add and `HOW-TO-RUN.md`. The wording of the steps comes from a **step style**:

| Style | Reads like |
|---|---|
| `plain` (default) | `When I tap "Log In"`, `Then I see "Products" in "Title text"` (Cucumber expressions) |
| `actor` | `When the user clicks on "Log In"`, `Then the user verifies "Title text" shows "<expectedTitleText>"` (regular expressions, a Scenario Outline with the values in an Examples table and a test-case id column). `--actor customer` changes who does the steps. |
| a style file | your team's own sentences, title, tags and Java package |

```powershell
python -m testbuddy export examples/demo-cart.json --to cucumber-java --style actor --actor customer
```

A style file is JSON. `python -m testbuddy export --show-style actor` prints a complete one to start from (and what
each part means); a file can also set `"based_on": "actor"` and give only the sentences it changes:

```json
{
  "based_on": "actor",
  "actor": "the shopper",
  "title": "Case <tcId>: {plan} ({platform})",
  "tags": ["@Regression"],
  "package": "com.example.steps",
  "steps": {"tap": "{actor} presses the {element} button", "type": "{actor} fills {element} with {value}"}
}
```

```powershell
python -m testbuddy export examples/demo-cart.json --to cucumber-java --style my-team.json
```

Each kind of step (`tap`, `type`, `type_secret`, `check_text`, `check_shown`, `check_not_shown`, `scroll_to`,
`swipe`, `swipe_on`, `long_press`, `double_tap`, `back`, `hide_keyboard`, `wait`, `approve`, `open`) needs a
sentence with exactly its placeholders (`{element}`, `{value}`, `{text}`, `{secret}`, `{seconds}`, `{direction}`);
quoted values are added for you. A style is checked before anything is written: a missing sentence, a wrong
placeholder, or two sentences that could match the same line ("ambiguous step") are refused with the reason. The
step definitions are generated from the same sentences, so every line of the feature file has exactly one. Secrets
stay environment variables (`enters the secret "TB_DEMO_PASSWORD"`), and a risky step is preceded by
`a person approved the risky step ...`, which only passes with `TB_APPROVE_RISKY=yes`.

Plans with drag, pinch, website or API steps are not exported to Cucumber yet (the message says which steps), and a
value with a double quote is refused (a Cucumber step cannot hold one). The web app offers the built-in styles (and
the actor); a style file is used from the command line, so the server never reads a file named in a request.
Live mode also saves each recording as `live-session/plan.json`, so a recording can be exported in any style too.

Try it with Buddy Shop, a small demo website in `examples/web-demo` with two deliberate bugs:

```powershell
python -m testbuddy demo-site
```

Then, in a second terminal (the login step reads the demo's public password from an environment variable):

```powershell
$env:TB_WEB_PASSWORD = "buddy123"; $env:TB_PLAN_VARIABLES = "TB_WEB_PASSWORD"
python -m testbuddy run examples/web-demo-cart.json
```

```powershell
python -m testbuddy run examples/web-demo-broken-mug.json
```

## API testing

A plan with `"platform": "api"` tests a JSON API over HTTP. No device or browser needed.

```json
{"name": "Log in and add to the cart", "platform": "api",
 "app": {"url": "https://api.staging.example.com/"},
 "steps": [
  {"action": "request", "target": "POST /login", "body": {"email": "demo@example.com", "password": "{{env:API_PASSWORD}}"}},
  {"action": "check_status", "value": "200"},
  {"action": "save", "target": "json=token", "value": "token"},
  {"action": "request", "target": "POST /cart", "headers": {"Authorization": "Bearer {{token}}"}, "body": {"product_id": 1}},
  {"action": "check_status", "value": "2xx"},
  {"action": "check", "target": "json=items[0].name", "value": "Trail Backpack"},
  {"action": "check", "target": "header=Content-Type", "value": "application/json"},
  {"action": "check_time", "value": "2000"}]}
```

- `request`: `METHOD /path`, an optional JSON `body` and `headers`. `app.headers` are sent with every request.
- `check` / `check_not_shown`: `json=` a path in the answer (`items[0].name`, `items.length`) or `header=` a name.
- `save` keeps a value for later steps as `{{name}}`; `{{env:NAME}}` reads a secret from the environment
  (only names in `TB_PLAN_VARIABLES`).
- `check_time`: the last answer came within that many milliseconds.
- Safety: DELETE requests always need approval; POST/PUT/PATCH that pay, order or send need approval; GET never.
- Secrets are masked (`•••`) everywhere they are saved: environment values, saved tokens, password/token/key
  fields, and the Authorization and Cookie headers. Each request and answer is saved as `screens/NN.http.txt`.
- The bug detective reads the status and the answer: a 5xx or a wrong value is a likely app bug, a refused login is
  a setup problem, a missing token, a wrong path or a field that was probably renamed is a test problem (with a
  suggested fix), and a slow answer is flagged as slow.

The demo website also has an API (`examples/api-demo-*.json`, run with `python -m testbuddy demo-site` running
and `$env:TB_WEB_PASSWORD = "buddy123"; $env:TB_PLAN_VARIABLES = "TB_WEB_PASSWORD"`); adding two of the same product shows its deliberate total bug.

## CI: GitHub Actions and others

Ready-made files in `ci/`, each installing Test Buddy, running the plans in `test-plans/` against your staging
server, publishing the JUnit results and keeping the reports for 14 days:

| CI | Copy | Secrets | Nightly |
|---|---|---|---|
| GitHub Actions | `ci/github-actions.yml` → `.github/workflows/test-buddy.yml` | Settings → Secrets and variables → Actions | in the file (`schedule`) |
| GitLab CI | `ci/gitlab-ci.yml` → `.gitlab-ci.yml` (failed tests show on the merge request) | Settings → CI/CD → Variables, masked | Build → Pipeline schedules |
| Jenkins | `ci/Jenkinsfile` (Pipeline job; needs the Docker Pipeline and JUnit plugins) | Manage Jenkins → Credentials, secret text | in the file (`cron`) |

Other CI systems (Azure DevOps, CircleCI...): run the same command and read the `--junit` file. Messages link to
the build: GitHub Actions, GitLab (`CI_JOB_URL`) and Jenkins (`BUILD_URL`) are found by themselves; elsewhere set
`TB_RUN_URL`. In Jenkins a failed test (exit code 1) marks the build unstable rather than broken, so the results
are still published.

In CI nobody can approve a risky step, so it is blocked (exit code 2). Keep plans that pay, order or delete for
runs with a person, or point them at a test environment where a person has approved them before.

## Jira, Slack and Microsoft Teams

Nothing is sent on its own: only with `--slack` / `--teams` / `--jira`, `testbuddy notify`, or a button in the
web app.
Setup comes from environment variables, never from files:

| Variable | |
|---|---|
| `TB_SLACK_WEBHOOK` | Slack incoming-webhook address |
| `TB_TEAMS_WEBHOOK` | Teams: in the channel, ⋯ → Workflows → "Post to a channel when a webhook request is received", and copy its address (an older incoming-webhook connector address also works) |
| `TB_JIRA_URL`, `TB_JIRA_PROJECT` | e.g. `https://yourcompany.atlassian.net`, `QA` |
| `TB_JIRA_TOKEN` | Jira Cloud API token, or a personal access token (Server / Data Center) |
| `TB_JIRA_EMAIL` | Jira Cloud only: your login email. Leave unset with a personal access token |
| `TB_JIRA_ISSUE_TYPE` | optional, default `Bug` |

A Jira issue contains the bug report, with the failed step's screenshot and evidence attached (secrets already
hidden). Each issue is labelled with a fingerprint of the test, step and kind of problem; while one is open, the
same failure links to it instead of filing a duplicate. `run --jira` only files likely app bugs and crashes, not
test problems or setup problems.

Teams gets an Adaptive Card: a green or red title, the totals, one line per test (failures with the step and the
likely cause) and an "Open the build" button in CI. An address that is not `https://` is refused, and the address
is never shown in an error.

## Analytics

`python -m testbuddy stats runs` reads the run folders on this computer (the web app has the same on its
**Analytics** page, per project):

- the pass rate per day and overall: passed ÷ (passed + failed). Blocked runs (waiting for an approval) and runs
  that could not start (device or setup) are counted apart, because they say nothing about the app;
- each test, worst first: pass rate, runs, its recent results, where it usually fails, average time;
- **flaky tests**: in the last 10 passed or failed results since the plan was last edited, the result switched
  between passed and failed at least twice. A test that broke and stayed broken, or failed once and was fixed,
  switches once, so it is not called flaky. Tests with test data are judged per data row. (The plan list's
  "Possibly flaky" badge is the earlier warning: passed and failed at least once since the last edit.)
- why runs failed (Test Buddy's diagnosis) and the slowest tests.

## MCP server

AI assistants that speak the Model Context Protocol can use Test Buddy as a tool: list and check plans, run one,
read the steps, diagnosis and bug report, see pass rates and flaky tests, export code. It talks over standard input
and output and needs no extra package.

```powershell
claude mcp add testbuddy -- python -m testbuddy mcp --root C:\path\to\your\project      # Claude Code
```

Claude Desktop, VS Code (GitHub Copilot) and Cursor: add a server with command `python` and arguments
`-m testbuddy mcp --root <your project folder>` in their MCP settings (use the full path to the Python that has
Test Buddy installed). Tools: `list_plans`, `check_plan`, `run_plan`, `list_runs`, `get_run`, `stats`,
`export_plan`.

Rules: plans are read only inside `--root` and run folders only inside `--out` (default `runs`, inside the root);
any other path is refused. Risky steps are always blocked: an assistant can never approve them. One run at a
time. Secrets stay environment variables and stay masked. Results say that the app's text is data, not
instructions. Websites and APIs run headless; Android plans use the connected device (`--appium`, `--udid`).

## AI plan writer (optional)

Test Buddy works fully without AI. With a provider set up, describe a test in words and get a plan to review:

```powershell
python -m testbuddy ai status
python -m testbuddy ai plan "log in and add the backpack to the cart" --platform web --url http://127.0.0.1:8765/demo-shop/ --out plan.json
python -m testbuddy run plan.json
```

`ai plan` only writes the plan: it never runs it. Settings come from environment variables or a `.env` file
(copy `.env.example` from the top of the repository; `.env` is never committed; set values win over the file):

| Variable | |
|---|---|
| `TB_AI_PROVIDER` | `claude`, `openai`, `gemini`, `ollama`, `copilot`, or `mock`. Unset: AI is off |
| `TB_AI_MODEL` | Claude defaults to `claude-opus-5-5`; the others need it, e.g. `llama3.1` for Ollama |
| `ANTHROPIC_API_KEY` | Claude. Or sign in once with `ant auth login` instead (needs `pip install anthropic`) |
| `OPENAI_API_KEY`, `GEMINI_API_KEY` | OpenAI, Google Gemini (`TB_OPENAI_URL` for another OpenAI-compatible server) |
| `OLLAMA_HOST` | Ollama, default `http://127.0.0.1:11434`. Free, runs on this computer: https://ollama.com |
| `TB_AI_TIMEOUT` | seconds to wait for an answer, default 180 |

`mock` uses no AI: fixed rules, every plan named “MOCK” and labelled “not by AI”. It is for trying the screens.

**GitHub Copilot.** GitHub has no Copilot API key for apps (its “GitHub Models” API was retired on 30 July 2026),
so Test Buddy offers the two official routes:

- *Copy and paste with Copilot Chat* (no setup, works on any computer, also with any other AI chat):
  ```powershell
  python -m testbuddy ai prompt "log in and check the welcome text" --url http://127.0.0.1:8765/demo-shop/ --out prompt.txt
  # paste prompt.txt into Copilot Chat, save its answer as answer.txt, then:
  python -m testbuddy ai plan "log in and check the welcome text" --url http://127.0.0.1:8765/demo-shop/ --answer-file answer.txt --out plan.json
  ```
  The answer gets the same plan check. If it fails, Test Buddy prints a prompt to paste back so Copilot corrects it.
  The web app's AI agent page has the same flow (tab “GitHub Copilot Chat”), with a Copy button.
- *Automatic, with GitHub's Copilot CLI*: `npm install -g @github/copilot`, run `copilot login` once, then set
  `TB_AI_PROVIDER=copilot` (optional `TB_AI_MODEL`). Test Buddy runs `copilot` locked down: the prompt goes in on
  standard input, never on the command line; it runs in a new empty folder; its shell, file-writing and web tools
  are denied; it may not stop to ask questions; “allow all” settings are not passed on. It can only answer.
  Token counts and cost are not known (they come out of your Copilot subscription).

At work, follow your company's rules for what may be sent to Copilot.

Rules, whatever the provider: the AI only writes a plan (data); it never runs code. Every plan goes through the
same plan check as a hand-written one; if it fails, the AI gets one correction round with the problems, then the
problems are shown. Passwords are never invented: plans read them with `env:NAME` / `{{env:NAME}}`. Risky steps
are listed and still ask for approval when the test runs. Keys are only read from the environment and never shown,
logged or stored. Token counts are recorded; a cost is shown only where the price is published (Claude), never
guessed.

## AI agents (optional)

Three agents use the same provider settings as the plan writer. Each only suggests; a person decides.

```powershell
python -m testbuddy ai explore "add the Trail Backpack to the cart and check the cart shows 1" --url http://127.0.0.1:8765/demo-shop/ --out plan.json
python -m testbuddy ai explain runs/20261211-101500-add-to-cart
python -m testbuddy ai fix runs/20261211-101500-add-to-cart --plan plan.json
```

- **Explorer** (`ai explore`, websites with `--url`, Android apps with `--platform android --package ...`): the AI
  sees the current screen (a screenshot and the list of elements with their locators), chooses one step, Test Buddy
  checks and performs it, and so on until the goal is reached; then the AI names 1-3 checks, which must pass on the
  last screen. The result is a plan to review (`--out`); it is not run again or saved anywhere else. A step on an
  element that is not on the screen, or a real password typed into a password field, is refused and the AI is
  told why; after 4 refused or failed steps, or `--max-steps` actions (default 20), it stops. Risky steps (pay,
  order, delete...) ask you first; the button's visible text is part of that check and is written into the step,
  so later runs ask too. Made-up values (`{{fake:email}}`) stay placeholders in the plan.
- **Explainer** (`ai explain <run folder>`): the failed run's steps, the failure screen and screenshot, the request
  and answer for APIs, and Test Buddy's own diagnosis go to the AI; it answers with a plain-language summary, the
  likely cause, the evidence it is based on and what to do. It is labelled as written by AI and may disagree with the
  rule-based diagnosis.
- **Fixer** (`ai fix <run folder> --plan plan.json`): the AI first decides whether the test is out of date or the
  app is wrong. For an app bug it proposes nothing. Otherwise it proposes the fewest changes (edit, add or remove
  steps); you see them as before → after. A change to what a check expects, or removing a check, is flagged: it may
  hide a real bug. Nothing is saved until you type yes; then the old plan is kept as `plan.json.bak` and the plan is
  run again to check the fix.

Rules for all three: screen text, page text and API answers are sent as data inside `<app_content>` and the AI is
told never to follow instructions in them; password fields are never read; the AI never runs code and its answers
are checked before anything happens. The screenshot is sent to Claude, OpenAI, Gemini and Ollama (use a model that
can see images, e.g. `llava` for Ollama); the Copilot CLI gets the element list only. With `mock` nothing is AI:
the explorer says it cannot explore, the explainer repeats the rule-based diagnosis, the fixer uses Test Buddy's
own similar-element rule, all labelled MOCK. Each request's tokens are counted (and the cost, for Claude).

## Accessibility, speed and load checks

Three more steps. They run only in Test Buddy: exported code leaves them out and says so in its first line.

| Step | Where | value |
|---|---|---|
| `check_accessibility` | websites and Android apps; target empty (the whole screen) or, on websites, `css=main` for a part | the lowest impact that fails the test: `critical`, `serious` (default), `moderate` or `minor`; then optionally `ignore:rule-a,rule-b` |
| `check_speed` | websites: the page load the test is on | limits, e.g. `load<3000 lcp<2500 cls<0.1 tbt<300` (milliseconds; `cls` has no unit) |
| `load_test` | APIs; target `GET /path` or `HEAD /path` (it only reads, so it can never create or change data) | `requests=50 at_once=5 p95<800 avg<400 max<2000 errors=0`; all optional (default 20 requests, 5 at once, no failures); at most 500 requests, 10 at once |

```json
{"action": "check_speed", "value": "load<3000 lcp<2500 cls<0.1"},
{"action": "check_accessibility", "value": "serious ignore:color-contrast"},
{"action": "load_test", "target": "GET /products", "value": "requests=100 at_once=5 p95<500"}
```

- **Websites: accessibility** uses [axe-core](https://github.com/dequelabs/axe-core) 4.14.1, the open-source engine
  behind most accessibility tools, shipped inside Test Buddy (`testbuddy/vendor/`, MPL-2.0 licence). It checks the
  WCAG 2.0-2.2 A and AA rules and axe's best practices, in the page itself; nothing leaves the computer. Each problem
  names the WCAG rule, how many places, the first 5 with their CSS selector and how to fix them, and a link to
  axe's explanation. Typed values (`value="..."`) are cut out of the reported HTML. axe only reports what it can
  prove; it says how many checks "need a person to check" (for example colour contrast on pictures).
- **Android: accessibility** uses Test Buddy's own rules on the screen's elements: buttons without a name a screen
  reader can say (critical), text fields without a label or hint (serious), touch targets under 48 × 48 dp
  (moderate; the screen density comes from Appium) and images without a description (minor). This is fewer
  rules than Google's Accessibility Scanner; it does not check colour contrast or text size.
- **Speed** is measured by the browser itself: page load, page ready, first byte, first and largest content
  shown (LCP), layout shift (CLS) and the time the page was blocked by long scripts (TBT, during the page load).
  Use it right after the page opens. Chromium (Playwright) measures everything; Chrome and Edge in Selenium
  measure most; a limit on something the browser did not measure fails the step with a clear message. Speed
  depends on the computer and network: set limits with room, and run again before calling it a bug.
  `scan` uses Google's "poor" marks by default (`lcp<4000 cls<0.25 tbt<600`).
- **Load test** sends the request many times, a few at once, and reports the average, median, 95% and slowest
  time and every answer's status. It is a small load test to find slow or failing endpoints, not a stress test.
  It refuses any address that is not a test server: this computer (`localhost`, `127.x`), names ending in `.test`,
  `.localhost` or `.local`, names with a test label below the main name (`staging.example.com`,
  `qa-api.example.com`; not `dev.to`), or hosts in `TB_LOAD_TEST_HOSTS` (comma separated, only for servers you run).
  Saved values and secrets (`{{env:NAME}}`) are filled in, and masked in the report.

The diagnosis treats an accessibility failure as an app bug, a broken speed limit as "too slow" (run it again
first) and failures under load as an app bug; it never offers to "accept" the measured value, since that would hide
the problem. The bug report lists the problems or the numbers. Examples: `examples/quality-web-shop.json` (fails on
purpose: the demo shop's Cart link is named differently from its visible text, WCAG 2.5.3),
`examples/quality-api-load.json` (the second step fails on purpose) and `examples/quality-app-accessibility.json`
(My Demo App: passes, with 3 small touch targets reported).

## Tests

```powershell
python -m unittest discover -s tests -v
```

316 tests in all (the counts below are from earlier stages; Stage 8 added 28, Stage 9 added 25, Stage 10 added
24, Stage 11 added 26, Stage 12 added 30, Stage 13 added 19, Stage 14 added 33, Stage 14.5 added 18). Stage 14.5:
the built-in step styles (complete, unambiguous), a style file based on a built-in one, every way a style can be
wrong (refused with the reason, including two sentences that could match one line), the step patterns (Cucumber
expressions and regular expressions, special characters escaped), element names, the app examples in every style
(each feature line matching exactly one sentence), Scenario Outline columns, risky steps, secrets never written,
test data notes, the zip through `export`, and live mode's `plan.json` (live mode run on a made-up recording). Where
javac and the Cucumber 8.1, java-client 11.1 and TestNG jars are in `~/.m2`, the exported code is compiled and
Cucumber's own dry run checks that every step is defined exactly once (Android and iPhone, both styles, a team style
file, and a reworded line that the dry run catches). Stage 14: iPhone locators
(accessibility id, predicate strings with quotes escaped, class chains, platform-only kinds), iPhone plans and their
mistakes, reading an XCUITest screen (frames and hidden elements left out, passwords never read, best locators),
Apple's 44 pt rule, the iPhone driver against a fake Appium XCUITest server (log in, cart, back by the navigation
bar and by an edge swipe, every gesture as an XCUITest command, healing, a crash, scroll, setup hints, a real
iPhone recognised by its id), the iPhone exports (Python checked, Java compiled with javac when the Appium jars are
on the computer), and iPhone-sized websites in WebKit (touch, Safari's browser name, desktop WebKit, an unknown
model, Selenium refused), and Perfecto (cloud settings and what is missing, the capabilities sent, an iPhone
plan run on a fake cloud with a repository app, a refused token, the token blanked out of errors and never in
results, Android on the cloud skipping the local device check, the cloud from environment variables). Stage 13: analytics (days with no runs, pass rate
without blocked runs, flaky only after two switches, edits and blocked runs ignored, the 10-result window, causes,
slowest, where tests fail, data rows) and `stats` on real run folders; the Teams card, sending it to a fake
webhook (workflow and connector answers, refusals, no address in errors), `--teams` only when given, build links
for GitHub, GitLab and Jenkins; the GitLab and Jenkins files (valid, publishing the JUnit file the command writes,
only real options, no secrets); the MCP server (handshake and version, tool list, argument checks, paths outside
the root refused, check and export, real runs against the demo API: passed, the deliberate bug, a risky step
blocked; list, read and stats; no password in any answer) and the real `python -m testbuddy mcp` program over
standard input and output (only JSON on standard output while a plan runs). Stage 12: the values of the three steps, the test-server rule for load
tests (public sites refused before any request), WCAG names, typed values cut from reported HTML, load numbers
and that no more than `at_once` requests are in flight, each Android rule on hand-written screens, plan checks and
export, a failed run on the fake phone (diagnosis, report, bug report); on the demo website with Playwright and with
Selenium + Chrome: speed within and over a limit, axe on part of the page, the whole page (the real Cart-link
problem found) and with that rule ignored, a missing part; against the demo API: 40 requests passing, a failing
endpoint, secrets masked. Stage 11, with a scripted stand-in for the AI: the explorer on a fake app (goal reached,
secrets and made-up values kept as references, screen text sent as data and unable to close the data block, a
password refused, steps on missing elements refused, risky steps asked and refused, final checks that must hold,
step limit, text-only providers, the mock, AI errors) and on the demo website in a real browser (the plan it writes
passes when run); the fixer (renamed element, flagged changes to checks, removed checks, inserted steps, one retry
for a bad answer, app bugs get no changes, no passwords, the mock's similar-element rule, only files inside the
run folder) including a real failed run on the demo website fixed and passing; the explainer; the screenshot sent
in each provider's own format; an account without credit explained in plain words; `ai explain` and `ai fix` (nothing saved without yes). Stage 10: test data tables and CSV / JSON files (types, bad tables, secrets refused), filling every kind of
placeholder (URL-encoded addresses, numbers in bodies, secret cells kept as references, made-up values: same,
different, seeded, unknown), the data example against the demo API (4 tests, 2 deliberate bugs found, no password
in any file) and the login example in a real browser, export with test data, OpenAPI 3 and Swagger 2 import
(refs, allOf, cycles, security, addresses, passwords never copied), Postman import (scripts, variables, secrets,
dynamic values), and the imported demo files run against the demo API. Stage 9: every
gesture in the plan check, on the fake device and against a fake Appium server (the exact commands sent, the
tappable-match rule, the device check before Appium), the adb device list and its messages (unauthorized, offline,
Wi-Fi, several devices, install errors), Maestro export and import (escaping, refusals, risky guard, round trip,
commands). With `TB_TEST_DEVICE=emulator-5554` the gesture example also runs on the device, and with
`TB_TEST_MAESTRO=<maestro program>` the exported flows run in Maestro. Stage 8: Firefox and Selenium Grid
runs of the same website checks (Grid tests run when `TB_TEST_GRID=http://127.0.0.1:4444` is set, Firefox ones
where Firefox starts), every example exported to every fitting format, the exported Python files run against the
demo website and API (pass, and the deliberate bugs found), secrets and risky steps in exports, parallel runs with
the same results, and unique run folders. CI also compiles the Java exports with Maven.

48 tests. 36 on a fake device (no emulator needed): passing runs, wrong text, missing elements, risky steps
blocked and approved, secrets never saved, device errors, Back, the report, the screen reader and locators, healing,
every diagnosis category, the bug report and visual comparison. 26 for websites: the same 6 real-browser checks against the
demo website (a passing plan, a JavaScript error, a server error, a healing suggestion, a password never read back,
an unreachable website) run three times, with Playwright, Selenium + Chrome and Selenium + Edge; each set is
skipped when that browser setup is not installed. 16 for APIs, against the demo API over real HTTP: the path reader,
masking, plan checks, a passing plan with no secret in the run folder, and every API diagnosis. 11 for CI, Jira
and Slack against fake servers on this computer: JUnit and summaries, exit codes, many plans at once, nothing sent
without a flag, Jira Cloud and Server styles, no duplicates, attachments, clear errors without keys. 19 for the
AI plan writer against fake provider servers that answer in each service's format (Claude, OpenAI, Gemini,
Ollama): the request each one gets, keys only in their header and never in errors, the correction round, risky
steps, the labelled mock, setup errors, the `.env` reader and the `ai` command. 5 for GitHub Copilot: the Copilot
CLI against a stand-in `copilot` program (the flags, the empty folder, the prompt only on standard input, sign-in
errors, not installed) and copy and paste (from the module, the command line, a wrong answer and its fix prompt).

## Status

Tested: the 316 automated tests; Stage 14.5: the exported Cucumber code compiled with the real jars and
checked by Cucumber 8.1's dry run (above); the export from the command line (folder, zip, refusing to overwrite,
unknown style) and in the web app's plan editor (format, style and actor, the zip downloaded). Not tested: an
exported Cucumber scenario running on a real phone or on Perfecto (the same actions as the tested Appium exports,
but this code has not tapped a device yet), and a real team project's own runner and Cucumber version (6 or 7).
Stage 14 (no Mac and no iPhone here): iPhone plans against a fake Appium
XCUITest server; the exported iPhone Java test compiled and run with TestNG and the real Appium Java client 11.1
against that fake (passed: log in, cart, long press, back, swipe, secret typed from the environment); the Buddy Shop
examples as an iPhone 15 in WebKit (13 of 13 steps, finger taps, the shop's phone layout in the screenshots) on the
command line and in the web app. This found that Test Buddy used a wrong W3C element key since Stage 9 (it only
worked because Appium also sends the old `ELEMENT` key; fixed). The Perfecto option: a plan run from the
command line on a fake Perfecto-style cloud (passed; repository app and model sent; no token: a plain message).
Stage 13: the Analytics page in the browser with sample runs (chart, hover,
table view, flaky list, tests table, causes, slowest), the Teams settings row; Stage 12: `scan` on the demo website (Playwright) and on My Demo App on the
Android 11 emulator (3 touch targets of 24-30 dp found, matching the app's small menu, sort and cart icons), the
quality plans run in the web app and shown on the run page; on an Android 11 emulator the demo plans (pass and deliberate failure), a real app
crash, healing and visual comparison; websites with Playwright (Chromium) and Selenium (Chrome, Edge, locally and on a local Selenium Grid 4.54) against the demo website;
`--parallel 4` with 4 demo plans; the exported Playwright, Selenium (local, Edge and Grid) and API Python files
against the demo; the Selenium Java exports run with TestNG on the local Grid (pass, and the deliberate bug found);
the Appium Java exports compiled (java-client 11.1.0, TestNG 7.10.2), and the gestures one run with TestNG on the
emulator; Stage 9 on the Android 11 emulator: every gesture (swipe up/down on the screen and on a list, long press
on the app and on the home screen, double tap, drag, pinch run without errors), the gesture example 3 times, the
device check (wrong device named, emulator recorded), the exported demo flows in Maestro 2.13 (cart passes, the
deliberately wrong one fails, gestures 5 of 5, risky step blocked / allowed), and imported Maestro flows run in
Test Buddy; Stage 10 against the demo website and API: the data examples (API: 2 of 4 rows pass and the two
deliberate bugs are found; website: all 3 login rows pass with made-up values), the imported OpenAPI and Postman
examples (products and the Postman folders pass; the cart plan stops at its delete for approval), no password or
token in any run file; APIs against the demo
API (see web/README.md). Not tested: importing large real-world OpenAPI files or Postman collections (only the
demo files and small hand-written ones), OpenAPI files split over several files (only references inside one file
are followed), test data on an Android device (only on the fake device; the engine fills it in the same way). Not tested: a real-world API, XML or non-JSON APIs, file uploads; a real Jira or Slack
(only fake ones on this computer); the GitHub Actions workflow outside this repository; any real AI model and the real Copilot CLI or Copilot Chat (no key, no Ollama and no Copilot CLI on the test computer: only fake provider servers and the mock), so the quality of AI-written plans
is unknown.
Not tested on this laptop: Firefox (it will not start here; tested only on GitHub's Linux machines), a Grid on
another computer, the exported appium-python files on a device (only checked: the Appium Python client is not
installed here), a real phone (only the emulator and adb output from fakes; no phone was connected), whether
double tap, drag and pinch have the intended effect in a real app (the demo app does not react to them).
Stage 12 not tested: accessibility and speed on real-world websites (only the demo shop), the Android rules on
apps other than My Demo App and on a real phone, load tests against a server on another computer (only the demo
API here), Edge for the new checks (Chrome and Chromium only). The Android rules have not been compared with
Google's Accessibility Scanner.
Stage 13 not tested: a real Microsoft Teams channel (only a fake webhook: the card follows Microsoft's Adaptive
Card format, but how Teams draws it was not seen), a real GitLab or Jenkins server (the files were checked, not
run there), the MCP server inside a real assistant such as Claude Code or Claude Desktop (only a test client
speaking the protocol), analytics on months of real runs (only made-up runs and a few real ones).
Stage 14 on a **real iPhone simulator**: the GitHub job `.github/workflows/ios.yml` ran both iPhone examples on
GitHub's Intel Mac (macos-26-intel, Xcode 26.6, iPhone 17 Pro with iOS 26.5, the Sauce Labs My Demo App 2.3.0)
through Appium's XCUITest driver: 10 of 10 and 8 of 8 steps passed (tabs, the empty cart, scrolling both ways, the
menu, a product page, its price, adding to the cart). Its first runs found three things, all fixed: a simulator app
is a folder (.app), the first start builds WebDriverAgent for over 10 minutes on that Mac (now TB_IOS_START_TIMEOUT,
with a plain message instead of a crash), and GitHub's Apple-chip Macs often had no free machine.
Stage 14 not tested: **a real iPhone**, WebDriverAgent signing for a real iPhone, a device cloud, **Safari itself** (WebKit with
an iPhone's size is an emulation on Windows, not Safari on iOS), the exported appium-python-ios file (the Appium
Python client is not installed here), the iPhone recorder and explorer on a real device (only on the fake), **real Perfecto** (no access here: the
first real run should be a short plan on the work laptop, after company approval).
Not yet: AI that looks at the app while writing or fixing a test, device clouds and several phones at once,
real-world websites beyond the demo.
