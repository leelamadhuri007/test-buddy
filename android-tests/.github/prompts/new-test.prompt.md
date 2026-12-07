---
mode: agent
description: Write a new mobile test from a plain-English idea, then compile it
---
Write a new automated test for this idea:

${input:idea:Describe the test, e.g. log in with the test user and check the Accounts screen shows}

Follow `.github/copilot-instructions.md`. In particular:

1. Read `app-elements.md`, `BasePage` and the page and test classes this idea touches first.
2. Reuse existing page methods; add page methods or classes only when needed.
3. Use only documented element ids. For anything missing, use `id("TODO_findWithAppiumInspector")` with a
   `// TODO` comment instead of guessing.
4. Call `step("...")` before each logical step, and give every assertion a clear failure message.
5. Put test data in `TestData`. No real credentials, account numbers, tokens or personal data.
6. Don't change `base/`, `pom.xml` or `config.properties`.
7. Run `mvn -q test-compile` and fix errors until it builds.

Finish with: the files you changed, the new test method name, the command to run it
(`mvn test -Dtest=ClassName#methodName`), and any TODOs I must fill in.
