# Python lockfiles

Test Buddy's own CI and local development install **exact, hash-checked** versions of every third-party Python
package from the lockfiles in this folder. Installing uses only **pip**; uv is needed only to regenerate the locks.

The ranges in `engine/pyproject.toml`, `web/backend/pyproject.toml` and `test-agent/requirements.txt` stay the
source of truth and stay loose (Test Buddy is also installed by customers, from this repository, and a library must
not pin). The lockfiles pin our own CI and development environments to what has been tested.

> **Test Buddy is not on PyPI.** Never run `pip install` with only the name `testbuddy` or `testbuddy-web`: pip would
> look for it on PyPI, where anyone could publish a package with that name. Install it from this repository:
> `python requirements/install.py web` (or `ci`, `demo`), `pip install -e engine[visual,web]` in this folder, or in
> your own CI the `... @ git+https://github.com/...` line from [engine/ci](../engine/ci). Do not install `web/backend`
> on its own either: it needs `testbuddy`, so install the engine first (`install.py` does both).

## Which lock is used

| Set | Installs | Used by | Lock |
|---|---|---|---|
| `ci` | engine with every extra (`visual,web,selenium,claude,maestro`) + web backend with `test` | CI `tests`, `dependency-audit`, iPhone simulator | `ci-py311.lock` |
| `web` | web backend with `test` (engine `visual,web,selenium,maestro`; no Claude package) | `web\setup.ps1` | `web-py311.lock` |
| `demo` | engine with `visual,web` only | CI `demo-plans` | `demo-py311.lock` |
| `agent` | what `test-agent/agent.py` needs (the Claude package), without Test Buddy | you, for the [test agent](../test-agent/README.md) | `agent-py311.lock` |
| tools | uv and pip-audit, in their own environment | CI `dependency-audit` | `tools-py311.lock` |

**Python versions:** Test Buddy needs **Python 3.11 or newer**; **3.12 is recommended**, also for production. `py311` in
a lock's name is the lowest Python it is for. CI runs the tests and the demo plans on 3.12 and 3.11; newer Pythons are
allowed but not tested. Python 3.9 and 3.10 are not supported: Python itself no longer gets security fixes there, and
many fixed releases need 3.11+ (for example pillow 13). The minimum is stated in both `pyproject.toml` files, `LOCKS`
in `lock.py`, `SETS` in `install.py`, `engine/testbuddy/doctor.py` and `web/setup.ps1`: change them together
(`engine/tests/test_python_version.py` fails if they differ). Python 3.11 gets security fixes until October 2027:
raise the minimum before then.

All locks are universal: one file serves Windows, Linux and macOS (Intel and Apple chips). Platform-only packages
carry markers (for example `cffi ... ; os_name == 'nt'`), and every pin lists the SHA-256 hash of every file PyPI
has for it.

## Install

```
python requirements/install.py ci      # or: web, demo, agent
```

Run it with the Python of the environment to install into (for example `.venv\Scripts\python.exe`). It:

1. **refuses** a Python older than 3.11, before installing anything;
2. installs only the locked packages: `pip install --require-hashes --only-binary :all: -r <lock>` (every
   file's hash must match, only wheels, so nothing is built and no unpinned build tool is fetched). pip itself is
   in the locks too (26.3.1), so this step also replaces the new venv's bundled pip with
   the pinned, hash-checked one: no unpinned `pip install --upgrade pip` is needed;
3. installs Test Buddy's own packages from this repository: `pip install --no-deps --no-build-isolation -e ...`
   (no dependencies: they all came from the lock; the locked setuptools builds them). The `agent` set has none, so
   this step is skipped;
4. runs `pip check`, which fails if a declared dependency is missing from the lock or has a wrong version.

`python requirements/install.py ci --dry-run` only prints which lock it would use. `--quiet` (used by
`web\setup.ps1`) shortens pip's install output; the lock line, pip's warnings and errors and the `pip check` result are
still shown.

## Regenerate the locks (maintainers)

uv is pinned at **0.13.15** (`requirements/tools.in`; keep it in step with this line). Install it into the
project's `.venv`, never system-wide:

```
.venv\Scripts\python.exe -m pip install --require-hashes --only-binary :all: -r requirements/tools-py311.lock
```

(The first time, before `tools-py311.lock` exists: `.venv\Scripts\python.exe -m pip install uv==0.13.15`.)

Then, from the repository folder:

```
.venv\Scripts\python.exe requirements/lock.py                          # after changing a pyproject.toml or *.in file
.venv\Scripts\python.exe requirements/lock.py --upgrade-package NAME   # to upgrade one package on purpose
.venv\Scripts\python.exe requirements/lock.py --check                  # what CI runs
```

`lock.py` runs `python -m uv pip compile requirements/<set>.in --universal --python-version 3.11
--generate-hashes --no-config --default-index https://pypi.org/simple` for each lock, with Test Buddy's own
packages left out. It keeps the versions already pinned unless a change requires otherwise (uv uses the existing
lock as its preferences), checks that the installed uv is the pinned version, never downloads or installs a Python
interpreter (`UV_PYTHON_DOWNLOADS=never`; builds use the Python running `lock.py`), ignores uv config files and
extra package indexes on the machine, and keeps uv's cache inside the running virtual environment
(`.venv\uv-cache`) unless `UV_CACHE_DIR` is set.

Rules:

1. Change dependencies in the `pyproject.toml` files, `test-agent/requirements.txt` or a `*.in` file, then
   regenerate. Never edit a `.lock` by hand: CI fails on a lock that does not match what `lock.py` generates.
2. Upgrade on purpose, one package at a time (`--upgrade-package`), after reading why (for example a pip-audit
   finding). Review `git diff requirements/` before committing.
3. A new lock or set must be added to `LOCKS` in `lock.py` and `SETS` in `install.py`.

## What CI checks

- `tests`, `demo-plans` and the iPhone simulator install through `install.py`: a missing lock, a wrong hash, a
  package missing from the lock or an unsupported Python fails the job; nothing unlocked is installed.
- `dependency-audit` installs uv and pip-audit from `tools-py311.lock` and runs:
  1. `lock.py --check`: fails if a lock is missing, out of date with the `pyproject.toml` / `*.in` files, edited
     by hand, or has a wrong hash (every hash is fetched again, nothing is taken from the committed lock);
  2. `audit.py --requirements <pip freeze --all> --all-locks`: fails the check on any
     known vulnerability in what the job installed (pip and setuptools included) or in any lock. Every finding is
     printed (ID, aliases, severity, package, version, fixed versions, lockfiles) and added to the job summary.
     Nothing is ignored or suppressed; there is no ignore list.

`audit.py` audits every version pinned in the chosen locks, whatever Python or operating system an entry is for
(pip-audit on a lockfile would skip entries for other Pythons and platforms). Severity comes from the OSV database:
the GitHub advisory rating with its CVSS vector where there is one. An audit that cannot run (no pip-audit, a
missing lock, a package pip-audit skipped or left out, a severity that could not be looked up in OSV) exits 2
and fails too. `--all-locks` takes every lock in `lock.py`'s `LOCKS`, and `lock.py --check` fails on a `.lock` file
that is not in `LOCKS`, so no lock can escape the audit. Run it locally with the tools environment:

```
.venv\Scripts\python.exe requirements/audit.py --all-locks
```

(`.venv` needs pip-audit for this: install `tools-py311.lock` into it, as above.)

The required checks are `tests`, `dependency-audit` and `demo-plans`. `tests-python-311` and `demo-plans-python-311` run
the same steps on Python 3.11; they are separate checks, so the required names stay the same.
