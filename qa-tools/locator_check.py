"""Locator check: are the locators that a scenario's steps use the ones proven on the device? (standard library only)

    python qa-tools/locator_check.py <project-folder> --recordings <folder> [--features <file-or-folder>]
                                             [--tags "<tag expression>"]

For every step of the selected scenarios it follows: step -> step definition -> page-class methods it calls (and the
helpers those call) -> the locators used there (string constants, By.id/xpath/accessibilityId values, @FindBy-style
annotations). Each locator is compared with the locators recorded by LiveDevice in the recording files
(the `Locator` column of the actions.md tables, e.g. `id=btn_login`, `text=Login`, `desc=Back`).

    RECORDED      the locator was used/seen on the device during validation
    NOT RECORDED  never seen on the device: unproven, maybe out of date. Check it on the device before trusting it.

Static analysis: it finds most locators, not all (e.g. ones built at run time). Exit code 0 always; read the summary.
"""
import argparse
import os
import re
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from step_check import files_under, read, scenarios, step_definitions, tag_match  # noqa: E402

METHOD_DECL = r"(?:public|protected|private|static|final|synchronized|\s)+[\w<>\[\], ?.]+\s+{name}\s*\([^)]*\)\s*(?:throws[^{{]+)?\{{"
FIELD_RE = re.compile(r"(?:private|protected|public|static|final|\s)+([A-Z]\w*)\s+(\w+)\s*(?:=|;)")
CONST_RE = re.compile(r"(?:static\s+final|final\s+static)\s+(?:String|By)\s+(\w+)\s*=\s*([^;]+);")
ANNOT_FIELD_RE = re.compile(r"(@\w*FindBy\w*\s*\(([^)]*)\))\s*(?:@\w+(?:\([^)]*\))?\s*)*(?:private|protected|public)?\s*[\w<>]+\s+(\w+)\s*;")
CALL_RE = re.compile(r"\b(\w+)\s*\.\s*(\w+)\s*\(")
BARE_CALL_RE = re.compile(r"(?<![.\w])(\w+)\s*\(")
STRING_RE = re.compile(r'"((?:[^"\\]|\\.)*)"')
LOCATOR_CONTEXT = re.compile(r"(By\.\w+|AppiumBy\.\w+|MobileBy\.\w+|accessibilityId|UiSelector|findElement\w*|"
                             r"\b(?:id|xpath|accessibility|uiAutomator|iOSNsPredicate|iOSClassChain)\s*=)\s*\(?\s*$")
KEYWORDS = {"if", "for", "while", "switch", "catch", "return", "new", "super", "this", "synchronized"}


def method_body(text, name):
    m = re.search(METHOD_DECL.format(name=re.escape(name)), text)
    if not m:
        return None
    depth, i = 1, m.end()
    while i < len(text) and depth:
        depth += {"{": 1, "}": -1}.get(text[i], 0)
        i += 1
    return text[m.end():i - 1]


def looks_like_locator(s):
    return bool(re.search(r":id/|^\(?//|UiSelector|^[a-z][a-z0-9]*(?:_[a-z0-9]+)+$|^[a-z]+(?:[A-Z][a-z0-9]*)+$", s))


def locators_in(text, body, depth=0, seen=None):
    """Locator strings used in a method body (plus constants/annotated fields it uses, plus same-class helpers)."""
    seen = seen if seen is not None else set()
    found = []
    consts = {n: STRING_RE.findall(v) for n, v in CONST_RE.findall(text)}
    annotated = {f: STRING_RE.findall(args) for _, args, f in ANNOT_FIELD_RE.findall(text)}
    for name in set(re.findall(r"\b(\w+)\b", body)):
        for v in consts.get(name, []) + annotated.get(name, []):
            found.append((name, v))
    for m in STRING_RE.finditer(body):
        before = body[max(0, m.start() - 40):m.start()]
        if LOCATOR_CONTEXT.search(before) or looks_like_locator(m.group(1)):
            found.append(("", m.group(1)))
    if depth < 2:
        for m in BARE_CALL_RE.finditer(body):
            name = m.group(1)
            if name in KEYWORDS or name in seen:
                continue
            seen.add(name)
            inner = method_body(text, name)
            if inner:
                found += locators_in(text, inner, depth + 1, seen)
    return found


def normalise(loc):
    loc = loc.strip()
    loc = re.sub(r"\|\d+$", "", loc)
    kind, _, value = loc.partition("=") if re.match(r"^(id|text|textcontains|desc|xpath)=", loc) else ("", "", loc)
    if ":id/" in value:
        value = value.split(":id/", 1)[1]
    return kind, value


def recorded_locators(folder):
    rec = {}
    for path in files_under(folder, ".md"):
        for line in read(path).splitlines():
            cells = [c.strip().strip("`") for c in line.strip().strip("|").split("|")]
            for c in cells:
                if re.match(r"^(id|text|textcontains|desc|xpath)=", c):
                    rec.setdefault(normalise(c), set()).add(os.path.basename(path))
    return rec


def is_recorded(value, rec):
    _, v = normalise(value)
    hits = set()
    for (kind, rv), files in rec.items():
        if v == rv or (kind in ("text", "textcontains", "desc", "id") and len(rv) > 2 and
                       ("'" + rv + "'" in v or '"' + rv + '"' in v or "\\\"" + rv + "\\\"" in v)):
            hits |= files
    return sorted(hits)


def main():
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("project")
    p.add_argument("--recordings", required=True)
    p.add_argument("--features")
    p.add_argument("--tags")
    a = p.parse_args()

    java = {path: read(path) for path in files_under(a.project, ".java")}
    classes = {}
    for path, text in java.items():
        for c in re.findall(r"\bclass\s+(\w+)", text):
            classes.setdefault(c, text)
    defs = [d for d in step_definitions(a.project) if d["pattern"] is not None]
    rec = recorded_locators(a.recordings)
    print(f"Locator check: {len(rec)} distinct locators in the recordings under {a.recordings}")

    total, unproven, shown = 0, 0, set()
    for f in files_under(a.features or a.project, ".feature"):
        for sc in scenarios(f):
            if not tag_match(a.tags, sc["tags"]):
                continue
            print(f"\n== {sc['title']}  ({f}:{sc['line']})")
            for no, step in sc["filled"]:
                hits = [d for d in defs if d["pattern"].search(step)]
                if len(hits) != 1:
                    print(f"   line {no}: \"{step}\" -> no single step definition (run step_check.py)")
                    continue
                glue_text = java[hits[0]["file"]]
                body = method_body(glue_text, hits[0]["where"].split(".")[-1]) or ""
                fields = {var: typ for typ, var in FIELD_RE.findall(glue_text)}
                calls = []
                for obj, meth in CALL_RE.findall(body):
                    cls = fields.get(obj, obj if obj in classes else None)
                    if cls in classes and (cls, meth) not in calls:
                        calls.append((cls, meth))
                for cls, meth in calls:
                    text = classes[cls]
                    mbody = method_body(text, meth)
                    if mbody is None:
                        continue
                    locs = sorted(set(locators_in(text, mbody)))
                    if not locs:
                        continue
                    for name, value in locs:
                        key = (cls, meth, value)
                        status_files = is_recorded(value, rec)
                        if key not in shown:
                            total += 1
                            unproven += 0 if status_files else 1
                            shown.add(key)
                        status = ("RECORDED (" + ", ".join(status_files[:3]) + ")") if status_files else "NOT RECORDED"
                        label = f"{name} = " if name else ""
                        print(f"   line {no}: {cls}.{meth}()  {label}\"{value}\"  -> {status}")
    print(f"\nRESULT: {total} locators checked, {total - unproven} recorded on the device, {unproven} NOT RECORDED.")
    if unproven:
        print("Check every NOT RECORDED locator on the device (LiveDevice `screen`) before relying on it.")


if __name__ == "__main__":
    main()
