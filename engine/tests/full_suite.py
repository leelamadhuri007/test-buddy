"""Run the whole engine suite and fail if any test is missing, does not load, or is skipped without being named here.
unittest itself calls a run with skipped tests a success. CI uses it on Windows (.github/workflows/windows.yml).

From engine/:
    python tests/full_suite.py <how many tests there are at least>
"""
import os
import sys
import unittest

# Only these may be skipped: they need a Selenium Grid (Linux runs them, test-buddy.yml), or a phone with Appium.
MAY_SKIP = {f"test_web.SeleniumGridRunTests.{name}" for name in (
    "test_demo_cart_plan_passes", "test_grid_is_named_in_the_result", "test_javascript_error_is_diagnosed_as_app_bug",
    "test_missing_website_is_environment_problem", "test_open_press_back_and_password_never_read",
    "test_renamed_element_gets_heal_suggestion", "test_server_error_is_recorded")} | {
    f"test_stage9.OnDeviceTests.{name}" for name in ("test_exported_flows_run_in_maestro", "test_gesture_example_passes")}
# Not run: it sometimes fails because a click in Chrome did nothing, for a reason not yet proven. Linux still runs it.
LEFT_OUT = "test_stage8.ExportedCodeRunsTests.test_selenium_export_passes"


def tests_in(suite):
    for test in suite:
        if isinstance(test, unittest.TestSuite):
            yield from tests_in(test)
        else:
            yield test


def main(at_least: int) -> int:
    sys.path.insert(0, os.getcwd())                  # some test files import another one as tests.<file>
    loader = unittest.TestLoader()
    found = list(tests_in(loader.discover("tests")))
    names = {test.id() for test in found}
    problems = [f"not loaded: {error}" for error in loader.errors]
    problems += [f"no longer there: {name}" for name in sorted({LEFT_OUT, *MAY_SKIP} - names)]
    if len(found) < at_least:
        problems.append(f"{len(found)} tests found, not at least {at_least}")
    if not problems:
        run = [test for test in found if test.id() != LEFT_OUT]
        say(f"left out on purpose: {LEFT_OUT}")
        result = unittest.TextTestRunner(verbosity=2).run(unittest.TestSuite(run))
        failed = len(result.failures) + len(result.errors) + len(result.unexpectedSuccesses)
        skipped = len(result.skipped)
        say(f"{len(found)} found, {len(found) - len(run)} left out, {result.testsRun - failed - skipped} passed, "
            f"{failed} failed, {skipped} skipped")
        for test, reason in result.skipped:
            if test.id() in MAY_SKIP:
                say(f"skipped, as expected: {test.id()}: {reason}")
            else:
                problems.append(f"skipped: {test.id()}: {reason}")
        if result.testsRun != len(run):
            problems.append(f"{result.testsRun} tests ran, not {len(run)}")
        if not result.wasSuccessful():
            problems.append("tests failed, see above")
    for problem in problems:
        say(f"PROBLEM: {problem}")
    return 1 if problems else 0


def say(text: str) -> None:
    print(f"FULL SUITE: {text}", file=sys.stderr, flush=True)


if __name__ == "__main__":
    if len(sys.argv) != 2 or not sys.argv[1].isdigit():
        sys.exit(__doc__)
    sys.exit(main(int(sys.argv[1])))
