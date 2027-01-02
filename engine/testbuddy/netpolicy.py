"""Where tests may send requests and open pages: the network destination policy.

Test plans name addresses (API requests, load tests, web pages). On a server that other people reach, a plan could
point Test Buddy at addresses that only the server can see: the server itself, the company network, or a cloud's
metadata service, which hands out credentials (server-side request forgery). This module decides which addresses
are allowed, and the API driver connects only to an address it checked (so a DNS answer that changes between the
check and the connection cannot slip through), and checks every redirect again.

Two deployments (environment variable TB_DEPLOYMENT):

local (default)   Test Buddy runs on a tester's own computer. This computer (localhost, 127.0.0.1, ::1) and the
                  private network (10.x, 172.16-31.x, 192.168.x, fc00::/7 ...) are allowed, because testing a local
                  or internal test server is normal. Set TB_ALLOW_PRIVATE_NETWORK=0 to refuse the private network
                  (this computer stays allowed).
hosted            Test Buddy is shared on a server. Only public internet addresses are allowed, plus the hosts an
                  administrator lists in TB_ALLOWED_HOSTS.

Always refused, in both modes, whatever TB_ALLOWED_HOSTS says: cloud metadata services (METADATA_ADDRESSES such as
169.254.169.254 and fd00:ec2::254, METADATA_NAMES such as metadata.google.internal). They hand out the server's
credentials, and no test needs them.
Refused in both modes unless listed in TB_ALLOWED_HOSTS: the rest of link-local (169.254.x, fe80::), and addresses
that are never a real destination: 0.0.0.0, multicast, broadcast and reserved ranges.

TB_ALLOWED_HOSTS: comma-separated entries, each one of
    api.staging.example.com    that exact host name
    *.internal.example.com     any name ending in .internal.example.com
    10.20.0.0/16               any address in this network (IPv4 or IPv6)
    10.20.30.40                that address

Only http:// and https:// addresses are allowed; addresses with a user name or password in them
(https://user:pass@host/) are refused, because the password would end up in reports.
"""
from __future__ import annotations

import http.client
import ipaddress
import os
import socket
import ssl
import urllib.error
import urllib.request
from dataclasses import dataclass
from urllib.parse import urlsplit, urlunsplit

LOCAL, HOSTED = "local", "hosted"
MAX_REDIRECTS = 5
METADATA_NAMES = {"metadata", "metadata.google.internal", "metadata.goog", "metadata.azure.com",
                  "instance-data", "instance-data.ec2.internal"}
METADATA_ADDRESSES = {ipaddress.ip_address(a) for a in ("169.254.169.254", "169.254.170.2", "169.254.169.253",
                                                       "100.100.100.200", "fd00:ec2::254", "fd00:ec2::253")}
METADATA_PROBLEM = "it is a cloud metadata address (it hands out the server's credentials)"
CGNAT = ipaddress.ip_network("100.64.0.0/10")
_TRUE = ("1", "true", "yes", "on")


class NetworkPolicyError(Exception):
    """The address is not allowed by the network policy. The message says why and what to change."""


# ---------------------------------------------------------------------------------------------------- configuration

@dataclass(frozen=True)
class Policy:
    mode: str = LOCAL
    allow_private: bool = True
    allowed: tuple[str, ...] = ()

    @classmethod
    def from_env(cls, env=None) -> "Policy":
        env = os.environ if env is None else env
        mode = (env.get("TB_DEPLOYMENT") or LOCAL).strip().lower()
        if mode not in (LOCAL, HOSTED):
            mode = HOSTED                       # an unknown value is treated as the stricter one
        private = (env.get("TB_ALLOW_PRIVATE_NETWORK") or "").strip().lower()
        allow_private = mode == LOCAL and (private in _TRUE or private == "")
        allowed = tuple(a.strip().lower() for a in (env.get("TB_ALLOWED_HOSTS") or "").split(",") if a.strip())
        return cls(mode, allow_private, allowed)


def current() -> Policy:
    return Policy.from_env()


def hosted(env=None) -> bool:
    return Policy.from_env(env).mode == HOSTED


# ---------------------------------------------------------------------------------------------------- checks

def _normal_host(host: str) -> str:
    host = (host or "").strip().lower().rstrip(".")
    if host.startswith("[") and host.endswith("]"):
        host = host[1:-1]
    try:
        return host.encode("idna").decode("ascii") if host and not _is_ip(host) else host
    except UnicodeError:
        raise NetworkPolicyError(f"'{host}' is not a valid host name") from None


def _is_ip(text: str) -> bool:
    try:
        ipaddress.ip_address(text.split("%", 1)[0])
        return True
    except ValueError:
        return False


def _listed(host: str, ip, policy: Policy) -> bool:
    for entry in policy.allowed:
        if entry.startswith("*.") and host.endswith(entry[1:]):
            return True
        if entry == host:
            return True
        if ip is not None:
            try:
                if ip in ipaddress.ip_network(entry, strict=False):
                    return True
            except ValueError:
                continue
    return False


def address_problem(ip, policy: Policy, host: str = "") -> str | None:
    """Why the policy refuses this IP address (for the host name it came from), or None."""
    if isinstance(ip, str):
        ip = ipaddress.ip_address(ip.split("%", 1)[0])
    if isinstance(ip, ipaddress.IPv6Address):
        if ip.ipv4_mapped:                            # ::ffff:127.0.0.1 is 127.0.0.1
            ip = ip.ipv4_mapped
        elif ip.sixtofour:
            ip = ip.sixtofour
    if ip in METADATA_ADDRESSES:                      # before TB_ALLOWED_HOSTS: never allowed, not even listed
        return METADATA_PROBLEM
    if _listed(host, ip, policy):
        return None
    if ip.is_unspecified or ip.is_multicast or (isinstance(ip, ipaddress.IPv4Address) and
                                                 ip == ipaddress.IPv4Address("255.255.255.255")):
        return "it is not a real destination (unspecified, broadcast or multicast)"
    if ip.is_link_local:
        return "it is a link-local address (where cloud metadata services live)"
    if ip.is_loopback:
        return None if policy.mode == LOCAL else "it is the server itself (loopback)"
    private = ip.is_private or (isinstance(ip, ipaddress.IPv4Address) and ip in CGNAT) or \
        (isinstance(ip, ipaddress.IPv6Address) and ip.is_site_local)
    if private:
        if policy.allow_private:
            return None
        return "it is on a private network"
    if ip.is_reserved:
        return "it is a reserved address"
    return None


def _advice(policy: Policy, problem: str = "") -> str:
    if problem == METADATA_PROBLEM:                   # nothing can allow it
        return " Cloud metadata addresses are always refused."
    if policy.mode == HOSTED:
        return " An administrator can allow it with TB_ALLOWED_HOSTS on the server."
    return " To allow it on purpose, add it to TB_ALLOWED_HOSTS (or TB_ALLOW_PRIVATE_NETWORK=1 for the private network)."


def check_url(url: str, policy: Policy | None = None, resolve: bool = True) -> list[str]:
    """Raise NetworkPolicyError unless the policy allows the address; return the IP addresses it resolves to
    (all of them were checked). resolve=False checks only what can be seen without DNS."""
    policy = policy or current()
    try:
        parts = urlsplit(url)
        port = parts.port
    except ValueError:
        raise NetworkPolicyError(f"'{_shown(url)}' is not a valid address (bad port or brackets)") from None
    if parts.scheme.lower() not in ("http", "https"):
        raise NetworkPolicyError(f"only http:// and https:// addresses are allowed, not '{parts.scheme or '(none)'}:'")
    if parts.username is not None or parts.password is not None:
        raise NetworkPolicyError("the address has a user name or password in it: send credentials in a header with "
                                 "{{env:NAME}} instead")
    host = _normal_host(parts.hostname or "")
    if not host:
        raise NetworkPolicyError(f"'{_shown(url)}' has no host name")
    if port is not None and not 0 < port < 65536:
        raise NetworkPolicyError(f"port {port} is not a valid port")
    if host in METADATA_NAMES:                        # never allowed, not even listed in TB_ALLOWED_HOSTS
        raise NetworkPolicyError(f"{host} is not allowed: {METADATA_PROBLEM}." + _advice(policy, METADATA_PROBLEM))
    if _is_ip(host):
        problem = address_problem(host, policy, host)
        if problem:
            raise NetworkPolicyError(f"{host} is not allowed: {problem}." + _advice(policy, problem))
        return [host.split("%", 1)[0]]
    if not resolve:
        if policy.mode == HOSTED and (host == "localhost" or host.endswith(".localhost")) and \
                not _listed(host, None, policy):
            raise NetworkPolicyError(f"{host} is not allowed: it is the server itself (loopback)." + _advice(policy))
        return []
    return resolve_checked(host, port or (443 if parts.scheme.lower() == "https" else 80), policy)


def resolve_checked(host: str, port: int, policy: Policy | None = None) -> list[str]:
    """The addresses host resolves to, after checking every one of them (one bad answer refuses the host, so a name
    with both a public and a private address cannot be used to reach the private one)."""
    policy = policy or current()
    host = _normal_host(host)
    try:
        infos = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
    except (socket.gaierror, UnicodeError) as e:
        raise NetworkPolicyError(f"the host name {host} could not be found ({e})") from None
    addresses = []
    for info in infos:
        addr = info[4][0]
        problem = address_problem(addr, policy, host)
        if problem:
            raise NetworkPolicyError(f"{host} is not allowed: it points to {addr}, and {problem}." +
                                     _advice(policy, problem))
        if addr not in addresses:
            addresses.append(addr)
    if not addresses:
        raise NetworkPolicyError(f"the host name {host} has no address")
    return addresses


def _shown(url: str) -> str:
    """The address without any password, for messages."""
    try:
        p = urlsplit(url)
        if p.password is not None or p.username is not None:
            netloc = p.hostname or ""
            if p.port:
                netloc += f":{p.port}"
            return urlunsplit((p.scheme, netloc, p.path, "", ""))
    except ValueError:
        pass
    return url[:200]


def same_origin(a: str, b: str) -> bool:
    pa, pb = urlsplit(a), urlsplit(b)

    def port(p):
        return p.port or (443 if p.scheme == "https" else 80)
    return (pa.scheme, (pa.hostname or "").lower(), port(pa)) == (pb.scheme, (pb.hostname or "").lower(), port(pb))


# ---------------------------------------------------------------------------------------------------- guarded urllib

SENSITIVE_HEADERS = ("authorization", "proxy-authorization", "cookie")


def _is_metadata_host(host: str) -> bool:
    h = _normal_host(host)
    if h in METADATA_NAMES:
        return True
    try:
        return ipaddress.ip_address(h.split("%", 1)[0]) in METADATA_ADDRESSES
    except ValueError:
        return False


def _proxy_hosts() -> set[str]:
    out = set()
    for value in urllib.request.getproxies().values():
        try:
            h = urlsplit(value if "://" in value else "http://" + value).hostname
        except ValueError:
            continue
        if h:
            out.add(h.lower())
    return out


def _connect_checked(host: str, port: int, timeout, source_address, policy: Policy) -> socket.socket:
    """Resolve, check, and connect to one of the checked addresses (never resolving again)."""
    if _is_metadata_host(host):                         # never, not even as a configured proxy (and no lookup)
        raise NetworkPolicyError(f"{_normal_host(host)} is not allowed: {METADATA_PROBLEM}." +
                                 _advice(policy, METADATA_PROBLEM))
    if host.lower() in _proxy_hosts():                  # the proxy an administrator configured, not a test target
        return socket.create_connection((host, port), timeout, source_address)
    last = None
    for addr in resolve_checked(host, port, policy):
        try:
            return socket.create_connection((addr, port), timeout, source_address)
        except OSError as e:
            last = e
    raise last or OSError(f"could not connect to {host}")


class _CheckedHTTPConnection(http.client.HTTPConnection):
    policy: Policy = Policy()

    def connect(self):
        if self._tunnel_host:                          # through a proxy: the target is checked by name
            resolve_checked(self._tunnel_host, self._tunnel_port or 443, self.policy)
        self.sock = _connect_checked(self.host, self.port, self.timeout, self.source_address, self.policy)
        if self._tunnel_host:
            self._tunnel()


class _CheckedHTTPSConnection(http.client.HTTPSConnection):
    policy: Policy = Policy()

    def connect(self):
        if self._tunnel_host:
            resolve_checked(self._tunnel_host, self._tunnel_port or 443, self.policy)
        sock = _connect_checked(self.host, self.port, self.timeout, self.source_address, self.policy)
        server = self.host
        if self._tunnel_host:
            self.sock = sock
            self._tunnel()
            sock, server = self.sock, self._tunnel_host
        self.sock = self._context.wrap_socket(sock, server_hostname=server)


class _CheckedHTTPHandler(urllib.request.HTTPHandler):
    def __init__(self, policy: Policy):
        super().__init__()
        self.policy = policy

    def http_open(self, req):
        if req.has_proxy():                            # sent through a plain-HTTP proxy: check the real target
            check_url(req.full_url, self.policy)
        conn = type("Conn", (_CheckedHTTPConnection,), {"policy": self.policy})
        return self.do_open(conn, req)


class _CheckedHTTPSHandler(urllib.request.HTTPSHandler):
    def __init__(self, policy: Policy, context: ssl.SSLContext | None = None):
        super().__init__(context=context or ssl.create_default_context())
        self.policy = policy

    def https_open(self, req):
        conn = type("Conn", (_CheckedHTTPSConnection,), {"policy": self.policy})
        return self.do_open(conn, req, context=self._context)


class _CheckedRedirects(urllib.request.HTTPRedirectHandler):
    """Follows at most MAX_REDIRECTS redirects, checks each new address, and does not carry credentials (the
    Authorization and Cookie headers, and headers that look secret) to another site."""
    max_redirections = MAX_REDIRECTS

    def __init__(self, policy: Policy, secret_header=None, stopped=lambda: False):
        super().__init__()
        self.policy = policy
        self.secret_header = secret_header
        self.stopped = stopped

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        if self.stopped():                               # following it would be one more request
            raise urllib.error.HTTPError(newurl, code, "redirect not followed: stopped", headers, fp)
        try:
            check_url(newurl, self.policy, resolve=False)
        except NetworkPolicyError as e:
            raise urllib.error.HTTPError(newurl, code, f"redirect refused: {e}", headers, fp) from None
        new = super().redirect_request(req, fp, code, msg, headers, newurl)
        if new is not None and not same_origin(req.full_url, newurl):
            for name in list(new.headers):
                low = name.lower()
                if low in SENSITIVE_HEADERS or low == "host" or (self.secret_header and self.secret_header(name)):
                    del new.headers[name]
            for name in list(new.unredirected_hdrs):
                if name.lower() in SENSITIVE_HEADERS:
                    del new.unredirected_hdrs[name]
        return new


# ---------------------------------------------------------------------------------------------------- browsers

BROWSER_LOCAL_SCHEMES = ("about", "data", "blob", "chrome-error", "chrome", "edge", "devtools")


def browser_problem(url: str, policy: Policy | None = None, resolve: bool = True) -> str | None:
    """Why a browser may not load this address, or None. Pages the browser makes itself (about:blank, data:, blob:)
    are fine; everything else follows check_url."""
    try:
        scheme = urlsplit(url).scheme.lower()
    except ValueError:
        return f"'{_shown(url)}' is not a valid address"
    if scheme in BROWSER_LOCAL_SCHEMES:
        return None
    try:
        check_url(url, policy, resolve)
    except NetworkPolicyError as e:
        return str(e)
    return None


def browser_guard(policy: Policy | None = None, blocked=None):
    """A Playwright route handler that aborts requests the policy refuses (the page, redirects, images, scripts,
    background calls, frames). Answers are remembered per site; blocked(url, why) is told about each refusal.
    The browser still looks names up itself, so this checks names, not the connection (see SECURITY notes)."""
    policy = policy or current()
    seen: dict[tuple, str | None] = {}

    def handle(route):
        url = route.request.url
        try:
            p = urlsplit(url)
            key = (p.scheme.lower(), (p.hostname or "").lower(), p.port)
        except ValueError:
            key = (url,)
        if key not in seen:
            seen[key] = browser_problem(url, policy)
        if seen[key]:
            if blocked:
                blocked(url, seen[key])
            route.abort("blockedbyclient")
        else:
            route.continue_()
    return handle


def opener(policy: Policy | None = None, secret_header=None, stopped=lambda: False) -> urllib.request.OpenerDirector:
    """A urllib opener that only connects to addresses the policy allows (checked at connection time, including
    after every redirect). Redirects are followed until stopped() is true."""
    policy = policy or current()
    return urllib.request.build_opener(_CheckedHTTPHandler(policy), _CheckedHTTPSHandler(policy),
                                       _CheckedRedirects(policy, secret_header, stopped))



# ---------------------------------------------------------------------------------------------------- browser proxy

def company_proxy(host: str, scheme: str, policy: Policy) -> tuple[str, int, str] | None:
    """The proxy this computer is set up to use for host (HTTPS_PROXY / HTTP_PROXY, or the Windows / macOS proxy
    settings; NO_PROXY and the bypass list respected): (host, port, Proxy-Authorization value or ''). Only in local
    mode: a shared (hosted) Test Buddy connects itself, so every address can be checked."""
    if policy.mode != LOCAL:
        return None
    h = _normal_host(host)
    if h == "localhost" or h.endswith(".localhost") or (_is_ip(h) and ipaddress.ip_address(h.split("%")[0]).is_loopback):
        return None                                     # this computer: never through a company proxy (as browsers do)
    proxies = urllib.request.getproxies()
    value = proxies.get(scheme) or proxies.get("https" if scheme == "http" else "http")
    if not value:
        return None
    try:
        if urllib.request.proxy_bypass(host):
            return None
    except Exception:                                   # an odd bypass setting: use the proxy
        pass
    p = urlsplit(value if "://" in value else "http://" + value)
    if not p.hostname:
        return None
    auth = ""
    if p.username is not None:
        import base64
        from urllib.parse import unquote
        auth = "Basic " + base64.b64encode(f"{unquote(p.username)}:{unquote(p.password or '')}".encode()).decode()
    return p.hostname, p.port or 8080, auth


class EgressProxy:
    """A small forward proxy on 127.0.0.1 that every test browser uses (Playwright and Selenium; local and hosted
    mode). The browser sends all its traffic through it (pages, every redirect hop, images, scripts, background
    calls, WebSockets; https as end-to-end encrypted CONNECT tunnels), and every connection is checked when it is
    made: the name is looked up once, every address is checked against the policy, and the connection goes to a
    checked address, so DNS answers that change (rebinding) cannot slip through.
    Local mode only: when this computer must use a company proxy (company_proxy), connections go through it; that
    proxy looks names up itself, so then only the name (and addresses written as numbers) can be checked.
    blocked(url, why) is told about each refusal. Standard library only."""

    IDLE = 120                                          # seconds a tunnel may stay silent

    def __init__(self, policy: Policy | None = None, blocked=None):
        import http.server
        import threading
        self.policy = policy or current()
        self.blocked = blocked
        self.chained: list[str] = []                    # hosts reached through a company proxy (for the log)
        outer = self

        class Handler(http.server.BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def log_message(self, *a):
                pass

            def _refuse(self, url, why, code=403):
                if outer.blocked:
                    outer.blocked(url, why)
                body = f"Blocked by Test Buddy: {why}".encode()
                self.send_response(code)
                self.send_header("Content-Type", "text/plain; charset=utf-8")
                self.send_header("Content-Length", str(len(body)))
                self.send_header("Connection", "close")
                self.end_headers()
                self.wfile.write(body)
                self.close_connection = True

            def _connect(self, url, host, port):
                try:
                    return _connect_checked(host, port, 30, None, outer.policy)
                except NetworkPolicyError as e:
                    self._refuse(url, str(e))
                except OSError as e:
                    self._refuse(url, f"could not connect ({e})", 502)
                return None

            def _via_company(self, url, host, port, tunnel: bool):
                """A connection to the company proxy for this host (tunnel: CONNECT done already), (None, False)
                when there is none, (None, True) when it failed (and the browser was told)."""
                chain = company_proxy(host, "https" if tunnel else "http", outer.policy)
                if not chain:
                    return None, False
                phost, pport, auth = chain
                try:
                    up = socket.create_connection((phost, pport), 30)
                except OSError as e:
                    self._refuse(url, f"could not reach this computer's proxy {phost}:{pport} ({e})", 502)
                    return None, True
                outer.chained.append(host)
                if not tunnel:
                    return (up, auth), True
                target = f"[{host}]:{port}" if ":" in host else f"{host}:{port}"
                head = f"CONNECT {target} HTTP/1.1\r\nHost: {target}\r\n" + \
                    (f"Proxy-Authorization: {auth}\r\n" if auth else "") + "\r\n"
                try:
                    up.sendall(head.encode("latin-1"))
                    answer = b""
                    while b"\r\n\r\n" not in answer and len(answer) < 65536:
                        chunk = up.recv(4096)
                        if not chunk:
                            break
                        answer += chunk
                    status = answer.split(b"\r\n", 1)[0].split()
                    if len(status) < 2 or status[1] != b"200":
                        up.close()
                        self._refuse(url, f"this computer's proxy refused {target} ({answer[:80]!r})", 502)
                        return None, True
                except OSError as e:
                    up.close()
                    self._refuse(url, f"this computer's proxy failed ({e})", 502)
                    return None, True
                return (up, ""), True

            def do_CONNECT(self):
                host, _, port = self.path.rpartition(":")
                host = host.strip("[]")
                try:
                    port = int(port)
                except ValueError:
                    return self._refuse(self.path, "bad CONNECT target", 400)
                url = f"https://{host}:{port}/"
                if browser_problem(url, outer.policy, resolve=False):
                    return self._refuse(url, browser_problem(url, outer.policy, resolve=False))
                chained, decided = self._via_company(url, host, port, tunnel=True)
                if decided and chained is None:
                    return
                upstream = chained[0] if chained else self._connect(url, host, port)
                if upstream is None:
                    return
                self.send_response(200, "Connection Established")
                self.end_headers()
                self.close_connection = True
                _pipe(self.connection, upstream, outer.IDLE)

            def _forward(self):
                url = self.path
                try:
                    p = urlsplit(url)
                except ValueError:
                    return self._refuse(url, "bad address", 400)
                if p.scheme != "http" or not p.hostname:
                    return self._refuse(url, "only absolute http:// addresses go through this proxy", 400)
                why = browser_problem(url, outer.policy, resolve=False)
                if why:
                    return self._refuse(url, why)
                chained, decided = self._via_company(url, p.hostname, p.port or 80, tunnel=False)
                if decided and chained is None:
                    return
                upstream = chained[0] if chained else self._connect(url, p.hostname, p.port or 80)
                if upstream is None:
                    return
                try:
                    target = url if chained else urlunsplit(("", "", p.path or "/", p.query, ""))
                    lines = [f"{self.command} {target} HTTP/1.1"]
                    if chained and chained[1]:
                        lines.append(f"Proxy-Authorization: {chained[1]}")
                    for k, v in self.headers.items():
                        if k.lower() not in ("proxy-connection", "proxy-authorization", "connection", "keep-alive"):
                            lines.append(f"{k}: {v}")
                    lines.append("Connection: close")
                    upstream.sendall(("\r\n".join(lines) + "\r\n\r\n").encode("latin-1"))
                    n = int(self.headers.get("Content-Length") or 0)
                    if n:
                        upstream.sendall(self.rfile.read(n))
                    elif "chunked" in (self.headers.get("Transfer-Encoding") or "").lower():
                        while True:
                            size_line = self.rfile.readline()
                            upstream.sendall(size_line)
                            size = int(size_line.split(b";")[0].strip() or b"0", 16)
                            upstream.sendall(self.rfile.read(size + 2))
                            if size == 0:
                                break
                    self.close_connection = True
                    upstream.settimeout(outer.IDLE)
                    while True:
                        data = upstream.recv(65536)
                        if not data:
                            break
                        self.wfile.write(data)
                except OSError:
                    pass
                finally:
                    upstream.close()

            do_GET = do_POST = do_PUT = do_PATCH = do_DELETE = do_HEAD = do_OPTIONS = _forward

        class Server(http.server.ThreadingHTTPServer):
            daemon_threads = True

            def handle_error(self, request, client_address):   # a browser closing a connection is normal
                import sys
                if not isinstance(sys.exc_info()[1], (ConnectionError, TimeoutError)):
                    super().handle_error(request, client_address)

        self._server = Server(("127.0.0.1", 0), Handler)
        self.url = f"http://127.0.0.1:{self._server.server_address[1]}"
        threading.Thread(target=self._server.serve_forever, daemon=True).start()

    def close(self) -> None:
        self._server.shutdown()
        self._server.server_close()


def _pipe(a: socket.socket, b: socket.socket, idle: float) -> None:
    import selectors
    sel = selectors.DefaultSelector()
    sel.register(a, selectors.EVENT_READ, b)
    sel.register(b, selectors.EVENT_READ, a)
    try:
        while True:
            ready = sel.select(timeout=idle)
            if not ready:
                return
            for key, _ in ready:
                data = key.fileobj.recv(65536)
                if not data:
                    return
                key.data.sendall(data)
    except OSError:
        return
    finally:
        sel.close()
        b.close()
