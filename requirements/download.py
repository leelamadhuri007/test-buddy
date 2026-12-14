"""Downloads for CI that are checked before use, and Maven with a limited retry. See requirements/README.md.

    python requirements/download.py file selenium-server-4.54.0.jar DESTINATION
    python requirements/download.py maven -q -B test-compile          (any Maven arguments)
    python requirements/download.py maven-cache ~/.m2/repository      (CI only: it deletes files there)

file: downloads a file listed in requirements/downloads.sha256. DESTINATION only exists afterwards if the checksum is
right, so nothing unchecked can be run. A file without a checksum is not downloaded.

maven: runs Maven, and runs it again only when a download failed for a temporary reason. Always with -C: Maven refuses a
file that does not match the checksum its repository publishes (without -C it only prints a warning).

maven-cache: checks the Maven files CI kept from an earlier run, before Maven uses them: -C only looks at files while they
are downloaded. A file that does not match its checksum, or has none, is deleted and so downloaded again. The lists of
available versions are always deleted: with an old list Maven could pick, and the audit would check, an old version.

Temporary (at most 4 attempts in all): timeouts, lost connections, HTTP 408, 429 and 5xx, and a file or version list Maven
calls missing although the repository has it. After 429 (too many requests) the waits are longer, because asking again
soon only prolongs it. All waits of one command together are limited to MAX_WAIT. Everything else stops at once: a file
that really is missing, no access, a bad certificate, a wrong checksum, a full disk, a compile error. Exit status: 0 =
done, otherwise failed.
"""
import argparse
import hashlib
import http.client
import os
import re
import shutil
import ssl
import subprocess
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

CHECKSUMS = Path(__file__).resolve().parent / "downloads.sha256"
CENTRAL = "https://repo.maven.apache.org/maven2"
WAITS = (5, 15, 30)                    # seconds before the 2nd, 3rd and 4th (last) attempt
BUSY_WAITS = (60, 120, 180)            # the same after HTTP 429, too many requests
MAX_WAIT = 420                         # seconds of waiting in one run of this program, everything together
TIMEOUT = 60                           # seconds without an answer


class Failed(Exception):
    """Permanent: trying again would not help."""


class Temporary(Exception):
    """Worth another attempt."""


class RateLimited(Temporary):
    """HTTP 429: worth another attempt, but only after a longer wait. after: the seconds the server asked for, if any."""

    def __init__(self, message, after=0):
        super().__init__(message)
        self.after = after


_waited = 0                            # seconds this program has waited so far


def retrying(what, action):
    """action(), again after a Temporary failure, at most len(WAITS) more times. Failed is never tried again."""
    global _waited
    attempts = len(WAITS) + 1
    for attempt in range(1, attempts + 1):
        try:
            return action()
        except Temporary as error:
            print(f"download: {what}: attempt {attempt} of {attempts} failed, temporary problem: {error}",
                  file=sys.stderr, flush=True)
            if attempt == attempts:
                raise Failed(f"{what}: gave up after {attempts} attempts. Last problem: {error}") from error
            wait = WAITS[attempt - 1]
            if isinstance(error, RateLimited):
                wait = min(max(BUSY_WAITS[attempt - 1], error.after), BUSY_WAITS[-1])
            if _waited + wait > MAX_WAIT:
                raise Failed(f"{what}: gave up after {attempt} attempts: {_waited} seconds of waiting so far, and the limit "
                             f"is {MAX_WAIT}. Last problem: {error}") from error
            print(f"download: waiting {wait} seconds", file=sys.stderr, flush=True)
            _waited += wait
            time.sleep(wait)


def _once(url, sink, data, method):
    headers = {"Content-Type": "application/json"} if data is not None else {}
    try:
        with urllib.request.urlopen(urllib.request.Request(url, data, headers, method=method), timeout=TIMEOUT) as answer:
            expected, size = answer.headers.get("Content-Length"), 0
            while method != "HEAD" and (block := answer.read(1 << 20)):
                size += len(block)
                try:
                    sink(block)
                except OSError as error:                            # this computer's problem, not the network's
                    raise Failed(f"cannot save the file on this computer: {error}") from error
    except urllib.error.HTTPError as error:
        if error.code == 429:
            after = (error.headers.get("Retry-After") or "").strip()
            seconds = int(after) if re.fullmatch(r"[0-9]{1,6}", after) else 0
            raise RateLimited(f"HTTP 429 (too many requests) from {url}", seconds) from error
        kind = Temporary if error.code == 408 or error.code >= 500 else Failed
        raise kind(f"HTTP {error.code} from {url}") from error
    except (OSError, http.client.HTTPException) as error:           # URLError and timeouts are OSErrors
        reason = getattr(error, "reason", error)
        if isinstance(reason, ssl.SSLCertVerificationError):
            raise Failed(f"the certificate of {url} is not valid: {reason}") from error
        raise Temporary(f"{type(reason).__name__}: {reason} ({url})") from error
    if method != "HEAD" and expected and size != int(expected):
        raise Temporary(f"only {size} of {expected} bytes arrived from {url}")


def fetch(url, data=None):
    """The bytes at url (a POST when data is given)."""
    def action():
        blocks = []
        _once(url, blocks.append, data, None)
        return b"".join(blocks)
    return retrying(url, action)


def checksum_for(name, listing=None):
    """(url, sha256) of a file in downloads.sha256."""
    listing = listing or CHECKSUMS
    if not listing.is_file():
        raise Failed(f"{listing} is missing: {name} cannot be checked, so it is not downloaded")
    for line in listing.read_text(encoding="utf-8").splitlines():
        if line.strip() and not line.startswith("#"):
            checksum, _, url = line.partition(" ")
            if line.rstrip().rpartition("/")[2] == name:
                url = url.strip()
                if not re.fullmatch(r"[0-9a-f]{64}", checksum) or not url.startswith("https://"):
                    raise Failed(f"{listing.name}: the entry for {name} is not '<SHA-256>  https://...'")
                return url, checksum
    raise Failed(f"{listing.name} has no checksum for {name}, so it is not downloaded")


def download(name, destination, listing=None):
    """Put the listed file at destination, only if its checksum is right."""
    destination = Path(destination)
    part = destination.with_name(destination.name + ".part")

    def action():
        digest = hashlib.sha256()
        with open(part, "wb") as out:
            _once(url, lambda block: (out.write(block), digest.update(block)), None, None)
        return digest.hexdigest()

    try:
        destination.unlink(missing_ok=True)           # an older file must not be mistaken for this one
        url, wanted = checksum_for(name, listing)
        got = retrying(name, action)
        if got != wanted:
            raise Failed(f"WRONG CHECKSUM for {name}: the file was deleted and must not be used.\n"
                         f"  expected {wanted}\n  got      {got}\n  from     {url}")
        os.replace(part, destination)
    except OSError as error:                          # e.g. the disk is full or the folder is read-only
        raise Failed(f"cannot save {name} on this computer: {error}") from error
    finally:
        part.unlink(missing_ok=True)
    print(f"download: {name}: checksum OK ({wanted})")


def in_repository(coordinates, repositories):
    """Is this Maven file (group:artifact:type[:classifier]:version) in one of the repositories?"""
    group, artifact, kind, *classifier, version = coordinates.split(":")
    file = "-".join([artifact, version, *classifier]) + "." + {"bundle": "jar", "maven-plugin": "jar"}.get(kind, kind)
    for repository in repositories:
        url = "/".join([repository.rstrip("/"), group.replace(".", "/"), artifact, version, file])
        try:
            _once(url, None, None, "HEAD")
            return True
        except Failed:
            continue
    return False


BUSY = re.compile(r"status code: 429")
TEMPORARY = re.compile(r"status code: (408|5\d\d)|timed? ?out|connection (was )?(reset|refused|closed)|connect to .* failed"
                       r"|unknown ?host|no route to host|premature end|failed to respond|terminated the handshake", re.I)
PERMANENT = re.compile(r"COMPILATION ERROR|status code: 4(?!08|29)\d\d|PKIX|checksum validation failed"
                       r"|no space left on device|not enough space on the disk", re.I)
MISSING = re.compile(r"Could not find artifact (\S+:\S+:\S+:\S+) in \S+ \((https?://[^)\s]+)\)")
NO_VERSIONS = re.compile(r"No versions available for ([^\s:]+):([^\s:]+):\S+ within specified range")


def maven_problem(output):
    """Why Maven failed, as a Temporary, when that is temporary; None when it is permanent."""
    errors = "\n".join(line for line in output.splitlines() if "[ERROR]" in line or "[FATAL]" in line)
    if PERMANENT.search(errors):
        return None
    busy = next((line for line in errors.splitlines() if BUSY.search(line)), None)
    if busy:
        return RateLimited(busy.strip()[:400])
    for coordinates, repository in dict.fromkeys(MISSING.findall(errors)):
        try:
            if not in_repository(coordinates, dict.fromkeys([repository, CENTRAL])):
                return None
        except Temporary as error:
            return type(error)(f"Maven could not find {coordinates}, and the repository does not answer: {error}")
        return Temporary(f"Maven could not find {coordinates}, but the repository has it")
    # Maven says the same when no version fits and when it could not download the list of versions: ask for the list
    lists = list(dict.fromkeys(NO_VERSIONS.findall(errors)))
    for group, artifact in lists:
        try:
            _once("/".join([CENTRAL, group.replace(".", "/"), artifact, "maven-metadata.xml"]), None, None, "HEAD")
        except Temporary as error:
            return type(error)(f"Maven got no version list for {group}:{artifact}: {error}")
        except Failed:
            return None
    if lists:
        return Temporary(f"Maven got no version list for {':'.join(lists[0])}, but the repository has one")
    found = next((line for line in errors.splitlines() if TEMPORARY.search(line)), None)
    return Temporary(found.strip()[:400]) if found else None


def maven(arguments, cwd=None):
    """Run Maven; its output. Failed, with Maven's own message printed, when it does not succeed."""
    program = shutil.which("mvn")
    if not program:
        raise Failed("Maven (mvn) is not installed or not on the PATH")
    # serviceUnavailable: without it Maven asks again every few seconds after a 429, for every file; retrying() waits instead
    command = [program, "-C", f"-Daether.connector.requestTimeout={TIMEOUT * 1000}",
               "-Daether.connector.http.retryHandler.serviceUnavailable=503", *arguments]
    tries = []

    def action():
        # -U: Maven remembers a file it did not find and would not look again
        result = subprocess.run(command + (["-U"] if tries else []), cwd=cwd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                                text=True, encoding="utf-8", errors="replace")
        tries.append(result.returncode)
        print(result.stdout, end="", flush=True)
        if result.returncode:
            problem = maven_problem(result.stdout)
            if problem:
                raise problem
            raise Failed(f"Maven failed (exit {result.returncode}), not a temporary download problem: see its message above")
        return result.stdout

    return retrying("Maven", action)


def check_maven_cache(folder):
    """Delete from this Maven folder what must not be used again; (files kept, damaged files, version lists)."""
    kept = damaged = lists = 0
    for path in sorted(p for p in Path(folder).expanduser().rglob("*") if p.is_file()):
        if path.name.startswith("maven-metadata") or path.name == "resolver-status.properties":
            lists += path.name.endswith(".xml")
            path.unlink()
        elif path.suffix not in (".sha1", ".lastUpdated", ".repositories"):
            published = path.with_name(path.name + ".sha1")
            wanted = published.read_text(encoding="utf-8", errors="replace").split()[:1] if published.is_file() else []
            if wanted and hashlib.sha1(path.read_bytes()).hexdigest() == wanted[0].lower():
                kept += 1
            else:
                print(f"download: {path.name}: does not match its checksum, or has none: deleted")
                path.unlink()
                published.unlink(missing_ok=True)
                damaged += 1
    print(f"download: Maven files from an earlier run: {kept} with the right checksum, {damaged} deleted; {lists} version "
          "lists removed, to get new ones")
    return kept, damaged, lists


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    commands = parser.add_subparsers(dest="command", required=True)
    one = commands.add_parser("file", help="download a file listed in downloads.sha256 and check it")
    one.add_argument("name")
    one.add_argument("destination")
    commands.add_parser("maven", help="run Maven with a limited retry", add_help=False)
    cache = commands.add_parser("maven-cache", help="CI only: check the Maven files kept from an earlier run")
    cache.add_argument("folder")
    args, rest = parser.parse_known_args(argv)
    if args.command != "maven" and rest:
        parser.error(f"unknown arguments: {' '.join(rest)}")
    try:
        if args.command == "file":
            download(args.name, args.destination)
        elif args.command == "maven-cache":
            check_maven_cache(args.folder)
        else:
            maven(rest)
    except (Failed, OSError) as error:
        print(f"download: FAILED: {error}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
