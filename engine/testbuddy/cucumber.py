"""Cucumber export: a plan as a feature file plus the Java code that runs it (Cucumber-JVM, Appium, TestNG).

The wording of the steps comes from a *step style*, so the feature file reads like the team's own:
  plain   "When I tap "Log In""                      (Cucumber expressions)
  actor   "When the user clicks on "Log In""         (regular expressions, Scenario Outline, a test-case id;
                                                      the actor is a setting: --actor customer)
or a style file of the team's own (JSON, see STYLE_HELP). Every style must give each kind of step a sentence with
exactly the placeholders it needs; the step definitions are generated from the same sentences, so every line of the
feature file matches exactly one step definition (checked here, and by Cucumber itself in the tests)."""
from __future__ import annotations

import io
import json
import re
import zipfile
from datetime import date
from pathlib import Path

from .locators import android_strategy, ios_strategy, parse_locator
from .plan import Plan, Step
from .safety import needs_approval


class StyleError(ValueError):
    pass


# Each kind of step: the placeholders its sentence must contain, and its Gherkin keyword group.
KINDS = {
    "open":            ((), "Given"),
    "tap":             (("element",), "When"),
    "type":            (("value", "element"), "When"),
    "type_secret":     (("secret", "element"), "When"),
    "scroll_to":       (("text",), "When"),
    "swipe":           (("direction",), "When"),
    "swipe_on":        (("direction", "element"), "When"),
    "long_press":      (("element", "seconds"), "When"),
    "double_tap":      (("element",), "When"),
    "back":            ((), "When"),
    "hide_keyboard":   ((), "When"),
    "wait":            (("seconds",), "When"),
    "approve":         (("text",), "Given"),
    "check_text":      (("text", "element"), "Then"),
    "check_shown":     (("element",), "Then"),
    "check_not_shown": (("element",), "Then"),
}
_PARAM = {  # placeholder: (Cucumber expression, regular expression, Java type)
    "element": ("{string}", '"([^"]*)"', "String"),
    "value": ("{string}", '"([^"]*)"', "String"),
    "text": ("{string}", '"([^"]*)"', "String"),
    "secret": ("{string}", '"([^"]*)"', "String"),
    "seconds": ("{double}", r"(\d+(?:\.\d+)?)", "double"),
    "direction": ("{word}", "(up|down|left|right)", "String"),
}
_PLACEHOLDER = re.compile(r"\{(\w+)\}")

BUILT_IN = {
    "plain": {
        "label": "Plain: When I tap \"Log In\"",
        "patterns": "expressions",
        "title": "{plan}",
        "outline": False,
        "steps": {
            "open": "the app is open",
            "tap": "I tap {element}",
            "type": "I enter {value} in {element}",
            "type_secret": "I enter the secret {secret} in {element}",
            "scroll_to": "I scroll to {text}",
            "swipe": "I swipe {direction}",
            "swipe_on": "I swipe {direction} on {element}",
            "long_press": "I long press {element} for {seconds} seconds",
            "double_tap": "I double tap {element}",
            "back": "I go back",
            "hide_keyboard": "I hide the keyboard",
            "wait": "I wait {seconds} seconds",
            "approve": "a person approved the risky step {text}",
            "check_text": "I see {text} in {element}",
            "check_shown": "I see {element}",
            "check_not_shown": "I do not see {element}",
        },
    },
    "actor": {
        "label": "Actor: When the user clicks on \"Log In\" (Scenario Outline, test-case id)",
        "patterns": "regex",
        "actor": "the user",
        "title": "[<tcId>] {plan} on {platform}",
        "test_id": "TC-0001",
        "outline": True,
        "steps": {
            "open": "{actor} is on the app",
            "tap": "{actor} clicks on {element}",
            "type": "{actor} enters {value} in {element}",
            "type_secret": "{actor} enters the secret {secret} in {element}",
            "scroll_to": "{actor} scrolls to {text}",
            "swipe": "{actor} swipes {direction}",
            "swipe_on": "{actor} swipes {direction} on {element}",
            "long_press": "{actor} long presses {element} for {seconds} seconds",
            "double_tap": "{actor} double taps {element}",
            "back": "{actor} goes back",
            "hide_keyboard": "{actor} hides the keyboard",
            "wait": "{actor} waits {seconds} seconds",
            "approve": "a person approved the risky step {text}",
            "check_text": "{actor} verifies {element} shows {text}",
            "check_shown": "{actor} verifies {element} is shown",
            "check_not_shown": "{actor} verifies {element} is not shown",
        },
    },
}

STYLE_HELP = """A style file is JSON. Start from a built-in one (testbuddy export --show-style plain) and change:
  steps       one sentence per kind of step, with exactly these placeholders:
              """ + "; ".join(f"{k}: {', '.join('{' + p + '}' for p in v[0]) or '(none)'}" for k, v in KINDS.items()) + """
              {actor} may be used in any sentence. Quoted values ("Log In") are written for {element}, {value},
              {text} and {secret}; a number for {seconds}; up/down/left/right for {direction}.
  patterns    "expressions" (Cucumber expressions, I tap {string}) or "regex" (^I tap "([^"]*)"$)
  actor       who does the steps, e.g. "customer" (used where a sentence says {actor})
  title       the scenario title: {plan} = the plan's name, {platform} = Android / iOS, <tcId> = a test-case id column
  test_id     the example test-case id in the Examples table (when the title has <tcId>)
  outline     true = Scenario Outline with the typed and checked values in an Examples table
  and         true (default) = "And" for a step that repeats the keyword before it
  tag         the tag the scenario, the runner and the hooks use (default testbuddy)
  tags        more tags for the feature, e.g. ["@regression", "@login"]
  package     the Java package of the generated code (default testbuddy)"""


# ---------------------------------------------------------------------------------------------- styles

def load_style(name_or_file: str = "plain", actor: str = "") -> dict:
    """A built-in style by name, or a style file (JSON). Checked: every kind of step, its placeholders, and that no
    two sentences can match the same line."""
    src = name_or_file or "plain"
    if src in BUILT_IN:
        style = json.loads(json.dumps(BUILT_IN[src]))
        style["name"] = src
    else:
        path = Path(src)
        if not path.is_file():
            raise StyleError(f"Unknown style '{src}'. Use {' or '.join(BUILT_IN)}, or the path of a style file (JSON).")
        try:
            style = json.loads(path.read_text(encoding="utf-8-sig"))
        except (OSError, ValueError) as e:
            raise StyleError(f"{path.name} is not a valid style file: {e}") from None
        if not isinstance(style, dict):
            raise StyleError(f"{path.name}: a style file is a JSON object ({{...}}).")
        base = style.get("based_on", "")
        if base:
            if base not in BUILT_IN:
                raise StyleError(f"{path.name}: based_on must be {' or '.join(BUILT_IN)}.")
            merged = json.loads(json.dumps(BUILT_IN[base]))
            merged["steps"].update(style.get("steps") or {})
            merged.update({k: v for k, v in style.items() if k != "steps"})
            style = merged
        style.setdefault("name", path.stem)
    if actor:
        style["actor"] = actor
    return _check_style(style)


def _check_style(style: dict) -> dict:
    name = style.get("name", "style")
    style.setdefault("patterns", "expressions")
    style.setdefault("title", "{plan}")
    style.setdefault("outline", False)
    style.setdefault("and", True)
    style.setdefault("tag", "testbuddy")
    style.setdefault("tags", [])
    style.setdefault("package", "testbuddy")
    style.setdefault("test_id", "TC-0001")
    if style["patterns"] not in ("expressions", "regex"):
        raise StyleError(f"{name}: patterns must be \"expressions\" or \"regex\".")
    if not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*(\.[A-Za-z_][A-Za-z0-9_]*)*", str(style["package"])):
        raise StyleError(f"{name}: package must be a Java package name, e.g. com.mycompany.steps.")
    style["tag"] = str(style["tag"]).lstrip("@")
    if not re.fullmatch(r"[A-Za-z0-9_.-]+", style["tag"]):
        raise StyleError(f"{name}: tag may only use letters, digits, _ . and -.")
    style["tags"] = ["@" + str(t).lstrip("@") for t in style["tags"]]
    if any(not re.fullmatch(r"@[A-Za-z0-9_.-]+", t) for t in style["tags"]):
        raise StyleError(f"{name}: tags may only use letters, digits, _ . and -.")
    actor = str(style.get("actor", ""))
    if '"' in actor or "{" in actor:
        raise StyleError(f"{name}: the actor cannot contain quotes or braces.")
    steps = style.get("steps")
    if not isinstance(steps, dict):
        raise StyleError(f"{name}: \"steps\" is missing (one sentence per kind of step).")
    missing = [k for k in KINDS if not str(steps.get(k, "")).strip()]
    if missing:
        raise StyleError(f"{name}: these kinds of step have no sentence: {', '.join(missing)}.")
    extra = [k for k in steps if k not in KINDS]
    if extra:
        raise StyleError(f"{name}: unknown kinds of step: {', '.join(extra)}. Known: {', '.join(KINDS)}.")
    final = {}
    for kind, (need, _) in KINDS.items():
        text = " ".join(str(steps[kind]).split())
        if "{actor}" in text and not actor:
            raise StyleError(f"{name}: the {kind} sentence uses {{actor}}, but the style has no actor.")
        text = text.replace("{actor}", actor)
        found = _PLACEHOLDER.findall(text)
        if sorted(found) != sorted(need):
            raise StyleError(f"{name}: the {kind} sentence \"{steps[kind]}\" must contain exactly "
                             + (", ".join("{" + p + "}" for p in need) or "no placeholders")
                             + (f" (it has {', '.join('{' + p + '}' for p in found)})" if found else "") + ".")
        if any(c in text for c in '"\\'):
            raise StyleError(f"{name}: the {kind} sentence cannot contain quotes or backslashes "
                             "(the quoted values are added for you).")
        final[kind] = text
    style["steps"] = final
    # No line may match two sentences (Cucumber would stop with "ambiguous step").
    for kind, text in final.items():
        line = render(text, _SAMPLE)
        hits = [k for k, t in final.items() if re.fullmatch(python_regex(t, style["patterns"]), line)]
        if hits != [kind]:
            raise StyleError(f"{name}: the sentences for {' and '.join(hits)} can match the same step "
                             f"(\"{line}\"). Make them differ in a word.")
    return style


_SAMPLE = {"element": '"Log In"', "value": '"bob"', "text": '"Products"', "secret": '"TB_PASSWORD"',
           "seconds": "2", "direction": "up"}


def render(sentence: str, values: dict) -> str:
    return _PLACEHOLDER.sub(lambda m: values[m.group(1)], sentence)


def python_regex(sentence: str, patterns: str) -> str:
    """The sentence as a Python regular expression, the same way Cucumber matches it (used for checks)."""
    out, pos = [], 0
    for m in _PLACEHOLDER.finditer(sentence):
        out.append(re.escape(sentence[pos:m.start()]))
        p = m.group(1)
        if p == "direction" and patterns == "expressions":
            out.append(r"([^\s]+)")                     # {word}
        elif p == "seconds" and patterns == "expressions":
            out.append(r"(-?\d*[.,]?\d+)")              # {double}
        else:
            out.append(_PARAM[p][1])
        pos = m.end()
    out.append(re.escape(sentence[pos:]))
    return "".join(out)


def step_pattern(sentence: str, patterns: str) -> str:
    """The pattern for the step definition's annotation (before Java string escaping)."""
    out, pos = [], 0
    for m in _PLACEHOLDER.finditer(sentence):
        lit = sentence[pos:m.start()]
        out.append(re.sub(r"([\\.\[\]{}()*+?^$|])", r"\\\1", lit) if patterns == "regex"
                   else re.sub(r"([\\(){}/])", r"\\\1", lit))
        out.append(_PARAM[m.group(1)][1 if patterns == "regex" else 0])
        pos = m.end()
    lit = sentence[pos:]
    out.append(re.sub(r"([\\.\[\]{}()*+?^$|])", r"\\\1", lit) if patterns == "regex"
               else re.sub(r"([\\(){}/])", r"\\\1", lit))
    body = "".join(out)
    return f"^{body}$" if patterns == "regex" else body


# ---------------------------------------------------------------------------------------------- element names

_SUFFIX = [("ET", "field"), ("Et", "field"), ("TV", "text"), ("Tv", "text"), ("IV", "icon"), ("Iv", "icon"),
           ("Btn", "button"), ("BTN", "button"), ("Bt", "button"), ("BT", "button"), ("RV", "list"), ("Rv", "list"),
           ("RL", ""), ("LL", ""), ("CL", ""), ("FL", ""), ("CB", "checkbox"), ("SW", "switch"), ("IB", "button")]


def _words(ident: str) -> list[str]:
    ident = re.sub(r"([a-z0-9])([A-Z])", r"\1 \2", ident)
    return [w for w in re.split(r"[\s_.\-:/]+", ident) if w]


def element_name(target: str) -> str:
    """A readable name for the element a step uses: text=Log In -> Log In, id=com.app:id/nameET -> Name field."""
    loc = parse_locator(target)
    v = loc.value.strip()
    if loc.kind in ("text", "textcontains", "desc"):
        name = v
    elif loc.kind == "id":
        short = v.split(":id/")[-1]
        what = ""
        for suffix, word in _SUFFIX:
            if short.endswith(suffix) and len(short) > len(suffix) and short[-len(suffix) - 1].islower():
                short, what = short[:-len(suffix)], word
                break
        words = _words(short) + ([what] if what else [])
        name = " ".join(words)
        name = name[:1].upper() + name[1:].lower() if name else "Element"
    else:
        name = "Element"
    name = " ".join(name.replace('"', "'").split())[:50] or "Element"
    return name + (f" {loc.index}" if loc.index > 1 else "")


def _camel(name: str) -> str:
    words = re.findall(r"[A-Za-z0-9]+", name) or ["value"]
    s = words[0].lower() + "".join(w[:1].upper() + w[1:].lower() for w in words[1:])
    return s if s[0].isalpha() else "v" + s


# ---------------------------------------------------------------------------------------------- the export

SUPPORTED = ("tap", "type", "check", "check_not_shown", "scroll_to", "swipe", "long_press", "double_tap", "back",
             "hide_keyboard", "wait")


def export_cucumber(plan: Plan, style: dict, notes: list[str] | None = None) -> tuple[str, dict[str, str]]:
    """(folder name, {path: text}) for a plan of an Android or iPhone app."""
    if plan.platform not in ("android", "ios"):
        raise StyleError("The Cucumber export is for Android and iPhone app plans.")
    other = sorted({s.action for s in plan.steps if s.action not in SUPPORTED})
    if other:
        raise StyleError("These steps have no Cucumber sentence yet: " + ", ".join(other)
                         + ". Export the plan as Appium code instead, or remove them.")
    ios = plan.platform == "ios"
    steps_text = style["steps"]
    outline = bool(style["outline"])
    elements: dict[str, tuple[str, int]] = {}        # name -> (Java By code, index)
    by_target: dict[str, str] = {}
    examples: dict[str, str] = {}
    title = style["title"].replace("{plan}", " ".join(plan.name.split())).replace(
        "{platform}", "iOS" if ios else "Android")
    if "<tcId>" in title:
        examples["tcId"] = style["test_id"]

    def element(target: str) -> str:
        if target in by_target:
            return by_target[target]
        loc = parse_locator(target)
        how, sel = ios_strategy(loc) if ios else android_strategy(loc, plan.app_package)
        fn = {"id": "id", "-android uiautomator": "androidUIAutomator", "accessibility id": "accessibilityId",
              "-ios predicate string": "iOSNsPredicateString", "-ios class chain": "iOSClassChain",
              "xpath": "xpath"}[how]
        code = f"AppiumBy.{fn}({_java(sel)})"
        base = element_name(target)
        name, k = base, 2
        while name in elements:
            name, k = f"{base} {k}", k + 1
        elements[name] = (code, loc.index)
        by_target[target] = name
        return name

    def value(text: str, column: str) -> str:
        if '"' in text:
            raise StyleError(f"The value {text!r} contains a double quote, which a Cucumber step cannot hold. "
                             "Change the plan's value.")
        if not outline:
            return f'"{text}"'
        for col, v in examples.items():                    # the same value in the same column: reuse it
            if re.sub(r"\d+$", "", col) == column and v == text:
                return f'"<{col}>"'
        col, k = column, 2
        while col in examples:
            col, k = f"{column}{k}", k + 1
        examples[col] = text.replace("|", "\\|")
        return f'"<{col}>"'

    def number(x) -> str:
        f = float(x or 0)
        return str(int(f)) if f == int(f) else str(f)

    lines: list[tuple[str, str, str]] = [("open", "", render(steps_text["open"], {}))]   # (kind, comment, text)
    for i, s in enumerate(plan.steps, 1):
        comment = f"{i}. {s.summary()}"
        why = needs_approval(s)
        if why:
            lines.append(("approve", f"{i}. RISKY: {why}",
                          render(steps_text["approve"], {"text": '"' + s.summary().replace('"', "'") + '"'})))
        a = s.action
        el = f'"{element(s.target)}"' if s.target and a not in ("scroll_to",) else ""
        if a == "tap":
            kind, vals = "tap", {"element": el}
        elif a == "type" and s.secret:
            kind, vals = "type_secret", {"secret": f'"{s.value[4:]}"', "element": el}
        elif a == "type":
            kind, vals = "type", {"value": value(s.value, _camel(el.strip('"'))), "element": el}
        elif a == "check" and s.value:
            kind, vals = "check_text", {"text": value(s.value, "expected" + _camel(el.strip('"'))[:1].upper()
                                                      + _camel(el.strip('"'))[1:]), "element": el}
        elif a == "check":
            kind, vals = "check_shown", {"element": el}
        elif a == "check_not_shown":
            kind, vals = "check_not_shown", {"element": el}
        elif a == "scroll_to":
            kind, vals = "scroll_to", {"text": value(s.target, "scrollTo")}
        elif a == "swipe":
            d = (s.value or "up").lower()
            kind, vals = ("swipe_on", {"direction": d, "element": el}) if s.target else ("swipe", {"direction": d})
        elif a == "long_press":
            kind, vals = "long_press", {"element": el, "seconds": number(s.value or 1)}
        elif a == "double_tap":
            kind, vals = "double_tap", {"element": el}
        elif a == "wait":
            kind, vals = "wait", {"seconds": number(s.value)}
        else:
            kind, vals = a, {}
        lines.append((kind, comment, render(steps_text[kind], vals)))

    feature = _feature(plan, style, title, lines, examples, notes or [])
    pkg = style["package"]
    path = pkg.replace(".", "/")
    stem = "_".join(w.lower() for w in re.findall(r"[A-Za-z0-9]+", plan.name))[:60] or "plan"
    files = {
        f"src/test/resources/features/{stem}.feature": feature,
        f"src/test/java/{path}/Elements.java": _elements_java(pkg, plan, ios, elements),
        f"src/test/java/{path}/MobileActions.java": _ACTIONS.replace("@PKG@", pkg).replace(
            "@SCROLL@", _IOS_SCROLL if ios else _ANDROID_SCROLL).replace(
            "@BACK@", _IOS_BACK if ios else _ANDROID_BACK).replace(
            "@GESTURES@", _IOS_GESTURES if ios else _ANDROID_GESTURES).replace(
            "@SHOWN_TEXT@", _IOS_TEXT if ios else _ANDROID_TEXT),
        f"src/test/java/{path}/Hooks.java": (_IOS_HOOKS if ios else _ANDROID_HOOKS).replace("@PKG@", pkg).replace(
            "@TAG@", style["tag"]),
        f"src/test/java/{path}/Steps.java": _steps_java(pkg, style),
        f"src/test/java/{path}/RunCucumberTest.java": _RUNNER.replace("@PKG@", pkg).replace("@TAG@", style["tag"]),
        "pom-dependencies.xml": _POM,
        "HOW-TO-RUN.md": _howto(style, stem, path, ios, plan, notes or []),
    }
    return stem + "-cucumber", files


def zip_files(folder: str, files: dict[str, str]) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        for p, text in files.items():
            z.writestr(f"{folder}/{p}", text)
    return buf.getvalue()


def check_feature(feature: str, style: dict) -> list[str]:
    """Problems with the feature file's steps: a line no sentence matches, or one that two match. (Cucumber's own
    dry run checks the same in the tests; this check needs no Java.)"""
    examples = _examples(feature)
    regs = {k: re.compile(python_regex(t, style["patterns"])) for k, t in style["steps"].items()}
    problems = []
    for n, raw in enumerate(feature.splitlines(), 1):
        m = re.match(r"\s*(Given|When|Then|And|But)\s+(.*)$", raw)
        if not m:
            continue
        line = re.sub(r"<(\w+)>", lambda x: examples.get(x.group(1), x.group(0)), m.group(2))
        hits = [k for k, r in regs.items() if r.fullmatch(line)]
        if len(hits) != 1:
            problems.append(f"line {n}: \"{m.group(2)}\" matches " + (" and ".join(hits) if hits else "no step"))
    return problems


def _examples(feature: str) -> dict[str, str]:
    rows = [r for r in feature.splitlines() if r.strip().startswith("|")]
    if len(rows) < 2:
        return {}
    cells = [[c.strip().replace("\\|", "|") for c in re.split(r"(?<!\\)\|", r.strip())[1:-1]] for r in rows[:2]]
    return dict(zip(*cells))


def _feature(plan: Plan, style: dict, title: str, lines, examples: dict, notes: list[str]) -> str:
    out = [f"# Exported from Test Buddy on {date.today().isoformat()} in the \"{style['name']}\" step style."]
    out += [f"# {n}" for n in notes]
    out += [" ".join(["@" + style["tag"]] + style["tags"]), f"Feature: {' '.join(plan.name.split())}"]
    if plan.instruction:
        out.append("  " + " ".join(plan.instruction.split()))
    out.append("")
    outline = style["outline"]
    out.append(f"  {'Scenario Outline' if outline else 'Scenario'}: {title}")
    last = ""
    for kind, comment, text in lines:
        group = KINDS[kind][1]
        word = "And" if group == last and style["and"] else group
        last = group
        if comment:
            out.append(f"    # {comment}")
        out.append(f"    {word} {text}")
    if outline:
        cols = list(examples) or ["example"]
        vals = [examples.get(c, "1") for c in cols]
        widths = [max(len(c), len(v)) for c, v in zip(cols, vals)]
        out += ["", "    Examples:",
                "      | " + " | ".join(c.ljust(w) for c, w in zip(cols, widths)) + " |",
                "      | " + " | ".join(v.ljust(w) for v, w in zip(vals, widths)) + " |"]
    return "\n".join(out) + "\n"


def _java(s: str) -> str:
    return json.dumps(s, ensure_ascii=False)


def _elements_java(pkg: str, plan: Plan, ios: bool, elements: dict) -> str:
    adds = "".join(f"        add({_java(n)}, {code}" + (f", {i});\n" if i != 1 else ");\n")
                   for n, (code, i) in elements.items())
    return (_ELEMENTS.replace("@PKG@", pkg).replace("@ADDS@", adds)
            .replace("@APP_FIELD@", "BUNDLE_ID" if ios else "APP_PACKAGE")
            .replace("@APP_ID@", _java(plan.app_package)))


_JAVA_BODY = {
    "open": "Hooks.driver();",
    "tap": "ui().tap(element);",
    "type": "ui().type(element, value);",
    "type_secret": "ui().type(element, Hooks.secret(secret));",
    "scroll_to": "ui().scrollTo(text);",
    "swipe": "ui().swipe(direction, null);",
    "swipe_on": "ui().swipe(direction, element);",
    "long_press": "ui().longPress(element, seconds);",
    "double_tap": "ui().doubleTap(element);",
    "back": "ui().back();",
    "hide_keyboard": "ui().hideKeyboard();",
    "wait": "Thread.sleep((long) (seconds * 1000));",
    "approve": "Hooks.approve(text);",
    "check_text": "ui().checkText(element, text);",
    "check_shown": "ui().checkShown(element);",
    "check_not_shown": "ui().checkNotShown(element);",
}


def _steps_java(pkg: str, style: dict) -> str:
    out = [f"package {pkg};", "", "import io.cucumber.java.en.Given;", "import io.cucumber.java.en.Then;",
           "import io.cucumber.java.en.When;", "",
           f"/** The steps of the \"{style['name']}\" style. Each works with any element listed in Elements. */",
           "public class Steps {", "", "    private MobileActions ui() {", "        return new MobileActions(Hooks.driver());",
           "    }"]
    for kind, sentence in style["steps"].items():
        params = ", ".join(f"{_PARAM[p][2]} {p}" for p in _PLACEHOLDER.findall(sentence))
        method = re.sub(r"_(\w)", lambda m: m.group(1).upper(), kind)
        throws = " throws InterruptedException" if kind == "wait" else ""
        out += ["", f"    @{KINDS[kind][1]}({_java(step_pattern(sentence, style['patterns']))})",
                f"    public void {method}({params}){throws} {{", f"        {_JAVA_BODY[kind]}", "    }"]
    return "\n".join(out + ["}", ""])


def _howto(style: dict, stem: str, path: str, ios: bool, plan: Plan, notes: list[str]) -> str:
    pkg = style["package"]
    secrets = sorted({s.value[4:] for s in plan.steps if s.secret})
    app = "C:/path/to/app.apk" if not ios else "/path/to/App.app"
    lines = [f"# Run \"{plan.name}\" with Cucumber", "",
             f"Exported from Test Buddy in the \"{style['name']}\" step style. {len(plan.steps)} steps.", ""]
    lines += [f"Note: {n}" for n in notes] + ([""] if notes else [])
    lines += ["## 1. Copy the files into your Maven project", "| File | Where |", "|---|---|",
              f"| `src/test/resources/features/{stem}.feature` | the same path, or your features folder |",
              f"| `Elements.java`, `MobileActions.java`, `Hooks.java`, `Steps.java`, `RunCucumberTest.java` | "
              f"`src/test/java/{path}/` (package `{pkg}`) |",
              "| `pom-dependencies.xml` | add its dependencies to your `pom.xml` (keep the versions you already have) |",
              ""]
    if secrets:
        lines += ["## 2. Set the secrets (never in a file)", "Windows PowerShell:", "```powershell"]
        lines += [f'$env:{n} = "<the value>"' for n in secrets] + ["```", "macOS and Linux:", "```sh"]
        lines += [f'export {n}="<the value>"' for n in secrets] + ["```", ""]
    lines += ["## 3. Run", "Start Appium (`appium`)" + (" and an iPhone simulator or a real iPhone (on a Mac)."
                                                           if ios else " and an emulator, or connect a phone."),
              "```powershell", f'mvn test "-Dtest=RunCucumberTest" "-Dapp={app}"', "```",
              "Leave out `-Dapp` if the app is already installed. On Perfecto (token in `PERFECTO_TOKEN`):",
              "```powershell",
              f'mvn test "-Dtest=RunCucumberTest" "-Dtarget=perfecto" "-DcloudName=yourcloud" "-Dapp=PRIVATE:app.'
              + ("ipa" if ios else "apk") + '"', "```",
              f"Only scenarios tagged `@{style['tag']}` run. Report: `target/cucumber-report.html`.", "",
              "The runner uses TestNG (`RunCucumberTest`), which works with Cucumber 7 and 8 (Cucumber 8 marks its "
              "TestNG module as deprecated). A project that runs Cucumber with JUnit can delete `RunCucumberTest.java` "
              "and keep its own runner: add the package `" + pkg + "` to its glue.", "",
              "## 4. Reuse it",
              "- More data: add rows to the Examples table." if style["outline"] else
              "- More scenarios: copy the Scenario and change the quoted values.",
              "- A new element: add one line to `Elements.java`.",
              "- Your project already opens the app? Delete `Hooks.java`'s @Before and @After and make "
              "`Hooks.driver()` return your driver.",
              "- Your project already has a step with the same sentence? Delete it from `Steps.java`.",
              "- Steps marked RISKY only run with `TB_APPROVE_RISKY=yes`. Set it only in a test environment.", ""]
    return "\n".join(lines)


# ---------------------------------------------------------------------------------------------- Java templates

_ELEMENTS = """package @PKG@;

import io.appium.java_client.AppiumBy;
import org.openqa.selenium.By;

import java.util.LinkedHashMap;
import java.util.Map;

/** The elements the feature files name, and how to find each one. */
public final class Elements {

    public static final String @APP_FIELD@ = @APP_ID@;

    /** A locator, plus which match to use when several elements match it (1 = first). */
    public record Target(By by, int index) {}

    private static final Map<String, Target> BY_NAME = new LinkedHashMap<>();

    static {
@ADDS@    }

    private Elements() {}

    public static Target get(String name) {
        Target target = BY_NAME.get(name);
        if (target == null) {
            throw new IllegalArgumentException("No element called \\"" + name + "\\" in Elements.java. Known: " + BY_NAME.keySet());
        }
        return target;
    }

    private static void add(String name, By by) {
        add(name, by, 1);
    }

    private static void add(String name, By by, int index) {
        BY_NAME.put(name, new Target(by, index));
    }
}
"""

_ACTIONS = """package @PKG@;

import io.appium.java_client.AppiumBy;
import io.appium.java_client.AppiumDriver;
import io.appium.java_client.HidesKeyboard;
import org.openqa.selenium.StaleElementReferenceException;
import org.openqa.selenium.TimeoutException;
import org.openqa.selenium.WebElement;
import org.openqa.selenium.support.ui.WebDriverWait;

import java.time.Duration;
import java.util.HashMap;
import java.util.List;
import java.util.Map;

/** What the steps do. Each waits for the element and retries while the screen is still changing. */
public class MobileActions {

    private static final Duration WAIT = Duration.ofSeconds(20);

    private final AppiumDriver driver;

    public MobileActions(AppiumDriver driver) {
        this.driver = driver;
    }

    private WebDriverWait waiting(Duration time) {
        WebDriverWait wait = new WebDriverWait(driver, time);
        wait.ignoring(StaleElementReferenceException.class);
        return wait;
    }

    /** The element, once it is shown. */
    public WebElement find(String name) {
        Elements.Target t = Elements.get(name);
        return waiting(WAIT).withMessage("\\"" + name + "\\" (" + t.by() + ") is not on the screen").until(d -> {
            List<WebElement> shown = d.findElements(t.by()).stream().filter(WebElement::isDisplayed).toList();
            return shown.size() >= t.index() ? shown.get(t.index() - 1) : null;
        });
    }

    public void tap(String name) {
        find(name).click();
    }

    public void type(String name, String text) {
        WebElement e = find(name);
        e.clear();
        e.sendKeys(text);
    }

    public void checkText(String name, String expected) {
        String[] last = {""};
        try {
            waiting(WAIT).until(d -> {
                last[0] = shownText(find(name));
                return last[0].equals(expected);
            });
        } catch (TimeoutException e) {
            throw new AssertionError("\\"" + name + "\\" shows \\"" + last[0] + "\\", expected \\"" + expected + "\\"");
        }
    }

    public void checkShown(String name) {
        find(name);
    }

    public void checkNotShown(String name) {
        Elements.Target t = Elements.get(name);
        try {
            waiting(Duration.ofSeconds(3)).until(d -> d.findElements(t.by()).stream().noneMatch(WebElement::isDisplayed));
        } catch (TimeoutException e) {
            throw new AssertionError("\\"" + name + "\\" is still on the screen");
        }
    }

    public void hideKeyboard() {
        try {
            if (driver instanceof HidesKeyboard keyboard) keyboard.hideKeyboard();
        } catch (RuntimeException ignored) {
            // the keyboard was not open
        }
    }

    static String shownText(WebElement e) {
@SHOWN_TEXT@    }

    /** The element's id for "mobile:" gestures (works with every java-client version). */
    static String idOf(WebElement e) {
        try {
            return (String) e.getClass().getMethod("getId").invoke(e);
        } catch (ReflectiveOperationException ex) {
            throw new IllegalStateException("Cannot read the element id of " + e, ex);
        }
    }
@SCROLL@@BACK@@GESTURES@}
"""

_ANDROID_TEXT = """        return e.getText() == null ? "" : e.getText().trim();
"""
_IOS_TEXT = """        String t = e.getText();
        if (t == null || t.isEmpty()) t = e.getAttribute("value");  // text fields show their value
        return t == null ? "" : t.trim();
"""

_ANDROID_SCROLL = """
    public void scrollTo(String visibleText) {
        driver.findElement(AppiumBy.androidUIAutomator(
                "new UiScrollable(new UiSelector().scrollable(true)).scrollIntoView(new UiSelector().text(\\""
                        + visibleText.replace("\\"", "\\\\\\"") + "\\"))"));
    }
"""
_IOS_SCROLL = """
    public void scrollTo(String visibleText) {
        String q = "\\"" + visibleText.replace("\\\\", "\\\\\\\\").replace("\\"", "\\\\\\"") + "\\"";
        driver.executeScript("mobile: scroll", Map.of("predicateString", "label == " + q + " OR value == " + q,
                "toVisible", true));
    }
"""
_ANDROID_BACK = """
    public void back() {
        driver.navigate().back();
    }
"""
_IOS_BACK = """
    public void back() {
        List<WebElement> bar = driver.findElements(AppiumBy.iOSClassChain("**/XCUIElementTypeNavigationBar/XCUIElementTypeButton[1]"));
        if (!bar.isEmpty()) bar.get(0).click();  // the navigation bar's back button
        else driver.navigate().back();
    }
"""
_ANDROID_GESTURES = """
    /** Swipe the way the finger moves ("up" shows what is further down), on the element or the screen. */
    public void swipe(String direction, String name) {
        Map<String, Object> args = new HashMap<>();
        if (name != null) {
            args.put("elementId", idOf(find(name)));
        } else {
            var size = driver.manage().window().getSize();
            args.putAll(Map.of("left", size.width / 10, "top", size.height / 5,
                    "width", size.width * 8 / 10, "height", size.height * 3 / 5));
        }
        args.put("direction", direction);
        args.put("percent", 0.75);
        driver.executeScript("mobile: swipeGesture", args);
    }

    public void longPress(String name, double seconds) {
        driver.executeScript("mobile: longClickGesture", Map.of("elementId", idOf(find(name)),
                "duration", (long) (seconds * 1000)));
    }

    public void doubleTap(String name) {
        driver.executeScript("mobile: doubleClickGesture", Map.of("elementId", idOf(find(name))));
    }
"""
_IOS_GESTURES = """
    /** Swipe the way the finger moves ("up" shows what is further down), on the element or the screen. */
    public void swipe(String direction, String name) {
        Map<String, Object> args = new HashMap<>();
        args.put("direction", direction);
        if (name != null) args.put("elementId", idOf(find(name)));
        driver.executeScript("mobile: swipe", args);
    }

    public void longPress(String name, double seconds) {
        driver.executeScript("mobile: touchAndHold", Map.of("elementId", idOf(find(name)), "duration", seconds));
    }

    public void doubleTap(String name) {
        driver.executeScript("mobile: doubleTap", Map.of("elementId", idOf(find(name))));
    }
"""

_HOOKS_COMMON = """
    public static AppiumDriver driver() {
        AppiumDriver driver = DRIVER.get();
        if (driver == null) throw new IllegalStateException("The app is not open - is the scenario tagged @@TAG@?");
        return driver;
    }

    /** A secret from an environment variable (never written in a file). */
    public static String secret(String name) {
        String value = System.getenv(name);
        if (value == null || value.isEmpty()) {
            throw new IllegalStateException("Set the environment variable " + name + " first (it holds a secret this test types).");
        }
        return value;
    }

    /** Test Buddy asks a person before a risky step. Here: only with TB_APPROVE_RISKY=yes (test environments only). */
    public static void approve(String step) {
        if (!"yes".equalsIgnoreCase(System.getenv("TB_APPROVE_RISKY"))) {
            throw new IllegalStateException("RISKY step " + step + " was not run. Set TB_APPROVE_RISKY=yes to allow it, only in a test environment.");
        }
    }

    @After("@@TAG@")
    public void closeApp(Scenario scenario) {
        AppiumDriver driver = DRIVER.get();
        if (driver == null) return;
        try {
            if (scenario.isFailed()) {
                scenario.attach(driver.getScreenshotAs(OutputType.BYTES), "image/png", "failure screenshot");
            }
        } finally {
            driver.quit();
            DRIVER.remove();
        }
    }

    /** Perfecto: the hub address and the perfecto:options (the token comes from PERFECTO_TOKEN). */
    static URL perfecto(Map<String, Object> options, Scenario scenario) throws Exception {
        String token = System.getenv("PERFECTO_TOKEN");
        if (token == null || token.isBlank()) throw new IllegalStateException("Set the PERFECTO_TOKEN environment variable.");
        String cloud = setting("cloudName", "");
        if (cloud.isEmpty()) throw new IllegalStateException("Set -DcloudName=yourcloud for Perfecto runs.");
        options.put("securityToken", token);
        options.put("scriptName", scenario.getName());
        for (String key : new String[] {"model", "deviceName", "platformVersion"}) {
            if (!setting(key, "").isEmpty()) options.put(key, setting(key, ""));
        }
        String host = cloud.contains(".") ? cloud : cloud + ".perfectomobile.com";
        return new URL("https://" + host + "/nexperience/perfectomobile/wd/hub");
    }

    static String setting(String name, String fallback) {
        String value = System.getProperty(name);
        if (value == null || value.isBlank()) value = System.getenv(name);
        return value == null || value.isBlank() ? fallback : value.trim();
    }
}
"""

_HOOKS_DOC = """/**
 * Opens the app before each scenario tagged @@TAG@ and closes it afterwards. Settings: -Dname=value (or an
 * environment variable with the same name):
 *   target      local (default) or perfecto
 *   appiumUrl   local Appium server, default http://127.0.0.1:4723
 *   app         local: the app file / Perfecto: the app in the repository, e.g. PRIVATE:app.apk (empty = installed)
 *   udid        local: a device id (optional)
 *   cloudName   Perfecto: the "mycompany" part of mycompany.perfectomobile.com
 *   model, deviceName, platformVersion   Perfecto: which device (optional)
 * The Perfecto token is read from the PERFECTO_TOKEN environment variable.
 */"""

_ANDROID_HOOKS = """package @PKG@;

import io.appium.java_client.AppiumDriver;
import io.appium.java_client.android.AndroidDriver;
import io.appium.java_client.android.options.UiAutomator2Options;
import io.cucumber.java.After;
import io.cucumber.java.Before;
import io.cucumber.java.Scenario;
import org.openqa.selenium.OutputType;

import java.net.URL;
import java.time.Duration;
import java.util.HashMap;
import java.util.Map;

""" + _HOOKS_DOC + """
public class Hooks {

    private static final ThreadLocal<AppiumDriver> DRIVER = new ThreadLocal<>();

    @Before("@@TAG@")
    public void openApp(Scenario scenario) throws Exception {
        UiAutomator2Options options = new UiAutomator2Options()
                .setAppPackage(Elements.APP_PACKAGE)
                .setAppWaitActivity("*")
                .setAutoGrantPermissions(true)
                .setNewCommandTimeout(Duration.ofSeconds(120));
        URL server;
        if ("perfecto".equalsIgnoreCase(setting("target", "local"))) {
            Map<String, Object> perfecto = new HashMap<>();
            perfecto.put("appPackage", Elements.APP_PACKAGE);
            if (!setting("app", "").isEmpty()) perfecto.put("app", setting("app", ""));
            server = perfecto(perfecto, scenario);
            if (!perfecto.containsKey("model") && !perfecto.containsKey("deviceName")
                    && !perfecto.containsKey("platformVersion")) {
                perfecto.put("platformVersion", ".*"); // any free Android device
            }
            options.setCapability("perfecto:options", perfecto);
        } else {
            if (!setting("app", "").isEmpty()) options.setApp(setting("app", ""));
            if (!setting("udid", "").isEmpty()) options.setUdid(setting("udid", ""));
            server = new URL(setting("appiumUrl", "http://127.0.0.1:4723"));
        }
        DRIVER.set(new AndroidDriver(server, options));
    }
""" + _HOOKS_COMMON

_IOS_HOOKS = """package @PKG@;

import io.appium.java_client.AppiumDriver;
import io.appium.java_client.ios.IOSDriver;
import io.appium.java_client.ios.options.XCUITestOptions;
import io.cucumber.java.After;
import io.cucumber.java.Before;
import io.cucumber.java.Scenario;
import org.openqa.selenium.OutputType;

import java.net.URL;
import java.time.Duration;
import java.util.HashMap;
import java.util.Map;

""" + _HOOKS_DOC + """
public class Hooks {

    private static final ThreadLocal<AppiumDriver> DRIVER = new ThreadLocal<>();

    @Before("@@TAG@")
    public void openApp(Scenario scenario) throws Exception {
        XCUITestOptions options = new XCUITestOptions()
                .setBundleId(Elements.BUNDLE_ID)
                .setWdaLaunchTimeout(Duration.ofMinutes(10))
                .setNewCommandTimeout(Duration.ofSeconds(120));
        URL server;
        if ("perfecto".equalsIgnoreCase(setting("target", "local"))) {
            Map<String, Object> perfecto = new HashMap<>();
            perfecto.put("bundleId", Elements.BUNDLE_ID);
            if (!setting("app", "").isEmpty()) perfecto.put("app", setting("app", ""));
            server = perfecto(perfecto, scenario);
            options.setCapability("perfecto:options", perfecto);
        } else {
            options.setDeviceName(setting("deviceName", "iPhone 16"));
            if (!setting("platformVersion", "").isEmpty()) options.setPlatformVersion(setting("platformVersion", ""));
            if (!setting("app", "").isEmpty()) options.setApp(setting("app", ""));
            if (!setting("udid", "").isEmpty()) options.setUdid(setting("udid", ""));
            server = new URL(setting("appiumUrl", "http://127.0.0.1:4723"));
        }
        DRIVER.set(new IOSDriver(server, options));
    }
""" + _HOOKS_COMMON

_RUNNER = """package @PKG@;

import io.cucumber.testng.AbstractTestNGCucumberTests;
import io.cucumber.testng.CucumberOptions;

@CucumberOptions(
        features = "src/test/resources/features",
        glue = "@PKG@",
        tags = "@@TAG@",
        plugin = {"pretty", "html:target/cucumber-report.html"})
public class RunCucumberTest extends AbstractTestNGCucumberTests {
}
"""

_POM = """<!-- Add these inside <dependencies> in your pom.xml. If your project already has one of them, keep ITS version. -->

<dependency>
    <groupId>io.cucumber</groupId>
    <artifactId>cucumber-java</artifactId>
    <version>8.1.0</version>
    <scope>test</scope>
</dependency>
<dependency>
    <groupId>io.cucumber</groupId>
    <artifactId>cucumber-testng</artifactId>
    <version>8.1.0</version>
    <scope>test</scope>
</dependency>
<dependency>
    <groupId>io.appium</groupId>
    <artifactId>java-client</artifactId>
    <version>11.1.0</version>
</dependency>
<!-- The same version as selenium-support: without this, Appium takes the newest Selenium 4 it finds. -->
<dependency>
    <groupId>org.seleniumhq.selenium</groupId>
    <artifactId>selenium-api</artifactId>
    <version>4.54.0</version>
</dependency>
<dependency>
    <groupId>org.seleniumhq.selenium</groupId>
    <artifactId>selenium-support</artifactId>
    <version>4.54.0</version>
</dependency>
<dependency>
    <groupId>org.testng</groupId>
    <artifactId>testng</artifactId>
    <version>7.10.2</version>
    <scope>test</scope>
</dependency>
<!-- Cucumber 8 writes its HTML report with Jackson. -->
<dependency>
    <groupId>com.fasterxml.jackson.core</groupId>
    <artifactId>jackson-databind</artifactId>
    <version>2.23.1</version>
    <scope>test</scope>
</dependency>
<dependency>
    <groupId>com.fasterxml.jackson.datatype</groupId>
    <artifactId>jackson-datatype-jdk8</artifactId>
    <version>2.23.1</version>
    <scope>test</scope>
</dependency>
"""
