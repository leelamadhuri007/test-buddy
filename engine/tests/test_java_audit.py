"""The Java vulnerability audit, and CI's checked downloads with a limited retry (requirements/java_audit.py and
download.py). Every server here is on this computer: no internet, and nothing is installed.

    cd engine
    python -m unittest tests.test_java_audit
"""
import contextlib
import errno
import hashlib
import http.server
import io
import json
import re
import shlex
import shutil
import ssl
import tempfile
import threading
import unittest
import urllib.error
from pathlib import Path
from unittest import mock

from tests.test_python_version import ROOT, load

JAR, GOOD = "selenium-server-9.9.9.jar", b"a good jar" * 1000
HASH = hashlib.sha256(GOOD).hexdigest()


class LocalServer(unittest.TestCase):
    """self.answers: what the local server says, one per request (the last one is repeated). An answer is an HTTP status,
    the bytes of a file, or "cut" / "drop" for a connection lost halfway / at once. self.files, when set, is used instead:
    {path: such a list}; a HEAD request gets the last answer of the list."""

    def setUp(self):
        self.java_audit = load("java_audit")
        self.download = self.java_audit.download
        self.answers, self.files, self.requests, self.waits, self.headers = [404], None, [], [], {}
        test = self

        class Handler(http.server.BaseHTTPRequestHandler):
            def do_GET(self):
                answers = test.answers if test.files is None else test.files.get(self.path, [404])
                answer = answers[-1] if test.files and self.command == "HEAD" else \
                    answers.pop(0) if len(answers) > 1 else answers[0]
                test.requests.append((self.command, self.path))
                if answer == "drop":
                    self.close_connection = True
                    return
                body = GOOD if answer == "cut" else answer if isinstance(answer, bytes) else b""
                self.send_response(answer if isinstance(answer, int) else 200)
                self.send_header("Content-Length", str(len(body)))
                for header in test.headers.items():
                    self.send_header(*header)
                self.end_headers()
                if self.command != "HEAD":
                    self.wfile.write(body[:100] if answer == "cut" else body)

            do_HEAD = do_GET

            def log_message(self, *args):
                pass

        server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        self.url = f"http://127.0.0.1:{server.server_port}"
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = Path(tmp.name)
        self.printed = io.StringIO()
        for patch in (mock.patch.object(self.download.time, "sleep", self.waits.append),
                      contextlib.redirect_stdout(self.printed), contextlib.redirect_stderr(self.printed)):
            patch.__enter__()
            self.addCleanup(patch.__exit__, None, None, None)


class DownloadTests(LocalServer):

    def get(self, *answers, checksum=HASH):
        """download() from the local server; the file it made, or None after a failure."""
        self.answers[:] = answers
        target = self.tmp / "grid.jar"
        target.write_bytes(b"left over from before")
        with mock.patch.object(self.download, "checksum_for", lambda *a: (f"{self.url}/{JAR}", checksum)):
            try:
                self.download.download(JAR, target)
            except self.download.Failed as error:
                self.error = str(error)
                self.assertEqual(list(self.tmp.iterdir()), [])           # nothing is left that could be run
                return None
        self.assertEqual(list(self.tmp.iterdir()), [target])
        return target.read_bytes()

    def test_a_file_with_the_right_checksum_is_kept(self):
        self.assertEqual(self.get(GOOD), GOOD)
        self.assertEqual(len(self.requests), 1)

    def test_a_wrong_checksum_is_deleted_and_not_tried_again(self):
        self.assertIsNone(self.get(b"not the jar", GOOD))
        self.assertIn("WRONG CHECKSUM", self.error)
        self.assertIn(HASH, self.error)
        self.assertEqual(len(self.requests), 1)

    def test_temporary_failures_are_tried_again(self):
        self.assertEqual(self.get(503, "drop", "cut", GOOD), GOOD)
        self.assertEqual(self.waits, [5, 15, 30])
        self.assertIn("HTTP 503", self.printed.getvalue())
        self.assertIn("of 10000 bytes arrived", self.printed.getvalue())  # half a file is a lost connection
        for status in (408, 500, 502, 504):
            self.assertEqual(self.get(status, GOOD), GOOD, status)
        self.assertEqual(self.waits[3:], [5] * 4)

    def test_too_many_requests_waits_longer_and_ends(self):
        self.assertEqual(self.get(429, 429, 429, GOOD), GOOD)
        self.assertEqual(self.waits, [60, 120, 180])
        self.waits.clear()
        self.requests.clear()
        self.download._waited = 0                                        # as in a new run of the program
        self.assertIsNone(self.get(429))
        self.assertEqual((len(self.requests), self.waits), (4, [60, 120, 180]))
        self.assertIn("HTTP 429 (too many requests)", self.error)

    def test_the_wait_the_server_asks_for(self):
        for asked, waited in (("90", 90), ("7", 60), ("99999", 180), ("Wed, 21 Oct 2026 07:28:00 GMT", 60), ("-5", 60), ("", 60)):
            self.waits.clear()
            self.download._waited, self.headers = 0, {"Retry-After": asked}
            self.assertEqual(self.get(429, GOOD), GOOD)
            self.assertEqual(self.waits, [waited], asked)

    def test_all_waits_of_one_run_have_a_limit(self):
        self.assertEqual(self.get(429, 429, 429, GOOD), GOOD)
        self.assertIsNone(self.get(429))                                  # 360 seconds are used: 60 more, then it ends
        self.assertEqual(self.waits, [60, 120, 180, 60])
        self.assertIn("the limit is 420", self.error)
        self.assertLessEqual(sum(self.waits), self.download.MAX_WAIT)

    def test_a_server_that_does_not_answer_is_tried_again(self):
        answers = [TimeoutError("timed out"), urllib.error.URLError(TimeoutError("timed out")),
                   urllib.error.URLError(OSError("no such host")), urllib.error.URLError(OSError("refused"))]
        with mock.patch.object(self.download.urllib.request, "urlopen", side_effect=answers) as urlopen:
            self.assertIsNone(self.get(GOOD))
        self.assertEqual(urlopen.call_count, 4)

    def test_the_retries_end(self):
        self.assertIsNone(self.get(503))
        self.assertEqual(len(self.requests), 4)
        self.assertIn("gave up after 4 attempts", self.error)

    def test_permanent_failures_stop_at_once(self):
        for status in (400, 401, 403, 404, 410):
            self.requests.clear()
            self.assertIsNone(self.get(status, GOOD))
            self.assertIn(f"HTTP {status}", self.error)
            self.assertEqual(len(self.requests), 1, status)
        bad = urllib.error.URLError(ssl.SSLCertVerificationError("self-signed"))
        with mock.patch.object(self.download.urllib.request, "urlopen", side_effect=bad) as urlopen:
            self.assertIsNone(self.get(GOOD))
        self.assertEqual(urlopen.call_count, 1)
        self.assertEqual(self.waits, [])

    def test_a_full_disk_stops_at_once(self):
        real, full = open, OSError(errno.ENOSPC, "No space left on device")

        def on_write(*args):
            out = real(*args)
            return mock.Mock(__enter__=lambda _: mock.Mock(write=mock.Mock(side_effect=full)), __exit__=lambda *_: out.close())

        def on_close(*args):                                             # the last bytes are only written here
            out = real(*args)

            def leave(*_):
                out.close()
                raise full
            return mock.Mock(__enter__=lambda _: out, __exit__=leave)

        for name, broken in (("write", on_write), ("close", on_close), ("open", mock.Mock(side_effect=full))):
            self.requests.clear()
            with mock.patch.object(self.download, "open", broken, create=True):
                self.assertIsNone(self.get(GOOD))
            self.assertIn("on this computer", self.error, name)
            self.assertIn("No space left on device", self.error, name)
            self.assertLessEqual(len(self.requests), 1, name)
            self.assertEqual(self.waits, [], name)


class ChecksumListTests(LocalServer):

    def refused(self, text):
        listing = self.tmp / "list.sha256"
        if text is not None:
            listing.write_text(text, encoding="utf-8")
        with mock.patch.object(self.download.urllib.request, "urlopen") as urlopen, \
                self.assertRaises(self.download.Failed) as caught:
            self.download.download(JAR, self.tmp / "grid.jar", listing)
        urlopen.assert_not_called()
        self.assertFalse((self.tmp / "grid.jar").exists())
        return str(caught.exception)

    def test_no_checksum_means_no_download(self):
        self.assertIn("is missing", self.refused(None))
        self.assertIn("no checksum for", self.refused(""))
        self.assertIn("no checksum for", self.refused(f"# {HASH}  https://example.com/{JAR}\n"))
        self.assertIn("no checksum for", self.refused(f"{HASH}  https://example.com/other-{JAR}\n"))

    def test_an_unusable_entry_means_no_download(self):
        for checksum, scheme in (("", "https"), ("abc123", "https"), ("z" * 64, "https"), (HASH, "http")):
            self.assertIn("is not '<SHA-256>", self.refused(f"{checksum}  {scheme}://example.com/{JAR}\n"))

    def test_the_command_fails_without_a_checksum(self):
        self.assertEqual(self.download.main(["file", "unknown.jar", str(self.tmp / "x.jar")]), 1)
        self.assertIn("no checksum for unknown.jar", self.printed.getvalue())


class MavenTests(LocalServer):
    """What Maven prints decides whether it runs again."""

    def run_maven(self, *outputs):
        results = [mock.Mock(returncode=int("[ERROR]" in text), stdout=text) for text in outputs]
        with mock.patch.object(self.download.shutil, "which", return_value="mvn"), \
                mock.patch.object(self.download, "CENTRAL", self.url), \
                mock.patch.object(self.download.subprocess, "run", side_effect=results) as run:
            try:
                self.download.maven(["-q", "test-compile"])
                return True, run
            except self.download.Failed as error:
                self.error = str(error)
                return False, run

    def missing(self):                           # the message of 2026-12-13, when Maven Central had the file all along
        return ("[ERROR] Non-resolvable import POM: The following artifacts could not be resolved: "
                "org.example:the-bom:pom:4.54.0 (absent): Could not find artifact org.example:the-bom:pom:4.54.0 "
                f"in central ({self.url}/maven2) @ line 17, column 19")

    def test_a_file_the_repository_does_have_is_tried_again(self):
        self.answers[:] = [200]
        ok, run = self.run_maven(self.missing(), "fine")
        self.assertTrue(ok)
        self.assertEqual(self.requests, [("HEAD", "/maven2/org/example/the-bom/4.54.0/the-bom-4.54.0.pom")])
        self.assertNotIn("-U", run.call_args_list[0][0][0])
        self.assertIn("-U", run.call_args_list[1][0][0])              # or Maven would not look again

    def test_a_file_that_really_is_missing_stops_at_once(self):
        ok, run = self.run_maven(self.missing())
        self.assertFalse(ok)
        self.assertEqual((run.call_count, self.waits), (1, []))

    def test_temporary_transfer_problems_are_tried_again(self):
        for problem in ("status code: 503, reason phrase: Service Unavailable (503)",
                        "Connect to repo.example:443 failed: Connection timed out", "Read timed out", "Connection reset",
                        "repo.example: Unknown host repo.example"):
            ok, run = self.run_maven(f"[ERROR] Could not transfer artifact a:b:jar:1 from/to central (https://x): {problem}", "ok")
            self.assertTrue(ok, problem)
            self.assertEqual(run.call_count, 2, problem)
        self.assertEqual(set(self.waits), {5})

    def test_too_many_requests_waits_longer_and_ends(self):
        busy = "[ERROR] Could not transfer artifact a:b:pom:1 from/to central (https://x): status code: 429, reason phrase: Too Many"
        ok, run = self.run_maven(busy, busy, busy, "ok")
        self.assertEqual((ok, run.call_count, self.waits), (True, 4, [60, 120, 180]))
        self.waits.clear()
        self.download._waited = 0
        ok, run = self.run_maven(*[busy] * 9)
        self.assertEqual((ok, run.call_count, self.waits), (False, 4, [60, 120, 180]))
        ok, run = self.run_maven(busy + "\n[ERROR] COMPILATION ERROR :")
        self.assertEqual((ok, run.call_count), (False, 1))

    def test_a_missing_version_list_is_looked_into(self):
        """Maven says the same for a refused download (429) and for a list that does not exist."""
        said = "[ERROR] No versions available for org.example:thing:jar:[1.0.0,2.0.0) within specified range"
        for answer, again, waits in ((429, True, [60]), (503, True, [5]), (200, True, [5]), (404, False, []), (403, False, [])):
            self.answers[:] = [answer]
            self.requests.clear()
            self.waits.clear()
            ok, run = self.run_maven(said, "ok")
            self.assertEqual((ok, run.call_count, self.waits), (again, 1 + again, waits), answer)
            self.assertEqual(self.requests, [("HEAD", "/org/example/thing/maven-metadata.xml")])

    def test_the_retries_end(self):
        ok, run = self.run_maven(*["[ERROR] Read timed out"] * 9)
        self.assertEqual((ok, run.call_count), (False, 4))

    def test_permanent_problems_stop_at_once(self):
        for problem in ("[ERROR] COMPILATION ERROR :\n[ERROR] Foo.java:[3,9] cannot find symbol",
                        "[WARNING] Read timed out\n[ERROR] COMPILATION ERROR :",
                        "[ERROR] Could not transfer artifact a:b:jar:1 from/to x (https://x): status code: 403, reason phrase: no",
                        "[ERROR] PKIX path building failed: Connection reset", "[ERROR] Unknown lifecycle phase",
                        "[ERROR] Could not transfer artifact a:b:jar:1 from/to x (https://x): Checksum validation failed, expected '1'",
                        "[ERROR] Could not transfer artifact a:b:jar:1 from/to x (https://x): No space left on device",
                        "[ERROR] Read timed out\n[ERROR] a.jar: No space left on device"):
            ok, run = self.run_maven(problem)
            self.assertEqual((ok, run.call_count), (False, 1), problem)

    def test_the_commands_of_the_workflow(self):
        text = (ROOT / ".github" / "workflows" / "test-buddy.yml").read_text(encoding="utf-8")
        commands = re.findall(r"python \S*requirements/(download\.py maven .*)", text)
        self.assertEqual(len(commands), 2)
        for command in commands:
            _, *arguments = shlex.split(command)
            for code in (0, 1):
                result = mock.Mock(returncode=code, stdout="[ERROR] COMPILATION ERROR" if code else "")
                with mock.patch.object(self.download.shutil, "which", return_value="mvn"), \
                        mock.patch.object(self.download.subprocess, "run", return_value=result) as run:
                    self.assertEqual(self.download.main(arguments), code, command)          # a failure fails the CI step
                run.assert_called_once()
                self.assertEqual(run.call_args[0][0], [
                    "mvn", "-C", "-Daether.connector.requestTimeout=60000",
                    "-Daether.connector.http.retryHandler.serviceUnavailable=503", *arguments[1:]])

    def real_maven(self, *pom, checksum=None):
        """"download.py maven validate" with the real Maven on a project whose parent is on the local server."""
        parent = b"""<project><modelVersion>4.0.0</modelVersion><groupId>org.example</groupId><artifactId>parent</artifactId>
            <version>1</version><packaging>pom</packaging></project>"""
        self.files = {"/org/example/parent/1/parent-1.pom": [*pom, parent],
                      "/org/example/parent/1/parent-1.pom.sha1": [(checksum or hashlib.sha1(parent).hexdigest()).encode()]}
        (self.tmp / "pom.xml").write_text("""<project><modelVersion>4.0.0</modelVersion><parent><groupId>org.example</groupId>
            <artifactId>parent</artifactId><version>1</version><relativePath/></parent><artifactId>child</artifactId>
            <packaging>pom</packaging></project>""", encoding="utf-8")
        (self.tmp / "settings.xml").write_text(f"""<settings><mirrors><mirror><id>here</id><mirrorOf>*</mirrorOf>
            <url>{self.url}</url></mirror></mirrors></settings>""", encoding="utf-8")
        with mock.patch.object(self.download, "CENTRAL", self.url):
            return self.download.main(["maven", "-B", "-s", str(self.tmp / "settings.xml"), "-f", str(self.tmp / "pom.xml"),
                                       f"-Dmaven.repo.local={self.tmp / 'm2'}", "validate"])

    @unittest.skipUnless(shutil.which("mvn"), "Maven is not on this computer")
    def test_real_maven_tries_a_wrongly_missing_file_again(self):
        self.assertEqual(self.real_maven(404), 0, self.printed.getvalue())
        self.assertEqual(self.waits, [5])
        self.assertIn("but the repository has it", self.printed.getvalue())

    @unittest.skipUnless(shutil.which("mvn"), "Maven is not on this computer")
    def test_real_maven_refuses_a_wrong_checksum_at_once(self):
        self.assertEqual(self.real_maven(checksum="0" * 40), 1, self.printed.getvalue())
        self.assertEqual(self.waits, [])
        self.assertIn("Checksum validation failed", self.printed.getvalue())

    @unittest.skipUnless(shutil.which("mvn"), "Maven is not on this computer")
    def test_real_maven_waits_after_too_many_requests(self):
        self.assertEqual(self.real_maven(429), 0, self.printed.getvalue())
        self.assertEqual(self.waits, [60])
        asked = [path for method, path in self.requests if path.endswith(".pom")]
        self.assertEqual(len(asked), 2)                                  # Maven did not ask again by itself in between

    @unittest.skipUnless(shutil.which("mvn"), "Maven is not on this computer")
    def test_real_maven_with_and_without_kept_files(self):
        folder = self.tmp / "m2"
        saved = folder / "org" / "example" / "parent" / "1" / "parent-1.pom"

        def run():
            self.requests.clear()
            self.assertEqual(self.download.main(["maven-cache", str(folder)]), 0)
            self.assertEqual(self.real_maven(), 0, self.printed.getvalue())
            return len([path for _, path in self.requests if path.endswith(".pom")])

        self.assertEqual(run(), 1)                                       # nothing kept yet: downloaded
        self.assertEqual(run(), 0)                                       # kept: not downloaded
        good = saved.read_bytes()
        saved.write_bytes(good + b"<!-- changed -->")
        self.assertEqual(run(), 1)                                       # changed: deleted and downloaded again
        self.assertEqual(saved.read_bytes(), good)


class MavenCacheTests(LocalServer):
    """What CI kept from an earlier run is checked before Maven uses it."""

    def keep(self, name, content=b"x", checksum=None):
        path = self.tmp / "m2" / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(content)
        if checksum is not None:
            path.with_name(path.name + ".sha1").write_text(checksum, encoding="utf-8")
        return path

    def check(self):
        self.assertEqual(self.download.main(["maven-cache", str(self.tmp / "m2")]), 0)
        return sorted(p.name for p in (self.tmp / "m2").rglob("*") if p.is_file())

    def test_only_files_with_the_right_checksum_stay(self):
        right = hashlib.sha1(b"x").hexdigest()
        for number, checksum in enumerate((right, right.upper() + "  a.jar\n", "0" * 40, "", right[:39], None)):
            self.keep(f"a/{number}/a-{number}.jar", b"x", checksum)
        self.assertEqual(self.check(), ["a-0.jar", "a-0.jar.sha1", "a-1.jar", "a-1.jar.sha1"])
        self.assertIn("2 with the right checksum, 4 deleted", self.printed.getvalue())

    def test_version_lists_are_never_used_again(self):
        right = hashlib.sha1(b"x").hexdigest()
        self.keep("a/a/maven-metadata-central.xml", b"x", right)
        self.keep("a/a/maven-metadata-perfecto.xml", b"x", right)
        self.keep("a/a/resolver-status.properties")
        self.keep("a/a/1/_remote.repositories")
        self.keep("a/a/1/a-1.pom", b"x", right)
        self.assertEqual(self.check(), ["_remote.repositories", "a-1.pom", "a-1.pom.sha1"])

    def test_no_kept_files_is_fine(self):
        self.assertEqual(self.download.main(["maven-cache", str(self.tmp / "nothing")]), 0)
        (self.tmp / "m2").mkdir()
        self.assertEqual(self.check(), [])

    def test_a_file_that_cannot_be_deleted_fails(self):
        self.keep("a/a/1/a-1.jar", b"x", "0" * 40)
        with mock.patch.object(self.download.Path, "unlink", side_effect=PermissionError("in use")):
            self.assertEqual(self.download.main(["maven-cache", str(self.tmp / "m2")]), 1)


class JavaAuditTests(LocalServer):
    """java_audit.py with Maven and the advisory database replaced: nothing can be left out or hidden."""

    BAD = ("com.fasterxml.jackson.core:jackson-databind", "2.18.2")

    def run_audit(self, vulnerable=(BAD,), packages=None, results=None, known_bad=True, page=False, odd=None):
        audit, self.asked, self.trees = self.java_audit, [], []
        listed = set(vulnerable) | ({audit.KNOWN_BAD} if known_bad else set())

        def maven(arguments):
            pom = Path(arguments[arguments.index("-f") + 1])
            self.trees.append(pom)
            text = pom.read_text(encoding="utf-8")
            direct = re.findall(r"<groupId>(.+?)</groupId>\s*<artifactId>(.+?)</artifactId>\s*<version>(.+?)</version>",
                                text.split("</dependencyManagement>")[-1].partition("<dependencies>")[2])
            tree = {"children": [{"groupId": g, "artifactId": a, "version": v, "children": [
                {"groupId": "indirect", "artifactId": a, "version": "1"}]} for g, a, v in direct]}
            if packages is not None:
                tree = {"children": packages}
            out = next(x for x in arguments if x.startswith("-DoutputFile="))
            Path(out.partition("=")[2]).write_text(json.dumps(tree), encoding="utf-8")

        def fetch(url, data):
            self.assertEqual(url, "https://api.osv.dev/v1/querybatch")
            answer = []
            for q in json.loads(data)["queries"]:
                self.assertEqual(q["package"]["ecosystem"], "Maven")
                package = (q["package"]["name"], q["version"])
                self.asked.append(package)
                if page and package in listed and "page_token" not in q:
                    answer.append({"next_page_token": "more"})
                else:
                    answer.append({"vulns": [{"id": "GHSA-test"}]} if package in listed else {})
            if odd is not None:                          # one package gets an unusable answer, all others a good one
                answer[self.asked.index(("com.fasterxml.jackson.core:jackson-databind", "2.23.1"))] = odd[0]
            return json.dumps({"results": answer if results is None else results}).encode()

        record = {"aliases": ["CVE-2026-1"], "affected": [{"package": {"name": self.BAD[0]}, "ranges": [
            {"events": [{"introduced": "0"}, {"fixed": "2.23.1"}]}]}]}
        with mock.patch.object(self.download, "maven", maven), mock.patch.object(self.download, "fetch", fetch), \
                mock.patch.object(audit.audit, "osv_record", lambda _: record), \
                mock.patch.object(audit.audit, "severity", lambda *a: "HIGH"), \
                mock.patch.dict("os.environ", {"GITHUB_STEP_SUMMARY": str(self.tmp / "summary.md")}):
            return audit.main()

    def old_jackson(self):
        """The customer snippet of the Cucumber export as it was before E3.1."""
        copy = self.tmp / "repo"
        for name in [f"{p}/pom.xml" for p in self.java_audit.PROJECTS] + [f for f, _ in self.java_audit.SNIPPETS.values()]:
            (copy / name).parent.mkdir(parents=True, exist_ok=True)
            text = (ROOT / name).read_text(encoding="utf-8")
            (copy / name).write_text(text.replace("2.23.1", "2.18.2") if name.endswith("cucumber.py") else text, encoding="utf-8")
        return mock.patch.object(self.java_audit, "ROOT", copy)

    def test_every_project_and_snippet_is_checked_with_indirect_packages(self):
        self.assertEqual(self.run_audit(), 0)
        self.assertEqual(len(self.trees), 5)
        projects = {*ROOT.glob("*/pom.xml"), *ROOT.glob("engine/tests/*/pom.xml")}       # a new one must be added too
        self.assertEqual(len(projects), 3)
        self.assertEqual(set(self.trees[:3]), projects)
        self.assertIn(("com.fasterxml.jackson.core:jackson-databind", "2.23.1"), self.asked)
        self.assertIn(("indirect:jackson-databind", "1"), self.asked)
        self.assertIn("No known vulnerabilities", self.printed.getvalue())

    def test_a_vulnerable_snippet_fails_and_is_shown(self):
        for page in (False, True):
            with self.old_jackson():
                self.assertEqual(self.run_audit(page=page), 1)
            shown = self.printed.getvalue()
            self.assertIn("com.fasterxml.jackson.core:jackson-databind:2.18.2  GHSA-test  severity: HIGH", shown)
            self.assertIn("aliases: CVE-2026-1\n    fixed in: 2.23.1\n    used by: Cucumber export (customers)\n", shown)
            self.assertNotIn("No known vulnerabilities", shown)
            self.assertIn("| 2.18.2 | GHSA-test | CVE-2026-1 |", (self.tmp / "summary.md").read_text(encoding="utf-8"))

    def test_an_incomplete_audit_is_a_failure_not_an_all_clear(self):
        cases = {"finds no packages": {"packages": []}, "short answer": {"results": [{}]}, "no answer": {"results": []},
                 "known vulnerability not reported": {"known_bad": False}}
        for name, case in cases.items():
            self.assertEqual(self.run_audit(**case), 2, name)
        with mock.patch.object(self.java_audit, "SNIPPETS", {"gone": ("README.md", "no such text")}):
            self.assertEqual(self.run_audit(), 2)
        with mock.patch.object(self.java_audit.audit, "_osv_failures", ["GHSA-test: HTTP 500"]):
            self.assertEqual(self.run_audit(), 2)
        self.assertEqual(self.printed.getvalue().count("INCOMPLETE"), 6)

    def test_every_run_looks_every_package_up_again(self):
        self.assertEqual(self.run_audit(), 0)
        first = self.asked
        self.assertEqual(self.run_audit(vulnerable=[("io.appium:java-client", "11.1.0")]), 1)       # published in between
        self.assertEqual(self.asked, first)

    def test_one_unusable_answer_is_never_a_clean_package(self):
        for odd in (None, [], "", 0, "error", {"error": "internal"}, {"code": 13, "message": "x"}, {"vulns": None}, {"vulns": {}},
                    {"vulns": "GHSA-1"}, {"vulns": [None]}, {"vulns": [{}]}, {"vulns": [{"id": ""}]}, {"vulns": [{"id": 5}]},
                    {"vulns": [], "error": "x"}, {"next_page_token": None}, {"next_page_token": ""}):
            self.printed.truncate(0)
            self.assertEqual(self.run_audit(odd=[odd]), 2, odd)
            shown = self.printed.getvalue()
            self.assertIn("OSV's answer for com.fasterxml.jackson.core:jackson-databind 2.23.1 is not usable", shown, odd)
            self.assertNotIn("No known vulnerabilities", shown, odd)

    def test_a_missing_last_answer_fails(self):
        packages = {("zz:last", "1")}                                  # asked after the known-bad package, which is answered
        answer = json.dumps({"results": [{"vulns": [{"id": "GHSA-test"}]}]}).encode()
        with mock.patch.object(self.download, "fetch", return_value=answer), self.assertRaises(self.download.Failed) as caught:
            self.java_audit.known_vulnerabilities(packages)
        self.assertIn("did not answer all 2 questions", str(caught.exception))

    def test_an_unusable_answer_as_a_whole_fails(self):
        for text in (b"", b"<html>busy</html>", b"null", b"[]", b"{}", b'{"results": null}', b'{"results": {}}', b'{"message": "x"}'):
            with mock.patch.object(self.download, "fetch", return_value=text), self.assertRaises((self.download.Failed, ValueError)):
                self.java_audit.known_vulnerabilities({self.BAD})
            with mock.patch.object(self.java_audit, "resolved", return_value={self.BAD}), \
                    mock.patch.object(self.download, "fetch", return_value=text):
                self.assertEqual(self.java_audit.main(), 2, text)

    def test_maven_or_database_failures_fail_the_audit(self):
        for broken in ("maven", "fetch"):
            real = mock.Mock(side_effect=self.download.Failed("broken"))
            with mock.patch.object(self.java_audit, "resolved" if broken == "maven" else "known_vulnerabilities", real):
                self.assertEqual(self.run_audit(), 2, broken)


class WorkflowTests(unittest.TestCase):

    def setUp(self):
        self.text = (ROOT / ".github" / "workflows" / "test-buddy.yml").read_text(encoding="utf-8")
        self.jobs = dict(re.findall(r"(?ms)^  ([a-z-]+):\n(.*?)(?=^  \S|\Z)", self.text.partition("\njobs:\n")[2]))

    def test_maven_downloads_are_kept_and_checked_before_maven_runs(self):
        keys = {}
        for job, first_use in (("tests", "download.py maven -q"), ("dependency-audit", "run: python requirements/java_audit.py\n")):
            text = self.jobs[job]
            self.assertEqual(text.count("uses: actions/cache@"), 1, job)
            self.assertRegex(text, r"uses: actions/cache@[0-9a-f]{40}  # v\d+\.\d+\.\d+\n")
            step = text[text.index("uses: actions/cache@"):].partition("      - ")[0]
            self.assertRegex(step, r"(?m)^          path: ~/\.m2/repository$")                 # Maven's files only
            keys[job] = re.search(r"key: (\S+?)\$\{\{ runner\.os \}\}-\$\{\{ hashFiles\((.*?)\) \}\}\n", step)
            self.assertIn(f"restore-keys: {keys[job][1]}${{{{ runner.os }}}}-\n", step)
            check = text.index("run: python requirements/download.py maven-cache ~/.m2/repository\n")
            self.assertLess(text.index("uses: actions/cache@"), check)
            self.assertLess(check, text.index(first_use))
            self.assertNotIn("cache-hit", text)                           # no step is left out because of the cache
            self.assertNotRegex(text, r"(?m)^        if:")
        self.assertNotEqual(keys["tests"][1], keys["dependency-audit"][1])
        audit = load("java_audit")
        wanted = {f"{p}/pom.xml" for p in audit.PROJECTS} | {file for file, _ in audit.SNIPPETS.values()} | {"requirements/java_audit.py"}
        self.assertEqual(set(re.findall(r"'(.+?)'", keys["dependency-audit"][2])), wanted)
        for files in (keys["tests"][2], keys["dependency-audit"][2]):
            for file in re.findall(r"'(.+?)'", files):
                self.assertTrue((ROOT / file).is_file(), file)

    def test_the_waits_fit_in_the_jobs(self):
        download = load("download")
        self.assertLessEqual(sum(download.BUSY_WAITS), download.MAX_WAIT)
        minutes = int(re.search(r"timeout-minutes: (\d+)", self.jobs["dependency-audit"])[1])
        self.assertLess(download.MAX_WAIT / 60, minutes / 2)

    def test_the_audit_is_part_of_the_required_check(self):
        self.assertRegex(self.jobs["dependency-audit"], r"(?m)^        run: python requirements/java_audit\.py$")
        self.assertNotIn("|| true", self.text)

    def test_the_grid_is_checked_before_it_runs(self):
        check = re.search(r'download\.py file (selenium-server-(\S+)\.jar) "\$RUNNER_TEMP/selenium-server\.jar"\n', self.text)
        self.assertLess(check.start(), self.text.index("java -jar"))
        self.assertNotRegex(self.text, r"curl.*\.jar")
        url, _ = load("download").checksum_for(check[1])
        self.assertEqual(url, f"https://github.com/SeleniumHQ/selenium/releases/download/selenium-{check[2]}/{check[1]}")

    def test_maven_always_runs_with_the_retry(self):
        commands = [line for line in self.text.splitlines() if re.search(r"\bmvn\b|download\.py maven ", line)]
        self.assertEqual(len(commands), 2)
        self.assertTrue(all("requirements/download.py maven " in line for line in commands), commands)


if __name__ == "__main__":
    unittest.main()
