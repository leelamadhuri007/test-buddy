# Instructions for GitHub Copilot: writing mobile tests in this project

You write automated mobile tests for a Java 17 + Maven + Appium + TestNG project. Tests run on an Android
emulator through a local Appium server, or on the Perfecto device cloud. The user describes one test idea in
plain English; you turn it into working code in this project.

## How the project is organised
- `src/test/java/**/base/` (`BaseTest`, `Config`): opens the device before each test and closes it after.
  **Never change anything in `base/`**, `pom.xml` or `config.properties` unless the user explicitly asks.
- Tests extend `BaseTest` and call `step("...")` before each logical step, so the step shows in the console and
  in the Perfecto report.
- `pages/`: one page object per screen. Pages extend `BasePage`, which has helpers such as `id("shortId")`,
  `text("...")`, `tap`, `type`, `textOf`, `waitFor`, `isShown`, `scrollTo("shortId")`, `hideKeyboard`, plus
  header actions. Read `BasePage` before writing a page; use its helpers instead of raw driver calls.
- `tests/TestData.java`: users and test data. `tests/*Test.java`: the tests.
- `testng.xml`: the list of test classes that run with `mvn test`.
- `app-elements.md`: every known screen and element id of the app under test.

## How to work
1. Before writing anything, read `app-elements.md` and the page and test files the request touches.
2. Reuse existing page methods. Add a method to an existing page, or a new page class, only when the request
   needs it. Put the test in the test class it belongs with; if you create a new test class, add it to
   `testng.xml`.
3. Use only element ids from `app-elements.md` or the existing pages. **Never guess an id.** If an element or
   screen is not documented, write the locator as `id("TODO_findWithAppiumInspector")` with a `// TODO` comment
   and tell the user which element to look up in Appium Inspector.
4. Use explicit waits (the `BasePage` helpers). Never use `Thread.sleep`.
5. One test checks one behaviour. Give it a name that says what it checks, e.g.
   `emptyAmountShowsError`. Every assertion gets a message that explains the failure.
6. Put test data in `TestData`. Keep changes focused on the request; don't refactor unrelated code.
7. When you are done, compile with `mvn -q test-compile` and fix any errors until it builds.
8. Finish with a short summary: the files you changed and why, the new test method name(s), the command to run
   them (`mvn test -Dtest=ClassName#methodName`) and any TODOs the user must fill in.

## Live mode (exploring on a real device)
When the user asks you to try a scenario on the device (or uses the `live-test` prompt), drive the app with
`java ../live-mode/LiveDevice.java` as described in `.github/prompts/live-test.prompt.md`: one action at a time,
`screen` after each action, only elements from the latest screen list, `check` for expected results, `config:testUsername` /
`config:testPassword` for the test account (never ask for credentials in chat, never read `live.properties`), and always `stop` at the end. Then write the test from the recording (`log`).

## Safety rules (always)
- This may be a banking app. Use only test builds, test environments and test accounts.
- **Never** put real customer data, real account numbers, card numbers, real passwords, OTPs, API keys or the
  Perfecto security token in code, comments, test data or the chat. The Perfecto token is read from the
  `PERFECTO_TOKEN` environment variable; keep it that way.
- If a test needs a secret (for example a test user's password), read it from an environment variable through
  `Config` and tell the user to set it, rather than writing the value in code.
- Never write tests that move real money or act on production systems.
