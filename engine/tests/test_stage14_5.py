"""Stage 14.5: Cucumber export with step styles.

The strongest check needs Java: the exported code is compiled with the real Cucumber, Appium and TestNG jars and
Cucumber itself does a dry run, which fails on any step that matches no step definition (undefined) or two
(ambiguous). It runs where javac and the jars (in ~/.m2) are present, else it is skipped; every other test needs no
Java."""
from __future__ import annotations

import io
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
import zipfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from testbuddy.cucumber import (BUILT_IN, KINDS, StyleError, check_feature, element_name, export_cucumber,  # noqa: E402
                                load_style, python_regex, step_pattern)
from testbuddy.export import FORMATS, ExportError, export_plan, formats_for  # noqa: E402
from testbuddy.plan import load_plan, plan_from_dict  # noqa: E402

EXAMPLES = Path(__file__).resolve().parents[1] / "examples"
APP_PLANS = ["demo-cart.json", "demo-gestures.json", "ios-demo-cart.json", "ios-demo-navigation.json"]

# The jars Maven resolves for cucumber-java and cucumber-testng 8.1.0, java-client 11.1.0, selenium-support 4.54.0
# and testng 7.10.2 (the versions the export's pom-dependencies.xml names, except TestNG: 7.10.2 is the one cached).
_JARS = """io/cucumber/cucumber-java/8.1.0/cucumber-java-8.1.0.jar io/cucumber/cucumber-core/8.1.0/cucumber-core-8.1.0.jar
io/cucumber/cucumber-gherkin/8.1.0/cucumber-gherkin-8.1.0.jar io/cucumber/cucumber-gherkin-messages/8.1.0/cucumber-gherkin-messages-8.1.0.jar
io/cucumber/gherkin/43.0.0/gherkin-43.0.0.jar io/cucumber/messages/35.0.0/messages-35.0.0.jar
io/cucumber/messages-ndjson/0.6.0/messages-ndjson-0.6.0.jar io/cucumber/pretty-formatter/4.3.0/pretty-formatter-4.3.0.jar
io/cucumber/query/16.4.0/query-16.4.0.jar io/cucumber/teamcity-formatter/0.5.0/teamcity-formatter-0.5.0.jar
io/cucumber/testng-xml-formatter/0.11.0/testng-xml-formatter-0.11.0.jar io/cucumber/usage-formatter/0.4.0/usage-formatter-0.4.0.jar
io/cucumber/tag-expressions/11.2.0/tag-expressions-11.2.0.jar io/cucumber/cucumber-expressions/20.2.0/cucumber-expressions-20.2.0.jar
io/cucumber/cucumber-json-formatter/0.5.0/cucumber-json-formatter-0.5.0.jar io/cucumber/datatable/8.1.0/datatable-8.1.0.jar
io/cucumber/cucumber-plugin/8.1.0/cucumber-plugin-8.1.0.jar io/cucumber/docstring/8.1.0/docstring-8.1.0.jar
io/cucumber/html-formatter/24.4.0/html-formatter-24.4.0.jar io/cucumber/junit-xml-formatter/0.17.0/junit-xml-formatter-0.17.0.jar
io/cucumber/ci-environment/15.1.0/ci-environment-15.1.0.jar org/apiguardian/apiguardian-api/1.1.2/apiguardian-api-1.1.2.jar
io/cucumber/cucumber-testng/8.1.0/cucumber-testng-8.1.0.jar io/appium/java-client/11.1.0/java-client-11.1.0.jar
org/seleniumhq/selenium/selenium-api/4.54.0/selenium-api-4.54.0.jar com/google/code/gson/gson/2.15.0/gson-2.15.0.jar
net/bytebuddy/byte-buddy/1.18.17/byte-buddy-1.18.17.jar org/slf4j/slf4j-api/2.0.20/slf4j-api-2.0.20.jar
org/seleniumhq/selenium/selenium-support/4.54.0/selenium-support-4.54.0.jar
org/seleniumhq/selenium/selenium-json/4.54.0/selenium-json-4.54.0.jar
org/seleniumhq/selenium/selenium-remote-driver/4.54.0/selenium-remote-driver-4.54.0.jar
com/google/guava/guava/33.8.0-jre/guava-33.8.0-jre.jar org/seleniumhq/selenium/selenium-http/4.54.0/selenium-http-4.54.0.jar
org/seleniumhq/selenium/selenium-os/4.54.0/selenium-os-4.54.0.jar org/testng/testng/7.10.2/testng-7.10.2.jar
com/beust/jcommander/1.82/jcommander-1.82.jar""".split()


def cucumber_classpath() -> str:
    if os.environ.get("TB_CUCUMBER_CLASSPATH"):       # CI: from tests/cucumber-check (mvn dependency:build-classpath)
        return os.environ["TB_CUCUMBER_CLASSPATH"]
    repo = Path.home() / ".m2" / "repository"
    jars = [repo / j for j in _JARS]
    if not (shutil.which("javac") and shutil.which("java") and all(j.is_file() for j in jars)):
        return ""
    return os.pathsep.join(str(j) for j in jars)


def compile_and_dry_run(files: dict[str, str], package: str = "testbuddy") -> tuple[int, str]:
    """javac every Java file, then Cucumber's dry run over the feature files. (exit code, output)."""
    cp = cucumber_classpath()
    with tempfile.TemporaryDirectory() as tmp:
        d = Path(tmp)
        for p, text in files.items():
            (d / p).parent.mkdir(parents=True, exist_ok=True)
            (d / p).write_text(text, encoding="utf-8")
        r = subprocess.run(["javac", "-nowarn", "-encoding", "UTF-8", "-d", str(d / "classes"), "-cp", cp]
                           + [str(p) for p in d.rglob("*.java")], capture_output=True, text=True)
        if r.returncode:
            return r.returncode, "javac: " + r.stderr
        r = subprocess.run(["java", "-cp", str(d / "classes") + os.pathsep + cp, "io.cucumber.core.cli.Main",
                            "--dry-run", "--monochrome", "--glue", package, "--plugin", "summary",
                            str(d / "src/test/resources/features")], capture_output=True, text=True)
        return r.returncode, r.stdout + r.stderr


def feature_of(files: dict) -> str:
    return next(t for p, t in files.items() if p.endswith(".feature"))


# A made-up team style: other wording, the values in another order, a title, tags and a package of its own.
CUSTOM = {
    "based_on": "actor",
    "actor": "the shopper",
    "patterns": "regex",
    "title": "Case <tcId>: {plan} ({platform})",
    "test_id": "SHOP-101",
    "tag": "Mobile_Demo",
    "tags": ["@Regression", "@Smoke"],
    "package": "com.example.steps",
    "steps": {"tap": "{actor} presses the {element} button", "type": "{actor} fills {element} with {value}",
              "check_text": "{actor} sees {text} on {element}"},
}


class StyleTests(unittest.TestCase):
    def test_built_in_styles_are_complete_and_unambiguous(self):
        for name in BUILT_IN:
            style = load_style(name)
            self.assertEqual(set(style["steps"]), set(KINDS))
        self.assertIn("customer clicks on", load_style("actor", actor="customer")["steps"]["tap"])

    def test_a_style_file_based_on_a_built_in_one(self):
        with tempfile.TemporaryDirectory() as tmp:
            f = Path(tmp) / "team.json"
            f.write_text(json.dumps(CUSTOM), encoding="utf-8")
            style = load_style(str(f))
        self.assertEqual(style["name"], "team")
        self.assertEqual(style["steps"]["tap"], "the shopper presses the {element} button")
        self.assertEqual(style["steps"]["back"], "the shopper goes back")          # from the actor style
        self.assertEqual(style["tags"], ["@Regression", "@Smoke"])

    def test_bad_styles_are_refused_plainly(self):
        def bad(change, message):
            data = json.loads(json.dumps(BUILT_IN["plain"]))
            change(data)
            with tempfile.TemporaryDirectory() as tmp:
                f = Path(tmp) / "s.json"
                f.write_text(json.dumps(data), encoding="utf-8")
                with self.assertRaisesRegex(StyleError, message):
                    load_style(str(f))
        bad(lambda d: d["steps"].pop("tap"), "no sentence: tap")
        bad(lambda d: d["steps"].update(tap="I tap it"), r"must contain exactly \{element\}")
        bad(lambda d: d["steps"].update(tap="I tap {element} {value}"), r"it has \{element\}, \{value\}")
        bad(lambda d: d["steps"].update(fly="I fly"), "unknown kinds of step: fly")
        bad(lambda d: d["steps"].update(tap="{actor} taps {element}"), "has no actor")
        bad(lambda d: d.update(patterns="glob"), "expressions\" or \"regex")
        bad(lambda d: d.update(package="com.my-company"), "Java package name")
        bad(lambda d: d["steps"].update(tap='I tap "{element}"'), "cannot contain quotes")
        with self.assertRaisesRegex(StyleError, "Unknown style 'fancy'"):
            load_style("fancy")

    def test_two_sentences_that_match_the_same_line_are_refused(self):
        data = json.loads(json.dumps(BUILT_IN["plain"]))
        data["steps"]["check_shown"] = "I see {element}"
        data["steps"]["scroll_to"] = "I see {text}"            # the same line could mean either
        with tempfile.TemporaryDirectory() as tmp:
            f = Path(tmp) / "s.json"
            f.write_text(json.dumps(data), encoding="utf-8")
            with self.assertRaisesRegex(StyleError, "can match the same step"):
                load_style(str(f))

    def test_patterns(self):
        self.assertEqual(step_pattern("I tap {element}", "expressions"), "I tap {string}")
        self.assertEqual(step_pattern("I wait (a bit) {seconds} s/ms", "expressions"),
                         r"I wait \(a bit\) {double} s\/ms")
        self.assertEqual(step_pattern("I tap {element}.", "regex"), '^I tap "([^"]*)"\\.$')
        self.assertEqual(step_pattern("I swipe {direction}", "regex"), "^I swipe (up|down|left|right)$")
        self.assertTrue(re.fullmatch(python_regex("I wait {seconds} seconds", "expressions"), "I wait 1.5 seconds"))

    def test_element_names(self):
        self.assertEqual(element_name("id=com.app:id/nameET"), "Name field")
        self.assertEqual(element_name("id=loginBtn"), "Login button")
        self.assertEqual(element_name("id=productIV|2"), "Product icon 2")
        self.assertEqual(element_name("id=cartRL"), "Cart")
        self.assertEqual(element_name("id=sign_in_button"), "Sign in button")
        self.assertEqual(element_name('text=Say "hi"'), "Say 'hi'")
        self.assertEqual(element_name("xpath=//a[1]"), "Element")


class ExportTests(unittest.TestCase):
    def test_every_app_example_in_every_style(self):
        styles = [load_style("plain"), load_style("actor"), load_style("actor", actor="customer")]
        for f in APP_PLANS:
            plan = load_plan(EXAMPLES / f)
            for style in styles:
                folder, files = export_cucumber(plan, style)
                feature = feature_of(files)
                self.assertEqual(check_feature(feature, style), [], f"{f} {style['name']}")
                self.assertIn(f"Feature: {plan.name}", feature)
                self.assertIn(plan.steps[0].summary(), feature)                   # each step's summary, as a comment
                self.assertTrue(folder.endswith("-cucumber"))
                self.assertEqual(len(files), 8)

    def test_feature_in_the_actor_style(self):
        plan = load_plan(EXAMPLES / "demo-cart.json")
        _, files = export_cucumber(plan, load_style("actor", actor="customer"))
        feature = feature_of(files)
        self.assertIn('Scenario Outline: [<tcId>] Log in and add the backpack to the cart on Android', feature)
        self.assertIn('    Given customer is on the app\n', feature)
        self.assertIn('    And customer enters "<nameField>" in "Name field"\n', feature)
        self.assertIn('customer enters the secret "TB_DEMO_PASSWORD" in "Password field"', feature)
        self.assertNotIn("10203040", feature)                                  # secrets never written
        rows = [r for r in feature.splitlines() if r.strip().startswith("|")]
        self.assertEqual(len(rows), 2)
        self.assertIn("TC-0001", rows[1])
        self.assertIn("bod@example.com", rows[1])
        # The same value in the same place reuses its column; a different value gets its own.
        self.assertEqual(feature.count('"<expectedProductText>"'), 2)
        self.assertIn('"<expectedProductText2>"', feature)

    def test_java_code(self):
        plan = load_plan(EXAMPLES / "demo-cart.json")
        _, files = export_cucumber(plan, load_style("actor", actor="customer"))
        steps = files["src/test/java/testbuddy/Steps.java"]
        self.assertIn('@When("^customer clicks on \\"([^\\"]*)\\"$")', steps)
        elements = files["src/test/java/testbuddy/Elements.java"]
        self.assertIn('add("Name field", AppiumBy.id("com.saucelabs.mydemoapp.android:id/nameET"));', elements)
        self.assertIn("selenium-support", files["pom-dependencies.xml"])
        self.assertIn("$env:TB_DEMO_PASSWORD", files["HOW-TO-RUN.md"])
        _, ios = export_cucumber(load_plan(EXAMPLES / "ios-demo-cart.json"), load_style("plain"))
        self.assertIn("XCUITestOptions", ios["src/test/java/testbuddy/Hooks.java"])
        self.assertIn('"mobile: touchAndHold"', ios["src/test/java/testbuddy/MobileActions.java"])
        self.assertIn("BUNDLE_ID", ios["src/test/java/testbuddy/Elements.java"])

    def test_risky_steps_need_approval(self):
        plan = plan_from_dict({"name": "Pay", "platform": "android", "app": {"package": "com.shop"}, "steps": [
            {"action": "tap", "target": "text=Pay now"}]})
        _, files = export_cucumber(plan, load_style("plain"))
        feature = feature_of(files)
        self.assertIn("RISKY", feature)
        self.assertIn('    Given the app is open\n    # 1. RISKY: moves money\n'
                      '    And a person approved the risky step "Tap text=Pay now"\n', feature)
        self.assertIn("Hooks.approve(text);", files["src/test/java/testbuddy/Steps.java"])
        self.assertEqual(check_feature(feature, load_style("plain")), [])

    def test_what_cannot_be_exported(self):
        plan = plan_from_dict({"name": "Drag", "platform": "android", "app": {"package": "com.shop"}, "steps": [
            {"action": "drag", "target": "id=a", "value": "id=b"}]})
        with self.assertRaisesRegex(StyleError, "no Cucumber sentence yet: drag"):
            export_cucumber(plan, load_style("plain"))
        plan = plan_from_dict({"name": "Quote", "platform": "android", "app": {"package": "com.shop"}, "steps": [
            {"action": "type", "target": "id=a", "value": 'say "hi"'}]})
        with self.assertRaisesRegex(StyleError, "double quote"):
            export_cucumber(plan, load_style("plain"))

    def test_through_export_plan(self):
        self.assertEqual([f["id"] for f in formats_for("android")][-1], "cucumber-java")
        self.assertEqual([f["id"] for f in formats_for("ios")][-1], "cucumber-java-ios")
        name, data = export_plan(load_plan(EXAMPLES / "demo-cart.json"), "cucumber-java", style="actor",
                                 actor="customer")
        self.assertTrue(name.endswith("-cucumber.zip"))
        with zipfile.ZipFile(io.BytesIO(data)) as z:
            names = z.namelist()
            feature = z.read(next(n for n in names if n.endswith(".feature"))).decode()
        self.assertIn("customer clicks on", feature)
        self.assertTrue(all(n.startswith(name[:-4] + "/") for n in names))
        with self.assertRaisesRegex(ExportError, "Unknown style"):
            export_plan(load_plan(EXAMPLES / "demo-cart.json"), "cucumber-java", style="fancy")
        with self.assertRaisesRegex(ExportError, "for android plans"):
            export_plan(load_plan(EXAMPLES / "ios-demo-cart.json"), "cucumber-java")

    def test_plan_with_test_data_notes_go_into_the_feature(self):
        data = json.loads((EXAMPLES / "demo-cart.json").read_text())
        data["data"] = [{"user": "bod@example.com"}, {"user": "alice@example.com"}]
        data["steps"][3]["value"] = "{{user}}"
        name, blob = export_plan(data, "cucumber-java", base_dir=EXAMPLES)
        with zipfile.ZipFile(io.BytesIO(blob)) as z:
            feature = z.read(next(n for n in z.namelist() if n.endswith(".feature"))).decode()
        self.assertIn("row 1 of 2", feature)


@unittest.skipUnless(cucumber_classpath(), "needs javac and the Cucumber, Appium and TestNG jars in ~/.m2")
class RealCucumberTests(unittest.TestCase):
    """The exported code compiles, and Cucumber's dry run finds every step defined exactly once."""

    def test_examples_compile_and_every_step_is_defined(self):
        for f, style in (("demo-cart.json", load_style("plain")),
                         ("demo-gestures.json", load_style("actor", actor="customer")),
                         ("ios-demo-cart.json", load_style("actor")),
                         ("ios-demo-navigation.json", load_style("plain"))):
            _, files = export_cucumber(load_plan(EXAMPLES / f), style)
            code, out = compile_and_dry_run(files)
            self.assertEqual(code, 0, f"{f} {style['name']}: {out[-2000:]}")
            self.assertNotRegex(out, r"(?i)undefined|ambiguous")

    def test_a_team_style_file(self):
        with tempfile.TemporaryDirectory() as tmp:
            f = Path(tmp) / "team.json"
            f.write_text(json.dumps(CUSTOM), encoding="utf-8")
            style = load_style(str(f))
        plan = load_plan(EXAMPLES / "demo-cart.json")
        _, files = export_cucumber(plan, style)
        feature = feature_of(files)
        self.assertIn("@Mobile_Demo @Regression @Smoke", feature)
        self.assertIn('the shopper presses the "Login button" button', feature)
        self.assertIn('the shopper fills "Name field" with "<nameField>"', feature)
        self.assertIn("| SHOP-101 |", feature)
        self.assertIn('Scenario Outline: Case <tcId>: Log in and add the backpack to the cart (Android)', feature)
        self.assertIn("src/test/java/com/example/steps/Steps.java", files)
        code, out = compile_and_dry_run(files, "com.example.steps")
        self.assertEqual(code, 0, out[-2000:])

    def test_the_dry_run_catches_a_step_with_no_definition(self):
        """The check itself works: a reworded line fails Cucumber's dry run."""
        _, files = export_cucumber(load_plan(EXAMPLES / "demo-cart.json"), load_style("plain"))
        path = next(p for p in files if p.endswith(".feature"))
        files[path] = files[path].replace('When I tap "Menu icon"', 'When I press "Menu icon"')
        self.assertEqual(len(check_feature(files[path], load_style("plain"))), 1)
        code, out = compile_and_dry_run(files)
        self.assertNotEqual(code, 0)
        self.assertRegex(out, r"(?i)undefined")


LIVE = Path(__file__).resolve().parents[2] / "live-mode"
RECORDING = "\n".join("\t".join(r) for r in [
    ("note", "", "Scenario: log in and open the backpack", "", ""),
    ("tap", "id=menuIV", "", "OK", "menu icon"),
    ("tap", "text=Log In", "", "OK", "Log In"),
    ("type", "id=nameET", "bod@example.com", "OK", "username field"),
    ("type", "id=passwordET", "(hidden)", "OK", "password field"),
    ("hide-keyboard", "", "", "OK", ""),
    ("tap", "id=loginBtn", "", "OK", "Login"),
    ("note", "", "Open the backpack", "", ""),
    ("tap", "id=productIV|1", "", "OK", "product image"),
    ("check", "id=productTV", "Sauce Labs Backpack", "OK", "product title"),
    ("scroll", "text=Add To Cart", "", "OK", ""),
    ("check", "id=cartBt", "", "OK", "Add to cart"),
    ("back", "", "", "OK", ""),
]) + "\n"


@unittest.skipUnless(shutil.which("java") and (LIVE / "LiveDevice.java").is_file(), "needs java")
class LiveModeTests(unittest.TestCase):
    """Live mode saves the recording as a plan, which the Cucumber export writes in any style. Runs live mode's
    code step on a made-up recording, with a settings file made from the template (never the real one)."""

    def test_live_mode_plan(self):
        with tempfile.TemporaryDirectory() as tmp:
            d = Path(tmp)
            (d / "live-session").mkdir()
            (d / "live-session" / "actions.tsv").write_text(RECORDING, encoding="utf-8")
            example = (LIVE / "live.properties.example").read_text(encoding="utf-8")
            (d / "live.properties").write_text(
                re.sub(r"(?m)^appPackage=.*$", "appPackage=com.saucelabs.mydemoapp.android", example), encoding="utf-8")
            r = subprocess.run(["java", str(LIVE / "LiveDevice.java"), "code", "--no-open"], cwd=d,
                               env={**os.environ, "LIVE_CONFIG": str(d / "live.properties")},
                               capture_output=True, text=True, timeout=180)
            self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
            self.assertIn("--to cucumber-java --style", r.stdout)
            data = json.loads((d / "live-session" / "plan.json").read_text(encoding="utf-8"))
            plan = load_plan(d / "live-session" / "plan.json")
        self.assertEqual(plan.name, "Log in and open the backpack")
        self.assertEqual([s.action for s in plan.steps],
                         ["tap", "tap", "type", "type", "hide_keyboard", "tap", "tap", "check", "scroll_to", "check",
                          "back"])
        self.assertEqual(data["steps"][3]["value"], "env:TEST_PASSWORD")       # the password is never written
        self.assertEqual(data["steps"][6]["description"], "Open the backpack")
        self.assertEqual(data["steps"][8]["target"], "Add To Cart")
        style = load_style("actor", actor="customer")
        _, files = export_cucumber(plan, style)
        self.assertEqual(check_feature(feature_of(files), style), [])
        if cucumber_classpath():
            code, out = compile_and_dry_run(files)
            self.assertEqual(code, 0, out[-2000:])


class FormatCountTests(unittest.TestCase):
    def test_format_list(self):
        self.assertEqual(len(FORMATS), 11)          # Stage 14.5 added the two Cucumber formats


if __name__ == "__main__":
    unittest.main()
