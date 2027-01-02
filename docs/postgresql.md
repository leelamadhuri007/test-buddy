# Test Buddy with PostgreSQL

Test Buddy keeps its data in **SQLite** by default: one file, nothing to set up. Use PostgreSQL only if you already
run a PostgreSQL server and want Test Buddy's data there.

> **Your SQLite data is not moved.** Switching to PostgreSQL starts with an empty database: no accounts, plans, runs,
> projects or settings. Test Buddy never copies data between SQLite and PostgreSQL, in either direction, and has no
> tool for it.

- [What is supported](#what-is-supported)
- [Install on Linux or macOS](#install-on-linux-or-macos)
- [Create the database](#create-the-database)
- [Tell Test Buddy the address](#tell-test-buddy-the-address)
- [If you already have a SQLite database](#if-you-already-have-a-sqlite-database)
- [Start and stop](#start-and-stop)
- [One Test Buddy at a time](#one-test-buddy-at-a-time)
- [When PostgreSQL restarts](#when-postgresql-restarts)
- [Back up and restore](#back-up-and-restore)
- [Go back to SQLite](#go-back-to-sqlite)
- [Troubleshooting](#troubleshooting)

## What is supported

| | Database |
|---|---|
| Normal install, no setting | SQLite |
| Linux or macOS, with the PostgreSQL packages installed and an address set | PostgreSQL |
| Docker image | SQLite only: the image does not hold the PostgreSQL packages |
| Windows install (`web\setup.ps1`) | SQLite only: setup does not install them |

CI tests the PostgreSQL storage on every change with **PostgreSQL 17 on Linux**. Other PostgreSQL versions, and
PostgreSQL with Test Buddy on macOS, are not tested. The full web test suite runs on SQLite only.

PostgreSQL holds accounts, projects, plans, runs, settings and the activity log. **Reports, screenshots and app files
stay in the data folder** (`web/data`, or the folder given with `--data-dir`), so you still need that folder.

## Install on Linux or macOS

Needs Python 3.11 or newer (3.12 recommended) and Node.js, in the versions [web/README.md](../web/README.md) gives. From the
repository folder:

```sh
python3 -m venv .venv
.venv/bin/python requirements/install.py web
.venv/bin/python -m pip install --require-hashes --only-binary :all: -c requirements/ci-py311.lock "psycopg[binary,pool]"
.venv/bin/python -m playwright install chromium
npm ci --prefix web/frontend
npm run build --prefix web/frontend
```

The third command adds PostgreSQL support; the others are the normal installation. On Linux, use
`playwright install --with-deps chromium` if Chromium lacks system libraries (it installs them and needs administrator
rights).

**Why this command:**

- `install.py web` is the normal install, without PostgreSQL support.
- `psycopg[binary,pool]` is what the `postgres` extra in `web/backend/pyproject.toml` asks for: the PostgreSQL driver
  and its connection pool, nothing else.
- `-c requirements/ci-py311.lock` only fixes the versions, to the ones CI tests; it does not install the rest of that
  file. `--require-hashes` refuses any file that does not match the hash in it.
- Do not use `install.py ci` for this: that set is for CI, with packages a normal install does not need.

After updating Test Buddy, run the second and third commands again: `install.py web` does not update the PostgreSQL
packages.

## Create the database

Test Buddy makes its own tables, but not the database. As a PostgreSQL administrator, on the PostgreSQL server:

```sh
createuser --pwprompt testbuddy
createdb --owner=testbuddy testbuddy
```

Give Test Buddy a database of its own, owned by its user: the user must be allowed to create tables in it. (These two
commands were not tested by us. CI uses an administrator account made by the PostgreSQL image.)

## Tell Test Buddy the address

Set **one** of these, as an environment variable or in the `.env` file:

| Setting | Holds |
|---|---|
| `TB_DATABASE_URL_FILE` | the path of a text file with the address in it (recommended if it has a password) |
| `TB_DATABASE_URL` | the address itself |

An address looks like this; replace the words in capitals:

```text
postgresql://USER:PASSWORD@HOST:5432/DATABASE
```

- **Neither one wins over the other.** With both set, Test Buddy refuses to start. This also counts when one is in the
  environment and the other in `.env`.
- **Empty means not set.** With both empty or missing, Test Buddy uses SQLite.
- **The environment wins over `.env`** for the same name, even when its value there is empty.
- The address must start with `postgresql://` or `postgres://` and name the database.
- Characters with a special meaning in an address (such as `@ : / ? # %`) must be percent-encoded in the user name and
  password, for example `@` as `%40`.
- Both are read only when Test Buddy, or one of its commands, starts.

**The file** for `TB_DATABASE_URL_FILE`:

- The first line that is not empty is the address. Other lines are ignored.
- It must be UTF-8 text of at most 4096 bytes. A missing, unreadable, empty or bigger file stops the start.
- Give its full path. A relative path is looked up from the folder you start Test Buddy in.
- Keep it outside the repository and readable only by the user that runs Test Buddy (`chmod 600`).

```dotenv
TB_DATABASE_URL_FILE=/home/you/testbuddy-database-url
```

**What the file does and does not protect.** Test Buddy's messages never show the address or its password, with either
setting. The file also keeps the address out of the environment, where other programs started by the same user could
see it. Test plans can read neither setting: `env:NAME` works only for the names in
[`TB_PLAN_VARIABLES`](security-configuration.md#tb_plan_variables), and never for database settings.

**A PostgreSQL server on another computer:** add `?sslmode=verify-full` to the address, and
`&sslrootcert=/path/to/ca.pem` if its certificate authority is not already set up for PostgreSQL. Without `sslmode`,
PostgreSQL's own default applies: it tries encryption, but accepts an unencrypted connection and does not check who
the server is.

## If you already have a SQLite database

If an address is set and the data folder has a `testbuddy.db`, Test Buddy **refuses to start**, so that you do not find an
empty Test Buddy by surprise. It checks this before it connects to PostgreSQL. The server and both admin commands do
the same.

To use PostgreSQL anyway, choose one:

- **Another data folder:** start with `--data-dir /path/to/new-folder`, on every start and command. The old folder stays
  as it is. Copy the app files you need from its `apps` folder.
- **The same data folder:** set `TB_POSTGRESQL_ALLOW_EXISTING_SQLITE=true`. Only `true` counts (capitals do not matter);
  `1` or `yes` do not. Keep it set: the check runs at every start while `testbuddy.db` is there.

Either way, `testbuddy.db` is not copied, changed or deleted, only not used. Reports of the old runs stay in the data
folder, but Test Buddy does not list them on PostgreSQL.

## Start and stop

1. Start PostgreSQL first. Test Buddy does not wait for it: if it cannot connect, it prints one line and stops with
   exit code 2.
2. Start Test Buddy:

   ```sh
   .venv/bin/python -m testbuddy_web
   ```

   The first start creates the tables. If the database already has some of Test Buddy's tables but no version number,
   or was used by a newer Test Buddy, it refuses to start and changes nothing.
3. Create the first admin account on the page, or with `--create-admin USERNAME` while the server is stopped.

Stop it with Ctrl+C, before you stop PostgreSQL. It ends when the running tests have closed their browsers and phones. After
a forced end (Ctrl+C twice, or a crash), runs that were not finished are shown as an error after the next start.

## One Test Buddy at a time

On PostgreSQL, only one Test Buddy may use the database at a time (more exactly, one per database schema). It holds a
lock in PostgreSQL while it runs. A second one stops with *Another Test Buddy server or command is already using this
PostgreSQL database*, and changes nothing. (With the same data folder too, it stops earlier: *it is already running with
the data folder*.)

**The admin commands count too. Stop the server first**, then run the command and start the server again:

```sh
.venv/bin/python -m testbuddy_web --reset-password USERNAME
.venv/bin/python -m testbuddy_web --create-admin USERNAME
```

They hold the lock until they end, also while they wait for you to type the password.

- **Connect to PostgreSQL directly.** The lock belongs to one connection that stays open, so it does not work through a
  connection pooler that shares connections between transactions (such as PgBouncer in transaction or statement mode).
- When Test Buddy stops or crashes, PostgreSQL frees the lock as soon as the connection ends. If its computer lost
  power or its network, PostgreSQL may notice only much later: see [Troubleshooting](#troubleshooting).

## When PostgreSQL restarts

> **Restart Test Buddy after every PostgreSQL restart.**

While PostgreSQL is away, Test Buddy answers "503" and shows that its database cannot be reached. When PostgreSQL is
back, the pages work again by themselves. **But the lock is gone, and the running Test Buddy does not take it again.** A
second Test Buddy could then start on the same database, and would mark the first one's unfinished runs as errors.

The same happens if only the lock's connection is lost, for example after a network failure, or when a firewall or
PostgreSQL itself (`idle_session_timeout`) closes idle connections. Test Buddy does not report that it lost the lock.
Taking it again automatically is planned, not done yet.

## Back up and restore

A full backup is **two** parts, made while Test Buddy is stopped so that they belong together:

1. the PostgreSQL database;
2. the data folder (reports, screenshots, app files).

**What was checked:** what Test Buddy stores where was checked in its code. **The commands below were not tested by us**;
they follow the PostgreSQL 17 documentation. Try a restore into a test database before you rely on them.

Back up (`pg_dump` asks for the password; its version must not be older than the server's):

```sh
pg_dump --host=HOST --username=testbuddy --format=custom --file=testbuddy.dump testbuddy
tar czf testbuddy-data.tgz -C web/data .
```

Keep both files private: they hold accounts (password hashes), plans and test results.

Restore, with Test Buddy stopped. Restore **before** you start Test Buddy on the new database, because starting it
creates the tables:

```sh
createdb --owner=testbuddy testbuddy_restored
pg_restore --host=HOST --username=testbuddy --no-owner --exit-on-error --single-transaction --dbname=testbuddy_restored testbuddy.dump
mkdir -p web/data
tar xzf testbuddy-data.tgz -C web/data
```

Then change the address to the restored database and start Test Buddy.

- Restore the data folder to the **same full path** as before. The database keeps the full path of each run's folder, so
  reports are not found somewhere else.
- Use a Test Buddy that is not older than the one that made the backup.
- The `.env` file and the address file are not in these backups. Keep them safe separately.

## Go back to SQLite

Stop Test Buddy, remove the address setting and start it again. It uses `testbuddy.db` in the data folder as it was left, or
makes a new, empty one. What was made on PostgreSQL stays there and is not copied.

## Troubleshooting

Start-up problems are one line after *Test Buddy cannot start:* or *The command stopped:*, with exit code 2.

| Message | What to do |
|---|---|
| Database operation failed. Check the database configuration and availability | PostgreSQL cannot be reached or refused the login: stopped, wrong host, port, user, password or database name, or a certificate problem. The reason is left out on purpose, because it can name the server. Test the connection as below |
| PostgreSQL support is not installed here | Run the third command of [Install](#install-on-linux-or-macos) with the same `.venv` |
| the data folder already has a SQLite database | See [If you already have a SQLite database](#if-you-already-have-a-sqlite-database) |
| Another Test Buddy server or command is already using this PostgreSQL database | Stop the other one. None running? See below |
| TB_DATABASE_URL and TB_DATABASE_URL_FILE are both set | Remove one of them, from the environment and from `.env` |
| must be a postgresql:// address that names the database | Check the start of the address and that it ends with `/DATABASE` |
| is not a valid PostgreSQL address | Often a special character in the password that is not percent-encoded |
| The file named by TB_DATABASE_URL_FILE is empty / too big / cannot be read | Check the path, who may read it, and its content |
| This database was upgraded by a newer Test Buddy | Use that newer version |
| This database has some of Test Buddy's tables but no schema version | Use an empty database of its own |
| Test Buddy started on SQLite although you set an address | It did not see the setting: `.env` is read from the folder you start in, and an empty variable in the environment hides the one in `.env` |

**Test the connection** without Test Buddy (it asks for the password):

```sh
psql --host=HOST --port=5432 --username=testbuddy --dbname=testbuddy --command="SELECT 1"
```

**"Already using", but none is running:** PostgreSQL may still hold a lost connection. Look for it as a PostgreSQL
administrator:

```sql
SELECT pid, client_addr, backend_start FROM pg_stat_activity
WHERE application_name = 'testbuddy' AND datname = 'testbuddy';
```

Only if you are sure that no Test Buddy is running, end those connections with `SELECT pg_terminate_backend(PID);`. (These
commands were not tested by us.)
