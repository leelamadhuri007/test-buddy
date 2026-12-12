# Python lockfiles

Test Buddy's own CI and local development install **exact, hash-checked** versions of every third-party Python
package from the lockfiles in this folder. Installing uses only **pip**; uv is needed only to regenerate the locks.

The ranges in `engine/pyproject.toml` and `web/backend/pyproject.toml` stay the source of truth and stay loose
(Test Buddy is also installed by customers with `pip install testbuddy[...]`, and a library must not pin). The
lockfiles pin our own CI and development environments to what has been tested.

## Which lock is used

| Set | Installs | Used by | Python 3.11+ | Python 3.10 | Python 3.9 |
|---|---|---|---|---|---|
| `ci` | engine with every extra (`visual,web,selenium,claude,maestro`) + web backend with `test` | CI `tests`, `dependency-audit`, iPhone simulator | `ci-py311.lock` | `ci-py310.lock` | not supported (the web backend needs 3.10+) |
| `web` | web backend with `test` (engine `visual,web,selenium,maestro`; no Claude package) | `web\setup.ps1` | `web-py311.lock` | `web-py310.lock` | not supported (the web backend needs 3.10+) |
| `demo` | engine with `visual,web` only | CI `demo-plans` | `demo-py311.lock` | `demo-py310.lock` | `demo-py39.lock` |
| tools | uv and pip-audit, in their own environment | CI `dependency-audit` | `tools-py311.lock` | | |

**Tested in CI:** only the `*-py311.lock` versions (CI runs Python 3.12). They are exactly the versions that the
last green CI run before the lockfiles installed (PR #28, 2026-12-12), plus the pinned build backend (setuptools)
and Windows-only packages (cffi, pycparser).

**Legacy compatibility environments: pinned and hashed, NOT tested in CI, with known unresolved vulnerabilities:**
the `*-py310.lock` and `demo-py39.lock` combinations. Many tested versions need Python 3.11+ (for example pillow 13,
fastapi 0.168, starlette 1.10, uvicorn 0.56), so these locks hold the newest versions that support Python 3.10 or
3.9. `demo-py39.lock` limits greenlet to 3.2.4, the last release with a Windows wheel for Python 3.9.

> **Python 3.9 and 3.10 are not recommended for production or for a hosted (SaaS) Test Buddy.** Their locks contain
> known vulnerabilities that cannot be fixed on those Pythons, because every fixed release needs a newer Python
> (audit of 2026-12-12: 107 advisories, 10 critical, 60 high, 36 moderate, 1 low):
>
> | Package | Version | Lockfiles | Advisories | First fixed release | Fix needs |
> |---|---|---|---|---|---|
> | pillow | 12.3.0 | ci-py310, web-py310, demo-py310, demo-py39 (its Python 3.10+ entries) | 42 | 13.0.0 | Python 3.11+ |
> | pillow | 11.3.0 | demo-py39 | 59 | 12.1.1 to 13.0.0 | Python 3.10+ / 3.11+ |
> | setuptools | 82.0.1 | demo-py39 | 2 | 83.0.0 / 84.1.0 | Python 3.10+ |
> | pip | 26.0.1 | demo-py39 | 4 | 26.1 to 26.2 | Python 3.10+ |
>
> Use Python 3.11 or newer (CI uses 3.12). The supported Python versions in the `pyproject.toml` files are
> unchanged: these environments still install and are kept only for compatibility. `install.py` prints a warning
> when it uses one, and CI reports every one of these advisories on every run (see "What CI checks").

The py310 and py39 locks also contain entries for newer Pythons (uv writes them; the markers decide). Always use
`install.py`, which picks the right lock.

All locks are universal: one file serves Windows, Linux and macOS (Intel and Apple chips). Platform-only packages
carry markers (for example `cffi ... ; os_name == 'nt'`), and every pin lists the SHA-256 hash of every file PyPI
has for it.

## Install

```
python requirements/install.py ci      # or: web, demo
```

Run it with the Python of the environment to install into (for example `.venv\Scripts\python.exe`). It:

1. picks the lock for that Python (3.11 and newer: py311; 3.10: py310; 3.9: py39 where the set has one) and
   **refuses** a Python the set does not support, before installing anything;
2. installs only the locked packages: `pip install --require-hashes --only-binary :all: -r <lock>` (every
   file's hash must match, only wheels, so nothing is built and no unpinned build tool is fetched). pip itself is
   in the locks too (26.3.1; 26.0.1 on Python 3.9), so this step also replaces the new venv's bundled pip with
   the pinned, hash-checked one: no unpinned `pip install --upgrade pip` is needed;
3. installs Test Buddy's own packages from this repository: `pip install --no-deps --no-build-isolation -e ...`
   (no dependencies: they all came from the lock; the locked setuptools builds them);
4. runs `pip check`, which fails if a declared dependency is missing from the lock or has a wrong version.

`python requirements/install.py ci --dry-run` only prints which lock it would use. `--quiet` (used by
`web\setup.ps1`) shortens pip's install output; the lock line, any legacy warning, pip's warnings and errors and the
`pip check` result are still shown.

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

`lock.py` runs `python -m uv pip compile requirements/<set>.in --universal --python-version <3.11|3.10|3.9>
--generate-hashes --no-config --default-index https://pypi.org/simple` for each lock, with Test Buddy's own
packages left out. It keeps the versions already pinned unless a change requires otherwise (uv uses the existing
lock as its preferences), checks that the installed uv is the pinned version, never downloads or installs a Python
interpreter (`UV_PYTHON_DOWNLOADS=never`; builds use the Python running `lock.py`), ignores uv config files and
extra package indexes on the machine, and keeps uv's cache inside the running virtual environment
(`.venv\uv-cache`) unless `UV_CACHE_DIR` is set.

Rules:

1. Change dependencies in the `pyproject.toml` files (or a `*.in` file), then regenerate. Never edit a `.lock` by
   hand: CI fails on a lock that does not match what `lock.py` generates.
2. Upgrade on purpose, one package at a time (`--upgrade-package`), after reading why (for example a pip-audit
   finding). Review `git diff requirements/` before committing.
3. A new lock or set must be added to `LOCKS` in `lock.py` and `SETS` in `install.py`.

## What CI checks

- `tests`, `demo-plans` and the iPhone simulator install through `install.py`: a missing lock, a wrong hash, a
  package missing from the lock or an unsupported Python fails the job; nothing unlocked is installed.
- `dependency-audit` installs uv and pip-audit from `tools-py311.lock` and runs:
  1. `lock.py --check`: fails if a lock is missing, out of date with the `pyproject.toml` / `*.in` files, edited
     by hand, or has a wrong hash (every hash is fetched again, nothing is taken from the committed lock);
  2. **required audit**, `audit.py --requirements <pip freeze --all> --tier required`: fails the check on any
     known vulnerability in what the job installed (pip and setuptools included) or in any Python 3.11+ lock;
  3. **legacy audit**, `audit.py --tier legacy` (every lock for Python 3.10 or older): prints every advisory
     (ID, aliases, severity, package, version, fixed versions, lockfiles), adds a warning to the run and a table to
     the job summary, and marks its step failed when there are findings, without failing the required check
     (`continue-on-error`). Nothing is ignored or suppressed; there is no ignore list.

`audit.py` audits every version pinned in the chosen locks, whatever Python or operating system an entry is for
(pip-audit on a lockfile would skip entries for other Pythons and platforms). Severity comes from the OSV database:
the GitHub advisory rating with its CVSS vector where there is one. An audit that cannot run (no pip-audit, a
missing lock, a package pip-audit skipped or left out, a severity that could not be looked up in OSV) exits 2
and fails too. The tiers come from the Python of each lock in `lock.py`'s `LOCKS`, so every lock is in exactly one
of them, and `lock.py --check` fails on a `.lock` file that is not in `LOCKS`. Run it locally with the tools
environment:

```
.venv\Scripts\python.exe requirements/audit.py --tier required
.venv\Scripts\python.exe requirements/audit.py --tier legacy
```

(`.venv` needs pip-audit for this: install `tools-py311.lock` into it, as above.)

The required check names are unchanged: `tests`, `dependency-audit`, `demo-plans`.
