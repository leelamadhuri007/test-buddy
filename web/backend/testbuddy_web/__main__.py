"""Start Test Buddy: python -m testbuddy_web [--port 8765] [--no-open]"""
import argparse
import threading
import webbrowser

import uvicorn

from .app import create_app


def main() -> None:
    p = argparse.ArgumentParser(prog="testbuddy_web")
    p.add_argument("--port", type=int, default=8765)
    p.add_argument("--no-open", action="store_true", help="do not open the browser")
    a = p.parse_args()
    from testbuddy.envfile import load_env
    load_env()               # optional .env next to where Test Buddy starts (never committed)
    url = f"http://127.0.0.1:{a.port}"
    print(f"Test Buddy is starting at {url}  (press Ctrl+C to stop)")
    if not a.no_open:
        threading.Timer(1.5, lambda: webbrowser.open(url)).start()
    uvicorn.run(create_app(), host="127.0.0.1", port=a.port, log_level="warning")   # this computer only


if __name__ == "__main__":
    main()
