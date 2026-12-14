r"""Is the installation that web\setup.ps1 made complete, and does Test Buddy start? For the Windows checks on GitHub
(.github/workflows/windows.yml). With the Python of that installation, from any folder:

    .venv\Scripts\python web\backend\tests\check_windows_setup.py [--python 3.12]

setup.ps1 only warns when the test browser could not be downloaded; here that is an error. Stops at the first problem
with exit code 1. The app runs on a free port with a new, temporary data folder: web\data is never opened, and neither
is a .env file. Nothing is installed and no internet is needed.
"""
import argparse
import json
import os
import re
import socket
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
START_SECONDS = 90


class Problem(Exception):
    pass


def check_python(wanted=None, root=ROOT):
    """This is the Python of the repository's .venv, in the expected version."""
    if Path(sys.prefix).resolve() != (root / ".venv").resolve():
        raise Problem(f"this is the Python of {sys.prefix}, not of {root / '.venv'}")
    version = ".".join(map(str, sys.version_info[:2]))
    if wanted and version != wanted:
        raise Problem(f"the .venv has Python {version}, not {wanted}")
    return f"Python {sys.version.split()[0]} in .venv"


def check_packages():
    r = subprocess.run([sys.executable, "-m", "pip", "check"], capture_output=True, text=True, timeout=120)
    if r.returncode:
        raise Problem(f"pip check: {(r.stdout + r.stderr).strip()}")
    return f"pip check: {r.stdout.strip()}"


def check_browser():
    """Chromium is there, starts and shows a page."""
    from playwright.sync_api import Error, sync_playwright
    try:
        with sync_playwright() as p:
            browser = p.chromium.launch()
            try:
                page = browser.new_page()
                page.set_content("<title>ok</title><button onclick=\"document.title='clicked'\">Go</button>")
                page.click("button")
                if page.title() != "clicked":
                    raise Problem(f"Chromium started, but a click on a page did nothing (title {page.title()!r})")
                return f"Chromium {browser.version} starts and works"
            finally:
                browser.close()
    except Error as e:
        raise Problem(f"Chromium does not start (was its download blocked during setup?): {e}") from None


def check_interface(root=ROOT):
    """The web interface is built; the files its page needs."""
    dist = root / "web" / "frontend" / "dist"
    if not (dist / "index.html").is_file():
        raise Problem(f"the web interface is not built: {dist / 'index.html'} is missing")
    files = re.findall(r'(?:src|href)="(/assets/[^"]+)"', (dist / "index.html").read_text(encoding="utf-8"))
    if not any(f.endswith(".js") for f in files) or not any(f.endswith(".css") for f in files):
        raise Problem(f"the built page has no script or no style sheet: {files}")
    for file in files:
        if not (dist / file.lstrip("/")).is_file():
            raise Problem(f"the built page needs {file}, which is missing")
    return files


def free_port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def get(url):
    try:
        # no proxy: the app is on this computer
        with urllib.request.build_opener(urllib.request.ProxyHandler({})).open(url, timeout=10) as r:
            return r.status, r.headers.get("Content-Type", ""), r.read()
    except urllib.error.HTTPError as e:
        raise Problem(f"the app answered {e.code} for {url}") from None


def check_app(files, command=(sys.executable, "-m", "testbuddy_web"), seconds=START_SECONDS):
    """The app starts with an empty data folder, serves its page, and stops."""
    port = free_port()
    url = f"http://127.0.0.1:{port}"
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
        data, log = Path(tmp) / "data", Path(tmp) / "app.log"
        data.mkdir()
        # started in the temporary folder, and without TB_ settings, so that it reads nobody's .env file or settings
        env = {k: v for k, v in os.environ.items() if not k.upper().startswith("TB_")}
        with open(log, "wb") as out:
            app = subprocess.Popen([*command, "--port", str(port), "--no-open", "--data-dir", str(data)], cwd=tmp,
                                   env=env, stdin=subprocess.DEVNULL, stdout=out, stderr=subprocess.STDOUT)
        try:
            state = wait_for(app, f"{url}/api/auth/state", seconds)
            if state.get("setup_needed") is not True:
                raise Problem(f"the app did not start empty, so it does not use the temporary data folder: {state}")
            if not (data / "testbuddy.db").is_file():
                raise Problem("the app made no database in the temporary data folder")
            for path, kind in [("/", "text/html"), *((f, "javascript" if f.endswith(".js") else "") for f in files)]:
                status, content_type, body = get(url + path)
                if status != 200 or not body or kind not in content_type:
                    raise Problem(f"{path} was not served correctly: {status}, {content_type}, {len(body)} bytes")
        except (Problem, OSError, ValueError) as e:
            raise Problem(f"{e}\nWhat the app printed:\n{log.read_text(encoding='utf-8', errors='replace')}") from None
        finally:
            app.terminate()
            try:
                app.wait(20)
            except subprocess.TimeoutExpired:
                app.kill()
                app.wait(20)
        for _ in range(50):                                      # Windows may need a moment to close it
            if not answers(port):
                return f"Test Buddy starts at {url}, serves its page and {len(files)} files, and stops"
            time.sleep(0.2)
        raise Problem(f"the app was stopped, but something still answers on port {port}")


def wait_for(app, url, seconds):
    end = time.monotonic() + seconds
    while True:
        try:
            return json.loads(get(url)[2])
        except OSError as e:
            if app.poll() is not None:
                raise Problem(f"the app stopped by itself (exit code {app.returncode})") from None
            if time.monotonic() > end:
                raise Problem(f"the app did not answer within {seconds} seconds ({e})") from None
            time.sleep(0.5)


def answers(port):
    with socket.socket() as s:
        s.settimeout(1)
        return s.connect_ex(("127.0.0.1", port)) == 0


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--python", help="the Python version the .venv must have, such as 3.12")
    args = parser.parse_args(argv)
    try:
        print("OK:", check_python(args.python), flush=True)
        print("OK:", check_packages(), flush=True)
        print("OK:", check_browser(), flush=True)
        files = check_interface()
        print("OK: the web interface is built:", ", ".join(files), flush=True)
        print("OK:", check_app(files), flush=True)
    except Problem as e:
        print(f"PROBLEM: {e}", file=sys.stderr, flush=True)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
