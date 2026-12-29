r"""PostgreSQL storage (E5.2 M2b-2) against a real PostgreSQL server. Not part of the normal test run (the file name
does not start with "test"); CI runs it in the tests-postgres job, with Python's internet access cut off, and fails if
any test is skipped or missing. Run it yourself against a throwaway database on this computer:

    cd web/backend
    TB_TEST_POSTGRES_URL=postgresql://user:password@127.0.0.1:5432/database python -m unittest -v postgres_tests

Every test works in its own new schema, dropped afterwards. Without TB_TEST_POSTGRES_URL, or with a server that is not
on this computer, every test fails: none is skipped. The offline guard sees Python's own connections only: psycopg
connects through libpq (C code), so the tests also refuse a database address that is not on this computer."""
from __future__ import annotations

import io
import logging
import multiprocessing
import os
import secrets
import socket
import sys
import tempfile
import threading
import time
import traceback
import unittest
from contextlib import contextmanager, redirect_stderr, redirect_stdout
from pathlib import Path
from unittest import mock
from urllib.parse import quote, urlencode, urlsplit, urlunsplit

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import psycopg  # noqa: E402
from psycopg.rows import dict_row  # noqa: E402

from fastapi.testclient import TestClient  # noqa: E402

from testbuddy.drivers.fake import FakeDriver  # noqa: E402
from testbuddy_web import __main__ as cli, accounts  # noqa: E402
from testbuddy_web import db as dbmod  # noqa: E402
from testbuddy_web.db import Database, DatabaseProblem, DatabaseUnavailable  # noqa: E402
from testbuddy_web.postgres import TABLES, InstanceRefused, PostgresBackend, SchemaRefused  # noqa: E402
from test_api import GOOD, SHOP, fake_doctor, logged_in  # noqa: E402
from test_db_backend import EXPECTED_ROWS, VARYING, scenario  # noqa: E402

BASE = os.environ.get("TB_TEST_POSTGRES_URL", "")
TOKEN = "t" * 64
READ_TIMES = VARYING | {"last_run", "changed"}          # times in what the database layer returns


def in_schema(schema: str, url: str = "", *settings: str) -> str:
    """The address, with every connection working in this schema (and any other server settings)."""
    url = url or BASE
    options = " ".join(f"-c {s}" for s in (f"search_path={schema}", *settings))
    return url + ("&" if "?" in url else "?") + urlencode({"options": options}, quote_via=quote)


def with_login(url: str, password: str | None = None, port: int | None = None) -> str:
    """The address with another password and/or port (host 127.0.0.1)."""
    p = urlsplit(url)
    login = f"{p.username}:{password if password is not None else p.password}"
    return urlunsplit((p.scheme, f"{login}@{p.hostname if port is None else '127.0.0.1'}:{port or p.port or 5432}",
                       p.path, p.query, p.fragment))


def guarded() -> bool:
    """Is Python's internet access cut off in this process (engine/tests/offline_guard.py)?"""
    return getattr(socket.getaddrinfo, "__name__", "") == "_getaddrinfo"


def strip_times(value):
    if isinstance(value, dict):
        return {k: strip_times(v) for k, v in value.items() if k not in READ_TIMES}
    if isinstance(value, (list, tuple)):
        return [strip_times(v) for v in value]
    return value


def reads(db: Database) -> dict:
    """Everything the database layer reads back after scenario(), without times."""
    return strip_times({
        "plans": db.list_plans(), "plans in 1": db.list_plans(1), "plan": db.get_plan(1), "flaky": db.flaky(1),
        "runs": db.list_runs(), "runs filtered": db.list_runs(plan_id=1, project_id=2), "run": db.get_run(1),
        "analytics": db.analytics_records(None, "2000"), "analytics in 2": db.analytics_records(2, "2000"),
        "users": db.list_users(), "user row": db.user_row("ada"), "projects": db.list_projects(),
        "members": db.user_project_ids(1), "audit": db.list_audit(), "ai usage": db.ai_usage_totals(),
        "settings": db.settings(), "session": db.session_user(TOKEN, 900, 3600),
        "counts": [db.count_users(), db.count_admins(), db.first_project_id(), db.login_attempt_rows()]})


class _Slow:
    """A connection whose every statement takes 20 ms longer: work from two processes overlaps for sure."""

    def __init__(self, c):
        self._c = c

    def execute(self, sql, args=()):
        result = self._c.execute(sql, args)
        time.sleep(0.02)
        return result

    def executemany(self, sql, seq):
        result = self._c.executemany(sql, seq)
        time.sleep(0.02)
        return result


class SlowBackend(PostgresBackend):
    @contextmanager
    def connect(self):
        with super().connect() as c:
            yield _Slow(c)


class SharedBackend(PostgresBackend):
    """Several servers on one database at the same moment, which the single-instance lock now refuses: for the tests of
    the locks underneath it (schema set-up, login checks, the server secret). The production code has no such switch."""

    def claim_instance(self):
        pass


class SharedSlowBackend(SharedBackend, SlowBackend):
    pass


class UnlockedBackend(SharedBackend):
    """Control only: omit the shared login lock and synchronise after both workers have read the old limits."""

    def write_transaction(self):
        return self.connect()

    def insert(self, c, sql, args):
        if sql.startswith("INSERT INTO login_attempts"):
            # Both transactions have checked the limits already; neither may write until the other reaches here.
            self.before_login_insert.wait(60)
        return super().insert(c, sql, args)


BACKENDS = {"plain": PostgresBackend, "slow": SlowBackend, "shared": SharedBackend, "shared-slow": SharedSlowBackend,
            "unlocked": UnlockedBackend}


def _guard(on: bool) -> None:
    if on:                      # a spawned process starts without the parent's guard
        import offline_guard
        offline_guard.install()


def _open_worker(url, path, kind, barrier, results, guard):
    """A separate process: opens the database at the same moment as the others."""
    _guard(guard)
    try:
        backend = BACKENDS[kind](url)
        try:
            barrier.wait(60)
            Database(path, backend=backend)
            results.put("ok")
        finally:
            backend.close()
    except Exception as e:
        results.put(f"{type(e).__name__}: {e}")


def _login_worker(url, path, kind, user_id, attempts, barrier, results, guard):
    """A separate process (another server): wrong-password attempts for the same account, at the same moment as the
    others. Puts how many were let through to the password check."""
    _guard(guard)
    try:
        backend = BACKENDS[kind](url)
        try:
            db = Database(path, backend=backend)
            if kind == "unlocked":
                backend.before_login_insert = barrier   # reuse the process barrier for the forced interleaving
            barrier.wait(60)
            results.put(sum(1 for _ in range(attempts)
                            if db.reserve_login(user_id, [("name", "race", 5)], time.time(), 900.0, 5, 900.0)[0] == 0))
        finally:
            backend.close()
    except Exception as e:
        results.put(f"{type(e).__name__}: {e}")


def _instance_worker(url, path, hold, barrier, results, guard):
    """A separate process (a server): opens the database at the same moment as the others and keeps it `hold`
    seconds."""
    _guard(guard)
    try:
        backend = PostgresBackend(url)
        try:
            barrier.wait(60)
            Database(path, backend=backend)
            results.put("ok")
            time.sleep(hold)
        finally:
            backend.close()
    except Exception as e:
        results.put(type(e).__name__)


def _holding_worker(url, path, ready, guard):
    """A separate process (a server) that opens the database and keeps it until it is killed."""
    _guard(guard)
    db = Database(path, backend=PostgresBackend(url))
    ready.set()
    time.sleep(600)


@contextmanager
def captured_logs():
    """Everything logged meanwhile, at every level (psycopg's and its pool's own messages too)."""
    stream = io.StringIO()
    handler = logging.StreamHandler(stream)
    root, old = logging.getLogger(), logging.getLogger().level
    root.addHandler(handler)
    root.setLevel(logging.DEBUG)
    try:
        yield stream
    finally:
        root.removeHandler(handler)
        root.setLevel(old)


class Proxy:
    """A relay on this computer between the backend and PostgreSQL: stopping it is PostgreSQL going away."""

    def __init__(self, host: str, port: int):
        self.target, self.port, self.open, self.server = (host, port), 0, [], None

    def start(self) -> None:
        server = socket.socket()
        server.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        server.bind(("127.0.0.1", self.port))
        server.listen(16)
        server.settimeout(0.2)
        self.server, self.port = server, server.getsockname()[1]
        threading.Thread(target=self._accept, args=(server,), daemon=True).start()

    def _accept(self, server) -> None:
        while self.server is server:
            try:
                client, _ = server.accept()
            except socket.timeout:
                continue
            except OSError:
                return
            client.settimeout(None)
            upstream = socket.create_connection(self.target)
            self.open += [client, upstream]
            for a, b in ((client, upstream), (upstream, client)):
                threading.Thread(target=self._pipe, args=(a, b), daemon=True).start()

    @staticmethod
    def _pipe(a, b) -> None:
        try:
            while data := a.recv(65536):
                b.sendall(data)
        except OSError:
            pass
        for s in (a, b):
            try:
                s.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass

    def drop(self) -> None:
        """Cut every open connection (the relay still accepts new ones)."""
        for s in self.open:
            try:
                s.shutdown(socket.SHUT_RDWR)
                s.close()
            except OSError:
                pass
        self.open = []

    def stop(self) -> None:
        if self.server:
            self.server.close()
            self.server = None
        self.drop()


class PgCase(unittest.TestCase):
    def setUp(self):
        if not BASE:
            self.fail("TB_TEST_POSTGRES_URL is not set: these tests need a PostgreSQL server (see the top of this "
                      "file).")
        if urlsplit(BASE).hostname not in ("127.0.0.1", "localhost", "::1"):
            self.fail("TB_TEST_POSTGRES_URL must name a server on this computer (127.0.0.1).")
        self.password = urlsplit(BASE).password or ""
        self.schema = "tb_" + secrets.token_hex(6)
        self.admin = psycopg.connect(BASE, autocommit=True)
        self.addCleanup(self.admin.close)
        self.admin.execute(f'CREATE SCHEMA "{self.schema}"')
        self.addCleanup(self.admin.execute, f'DROP SCHEMA "{self.schema}" CASCADE')
        self.url = in_schema(self.schema)
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name) / "testbuddy.db"            # only its folder is made: the data is in PostgreSQL

    def backend(self, url: str = "", kind: str = "plain", **options) -> PostgresBackend:
        b = BACKENDS[kind](url or self.url, **options)
        self.addCleanup(b.close)
        return b

    def database(self, url: str = "", **options) -> Database:
        return Database(self.path, backend=self.backend(url, **options))

    def sql(self, statement: str, args=(), dicts=False) -> list:
        """A statement in this test's schema, outside Test Buddy."""
        with self.admin.cursor(row_factory=dict_row if dicts else psycopg.rows.tuple_row) as cur:
            cur.execute(f'SET search_path TO "{self.schema}"')
            cur.execute(statement, args)
            return cur.fetchall() if cur.description else []

    def snapshot(self) -> dict:
        """Everything in the schema: tables, columns, constraints, indexes, sequences and every row with its xmin (the
        transaction that last wrote it: rewriting a row with the same values changes it)."""
        s = (self.schema,)
        out = {
            "relations": self.sql("SELECT c.relname, c.relkind FROM pg_class c JOIN pg_namespace n ON n.oid = "
                                  "c.relnamespace WHERE n.nspname = %s ORDER BY 1", s),
            "columns": self.sql("SELECT table_name, column_name, data_type, is_nullable, column_default, is_identity "
                                "FROM information_schema.columns WHERE table_schema = %s "
                                "ORDER BY table_name, ordinal_position", s),
            "constraints": self.sql("SELECT r.relname, c.conname, pg_get_constraintdef(c.oid) FROM pg_constraint c "
                                    "JOIN pg_class r ON r.oid = c.conrelid JOIN pg_namespace n ON n.oid = "
                                    "c.connamespace WHERE n.nspname = %s ORDER BY 1, 2", s),
            "indexes": self.sql("SELECT tablename, indexname, indexdef FROM pg_indexes WHERE schemaname = %s "
                                "ORDER BY 1, 2", s),
            "sequences": self.sql("SELECT sequencename, last_value FROM pg_sequences WHERE schemaname = %s ORDER BY 1",
                                  s),
        }
        for (table,) in self.sql("SELECT tablename FROM pg_tables WHERE schemaname = %s ORDER BY 1", s):
            out["rows of " + table] = sorted(map(repr, self.sql(f'SELECT xmin::text, * FROM "{table}"')))
        return out

    def processes(self, target, *args, count: int = 2) -> list:
        """Runs target in `count` separate processes (spawned: each its own Python and its own connections), started
        together through a barrier. Their results, in the order they finished."""
        ctx = multiprocessing.get_context("spawn")
        barrier, results = ctx.Barrier(count), ctx.Queue()
        procs = [ctx.Process(target=target, args=(*args, barrier, results, guarded())) for _ in range(count)]
        for p in procs:
            p.start()
        got = [results.get(timeout=300) for _ in procs]
        for p in procs:
            p.join(60)
            self.assertEqual(p.exitcode, 0)
        self.assertEqual(len({p.pid for p in procs} | {os.getpid()}), count + 1)    # really other processes
        return got

    def assert_hidden(self, text: str, what: str, *secrets_: str) -> None:
        """No password in the text (the failure message does not repeat it)."""
        for secret in secrets_ or (self.password,):
            self.assertTrue(secret, "nothing to look for")
            self.assertFalse(secret in text, f"a password appears in {what}")

    def assert_no_details(self, text: str) -> None:
        """No address, port, database, user or schema: the single-instance refusal says only that it is in use."""
        p = urlsplit(BASE)
        for detail in ("127.0.0.1", "localhost", str(p.port or 5432), p.path.strip("/"), p.username, self.schema):
            if detail:
                self.assertNotIn(detail, text)

    def assert_error_hidden(self, error: BaseException, *secrets_: str) -> None:
        self.assertIsNone(error.__cause__)
        self.assertIsNone(error.__context__)                  # libpq's original message is not kept either
        for what, text in (("the message", str(error)), ("repr", repr(error)),
                           ("the traceback", "".join(traceback.format_exception(error)))):
            self.assert_hidden(text, what, *secrets_)


class SchemaTests(PgCase):
    """Setting up the schema: the version is read before anything is written; only a new database gets tables."""

    def test_a_new_database_gets_every_table_and_schema_version_1(self):
        db = self.database()
        names = {r[0] for r in self.snapshot()["relations"]}
        self.assertLessEqual(set(TABLES) | {"schema_version", "login_attempts_by_key"}, names)
        self.assertEqual(self.sql("SELECT version FROM schema_version"), [(1,)])
        self.assertEqual(self.sql("SELECT id, name FROM projects"), [(1, "Default project")])
        self.assertEqual(db.first_project_id(), 1)

    def test_two_processes_setting_up_a_new_database_at_the_same_moment(self):
        self.assertEqual(self.processes(_open_worker, self.url, self.path, "shared-slow"), ["ok", "ok"])
        self.assertEqual(self.sql("SELECT version FROM schema_version"), [(1,)])
        self.assertEqual(self.sql("SELECT name FROM projects"), [("Default project",)])
        self.assertLessEqual(set(TABLES), {r[0] for r in self.snapshot()["relations"]})

    def test_opening_again_changes_nothing(self):
        db = self.database()
        db.create_plan({"name": "Cart", "platform": "web", "steps": []})
        db.create_user("ada", "Ada", "h", "admin")
        before = self.snapshot()
        db.close()
        self.database()
        self.assertEqual(self.snapshot(), before)

    def make_newer(self) -> None:
        """A database as a later Test Buddy (schema 2) might leave it: a table gone, a new table and column, no
        projects, a plan without a project and a run in progress. An older version must change none of it."""
        self.database().close()
        for statement in ("UPDATE schema_version SET version = 2",
                          "DROP TABLE login_attempts",
                          "CREATE TABLE future_feature (id INTEGER PRIMARY KEY, note TEXT)",
                          "INSERT INTO future_feature VALUES (1, 'kept')",
                          "ALTER TABLE runs ADD COLUMN future_col TEXT",
                          "DELETE FROM projects",
                          "INSERT INTO plans (name, body, created, updated) VALUES ('p', '{}', 'x', 'x')",
                          "INSERT INTO runs (plan_name, status, created) VALUES ('r', 'RUNNING', 'x')"):
            self.sql(statement)

    def assert_untouched_newer(self) -> None:
        self.assertNotIn("login_attempts", {r[0] for r in self.snapshot()["relations"]})   # not made again
        self.assertEqual(self.sql("SELECT count(*) FROM projects"), [(0,)])                  # no Default project
        self.assertEqual(self.sql("SELECT project_id FROM plans"), [(None,)])               # not moved
        self.assertEqual(self.sql("SELECT status FROM runs"), [("RUNNING",)])               # not marked ERROR
        self.assertEqual(self.sql("SELECT note FROM future_feature"), [("kept",)])
        self.assertEqual(self.sql("SELECT version FROM schema_version"), [(2,)])

    def test_a_newer_schema_is_refused_and_nothing_is_modified(self):
        self.make_newer()
        before = self.snapshot()
        with self.assertRaises(SchemaRefused) as e:
            self.database()
        self.assertIn("schema 2", str(e.exception))
        self.assertIn("Nothing was changed", str(e.exception))
        self.assertEqual(self.snapshot(), before)
        self.assert_untouched_newer()

    def test_a_newer_schema_is_refused_by_two_processes_at_once(self):
        self.make_newer()
        before = self.snapshot()
        got = sorted(g.split(":")[0] for g in self.processes(_open_worker, self.url, self.path, "plain"))
        # the first to claim the instance lock reads the schema; the other is refused by one of the two locks
        self.assertIn(got, (["InstanceRefused", "SchemaRefused"], ["SchemaRefused", "SchemaRefused"]), got)
        self.assertEqual(self.snapshot(), before)
        self.assert_untouched_newer()

    def test_tables_without_a_schema_version_are_refused(self):
        self.sql("CREATE TABLE users (id INTEGER PRIMARY KEY, username TEXT)")
        self.sql("INSERT INTO users VALUES (1, 'someone')")
        before = self.snapshot()
        with self.assertRaisesRegex(SchemaRefused, "no schema version.*Nothing was changed"):
            self.database()
        self.assertEqual(self.snapshot(), before)

    def test_a_damaged_schema_version_is_refused(self):
        self.database().close()
        for damage in ("DELETE FROM schema_version", "INSERT INTO schema_version VALUES (1), (1)",
                       "UPDATE schema_version SET version = 0"):
            self.sql("DELETE FROM schema_version")
            self.sql("INSERT INTO schema_version VALUES (1)")
            self.sql(damage)
            before = self.snapshot()
            with self.subTest(damage), self.assertRaisesRegex(SchemaRefused, "damaged.*Nothing was changed"):
                self.database()
            self.assertEqual(self.snapshot(), before)

    def test_every_connection_reads_committed_data_with_time_limits(self):
        """READ COMMITTED is what lets a second server, after waiting for the schema lock, see the first one's tables:
        it is set on every connection, even when the server's default is another level."""
        b = self.backend(in_schema(self.schema, BASE, "default_transaction_isolation=serializable"))
        with b.connect() as c:
            got = [c.execute(f"SHOW {name}").fetchone()[0]
                   for name in ("transaction_isolation", "statement_timeout", "lock_timeout")]
        self.assertEqual(got, ["read committed", "30s", "10s"])


class StoredDataTests(PgCase):
    """The same calls store and read back the same as SQLite."""

    def test_the_same_calls_store_the_same_rows_as_sqlite(self):
        scenario(self.database())

        def normal(table, rows):
            leave_out = VARYING | ({"value"} if table == "server_secrets" else set()) | \
                ({"id"} if table == "login_attempts" else set())         # SQLite's rowid is not a column
            return sorted(repr(sorted((k, v) for k, v in r.items() if k not in leave_out)) for r in rows)
        self.maxDiff = None
        for table, want in EXPECTED_ROWS.items():
            self.assertEqual(normal(table, self.sql(f'SELECT * FROM "{table}"', dicts=True)), normal(table, want),
                             table)

    def test_the_same_calls_read_back_the_same_as_sqlite(self):
        with tempfile.TemporaryDirectory() as d:
            sqlite = Database(Path(d) / "testbuddy.db")
            scenario(sqlite)
            want = reads(sqlite)
        pg = self.database()
        scenario(pg)
        self.maxDiff = None
        self.assertEqual(reads(pg), want)
        self.assertTrue(want["flaky"] is False and want["counts"][0] == 2)

    def test_times_keep_full_precision(self):
        """SQLite's REAL is 8 bytes: so is DOUBLE PRECISION (PostgreSQL's REAL would round epoch seconds)."""
        db = self.database()
        t = 1734567890.123456
        uid = db.create_user("ada", "Ada", "h", "admin")
        db.update_user(uid, locked_until=t)
        self.assertEqual(db.user_row("ada")["locked_until"], t)
        db.reserve_login(None, [("client", "k", 5)], t, 900.0, 5, 900.0)
        self.assertEqual(self.sql("SELECT at FROM login_attempts"), [(t,)])

    def test_text_with_a_nul_character_is_refused_and_nothing_stored(self):
        """PostgreSQL cannot store the NUL character (SQLite can). Until PR 3 decides what the app answers (D6): the
        statement fails before anything is written, and the error shows no password."""
        db = self.database()
        with self.assertRaises(psycopg.DataError) as e:
            db.create_plan({"name": "a\x00b", "platform": "web", "steps": []})
        self.assertEqual(db.list_plans(), [])
        self.assert_hidden(str(e.exception) + "".join(traceback.format_exception(e.exception)), "the error")

    def test_a_failed_statement_writes_nothing(self):
        db = self.database()
        with self.assertRaises(psycopg.IntegrityError):
            db.create_user("ada", "Ada", None, "admin")              # password_hash NOT NULL
        self.assertEqual(db.count_users(), 0)
        db.create_user("ada", "Ada", "h", "admin")
        with self.assertRaises(psycopg.IntegrityError):
            db.create_user("ada", "Again", "h", "admin")             # username UNIQUE
        self.assertEqual([u["display_name"] for u in db.list_users()], ["Ada"])
        # unlike SQLite, a failed insert uses up an id: ids may have gaps (nothing relies on them being consecutive)

    def test_server_secret_is_made_once_for_every_server(self):
        first, second = self.database(kind="shared"), self.database(kind="shared")
        got = []
        threads = [threading.Thread(target=lambda db=db: got.append(db.server_secret("login_limits")))
                   for db in (first, second) * 5]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        self.assertEqual(len(set(got)), 1)
        self.assertEqual(len(got[0]), 32)
        self.assertEqual(self.sql("SELECT count(*) FROM server_secrets"), [(1,)])


class LoginLimitTests(PgCase):
    """Wrong-password attempts are counted one at a time across every server that uses the database: the fifth
    failure locks the account, however the attempts arrive."""

    def account(self) -> int:
        return self.database(kind="shared").create_user("ada", "Ada", "h", "admin")

    def assert_counted_five(self):
        self.assertEqual(self.sql("SELECT failures, locked_until > %s FROM users WHERE username = 'ada'",
                                  (time.time(),)), [(5, True)])
        self.assertEqual(self.sql("SELECT count(*) FROM login_attempts"), [(5,)])

    def test_threads_of_two_servers_at_the_same_moment(self):
        uid = self.account()
        servers = (self.database(kind="shared"), self.database(kind="shared"))   # each its own in-process lock
        accepted, start = [], threading.Barrier(20)

        def attempt(db):
            start.wait()
            accepted.append(db.reserve_login(uid, [("name", "race", 5)], time.time(), 900.0, 5, 900.0)[0] == 0)
        threads = [threading.Thread(target=attempt, args=(db,)) for db in servers * 10]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        self.assertEqual(sum(accepted), 5)
        self.assert_counted_five()

    def test_two_server_processes_at_the_same_moment(self):
        uid = self.account()
        got = self.processes(_login_worker, self.url, self.path, "shared-slow", uid, 10)
        self.assertEqual(sum(got), 5, got)
        self.assert_counted_five()

    def test_without_the_lock_two_processes_get_past_the_limit(self):
        """Control: with four attempts used, both processes see the fifth slot as free before either inserts.
        A real process barrier at the read/write boundary makes the bypass deterministic, not sleep-dependent."""
        uid = self.account()
        db = self.database(kind="shared")
        for _ in range(4):
            self.assertEqual(db.reserve_login(uid, [("name", "race", 5)], time.time(), 900.0, 5, 900.0)[0], 0)
        got = self.processes(_login_worker, self.url, self.path, "unlocked", uid, 1)
        self.assertEqual(got, [1, 1], got)
        self.assertEqual(self.sql("SELECT count(*) FROM login_attempts"), [(6,)])

    def test_a_login_check_that_fails_halfway_counts_nothing(self):
        uid = self.account()
        db = self.database(kind="shared")
        with self.assertRaises(psycopg.IntegrityError):
            db.reserve_login(uid, [("name", "k", 5), ("name", None, 5)], 10.0, 900.0, 5, 900.0)   # key NOT NULL
        self.assertEqual(db.login_attempt_rows(), 0)
        self.assertEqual(db.user_row("ada")["failures"], 0)


class OutageTests(PgCase):
    """The database server going away: requests fail closed (nothing served, nothing counted, nothing half-written)
    within the wait, without the password, and work again once it is back, without a restart."""

    def relay(self) -> Proxy:
        p = urlsplit(BASE)
        proxy = Proxy(p.hostname, p.port or 5432)
        proxy.start()
        self.addCleanup(proxy.stop)
        return proxy

    def via(self, proxy: Proxy) -> str:
        return in_schema(self.schema, with_login(BASE, port=proxy.port))

    def test_an_unreachable_server_is_reported_without_the_password(self):
        closed = socket.socket()
        closed.bind(("127.0.0.1", 0))
        port = closed.getsockname()[1]
        closed.close()                                                 # nothing listens there now
        with captured_logs() as logs, self.assertRaises(DatabaseUnavailable) as e:
            PostgresBackend(with_login(BASE, port=port), connect_seconds=3)
        self.assertIn(f"127.0.0.1:{port}/", str(e.exception))
        self.assert_error_hidden(e.exception)
        self.assert_hidden(logs.getvalue(), "the log")

    def test_the_server_going_away_fails_closed_then_recovers(self):
        proxy = self.relay()
        db = self.database(self.via(proxy), wait=2.0)
        uid = db.create_user("ada", "Ada", "h", "admin")
        db.create_session(TOKEN, uid)
        self.assertEqual(db.session_user(TOKEN, 900, 3600)["username"], "ada")
        proxy.stop()
        with captured_logs() as logs:
            started = time.monotonic()
            with self.assertRaises(DatabaseUnavailable) as e:          # the request guard's call: no user, no route
                db.session_user(TOKEN, 900, 3600)
            self.assertLess(time.monotonic() - started, 15)
            self.assert_error_hidden(e.exception)
            with self.assertRaises(DatabaseUnavailable):               # a login is not checked, nothing counted
                db.reserve_login(uid, [("name", "k", 5)], time.time(), 900.0, 5, 900.0)
            proxy.start()
            deadline, user = time.monotonic() + 60, None
            while user is None and time.monotonic() < deadline:
                try:
                    user = db.session_user(TOKEN, 900, 3600)
                except DatabaseUnavailable:
                    time.sleep(0.5)
        self.assertEqual(user and user["username"], "ada")
        self.assertEqual(self.sql("SELECT count(*) FROM login_attempts"), [(0,)])
        self.assert_hidden(logs.getvalue(), "the log")

    def test_a_dropped_connection_is_replaced(self):
        proxy = self.relay()
        db = self.database(self.via(proxy), wait=5.0)
        db.create_project("Before")
        proxy.drop()                                                   # e.g. the server restarted
        self.assertEqual([p["name"] for p in db.list_projects()], ["Before", "Default project"])

    def test_a_connection_lost_in_a_transaction_commits_nothing(self):
        proxy = self.relay()
        b = self.backend(self.via(proxy), wait=5.0)
        Database(self.path, backend=b)
        with self.assertRaises(DatabaseUnavailable) as e:
            with b.connect() as c:
                c.execute("INSERT INTO projects (name, created) VALUES ('Half', 'x')")
                proxy.drop()
                c.execute("SELECT 1")
        self.assert_error_hidden(e.exception)
        self.assertEqual(self.sql("SELECT name FROM projects"), [("Default project",)])

    def test_no_free_connection_within_the_wait(self):
        b = self.backend(max_size=1, wait=1.0)
        Database(self.path, backend=b)
        holding, release = threading.Event(), threading.Event()

        def hold():
            with b.connect():
                holding.set()
                release.wait(30)
        t = threading.Thread(target=hold)
        t.start()
        self.addCleanup(t.join)
        self.addCleanup(release.set)
        holding.wait(30)
        started = time.monotonic()
        with self.assertRaises(DatabaseUnavailable):
            with b.connect():
                pass
        self.assertLess(time.monotonic() - started, 5)
        release.set()
        t.join(30)
        with b.connect() as c:
            self.assertEqual(c.execute("SELECT 1").fetchone()[0], 1)


class CredentialTests(PgCase):
    """The database address may hold a password: no message, traceback, repr or log line shows it."""

    def test_a_malformed_address_never_shows_the_password(self):
        """libpq's own message quotes a bad %-escape, password included: it is replaced before any connection."""
        for url, secret in (("postgresql://ada:s3cret%zz@127.0.0.1:5432/tb", "s3cret"),
                            ("postgresql://ada@127.0.0.1:5432/tb?bogus=s3cret", "s3cret")):
            with self.subTest(url.split("@")[1]), captured_logs() as logs, \
                    self.assertRaisesRegex(RuntimeError, "TB_DATABASE_URL is not a valid PostgreSQL address") as e:
                PostgresBackend(url)
            self.assert_error_hidden(e.exception, secret)
            self.assert_hidden(logs.getvalue(), "the log", secret)

    def test_a_wrong_password_is_never_shown(self):
        wrong = "Wr0ng%25" + secrets.token_hex(8)                      # "%25" is "%": both forms are looked for
        with captured_logs() as logs, self.assertRaises(DatabaseUnavailable) as e:
            PostgresBackend(with_login(BASE, password=wrong), connect_seconds=5)
        self.assertIn("127.0.0.1:", str(e.exception))
        self.assert_error_hidden(e.exception, wrong, wrong.replace("%25", "%"))
        self.assert_hidden(logs.getvalue(), "the log", wrong, wrong.replace("%25", "%"))

    def test_messages_name_only_host_port_and_database(self):
        b = self.backend()
        database = urlsplit(BASE).path.strip("/")
        self.assertEqual(b.describe(), f"127.0.0.1:{urlsplit(BASE).port or 5432}/{database}")
        for what, text in (("describe", b.describe()), ("repr", repr(b)), ("the pool's repr", repr(b._pool))):
            self.assert_hidden(text, what)


class InstanceTests(PgCase):
    """One Test Buddy per database schema (E5.2 M2c): a starting server marks every unfinished run ERROR, so a second
    server or a command (--reset-password, --create-admin) is refused while one uses the database, before anything is
    read or written, with a message naming nothing about the server. The lock goes when it closes or its process
    ends."""

    REFUSED = "Another Test Buddy server or command is already using this PostgreSQL database."

    def running(self, db: Database) -> int:
        run = db.create_run(None, "r", [])
        db.update_run(run, status="RUNNING")
        return run

    def test_a_second_server_is_refused_and_changes_nothing(self):
        first = self.database()
        run = self.running(first)
        before = self.snapshot()
        with captured_logs() as logs, self.assertRaises(InstanceRefused) as e:
            self.database()
        self.assertTrue(str(e.exception).startswith(self.REFUSED), str(e.exception))
        self.assertEqual(self.snapshot(), before)
        self.assertEqual(first.get_run(run)["status"], "RUNNING")       # not marked ERROR by the second one
        self.assert_error_hidden(e.exception)
        self.assert_no_details(str(e.exception) + logs.getvalue())
        self.assert_hidden(logs.getvalue(), "the log")

    def test_once_the_first_closes_the_next_one_starts_and_recovers_runs(self):
        first = self.database()
        run = self.running(first)
        first.close()
        db = self.database()
        self.assertEqual(db.get_run(run)["status"], "RUNNING")            # opening it (a command) changes nothing
        db.stop_unfinished_runs()                                         # a starting server
        self.assertEqual(db.get_run(run)["status"], "ERROR")

    def test_two_servers_starting_at_the_same_moment_only_one_runs(self):
        got = self.processes(_instance_worker, self.url, self.path, 3)
        self.assertEqual(sorted(got), ["InstanceRefused", "ok"], got)
        self.database()                                                   # both ended: free again

    def test_a_server_process_that_dies_releases_the_lock(self):
        ctx = multiprocessing.get_context("spawn")
        ready = ctx.Event()
        p = ctx.Process(target=_holding_worker, args=(self.url, self.path, ready, guarded()))
        p.start()
        self.addCleanup(p.join, 30)
        self.addCleanup(p.kill)
        self.assertTrue(ready.wait(120))
        self.assertNotEqual(p.pid, os.getpid())
        with self.assertRaises(InstanceRefused):
            self.database(null_pool=True)
        p.kill()                                                          # no clean shutdown
        p.join(30)
        deadline = time.monotonic() + 30
        while True:
            try:
                self.database(null_pool=True)
                break
            except InstanceRefused:
                self.assertLess(time.monotonic(), deadline, "the lock was not released")
                time.sleep(0.2)

    def test_another_schema_is_another_instance(self):
        other = "tb_" + secrets.token_hex(6)
        self.admin.execute(f'CREATE SCHEMA "{other}"')
        self.addCleanup(self.admin.execute, f'DROP SCHEMA "{other}" CASCADE')
        self.database()
        self.database(in_schema(other))
        with self.assertRaises(InstanceRefused):
            self.database(in_schema(other))

    def command(self, *args: str, passwords=()):
        """python -m testbuddy_web <args> over this test's schema: (exit code, or the error it ended with; output;
        error output). self.asked: how many passwords it asked for."""
        out, err = io.StringIO(), io.StringIO()
        opened = lambda data: Database(self.path, backend=self.backend())        # noqa: E731
        with mock.patch("sys.argv", ["testbuddy_web", *args]), mock.patch("testbuddy.envfile.load_env"), \
                mock.patch("testbuddy_web.db.open_database", opened), \
                mock.patch("getpass.getpass", side_effect=passwords) as asked, redirect_stdout(out), \
                redirect_stderr(err), captured_logs() as logs:
            try:
                cli.main()
                self.fail("the command did not exit")
            except SystemExit as done:
                result = done.code
            except RuntimeError as e:
                result = e
        self.asked = asked.call_count
        self.assert_hidden(out.getvalue() + err.getvalue() + logs.getvalue(), "the output")
        return result, out.getvalue(), err.getvalue()

    def test_a_command_while_a_server_runs_is_refused_before_asking_anything(self):
        server = self.database()
        server.create_user("ada", "Ada", "h", "admin")
        run = self.running(server)
        before = self.snapshot()
        for args in (("--reset-password", "ada"), ("--create-admin", "bob")):
            with self.subTest(args[0]):
                code, out, err = self.command(*args)
                self.assertEqual((code, out), (2, ""))
                self.assertTrue(err.startswith("The command stopped: " + self.REFUSED), err)
                self.assertEqual(err.count("\n"), 1)
                self.assertNotIn("Traceback", err)
                self.assert_no_details(err)
                self.assertEqual(self.asked, 0)
        self.assertEqual(self.snapshot(), before)
        self.assertEqual(server.get_run(run)["status"], "RUNNING")

    def test_a_command_without_a_server_runs_then_releases_the_lock_however_it_ends(self):
        self.database().close()
        good = "a long enough phrase 2026"

        def password(prompt):                                             # asked while the command holds the lock
            with self.assertRaises(InstanceRefused):
                self.database(null_pool=True)
            return good
        for why, args, passwords, want in (
                ("done", ("--create-admin", "ada"), password, 0),
                ("refused by the command", ("--create-admin", "bob"), (), 1),
                ("no such account", ("--reset-password", "nobody"), (), 1),
                ("failed halfway", ("--reset-password", "ada"), RuntimeError("interrupted"), RuntimeError)):
            with self.subTest(why):
                code, _, err = self.command(*args, passwords=passwords)
                if want is RuntimeError:
                    self.assertIsInstance(code, RuntimeError)
                else:
                    self.assertEqual((code, err), (want, ""))
                self.database(null_pool=True).close()                     # released: a server can start
        self.assertEqual([u["username"] for u in self.database().list_users()], ["ada"])


class ActivationTests(PgCase):
    """E5.2 M2d-1: open_database() itself (no stand-in) uses PostgreSQL when TB_DATABASE_URL or TB_DATABASE_URL_FILE
    is set: for the server and both commands, an earlier SQLite file in the data folder refused unless acknowledged
    (and never changed), and the backend closed when start-up fails."""

    def data(self) -> Path:
        return self.path.parent                                 # this test's empty data folder

    def env(self, **extra) -> dict:
        return {"TB_DATABASE_URL": self.url, **extra}

    def connections(self) -> int:
        return self.sql("SELECT count(*) FROM pg_stat_activity WHERE application_name = 'testbuddy' "
                        "AND datname = current_database()")[0][0]

    def test_either_setting_opens_postgresql_with_the_instance_lock(self):
        with tempfile.TemporaryDirectory() as secrets_dir:
            secret = Path(secrets_dir) / "db-url"
            secret.write_text(self.url + "\n")
            for env in (self.env(), {"TB_DATABASE_URL_FILE": str(secret)}):
                with self.subTest(list(env)):
                    db = dbmod.open_database(self.data(), env)
                    self.addCleanup(db.close)
                    self.assertIsInstance(db._b, PostgresBackend)
                    self.assertEqual(self.sql("SELECT version FROM schema_version"), [(1,)])
                    with self.assertRaises(InstanceRefused):
                        dbmod.open_database(self.data(), env)
                    db.close()
        self.assertFalse(self.path.exists())                    # no SQLite file made

    def test_an_existing_sqlite_database_is_refused_unless_acknowledged_and_never_changed(self):
        sqlite = Database(self.path)
        sqlite.create_user("ada", "Ada", "h", "admin")
        before = self.path.read_bytes()
        empty = self.snapshot()
        with captured_logs() as logs, self.assertRaises(DatabaseProblem) as e:
            dbmod.open_database(self.data(), self.env())
        self.assertEqual(str(e.exception), dbmod.EXISTING_SQLITE.format(setting="TB_DATABASE_URL"))
        self.assertEqual(self.snapshot(), empty)                # nothing made in PostgreSQL either
        self.assert_hidden(str(e.exception) + logs.getvalue(), "the message")
        db = dbmod.open_database(self.data(), self.env(TB_POSTGRESQL_ALLOW_EXISTING_SQLITE="true"))
        self.addCleanup(db.close)
        self.assertEqual(db.count_users(), 0)                   # PostgreSQL starts empty: nothing copied
        self.assertEqual(self.path.read_bytes(), before)
        self.assertEqual([u["username"] for u in sqlite.list_users()], ["ada"])

    def test_a_failed_start_up_closes_the_backend(self):
        self.database().close()
        self.sql("UPDATE schema_version SET version = 2")
        before = self.connections()
        with mock.patch.object(PostgresBackend, "close", autospec=True, side_effect=PostgresBackend.close) as closed:
            with self.assertRaises(SchemaRefused):
                dbmod.open_database(self.data(), self.env())
        self.assertEqual(closed.call_count, 1)
        deadline = time.monotonic() + 10                        # PostgreSQL notices a closed connection quickly
        while self.connections() != before and time.monotonic() < deadline:
            time.sleep(0.1)
        self.assertEqual(self.connections(), before)            # no pool or lock connection left open

    def cli(self, *args: str, env: dict, passwords=()) -> tuple:
        """python -m testbuddy_web <args> --data-dir <this test's folder> with these settings: (exit code, stderr)."""
        err = io.StringIO()
        with mock.patch.dict(os.environ, env), mock.patch("testbuddy.envfile.load_env"), \
                mock.patch("sys.argv", ["testbuddy_web", "--no-open", *args, "--data-dir", str(self.data())]), \
                mock.patch("uvicorn.run", side_effect=lambda app, **kw: app.state.db.close()) as run, \
                mock.patch("getpass.getpass", side_effect=passwords) as asked, \
                redirect_stdout(io.StringIO()), redirect_stderr(err), captured_logs() as logs:
            try:
                cli.main()
                code = 0
            except SystemExit as done:
                code = done.code
        self.ran, self.asked = run.called, asked.call_count
        self.assert_hidden(err.getvalue() + logs.getvalue(), "the output")
        return code, err.getvalue()

    def test_the_server_and_both_commands_use_postgresql(self):
        good, new = "a long enough phrase 2026", "another long phrase 2027"
        env = {"TB_DATABASE_URL": self.url, "TB_DATABASE_URL_FILE": ""}
        self.assertEqual(self.cli("--create-admin", "ada", env=env, passwords=[good, good]), (0, ""))
        self.assertEqual(self.cli("--reset-password", "ada", env=env, passwords=[new, new]), (0, ""))
        self.assertEqual(self.sql("SELECT username FROM users"), [("ada",)])
        self.assertEqual(self.cli(env=env), (0, ""))            # the server starts (uvicorn replaced)
        self.assertTrue(self.ran)
        server = dbmod.open_database(self.data(), env)          # one running: the others are refused
        self.addCleanup(server.close)
        for args, prefix in (((), "Test Buddy cannot start"), (("--reset-password", "ada"), "The command stopped")):
            with self.subTest(args):
                code, err = self.cli(*args, env=env)
                self.assertEqual(code, 2)
                self.assertTrue(err.startswith(f"{prefix}: {InstanceTests.REFUSED}"), err)
                self.assertEqual(self.asked, 0)
                self.assert_no_details(err)
        self.assertFalse(self.path.exists())

    def test_an_unreachable_server_stops_the_server_and_both_commands_with_the_fixed_line(self):
        closed = socket.socket()
        closed.bind(("127.0.0.1", 0))
        port = closed.getsockname()[1]
        closed.close()
        env = {"TB_DATABASE_URL": in_schema(self.schema, with_login(BASE, port=port)),
               "TB_DATABASE_URL_FILE": ""}
        for args, prefix in (((), "Test Buddy cannot start"), (("--create-admin", "ada"), "The command stopped"),
                             (("--reset-password", "ada"), "The command stopped")):
            with self.subTest(args):
                self.assertEqual(self.cli(*args, env=env), (2, f"{prefix}: {cli.UNREACHABLE}\n"))
                self.assertFalse(self.ran)
                self.assertEqual(self.asked, 0)
        self.assertFalse(self.path.exists())


class AppTests(PgCase):
    """The web app built over PostgreSQL (its database given here; through open_database: ActivationTests). An outage
    answers 503 with the security headers, never 401 or a bare 500, shows nothing about the server, writes nothing,
    and the same session works once the server is back; NUL is refused (400) as on SQLite."""

    def setUp(self):
        super().setUp()
        accounts._outage_logged["at"] = None

    def app(self, url: str = "", **options):
        from testbuddy_web.app import create_app
        self.db = self.database(url, **options)
        with mock.patch("testbuddy_web.app.open_database", return_value=self.db):
            app = create_app(self.path.parent, driver_factory=lambda plan, s: FakeDriver(SHOP), doctor=fake_doctor)
        self.addCleanup(lambda: [t.join(10) for t in app.state.manager.threads])
        return app

    relay, via = OutageTests.relay, OutageTests.via

    def assert_unavailable(self, r, *secrets_: str) -> None:
        self.assertEqual(r.status_code, 503, r.text)
        self.assertEqual(r.json(), {"detail": accounts.UNAVAILABLE})
        self.assertEqual(r.headers["retry-after"], "30")
        for name in ("x-content-type-options", "x-frame-options", "content-security-policy", "cache-control"):
            self.assertIn(name, r.headers)
        shown = r.text + str(r.headers)
        for text in ("127.0.0.1", self.schema, "psycopg", *secrets_):
            self.assertNotIn(text, shown)
        self.assert_hidden(shown, "the answer")

    def test_qa_regressions_on_postgres(self):
        app = self.app()
        c = logged_in(app)
        for endpoint in ("/api/plans/validate", "/api/plans"):
            r = c.post(endpoint, json={"plan": dict(GOOD, name={"text": "invalid"})})
            self.assertEqual(r.status_code, 422, r.text)
        plan = c.post("/api/plans", json={"plan": dict(GOOD, data=[{"label": "sample"}])})
        self.assertEqual(plan.status_code, 201, plan.text)
        pid = plan.json()["id"]
        result = c.post(f"/api/plans/{pid}/run")
        self.assertEqual(result.status_code, 202, result.text)
        for t in app.state.manager.threads:
            t.join(10)
            self.assertFalse(t.is_alive())
        run = self.db.get_run(result.json()["run_id"])
        self.assertEqual(run["status"], "PASSED")
        self.assertEqual(run["test_data"]["values"], {"label": "sample"})
        self.assertFalse(app.state.manager.busy())

        project = self.db.first_project_id()
        other = self.db.create_project("Other project")
        # 501 completed in this project; 500 more records are active, and another project has one error.
        with self.db._b.connect() as conn:
            conn.executemany("INSERT INTO runs (project_id, plan_name, status, created) VALUES (?,?,?,?)",
                             [(project, "seed", s, dbmod.now()) for s in
                              ["PASSED"] * 490 + ["FAILED"] * 10 + ["QUEUED"] * 500] +
                             [(other, "other", "ERROR", dbmod.now())])
        s = c.get("/api/summary").json()
        self.assertEqual(s["runs"], 501)
        self.assertEqual(s["by_status"], {"PASSED": 491, "FAILED": 10, "BLOCKED": 0, "ERROR": 0})
        self.assertEqual((s["pass_rate"], s["recent_count"]), (50, 20))
        self.assertEqual(s["recent"][0]["status"], "QUEUED")
        self.assertEqual(c.get("/api/summary", headers={"X-Project": str(other)}).json()["runs"], 1)

    def test_a_request_while_the_server_is_away_answers_503_then_works_again(self):
        proxy = self.relay()
        c = logged_in(self.app(self.via(proxy), wait=2.0))
        anon = TestClient(c.app, headers={"X-TestBuddy": "1"})
        proxy.stop()
        with captured_logs() as logs:
            started = time.monotonic()
            self.assert_unavailable(c.get("/api/plans"))              # the guard's session lookup
            self.assertLess(time.monotonic() - started, 15)
            r = anon.post("/api/auth/login", json={"username": "admin", "password": "wrong words 1111"})
            self.assert_unavailable(r)
            self.assertNotIn("set-cookie", r.headers)
            proxy.start()
            deadline, r = time.monotonic() + 60, None
            while time.monotonic() < deadline and (r is None or r.status_code == 503):
                r = c.get("/api/plans")
                time.sleep(0.2)
        self.assertEqual(r.status_code, 200, r.text)                     # the same session, no restart
        self.assertEqual(self.sql("SELECT count(*) FROM login_attempts"), [(0,)])   # the login was not counted
        self.assert_hidden(logs.getvalue(), "the log")
        self.assertIn("answered with 503", logs.getvalue())

    def test_a_connection_lost_during_a_write_request_answers_503_and_writes_nothing(self):
        proxy = self.relay()
        c = logged_in(self.app(self.via(proxy), wait=2.0))
        before = self.snapshot()
        real = self.db._b.connect

        @contextmanager
        def connect():
            with real() as conn:
                execute = conn.execute

                def cut(sql, args=()):
                    if sql.startswith("INSERT INTO plans"):
                        proxy.drop()                                       # lost in the middle of the request
                    return execute(sql, args)
                conn.execute = cut
                yield conn
        with mock.patch.object(self.db._b, "connect", connect):
            self.assert_unavailable(c.post("/api/plans", json={"plan": GOOD}))
        self.assertEqual(self.snapshot(), before)                          # no plan, no audit line
        self.assertEqual(c.post("/api/plans", json={"plan": GOOD}).status_code, 201)

    def test_a_lock_held_too_long_answers_503_not_500(self):
        c = logged_in(self.app(lock_seconds=1.0))
        with psycopg.connect(BASE) as other:                               # holds the plans table, not committed
            other.execute(f'LOCK TABLE "{self.schema}".plans IN ACCESS EXCLUSIVE MODE')
            started = time.monotonic()
            self.assert_unavailable(c.post("/api/plans", json={"plan": GOOD}))
            self.assertLess(time.monotonic() - started, 10)
            other.rollback()
        self.assertEqual(self.sql("SELECT count(*) FROM plans"), [(0,)])
        self.assertEqual(c.post("/api/plans", json={"plan": GOOD}).status_code, 201)

    def test_a_statement_over_the_time_limit_is_unavailable_without_the_drivers_text(self):
        b = self.backend(statement_seconds=1.0)
        with self.assertRaises(DatabaseUnavailable) as e:
            with b.connect() as c:
                c.execute("SELECT pg_sleep(5)")
        self.assertIn("too busy", str(e.exception))
        self.assertNotIn("canceling statement", str(e.exception))          # PostgreSQL's own words are not kept
        self.assert_error_hidden(e.exception)
        with b.connect() as c:                                             # the connection is still usable
            self.assertEqual(c.execute("SELECT 1").fetchone()[0], 1)

    def test_nul_input_is_refused_before_postgresql_sees_it(self):
        c = logged_in(self.app())
        before = self.snapshot()
        for body in ({"plan": {**GOOD, "name": "a\x00b"}}, {"plan": {**GOOD, "steps": [{"action": "type",
                                                                                           "value": "\x00"}]}}):
            r = c.post("/api/plans", json=body)
            self.assertEqual((r.status_code, r.json()), (400, {"detail": accounts.NUL_REFUSED}))
        self.assertEqual(self.snapshot(), before)

    def test_a_nul_in_a_run_message_is_saved_as_a_replacement_character(self):
        db = self.database()
        run_id = db.create_run(None, "nul", [])
        db.update_run(run_id, message="the app said a\x00b")
        self.assertEqual(db.get_run(run_id)["message"], "the app said a\ufffdb")

    def main(self, open_database) -> tuple:
        err = io.StringIO()
        data = tempfile.TemporaryDirectory()                      # never the real web/data
        self.addCleanup(data.cleanup)
        with mock.patch("sys.argv", ["testbuddy_web", "--no-open", "--data-dir", data.name]), \
                mock.patch("testbuddy.envfile.load_env"), \
                mock.patch("uvicorn.run") as run, mock.patch("testbuddy_web.app.open_database", open_database), \
                redirect_stderr(err), captured_logs() as logs:
            with self.assertRaises(SystemExit) as done:
                cli.main()
        self.assertFalse(run.called)
        self.assert_hidden(err.getvalue() + logs.getvalue(), "the output")
        self.assertNotIn("Traceback", err.getvalue())
        self.assertEqual(err.getvalue().count("\n"), 1)                  # one line
        return done.exception.code, err.getvalue()

    def test_a_second_server_stops_with_one_line_and_changes_nothing(self):
        self.database()
        before = self.snapshot()
        code, err = self.main(lambda data: Database(self.path, backend=self.backend()))
        self.assertEqual(code, 2)
        self.assertTrue(err.startswith("Test Buddy cannot start: " + InstanceTests.REFUSED), err)
        self.assert_no_details(err)
        self.assertEqual(self.snapshot(), before)

    def test_startup_with_an_unreachable_or_newer_database_stops_with_one_line(self):
        closed = socket.socket()
        closed.bind(("127.0.0.1", 0))
        port = closed.getsockname()[1]
        closed.close()
        unreachable = in_schema(self.schema, with_login(BASE, port=port))
        code, err = self.main(lambda data: Database(self.path, backend=self.backend(unreachable, connect_seconds=3)))
        self.assertEqual((code, err), (2, f"Test Buddy cannot start: {cli.UNREACHABLE}\n"))
        for text in ("127.0.0.1", str(port), urlsplit(BASE).path.strip("/"), urlsplit(BASE).username, self.schema,
                     "refused", "PostgreSQL"):
            self.assertNotIn(text, err)                                    # no server, no driver text
        self.database().close()                                            # made by this version, then made newer
        self.sql("UPDATE schema_version SET version = 2")
        code, err = self.main(lambda data: self.database())
        self.assertEqual(code, 2)
        self.assertIn("upgraded by a newer Test Buddy (schema 2)", err)


if __name__ == "__main__":
    unittest.main()
