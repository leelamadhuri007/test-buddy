# Perfecto test agent

Type a test action in plain English. The agent reads your Perfecto test project
(`..\android-tests`), writes the Java Appium/TestNG code for it (test method, page-object methods,
test data, `testng.xml` entry), compiles it with Maven, fixes any compile errors, then shows you the code.

It uses Claude Opus 5.5 through the Claude API. The agent loop runs on your PC because it reads and writes
your local project and runs Maven.

**No API credits?** Use Test Buddy (`test_buddy.py`) instead: it does the same job with the free claude.ai chat and copy-paste.
See [TEST-BUDDY.md](TEST-BUDDY.md).

## One-time setup

Create the Python environment once, in this folder (needs Python 3.11 or newer; 3.12 is recommended):
```powershell
py -3.12 -m venv .venv
.\.venv\Scripts\python.exe ..\requirements\install.py agent
```
This installs exact, hash-checked versions from `requirements/agent-py311.lock` (see
[requirements/README.md](../requirements/README.md)). If you copied only this folder, without the rest of the
repository, install the newest versions instead: `.\.venv\Scripts\python.exe -m pip install -r requirements.txt`.

### Claude API access
The Claude API is billed separately from a Claude app subscription, through a Claude Console account
(https://platform.claude.com).

- **Option 1, sign in (no key to manage):** install Anthropic's `ant` CLI (Windows zips:
  https://github.com/anthropics/anthropic-cli/releases), then run `ant auth login` in your own terminal and
  approve in the browser. The agent picks the sign-in up automatically.
- **Option 2, API key:** create one at https://platform.claude.com/settings/keys, then in your terminal:
  ```powershell
  $env:ANTHROPIC_API_KEY = "paste-key-here"
  ```
  Never put the key in a file in this folder or paste it into a chat.

## Use it

From this folder:
```powershell
.\.venv\Scripts\python.exe agent.py "add two different products to the cart and check the cart shows 2 items"
```

See the code without changing your project (it still compiles it, on a temporary copy):
```powershell
.\.venv\Scripts\python.exe agent.py --dry-run "sort products by price low to high and check the first price is the lowest"
```

Interactive mode, one action per line, empty line to quit:
```powershell
.\.venv\Scripts\python.exe agent.py
```

Then run the new test on Perfecto from the test project, using the command the agent prints, e.g.
`mvn test -Dtest=CartTest#twoProductsShowTwoItems`.

## What it can and can't change
- It writes only `.java` files under `src/test/java/` and `testng.xml`.
  `pom.xml`, `config.properties` and the `base/` package (the Perfecto connection) are read-only to it.
- Before it overwrites a file, the original is saved in `android-tests\.agent-backups\<date-time>\`.
- It only compiles. It never runs tests on Perfecto or uses your Perfecto token.
- It uses element IDs from `android-tests\app-elements.md` and the existing page classes. For an
  element that isn't listed there, it writes a `TODO_findWithAppiumInspector` placeholder and tells you, instead
  of guessing. When you test a different app, replace `app-elements.md` with that app's screens and IDs.

## Cost
Each action is several Claude API calls (it reads files, writes code, compiles and fixes), billed to your
Console account at Claude Opus 5.5 rates. A typical action is a few hundred thousand tokens or less; check
usage in the Console after your first few runs.

If Claude Opus 5.5 declines a request, the API automatically retries it on a suitable fallback model
(the `fallbacks: "default"` setting in `agent.py`); remove those two lines to turn that off.
