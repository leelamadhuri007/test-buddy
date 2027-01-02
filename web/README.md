# Test Buddy web app

A web page around the [engine](../engine): create test plans in a form, press **Run**, watch the steps tick off live
on the Android device, approve or block risky steps, and keep a history of every run with screenshots.

It runs on your own computer only (`http://127.0.0.1:8765`). Everyone logs in; work is kept in projects. It is still
not reachable from other computers: hosting it for a team (HTTPS, a server) comes in a later stage.

## One-time setup

For Windows. On a Mac or Linux, see [Setup on macOS and Linux](#setup-on-macos-and-linux).

Needs:

- **Python 3.11 or newer** (3.12 recommended), from [python.org](https://www.python.org/downloads/). Tick *Add python.exe
  to PATH* in its installer.
- **Node.js 20.19 or newer in version 20, or 22.12 or newer** (not 21), from [nodejs.org](https://nodejs.org/). The LTS
  version is a good choice.

Open a new PowerShell window after installing them. From the repository folder:

```powershell
powershell -ExecutionPolicy Bypass -File web\setup.ps1
```

This creates `.venv` (Python packages, the exact hash-checked versions from the lockfile; see
[requirements/README.md](../requirements/README.md)), downloads the test browser for website tests once (Chromium from
Playwright: in December 2026 about 440 MB to download and about 1 GB on disk; the sizes change with each Playwright
version, so yours can differ) and builds the web interface. Nothing is installed system-wide. If that browser download is
blocked (some work networks), setup continues and reminds you at the end: choose **Selenium** in Devices & settings to
test websites with the Chrome or Edge already on the computer.

Setup checks Python and Node.js first and stops with an explanation, before it creates or downloads anything, if one is
missing or too old. It is safe to run again, for example after an update: it keeps `.venv` and your data (`web/data`),
and replaces `web/frontend/node_modules` with exactly the versions in `package-lock.json`, which it never changes
(`npm ci`). Stop Test Buddy and `npm run dev` first, because Windows cannot replace files that are in use.

| If setup says | Do this |
|---|---|
| Python is only a shortcut to the Microsoft Store | Install Python from python.org and open a new window. If it is already installed, turn the shortcut off: Windows Settings > search for *App execution aliases* > `python.exe` |
| Node.js is not found or not supported | Install the LTS version from nodejs.org and open a new window |
| The `.venv` folder is incomplete | An earlier setup was interrupted, so Python or pip is missing in it: delete the `.venv` folder and run setup again. Setup never deletes it itself |
| Running scripts is disabled on this system | `-ExecutionPolicy Bypass` covers this one command and changes no setting on the computer, but a company policy can overrule it: ask your IT team |
| The specified wildcard character pattern is not valid | The folder's name stops PowerShell from opening the script: see *Square brackets in folder names* below |

**Square brackets in folder names:** Windows PowerShell reads `[...]` in a path as a search pattern. With some names, such
as `[QA-2026]` or `[2025-2026]`, it cannot open any script in that folder or in a folder inside it, so setup never starts
and only *The specified wildcard character pattern is not valid* is shown. Other names, such as `[2026]`, work. The
solution is to rename the folder without the brackets, for example `QA-2026` or `(QA-2026)`, or to move Test Buddy to
another folder. Do this before the first setup: a `.venv` remembers where it was made, so if you rename or move the folder
later, delete `.venv` and run setup again (your data in `web/data` stays).

**Upgrading from Python 3.9 or 3.10** (no longer supported): install Python 3.12, delete the `.venv` folder (it keeps
the Python it was made with) and run the setup again. Your plans, runs and accounts are in `web/data`, not in `.venv`.

### Setup on macOS and Linux

| System | Support |
|---|---|
| macOS 14 or newer, Apple chip or Intel | meant to work (on an older macOS, setup warns and goes on, but the test browser will probably not work) |
| Ubuntu 22.04 or newer | meant to work |
| Other Linux systems, such as Debian, Mint or Fedora | best effort: not tested |
| Alpine Linux | not supported: the test browser's package does not exist for it |

**What is tested:** the GitHub checks for this setup are meant to run on Ubuntu 24.04, Ubuntu 22.04, macOS 26 on an Apple
chip and macOS 26 on Intel, and on no other version. Their results are on the repository's **Actions** page, under *macOS
and Linux setup*. Nobody has tried this setup yet on a real, newly configured personal Mac or Linux computer.

Install the same Python and Node.js versions as above. Ubuntu 22.04's own Python (3.10) and the Node.js of Ubuntu 22.04
and 24.04 are too old: install newer ones next to them. Setup looks for `python3`, `python3.12`, `python3.13`,
`python3.14` and `python3.11`, and takes the first one that is new enough. Then, from the repository folder:

```sh
sh web/setup.sh
```

It does the same as the Windows setup, and is just as safe to run again: it checks everything first, and never deletes or
changes `.venv`, `web/data` or a `.env` file that is already there, apart from updating the packages in a working `.venv`.
Stop Test Buddy first.

The Python environment and the project's packages go into this folder (`.venv` and `web/frontend/node_modules`). The test
browser goes into your own browser cache, outside this folder: `~/.cache/ms-playwright` on Linux,
`~/Library/Caches/ms-playwright` on macOS.

| If setup says | Do this |
|---|---|
| Do not run it with sudo or as root | Run it as your normal user. With `sudo`, the files would belong to the administrator, and you could not update them later |
| Python is only Apple's stand-in | Install Python from python.org and open a new window |
| Python's venv part is missing | Ubuntu and Debian have it in a package of its own: run the `sudo apt install` command that setup shows |
| The `.venv` folder is incomplete | An earlier setup was interrupted, or the folder came from Windows: delete the `.venv` folder and run setup again |
| The test browser was downloaded but does not start | Linux lacks libraries it needs. On Ubuntu or Debian: `.venv/bin/python -m playwright install-deps chromium` (asks for the administrator password). Setup never installs them itself |

**Start it** as described below, with these commands instead:

```sh
export TB_WEB_PASSWORD="buddy123"
export TB_PLAN_VARIABLES="TB_WEB_PASSWORD"
.venv/bin/python -m testbuddy_web
```

Messages inside Test Buddy show the command for your system, or both forms. Some guides, such as the Android one,
still show only the Windows form. There, use `.venv/bin/python` for
`.venv\Scripts\python`, and `export NAME="value"` for `$env:NAME = "value"`.

## Start it

1. **Android tests only:** start the Android emulator (or connect a phone) and run `appium.cmd --address 127.0.0.1` in
   another terminal. First time? See the [Android setup guide](../docs/android-setup.md). Website and API tests need
   neither.
2. **Before starting Test Buddy**, in the window you will start it from, set the passwords your plans read and list
   their names in `TB_PLAN_VARIABLES`. Set **both**: a plan can read a variable only when its name is listed there,
   and a running Test Buddy never sees variables set later. For the examples:

   ```powershell
   $env:TB_WEB_PASSWORD = "buddy123"
   $env:TB_PLAN_VARIABLES = "TB_WEB_PASSWORD"
   ```

   `buddy123` is the public demo password of Buddy Shop, the demo website (website and API examples). For the Android
   examples, also set `$env:TB_DEMO_PASSWORD = "10203040"` (My Demo App's published demo password) and list both names:
   `$env:TB_PLAN_VARIABLES = "TB_WEB_PASSWORD,TB_DEMO_PASSWORD"`. These lines last only for that window.
3. Start Test Buddy from the repository folder, with the Python that setup made in `.venv`:

```powershell
.venv\Scripts\python -m testbuddy_web
```

The page opens in your browser. Press Ctrl+C in the terminal to stop it. If you set or change a variable, stop Test
Buddy and start it again. A step-by-step first test is in the [Quick start](../README.md#quick-start-windows).

Only one Test Buddy can run with the same data folder: a second one stops with *it is already running with the data
folder*, and changes nothing. `--data-dir` gives another one its own folder. The small `server.lock` file in the data
folder belongs to this check: leave it there.

### Stopping Test Buddy

Press **Ctrl+C once**. Test Buddy starts nothing new, asks every run, recording and AI exploration to stop, and waits
until each has closed its browser or phone. A run shows *Stopped* only after that. There is no time limit: after 60
seconds, and every minute after that, the terminal says what is still open.

Press **Ctrl+C again** to end everything at once. Runs that had not ended are then shown as an error after the next
start, never as *Stopped*, because nothing could confirm it. Browsers are closed, but a phone can stay in use for some
minutes, and a request that was already sent may still take effect on the tested server. Closing the terminal window
can end Test Buddy the same way.

When a phone session cannot be closed, Test Buddy keeps the phone reserved for 5 minutes, until Appium ends that session
itself. Docker has its own time limit: see [docs/docker.md](../docs/docker.md#stopping).

**Docker** (website and API tests, and the first step towards hosting): see
[docs/docker.md](../docs/docker.md). It runs separately from this install and never uses its `web/data` folder.

## Accounts, roles and projects

- **First start:** the page asks you to create the first account. It is an admin. This only works on the computer
  that runs Test Buddy, and only while there are no accounts.
- **Roles:** *viewer* can look at plans, runs and reports. *tester* can also write, record and run tests, use the AI
  agent, approve or block risky steps and share to Jira or Slack. *admin* can also manage people, projects and
  settings. The server checks the role on every request; the page also hides buttons you cannot use.
- **Stopping a run:** the person who started it, or an admin, can press **Stop** on its page, also while it waits. The
  current step finishes first. What the test already did (orders, messages) is not undone.
- **Projects:** plans and runs belong to a project; pick it at the top of the menu. People see only the projects they
  are members of (admins see all). Something in another project answers "not found". Plans and runs made before
  version 0.7 are in the **Default project**.
- **People & projects** (admins): add people with a first password, change role, projects or password, switch an
  account off (its sessions end at once), add, rename or delete empty projects, and the **activity log**: logins,
  failed logins, plan changes, runs started (and by whom), approvals, blocks and stops, Jira/Slack shares, settings and
  account changes. Everyone can change their own password there (**My account**).
- **Locked out?** After 5 wrong passwords an account waits 15 minutes. On the computer that runs Test Buddy:
  `.venv\Scripts\python -m testbuddy_web --reset-password USERNAME` (from the repository folder; asks for the new
  password twice, unlocks the account and ends its sessions). With PostgreSQL, stop Test Buddy first and start it again
  afterwards.
- **Security details:** passwords at least 10 characters, not common, not containing the username; stored only as a
  salted scrypt hash. The session cookie is random, HttpOnly and SameSite=Strict, and only its SHA-256 is stored;
  a session ends after 12 hours without use and after 7 days at most. Every change must carry a header that only the
  Test Buddy page sends, so other websites cannot act in Test Buddy through your browser; a change is also refused
  when the browser says it comes from another site (Origin, Sec-Fetch-Site). If Test Buddy is reached through a proxy
  that changes the address, list the page's address in `TB_TRUSTED_ORIGINS` (e.g. `https://testbuddy.example`).
  No passwords or keys are written to the activity log. The Appium and Selenium Grid addresses cannot be saved with a user
  name, a password or anything after a `?` or `#`, and the Perfecto cloud name only as a name or
  `https://<name>.perfectomobile.com`; people who are not admins, the checks and the activity log show only
  `http://host:port`. Wrong passwords for names that do not exist are limited
  like real accounts, and one computer can try at most 20 times in 15 minutes (kept in the database: a
  restart does not reset it). Logging in or changing your password starts a new session; a password change ends all others.
- **Every route has an explicit role** (`ROUTE_ROLES` in `auth.py`); a route missing from it is refused for everyone,
  admins included. Choosing a project you are not a member of is refused. Answers carry security headers (a content
  security policy, no framing, no sniffing, no caching of API answers; HSTS only over HTTPS); run files are
  served sandboxed.

## Pages

| Page | What it does |
|---|---|
| Dashboard | Number of plans and runs, pass rate of the last 20 runs, recent runs with the reason for each result |
| AI agent | Optional. Describe a test in words, choose website, API or Android app; the AI writes a plan that has passed the plan check, with its guesses, questions and risky steps listed. **Save and open in editor** or **Save and run** (nothing is saved or run before you click). A **GitHub Copilot Chat (copy and paste)** tab works with no setup at all: get the prompt, Copy, paste Copilot's answer back, and it is checked the same way (a wrong answer gives a ready-made fix prompt). Shows which provider is used, a loud **MOCK — NOT AI** badge for the mock, and tokens used. Without a provider it explains the setup (Ollama is free). **Explore the app live** (with a provider): give a goal and a website address or app package; watch the screen and the AI's reasons for each step, answer **Yes, do it / No, stop here** for risky steps, **Stop** at any time, then **Save and open in editor** or **Save and run** the plan it wrote. One exploration at a time; on a phone it uses the device like a run. See engine/README.md |
| Record a test | The live phone screen (Android, or an iPhone through Appium on a Mac or a device cloud), or a website, in the browser. Click to tap, type and check (apps also long press, double tap and swipe left / right); every action becomes a step with a robust locator. For an **API**: send requests, see the answer, and click **Check** or **Save** next to any value. No AI, no code |
| Test plans | Your plans, last result, Run, “Possibly flaky” and baseline badges. **Import OpenAPI, Postman or Maestro** (paste or choose the file; optionally another API address) makes plans and lists anything it could not convert; passwords and keys are never copied. Tick plans and **Run selected**, or **Run all**: website and API tests run side by side (see settings), app tests wait for the device. Examples for the free demo app and the Buddy Shop demo website (served by Test Buddy at /demo-shop/) with one click |
| Plan editor | Name, Android app, iPhone app (bundle id), website or API address, and steps in a form (or as JSON), including the gestures (swipe, long press, double tap, drag, pinch) for apps. **Test data**: a table (type it, or load a CSV / JSON file); the plan runs once per row and `{{column}}` in any step is that row's value; `{{fake:email}}` and other made-up values. Mistakes (a missing column, a password in the table) are listed in plain English before saving. **Export as code**: download the saved plan as a Playwright, Selenium, Appium or Python API test (viewers may export too) |
| Run (failed) | **AI help**: **Explain with AI** (summary, likely cause, evidence, what to do) and **Suggest a fix with AI** (changes shown as before → after, a warning to confirm when a check would expect something else). **Approve: save the fix and run again** saves it and starts the check run; **Undo the fix** puts the old plan back. Both are kept with the run, labelled with the AI and model (or MOCK), with tokens and cost |
| Run | Live progress, the test data row and made-up values it used, screenshot after every step (for APIs: the request and answer, secrets hidden), expected vs actual, the approval card for risky steps, link to the full report. After a failure: **What went wrong** (app crash, app bug, test needs updating, app too slow, setup problem, or needs a person), suggested fixes with **Use this**, crash log, and **Download bug report**. **Share**: Create Jira issue / Send to Slack / Send to Teams, each after you confirm. Passed runs can become the **visual baseline**; later runs show which screens look different |
| Analytics | Pass rate, runs per day (passed, failed, blocked), flaky tests, each test's record worst first (recent results, where it usually fails, average time), why runs failed and the slowest tests, for the last 7, 30 or 90 days of the chosen project |
| Devices & settings | **What you can test**: websites, APIs, Android apps and iPhone apps, each *Ready*, *Needs setup* (with what is missing) or *Can't check from here* (a device cloud, a Selenium Grid, or Appium on another computer), then every single check (adb, device, Appium and its Android driver, Java, website browsers, AI provider); **Phones and emulators**: every connected device, ready or what to fix (unlock and tap Allow, plug in again...), and **Use this device**; settings: app file, device, Appium address, wait time, whether website tests run with Playwright (Chromium, Firefox, WebKit, or **iPhone 15**: WebKit with an iPhone's screen, touch and Safari's browser name; an emulation, not a real iPhone) or Selenium (Chrome, Edge or Firefox), an optional Selenium Grid address, and how many website and API tests run at the same time (1 to 8, default 2). Whether Jira, Slack and Teams are set up, how to set them up, and Slack and Teams test messages |

## Rules

- The recorder, the API recorder and the AI explorer exist once per server: while one is open only the person who
  opened it (and admins, who may stop it) sees its screen, steps and answers; others see who is using it.
- One device user at a time: a run or a recording. Starting another shows "The device is busy". **Run selected**
  and **Run all** queue app tests for the device instead ("Waiting for the device...").
- Website and API tests do not need the device: up to the "at the same time" setting run together, the rest show
  "Waiting for a free place" until one finishes.
- The recorder asks before a risky tap, only accepts `env:NAME` in password fields, never reads password text, and
  closes itself after 15 minutes without use.
- Fixes are only suggested. A person presses **Use this**; a test is never changed silently, because a renamed
  button can also be a real app bug.
- A plan is marked “Possibly flaky” when it both passed and failed since it was last edited.
- Risky steps (pay, transfer, buy, checkout, delete, confirm...) pause the run and show **Block / Approve**. No answer in
  10 minutes means blocked.
- Secrets are never stored as text: `env:NAME` values are read from the computer when the step runs and shown as hidden
  (a screenshot shows what the screen shows). Plans can read only the names in `TB_PLAN_VARIABLES`, never Test Buddy's
  own secrets.
- Run files are only served from inside their run folder.
- App files (.apk, .ipa, or an .app folder for the iOS simulator) are only installed from the app folders on the
  computer that runs Test Buddy: `web/data/apps/shared/` (every project) and `web/data/apps/<project id>/` (that
  project only). Copy the file in, then give its file name in Devices & settings, the recorder or a plan. Any other
  path, a link leading out of the folder, or a file that is not an app is refused with the same message whether it
  exists or not. Device-cloud repository keys (e.g. `PRIVATE:my-app.apk`) are passed to the cloud unchanged.
- Behind a reverse proxy (HTTPS): Test Buddy ignores `X-Forwarded-For` / `X-Forwarded-Proto` unless the request
  comes from an address listed in `TB_TRUSTED_PROXIES` (comma-separated, e.g. `127.0.0.1` when the proxy runs on
  the same computer). Only then are HSTS, the Secure session cookie and per-person login limits based on what the
  proxy reports. Never use `*`.
- Sharing Test Buddy with a team: set `TB_DEPLOYMENT=hosted`, put an HTTPS reverse proxy in front of it, and create
  the first admin account before the proxy is reachable. Every setting and a hosted checklist:
  [docs/security-configuration.md](../docs/security-configuration.md).
- Login limits (5 wrong passwords per account, 20 per computer within 15 minutes) are kept in the database, so they
  hold across simultaneous requests and restarts. Names and addresses are stored only as keyed hashes.
- Data: `web/data/testbuddy.db` (SQLite: plans, runs, settings, accounts, projects, activity log) and
  `web/data/runs/` (reports, screenshots). Both are ignored by git; keep them private.
- PostgreSQL instead of SQLite is optional, on Linux and macOS: [docs/postgresql.md](../docs/postgresql.md). It starts empty
  (SQLite data is not copied). The Windows install above and Docker are SQLite-only.

## For developers

- Backend: `web/backend/testbuddy_web` (FastAPI). `app.py` API, `runs.py` background runs and approvals,
  `recorder.py` screen recorder, `api_recorder.py` API recorder, `db.py` the database (SQLite), `postgres.py`
  PostgreSQL. The demo shop and its API are served at `/demo-shop/`.
- Frontend: `web/frontend` (React 19, Vite, Tailwind 4). `npm run dev` serves it on :5173 with API calls sent to
  :8765; `npm run build` makes `dist/`, which the backend serves.
- Tests (fake device, no emulator needed):

```powershell
cd web\backend; ..\..\.venv\Scripts\python -m unittest discover -s tests -v
```

- Security tests with Python's internet access cut off (only this computer reachable): from `web/backend`,
  `python ../../engine/tests/offline_guard.py test_security.py` (from `engine`: `python tests/offline_guard.py
  test_security.py`).
- Dependency scans (CI job `dependency-audit` fails on any known Python vulnerability and on high or critical npm
  ones): `pip freeze --exclude-editable > installed.txt`, then `pipx run pip-audit -r installed.txt --no-deps
  --disable-pip`; and `npm audit --package-lock-only --audit-level=high` in `web/frontend`. Both send package names
  and versions to PyPI / OSV and npm, nothing else.

## Status

Stage 14.5: **Export as code** offers **Cucumber feature + Java steps** for Android and iPhone plans: a zip with the
feature file, the Java steps, hooks and runner, and HOW-TO-RUN.md, in a built-in **step style** (plain "I tap", or
"the user clicks on" with a Scenario Outline and test-case id) and with the actor of your choice ("customer").
A team's own style file is used from the command line (`testbuddy export --style`); the server never reads a style
file named in a request. Checked in the browser: choosing Cucumber shows the style and actor, and Download gives the
zip. 135 web app tests now (Stage 14.5 added 3).

Stage 14: **iPhone apps** everywhere a plan is chosen (plan editor, recorder, AI plan writer and explorer: an iPhone
app needs its bundle id), the gesture steps in the plan editor (saving a plan with gestures in the editor used to
drop their values: fixed), iPhone plans labelled 📱 in the list, **Export as code** offers Appium iPhone (Java and
Python), the recorder scales an iPhone's screen (points) to its screenshot (3 pixels per point), and the readiness
check explains that iPhone apps need a Mac. **App tests run on**: this computer's Appium or the **Perfecto**
device cloud (cloud name, device model or id, OS version; the security token only from `TB_PERFECTO_TOKEN` on
the computer running the web app, never a setting; the readiness check says what is missing). Browser setting: **WebKit** and **iPhone 15**. Checked in the browser:
an iPhone plan with gestures saved from the editor unchanged; the recorder's iPhone form; starting an iPhone
recording against this computer's Appium (no iPhone driver) gives the plain reason and what to do; the demo shop
run as an iPhone 15 passed and the run page says "not a real phone"; choosing Perfecto shows its fields, saves,
and the readiness check reports the missing token. Not tried against real Perfecto. Runs and recordings on a fake iPhone (an
Appium XCUITest stand-in) in the tests. 132 web app tests now (Stage 14 added 6).

Stage 13: an **Analytics** page (menu): pass rate, runs, blocked runs and flaky tests for the last 7, 30 or 90
days; runs per day as stacked columns (passed, failed, blocked or could not run: colour, symbol and word together;
hover a day for its numbers, or **Show as a table**); the flaky tests with their last results; every test worst
first with its recent results, where it usually fails and its average time; why runs failed; the slowest tests.
Per project. **Send to Teams** on a run page and a Teams row (with a test message for admins) in Devices &
settings, next to Slack. Checked in the browser with made-up sample runs: every part shown, no console errors.
126 web app tests now (Stage 13 added 4: analytics with a flaky plan and an edit, per project, Teams sending and
errors, the test message for admins only).

Stage 12: the plan editor offers **Check accessibility** and **Check page speed** for websites (accessibility for
Android apps too) and **Load test** for APIs, each with a hint for its value; the run page shows each step's
details: the page speed numbers next to their limits, each accessibility problem with its impact, WCAG rule, where
it is and how to fix it, and the load test's numbers. In the browser, a demo-shop plan (speed, then accessibility)
ran: speed passed with all 7 numbers shown, accessibility failed with the Cart link problem listed and the
diagnosis "Accessibility problems on the screen", with no console errors. 122 web app tests now (Stage 12 added 3:
an accessibility run's problems reach the run page, wrong checks are explained, load tests may only read).

Stage 11, in the browser (mock provider, demo website): an exploration ran live and its plan was shown with Save
buttons; this found the screenshot staying hidden after the first moment of an exploration (fixed). On a failed run
(`id=add-l` instead of `id=add-1`), Explain and Suggest a fix showed MOCK-labelled answers; this found the fix showing
the step's description on both sides of the arrow, hiding the change (it now shows "Tap id=add-l → Tap id=add-1").
Approving saved the plan and its check run passed; Undo put `id=add-l` back. 119 web app tests now (Stage 11 added 7).

Stage 10, in the browser: a small OpenAPI description pasted into **Import** became a plan with its test data
row; a second row added in the table (a product that does not exist) and **Save & run** made two runs, one
passing and one failing with 404; the run page shows "Test data row 2 of 2: productId = 99". This found a wrong
"Possibly flaky" warning (different rows passing and failing is expected): flakiness is now judged per row. 112
web app tests now (Stage 10 added 8).

Stage 9, in the browser with the Android 11 emulator: Phones and emulators showed the emulator as ready ("Tests
run here"); a Maestro flow pasted into **Import a Maestro flow** became a 10-step plan (the screenshot command
listed as not converted) and then passed 10/10 on the emulator; the recorder recorded a swipe left and a long
press, and the long press really opened the product page. 104 web app tests now (Stage 9 added 6).

Stage 8, in the browser (Selenium on a local Selenium Grid, 3 at a time): **Run all** started 4 demo plans; both
API plans finished while the website ones were starting; results correct (2 passed, the 2 deliberate bugs found);
settings for engine, browser, Grid and "at the same time" saved; **Export as code** downloaded a Playwright file.
98 web app tests now (Stage 8 added 9: the limit and queue, device runs kept apart, Run all checks every plan
first, export and its permissions, settings checks).

Tested: 67 web app tests (fake device; one in a real browser). In the browser on the Android 11 emulator with My Demo App:
- Stage 2: a passing run (14/14), the deliberately wrong plan (fails at step 11), a checkout step blocked from the
  approval card, plan checks, settings, dashboard.
- Stage 3: a test recorded by clicking (4 steps) that then passed on its own; a real app crash found and diagnosed
  (tapping the green backpack crashes My Demo App 2.3.0: NullPointerException in ProductCatalogFragment), with crash
  log and bug report; an outdated element name healed with one click, then passed; visual comparison of a changed
  product screen against a baseline, and 0% difference between two identical runs.
- Stage 4 (websites, Chromium, the Buddy Shop demo website): the login and cart example passed 13/13; the broken
  mug example failed and was diagnosed from the website's JavaScript error, shown on the step and in the bug
  report; a website test recorded by clicking (tap, then a check on the cart badge) passed on its own; two identical
  runs showed 0% visual difference; an existing Android plan still passed 4/4 on the emulator.
- Selenium (setting switched to Selenium + Edge in Devices & settings): the login and cart example passed 13/13;
  the broken mug was diagnosed from its JavaScript error; the recorded website test passed and its screenshots
  matched the Playwright baseline (0.01% different); recording worked (a click became `tap text=Desk Lamp`).
- Stage 5 (APIs, the Buddy Shop demo API): an API test recorded in the browser (log in with the password from
  `{{env:TB_WEB_PASSWORD}}`, save the token, add two desk lamps with `Bearer {{token}}`, check status, count and
  total); a typed plain password was refused; after changing the expected total to 49 in the plan editor, the run
  found the deliberate quantity bug (“expected 49 but the API answers 24.5”, likely app bug); the request and answer
  shown on the run page with the token hidden; the two API examples passed 11/11 and found the bug.
  Not clicked in the browser: the name dialog of **Save** (the value was saved through the same button with the
  dialog answered automatically) and the DELETE approval card (covered by an automated test).
- Stage 6 (Jira and Slack, against a fake Jira and Slack on this computer): the settings page showed both as set up
  without showing any key; the Slack test message arrived; on the failed API run, **Create Jira issue** filed
  QA-101 (one duplicate search, the issue, 2 attachments) and the run page then linked to it; **Send to Slack**
  sent the summary. Neither the demo password nor the Jira token was in anything sent. The confirm dialogs were
  answered automatically in the browser check (their text was checked). Not tested: a real Jira or Slack.
- Stage 7 (accounts, roles, projects), on a copy of the existing database: the old 14 plans and 23 runs moved into
  the Default project; the first-account page refused a short password, then created the admin; on **People &
  projects** a project "Shop app" and a viewer in only that project were added (both in the activity log); logged in
  as the viewer, the menu showed only Shop app, no AI agent or Record page and no add/run buttons; a Default-project
  plan answered 404 and creating a plan 403. 22 automated tests cover the rest (login, lockout, sessions, cookie,
  page header, roles, project isolation, reset command, audit). Not tested: use from another computer (not
  possible yet by design), many people at the same time.
- Stage 6.6 (GitHub Copilot Chat, copy and paste, with AI switched off): a description gave the prompt; a
  deliberately wrong answer (action “click”) was refused and the prompt box changed to the fix prompt; a corrected
  answer (typed by hand standing in for Copilot: this checks the screens, not Copilot) passed the check, showed
  6 steps with guesses and questions, and **Save and run** passed 6/6 in Chromium on the demo shop.
- Stage 6.5 (AI agent page): with the mock provider, a description became a 2-step MOCK plan (clearly labelled),
  **Save and run** passed 2/2 in Chromium on the demo shop. With a stand-in for Ollama on this computer (it answers
  one fixed plan in Ollama's format: this checks the screens, not an AI), an API plan showed with its steps,
  guesses, questions and tokens, then **Save and run** passed 6/6; the password appeared only as
  `{{env:TB_WEB_PASSWORD}}`. Not tested: any real AI model.
Not tested on the real device: the “app too slow” and “error message on screen” diagnoses (tested on the fake
device only).
Not yet: real-world APIs, non-JSON answers, an AI that looks at the app or fixes tests by itself, hosting for a team (HTTPS, single sign-on), several devices at once, iOS, real phones, Firefox/Safari (Selenium covers Chrome and Edge),
real-world websites beyond the demo. One test or recording at a time, even when one is a website.
