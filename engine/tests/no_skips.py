"""Run some tests and fail if any of them is skipped, or if there are not as many as expected. unittest itself calls a
run in which everything was skipped a success.

From a suite's folder (engine/ or web/backend/):
    python <path to>/no_skips.py <how many> <file pattern> <class or test name>...
"""
import sys
import unittest


def main(count: str, pattern: str, *names: str) -> int:
    loader = unittest.TestLoader()
    loader.testNamePatterns = [f"*{name}*" for name in names]
    result = unittest.TextTestRunner(verbosity=2).run(loader.discover("tests", pattern=pattern))
    problems = [f"skipped: {test}: {reason}" for test, reason in result.skipped]
    if result.testsRun != int(count):
        problems.append(f"{result.testsRun} tests ran, not {count}")
    for problem in problems:
        print(f"NO SKIPS: {problem}", file=sys.stderr)
    return 0 if result.wasSuccessful() and not problems else 1


if __name__ == "__main__":
    if len(sys.argv) < 4:
        sys.exit(__doc__)
    sys.exit(main(*sys.argv[1:]))
