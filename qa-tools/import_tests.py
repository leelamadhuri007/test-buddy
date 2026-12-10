"""Bulk import: manual test cases exported from a test management tool (Xray, Zephyr, TestRail, qTest, Excel sheet)
-> qa-work/<group>/test-cases.md + test-cases.csv, ready for /validate-flow and /automate-tests. Standard library only.

    python qa-tools/import_tests.py <export.csv | export.xlsx> [--sheet NAME] [--preview]
                                            [--group-by "<column>" | --story JIRA-123] [--map "Title=Name" ...]
                                            [--qa-work qa-work] [--force]

--preview    show the column mapping, groups and first test cases; write nothing. Always run this first.
--group-by   column that says which story / folder / component a test belongs to: one qa-work folder per value
             (e.g. "Requirement", "Story", "Folder", "Component"). Without it, everything goes to --story.
--map        fix a column the script did not recognise: --map "Steps=Test Script (Step-by-Step)"
--force      overwrite test-cases.md/.csv in a folder that already has them (default: that group is skipped).

One row per test, or one row per STEP (Xray/Zephyr style: the test ID and title only on the first row of a test,
or repeated on every row) both work. Sensitive-looking test data (passwords, PINs, OTPs, card/account numbers) is
masked. Status starts as "Not run"; Automate is kept if the export has it, else "?" (decide in /automate-tests).
"""
import argparse
import csv
import os
import re
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from excel_data import SENSITIVE, pick_sheet, read_workbook, table  # noqa: E402

FIELDS = ["TC ID", "Title", "AC ref", "Priority", "Type", "Preconditions", "Test data", "Steps", "Expected result",
          "Automate"]
SYNONYMS = {
    "TC ID": ["tc id", "test case id", "testcase id", "test id", "case id", "id", "key", "issue key", "tcid",
              "test case key"],
    "Title": ["title", "summary", "name", "test case name", "test name", "test case title", "test case"],
    "AC ref": ["ac ref", "ac", "acceptance criteria", "requirement", "requirements", "covers", "story", "linked issues",
               "references"],
    "Priority": ["priority", "test priority", "severity"],
    "Type": ["type", "test type", "category", "case type"],
    "Preconditions": ["preconditions", "precondition", "pre-condition", "pre-conditions", "pre requisite",
                      "prerequisites", "setup"],
    "Test data": ["test data", "data", "test step data", "input data", "step data"],
    "Steps": ["steps", "test steps", "action", "step", "step action", "test step", "step description",
              "test script (step-by-step) - step", "steps (step)", "description of step"],
    "Expected result": ["expected result", "expected results", "expected", "expected outcome", "result",
                        "step expected result", "test script (step-by-step) - expected result"],
    "Automate": ["automate", "automate?", "automation", "automation type", "automation status", "automatable", "automated"],
}


PRIORITY = {"highest": "P0", "critical": "P0", "blocker": "P0", "high": "P1", "major": "P1", "medium": "P2",
            "normal": "P2", "low": "P3", "lowest": "P3", "minor": "P3", "trivial": "P3"}


def norm(s):
    return re.sub(r"\s+", " ", (s or "").strip().lower())


def read_rows(path, sheet):
    if path.lower().endswith((".xlsx", ".xlsm")):
        sheets = read_workbook(path)
        header, data, _ = table(sheets[pick_sheet(sheets, sheet)])
        return header, data
    with open(path, encoding="utf-8-sig", newline="") as f:
        sample = f.read(4096)
        f.seek(0)
        try:
            dialect = csv.Sniffer().sniff(sample, delimiters=",;\t")
        except csv.Error:
            dialect = csv.excel
        rows = [r for r in csv.reader(f, dialect) if any(c.strip() for c in r)]
    return rows[0], [r + [""] * (len(rows[0]) - len(r)) for r in rows[1:]]


def mapping(header, overrides, group_by):
    found, used = {}, set()
    for field, col in overrides.items():
        if col not in header:
            sys.exit(f"--map: no column '{col}'. Columns: {', '.join(header)}")
        found[field] = header.index(col)
        used.add(header.index(col))
    for field in FIELDS:
        if field in found:
            continue
        for syn in SYNONYMS[field]:          # most specific synonyms first; a column is used once
            idx = next((i for i, h in enumerate(header) if norm(h) == syn and i not in used
                        and h != group_by), None)
            if idx is not None:
                found[field] = idx
                used.add(idx)
                break
    return found, [h for i, h in enumerate(header) if i not in used and h != group_by]


def numbered(items):
    items = [i.strip() for i in items if i and i.strip()]
    if len(items) == 1:
        return items[0]
    return "\n".join(i if re.match(r"^\d+[.)]", i) else f"{n}. {i}" for n, i in enumerate(items, 1))


def build(header, data, cols, group_col, story):
    tests, cur = [], None
    gi = header.index(group_col) if group_col else None

    def val(row, field):
        return row[cols[field]].strip() if field in cols else ""
    for row in data:
        tc, title = val(row, "TC ID"), val(row, "Title")
        new = (tc and (cur is None or tc != cur["TC ID"])) or (not tc and title and (cur is None or title != cur["Title"]))
        if new:
            cur = {f: val(row, f) for f in FIELDS}
            cur["_steps"], cur["_expected"], cur["_data"] = [], [], []
            cur["_group"] = (row[gi].strip() if gi is not None else "") or story
            tests.append(cur)
        elif cur is None:
            continue
        cur["_steps"].append(val(row, "Steps"))
        cur["_expected"].append(val(row, "Expected result"))
        cur["_data"].append(val(row, "Test data"))
    for n, t in enumerate(tests, 1):
        t["Steps"] = numbered(t.pop("_steps"))
        exp = t.pop("_expected")
        t["Expected result"] = numbered(exp) if sum(1 for e in exp if e) > 1 else next((e for e in exp if e), "")
        data_vals = [d for d in t.pop("_data") if d]
        t["Test data"] = "; ".join(dict.fromkeys(data_vals))
        if SENSITIVE.search(t["Test data"]):
            t["Test data"] = re.sub(r"(?i)((?:pass\w*|pwd|pin|mpin|otp|cvv|token|secret)\s*[:=]\s*)\S+", r"\1****",
                                    t["Test data"])
        t["TC ID"] = t["TC ID"] or f"TC_IMPORTED_{n}"
        t["Priority"] = PRIORITY.get(norm(t["Priority"]), t["Priority"])
        auto = norm(t["Automate"])
        t["Automate"] = ("Yes" if auto in ("yes", "y", "true", "automatable", "automated", "to be automated")
                         else "No" if auto in ("no", "n", "false", "manual", "not automatable") else t["Automate"] or "?")
        t["Group"] = re.sub(r"[^A-Za-z0-9_.-]+", "-", t.pop("_group") or "IMPORTED").strip("-")
    return tests


def write_group(folder, name, tests, source):
    os.makedirs(folder, exist_ok=True)
    with open(os.path.join(folder, "test-cases.csv"), "w", encoding="utf-8", newline="") as f:
        w = csv.writer(f)
        w.writerow(FIELDS)
        for t in tests:
            w.writerow([t[k] for k in FIELDS])
    br = lambda s: (s or "").replace("|", "\\|").replace("\r", "").replace("\n", "<br>")  # noqa: E731
    lines = [f"# {name} - Manual test cases", "",
             f"Imported from `{os.path.basename(source)}` by `import_tests.py`. Review before validating: imported "
             "steps may be vague or out of date.", "", "---", ""]
    for t in tests:
        lines += [f"### {t['TC ID']} - {t['Title']}", "| Field | Value |", "|---|---|"]
        for k in FIELDS[2:-1]:
            lines.append(f"| {k} | {br(t[k]) or '-'} |")
        lines += [f"| Automate? | {br(t['Automate'])} |", "| Status | Not run |", ""]
    with open(os.path.join(folder, "test-cases.md"), "w", encoding="utf-8", newline="\n") as f:
        f.write("\n".join(lines))
    req = os.path.join(folder, "requirement.md")
    if not os.path.exists(req):
        with open(req, "w", encoding="utf-8", newline="\n") as f:
            f.write(f"# {name}\n\nNo requirement text: test cases imported from `{os.path.basename(source)}`.\n"
                    "Paste the story and acceptance criteria here if you have them.\n")


def main():
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("export")
    p.add_argument("--sheet")
    p.add_argument("--preview", action="store_true")
    p.add_argument("--group-by")
    p.add_argument("--story", default="IMPORTED")
    p.add_argument("--map", action="append", default=[])
    p.add_argument("--qa-work", default="qa-work")
    p.add_argument("--force", action="store_true")
    a = p.parse_args()
    header, data = read_rows(a.export, a.sheet)
    if a.group_by and a.group_by not in header:
        sys.exit(f"--group-by: no column '{a.group_by}'. Columns: {', '.join(header)}")
    overrides = dict(m.split("=", 1) for m in a.map)
    cols, unused = mapping(header, overrides, a.group_by)
    print("Column mapping:")
    for f in FIELDS:
        print(f"  {f:<16} <- {header[cols[f]] if f in cols else '(not found)'}")
    if unused:
        print("  not used: " + ", ".join(unused))
    if "Title" not in cols or "Steps" not in cols:
        sys.exit("Title and Steps columns are needed: add --map \"Title=<column>\" / --map \"Steps=<column>\".")
    tests = build(header, data, cols, a.group_by, a.story)
    groups = {}
    for t in tests:
        groups.setdefault(t["Group"], []).append(t)
    print(f"\n{len(tests)} test cases from {len(data)} rows, in {len(groups)} group(s):")
    for g, ts in groups.items():
        exists = os.path.exists(os.path.join(a.qa_work, g, "test-cases.md"))
        print(f"  {g}: {len(ts)} test cases" + ("  (already has test-cases.md: " +
                                                ("will overwrite" if a.force else "SKIPPED, use --force") + ")"
                                                if exists else ""))
    if a.preview:
        for t in tests[:3]:
            print(f"\n--- {t['TC ID']} - {t['Title']} [{t['Group']}]\nSteps:\n{t['Steps']}\nExpected:\n"
                  f"{t['Expected result']}")
        print("\nPreview only: nothing written. Run again without --preview to write the files.")
        return
    for g, ts in groups.items():
        folder = os.path.join(a.qa_work, g)
        if os.path.exists(os.path.join(folder, "test-cases.md")) and not a.force:
            continue
        write_group(folder, g, ts, a.export)
        print(f"Wrote {folder}/test-cases.md + test-cases.csv")


if __name__ == "__main__":
    main()
