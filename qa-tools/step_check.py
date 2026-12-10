"""Step check: every step in the feature files must match exactly ONE step definition (Python standard library only).

    python qa-tools/step_check.py <project-folder> [--features <file-or-folder>] [--tags "<tag expression>"]

<project-folder>  the folder with pom.xml (step definitions are read from every .java file under it)
--features        only check these feature files (default: every .feature file under the project)
--tags            only check scenarios matching a tag expression, e.g. "@HKSEG-101" or "@A and not @B"

Prints every step that matches no step definition (it would fail as "undefined") or more than one (ambiguous),
with file and line. Exit code 0 = all steps OK, 1 = problems found.
"""
import argparse
import os
import re
import sys

STEP_ANN_RE = re.compile(r'@(Given|When|Then|And|But)\s*\(\s*(?:value\s*=\s*)?"((?:[^"\\\n]|\\.)*)"')
METHOD_RE = re.compile(r"(?:public|protected|private)?\s*(?:static\s+)?[\w<>\[\], ?]+\s+(\w+)\s*\(")
CLASS_RE = re.compile(r"\bclass\s+(\w+)")
STEP_KEYWORDS = ("Given", "When", "Then", "And", "But", "*")
CUKE_PARAMS = {"{string}": r'(?:"[^"]*"|\'[^\']*\')', "{int}": r"-?\d+", "{float}": r"-?\d*\.?\d+",
               "{double}": r"-?\d*\.?\d+", "{long}": r"-?\d+", "{word}": r"[^\s]+", "{}": r".*",
               "{bigdecimal}": r"-?\d*\.?\d+", "{biginteger}": r"-?\d+", "{byte}": r"-?\d+", "{short}": r"-?\d+"}
SKIP_DIRS = {".git", "target", ".idea", "node_modules", ".agent-backups", "qa-work"}


def java_unescape(s):
    return re.sub(r"\\(.)", lambda m: {"n": "\n", "t": "\t", "\\": "\\", '"': '"', "'": "'"}.get(
        m.group(1), "\\" + m.group(1)), s)


def step_pattern(expr):
    """A step definition's text (regex or Cucumber expression) as a Python regex."""
    try:
        if expr.startswith("^") or expr.endswith("$"):
            return re.compile(expr)
        out, i = "", 0
        while i < len(expr):
            m = re.match(r"\{\w*\}", expr[i:])
            if m:
                out += CUKE_PARAMS.get(m.group(0), r".*")
                i += len(m.group(0))
                continue
            m = re.match(r"\(([^)]*)\)", expr[i:])
            if m:
                out += f"(?:{re.escape(m.group(1))})?"
                i += len(m.group(0))
                continue
            m = re.match(r"[^\s/{(]+(?:/[^\s/{(]+)+", expr[i:])
            if m:
                out += "(?:" + "|".join(re.escape(w) for w in m.group(0).split("/")) + ")"
                i += len(m.group(0))
                continue
            out += re.escape(expr[i])
            i += 1
        return re.compile("^" + out + "$")
    except re.error:
        return None


def files_under(path, ext):
    if os.path.isfile(path):
        return [path] if path.endswith(ext) else []
    out = []
    for root, dirs, files in os.walk(path):
        dirs[:] = [d for d in dirs if d not in SKIP_DIRS]
        out += [os.path.join(root, f) for f in files if f.endswith(ext)]
    return sorted(out)


def read(path):
    with open(path, encoding="utf-8", errors="replace") as f:
        return f.read()


def step_definitions(project):
    defs = []
    for path in files_under(project, ".java"):
        text = read(path)
        if "@Given" not in text and "@When" not in text and "@Then" not in text and "@And" not in text \
                and "@But" not in text:
            continue
        cls = CLASS_RE.search(text)
        for m in STEP_ANN_RE.finditer(text):
            expr = java_unescape(m.group(2))
            meth = METHOD_RE.search(text, m.end())
            defs.append({"expr": expr, "pattern": step_pattern(expr), "file": path,
                         "where": f"{cls.group(1) if cls else '?'}.{meth.group(1) if meth else '?'}"})
    return defs


def tag_match(expr, tags):
    """Evaluates a Cucumber tag expression (and / or / not / parentheses) against a set of tags."""
    if not expr:
        return True
    tokens = re.findall(r"\(|\)|\band\b|\bor\b|\bnot\b|@[^\s()]+", expr)
    py = " ".join(t if t in ("(", ")", "and", "or", "not") else str(t in tags) for t in tokens)
    try:
        return bool(eval(py, {"__builtins__": {}}))  # only True/False/and/or/not/() can be in py
    except SyntaxError:
        sys.exit(f"Cannot read the tag expression: {expr}")


def scenarios(path):
    """Scenarios of a feature file: title, line, tags (incl. feature tags), steps with the first Examples row filled."""
    lines = read(path).replace("\r\n", "\n").split("\n")
    out, pending, feature_tags, cur, background, in_doc = [], [], [], None, [], False
    for no, raw in enumerate(lines, 1):
        line = raw.strip()
        if line.startswith('"""') or line.startswith("```"):
            in_doc = not in_doc
            continue
        if in_doc or not line or line.startswith("#"):
            continue
        if line.startswith("@"):
            pending += line.split()
            continue
        head = line.split(":", 1)[0].strip() if ":" in line else ""
        if head == "Feature":
            feature_tags, pending = pending, []
            continue
        if head in ("Examples", "Scenarios"):
            if cur is not None:
                cur["examples"] = []
            pending = []
            continue
        if head == "Background":
            cur = {"background": True, "steps": [], "examples": None}
            continue
        if head in ("Scenario", "Scenario Outline", "Scenario Template", "Example"):
            cur = {"title": line.split(":", 1)[1].strip(), "line": no, "tags": set(feature_tags + pending),
                   "steps": list(background), "examples": None}
            out.append(cur)
            pending = []
            continue
        if line.startswith("|"):
            if cur is not None and cur.get("examples") is not None:
                cur["examples"].append([c.strip() for c in line.strip("|").split("|")])
            continue
        word = line.split(" ", 1)[0]
        if word in STEP_KEYWORDS and cur is not None:
            step = (no, line[len(word):].strip())
            (background if cur.get("background") else cur["steps"]).append(step)
    for sc in out:
        ex = sc["examples"] or []
        rows = [dict(zip(ex[0], r)) for r in ex[1:]] if len(ex) >= 2 else [{}]
        filled = []
        for row in rows:
            for no, s in sc["steps"]:
                filled.append((no, re.sub(r"<([^>]+)>", lambda m: row.get(m.group(1), m.group(0)), s)))
        sc["filled"] = filled
    return out


def main():
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("project")
    p.add_argument("--features")
    p.add_argument("--tags")
    a = p.parse_args()
    defs = [d for d in step_definitions(a.project) if d["pattern"] is not None]
    bad_defs = [d for d in step_definitions(a.project) if d["pattern"] is None]
    feats = files_under(a.features or a.project, ".feature")
    problems, checked, n_sc = [], 0, 0
    for f in feats:
        for sc in scenarios(f):
            if not tag_match(a.tags, sc["tags"]):
                continue
            n_sc += 1
            seen = set()
            for no, step in sc["filled"]:
                if (no, step) in seen:
                    continue
                seen.add((no, step))
                checked += 1
                hits = [d for d in defs if d["pattern"].search(step)]
                if not hits:
                    problems.append(f"UNDEFINED  {f}:{no}  \"{step}\"  (no step definition matches)")
                elif len({h["expr"] for h in hits}) > 1:
                    which = "; ".join(f"{h['where']}" for h in hits[:4])
                    problems.append(f"AMBIGUOUS  {f}:{no}  \"{step}\"  (matches {len(hits)}: {which})")
    for d in bad_defs:
        problems.append(f"BAD REGEX  {d['where']} ({d['file']}): {d['expr']}")
    print(f"Step check: {n_sc} scenarios, {checked} step lines, {len(defs)} step definitions.")
    if not n_sc:
        print("No scenarios matched. Check --features / --tags.")
    for line in problems:
        print(line)
    print("RESULT: OK, every step matches exactly one step definition." if not problems
          else f"RESULT: {len(problems)} problem(s).")
    sys.exit(1 if problems else 0)


if __name__ == "__main__":
    main()
