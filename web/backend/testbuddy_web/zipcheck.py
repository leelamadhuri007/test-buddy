"""Look inside a ZIP somebody uploaded, without unpacking it.

inspect(file) lists the contents and reads only the files Test Buddy can import (OpenAPI, Postman, Maestro), into
memory, within the limits below. Nothing from the ZIP is written to disk, opened by another program or run.

- The whole ZIP is refused (ZipRefused, with a message for the person) when it is too large, damaged, has a password,
  looks like a ZIP bomb, or has names made to escape a folder.
- One file is skipped, with a reason, when it is a link or special file, has a name Windows cannot use, may hold
  secrets, or is not something Test Buddy reads.
"""
from __future__ import annotations

import re
import stat
import struct
import threading
import time
import unicodedata
import zipfile
import zlib

from testbuddy.apiimport import ImportError_, detect

MB = 1024 * 1024
MAX_ZIP = 25 * MB
MAX_FILES = 5_000
MAX_LIST = 4 * MB                   # the ZIP's own list of its files: Python reads it into memory in one go
MAX_UNPACKED = 200 * MB             # what the ZIP says all its files hold together
MAX_RATIO, RATIO_FROM = 100, MB     # unpacked : packed, for anything that unpacks to more than RATIO_FROM
MAX_READ_FILE = 2 * MB
MAX_READ = 10 * MB                  # all the files read, together
MAX_IMPORTABLE = 20
MAX_SECONDS = 30                    # checked between pieces: a single piece is small
MAX_SHOWN = 200                     # names, and skipped files, in the answer
MAX_NAME, MAX_FOLDERS = 240, 20
PIECE = 64 * 1024

DAMAGED = "This ZIP is damaged or isn't a ZIP. Make it again."
UNSAFE = "This ZIP contains unsafe file names, so nothing was read."
PASSWORD = "This ZIP has a password. Make one without a password."
TOO_BIG = f"This ZIP is larger than {MAX_ZIP // MB} MB. Leave out folders like node_modules and try again."
TOO_MANY = f"This ZIP has more than {MAX_FILES:,} files. Zip only the folder with your API or Maestro files."
BOMB = "This ZIP unpacks to far more than its size, so nothing was read."
LARGE_INSIDE = (f"This ZIP unpacks to more than {MAX_UNPACKED // MB} MB. Zip only the folder with your API or Maestro "
                "files.")
ZIP64 = "This ZIP uses the format for very large ZIPs (ZIP64). Make a smaller one."
SLOW = "Checking this ZIP took too long. Zip only the folder with your API or Maestro files."
BUSY = "Another ZIP is being checked. Try again in a moment."

LINK, BAD_NAME, NOT_TEXT = "a link or special file", "a name Windows cannot use", "not plain text"
LARGE = f"larger than {MAX_READ_FILE // MB} MB"
PACKING, LIMIT = "packed in a way Test Buddy does not read", "more than Test Buddy reads at once"
HAS_KEY = "holds something that looks like a real key or token"


class ZipRefused(ValueError):
    """The ZIP is not used at all. The message is for the person who uploaded it."""


_one_at_a_time = threading.Lock()

_RESERVED = re.compile(r"(con|prn|aux|nul|conin\$|conout\$|(com|lpt)[0-9\u00b9\u00b2\u00b3])\s*(\..*)?", re.I | re.S)
_SECRET_FILE = re.compile(
    r"\.env(\..*|rc)?|.*\.env|\.npmrc|\.yarnrc(\.yml)?|\.pypirc|\.netrc|_netrc|\.pgpass|\.htpasswd|\.git-credentials|"
    r"id_(rsa|dsa|ecdsa|ed25519).*|.*\.(pem|key|p8|p12|pfx|jks|keystore|ppk|kdbx|asc|gpg|tfstate|tfvars|mobileprovision)|"
    r"live\.properties|elevenlabs-key\.txt|google-services\.json|.*postman_environment.*|.*postman_globals.*|"
    r".*(credential|secret|service[-_]?account|password|private[-_]?key|api[-_]?key|access[-_]?key|token).*", re.I | re.S)
_SECRET_FOLDER = {".ssh", ".aws", ".gnupg", ".azure", ".kube", ".docker"}
_KEY_IN_TEXT = re.compile(
    r"-----BEGIN [A-Z ]{0,40}PRIVATE KEY|\b(?:AKIA|ASIA)[0-9A-Z]{16}\b|\bgh[pousr]_[A-Za-z0-9]{30}|"
    r"\bgithub_pat_[A-Za-z0-9_]{30}|\bglpat-[A-Za-z0-9_-]{20}|\bxox[abprs]-[A-Za-z0-9-]{10}|\bAIza[A-Za-z0-9_-]{35}|"
    r"\b[sr]k_live_[A-Za-z0-9]{16}|\bsk-(?:ant-|proj-)[A-Za-z0-9_-]{20}")
_OTHER_PEOPLES = {"node_modules", ".git", ".venv", "venv", "__macosx", "__pycache__"}      # never the person's own files
_LIKELY = re.compile(r"openapi|swagger|postman|collection|maestro|flow|api", re.I)
_YAML_KIND = re.compile(r"^(?:(appId)|[\"']?(?:openapi|swagger)[\"']?)[ \t]*:", re.M)
_KINDS = {"package.json": "node", "pom.xml": "java", "build.gradle": "java", "build.gradle.kts": "java",
          "androidmanifest.xml": "android", "requirements.txt": "python", "pyproject.toml": "python",
          "composer.json": "php", "podfile": "ios", "info.plist": "ios", "index.html": "website"}


class _Bounded:
    """The uploaded file, refusing any single read larger than the ZIP's list of files may be. Python's ZIP reader
    asks for that whole list at once, so this holds whatever the ZIP claims about itself."""
    def __init__(self, file):
        self._file = file
        self.seek, self.tell = file.seek, file.tell

    def seekable(self) -> bool:
        return True

    def read(self, n: int = -1) -> bytes:
        if n is None or n < 0:
            at = self._file.tell()
            n = self._file.seek(0, 2) - at
            self._file.seek(at)
        if n > MAX_LIST:
            raise ZipRefused(TOO_MANY)
        return self._file.read(n)


def _check_end_record(file) -> int:
    """How many files the ZIP says it has, from the record at its end, before Python's ZIP reader sees it."""
    size = file.seek(0, 2)
    if size > MAX_ZIP:
        raise ZipRefused(TOO_BIG)
    start = max(0, size - 22 - 65_535)               # the record, and the longest comment that may follow it
    file.seek(start)
    tail = file.read(size - start)
    at = tail.rfind(b"PK\x05\x06")
    if at < 0 or len(tail) - at < 22:
        raise ZipRefused(DAMAGED)
    disk, list_disk, here, count, list_size, list_at, comment = struct.unpack("<4H2LH", tail[at + 4:at + 22])
    if 0xFFFF in (here, count) or 0xFFFFFFFF in (list_size, list_at) or tail[max(0, at - 20):at][:4] == b"PK\x06\x07":
        raise ZipRefused(ZIP64)
    if count > MAX_FILES or list_size > MAX_LIST:
        raise ZipRefused(TOO_MANY)
    # the list ends where the record starts, and the record (with its comment) ends the file: nothing hidden around it
    if disk or list_disk or here != count or list_at + list_size != start + at or at + 22 + comment != len(tail):
        raise ZipRefused(DAMAGED)
    file.seek(0)
    return count


def _parts(name: str) -> list[str]:
    return [p for p in name.replace("\\", "/").split("/") if p not in ("", ".")]


def _unsafe(name: str) -> bool:
    """A name made to land outside the folder it is unpacked in."""
    name = name.replace("\\", "/")
    return (not name or "\0" in name or name.startswith("/") or bool(re.match(r"\s*[A-Za-z]:", name))
            or any(len(p) > 1 and not p.strip(". ") for p in _parts(name)))             # "..", and ".. " on Windows


def _bad_name(name: str) -> bool:
    parts = _parts(name)
    return (len(name) > MAX_NAME or len(parts) > MAX_FOLDERS
            or any(ord(c) < 32 or ord(c) == 127 or c in '<>:"|?*' for c in name)
            or any(p[-1] in ". " or _RESERVED.fullmatch(p) for p in parts))


def _secret(parts: list[str]) -> bool:
    return any(p.lower() in _SECRET_FOLDER for p in parts[:-1]) or bool(_SECRET_FILE.fullmatch(parts[-1]))


def _special(info: zipfile.ZipInfo) -> bool:
    kind = stat.S_IFMT(info.external_attr >> 16)
    return kind not in (0, stat.S_IFREG, stat.S_IFDIR) or bool(info.external_attr & 0x400)   # 0x400: a Windows link


def _shown(name: str) -> str:
    """The name as plain text: no control characters, or ones that reverse the text's direction."""
    return "".join("\ufffd" if unicodedata.category(c) in ("Cc", "Cf", "Cs", "Zl", "Zp") else c for c in name[:MAX_NAME])


def _check_list(infos: list[zipfile.ZipInfo], list_at: int) -> None:
    """Everything that refuses the whole ZIP, from its list of files alone."""
    seen, packed, unpacked = set(), 0, 0
    for i in infos:
        # Python tidies names (cuts them at a NUL, may take another name from an extra field): check both
        if _unsafe(i.orig_filename) or _unsafe(i.filename):
            raise ZipRefused(UNSAFE)
        for name in {"/".join(_parts(i.orig_filename)), "/".join(_parts(i.filename))}:
            if name in seen:
                raise ZipRefused(UNSAFE)
        seen |= {"/".join(_parts(i.orig_filename)), "/".join(_parts(i.filename))}
        if i.flag_bits & 0x41:
            raise ZipRefused(PASSWORD)
        packed, unpacked = packed + i.compress_size, unpacked + i.file_size
        if i.file_size > RATIO_FROM and i.file_size > MAX_RATIO * i.compress_size:
            raise ZipRefused(BOMB)
    if unpacked > RATIO_FROM and unpacked > MAX_RATIO * packed:
        raise ZipRefused(BOMB)
    if unpacked > MAX_UNPACKED:
        raise ZipRefused(LARGE_INSIDE)
    end = list_at
    for i in sorted(infos, key=lambda i: i.header_offset, reverse=True):      # two files sharing the same bytes
        if i.header_offset < 0 or i.header_offset + 30 + i.compress_size > end:
            raise ZipRefused(DAMAGED)
        end = i.header_offset


def _kind(text: str, name: str) -> str | None:
    """What this file is, or None. YAML is only recognised here, by its first words; importing reads it properly."""
    if not name.lower().endswith(".json"):
        found = _YAML_KIND.search(text)
        return None if not found else "maestro" if found.group(1) else "openapi"
    try:
        return detect(text, name)
    except ImportError_:
        return None


def inspect(file) -> dict:
    """What is in this ZIP (a binary file that can seek). Raises ZipRefused. One ZIP at a time.

    files, bytes    how many files, and what they say they unpack to
    names           the first names, as text to show (never those of files that may hold secrets)
    kinds           what the project looks like, by file names only: node, java, android, python, php, ios, website
    importable      [{name, kind, text}]: what /api/plans/import can be given
    skipped         [{name, reason}], the first ones; skipped_count: all of them
    secrets         how many files were left alone because their name says they may hold secrets
    """
    if not _one_at_a_time.acquire(blocking=False):
        raise ZipRefused(BUSY)
    try:
        return _inspect(file, time.monotonic() + MAX_SECONDS)
    except (zipfile.BadZipFile, NotImplementedError, EOFError, OSError, RuntimeError, UnicodeError, struct.error,
            zlib.error):
        raise ZipRefused(DAMAGED) from None
    finally:
        _one_at_a_time.release()


def _inspect(file, deadline: float) -> dict:
    count = _check_end_record(file)
    with zipfile.ZipFile(_Bounded(file)) as z:
        infos = z.infolist()
        if len(infos) != count:
            raise ZipRefused(DAMAGED)
        _check_list(infos, z.start_dir)
        names, kinds, skipped, candidates, secrets, files = [], set(), [], [], 0, 0
        for i in infos:
            parts = _parts(i.filename)
            folder = i.filename.replace("\\", "/").endswith("/")
            if not parts:                            # "./", the folder itself
                continue
            files += not folder
            if _secret(parts) or _secret(_parts(i.orig_filename) or parts):
                secrets += not folder
                continue
            names.append(i.filename)
            if _special(i):
                skipped.append((i.filename, LINK))
            elif _bad_name(i.filename) or _bad_name(i.orig_filename):
                skipped.append((i.filename, BAD_NAME))
            elif not folder and not _OTHER_PEOPLES & {p.lower() for p in parts[:-1]}:
                if parts[-1].lower() in _KINDS:
                    kinds.add(_KINDS[parts[-1].lower()])
                if parts[-1].lower().endswith((".json", ".yaml", ".yml")):
                    candidates.append((not _LIKELY.search(i.filename), len(parts), i.filename, i))
        importable, left = [], MAX_READ
        for _, _, name, i in sorted(candidates, key=lambda c: c[:3]):
            if i.compress_type not in (zipfile.ZIP_STORED, zipfile.ZIP_DEFLATED):    # the others unpack without a limit
                skipped.append((name, PACKING))
            elif i.file_size > MAX_READ_FILE:
                skipped.append((name, LARGE))
            elif i.file_size > left or len(importable) >= MAX_IMPORTABLE:
                skipped.append((name, LIMIT))
            else:
                data = _read(z, i, deadline)
                left -= len(data)
                try:
                    text = data.decode("utf-8-sig")
                except UnicodeDecodeError:
                    skipped.append((name, NOT_TEXT))
                    continue
                kind = _kind(text, name)
                if kind and _KEY_IN_TEXT.search(text):
                    skipped.append((name, HAS_KEY))
                elif kind:
                    importable.append({"name": _shown(name), "kind": kind, "text": text})
    return {"files": files, "bytes": sum(i.file_size for i in infos), "names": [_shown(n) for n in names[:MAX_SHOWN]],
            "kinds": sorted(kinds), "importable": importable, "secrets": secrets, "skipped_count": len(skipped),
            "skipped": [{"name": _shown(n), "reason": r} for n, r in skipped[:MAX_SHOWN]]}


def _read(z: zipfile.ZipFile, info: zipfile.ZipInfo, deadline: float) -> bytes:
    """One file, in small pieces. What comes out is counted: the size the ZIP claims is not trusted."""
    data = bytearray()
    with z.open(info) as f:
        while True:
            if time.monotonic() > deadline:
                raise ZipRefused(SLOW)
            piece = f.read(PIECE)
            if not piece:
                return bytes(data)
            data += piece
            if len(data) > MAX_READ_FILE:
                raise ZipRefused(BOMB)
