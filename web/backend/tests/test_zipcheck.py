"""Looking inside an uploaded ZIP without unpacking it. Every ZIP here is small, invented and made in memory. From
web/backend:

    ..\\..\\.venv\\Scripts\\python -m unittest tests.test_zipcheck -v
"""
import io
import json
import os
import random
import stat
import struct
import sys
import tempfile
import unittest
import warnings
import zipfile
from unittest import mock

from testbuddy.apiimport import import_text
from testbuddy_web import zipcheck
from testbuddy_web.zipcheck import ZipRefused, inspect

SPEC = json.dumps({"openapi": "3.0.0", "info": {"title": "Shop"}, "servers": [{"url": "http://x/"}],
                   "paths": {"/items": {"get": {"responses": {"200": {"description": "ok"}}}}}})
SPEC_YAML = "openapi: 3.0.0\ninfo: {title: Shop}\npaths: {/items: {get: {}}}\n"
POSTMAN = json.dumps({"info": {"name": "C", "schema": "https://schema.getpostman.com/collection/v2.1.0"},
                      "item": [{"name": "r", "request": {"method": "GET", "url": "http://x/items"}}]})
FLOW = "appId: com.example\n---\n- tapOn: Go\n"


def entry(name, mode=None, method=zipfile.ZIP_DEFLATED, attr=None):
    info = zipfile.ZipInfo("x")
    info.filename = name                             # exactly this name: ZipInfo("...") tidies it
    info.compress_type = method
    info.external_attr = attr if attr is not None else (mode or stat.S_IFREG | 0o644) << 16
    return info


def make(files, comment=b"") -> bytes:
    """A ZIP of {name or ZipInfo: text} or [(name, text), ...]."""
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w") as z, warnings.catch_warnings():
        warnings.simplefilter("ignore")              # duplicate names, on purpose
        for name, text in files.items() if isinstance(files, dict) else files:
            z.writestr(name if isinstance(name, zipfile.ZipInfo) else entry(name), text)
        z.comment = comment
    return out.getvalue()


def check(data: bytes) -> dict:
    return inspect(io.BytesIO(data))


def patch(data: bytes, signature: bytes, offset: int, fmt: str, *values, which=0) -> bytes:
    """data with a header field changed: the which-th record with this signature."""
    at = -1
    for _ in range(which + 1):
        at = data.index(signature, at + 1)
    out = bytearray(data)
    struct.pack_into(fmt, out, at + offset, *values)
    return bytes(out)


LOCAL, LISTED, END = b"PK\x03\x04", b"PK\x01\x02", b"PK\x05\x06"

# Python cannot take an audit hook away again, so it is added once and only listens while `seen` is a list.
seen = None
HOOKED = False


def listen(event, args):
    if seen is not None and event.split(".")[0] in ("open", "os", "shutil", "tempfile", "subprocess", "socket", "exec"):
        seen.append((event, args))


def writes(events):
    flags = os.O_WRONLY | os.O_RDWR | os.O_CREAT | os.O_APPEND | os.O_TRUNC
    return [(e, a) for e, a in events if e != "open" or set(str(a[1] or "")) & set("wax+") or (a[2] or 0) & flags]


class ZipCheckTests(unittest.TestCase):
    def refused(self, data, message):
        with self.assertRaises(ZipRefused) as e:
            check(data)
        self.assertEqual(str(e.exception), message)

    def skipped(self, files):
        return {s["name"]: s["reason"] for s in check(make(files))["skipped"]}

    # ------------------------------------------------------------------ what a person gets

    def test_ordinary_project(self):
        got = check(make({"shop/": "", "shop/package.json": "{}", "shop/docs/openapi.json": SPEC,
                          "shop/docs/api.yaml": SPEC_YAML, "shop/postman.json": POSTMAN, "shop/flows/buy.yml": FLOW,
                          "shop/src/index.js": "x", "shop/public/index.html": "<h1>Hi</h1>",
                          "shop/node_modules/lib/openapi.json": SPEC}, comment=b"made by a download button"))
        self.assertEqual({i["name"]: i["kind"] for i in got["importable"]},
                         {"shop/docs/openapi.json": "openapi", "shop/docs/api.yaml": "openapi",
                          "shop/postman.json": "postman", "shop/flows/buy.yml": "maestro"})
        self.assertEqual((got["files"], got["kinds"], got["skipped"], got["secrets"]), (8, ["node", "website"], [], 0))
        self.assertIn("shop/src/index.js", got["names"])
        for i in got["importable"]:                  # what it offers can be imported
            self.assertEqual(import_text(i["text"], i["name"])[0], i["kind"])

    def test_empty_zip(self):
        got = check(make({}))
        self.assertEqual((got["files"], got["importable"], got["names"]), (0, [], []))

    def test_zip_inside_a_zip_is_only_listed(self):
        got = check(make({"inner.zip": make({"openapi.json": SPEC})}))
        self.assertEqual((got["names"], got["importable"]), (["inner.zip"], []))

    # ------------------------------------------------------------------ names

    def test_names_that_escape_refuse_the_zip(self):
        for name in ("../openapi.json", "a/../../b.json", "..\\b.json", "a\\..\\..\\b.json", "/etc/a.json", "\\a.json",
                     "C:\\a.json", "c:a.json", "\\\\server\\share\\a.json", "//server/a.json", "a.json\0.txt",
                     "a/.. /b.json", "a/.../b.json"):
            with self.subTest(name):
                self.refused(make({"openapi.json": SPEC, entry(name): SPEC}), zipcheck.UNSAFE)

    def test_hidden_second_name_is_checked_too(self):
        """A ZIP can give a file another name in an extra field, which newer Pythons use."""
        import zlib
        name, other = "fine.json", b"../../evil.json"
        info = entry(name)
        info.extra = struct.pack("<HHBL", 0x7075, 5 + len(other), 1, zlib.crc32(name.encode())) + other
        data = make({info: SPEC})
        with zipfile.ZipFile(io.BytesIO(data)) as z:
            used = z.infolist()[0].filename
        if used == name:                             # this Python ignores the field: then the name is harmless
            self.assertEqual(check(data)["names"], [name])
        else:
            self.refused(data, zipcheck.UNSAFE)

    def test_duplicate_names_refuse_the_zip(self):
        for second in ("a/openapi.json", "a\\openapi.json", "./a/openapi.json", "a//openapi.json"):
            with self.subTest(second):
                self.refused(make([("a/openapi.json", SPEC), (entry(second), "{}")]), zipcheck.UNSAFE)

    def test_names_windows_cannot_use_are_skipped(self):
        bad = ["CON", "nul.json", "a/COM1.yaml", "lpt9.json", "a/aux /b.json", "a.json:stream", "a.json.", "b.json ",
               "what?.json", "x/" * 25 + "a.json", "n" * 250 + ".json"]
        got = check(make({**{entry(n): SPEC for n in bad}, "console.json": SPEC}))
        self.assertEqual([i["name"] for i in got["importable"]], ["console.json"])
        self.assertEqual({s["reason"] for s in got["skipped"]}, {zipcheck.BAD_NAME})
        self.assertEqual(got["skipped_count"], len(bad))

    def test_names_are_shown_as_plain_text(self):
        got = check(make({"a\u202egnp.txt": "x", "b\x1b[31m.txt": "x"}))
        self.assertEqual(got["names"], ["a\ufffdgnp.txt", "b\ufffd[31m.txt"])

    # ------------------------------------------------------------------ links, special files, secrets

    def test_links_and_special_files_are_never_read(self):
        files = {entry(f"{n}.json", mode): SPEC for n, mode in (
            ("link", stat.S_IFLNK | 0o777), ("pipe", stat.S_IFIFO | 0o644), ("device", stat.S_IFCHR | 0o644),
            ("disk", stat.S_IFBLK | 0o644), ("socket", stat.S_IFSOCK | 0o644))}
        files[entry("junction.json", attr=0x400)] = SPEC
        with mock.patch.object(zipcheck, "_read", side_effect=AssertionError("read")):
            got = check(make(files))
        self.assertEqual({s["name"]: s["reason"] for s in got["skipped"]},
                         {i.filename: zipcheck.LINK for i in files})

    def test_secret_files_are_never_read_or_named(self):
        secret = ["app/.env", "app/.env.local", "app/prod.env", ".npmrc", "id_rsa", "certs/server.key", "certs/a.PEM",
                  "live.properties", "my-credentials.json", "secrets.yaml", "service-account.json",
                  "Dev.postman_environment.json", ".aws/config.json", "client_secret.json", "api_key.json"]
        files = {n: "openapi: INVENTED-VALUE" for n in secret}
        with mock.patch.object(zipcheck, "_read", side_effect=AssertionError("read")):
            got = check(make({**files, "readme.txt": "x"}))
        self.assertEqual((got["secrets"], got["names"], got["skipped"]), (len(secret), ["readme.txt"], []))
        self.assertNotIn("INVENTED-VALUE", json.dumps(got))

    def test_importable_file_holding_a_key_is_not_offered(self):
        for key in ("-----BEGIN RSA PRIVATE KEY-----", "AKIA" + "A1B2" * 4, "ghp_" + "a1" * 18, "sk_live_" + "a1" * 10):
            with self.subTest(key[:8]):
                got = check(make({"openapi.json": SPEC.replace("Shop", key)}))
                self.assertEqual((got["importable"], got["skipped"]),
                                 ([], [{"name": "openapi.json", "reason": zipcheck.HAS_KEY}]))
                self.assertNotIn(key, json.dumps(got))

    # ------------------------------------------------------------------ limits

    def test_zip_size(self):
        data = make({"openapi.json": SPEC})
        with mock.patch.object(zipcheck, "MAX_ZIP", len(data)):
            check(data)
        with mock.patch.object(zipcheck, "MAX_ZIP", len(data) - 1):
            self.refused(data, zipcheck.TOO_BIG)

    def test_number_of_files(self):
        many = make({f"{n}.txt": "" for n in range(zipcheck.MAX_FILES)})
        self.assertEqual(check(many)["files"], zipcheck.MAX_FILES)
        self.assertEqual(len(check(many)["names"]), zipcheck.MAX_SHOWN)
        too_many = make({f"{n}.txt": "" for n in range(zipcheck.MAX_FILES + 1)})
        with mock.patch.object(zipfile, "ZipFile", side_effect=AssertionError("opened")):
            self.refused(too_many, zipcheck.TOO_MANY)

    def test_huge_list_is_refused_before_python_reads_it(self):
        size = zipcheck.MAX_LIST + 1
        data = b"\0" * size + struct.pack("<4s4H2LH", END, 0, 0, 1, 1, size, 0, 0)
        with mock.patch.object(zipfile, "ZipFile", side_effect=AssertionError("opened")):
            self.refused(data, zipcheck.TOO_MANY)

    def test_no_single_read_is_larger_than_the_list_may_be(self):
        """Even if the check above were fooled, Python's ZIP reader cannot load a huge list."""
        size = zipcheck.MAX_LIST + 1
        data = b"\0" * size + struct.pack("<4s4H2LH", END, 0, 0, 1, 1, size, 0, 0)
        with mock.patch.object(zipcheck, "_check_end_record", return_value=1):
            self.refused(data, zipcheck.TOO_MANY)
        f = zipcheck._Bounded(io.BytesIO(data))
        for n in (-1, None, size):
            with self.subTest(n), self.assertRaises(ZipRefused):
                f.read(n)

    def test_false_number_of_files(self):
        self.refused(patch(make({"a.txt": "", "b.txt": ""}), END, 8, "<HH", 1, 1), zipcheck.DAMAGED)

    def test_bombs_are_refused_without_unpacking(self):
        zeros = "0" * (2 * zipcheck.MB)
        with mock.patch.object(zipcheck, "_read", side_effect=AssertionError("read")):
            self.refused(make({"openapi.json": zeros}), zipcheck.BOMB)                       # one file
            self.refused(make({f"{n}.json": "0" * 900_000 for n in range(3)}), zipcheck.BOMB)      # together
            huge = patch(make({"a.txt": "x"}), LISTED, 20, "<LL", 3_000_000, 250 * zipcheck.MB)
            self.refused(huge, zipcheck.LARGE_INSIDE)

    def test_file_that_lies_about_its_size(self):
        """It says 100 bytes and holds 1,000,000: no more than 100 are taken, and the ZIP is refused."""
        data = make({"openapi.json": "0" * 1_000_000})
        data = patch(patch(data, LOCAL, 22, "<L", 100), LISTED, 24, "<L", 100)
        self.refused(data, zipcheck.DAMAGED)

    def test_what_comes_out_is_counted(self):
        with mock.patch.object(zipcheck, "MAX_READ_FILE", 100), zipfile.ZipFile(io.BytesIO(make({"a": "x" * 500}))) as z:
            with self.assertRaises(ZipRefused):
                zipcheck._read(z, z.infolist()[0], float("inf"))

    def test_large_and_numerous_files_are_skipped(self):
        big = random.Random(1).randbytes(zipcheck.MAX_READ_FILE).hex()
        self.assertEqual(self.skipped({"big.json": big}), {"big.json": zipcheck.LARGE})
        got = check(make({f"openapi{n:02}.json": SPEC for n in range(zipcheck.MAX_IMPORTABLE + 3)}))
        self.assertEqual((len(got["importable"]), got["skipped_count"]), (zipcheck.MAX_IMPORTABLE, 3))
        with mock.patch.object(zipcheck, "MAX_READ", len(SPEC) + 10):
            got = check(make({"openapi1.json": SPEC, "openapi2.json": SPEC}))
        self.assertEqual((len(got["importable"]), got["skipped"]),
                         (1, [{"name": "openapi2.json", "reason": zipcheck.LIMIT}]))

    def test_time_limit(self):
        with mock.patch.object(zipcheck, "MAX_SECONDS", -1):
            self.refused(make({"openapi.json": SPEC}), zipcheck.SLOW)

    def test_one_at_a_time_and_free_again_after_a_refusal(self):
        data = make({"openapi.json": SPEC})
        with zipcheck._one_at_a_time:
            self.refused(data, zipcheck.BUSY)
        self.refused(b"not a zip", zipcheck.DAMAGED)
        self.assertEqual(len(check(data)["importable"]), 1)

    # ------------------------------------------------------------------ formats and damage

    def test_other_packing_is_never_unpacked(self):
        with mock.patch.object(zipcheck, "_read", side_effect=AssertionError("read")):
            self.assertEqual(self.skipped({entry("a.json", method=zipfile.ZIP_BZIP2): SPEC,
                                           entry("b.json", method=zipfile.ZIP_LZMA): SPEC}),
                             {"a.json": zipcheck.PACKING, "b.json": zipcheck.PACKING})

    def test_password_and_zip64(self):
        data = make({"openapi.json": SPEC})
        self.refused(patch(patch(data, LOCAL, 6, "<H", 1), LISTED, 8, "<H", 1), zipcheck.PASSWORD)
        self.refused(patch(data, END, 8, "<HH", 0xFFFF, 0xFFFF), zipcheck.ZIP64)
        at = data.index(END)
        self.refused(data[:at] + b"PK\x06\x07" + b"\0" * 16 + data[at:], zipcheck.ZIP64)

    def test_files_sharing_the_same_bytes(self):
        data = make({"a.json": SPEC, "b.json": SPEC})
        self.refused(patch(data, LISTED, 42, "<L", 0, which=1), zipcheck.DAMAGED)

    def test_damaged_files(self):
        data = make({"openapi.json": SPEC})
        for name, bad in {"empty": b"", "text": b"hello", "cut": data[:-10], "half": data[:len(data) // 2],
                          "something before": b"MZ" + data, "something after": data + b"x",
                          "other name inside": data.replace(b"openapi.json", b"openapi.jsom", 1),
                          "wrong checksum": patch(data, LISTED, 16, "<L", 1)}.items():
            with self.subTest(name):
                self.refused(bad, zipcheck.DAMAGED)

    def test_random_damage_never_crashes(self):
        data = make({"docs/openapi.json": SPEC, "flow.yaml": FLOW, "a.txt": "x" * 200}, comment=b"note")
        rng = random.Random(8)
        with warnings.catch_warnings():
            warnings.simplefilter("ignore")
            for n in range(1500):
                bad = bytearray(data)
                for _ in range(rng.randint(1, 6)):
                    bad[rng.randrange(len(bad))] = rng.randrange(256)
                try:
                    check(bytes(bad))
                except ZipRefused:
                    pass
                except Exception as e:
                    self.fail(f"damage {n}: {type(e).__name__}: {e}")

    # ------------------------------------------------------------------ nothing is written or run

    def test_nothing_is_written_to_disk_or_run(self):
        global seen, HOOKED
        if not HOOKED:
            sys.addaudithook(listen)
            HOOKED = True
        data = make({"package.json": '{"scripts": {"install": "echo hi"}}', "setup.py": "print('hi')",
                     "openapi.json": SPEC, "flow.yaml": FLOW, "postman.json": POSTMAN, ".env": "A=b",
                     entry("link.json", stat.S_IFLNK | 0o777): "/etc/passwd"})
        bomb = make({"openapi.json": "0" * (2 * zipcheck.MB)})
        check(data)                                  # modules Python loads on first use are loaded now
        with tempfile.TemporaryDirectory() as folder:
            here = os.getcwd()
            os.chdir(folder)
            try:
                seen = []
                with open("control.txt", "w"):       # the listener does notice a write
                    pass
                control, seen = seen, []
                got = check(data)
                with self.assertRaises(ZipRefused):
                    check(bomb)
                events, seen = seen, None
                left = os.listdir(folder)
            finally:
                seen = None
                os.chdir(here)
        self.assertEqual(len(writes(control)), 1)
        self.assertEqual(len(got["importable"]), 3)
        self.assertEqual(writes(events), [])
        self.assertEqual(left, ["control.txt"])


if __name__ == "__main__":
    unittest.main()
