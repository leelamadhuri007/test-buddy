"""Run tests with Python's own internet access cut off: only this computer (loopback) can be reached.
Proves that a suite does not depend on the internet; any attempt to go outside makes the run fail and is listed.

From a suite's folder (engine/ or web/backend/):
    python <path to>/offline_guard.py [file pattern, default test*.py]

Only Python code is cut off: browsers that the tests start are separate programs (their tests use local servers).
Their traffic goes through Test Buddy's checking proxy, which runs in Python, so it is cut off too. Google Chrome
(started by Selenium) asks for a few of Google's own addresses by itself, whatever the test does (BROWSER_OWN):
those are refused like everything else and listed, but do not fail the run, because the tests passed without them.
Any other attempt fails the run.
"""
from __future__ import annotations

import ipaddress
import socket
import sys
import unittest

_real_getaddrinfo = socket.getaddrinfo
_real_connect = socket.socket.connect
_real_connect_ex = socket.socket.connect_ex
attempts: list[str] = []
browser_own: list[str] = []
BROWSER_OWN = ("accounts.google.com", "www.google.com")      # Chrome's own sign-in and home checks


def _from_browser_proxy() -> bool:
    """Was this lookup made by Test Buddy's checking proxy on behalf of a browser?"""
    f = sys._getframe(2)
    while f is not None:
        if f.f_code.co_filename.replace("\\", "/").endswith("testbuddy/netpolicy.py") and \
                f.f_code.co_name in ("do_CONNECT", "_forward"):
            return True
        f = f.f_back
    return False


def _local(host) -> bool:
    if isinstance(host, bytes):
        host = host.decode()
    if host in ("localhost", "", None) or str(host).endswith(".localhost"):
        return True
    try:
        return ipaddress.ip_address(str(host).split("%")[0]).is_loopback
    except ValueError:
        return False


def _getaddrinfo(host, *a, **kw):
    if not _local(host):
        name = host.decode() if isinstance(host, bytes) else str(host)
        (browser_own if name in BROWSER_OWN and _from_browser_proxy() else attempts).append(f"name lookup: {host}")
        raise socket.gaierror(socket.EAI_NONAME, f"offline guard: no name lookups outside this computer ({host})")
    return _real_getaddrinfo(host, *a, **kw)


def _outside(sock, address) -> bool:
    return sock.family in (socket.AF_INET, socket.AF_INET6) and not _local(address[0])


def _connect(self, address):
    if _outside(self, address):
        attempts.append(f"connection: {address[0]}")
        raise OSError(f"offline guard: no connections outside this computer ({address[0]})")
    return _real_connect(self, address)


def _connect_ex(self, address):
    if _outside(self, address):
        attempts.append(f"connection: {address[0]}")
        return 111
    return _real_connect_ex(self, address)


def install() -> None:
    socket.getaddrinfo = _getaddrinfo
    socket.socket.connect = _connect
    socket.socket.connect_ex = _connect_ex


def main(pattern: str = "test*.py") -> int:
    install()
    result = unittest.TextTestRunner(verbosity=1).run(unittest.defaultTestLoader.discover("tests", pattern=pattern))
    if browser_own:
        print("\nOFFLINE GUARD: refused the browser's own background requests (not made by the tests):",
              sorted(set(browser_own)), file=sys.stderr)
    if attempts:
        print("\nOFFLINE GUARD: these tests tried to reach outside this computer:", sorted(set(attempts)),
              file=sys.stderr)
    return 0 if result.wasSuccessful() and not attempts else 1


if __name__ == "__main__":
    sys.exit(main(*sys.argv[1:2]))
