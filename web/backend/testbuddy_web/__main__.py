"""Start Test Buddy: python -m testbuddy_web [--port 8765] [--no-open]

Locked out? On the computer that runs Test Buddy:  python -m testbuddy_web --reset-password USERNAME
(asks for the new password twice, unlocks the account and ends its sessions)."""
import argparse
import getpass
import sys
import threading
import webbrowser
from pathlib import Path


def reset_password(username: str, data_dir: str | None) -> int:
    from . import auth
    from .app import DEFAULT_DATA
    from .db import Database
    db = Database(Path(data_dir or DEFAULT_DATA) / "testbuddy.db")
    row = db.user_row(auth.clean_username(username) or "")
    if not row:
        print(f"No account called {username}. Accounts: {', '.join(u['username'] for u in db.list_users()) or 'none'}")
        return 1
    first = getpass.getpass(f"New password for {row['username']}: ")
    if getpass.getpass("Again: ") != first:
        print("The two passwords are different. Nothing changed.")
        return 1
    problem = auth.password_problem(first, row["username"])
    if problem:
        print(problem + " Nothing changed.")
        return 1
    db.update_user(row["id"], password_hash=auth.hash_password(first), failures=0, locked_until=0, active=1)
    db.delete_user_sessions(row["id"])
    db.add_audit("(command line)", "user.reset_password", row["username"], "on the server computer")
    print(f"Done: {row['username']} can log in with the new password.")
    return 0


def main() -> None:
    p = argparse.ArgumentParser(prog="testbuddy_web")
    p.add_argument("--port", type=int, default=8765)
    p.add_argument("--no-open", action="store_true", help="do not open the browser")
    p.add_argument("--reset-password", metavar="USERNAME", help="set a new password for an account, then exit")
    p.add_argument("--data-dir", default=None, help=argparse.SUPPRESS)
    a = p.parse_args()
    if a.reset_password:
        sys.exit(reset_password(a.reset_password, a.data_dir))
    import uvicorn

    from testbuddy.envfile import load_env

    from .app import create_app
    load_env()               # optional .env next to where Test Buddy starts (never committed)
    url = f"http://127.0.0.1:{a.port}"
    print(f"Test Buddy is starting at {url}  (press Ctrl+C to stop)")
    if not a.no_open:
        threading.Timer(1.5, lambda: webbrowser.open(url)).start()
    uvicorn.run(create_app(a.data_dir), host="127.0.0.1", port=a.port, log_level="warning")   # this computer only


if __name__ == "__main__":
    main()
