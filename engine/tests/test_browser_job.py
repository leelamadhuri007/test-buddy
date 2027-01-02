"""Windows: a Selenium session's programs belong to its job object (drivers/selenium_web.py, _Job), so none outlives the
session or Test Buddy, and no other program is touched. Real Chrome and ChromeDriver, on a page of this computer.

Run:  cd engine && python -m unittest discover -s tests -p test_browser_job.py"""
import os
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest import mock

from testbuddy.doctor import selenium_check
from testbuddy.drivers import DriverError, selenium_web
from testbuddy.drivers.selenium_web import SeleniumWebDriver
from testbuddy.locators import parse_locator

ENGINE = Path(__file__).resolve().parents[1]


def processes() -> dict[int, tuple[int, str]]:
    """{pid: (parent, program)} of every process, from Windows itself."""
    import ctypes
    from ctypes import wintypes as w

    class Entry(ctypes.Structure):
        _fields_ = [("size", w.DWORD), ("usage", w.DWORD), ("pid", w.DWORD), ("heap", ctypes.c_size_t),
                    ("module", w.DWORD), ("threads", w.DWORD), ("parent", w.DWORD), ("priority", w.LONG),
                    ("flags", w.DWORD), ("name", ctypes.c_wchar * 260)]
    k = ctypes.WinDLL("kernel32")
    k.CreateToolhelp32Snapshot.restype = w.HANDLE
    for f in (k.Process32FirstW, k.Process32NextW):
        f.argtypes = [w.HANDLE, ctypes.POINTER(Entry)]
    k.CloseHandle.argtypes = [w.HANDLE]
    shot, entry, found = k.CreateToolhelp32Snapshot(2, 0), Entry(), {}
    entry.size = ctypes.sizeof(Entry)
    more = k.Process32FirstW(shot, ctypes.byref(entry))
    while more:
        found[entry.pid] = (entry.parent, entry.name.lower())
        more = k.Process32NextW(shot, ctypes.byref(entry))
    k.CloseHandle(shot)
    return found


def family(pid: int) -> dict[int, str]:
    """The browser and driver programs that this process started, also through others."""
    table, mine = processes(), {pid}
    while more := {p for p, (parent, _) in table.items() if parent in mine} - mine:
        mine |= more
    return {p: table[p][1] for p in mine if p in table and
            table[p][1] in ("chrome.exe", "chromedriver.exe", "chrome-headless-shell.exe", "node.exe")}


def alive(programs: dict[int, str]) -> dict[int, str]:
    table = processes()
    return {p: name for p, name in programs.items() if table.get(p, (0, ""))[1] == name}


def gone(programs: dict[int, str], seconds: float = 60) -> dict[int, str]:
    """What is still there after waiting: {} is what tests want."""
    end = time.monotonic() + seconds
    while (left := alive(programs)) and time.monotonic() < end:
        time.sleep(0.1)
    return left


@unittest.skipUnless(sys.platform == "win32", "job objects are Windows only")
class JobTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        if "Chrome" not in selenium_check()["detail"]:
            raise unittest.SkipTest("Selenium with Chrome is not available")

        class Site(BaseHTTPRequestHandler):
            def do_GET(self):
                self.send_response(200)
                self.send_header("Content-Type", "text/html")
                self.end_headers()
                self.wfile.write(b"<title>x</title><button id=a>A</button>")

            def log_message(self, *a):
                pass
        site = ThreadingHTTPServer(("127.0.0.1", 0), Site)
        threading.Thread(target=site.serve_forever, daemon=True).start()
        cls.addClassCleanup(site.server_close)
        cls.addClassCleanup(site.shutdown)
        cls.url = f"http://127.0.0.1:{site.server_address[1]}/"

    def open(self):
        d = SeleniumWebDriver(self.url)
        self.addCleanup(d.stop)
        d.start()
        mine = family(d._d.service.process.pid)
        self.assertEqual(set(mine.values()), {"chrome.exe", "chromedriver.exe"})
        return d, mine

    def test_closing_one_session_leaves_the_other_and_every_other_chrome_alone(self):
        (one, first), (two, second) = self.open(), self.open()
        profile = tempfile.mkdtemp()                         # someone's own Chrome, started by neither
        own = subprocess.Popen([self.chrome(first), "--headless=new", "--remote-debugging-port=0", f"--user-data-dir={profile}", "about:blank"],
                               stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        self.addCleanup(shutil.rmtree, profile, ignore_errors=True)
        self.addCleanup(own.wait, 20)
        self.addCleanup(own.kill)
        time.sleep(1)
        others = {**second, **family(own.pid)}
        owned = self.owned(one._job)
        self.assertLessEqual(set(first) & set(alive(first)), owned)
        self.assertEqual(owned & set(others), set())         # so it cannot end them
        folder = Path(one._job.folder)
        self.assertTrue(any(folder.iterdir()))               # the temporary profile is in the session's own folder
        one.stop()
        self.assertEqual((gone(first, 0), one.stop_problem, folder.exists()), ({}, "", False))
        # Chrome ends some of its own helpers after starting: the drivers and the browsers themselves must stay
        self.assertIsNone(two._d.service.process.poll())
        self.assertIsNone(own.poll())
        two.tap(parse_locator("id=a"), 5)                    # and it still works
        two.stop()
        self.assertEqual(gone(second, 0), {})
        self.assertIsNone(own.poll())

    @staticmethod
    def owned(job) -> set[int]:
        now = job._programs()
        job._k.QueryInformationJobObject(job._h, 3, job._c.byref(now), job._c.sizeof(now), None)
        return set(now.ids[:now.count])

    @staticmethod
    def chrome(programs) -> str:
        table = processes()                                  # the browser itself: its helpers may end at any time
        pid = next(p for p, name in programs.items() if name == "chrome.exe" and p in table
                   and programs.get(table[p][0]) == "chromedriver.exe")
        out = subprocess.run(["powershell", "-NoProfile", "-Command", f"(Get-Process -Id {pid}).Path"],
                             capture_output=True, text=True, timeout=60).stdout.strip()
        return out

    def test_a_dead_chromedriver_does_not_leave_its_browser(self):
        d, mine = self.open()                                # what Ctrl+C did before
        d._d.service.process.kill()
        d._d.service.process.wait(10)
        self.assertIn("chrome.exe", alive(mine).values())    # Chrome itself does not notice
        with mock.patch.object(d._d, "quit") as asked:       # it would wait long for the dead program, then report success
            d.stop()
        asked.assert_not_called()
        self.assertEqual((gone(mine, 0), d.stop_problem), ({}, ""))

    def test_a_browser_that_windows_does_not_confirm_closed_is_said(self):
        for left in (3, None):                               # still there, or Windows gives no answer
            with self.subTest(left):
                job = selenium_web._Job()
                d = SeleniumWebDriver(self.url)
                d._job = job
                with mock.patch.object(job, "_active", return_value=left), \
                        mock.patch.object(job, "close", lambda: selenium_web._Job.close(job, 0.1)):
                    d.stop()
                self.assertIn("may still be open", d.stop_problem)

    def test_the_driver_program_runs_only_once_the_job_owns_it(self):
        own, seen = selenium_web._Job._own, []

        def look(job, process):
            time.sleep(1)                                    # time enough for a program that runs
            with self.assertRaises(OSError):
                __import__("socket").create_connection(("127.0.0.1", seen_port[0]), 0.3)
            seen.append((job._active(), family(process.pid)))
            own(job, process)
            seen.append(job._active())
        seen_port, start = [], __import__("selenium.webdriver.common.service", fromlist=["Service"]).Service.start

        def remember(service):
            seen_port.append(service.port)
            start(service)
        with mock.patch.object(selenium_web._Job, "_own", look), \
                mock.patch("selenium.webdriver.common.service.Service.start", remember):
            self.open()
        self.assertEqual(seen[0][0], 0)                      # not owned yet: suspended, with no child
        self.assertEqual(list(seen[0][1].values()), ["chromedriver.exe"])
        self.assertGreaterEqual(seen[1], 1)

    def test_when_windows_refuses_nothing_is_started(self):
        started, popen = [], subprocess.Popen

        def remember(*a, **k):
            p = popen(*a, **k)
            if "chromedriver" in str(a[0]).lower() and "--port" in str(a[0]):
                started.append(p)
            return p
        real = selenium_web._Job.__init__
        for refused in ("AssignProcessToJobObject", "CreateJobObjectW", "SetInformationJobObject", "resume"):
            def init(job):
                import ctypes
                load = ctypes.WinDLL

                def dll(name, **k):
                    lib = load(name, **k)
                    if name == "kernel32" and refused != "resume":
                        setattr(lib, refused, mock.Mock(return_value=0))
                    elif name == "ntdll" and refused == "resume":
                        lib.NtResumeProcess = mock.Mock(return_value=-1)
                    return lib
                with mock.patch("ctypes.WinDLL", dll):
                    real(job)
            with self.subTest(refused), mock.patch.object(selenium_web._Job, "__init__", init), \
                    mock.patch("subprocess.Popen", remember):
                started.clear()
                d = SeleniumWebDriver(self.url)
                with self.assertRaises(DriverError) as e:
                    d.start()
                self.assertIn("The browser was not started: Windows did not let", str(e.exception))
                self.assertEqual(len(started), refused in ("AssignProcessToJobObject", "resume"))
                self.assertTrue(all(p.poll() is not None for p in started))
                self.assertEqual((d._d, d._job, d._proxy, d.stop_problem), (None, None, None, ""))

    def test_test_buddy_ending_by_force_ends_its_browser(self):
        code = ("import sys, time; from testbuddy.drivers.selenium_web import SeleniumWebDriver as S\n"
                "d = S(sys.argv[1]); d.start(); print(d._d.service.process.pid, flush=True); time.sleep(120)")
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:      # a killed program cannot tidy up
            p = subprocess.Popen([sys.executable, "-c", code, self.url], cwd=ENGINE, stdout=subprocess.PIPE, text=True,
                                 env={**os.environ, "TEMP": tmp, "TMP": tmp})
            self.addCleanup(p.stdout.close)
            self.addCleanup(p.kill)
            mine = family(int(p.stdout.readline()))
            self.assertEqual(set(mine.values()), {"chrome.exe", "chromedriver.exe"})
            subprocess.run(["taskkill", "/F", "/PID", str(self.owner(mine))], capture_output=True, timeout=30)   # not /T
            self.assertEqual(gone(mine), {})

    @staticmethod
    def owner(mine) -> int:
        """The Python that started the driver: .venv's python.exe is only its launcher."""
        driver = next(p for p, name in mine.items() if name == "chromedriver.exe")
        return processes()[driver][0]


if __name__ == "__main__":
    unittest.main()
