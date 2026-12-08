---
mode: agent
description: Live mode - explore a scenario on a real device step by step, then write the test from what worked
---
Explore this scenario on the device, then write the test for it:

${input:scenario:Describe the scenario, e.g. locked-out user sees an error on the login screen}

You have a device helper. Run it in the terminal from the project root:
`java ../live-mode/LiveDevice.java <command>` (settings in `../live-mode/live.properties`).
Commands: `start`, `screen`, `tap <n|locator>`, `type [--hide] <n|locator> <text | config:KEY | env:VARIABLE>`,
`check <n|locator> [expected text]`, `scroll <text>`, `back`, `hide-keyboard`, `note <text>`, `log`, `stop`.

Work like this:

1. Tell me the steps you plan to do on the device and the `target` in live.properties (local or perfecto).
   Wait for my OK before `start`.
2. `start`, then `note` the scenario in one line.
3. Repeat: `screen` -> choose the element from that list (use its number) -> do ONE action -> `screen` again
   to see what happened. Only use elements from the latest screen list. Never guess a locator.
4. For every expected result use `check`. If the app does not behave as the scenario expects, keep the
   failed check, add a `note` with the finding, and tell me. Do not change the scenario to make it pass.
5. Use only test accounts. Never ask me for a username, password, PIN or OTP in this chat, and never open,
   print or read `live.properties` (it holds the test credentials). Type them from it instead:
   `type <n|locator> config:testUsername` and `type <n|locator> config:testPassword` (the password is typed
   hidden and is not recorded). If the helper says a key is not set, tell me to add it to `live.properties` and
   wait. If I name other keys (e.g. `config:adminUser`), use those. `env:VARIABLE` also works for environment
   variables.
6. Always run `stop` at the end, also after an error, so the device is released. `stop` also writes the
   recording as code to `../live-mode/live-session/RecordedTest.java` and as a complete Cucumber package
   (Scenario Outline feature, Elements, MobileActions, generic step definitions, Hooks, runner, pom
   dependencies) in `../live-mode/live-session/cucumber/`, all in one file `PASTE-ME.txt`, which it opens in
   Notepad for me.
   In a Cucumber project, always write a **Scenario Outline** (never a plain Scenario): values go in the Examples
   table with a `tcId` column, steps use `<placeholders>`, and existing step definitions are reused word for word.
7. Read that file and `log`, and write the test in this project, following `.github/copilot-instructions.md`:
   - reuse existing page methods / steps where the recorded actions match them;
   - for new elements use the exact locators from the recording (they were proven on the device);
   - hidden values become TestData constants with a test value, never a real one;
   - `step("...")` before each logical step, an assertion with a message for each `check`;
   - a failed check becomes a test that fails today: ask me whether to keep it enabled or mark it as a
     known bug with `@Test(enabled = false, description = "Known bug: ...")`.
8. Compile with `mvn -q test-compile` (if `mvn` is not available, tell me and I build in the IDE).
9. Finish with: the recording file, the files you changed, the findings (failed checks), and how to run the test.

Safety, always:
- Stop and ask me before any action that pays, transfers, sends, deletes, changes settings or profile
  details, or confirms something that cannot be undone, even in a test environment.
- Never type real customer data. Never print, log or write the Perfecto token.
- One session at a time. A Perfecto session uses device time: `stop` as soon as you are done.
