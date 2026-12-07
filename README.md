# Test Buddy: AI helpers for Android test automation (Appium + Perfecto)

A practice kit for Android mobile test automation, plus two helpers that write the test code for you.

| Folder | What it is |
|---|---|
| [`perfecto-android-tests`](perfecto-android-tests) | Java 17 + Maven + Appium + TestNG tests (Page Object Model) for the Sauce Labs **My Demo App**. Runs on a free local Android emulator, or on the Perfecto device cloud. |
| [`perfecto-test-agent`](perfecto-test-agent) | Helpers that turn a plain-English test idea into Java test code for that project. |

## The two helpers

- **Test Buddy** (`test_buddy.py`): free. You copy the request into the free claude.ai chat and copy the
  answer back. It checks that the code compiles before it saves anything. See
  [TEST-BUDDY.md](perfecto-test-agent/TEST-BUDDY.md).
- **Agent** (`agent.py`): fully automatic, through the Claude API (needs a Claude Console account with
  credits). See [perfecto-test-agent/README.md](perfecto-test-agent/README.md).

- **GitHub Copilot** (no Claude needed): `perfecto-android-tests/.github/copilot-instructions.md` gives
  Copilot the same rules, and `.github/prompts/new-test.prompt.md` adds a `/new-test` command in VS Code.
  Use Copilot Chat in Agent mode.

The helpers only change test code (`src/test/java/` and `testng.xml`) and back up every file before changing it.

## Quick start

1. Install Java 17, Maven, Python 3.12+, Android Studio (for the emulator) and Appium 2+ with the
   `uiautomator2` driver.
2. Download the demo app `mda-2.3.0-27.apk` from
   https://github.com/saucelabs/my-demo-app-android/releases and set its path in
   `perfecto-android-tests/src/test/resources/config.properties` (`localApp=`).
3. Start an Android emulator and `appium`, then in `perfecto-android-tests` run `mvn test`.
4. Write a new test with Test Buddy:
   ```powershell
   cd perfecto-test-agent
   py -3.12 -m venv .venv
   .\.venv\Scripts\python.exe test_buddy.py "add 2 products to the cart and check the cart badge shows 2"
   ```

Details are in each folder's README.

## Notes

- Never put a Perfecto security token, Claude API key or password in these files. The project reads the
  Perfecto token from the `PERFECTO_TOKEN` environment variable.
- `CartTest.highestAndTwoLowestPricedProductsShowThreeInCartBadge` is disabled on purpose: in My Demo App
  2.3.0, tapping "Sauce Labs Bike Light" opens a blank browser instead of the product page.
- A personal learning project. Not affiliated with Perforce (Perfecto), Sauce Labs or Anthropic.

## License

MIT, see [LICENSE](LICENSE).
