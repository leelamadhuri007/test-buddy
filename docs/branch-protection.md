# Protecting `main` on GitHub

Branch protection is a GitHub setting, not code: nothing in this repository turns it on. A repository admin sets it
once, by hand in the GitHub page or with the GitHub CLI below.

## What to require

The checks come from the workflows in `.github/workflows/`. Their exact names, as GitHub reports them:

| Check | Workflow | Runs on | Require it? |
|---|---|---|---|
| `tests` | Test Buddy (`test-buddy.yml`) | every pull request | **yes**: engine and web tests, plus the offline security tests |
| `dependency-audit` | Test Buddy (`test-buddy.yml`) | every pull request | **yes**: `pip-audit`, `npm audit` and the Java audit |
| `demo-plans` | Test Buddy (`test-buddy.yml`) | every pull request | **yes**: the demo plans run end to end |
| `tests-python-311` | Test Buddy (`test-buddy.yml`) | every pull request | **optional**: the same steps as `tests`, on Python 3.11 |
| `demo-plans-python-311` | Test Buddy (`test-buddy.yml`) | every pull request | **optional**: the same steps as `demo-plans`, on Python 3.11 |
| `iphone-simulator` | iPhone simulator (`ios.yml`) | only pull requests that change the engine, the iPhone example plans or `ios.yml` | **no** |
| `windows-python-312` | Windows (`windows.yml`) | only pull requests that change `web/`, `engine/`, `requirements/` or `windows.yml` | **no**: the real `web\setup.ps1` on a clean Windows machine, then the security and web tests |
| `windows-python-311` | Windows (`windows.yml`) | the same | **no**: the same on Python 3.11, without the second setup |
| `windows-browsers` | Windows (`windows.yml`) | the same | **no**: website tests in Edge and Firefox |
| `windows-engine` | Windows (`windows.yml`) | the same | **no**: all engine tests, except `test_selenium_export_passes` and the nine that need a Selenium Grid or a phone |
| `setup-linux` | macOS and Linux setup (`unix-setup.yml`) | only pull requests that change `web/`, `engine/`, `requirements/`, `.gitattributes` or `unix-setup.yml` | **no**: the real `web/setup.sh`, twice, on Ubuntu 24.04 with Python 3.12, then the first test in the built page |
| `setup-linux-python-311` | macOS and Linux setup (`unix-setup.yml`) | the same | **no**: the same on Ubuntu 22.04 with Python 3.11, without the second setup |
| `setup-mac-apple` | macOS and Linux setup (`unix-setup.yml`) | the same | **no**: the same as `setup-linux`, on an Apple-chip Mac (`macos-26`) |
| `setup-mac-intel` | macOS and Linux setup (`unix-setup.yml`) | the same | **no**: on an Intel Mac (`macos-26-intel`) with Python 3.11, without the second setup |

The Python 3.11 checks: `tests`, `dependency-audit` and `demo-plans` run on Python 3.12 (recommended). Python 3.11 is the
oldest supported version and has its own two checks. While they are not required, GitHub allows a merge even if one of
them fails, so look at them before merging. They run on every pull request, so they can be required safely: add their
names to the required status checks, in the settings page or in the command below.

Why `iphone-simulator` is not required:
- It only runs when certain files change. A required check that does not run leaves every other pull request
  waiting for it forever ("Expected — Waiting for status to be reported").
- It depends on GitHub having a free Mac that is fast enough. From 11 to 14 December 2026, 11 of 42 runs did not pass,
  and none of them pointed to a fault in the tested app.

When `iphone-simulator` fails, look at which step failed before re-running anything:

| Step | What it means |
|---|---|
| No step ran, or "Install" / "Download" | GitHub had no free Mac, or a download failed |
| "Build WebDriverAgent", "Start the iPhone simulator" or "Start Appium" | The Mac was too slow, or Apple's or Appium's tools failed |
| "Check that the iPhone is ready" | Appium could not install or open the demo app on the simulator. It tried up to three times and shows each error; no plan was run |
| "Run the iPhone plans" | Most likely a real problem: the iPhone and the demo app worked just before. Each plan runs once and is never repeated. If the error says "Timed out attempting to launch app", the Mac was too slow to open the app within the 30 seconds Apple allows: look at `appium.log` in the run's `iphone-simulator-results` |
| "Check the setup" | Only a report; it does not fail the check |

Trying the Apple-chip Mac (`macos-26`, an experiment): pull requests and pushes to `main` always use the Intel Mac
(`macos-26-intel`). Only a run started by hand can choose the other one, and it is then named
`iphone-simulator (macos-26)`:

```
gh workflow run ios.yml --ref <branch> -f runner=macos-26
```

A run counts as passed when a Mac was assigned, the simulator, WebDriverAgent and Appium started, and both iPhone plans
passed. Consider making it the default only after 10 runs over at least 5 days, half of them between 10:00 and 18:00 UTC,
when the Intel Macs ran out: at least 9 must get a Mac and at least 9 must pass, without counting re-runs.

Why the Windows checks are not required:
- They are new, and they also only run when certain files change (see above).
- They download from PyPI, npm, Playwright and (`windows-engine`) Maven Central, so one of those being away can fail them.
  Look at which step failed before re-running anything. After about ten clean runs, decide whether to require
  `windows-python-312`; first remove `paths` from `windows.yml`, so that it runs on every pull request.

Why the macOS and Linux setup checks are not required: for the same reasons, and the two Mac checks also depend on GitHub
having a free Mac. They show that setup works on GitHub's machines, which have many tools installed already; they do not
replace trying it on someone's own Mac or Linux computer.

Recommended rules for `main`:

| Setting | Value | Why |
|---|---|---|
| Require a pull request before merging | on | no direct pushes to `main` |
| Required approvals | 0 (raise to 1 when a second maintainer joins) | one maintainer cannot approve their own pull request |
| Dismiss stale approvals when new commits are pushed | on | matters once approvals are required |
| Require status checks to pass | `tests`, `dependency-audit`, `demo-plans`, source **GitHub Actions** | choosing the source stops another app from reporting a check with the same name |
| Require branches to be up to date before merging | on | the checks then ran on what will actually be in `main` |
| Require conversation resolution | on | review comments are not lost |
| Allow force pushes | off | history on `main` cannot be rewritten |
| Allow deletions | off | `main` cannot be deleted |
| Do not allow bypassing the above (include administrators) | on | the rules also apply to the admin account |

Trade-offs to know:
- **Up to date:** each pull request must be updated after another one merges, and its checks run again.
- **`dependency-audit`:** a newly published vulnerability in a dependency blocks every merge until the dependency is
  updated, even in a pull request that did not touch it. That is intended; fix it in its own pull request.
- **Flaky tests:** a rare failure in `tests` (e.g. the Selenium export test) blocks the merge until the job is
  re-run. Re-run it; do not remove it from the required checks.

## Manual setup (GitHub page)

1. Open the repository on GitHub > **Settings** > **Branches** > **Add branch protection rule** (or **Add classic
   branch protection rule** if GitHub offers rulesets first).
2. **Branch name pattern:** `main`.
3. Tick **Require a pull request before merging**; set **Required approvals** to 0; tick **Dismiss stale pull
   request approvals when new commits are pushed**.
4. Tick **Require status checks to pass before merging** and **Require branches to be up to date before merging**.
   In the search box add `tests`, `dependency-audit` and `demo-plans`, choosing **GitHub Actions** as the source for
   each. (A check only appears in the search after it has run once in the last 7 days.)
5. Tick **Require conversation resolution before merging**.
6. Tick **Do not allow bypassing the above settings**.
7. Leave **Allow force pushes** and **Allow deletions** unticked.
8. **Create** (or **Save changes**).

## Setup with the GitHub CLI

Run by a repository admin, signed in with `gh auth login`. Check first who you are and that the branch has no
protection yet:

```powershell
gh auth status
gh api repos/leelamadhuri007/test-buddy/branches/main/protection
```

(`Branch not protected (HTTP 404)` means none yet.) Then:

```powershell
@'
{
  "required_status_checks": {
    "strict": true,
    "checks": [
      { "context": "tests", "app_id": 15368 },
      { "context": "dependency-audit", "app_id": 15368 },
      { "context": "demo-plans", "app_id": 15368 }
    ]
  },
  "enforce_admins": true,
  "required_pull_request_reviews": {
    "required_approving_review_count": 0,
    "dismiss_stale_reviews": true
  },
  "restrictions": null,
  "required_conversation_resolution": true,
  "allow_force_pushes": false,
  "allow_deletions": false
}
'@ | gh api -X PUT repos/leelamadhuri007/test-buddy/branches/main/protection --input -
```

`15368` is the GitHub Actions app. To check the result, run the `gh api .../protection` command again.

To undo (only if something goes wrong):

```powershell
gh api -X DELETE repos/leelamadhuri007/test-buddy/branches/main/protection
```
