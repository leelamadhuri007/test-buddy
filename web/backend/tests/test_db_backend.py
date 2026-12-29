r"""The database layer's SQLite backend (E5.2 M1): the same schema, the same stored rows and the same transactions as
before the backend seam. The expected values were recorded from the database layer of main at 8bcb74f, before the
change, so any difference here is a change in what SQLite stores or how it behaves.

Since E5.2 M2a also: which database the server opens (SQLite unless a database server is set; used since M2d-1,
here with PostgresBackend replaced, so no psycopg and no server are needed), and since M2b-1 how the database settings
are checked and that both commands read .env first.

Run:  cd web/backend/tests && python -m unittest test_db_backend"""
from __future__ import annotations

import os
import re
import socket
import sqlite3
import subprocess
import sys
import tempfile
import threading
import traceback
import unittest
from contextlib import closing, contextmanager
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from testbuddy_web import db as dbmod  # noqa: E402
from testbuddy_web.__main__ import UNREACHABLE  # noqa: E402
from testbuddy_web.db import Database, DatabaseProblem, DatabaseUnavailable  # noqa: E402

# when something is written (times and random values) differs on every run: left out of the comparison
VARYING = {"created", "updated", "started", "finished", "at", "last_login", "last_seen"}


def schema(path) -> list[tuple]:
    """Everything SQLite keeps about the tables and indexes, in a fixed order."""
    with closing(sqlite3.connect(path)) as c:
        return c.execute("SELECT type, name, tbl_name, sql FROM sqlite_master ORDER BY type, name").fetchall()


def rows(path) -> dict[str, list[dict]]:
    """Every row of every table, without the columns that hold times or random values."""
    out = {}
    with closing(sqlite3.connect(path)) as c:
        c.row_factory = sqlite3.Row
        for (table,) in c.execute("SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%' "
                                  "ORDER BY name").fetchall():
            out[table] = [{k: r[k] for k in r.keys() if k not in VARYING and not (table == "server_secrets"
                                                                                and k == "value")}
                          for r in c.execute(f"SELECT * FROM {table} ORDER BY rowid")]
    return out


def scenario(db: Database) -> None:
    """A fixed set of calls that writes to every table."""
    pid = db.create_plan({"name": "Cart", "platform": "web", "steps": [{"action": "tap", "target": "id=buy"}]})
    db.update_plan(pid, {"name": "Cart 2", "platform": "web", "steps": []})
    second = db.create_project("Shop")
    run = db.create_run(pid, "Cart 2", [{"number": 1, "status": "PENDING"}], second, "ada")
    db.update_run(run, status="PASSED", seconds=1.5, steps=[{"number": 1, "status": "PASSED"}],
                  device={"name": "fake"}, test_data={"row": 2, "values": {"q": "1"}},
                  diagnosis={"category": "none"}, approval=None, folder="runs/x")
    db.create_run(None, "Loose", [], None, "")
    db.set_baseline(pid, run)
    uid = db.create_user("ada", "Ada", "scrypt$hash", "admin")
    db.create_user("bob", "Bob", "scrypt$hash2", "tester")
    db.set_user_projects(uid, [second, db.first_project_id(), second])
    db.update_user(uid, display_name="Ada L", ignored="x")
    db.create_session("t" * 64, uid)
    db.add_audit("ada", "plan.create", "plan 1", "x" * 600)
    db.add_ai_usage("plan", True, [{"provider": "p", "model": "m", "input_tokens": 3, "output_tokens": 4,
                                    "seconds": 0.5, "cost_usd": 0.01}])
    db.add_ai_usage("plan", False, [], "p2", "m2")
    db.save_settings({"timeout": 20, "not_a_setting": "x"})
    db.server_secret("login_limits")
    wait, ids = db.reserve_login(uid, [("name", "k1", 5), ("client", "k2", 20)], 1000.0, 900.0, 5, 900.0)
    db.reserve_login(None, [("client", "k3", 20)], 1001.0, 900.0, 5, 900.0)
    db.login_succeeded(uid, ids[:1])


class SchemaTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.path = Path(self.tmp.name) / "testbuddy.db"

    def test_fresh_schema_is_unchanged(self):
        Database(self.path)
        self.assertEqual(schema(self.path), EXPECTED_SCHEMA)

    def test_old_database_upgrades_to_the_same_schema(self):
        with closing(sqlite3.connect(self.path)) as c, c:            # a database from before the later columns
            c.executescript("""CREATE TABLE plans (id INTEGER PRIMARY KEY AUTOINCREMENT, name TEXT NOT NULL,
                body TEXT NOT NULL, created TEXT NOT NULL, updated TEXT NOT NULL);""")
        Database(self.path)
        Database(self.path)                                            # opening again changes nothing
        got = {(t, n): s for t, n, _, s in schema(self.path)}
        want = {(t, n): s for t, n, _, s in EXPECTED_SCHEMA}
        self.assertEqual(got.keys(), want.keys())
        for key in want:
            if key != ("table", "plans"):                               # plans was made by the old version
                self.assertEqual(got[key], want[key], key)
        with closing(sqlite3.connect(self.path)) as c:
            cols = [r[1] for r in c.execute("PRAGMA table_info(plans)")]
        self.assertEqual(cols, ["id", "name", "body", "created", "updated", "baseline_run_id", "project_id"])


class StoredRowsTests(unittest.TestCase):
    def test_the_same_calls_store_the_same_rows(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        path = Path(tmp.name) / "testbuddy.db"
        db = Database(path)
        scenario(db)
        self.maxDiff = None
        self.assertEqual(rows(path), EXPECTED_ROWS)
        self.assertTrue(db.flaky(1) is False and db.count_users() == 2 and db.count_admins() == 1)


class BehaviourTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.path = Path(self.tmp.name) / "testbuddy.db"
        self.db = Database(self.path)

    def test_counts_and_first_project(self):
        self.assertEqual((self.db.count_users(), self.db.count_admins(), self.db.first_project_id()), (0, 0, 1))
        self.db.create_user("ada", "Ada", "h", "admin")
        self.db.create_user("vic", "Vic", "h", "viewer")
        self.assertEqual((self.db.count_users(), self.db.count_admins()), (2, 1))
        self.db.create_project("Later")
        self.assertEqual(self.db.first_project_id(), 1)
        self.assertEqual(self.db.login_attempt_rows(), 0)

    def test_server_secret_is_made_once(self):
        first = self.db.server_secret("login_limits")
        self.assertEqual(len(first), 32)
        got = []
        threads = [threading.Thread(target=lambda: got.append(self.db.server_secret("login_limits")))
                   for _ in range(10)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        self.assertEqual(got, [first] * 10)
        self.assertEqual(Database(self.path).server_secret("login_limits"), first)     # also after a restart
        self.assertNotEqual(self.db.server_secret("other"), first)

    def test_a_failed_statement_writes_nothing(self):
        with self.assertRaises(sqlite3.IntegrityError):
            self.db.create_user("ada", "Ada", None, "admin")           # password_hash NOT NULL
        self.assertEqual(self.db.count_users(), 0)
        self.db.create_user("ada", "Ada", "h", "admin")
        with self.assertRaises(sqlite3.IntegrityError):
            self.db.create_user("ada", "Again", "h", "admin")          # username UNIQUE
        self.assertEqual([u["display_name"] for u in self.db.list_users()], ["Ada"])

    def test_login_check_waits_for_other_writers(self):
        """A login is counted inside a write transaction: while another connection is writing, it waits, then counts
        exactly once (how attempts sent at the same moment are counted one at a time)."""
        uid = self.db.create_user("ada", "Ada", "h", "admin")
        done = threading.Event()
        with closing(sqlite3.connect(self.path, isolation_level=None)) as other:
            other.execute("BEGIN IMMEDIATE")
            t = threading.Thread(target=lambda: (self.db.reserve_login(uid, [("name", "k", 5)], 10.0, 900.0, 5,
                                                                     900.0), done.set()))
            t.start()
            self.assertFalse(done.wait(1.0))                           # waiting for the other writer
            other.execute("COMMIT")
        t.join(10)
        self.assertTrue(done.is_set())
        self.assertEqual(self.db.login_attempt_rows(), 1)
        self.assertEqual(self.db.user_row("ada")["failures"], 1)

    def test_a_login_check_that_fails_halfway_counts_nothing(self):
        uid = self.db.create_user("ada", "Ada", "h", "admin")
        with self.assertRaises(sqlite3.Error):
            self.db.reserve_login(uid, [("name", "k", 5), ("name", None, 5)], 10.0, 900.0, 5, 900.0)  # key NOT NULL
        self.assertEqual(self.db.login_attempt_rows(), 0)
        self.assertEqual(self.db.user_row("ada")["failures"], 0)

    def test_queries_go_through_the_backend(self):
        """Everything SQLite-specific is in one place (the seam M2 builds on)."""
        b = self.db._b
        self.assertIsInstance(b, dbmod.SQLiteBackend)
        self.assertEqual(b.json_field("r.test_data", "row"), "json_extract(r.test_data, '$.row')")
        calls = []
        connect = b.connect

        def counted():
            calls.append(1)
            return connect()
        b.connect = counted
        self.db.list_projects()
        self.db.create_project("Via backend")
        self.assertEqual(len(calls), 2)


class DatabaseSelectionTests(unittest.TestCase):
    URL = "postgresql://ada:s3cret-pw@db.example:5432/testbuddy"

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = Path(tmp.name)

    def no_database_settings(self):
        """The server's environment, without either database setting (whatever this computer has)."""
        patch = mock.patch.dict(os.environ)
        patch.start()
        self.addCleanup(patch.stop)
        for name in (*dbmod.DATABASE_SETTINGS, dbmod.ALLOW_EXISTING_SQLITE):
            os.environ.pop(name, None)

    def test_sqlite_is_the_default(self):
        self.no_database_settings()
        for env in (None, {}, {"TB_DATABASE_URL": "", "TB_DATABASE_URL_FILE": "  "}):
            with self.subTest(env=env):
                db = dbmod.open_database(self.dir, env)
                self.assertIsInstance(db, Database)
                self.assertIsInstance(db._b, dbmod.SQLiteBackend)
                self.assertEqual(Path(db.path), self.dir / "testbuddy.db")
                self.assertEqual(schema(db.path), EXPECTED_SCHEMA)

    def postgres(self, **options) -> mock.Mock:
        """postgres.PostgresBackend replaced (open_database imports it when called): what it was made with."""
        patch = mock.patch("testbuddy_web.postgres.PostgresBackend", **options)
        made = patch.start()
        self.addCleanup(patch.stop)
        return made

    def test_a_database_server_is_used_never_replaced_by_sqlite(self):
        made = self.postgres(side_effect=DatabaseUnavailable("unreachable"))
        with mock.patch.object(socket.socket, "connect", side_effect=AssertionError("a connection was tried")):
            with self.assertRaises(DatabaseUnavailable):
                dbmod.open_database(self.dir, {"TB_DATABASE_URL": self.URL})
        made.assert_called_once_with(self.URL, "TB_DATABASE_URL")
        self.assertFalse((self.dir / "testbuddy.db").exists())           # no SQLite made in its place
        self.assertNotIn("psycopg", sys.modules)

    def test_unusable_settings_are_refused_before_postgresql(self):
        made = self.postgres()
        missing = str(self.dir / "no-such-file")                   # read, it would raise FileNotFoundError instead
        for env in ({"TB_DATABASE_URL_FILE": missing}, {"TB_DATABASE_URL": self.URL, "TB_DATABASE_URL_FILE": missing}):
            with self.subTest(env=list(env)):
                with self.assertRaises(DatabaseProblem) as caught:
                    dbmod.open_database(self.dir, env)
                for name in env:
                    self.assertIn(name, str(caught.exception))
                self.assertNotIn("s3cret", str(caught.exception))        # a setting may hold a password
        made.assert_not_called()
        self.assertFalse((self.dir / "testbuddy.db").exists())

    def test_the_backend_is_closed_when_start_up_fails_and_kept_when_it_works(self):
        backend = mock.Mock()
        self.postgres(return_value=backend)
        env = {"TB_DATABASE_URL": self.URL}
        with mock.patch("testbuddy_web.db.Database", side_effect=DatabaseProblem("schema refused")):
            with self.assertRaises(DatabaseProblem):
                dbmod.open_database(self.dir, env)
        backend.close.assert_called_once_with()
        backend.close.reset_mock()
        with mock.patch("testbuddy_web.db.Database") as database:
            self.assertIs(dbmod.open_database(self.dir, env), database.return_value)
        database.assert_called_once_with(self.dir / "testbuddy.db", backend=backend)
        backend.close.assert_not_called()

    def sqlite_file(self) -> bytes:
        """A data folder with an earlier SQLite database in it (an account, a run in progress): its bytes."""
        db = Database(self.dir / "testbuddy.db")
        db.create_user("ada", "Ada", "h", "admin")
        db.update_run(db.create_run(None, "r", []), status="RUNNING")
        return (self.dir / "testbuddy.db").read_bytes()

    def test_an_existing_sqlite_database_is_refused_without_the_acknowledgement(self):
        before = self.sqlite_file()
        made = self.postgres()
        for value in (None, "", "  ", "false", "0", "1", "yes", "truee"):
            for setting, env in (("TB_DATABASE_URL", {"TB_DATABASE_URL": self.URL}),
                                 ("TB_DATABASE_URL_FILE", {"TB_DATABASE_URL_FILE": self.url_file()})):
                if value is not None:
                    env[dbmod.ALLOW_EXISTING_SQLITE] = value
                with self.subTest(value=value, setting=setting):
                    with self.assertRaises(DatabaseProblem) as caught:
                        dbmod.open_database(self.dir, env)
                    self.assertEqual(str(caught.exception), dbmod.EXISTING_SQLITE.format(setting=setting))
                    for text in ("not copied, changed or deleted", "TB_POSTGRESQL_ALLOW_EXISTING_SQLITE=true"):
                        self.assertIn(text, str(caught.exception))
                    for secret in ("s3cret", "db.example", str(self.dir)):
                        self.assertNotIn(secret, str(caught.exception))
        made.assert_not_called()                                           # refused before any connection
        self.assertEqual((self.dir / "testbuddy.db").read_bytes(), before)

    def url_file(self) -> str:
        f = self.dir / "db-url"                                            # a made-up secret file
        f.write_text(self.URL)
        return str(f)

    def test_the_acknowledgement_starts_postgresql_and_leaves_sqlite_untouched(self):
        before = self.sqlite_file()
        made = self.postgres(side_effect=DatabaseUnavailable("unreachable"))
        for value in ("true", " TRUE ", "True"):
            with self.subTest(value=value), self.assertRaises(DatabaseUnavailable):
                dbmod.open_database(self.dir, {"TB_DATABASE_URL": self.URL, dbmod.ALLOW_EXISTING_SQLITE: value})
        self.assertEqual(made.call_count, 3)
        self.assertEqual((self.dir / "testbuddy.db").read_bytes(), before)

    def test_without_a_sqlite_file_no_acknowledgement_is_needed(self):
        made = self.postgres(side_effect=DatabaseUnavailable("unreachable"))
        (self.dir / "runs").mkdir()                                        # other data folder contents do not count
        with self.assertRaises(DatabaseUnavailable):
            dbmod.open_database(self.dir, {"TB_DATABASE_URL": self.URL})
        made.assert_called_once()
        self.assertFalse((self.dir / "testbuddy.db").exists())

    def test_without_psycopg_one_clear_problem(self):
        with mock.patch.dict(sys.modules, {"psycopg": None, "psycopg_pool": None}):   # importing them fails
            for setting, env in (("TB_DATABASE_URL", {"TB_DATABASE_URL": self.URL}),
                                 ("TB_DATABASE_URL_FILE", {"TB_DATABASE_URL_FILE": self.url_file()})):
                with self.subTest(setting), self.assertRaises(DatabaseProblem) as caught:
                    dbmod.open_database(self.dir, env)
                self.assertEqual(str(caught.exception), dbmod.NOT_INSTALLED.format(setting=setting))
                self.assertIsNone(caught.exception.__cause__)
                self.assertIsNone(caught.exception.__context__)            # the ImportError is not kept with it
                shown = "".join(traceback.format_exception(caught.exception))
                for secret in ("s3cret", "db.example", "ModuleNotFoundError", "ImportError"):
                    self.assertNotIn(secret, shown)
        self.assertFalse((self.dir / "testbuddy.db").exists())

    def run_main(self, *args: str) -> tuple:
        """python -m testbuddy_web <args> --data-dir <this test's folder>: (exit code, stderr). self.asked: passwords
        asked for."""
        import io
        from contextlib import redirect_stderr, redirect_stdout
        from testbuddy_web import __main__ as cli
        err = io.StringIO()
        with mock.patch("sys.argv", ["testbuddy_web", "--no-open", *args, "--data-dir", str(self.dir)]), \
                mock.patch("testbuddy.envfile.load_env"), mock.patch("uvicorn.run") as run, \
                mock.patch("getpass.getpass") as asked, redirect_stdout(io.StringIO()), redirect_stderr(err):
            with self.assertRaises(SystemExit) as done:
                cli.main()
        self.assertFalse(run.called)
        self.asked = asked.call_count
        return done.exception.code, err.getvalue()

    def test_the_server_and_both_commands_follow_the_same_rules(self):
        from testbuddy_web.postgres import PostgresBackend as real
        self.no_database_settings()
        os.environ["TB_DATABASE_URL"] = self.URL
        starts = ((), ("--create-admin", "ada"), ("--reset-password", "ada"))
        prefixes = ("Test Buddy cannot start: ", "The command stopped: ", "The command stopped: ")
        before = self.sqlite_file()
        made = self.postgres()
        for args, prefix in zip(starts, prefixes):                        # an earlier SQLite database: refused
            with self.subTest(args, why="existing SQLite"):
                code, err = self.run_main(*args)
                self.assertEqual((code, err), (2, prefix + dbmod.EXISTING_SQLITE.format(setting="TB_DATABASE_URL")
                                               + "\n"))
                self.assertEqual(self.asked, 0)
        made.assert_not_called()
        self.assertEqual((self.dir / "testbuddy.db").read_bytes(), before)
        (self.dir / "testbuddy.db").unlink()
        with mock.patch.dict(sys.modules, {"psycopg": None, "psycopg_pool": None}), \
                mock.patch("testbuddy_web.postgres.PostgresBackend", real):
            for args, prefix in zip(starts, prefixes):                    # no psycopg: one line, no traceback
                with self.subTest(args, why="no psycopg"):
                    code, err = self.run_main(*args)
                    self.assertEqual((code, err), (2, prefix + dbmod.NOT_INSTALLED.format(setting="TB_DATABASE_URL")
                                                   + "\n"))
                    self.assertEqual(self.asked, 0)
        made = self.postgres(side_effect=DatabaseUnavailable("cannot reach db.example with s3cret-pw"))
        for args, prefix in zip(starts, prefixes):                        # PostgreSQL away: the fixed line
            with self.subTest(args, why="unreachable"):
                code, err = self.run_main(*args)
                self.assertEqual((code, err), (2, prefix + UNREACHABLE + "\n"))
                self.assertEqual(self.asked, 0)
        self.assertEqual(made.call_count, 3)
        self.assertFalse((self.dir / "testbuddy.db").exists())


class DatabaseSettingsTests(unittest.TestCase):
    """TB_DATABASE_URL / TB_DATABASE_URL_FILE: checked strictly, and never shown (an address may hold a password).
    Every settings file here is a made-up one in a temporary folder."""
    SECRETS = ("s3cret", "db.example")
    GOOD = "postgresql://ada:s3cret@db.example:5432/testbuddy"

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = Path(tmp.name)
        patch = mock.patch.dict(os.environ)                       # whatever the commands' .env sets is undone
        patch.start()
        self.addCleanup(patch.stop)
        for name in (*dbmod.DATABASE_SETTINGS, "TB_ENV_FILE"):
            os.environ.pop(name, None)

    def file(self, content: str | bytes, name="db-url") -> str:
        f = self.dir / name
        f.write_bytes(content if isinstance(content, bytes) else content.encode("utf-8"))
        return str(f)

    def assert_nothing_shown(self, error: BaseException):
        shown = "".join(traceback.format_exception(error))        # what a log or a console would print
        for secret in self.SECRETS:
            self.assertNotIn(secret, shown)

    def refused(self, env: dict, *settings: str) -> str:
        with self.assertNoLogs(level="DEBUG"), self.assertRaises(RuntimeError) as caught:
            dbmod.open_database(self.dir, env)
        for name in settings:
            self.assertIn(name, str(caught.exception))
        self.assert_nothing_shown(caught.exception)
        self.assertFalse((self.dir / "testbuddy.db").exists())    # no SQLite made in its place
        return str(caught.exception)

    def test_valid_addresses_are_read_and_given_to_postgresql_unchanged(self):
        with mock.patch("testbuddy_web.postgres.PostgresBackend", side_effect=DatabaseUnavailable("x")) as made:
            for url in (self.GOOD, "postgres://db.example/testbuddy", "POSTGRESQL://db.example/tb?sslmode=verify-full"):
                with self.subTest(url=url):
                    self.assertEqual(dbmod.database_url({"TB_DATABASE_URL": f"  {url} "}), ("TB_DATABASE_URL", url))
                    with self.assertRaises(DatabaseUnavailable):
                        dbmod.open_database(self.dir, {"TB_DATABASE_URL": f"  {url} "})
                    self.assertEqual(made.call_args.args, (url, "TB_DATABASE_URL"))
            # a Docker secret file: the first non-empty line, also with a byte order mark and Windows line endings
            path = self.file("\ufeff\r\n   " + self.GOOD + "  \r\nnot this line\r\n")
            self.assertEqual(dbmod.database_url({"TB_DATABASE_URL_FILE": path}), ("TB_DATABASE_URL_FILE", self.GOOD))
            with self.assertRaises(DatabaseUnavailable):
                dbmod.open_database(self.dir, {"TB_DATABASE_URL_FILE": path})
            self.assertEqual(made.call_args.args, (self.GOOD, "TB_DATABASE_URL_FILE"))
        self.assertFalse((self.dir / "testbuddy.db").exists())

    def test_no_setting_means_sqlite(self):
        for env in ({}, {"TB_DATABASE_URL": " ", "TB_DATABASE_URL_FILE": ""}):
            with self.subTest(env=env):
                self.assertIsNone(dbmod.database_url(env))
                self.assertIsInstance(dbmod.open_database(self.dir, env)._b, dbmod.SQLiteBackend)

    def test_both_settings_are_refused(self):
        self.refused({"TB_DATABASE_URL": self.GOOD, "TB_DATABASE_URL_FILE": self.file(self.GOOD)},
                     "TB_DATABASE_URL", "TB_DATABASE_URL_FILE")

    def test_addresses_that_are_not_postgresql_with_a_database_are_refused(self):
        for url in ("sqlite:///s3cret.db", "mysql://ada:s3cret@db.example/tb", "http://ada:s3cret@db.example/tb",
                    "host=db.example dbname=tb password=s3cret", "db.example/s3cret",
                    "postgresql://ada:s3cret@db.example:5432", "postgresql://ada:s3cret@db.example:5432/",
                    "postgresql://ada:s3cret@[db.example/tb"):
            with self.subTest(url=url):
                self.refused({"TB_DATABASE_URL": url}, "TB_DATABASE_URL")
                self.refused({"TB_DATABASE_URL_FILE": self.file(url)}, "TB_DATABASE_URL_FILE")

    def test_unusable_settings_files_are_refused(self):
        cases = {"missing": str(self.dir / "no-such-file"),
                 "a folder": str(self.dir),
                 "empty": self.file(" \r\n\t\n", "empty"),
                 "not text": self.file(b"\xff\xfe\x00" + self.GOOD.encode(), "binary"),
                 "too big": self.file(self.GOOD + "\n" + "#" * dbmod.MAX_URL_FILE, "big")}
        for why, path in cases.items():
            with self.subTest(why):
                self.refused({"TB_DATABASE_URL_FILE": path}, "TB_DATABASE_URL_FILE")

    def run_command(self, *args: str, passwords=()):
        """python -m testbuddy_web <args>, with the made-up .env; returns its exit code (self.printed: its output)."""
        from testbuddy_web import __main__ as cli
        with mock.patch("sys.argv", ["testbuddy_web", *args]), mock.patch("builtins.print") as printed, \
                mock.patch("getpass.getpass", side_effect=list(passwords)) as asked:
            try:
                cli.main()
            except SystemExit as done:
                return done.code
            finally:
                self.asked = asked.call_count
                self.printed = "\n".join(" ".join(map(str, c.args)) for c in printed.call_args_list)
        self.fail("the command did not exit")

    def test_both_commands_read_env_first_and_open_the_servers_database(self):
        data = self.dir / "data"
        os.environ["TB_ENV_FILE"] = self.file("TB_DATABASE_URL=" + self.GOOD + "\n", "made-up.env")
        patch = mock.patch("testbuddy_web.postgres.PostgresBackend", side_effect=ImportError)   # as without psycopg
        patch.start()
        self.addCleanup(patch.stop)
        for command in ("--create-admin", "--reset-password"):
            with self.subTest(command):
                self.assertEqual(self.run_command(command, "ada", "--data-dir", str(data)), 2)   # no traceback
            self.assertIn("TB_DATABASE_URL", self.printed)             # the .env setting reached the command
            self.assertTrue(self.printed.startswith("The command stopped: "), self.printed)
            self.assertNotIn("Traceback", self.printed)
            for secret in self.SECRETS:
                self.assertNotIn(secret, self.printed)
            self.assertEqual(self.asked, 0)                            # stopped before asking for a password
            os.environ.pop("TB_DATABASE_URL")                          # read from .env again by the next command
        self.assertFalse(data.exists())                                # no SQLite made instead

    def test_both_commands_still_use_sqlite_without_a_database_setting(self):
        data = self.dir / "data"
        os.environ["TB_ENV_FILE"] = self.file("TB_SOME_OTHER_SETTING=1\n", "made-up.env")
        good, new = "fresh words 5521", "other words 6620"
        self.assertEqual(self.run_command("--create-admin", "ada", "--data-dir", str(data), passwords=[good, good]), 0)
        self.assertEqual(self.run_command("--reset-password", "ada", "--data-dir", str(data), passwords=[new, new]), 0)
        db = Database(data / "testbuddy.db")
        self.assertEqual([u["username"] for u in db.list_users()], ["ada"])
        self.assertEqual(os.environ.get("TB_SOME_OTHER_SETTING"), "1")  # .env was read


class Recording:
    """A connection that keeps the text of every statement run on it."""

    def __init__(self, c, seen: list):
        self._c, self._seen = c, seen

    def execute(self, sql, *args):
        self._seen.append(sql)
        return self._c.execute(sql, *args)

    def executemany(self, sql, *args):
        self._seen.append(sql)
        return self._c.executemany(sql, *args)

    def __getattr__(self, name):
        return getattr(self._c, name)


def recorded_sql(path) -> list[str]:
    """Every statement the database layer runs for the scenario and for reading everything back."""
    seen: list[str] = []
    db = Database(path)
    for name in ("connect", "write_transaction"):
        original = getattr(db._b, name)

        @contextmanager
        def recording(original=original):
            with original() as c:
                yield Recording(c, seen)
        setattr(db._b, name, recording)
    scenario(db)
    db.list_plans(), db.list_plans(1), db.flaky(1), db.list_runs(), db.list_runs(plan_id=1, project_id=2)
    db.analytics_records(None, "2000"), db.analytics_records(2, "2000"), db.ai_usage_totals(), db.list_projects()
    return seen


class InstanceLockTests(unittest.TestCase):
    """E5.2 M2c: every server and command opens the database through Database(), which claims the backend's
    single-instance lock before the start-up steps and releases it if they fail; commands release it however they end.
    On SQLite this lock does nothing: test_double_start.py has the data folder's (PostgreSQL's: postgres_tests.py)."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name) / "testbuddy.db"

    def recording_backend(self, fail: bool = False):
        calls = []

        class Backend(dbmod.SQLiteBackend):
            def claim_instance(self):
                calls.append("claim")

            def release_instance(self):
                calls.append("release")

            @contextmanager
            def connect(self):
                calls.append("connect")
                if fail:
                    raise dbmod.DatabaseProblem("refused")
                with super().connect() as c:
                    yield c
        return Backend(str(self.path)), calls

    def test_the_lock_is_claimed_before_the_start_up_steps(self):
        backend, calls = self.recording_backend()
        Database(self.path, backend=backend)
        self.assertEqual(calls, ["claim", "connect"])

    def test_start_up_failing_releases_the_lock(self):
        backend, calls = self.recording_backend(fail=True)
        with self.assertRaises(dbmod.DatabaseProblem):
            Database(self.path, backend=backend)
        self.assertEqual(calls, ["claim", "connect", "release"])

    def test_sqlite_opened_twice_leaves_runs_alone_until_a_server_starts(self):
        first = Database(self.path)
        run = first.create_run(None, "r", [])
        first.update_run(run, status="RUNNING")
        second = Database(self.path)                       # a command beside a server: not refused, changes nothing
        self.assertEqual(second.get_run(run)["status"], "RUNNING")
        second.stop_unfinished_runs()                      # a starting server
        self.assertEqual(second.get_run(run)["status"], "ERROR")
        first.close()
        second.close()
        self.assertEqual(first.get_run(run)["status"], "ERROR")          # still usable after close

    def command(self, args, passwords):
        """A command over this test's database; whether it closed the database, and its result."""
        from testbuddy_web import __main__ as cli
        db = Database(self.path)
        with mock.patch("testbuddy_web.db.open_database", return_value=db), \
                mock.patch.object(db, "close", wraps=db.close) as closed, mock.patch("builtins.print"), \
                mock.patch("getpass.getpass", side_effect=passwords):
            try:
                result = getattr(cli, args[0])(args[1], None)
            except RuntimeError as e:
                result = e
        return closed.call_count, result

    def test_commands_release_the_database_however_they_end(self):
        good = "a long enough phrase 2026"
        Database(self.path).create_user("ada", "Ada", "h", "admin")
        for why, args, passwords, want in (
                ("done", ("reset_password", "ada"), [good, good], 0),
                ("refused", ("create_admin", "bob"), [good, good], 1),
                ("no such account", ("reset_password", "nobody"), [], 1),
                ("failed", ("reset_password", "ada"), RuntimeError("interrupted"), RuntimeError)):
            with self.subTest(why):
                closed, result = self.command(args, passwords)
                self.assertEqual(closed, 1)
                if want is RuntimeError:
                    self.assertIsInstance(result, RuntimeError)
                else:
                    self.assertEqual(result, want)


class SQLTextTests(unittest.TestCase):
    """E5.2 M2b-2: the SQL that differs between SQLite and PostgreSQL comes from the backend. SQLite's is unchanged."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.seen = recorded_sql(Path(self.tmp.name) / "testbuddy.db")

    def test_sqlite_runs_the_same_sql_as_before(self):
        b = dbmod.SQLiteBackend
        self.assertEqual((b.nullable_id, b.row_id), ("?", "rowid"))
        joined = "\n".join(self.seen)
        for text in ("INSERT OR IGNORE INTO server_secrets (name, value) VALUES (?,?)",
                     "DELETE FROM login_attempts WHERE rowid=?",
                     "SELECT * FROM runs WHERE (? IS NULL OR plan_id=?) AND (? IS NULL OR project_id=?) "
                     "ORDER BY id DESC LIMIT ?",
                     "FROM plans p WHERE (? IS NULL OR p.project_id = ?) ORDER BY p.updated DESC",
                     "WHERE (? IS NULL OR r.project_id = ?) AND r.created >= ?",
                     "GROUP BY COALESCE(json_extract(r.test_data, '$.row'), 0)"):
            self.assertIn(text, joined)
        self.assertNotIn("{", joined.replace("'{}'", ""))                # no placeholder left unfilled

    def test_no_placeholder_characters_inside_sql_literals(self):
        """PostgreSQL's connection turns every "?" into a parameter and doubles every "%": safe only while no SQL
        literal (text in quotes) holds either. Checked for db.py's statements and postgres.py's own SQL."""
        from testbuddy_web import postgres
        pg = postgres.PostgresBackend
        statements = self.seen + [postgres.POSTGRES_SCHEMA, pg.nullable_id, pg.insert_ignore_secret,
                                  pg.json_field(pg, "r.test_data", "row")]
        for sql in statements:
            for literal in re.findall(r"'[^']*'", sql):
                self.assertFalse(set(literal) & {"?", "%"}, (literal, sql))


class PostgresPiecesTests(unittest.TestCase):
    """The parts of postgres.py that need no PostgreSQL server and no psycopg (the rest: postgres_tests.py)."""

    def test_rows_read_like_sqlite_rows(self):
        from testbuddy_web.postgres import Row
        r = Row((7, "Ada"), {"id": 0, "name": 1})
        self.assertEqual((r[0], r["name"], r.keys(), tuple(r), dict(r)),
                         (7, "Ada", ["id", "name"], (7, "Ada"), {"id": 7, "name": "Ada"}))
        with self.assertRaises(KeyError):
            r["missing"]

    def test_statements_are_sent_as_psycopg_expects(self):
        from testbuddy_web import postgres

        class FakeCursor:
            def __init__(self, sent, description):
                self.sent, self.description = sent, description

            def execute(self, sql, args):
                self.sent.append((sql, args))

            def executemany(self, sql, seq):
                self.sent.append((sql, seq))

            def fetchall(self):
                return ["row"]

            def fetchone(self):
                return "row"

        class FakeConnection:
            def __init__(self):
                self.sent, self.description = [], None

            def cursor(self, row_factory):
                return FakeCursor(self.sent, self.description)

        fake = FakeConnection()
        c = postgres._Connection(fake)
        self.assertEqual(c.execute("UPDATE t SET a=? WHERE b=? AND c=5 % 2", (True, None)).fetchall(), [])
        self.assertIsNone(c.execute("DELETE FROM t").fetchone())        # no rows, as in SQLite (psycopg would raise)
        c.executemany("DELETE FROM t WHERE id=?", [(1,), (False,)])
        self.assertEqual(fake.sent, [("UPDATE t SET a=%s WHERE b=%s AND c=5 %% 2", (1, None)),
                                     ("DELETE FROM t", ()), ("DELETE FROM t WHERE id=%s", [(1,), (0,)])])
        fake.description = ("a column",)
        self.assertEqual(c.execute("SELECT 1").fetchall(), ["row"])

    def test_passwords_are_hidden_in_every_form(self):
        from testbuddy_web.postgres import hide
        self.assertEqual(hide("at s3cret%25x and s3cret%x", "s3cret%25x", "s3cret%x", ""), "at *** and ***")
        self.assertEqual(hide("nothing here", ""), "nothing here")

    def test_sqlite_installations_never_load_psycopg(self):
        """psycopg is imported only when a PostgreSQL backend is made: the app, postgres.py and an SQLite database work
        without it (the Windows jobs, Docker and the normal installation do not have it)."""
        code = ("import sys, tempfile; sys.path.insert(0, '.')\n"
                "import testbuddy_web.app, testbuddy_web.postgres\n"
                "from testbuddy_web.db import open_database\n"
                "d = tempfile.mkdtemp(); open_database(d, env={}).create_project('x')\n"
                "print('psycopg' in sys.modules or 'psycopg_pool' in sys.modules)")
        out = subprocess.run([sys.executable, "-c", code], cwd=Path(__file__).resolve().parents[1],
                             capture_output=True, text=True, timeout=120)
        self.assertEqual((out.returncode, out.stdout.strip()), (0, "False"), out.stderr[-2000:])



# recorded from main at 8bcb74f (before the backend seam)
EXPECTED_SCHEMA = [('index',
  'login_attempts_by_key',
  'login_attempts',
  'CREATE INDEX login_attempts_by_key ON login_attempts (kind, key, at)'),
 ('index', 'sqlite_autoindex_project_members_1', 'project_members', None),
 ('index', 'sqlite_autoindex_projects_1', 'projects', None),
 ('index', 'sqlite_autoindex_server_secrets_1', 'server_secrets', None),
 ('index', 'sqlite_autoindex_sessions_1', 'sessions', None),
 ('index', 'sqlite_autoindex_settings_1', 'settings', None),
 ('index', 'sqlite_autoindex_users_1', 'users', None),
 ('table',
  'ai_usage',
  'ai_usage',
  'CREATE TABLE ai_usage (\n'
  '    id INTEGER PRIMARY KEY AUTOINCREMENT,\n'
  '    created TEXT NOT NULL,\n'
  '    task TEXT NOT NULL,              -- e.g. "plan"\n'
  '    provider TEXT NOT NULL,\n'
  '    model TEXT NOT NULL,\n'
  '    mock INTEGER NOT NULL DEFAULT 0,\n'
  '    ok INTEGER NOT NULL,\n'
  '    input_tokens INTEGER NOT NULL DEFAULT 0,\n'
  '    output_tokens INTEGER NOT NULL DEFAULT 0,\n'
  '    seconds REAL NOT NULL DEFAULT 0,\n'
  '    cost_usd REAL                    -- NULL when the price is not known\n'
  ')'),
 ('table',
  'audit',
  'audit',
  'CREATE TABLE audit (\n'
  '    id INTEGER PRIMARY KEY AUTOINCREMENT,\n'
  '    at TEXT NOT NULL,\n'
  '    username TEXT NOT NULL,          -- who ("" before login)\n'
  '    action TEXT NOT NULL,            -- e.g. login, plan.create, run.approve\n'
  "    target TEXT NOT NULL DEFAULT '',\n"
  "    detail TEXT NOT NULL DEFAULT ''  -- never passwords or keys\n"
  ')'),
 ('table',
  'login_attempts',
  'login_attempts',
  'CREATE TABLE login_attempts (\n'
  "    kind TEXT NOT NULL,              -- name (a username with no account) or client (the connection's address)\n"
  '    key TEXT NOT NULL,               -- keyed hash (HMAC-SHA256) of the name or address, never the value '
  'itself\n'
  '    at REAL NOT NULL                 -- rows older than the waiting time are deleted\n'
  ')'),
 ('table',
  'plans',
  'plans',
  'CREATE TABLE plans (\n'
  '    id INTEGER PRIMARY KEY AUTOINCREMENT,\n'
  '    name TEXT NOT NULL,\n'
  '    body TEXT NOT NULL,              -- the plan JSON (same format as engine/examples)\n'
  '    created TEXT NOT NULL,\n'
  '    updated TEXT NOT NULL\n'
  ', baseline_run_id INTEGER, project_id INTEGER)'),
 ('table',
  'project_members',
  'project_members',
  'CREATE TABLE project_members (\n'
  '    project_id INTEGER NOT NULL,\n'
  '    user_id INTEGER NOT NULL,\n'
  '    PRIMARY KEY (project_id, user_id)\n'
  ')'),
 ('table',
  'projects',
  'projects',
  'CREATE TABLE projects (\n'
  '    id INTEGER PRIMARY KEY AUTOINCREMENT,\n'
  '    name TEXT NOT NULL UNIQUE,\n'
  '    created TEXT NOT NULL\n'
  ')'),
 ('table',
  'runs',
  'runs',
  'CREATE TABLE runs (\n'
  '    id INTEGER PRIMARY KEY AUTOINCREMENT,\n'
  '    plan_id INTEGER,\n'
  '    plan_name TEXT NOT NULL,\n'
  '    status TEXT NOT NULL,            -- QUEUED STARTING RUNNING WAITING_APPROVAL PASSED FAILED BLOCKED ERROR\n'
  "    message TEXT NOT NULL DEFAULT '',\n"
  '    created TEXT NOT NULL,\n'
  '    started TEXT,\n'
  '    finished TEXT,\n'
  '    seconds REAL,\n'
  '    folder TEXT,\n'
  "    device TEXT NOT NULL DEFAULT '{}',\n"
  "    steps TEXT NOT NULL DEFAULT '[]',\n"
  '    current_step INTEGER,\n'
  '    approval TEXT                    -- JSON {step, summary, reason} while waiting for a person\n'
  ', diagnosis TEXT, project_id INTEGER, started_by TEXT, test_data TEXT)'),
 ('table',
  'server_secrets',
  'server_secrets',
  'CREATE TABLE server_secrets (\n'
  '    name TEXT PRIMARY KEY,\n'
  '    value TEXT NOT NULL              -- random, made on first use; never shown in the page or the API\n'
  ')'),
 ('table',
  'sessions',
  'sessions',
  'CREATE TABLE sessions (\n'
  '    token_hash TEXT PRIMARY KEY,     -- SHA-256 of the cookie value; the cookie value itself is not stored\n'
  '    user_id INTEGER NOT NULL,\n'
  '    created REAL NOT NULL,\n'
  '    last_seen REAL NOT NULL\n'
  ')'),
 ('table',
  'settings',
  'settings',
  'CREATE TABLE settings (\n    key TEXT PRIMARY KEY,\n    value TEXT NOT NULL\n)'),
 ('table', 'sqlite_sequence', 'sqlite_sequence', 'CREATE TABLE sqlite_sequence(name,seq)'),
 ('table',
  'users',
  'users',
  'CREATE TABLE users (\n'
  '    id INTEGER PRIMARY KEY AUTOINCREMENT,\n'
  '    username TEXT NOT NULL UNIQUE,   -- lower case\n'
  '    display_name TEXT NOT NULL,\n'
  '    password_hash TEXT NOT NULL,     -- scrypt (see auth.py); never the password\n'
  '    role TEXT NOT NULL,              -- viewer tester admin\n'
  '    active INTEGER NOT NULL DEFAULT 1,\n'
  '    failures INTEGER NOT NULL DEFAULT 0,\n'
  '    locked_until REAL NOT NULL DEFAULT 0,\n'
  '    created TEXT NOT NULL,\n'
  '    last_login TEXT\n'
  ')')]

EXPECTED_ROWS = {'ai_usage': [{'id': 1,
               'task': 'plan',
               'provider': 'p',
               'model': 'm',
               'mock': 0,
               'ok': 1,
               'input_tokens': 3,
               'output_tokens': 4,
               'seconds': 0.5,
               'cost_usd': 0.01},
              {'id': 2,
               'task': 'plan',
               'provider': 'p2',
               'model': 'm2',
               'mock': 0,
               'ok': 0,
               'input_tokens': 0,
               'output_tokens': 0,
               'seconds': 0.0,
               'cost_usd': None}],
 'audit': [{'id': 1,
            'username': 'ada',
            'action': 'plan.create',
            'target': 'plan 1',
            'detail': 'x' * 500}],
 'login_attempts': [{'kind': 'client', 'key': 'k2'}, {'kind': 'client', 'key': 'k3'}],
 'plans': [{'id': 1,
            'name': 'Cart 2',
            'body': '{"name": "Cart 2", "platform": "web", "steps": []}',
            'baseline_run_id': 1,
            'project_id': 1}],
 'project_members': [{'project_id': 1, 'user_id': 1}, {'project_id': 2, 'user_id': 1}],
 'projects': [{'id': 1, 'name': 'Default project'}, {'id': 2, 'name': 'Shop'}],
 'runs': [{'id': 1,
           'plan_id': 1,
           'plan_name': 'Cart 2',
           'status': 'PASSED',
           'message': '',
           'seconds': 1.5,
           'folder': 'runs/x',
           'device': '{"name": "fake"}',
           'steps': '[{"number": 1, "status": "PASSED"}]',
           'current_step': None,
           'approval': None,
           'diagnosis': '{"category": "none"}',
           'project_id': 2,
           'started_by': 'ada',
           'test_data': '{"row": 2, "values": {"q": "1"}}'},
          {'id': 2,
           'plan_id': None,
           'plan_name': 'Loose',
           'status': 'QUEUED',
           'message': '',
           'seconds': None,
           'folder': None,
           'device': '{}',
           'steps': '[]',
           'current_step': None,
           'approval': None,
           'diagnosis': None,
           'project_id': 1,
           'started_by': '',
           'test_data': None}],
 'server_secrets': [{'name': 'login_limits'}],
 'sessions': [{'token_hash': 'tttttttttttttttttttttttttttttttttttttttttttttttttttttttttttttttt', 'user_id': 1}],
 'settings': [{'key': 'timeout', 'value': '20'}],
 'users': [{'id': 1,
            'username': 'ada',
            'display_name': 'Ada L',
            'password_hash': 'scrypt$hash',
            'role': 'admin',
            'active': 1,
            'failures': 0,
            'locked_until': 0.0},
           {'id': 2,
            'username': 'bob',
            'display_name': 'Bob',
            'password_hash': 'scrypt$hash2',
            'role': 'tester',
            'active': 1,
            'failures': 0,
            'locked_until': 0.0}]}


if __name__ == "__main__":
    unittest.main()
