"""The Java versions Test Buddy uses and gives to customers: the same everywhere, Selenium in step, build plugins fixed,
and a Jackson that Cucumber can really write its HTML report with. Reads files only, except the report test.

    cd engine
    python -m unittest tests.test_java_versions
"""
import os
import re
import shutil
import subprocess
import tempfile
import unittest
import xml.etree.ElementTree as ET
from pathlib import Path

from testbuddy.cucumber import _POM, export_cucumber, load_style
from testbuddy.plan import load_plan
from tests.test_stage14_5 import EXAMPLES, cucumber_classpath

ROOT = Path(__file__).resolve().parents[2]
POMS = {name: ROOT / name / "pom.xml" for name in ("android-tests", "engine/tests/cucumber-check", "engine/tests/java-export")}
SELENIUM, JACKSON = "org.seleniumhq.selenium", "com.fasterxml.jackson"


def versions(element, kind="dependency"):
    """{(group, artifact): version} of every <dependency> or <plugin> below this element; ${properties} filled in."""
    properties = {p.tag: p.text for p in element.iterfind("properties/*")}
    return {(d.findtext("groupId"), d.findtext("artifactId")):
            re.sub(r"\$\{(.+?)\}", lambda m: properties[m[1]], d.findtext("version") or "") for d in element.iter(kind)}


def read(path):
    return ET.fromstring(re.sub(r'\sxmlns(:\w+)?="[^"]*"|\sxsi:\w+="[^"]*"', "", path.read_text(encoding="utf-8")))


def snippets():
    """The dependencies customers are told to add: by the Cucumber export and by live mode."""
    live = (ROOT / "live-mode" / "LiveDevice.java").read_text(encoding="utf-8")
    text = re.search(r'CUKE_POM = """\n(.*?)"""', live, re.S)[1]
    return {name: versions(ET.fromstring(f"<x>{t}</x>")) for name, t in (("cucumber export", _POM), ("live mode", text))}


class JavaVersionTests(unittest.TestCase):

    def test_customers_get_the_versions_that_are_tested(self):
        tested = versions(read(POMS["engine/tests/cucumber-check"]))
        tested[SELENIUM, "selenium-api"] = tested.pop((SELENIUM, "selenium-bom"))
        for name, given in snippets().items():
            self.assertEqual(given, tested, name)

    def test_every_project_uses_the_same_versions(self):
        seen = {}
        for name, path in POMS.items():
            for package, version in versions(read(path)).items():
                self.assertRegex(version, r"^\d[\w.-]*$", f"{name}: {package} needs one exact version")
                seen.setdefault(package, set()).add(version)
        self.assertEqual({p: v for p, v in seen.items() if len(v) > 1}, {})

    def test_selenium_and_jackson_packages_stay_together(self):
        everything = {**snippets(), **{name: versions(read(path)) for name, path in POMS.items()}}
        for name, found in everything.items():
            for group in (SELENIUM, JACKSON):
                self.assertLessEqual(len({v for (g, _), v in found.items() if g.startswith(group)}), 1, (name, group))
        for name, path in POMS.items():           # Appium's java-client takes any Selenium 4, so it must be fixed here
            self.assertIn((SELENIUM, "selenium-bom"), versions(read(path).find("dependencyManagement")), name)

    def test_build_plugins_have_fixed_versions(self):
        for name, path in POMS.items():
            plugins = versions(read(path), "plugin")
            self.assertTrue(plugins, name)
            for plugin, version in plugins.items():
                self.assertRegex(version, r"^\d[\w.-]*$", f"{name}: {plugin}")


def report_classpath():
    """Cucumber's jars plus Jackson in the version customers get, or "" when they are not on this computer."""
    cp, version = cucumber_classpath(), versions(ET.fromstring(f"<x>{_POM}</x>"))[f"{JACKSON}.core", "jackson-databind"]
    if not cp or f"jackson-databind-{version}.jar" in cp:
        return cp
    home = Path.home() / ".m2" / "repository" / "com" / "fasterxml" / "jackson"
    jars = [home / group / name / v / f"{name}-{v}.jar" for group, name, v in (
        ("core", "jackson-databind", version), ("core", "jackson-core", version),
        ("core", "jackson-annotations", version.rpartition(".")[0]), ("datatype", "jackson-datatype-jdk8", version))]
    return os.pathsep.join([cp, *map(str, jars)]) if all(j.is_file() for j in jars) else ""


class HtmlReportTests(unittest.TestCase):

    def test_cucumber_writes_its_html_report(self):
        cp = report_classpath()
        if not cp or not shutil.which("javac"):
            self.skipTest("javac or the Cucumber and Jackson jars are not on this computer")
        _, files = export_cucumber(load_plan(EXAMPLES / "demo-cart.json"), load_style("plain"))
        with tempfile.TemporaryDirectory() as tmp:
            d = Path(tmp)
            for name, text in files.items():
                (d / name).parent.mkdir(parents=True, exist_ok=True)
                (d / name).write_text(text, encoding="utf-8")
            done = subprocess.run(["javac", "-nowarn", "-encoding", "UTF-8", "-d", str(d / "classes"), "-cp", cp]
                                  + [str(p) for p in d.rglob("*.java")], capture_output=True, text=True)
            self.assertEqual(done.returncode, 0, done.stderr[-2000:])
            report = d / "report.html"
            done = subprocess.run(["java", "-cp", str(d / "classes") + os.pathsep + cp, "io.cucumber.core.cli.Main",
                                   "--dry-run", "--monochrome", "--glue", "testbuddy", "--plugin", f"html:{report.as_posix()}",
                                   str(d / "src/test/resources/features")], capture_output=True, text=True)
            self.assertEqual(done.returncode, 0, (done.stdout + done.stderr)[-2000:])
            html = report.read_text(encoding="utf-8")
        self.assertIn("window.CUCUMBER_MESSAGES", html)
        self.assertIn('"testRunFinished"', html)                 # complete, not cut off halfway
        self.assertIn('"pickle"', html)


if __name__ == "__main__":
    unittest.main()
