"""Jira / Xray CSV exports from the QA files (standard library only). Nothing is sent anywhere: you import the CSV.

    python qa-tools/jira_export.py tests <test-cases.csv> --out <xray-tests.csv> [--story JIRA-123] [--labels a,b]
    python qa-tools/jira_export.py bugs <bugs-folder> --out <jira-bugs.csv> [--story JIRA-123] [--labels a,b] [--all]

tests  Xray "Test Case Importer" CSV: one row per test step, rows of the same test share the TC ID column.
       In Jira: Xray > Test Case Importer > CSV; map TCID -> Test ID (grouping), Summary, Priority, Labels,
       Description, Test Type, Action, Data, Expected Result, Requirement -> link to the story.
bugs   Jira "External system import" CSV: one row per bug report (BUG-*.md) that has no Jira key yet (--all: every bug).
       In Jira: System > External System Import > CSV; map Summary, Issue Type, Priority, Description (wiki markup),
       Environment, Labels; map Story / Severity to your project's fields or leave them out.
Priority mapping (change below if your Jira differs): P0 -> Highest, P1 -> High, P2 -> Medium, P3 -> Low.
"""
import argparse
import csv
import glob
import os
import re
import sys

PRIORITY = {"P0": "Highest", "P1": "High", "P2": "Medium", "P3": "Low"}


def split_numbered(text):
    """'1. a\\n2. b' -> [(1, 'a'), (2, 'b')]; '1-3. x' -> [(3, '1-3. x')]; unnumbered -> [(None, text)]."""
    items = []
    for line in re.split(r"\r?\n|<br\s*/?>", text or ""):
        line = line.strip()
        if not line:
            continue
        m = re.match(r"^(\d+)(?:\s*-\s*(\d+))?[.)]\s*(.*)$", line)
        if m:
            n = int(m.group(2) or m.group(1))
            items.append((n, line if m.group(2) else m.group(3)))
        elif items:
            items[-1] = (items[-1][0], items[-1][1] + " " + line)
        else:
            items.append((None, line))
    return items


def col(row, *names):
    low = {k.strip().lower(): v for k, v in row.items() if k}
    for n in names:
        if n.lower() in low:
            return (low[n.lower()] or "").strip()
    return ""


def export_tests(a):
    with open(a.source, encoding="utf-8-sig", newline="") as f:
        tests = list(csv.DictReader(f))
    if not tests:
        sys.exit(f"No test cases in {a.source}")
    out = [["TCID", "Summary", "Priority", "Labels", "Description", "Test Type", "Action", "Data", "Expected Result",
            "Requirement"]]
    labels = ";".join(x for x in (a.labels or "").split(",") if x)
    for t in tests:
        tc = col(t, "TC ID", "TCID", "Test ID")
        steps = split_numbered(col(t, "Steps"))
        expected = split_numbered(col(t, "Expected result", "Expected Result"))
        by_step = {}
        for n, e in expected:
            key = n if n is not None else (steps[-1][0] if steps else None)
            by_step.setdefault(key, []).append(e)
        desc = "\n".join(x for x in [f"AC: {col(t, 'AC ref')}" if col(t, "AC ref") else "",
                                     f"Type: {col(t, 'Type')}" if col(t, "Type") else "",
                                     f"Preconditions: {col(t, 'Preconditions')}" if col(t, "Preconditions") else "",
                                     f"Automate: {col(t, 'Automate')}" if col(t, "Automate") else ""] if x)
        for i, (n, action) in enumerate(steps or [(None, "(no steps)")]):
            exp = " / ".join(by_step.get(n, []))
            if i == len(steps) - 1 and None in by_step and n is not None:
                exp = " / ".join(filter(None, [exp] + by_step[None]))
            first = i == 0
            out.append([tc, col(t, "Title") if first else "", PRIORITY.get(col(t, "Priority").upper(), col(t, "Priority"))
                        if first else "", labels if first else "", desc if first else "", "Manual" if first else "",
                        action, col(t, "Test data") if first else "", exp, (a.story or "") if first else ""])
    write(a.out, out)
    print(f"Wrote {len(tests)} test cases ({len(out) - 1} step rows) to {a.out}")


def md_sections(text):
    sec, cur = {}, "_top"
    for line in text.splitlines():
        m = re.match(r"^##\s+(.*)$", line)
        if m:
            cur = m.group(1).strip().lower()
            continue
        sec.setdefault(cur, []).append(line)
    return {k: "\n".join(v).strip() for k, v in sec.items()}


def wiki(md):
    """Markdown -> Jira wiki markup (enough for bug reports)."""
    out = []
    for line in md.splitlines():
        line = re.sub(r"\*\*(.+?)\*\*", r"*\1*", line)
        line = re.sub(r"`([^`]+)`", r"{{\1}}", line)
        line = re.sub(r"\[([^\]]+)\]\(([^)]+)\)", r"[\1|\2]", line)
        m = re.match(r"^\s*\d+[.)]\s+(.*)$", line)
        if m:
            line = "# " + m.group(1)
        elif re.match(r"^\s*[-*]\s+", line):
            line = "* " + re.sub(r"^\s*[-*]\s+", "", line)
        out.append(line)
    return "\n".join(out).strip()


def export_bugs(a):
    files = sorted(glob.glob(os.path.join(a.source, "BUG-*.md")))
    if not files:
        sys.exit(f"No BUG-*.md files in {a.source}")
    out = [["Summary", "Issue Type", "Priority", "Severity", "Description", "Environment", "Labels", "Story",
            "Source file"]]
    skipped = []
    for path in files:
        with open(path, encoding="utf-8") as f:
            text = f.read()
        key = re.search(r"Jira key:\s*([A-Z][A-Z0-9]+-\d+)", text)
        if key and not a.all:
            skipped.append(f"{os.path.basename(path)} (already {key.group(1)})")
            continue
        title = re.search(r"^#\s+(?:BUG-\d+\s*-\s*)?(.+)$", text, re.MULTILINE)
        fields = {}
        for line in text.splitlines():
            cells = [c.strip() for c in line.strip().strip("|").split("|")]
            if len(cells) == 2 and cells[0] and not set(cells[0]) <= {"-"}:
                fields[cells[0].lower()] = cells[1]

        def word(v):
            m = re.search(r"\*\*([^*]+)\*\*", v or "")
            return (m.group(1) if m else (v or "").split(":")[0]).strip()

        sec = md_sections(text)
        parts = []
        for name in ("steps to reproduce", "expected result", "actual result", "evidence", "notes"):
            if sec.get(name):
                parts.append(f"h3. {name.capitalize()}\n{wiki(sec[name])}")
        head = [f"*{label}:* {wiki(fields.get(key, ''))}" for label, key in
                (("Story / AC", "story / ac"), ("Test case", "test case"), ("Preconditions", "preconditions"),
                 ("Reproducibility", "reproducibility"))]
        desc = "\n".join(h for h in head if not h.endswith(":* ")) + "\n\n" + "\n\n".join(parts)
        story = a.story or (re.match(r"([A-Z][A-Z0-9]+-\d+)", fields.get("story / ac", "")) or [""])[0]
        out.append([title.group(1).strip() if title else os.path.basename(path), "Bug",
                    word(fields.get("priority (suggested)", fields.get("priority", ""))),
                    word(fields.get("severity (suggested)", fields.get("severity", ""))),
                    re.sub(r"\[REDACTED\]", "[REDACTED]", desc), fields.get("environment", ""),
                    " ".join(x for x in ["qa-agent"] + (a.labels or "").split(",") if x), story,
                    os.path.basename(path)])
    write(a.out, out)
    print(f"Wrote {len(out) - 1} bug(s) to {a.out}" + (f"; skipped: {', '.join(skipped)}" if skipped else ""))


def write(path, rows):
    os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
    with open(path, "w", encoding="utf-8-sig", newline="") as f:
        csv.writer(f).writerows(rows)


def main():
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = p.add_subparsers(dest="cmd", required=True)
    for name, fn in (("tests", export_tests), ("bugs", export_bugs)):
        s = sub.add_parser(name)
        s.add_argument("source")
        s.add_argument("--out", required=True)
        s.add_argument("--story")
        s.add_argument("--labels")
        s.add_argument("--all", action="store_true")
        s.set_defaults(fn=fn)
    a = p.parse_args()
    a.fn(a)


if __name__ == "__main__":
    main()
