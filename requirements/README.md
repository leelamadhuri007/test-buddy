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
| `ci` | engine with every extra (`visual,web,selenium,claude,maestro`) + web backend with `test` and `postgres` | CI `tests`, `tests-postgres`, `dependency-audit`, iPhone simulator | `ci-py311.lock` |
| `web` | web backend with `test` (engine `visual,web,selenium,maestro`; no Claude package, no PostgreSQL) | `web\setup.ps1`, `web/setup.sh`, the Docker image | `web-py311.lock` |
| `demo` | engine with `visual,web` only | CI `demo-plans` | `demo-py311.lock` |
| `agent` | what `test-agent/agent.py` needs (the Claude package), without Test Buddy | you, for the [test agent](../test-agent/README.md) | `agent-py311.lock` |
| tools | uv and pip-audit, in their own environment | CI `dependency-audit` | `tools-py311.lock` |

**Python versions:** Test Buddy needs **Python 3.11 or newer**; **3.12 is recommended**, also for production. `py311` in
a lock's name is the lowest Python it is for. CI runs the tests and the demo plans on 3.12 and 3.11; newer Pythons are
allowed but not tested. Python 3.9 and 3.10 are not supported: Python itself no longer gets security fixes there, and
many fixed releases need 3.11+ (for example pillow 13). The minimum is stated in both `pyproject.toml` files, `LOCKS`
in `lock.py`, `SETS` in `install.py`, `engine/testbuddy/doctor.py`, `web/setup.ps1` and `web/setup.sh`: change them together
(`engine/tests/test_python_version.py` and `web/backend/tests/test_unix_setup.py` fail if they differ). Python 3.11 gets security fixes until October 2027:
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
`web\setup.ps1` and `web/setup.sh`) shortens pip's install output; the lock line, pip's warnings and errors and the `pip check` result are
still shown.

### PostgreSQL support (optional, Linux and macOS)

No set for users has it. After `install.py web`, add it with the versions and hashes of the `ci` lock:

```
.venv/bin/python -m pip install --require-hashes --only-binary :all: -c requirements/ci-py311.lock "psycopg[binary,pool]"
```

`-c` only fixes versions and hashes; the rest of that lock is not installed. `psycopg[binary,pool]` is what the `postgres`
extra in `web/backend/pyproject.toml` asks for: change them together. Everything else: [docs/postgresql.md](../docs/postgresql.md).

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

- `tests`, `tests-postgres`, `demo-plans` and the iPhone simulator install through `install.py`: a missing lock, a wrong hash, a
  package missing from the lock or an unsupported Python fails the job; nothing unlocked is installed.
- `dependency-audit` installs uv and pip-audit from `tools-py311.lock` and runs:
  1. `lock.py --check`: fails if a lock is missing, out of date with the `pyproject.toml` / `*.in` files, edited
     by hand, or has a wrong hash (every hash is fetched again, nothing is taken from the committed lock);
  2. `audit.py --requirements <pip freeze --all> --all-locks`: fails the check on any
     known vulnerability in what the job installed (pip and setuptools included) or in any lock. Every finding is
     printed (ID, aliases, severity, package, version, fixed versions, lockfiles) and added to the job summary.
     Nothing is ignored or suppressed, except one reviewed, temporary exception (below);
  3. `java_audit.py`: the same for Java (see below).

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

### Temporary exception: Pillow ImageMath (GHSA-rr9w-vmjp-9cg9)

`audit.py` has one reviewed exception, in `ACCEPTED`: advisory
[GHSA-rr9w-vmjp-9cg9](https://github.com/advisories/GHSA-rr9w-vmjp-9cg9) (CVE-2026-137940) in `pillow==13.0.0`, pinned
in `ci-py311.lock`, `web-py311.lock` and `demo-py311.lock`.

- **Why:** the advisory was published on 2026-12-22, covers every Pillow version up to 13.0.0 and has no fixed release
  yet, so no lock can avoid it. Without the exception, `dependency-audit` (a required check) fails on every pull
  request, and blocks fixes that matter more.
- **Impact:** integer division or modulo in Pillow's `ImageMath` module can raise a hardware exception that stops the
  Python process. Rated moderate (CVSS 4.0 score 5.7): local, needs user interaction, and only availability is affected:
  no data is read or changed.
- **Why Test Buddy is not affected:** Test Buddy uses Pillow only for visual checks (`engine/testbuddy/visual.py`:
  `Image`, `ImageChops`, `ImageDraw`) and never `ImageMath`. A test (`test_test_buddy_does_not_use_imagemath` in
  `engine/tests/test_python_version.py`) fails if any of its Python files starts using it.
- **Limits:** the exception covers only that advisory (by its ID or alias), only `pillow` 13.0.0, and only while the
  advisory has no fixed release. Any other advisory, package or version still fails. It is printed as `ACCEPTED`, with
  its reason, in the log and in the job summary. Tests (`TemporaryExceptionTests`) list the allowed entries, so a new
  exception cannot be added without changing them.
- **Removal (temporary):** when a fixed Pillow release exists, the audit fails again by itself. Then, in one pull
  request: run `lock.py --upgrade-package pillow`, check that only Pillow changed in the three locks, delete the entry
  from `ACCEPTED` and the test that lists it, delete this section, and run `audit.py --all-locks` (0 findings, no
  `ACCEPTED` line) and the engine's visual tests.

The required checks are `tests`, `dependency-audit` and `demo-plans`. `tests-python-311` and `demo-plans-python-311` run
the same steps on Python 3.11; they are separate checks, so the required names stay the same.

### Java packages

`java_audit.py` covers the three Maven projects (`android-tests`, `engine/tests/cucumber-check`,
`engine/tests/java-export`) and the two dependency lists customers copy (the Cucumber export and live mode). Maven
works out every package, the indirect ones too, and each exact version is looked up in OSV, which includes the GitHub
advisories. Any finding fails, whatever its severity. Maven's own build plugins are not covered. An audit that could
not finish exits 2 and fails too. Each run also asks OSV about a package that is known to be vulnerable: if OSV does
not report it, or if any answer is not in the form OSV documents, the audit fails.

**What a clean result means:** OSV has no entry for these versions. It gives the same answer for a package it has never
heard of, so a package without any OSV entry is not proven free of vulnerabilities. Perfecto's `reportium-java` (used by
`android-tests`) is such a package: OSV had no entry for any version of it on 2026-12-13, so this audit says
nothing useful about it. Check Perfecto's own release notes for that one.

To fix a finding, change the version in the projects and in both snippets
(`engine/tests/test_java_versions.py` fails if they differ). Run it locally (needs Maven, and Java 17 or newer):

```
python requirements/java_audit.py
```

### Downloads

`download.py` is how CI gets the Selenium Grid jar and runs Maven:

- **Selenium Grid checksum:** the jar must match the SHA-256 that this repository keeps in `downloads.sha256`,
  otherwise it is deleted and the job stops before running it. For a new version, take the checksum from the project's
  release and compare it with a second source.
- **Maven checksums:** Maven runs in strict mode (`-C`): it refuses a file that does not match the checksum published
  next to it in the same repository. This catches damaged files. It is weaker than the Grid check: someone who can
  change a file in the repository could change its checksum too.
- **Retries:** a temporary problem (timeout, lost connection, HTTP 408 or 5xx, or a file Maven calls missing although
  the repository has it) is tried again after 5, 15 and 30 seconds, then the job fails. After HTTP 429 (too many
  requests) the waits are 60, 120 and 180 seconds, or longer if the server asks for it, but never more than 180. One
  command never waits more than 7 minutes in all. A file that really is
  missing, no access, a bad certificate, a wrong checksum, a full disk or a compile error fails at once.

### Maven's files are kept between runs

Maven Central limits how much one address may download, and GitHub's machines share addresses. So `tests`,
`dependency-audit` and `windows-engine` each keep `~/.m2/repository` (only downloaded Java packages) with GitHub's
`actions/cache`:

- **Key:** the job, the operating system, and a hash of the files that decide which packages are needed. For `tests`:
  the `pom.xml` of `cucumber-check` and `java-export`. For `dependency-audit`: all three `pom.xml` files, the two files
  with the customer lists, and `java_audit.py`. For `windows-engine`: the `pom.xml` of `cucumber-check`.
  Change one of them and a new cache is made; until then the newest older one is the starting point, so only new
  packages are downloaded. Maven only uses the versions the projects ask for.
- **No cache:** everything is downloaded, as before. GitHub deletes a cache that was not used for 7 days. A cache is
  only saved when the job passed.
- **Checked every time:** strict mode only looks at files while they are downloaded, so `download.py maven-cache` first
  compares every kept file with its checksum, and deletes one that does not match or has none.
- **Never kept:** results from OSV (every run looks every package up again), and Maven's lists of available versions
  (with an old list, the audit could check an older version than customers get). So each run still needs Maven Central
  for a few small files.
- **Who can change it:** a pull request can read `main`'s cache but cannot change it; GitHub keeps them apart.
