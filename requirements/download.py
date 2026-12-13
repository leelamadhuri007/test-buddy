"""Downloads for CI that are checked before use, and Maven with a limited retry. See requirements/README.md.

    python requirements/download.py file selenium-server-4.54.0.jar DESTINATION
    python requirements/download.py maven -q -B test-compile          (any Maven arguments)

file: downloads a file listed in requirements/downloads.sha256. DESTINATION only exists afterwards if the checksum is
right, so nothing unchecked can be run. A file without a checksum is not downloaded.

maven: runs Maven, and runs it again only when a download failed for a temporary reason. Always with -C: Maven refuses a
file that does not match the checksum its repository publishes (without -C it only prints a warning).

Temporary (tried again, at most 4 times in all): timeouts, lost connections, HTTP 408, 429 and 5xx, and a file Maven
calls missing although the repository has it. Everything else stops at once: a file that really is missing, no access,
a bad certificate, a wrong checksum, a full disk, a compile error. Exit status: 0 = done, otherwise failed.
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
TIMEOUT = 60                           # seconds without an answer


class Failed(Exception):
    """Permanent: trying again would not help."""


class Temporary(Exception):
    """Worth another attempt."""


def retrying(what, action):
    """action(), again after a Temporary failure, at most len(WAITS) more times. Failed is never tried again."""
    attempts = len(WAITS) + 1
    for attempt in range(1, attempts + 1):
        try:
            return action()
        except Temporary as error:
            print(f"download: {what}: attempt {attempt} of {attempts} failed, temporary problem: {error}",
                  file=sys.stderr, flush=True)
            if attempt == attempts:
                raise Failed(f"{what}: gave up after {attempts} attempts. Last problem: {error}") from error
            time.sleep(WAITS[attempt - 1])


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
        kind = Temporary if error.code in (408, 429) or error.code >= 500 else Failed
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


TEMPORARY = re.compile(r"status code: (408|429|5\d\d)|timed? ?out|connection (was )?(reset|refused|closed)|connect to .* failed"
                       r"|unknown ?host|no route to host|premature end|failed to respond|terminated the handshake", re.I)
PERMANENT = re.compile(r"COMPILATION ERROR|status code: 4(?!08|29)\d\d|PKIX|checksum validation failed"
                       r"|no space left on device|not enough space on the disk", re.I)
MISSING = re.compile(r"Could not find artifact (\S+:\S+:\S+:\S+) in \S+ \((https?://[^)\s]+)\)")


def maven_problem(output):
    """Why Maven failed, when that is temporary; None when it is permanent."""
    errors = "\n".join(line for line in output.splitlines() if "[ERROR]" in line or "[FATAL]" in line)
    if PERMANENT.search(errors):
        return None
    for coordinates, repository in dict.fromkeys(MISSING.findall(errors)):
        try:
            if not in_repository(coordinates, dict.fromkeys([repository, CENTRAL])):
                return None
        except Temporary as error:
            return f"Maven could not find {coordinates}, and the repository does not answer: {error}"
        return f"Maven could not find {coordinates}, but the repository has it"
    found = next((line for line in errors.splitlines() if TEMPORARY.search(line)), None)
    return found and found.strip()[:400]


def maven(arguments, cwd=None):
    """Run Maven; its output. Failed, with Maven's own message printed, when it does not succeed."""
    program = shutil.which("mvn")
    if not program:
        raise Failed("Maven (mvn) is not installed or not on the PATH")
    command = [program, "-C", f"-Daether.connector.requestTimeout={TIMEOUT * 1000}", *arguments]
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
                raise Temporary(problem)
            raise Failed(f"Maven failed (exit {result.returncode}), not a temporary download problem: see its message above")
        return result.stdout

    return retrying("Maven", action)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    commands = parser.add_subparsers(dest="command", required=True)
    one = commands.add_parser("file", help="download a file listed in downloads.sha256 and check it")
    one.add_argument("name")
    one.add_argument("destination")
    commands.add_parser("maven", help="run Maven with a limited retry", add_help=False)
    args, rest = parser.parse_known_args(argv)
    if args.command == "file" and rest:
        parser.error(f"unknown arguments: {' '.join(rest)}")
    try:
        if args.command == "file":
            download(args.name, args.destination)
        else:
            maven(rest)
    except Failed as error:
        print(f"download: FAILED: {error}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
