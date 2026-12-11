# Test Buddy live mode

Give the AI a scenario in plain English. It drives the app on a real device (local emulator or Perfecto) one
action at a time, looks at each screen, checks the expected results, and records every action with the locator
that worked. At the end it writes the test code from that recording, so there are no guessed locators.

```
You: "locked-out user sees an error on the login screen"
  -> AI: start -> screen -> tap 5 -> screen -> type 8 alice@example.com -> type 10 config:testPassword ...
         -> tap 11 -> screen -> check 11 "Sorry this user has been locked out." -> stop
  -> AI: reads the recording and writes the test in your project's style, then compiles it
```

If the app does not behave as the scenario says, the failed check stays in the recording and the AI reports it as
a finding. (On the practice app, live mode found that a wrong password logs the user in.)

## What it is
`LiveDevice.java` is one Java file with no libraries. It talks to Appium (local) or Perfecto over the standard
WebDriver protocol. Run it straight from source with Java 17 or newer; no Maven needed:

```powershell
java live-mode/LiveDevice.java help
```

| Command | What it does |
|---|---|
| `start` | Opens the app on the device (settings from `live.properties`) |
| `screen` | Lists the elements on screen, numbered, with a working locator for each; saves a screenshot |
| `tap <n or locator>` | Taps element `n` from the last list, or a locator such as `id=loginBtn` |
| `type [--hide] <n or locator> <text>` | Types text. `--hide`: the text is not shown or recorded |
| `type <n or locator> config:testUsername` / `config:testPassword` | Types the test account from `live.properties`. Keys that look secret (password, pin, otp, secret, token) are typed hidden and not recorded. The credentials never appear in a command or the chat |
| `type <n or locator> env:TEST_PASSWORD` | The same, from an environment variable (always hidden) |
| `check <n or locator> [expected text]` | Checks the element is shown, and its text if given. Recorded as ok or FAIL |
| `scroll <text>` | Scrolls until that text is visible |
| `back`, `hide-keyboard` | Android Back, hide the keyboard |
| `note <text>` | Adds a note (the scenario, a finding) to the recording |
| `log` | Shows the recording |
| `stop` | Closes the session and frees the device, then writes the code (below). Always run it at the end |
| `code [--no-open]` | Writes the code from the recording again (for example after editing nothing but wanting it re-opened) |

Locators: `id=...`, `text=...`, `textcontains=...`, `desc=...` (content-desc), `xpath=...`. Add `|2` for the
second match (`id=titleTV|2`).

Everything is saved in `live-mode/live-session/`: `actions.md` (the recording), `screens/NN.png` and `NN.xml`
for each `screen`. The previous session is kept as `actions-previous.md` and `screens-previous/`. This folder
and `live.properties` are not committed.

## Getting the code (opens in Notepad)
When the session stops, live mode writes the code into `live-mode/live-session/` and opens **`PASTE-ME.txt`** in
Notepad (on a Mac or Linux: your default text editor).

### Cucumber: a complete package you can paste and run
`PASTE-ME.txt` holds every file below, each under a `===== FILE: <path> =====` header that says where it goes.
The same files are also in `live-session/cucumber/`, ready to copy into your project's `src/` folder.

| File | What it is |
|---|---|
| `src/test/resources/features/mobile/<scenario>.feature` | The steps as a **Scenario Outline**: every value is a `<placeholder>`, the values are in **Examples** with a `tcId` column. Add rows to run the same steps with other data. |
| `src/test/java/mobile/Locators.java` | Every element the feature uses, by a readable name ("Login", "price label"), with the locator that worked on the device. Add more here. |
| `src/test/java/mobile/MobileActions.java` | Common actions and checks for any screen: tap, type, textOf, amountOf, countOf, verifyText, verifyAmount, verifyShown, verifyNotShown, scrollToText, pressBack, hideKeyboardIfShown, isShown. They wait and retry while a screen changes. |
| `src/test/java/mobile/MobileSteps.java` | Generic steps that work for any element in `Locators`: `I tap "<element>"`, `I enter "<value>" in "<element>"`, `I enter the test password in "<element>"`, `I see "<text>" in "<element>"`, `I see "<element>" is shown` / `is not shown`, `I see the amount <n> in "<element>"`, `I scroll to "<text>"`, `I press Back`, `I hide the keyboard`. |
| `src/test/java/mobile/Hooks.java` | Opens the app before each `@mobile` scenario (local emulator or Perfecto), takes a screenshot on failure, closes it after. |
| `src/test/java/mobile/MobileTestRunner.java` | The TestNG runner for the `@mobile` features; writes `target/cucumber-report.html`. |
| `pom-dependencies.xml` | The dependencies to add to your `pom.xml` (skip the ones you already have; keep your own Cucumber version). |
| `HOW-TO-RUN.md` | These steps. |

The package name and tag can be changed in `live.properties` with `codePackage=` and `cucumberTag=`.

Run it (local emulator, Appium running):

```powershell
$env:TEST_PASSWORD = "<the test account's password>"
mvn test "-Dtest=MobileTestRunner" "-Dapp=C:/path/to/app.apk"
```

On Perfecto: set `PERFECTO_TOKEN` in your own terminal and add `-Dtarget=perfecto -DcloudName=<cloud> -Dapp=<repository app>`
Without `-DdeviceName`, `-Dmodel` or `-DplatformVersion` it takes any available Android device.
The password and the token are read from environment variables and never written in any file.

If your project already has a step with the same wording, Cucumber reports a duplicate: keep yours and delete
that one from `MobileSteps.java`. Tested: the generated package ran all 21 steps of the login + most expensive
product scenario on the emulator (Cucumber 8.1.0, TestNG).

### Plain Java (TestNG)
`live-session/java/<Area>Test.java` (for example `CartTest.java`, named after what the scenario is about) is an
Appium + TestNG test written the way a person would write it:
- data constants named after what they hold (`USERNAME`, `PRODUCTS`, `TOTAL_PRICE`); a value typed with `--hide`
  is read from the `TEST_PASSWORD` environment variable, never written in the file;
- locator constants named after the element (`LOGIN_BUTTON = id("loginBtn")`, `PRICE_LABEL = id("priceTV")`),
  exactly as they worked on the device;
- a test method named after the scenario that only calls small helpers: `tap(LOGIN_BUTTON)`,
  `type(NAME_FIELD, USERNAME)`, `verifyText(CART_LABEL, CART_COUNT)`, grouped with blank lines;
- the helpers at the bottom (`tap`, `type`, `textOf`, `amountOf`, `countOf`, `isShown`, `verifyText`,
  `verifyAmount`, `verifyShown`, `verifyNotShown`, `scrollToText`, `pressBack`, `hideKeyboardIfShown`);
- your notes become ordinary `//` comments; a check that failed is marked `// fails at the moment: ...`.

It compiles as it is; extend your base test (it uses a `driver` field) or move the helpers into your base page.

To get it in your project's style, give the file to Copilot: *"Rewrite this test in this project's style,
reusing existing page methods / Gherkin steps."* Set `openCodeInNotepad=false` in `live.properties` to skip Notepad.

## Set up (local emulator)
1. Start your emulator and Appium (`appium`), as for the normal tests.
2. Copy `live.properties.example` to `live.properties` in the same folder. Set `appPackage` and `localApp`
   (path to the .apk; leave empty if the app is already installed).
3. Try it from the repository root:
   ```powershell
   java live-mode/LiveDevice.java start
   java live-mode/LiveDevice.java screen
   java live-mode/LiveDevice.java stop
   ```

## Set up (Perfecto)
1. Set the `PERFECTO_TOKEN` environment variable for your user account (Windows: "Edit environment variables
   for your account"), then reopen the terminal or IDE. The token is never stored in a file and never printed.
2. In `live.properties`: `target=perfecto`, `cloudName`, `appPackage`, and `app` (the app in the Perfecto
   repository) unless it is already installed. Leave `model`, `deviceName` and `platformVersion` empty to get any available Android device, or set one to pick a device.
   `useVirtualDevice=true` asks for a Perfecto virtual device instead of a real phone, if your plan has them.
3. Run `start` and watch the device live in the Perfecto portal. Each live session also appears in
   Perfecto Reports with a video.

A Perfecto session holds a device and uses your plan's device time until `stop` (or until it is idle for
`idleTimeoutSeconds`, 15 minutes by default).

**If `start` fails:**
- *"activity ... never started"*: the app opened a different screen than Appium waited for (usually a splash
  screen). Live mode accepts any screen by default; if you set `appWaitActivity`, empty it again.
- *app not installed / package not found*: set `app` to the app in the Perfecto repository
  (Manage > Repository, for example `PRIVATE:myapp.apk`), or pick a device that has the app installed.
- *no device available*: leave `model`, `deviceName` and `platformVersion` empty (any free Android device), or choose another model. If only iOS devices are free, wait or reserve an Android device: live mode is Android-only.
Always run `stop` after a failed `start`, so no device is held.

## Use it with GitHub Copilot (IntelliJ or VS Code)
The practice project has a prompt for it: `android-tests/.github/prompts/live-test.prompt.md`.
In Copilot Chat, **Agent** mode, run the prompt (type `/live-test`) and describe the scenario. Copilot shows its
plan and waits for your OK, then runs the commands in the terminal (approve each one), and finally writes the
test and compiles it.

Without the prompt file, you can paste this into Agent mode:

> Use `java ../live-mode/LiveDevice.java` to explore this scenario on the device: *[scenario]*.
> Show me your plan first. One action at a time, `screen` after each action, only elements from the latest
> screen list, `check` for each expected result, `config:testUsername` / `config:testPassword` for the test account, and always `stop` at the end.
> Then read `log` and write the test in this project's style from the recording, and compile.

### In your team's own Cucumber wording
`code` also saves the recording as a Test Buddy plan, `live-session/plan.json` (the password stays out: it becomes
`env:TEST_PASSWORD`). Test Buddy's Cucumber export writes that plan in any step style: a built-in one, or a style
file with your team's sentences, title, tags and package (see "Cucumber, in your team's wording" in
`engine/README.md`). Keep a team's style file on the computer you use for that project, not in this repository.

```powershell
python -m testbuddy export live-session/plan.json --to cucumber-java --style actor --actor customer
```

```powershell
python -m testbuddy export live-session/plan.json --to cucumber-java --style C:\path\to\my-team-style.json
```

## Use it in another project (for example a Cucumber project at work)
1. Get approval first. Letting an AI drive a company app on the company's Perfecto account is a bigger step than
   letting it write code.
2. Copy the `live-mode` folder next to the project, **outside** the project's git folder, so nothing is committed.
3. Copy `live-test.prompt.md` into your personal Copilot prompts (or paste the text above into Agent mode), and
   change "page methods" to "existing Gherkin steps and step definitions" so the recording becomes a scenario that
   reuses your team's steps.
4. Use test builds, test environments and test accounts only.

## Safety
- The AI must stop and ask before anything that pays, transfers, sends, deletes, changes settings or profile
  details, or confirms something that cannot be undone, even in a test environment.
- The test account goes in `live.properties` (`testUsername=`, `testPassword=`): that file stays on your
  computer and is not committed. Copilot types them with `config:testUsername` / `config:testPassword`, so they
  are never in a command or the chat, and the password is typed hidden and not recorded. Use test accounts only.
  (`env:TEST_PASSWORD` reads an environment variable instead; the generated tests read `TEST_PASSWORD`.) Note that `screen`
  saves screenshots and the page source, so don't explore screens that show real personal data.
- The Perfecto token comes only from `PERFECTO_TOKEN` and is replaced by `***` in any message.
