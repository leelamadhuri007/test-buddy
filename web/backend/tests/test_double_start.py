"""One server per data folder: a second start is refused before it touches the first one's runs, whatever its port. The
servers here are real processes (python -m testbuddy_web) on free ports, with temporary data folders.

Run:  cd web/backend && python -m unittest discover -s tests -p test_double_start.py"""
from __future__ import annotations

import errno
import io
import os
import socket
import subprocess
import sys
import tempfile
import time
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest import mock

BACKEND = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(BACKEND))

from testbuddy_web import __main__ as cli  # noqa: E402
from testbuddy_web.db import Database, DatabaseProblem  # noqa: E402

APPROVAL = {"summary": "Pay", "reason": "pays", "target": "Pay"}
PASSWORD = "fresh words 5521"


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def answers(port: int) -> bool:
    try:
        socket.create_connection(("127.0.0.1", port), 0.5).close()
        return True
    except OSError:
        return False


class DoubleStartTests(unittest.TestCase):
    def setUp(self):
        self.data = self.folder()

    def folder(self) -> Path:
        tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(tmp.cleanup)
        return Path(tmp.name)

    def launch(self, data: Path, port: int) -> subprocess.Popen:
        env = {k: v for k, v in os.environ.items() if not k.upper().startswith("TB_")}
        env.update(TB_ENV_FILE=str(self.data / "no.env"), PYTHONIOENCODING="utf-8")         # no .env, no real settings
        p = subprocess.Popen([sys.executable, "-m", "testbuddy_web", "--no-open", "--port", str(port), "--data-dir",
                              str(data)], cwd=BACKEND, env=env, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                             stderr=subprocess.STDOUT, text=True, encoding="utf-8")
        self.addCleanup(self.crash, p)
        return p

    def crash(self, p: subprocess.Popen) -> None:
        """End a server with no clean shutdown, and wait until it is gone: on Windows .venv's python.exe starts the real
        one, which ends just after it (its output closes then)."""
        p.kill()
        if not p.stdout.closed:
            p.communicate(timeout=30)

    def server(self, data: Path) -> tuple[subprocess.Popen, int]:
        """A server that is up."""
        port = free_port()
        p = self.launch(data, port)
        deadline = time.monotonic() + 180
        while not answers(port):
            if p.poll() is not None or time.monotonic() > deadline:
                p.kill()
                self.fail("the server did not start: " + p.stdout.read())
            time.sleep(0.1)
        return p, port

    def unfinished(self, data: Path) -> Database:
        """One run in every unfinished state, as a working server has them."""
        db = Database(data / "testbuddy.db")
        for status in ("QUEUED", "STARTING", "RUNNING", "WAITING_APPROVAL"):
            db.update_run(db.create_run(None, "r", []), status=status, message=status,
                          approval=APPROVAL if status == "WAITING_APPROVAL" else None)
        return db

    def main(self, *args: str, passwords=()) -> tuple[int, str, bool]:
        """python -m testbuddy_web <args> in this process: exit code, stderr, whether it planned to open a browser."""
        err = io.StringIO()
        with mock.patch("sys.argv", ["testbuddy_web", "--data-dir", str(self.data), *args]), \
                mock.patch("testbuddy.envfile.load_env"), mock.patch("uvicorn.run", self.uvicorn_run), \
                mock.patch.dict(os.environ), mock.patch("threading.Timer") as timer, \
                mock.patch("webbrowser.open") as browser, mock.patch("getpass.getpass", side_effect=passwords), \
                redirect_stdout(io.StringIO()), redirect_stderr(err):
            for name in ("TB_DATABASE_URL", "TB_DATABASE_URL_FILE"):
                os.environ.pop(name, None)
            try:
                cli.main()
                code = 0
            except SystemExit as done:
                code = done.code
        return code, err.getvalue(), timer.called or browser.called

    uvicorn_run = mock.Mock()

    def test_a_second_server_is_refused_on_any_port_and_changes_nothing(self):
        first, port = self.server(self.data)
        db = self.unfinished(self.data)
        before = db.list_runs()
        self.assertEqual([r["status"] for r in before], ["WAITING_APPROVAL", "RUNNING", "STARTING", "QUEUED"])
        seconds = {"same port": self.launch(self.data, port), "another port": self.launch(self.data, free_port())}
        for why, second in seconds.items():
            with self.subTest(why):
                out, _ = second.communicate(timeout=180)
                self.assertEqual(second.returncode, 2, out)
                self.assertIn("Test Buddy cannot start: it is already running with the data folder", out)
                self.assertEqual(out.count("\n"), 1, out)                    # one line: no traceback, no "starting at"
                self.assertEqual(db.list_runs(), before)
        self.assertEqual(db.get_run(4)["approval"], APPROVAL)                # Approve and Block are still offered
        self.assertIsNone(first.poll())
        self.assertTrue(answers(port))

    def test_a_refused_start_opens_no_browser_and_no_database(self):
        self.uvicorn_run = mock.Mock()
        with cli.lock_data_folder(self.data), mock.patch("testbuddy_web.app.open_database") as opened:
            code, err, browser = self.main()
        self.assertEqual((code, browser), (2, False), err)
        self.assertIn("already running", err)
        opened.assert_not_called()
        self.uvicorn_run.assert_not_called()

    def test_admin_commands_work_beside_a_server_and_leave_its_runs_alone(self):
        self.server(self.data)
        db = self.unfinished(self.data)
        before = db.list_runs()
        for args, passwords, want in ((("--create-admin", "ada"), [PASSWORD] * 2, 0),
                                      (("--reset-password", "ada"), ["other words 6620"] * 2, 0),
                                      (("--reset-password", "nobody"), [], 1)):
            with self.subTest(args):
                self.assertEqual(self.main(*args, passwords=passwords), (want, "", False))
                self.assertEqual(db.list_runs(), before)
        self.assertEqual([u["username"] for u in db.list_users()], ["ada"])

    def test_after_a_crash_the_next_server_starts_and_marks_the_runs(self):
        first, _ = self.server(self.data)
        db = self.unfinished(self.data)
        self.crash(first)
        self.assertTrue((self.data / "server.lock").exists())                # the file alone stops nobody
        self.server(self.data)
        for run in db.list_runs():
            run = db.get_run(run["id"])
            self.assertEqual((run["status"], run["message"], run["approval"]),
                             ("ERROR", "The server stopped before this run had ended. If it had opened a browser "
                                       "or phone, that may still be in use.", None))

    def test_servers_with_different_data_folders_run_together(self):
        other = self.folder()
        (a, port_a), (b, port_b) = self.server(self.data), self.server(other)
        self.assertEqual((a.poll(), b.poll()), (None, None))
        self.assertTrue(answers(port_a) and answers(port_b))

    def test_the_lock_is_held_while_serving_and_released_afterwards(self):
        def serving(*args, **kwargs):
            with self.assertRaises(DatabaseProblem):
                cli.lock_data_folder(self.data)
        self.uvicorn_run = mock.Mock(side_effect=serving)
        self.assertEqual(self.main("--no-open"), (0, "", False))
        self.uvicorn_run.assert_called_once()
        cli.lock_data_folder(self.data).close()                              # free again

    def test_a_folder_without_file_locks_is_refused_with_its_own_message(self):
        with mock.patch.object(cli, "_try_lock", side_effect=OSError(errno.ENOLCK, "No locks available")):
            code, err, browser = self.main()
        self.assertEqual((code, browser), (2, False))
        self.assertIn("does not support file locks (No locks available)", err)
        self.assertNotIn("already running", err)


if __name__ == "__main__":
    unittest.main()
