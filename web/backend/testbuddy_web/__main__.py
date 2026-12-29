"""Start Test Buddy: python -m testbuddy_web [--port 8765] [--no-open]

Locked out? On the computer that runs Test Buddy:  python -m testbuddy_web --reset-password USERNAME
(asks for the new password twice, unlocks the account and ends its sessions).

In a container (docs/docker.md) the first admin is made with  --create-admin USERNAME  inside the container:
the setup page only accepts this computer, and a container's visitors arrive from Docker's network."""
import argparse
import errno
import getpass
import sys
import threading
import webbrowser
from contextlib import closing
from pathlib import Path

UNREACHABLE = "Database operation failed. Check the database configuration and availability, then try again."


def server_options(env=None) -> dict:
    """How the web server treats X-Forwarded-For / X-Forwarded-Proto. Off unless TB_TRUSTED_PROXIES names the
    reverse proxies (IP addresses, comma-separated) that terminate HTTPS in front of Test Buddy. Then, and only for
    connections from those addresses, the client address and https come from the proxy's headers (so HSTS is sent,
    the session cookie is Secure, and login limits count the real client). Without it nobody can fake them: the
    server's own default would trust any program on this computer."""
    import os
    env = os.environ if env is None else env
    trusted = [p.strip() for p in (env.get("TB_TRUSTED_PROXIES") or "").split(",") if p.strip()]
    if not trusted:
        return {"proxy_headers": False, "forwarded_allow_ips": ""}
    return {"proxy_headers": True, "forwarded_allow_ips": ",".join(trusted)}


def _try_lock(f) -> None:
    """Lock an open file for this process, without waiting: OSError when it cannot. The system drops the lock when the
    file is closed or the process ends, also in a crash. Programs started by this one do not inherit it."""
    if sys.platform == "win32":
        import msvcrt
        msvcrt.locking(f.fileno(), msvcrt.LK_NBLCK, 1)
    else:
        import fcntl
        fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)


def lock_data_folder(data_dir: str | Path):
    """One server per data folder, whatever its port: a starting server marks unfinished runs as stopped, which must
    never happen to the runs of a server still working. Returns the open lock file: the lock lasts until it is closed.
    Only the lock counts, not the file, which stays there and is never deleted."""
    from .db import DatabaseProblem
    try:
        Path(data_dir).mkdir(parents=True, exist_ok=True)
        f = open(Path(data_dir) / "server.lock", "ab")
    except OSError as e:
        raise DatabaseProblem(f"the data folder {data_dir} cannot be used ({e.strerror}).") from None
    try:
        _try_lock(f)
    except OSError as e:
        f.close()
        if e.errno in (errno.EACCES, errno.EAGAIN):
            raise DatabaseProblem(f"it is already running with the data folder {data_dir}. Use that one, or stop it "
                                  "first. Nothing was changed. (To run a second one, give it another folder with "
                                  "--data-dir.)") from None
        raise DatabaseProblem(f"the data folder {data_dir} does not support file locks ({e.strerror}), so Test Buddy "
                              "cannot tell whether another one is using it. Use a folder on this computer's own disk "
                              "(--data-dir).") from None
    return f


def reset_password(username: str, data_dir: str | None) -> int:
    from . import auth
    from .app import DEFAULT_DATA
    from .db import open_database
    # released however the command ends: a server can start again on PostgreSQL
    with closing(open_database(data_dir or DEFAULT_DATA)) as db:
        row = db.user_row(auth.clean_username(username) or "")
        if not row:
            names = ', '.join(u['username'] for u in db.list_users()) or 'none'
            print(f"No account called {username}. Accounts: {names}")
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


def create_admin(username: str, data_dir: str | None) -> int:
    """The first account (an admin), made on the server itself: the same rules as the setup page, which refuses
    visitors from elsewhere. Only while there are no accounts."""
    from . import auth
    from .app import DEFAULT_DATA
    from .db import open_database
    # released however the command ends: a server can start again on PostgreSQL
    with closing(open_database(data_dir or DEFAULT_DATA)) as db:
        if db.count_users():
            print("Test Buddy is already set up: log in instead (or use --reset-password). Nothing changed.")
            return 1
        name = auth.clean_username(username)
        if not name:
            print("Username: 2-40 lower-case letters, digits, dots, dashes or underscores. Nothing changed.")
            return 1
        first = getpass.getpass(f"Password for {name}: ")
        if getpass.getpass("Again: ") != first:
            print("The two passwords are different. Nothing changed.")
            return 1
        problem = auth.password_problem(first, name)
        if problem:
            print(problem + " Nothing changed.")
            return 1
        uid = db.create_user(name, name, auth.hash_password(first), "admin")
        db.set_user_projects(uid, [p["id"] for p in db.list_projects()])
        db.add_audit("(command line)", "setup", name, "first admin account, on the server computer")
        print(f"Done: {name} is the first admin and can log in.")
        return 0


def main() -> None:
    p = argparse.ArgumentParser(prog="testbuddy_web")
    p.add_argument("--port", type=int, default=8765)
    p.add_argument("--host", default="127.0.0.1",
                   help="address to listen on (default 127.0.0.1, this computer only; 0.0.0.0 only inside a container)")
    p.add_argument("--no-open", action="store_true", help="do not open the browser")
    p.add_argument("--reset-password", metavar="USERNAME", help="set a new password for an account, then exit")
    p.add_argument("--create-admin", metavar="USERNAME", help="make the first admin account (no accounts yet), then exit")
    p.add_argument("--data-dir", default=None, help="folder for the database, runs and apps (default web/data)")
    a = p.parse_args()
    from testbuddy.envfile import load_env
    # optional .env next to where Test Buddy starts (never committed), read before every command, so --reset-password
    # and --create-admin open the same database as the server
    load_env()
    from .db import DatabaseProblem, DatabaseUnavailable
    # a database that cannot be used: one line saying what to do (no traceback), exit status 2
    command = a.reset_password or a.create_admin
    try:
        if a.reset_password:
            sys.exit(reset_password(a.reset_password, a.data_dir))
        if a.create_admin:
            sys.exit(create_admin(a.create_admin, a.data_dir))
        from .app import DEFAULT_DATA, create_app
        lock = lock_data_folder(a.data_dir or DEFAULT_DATA)       # before the database is opened
        try:
            app = create_app(a.data_dir)              # before the browser opens: it may not start
        except BaseException:
            lock.close()
            raise
    except DatabaseProblem as e:
        # an unreachable server's message names it and quotes the driver: a fixed text instead. The others (a
        # setting or schema refused) are Test Buddy's own words, naming no server.
        problem = UNREACHABLE if isinstance(e, DatabaseUnavailable) else str(e)
        print(f"{'The command stopped' if command else 'Test Buddy cannot start'}: {problem}", file=sys.stderr)
        sys.exit(2)
    import uvicorn
    url = f"http://127.0.0.1:{a.port}"
    print(f"Test Buddy is starting at {url}  (press Ctrl+C to stop)")
    if not a.no_open:
        threading.Timer(1.5, lambda: webbrowser.open(url)).start()
    with lock:
        uvicorn.run(app, host=a.host, port=a.port, log_level="warning",   # default: this computer only
                    **server_options())


if __name__ == "__main__":
    main()
