# QA tools

Helper scripts for the QA workflow around a Cucumber/Appium project: counting results, checking steps and
locators, healing broken locators, comparing screens, accessibility checks, exports, dashboard and a nightly run.

Plain Python 3.8+, standard library only: nothing to install. Run them from the root of the test project
(the folder that holds `qa-work/`). Every script explains its options with `--help`.

| Script | What it does |
|---|---|
| `step_check.py <module> --tags "<expr>"` | Every step of the selected Cucumber scenarios matches exactly one step definition (reports UNDEFINED, AMBIGUOUS, BAD REGEX). |
| `locator_check.py <module> --recordings <folder> --tags "<expr>"` | Follows each step to its page method and checks its locator was recorded on the device by live mode. |
| `results.py --attempt <cucumber.json> ...` | Counts a run from Cucumber JSON reports: PASSED / FLAKY / FAILED (first attempt + reruns), Perfecto links with the token cut out, `run-results.md`, flaky log, run history. |
| `heal_locator.py <locator> --screens <folder>` | A locator that no longer finds its element: ranked suggestions for the element it meant. Suggestions only. |
| `visual_diff.py <baseline> <current>` | Compares two sets of saved screens (elements + screenshots), writes a report and a side-by-side HTML page. |
| `a11y_check.py <screens>` | Unlabelled tappable elements, tap targets smaller than 48 dp / 44 pt, duplicate labels. Quick check, not a full audit. |
| `excel_data.py list/show/find/value` | Reads Excel test data; password / PIN / OTP / card columns are masked. |
| `import_tests.py <export> --preview` | Manual test cases exported from Xray, Zephyr, TestRail or Excel into `qa-work/<group>/test-cases.md/.csv`. |
| `jira_export.py tests/bugs` | Xray test-case CSV and Jira bug CSV for import. Nothing is sent: you import the file. |
| `dashboard.py qa-work` | `qa-work/dashboard.html`: stories, runs, pass-rate trend, most failing and slowest scenarios, failures by cause, devices, bugs, flaky tests. |
| `nightly.py --tags "<expr>" --name <name>` | Unattended regression: Maven run, one rerun per failure, comparison with the previous night, dashboard refresh. You schedule it yourself. |

Helpers used by the scripts: `screens.py` (reads saved LiveDevice screens, Android and iOS), `png_io.py`
(reads screenshots without extra libraries), `trends.py` (dashboard sections).

## Status

Tested on a demo Cucumber project only, not yet on a real team project or real device screenshots. If a script
does not understand a project's code style, it says so: do that step by hand and report the case.
