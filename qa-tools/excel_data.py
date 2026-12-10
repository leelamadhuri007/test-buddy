"""Read test data from the project's Excel (.xlsx / .xlsm) files. Standard library only: no pip install needed.

Used by the Copilot QA commands. Sensitive columns (password, PIN, OTP, token, CVV, card/account number...) are
MASKED in every output, so they never appear in the chat. To type a secret on the device without printing it, use
`value` inside the LiveDevice command (PowerShell):

    java ../live-mode/LiveDevice.java type --hide 3 "$(python qa-tools/excel_data.py value <file> --sheet Login --where TC_ID=TC_LOGIN_1 --column Password)"

Commands:
    list  <file-or-folder>                         sheets, header columns and row counts of every Excel file
    show  <file> [--sheet S] [--where COL=VALUE ...] [--columns A,B] [--limit N]
                                                    rows (sensitive columns masked)
    find  <file-or-folder> <text>                  every row, in every file and sheet, with a cell containing <text>
    value <file> [--sheet S] --where COL=VALUE ... --column COL
                                                    one raw cell value, for use inside another command only
"""
import argparse
import os
import re
import sys
import zipfile
import xml.etree.ElementTree as ET

NS = {"m": "http://schemas.openxmlformats.org/spreadsheetml/2006/main",
      "r": "http://schemas.openxmlformats.org/officeDocument/2006/relationships",
      "pr": "http://schemas.openxmlformats.org/package/2006/relationships"}
SENSITIVE = re.compile(r"pass|pwd|\bpin\b|mpin|tpin|otp|secret|token|cvv|cvc|card.?(no|num)|acc(oun)?t.?(no|num)",
                       re.IGNORECASE)
EXCEL_EXT = (".xlsx", ".xlsm")


def col_index(ref):
    letters = re.match(r"[A-Z]+", ref).group(0)
    n = 0
    for ch in letters:
        n = n * 26 + ord(ch) - 64
    return n - 1


def read_workbook(path):
    """Return {sheet name: list of rows (lists of strings)}."""
    with zipfile.ZipFile(path) as z:
        shared = []
        if "xl/sharedStrings.xml" in z.namelist():
            for si in ET.fromstring(z.read("xl/sharedStrings.xml")).findall("m:si", NS):
                shared.append("".join(t.text or "" for t in si.iter("{%s}t" % NS["m"])))
        wb = ET.fromstring(z.read("xl/workbook.xml"))
        rels = {r.get("Id"): r.get("Target")
                for r in ET.fromstring(z.read("xl/_rels/workbook.xml.rels")).findall("pr:Relationship", NS)}
        sheets = {}
        for s in wb.find("m:sheets", NS).findall("m:sheet", NS):
            target = rels[s.get("{%s}id" % NS["r"])].lstrip("/")
            target = target if target.startswith("xl/") else "xl/" + target
            rows = []
            for row in ET.fromstring(z.read(target)).iter("{%s}row" % NS["m"]):
                cells = {}
                for c in row.findall("m:c", NS):
                    t, v = c.get("t"), c.find("m:v", NS)
                    if t == "s" and v is not None:
                        val = shared[int(v.text)]
                    elif t == "inlineStr":
                        val = "".join(x.text or "" for x in c.iter("{%s}t" % NS["m"]))
                    elif t == "b" and v is not None:
                        val = "TRUE" if v.text == "1" else "FALSE"
                    else:
                        val = v.text if v is not None and v.text is not None else ""
                        if re.fullmatch(r"-?\d+\.0", val):
                            val = val[:-2]
                    cells[col_index(c.get("r"))] = val.strip()
                if cells:
                    rows.append([cells.get(i, "") for i in range(max(cells) + 1)])
            sheets[s.get("name")] = rows
        return sheets


def table(rows):
    """Split rows into (header, data rows). The header is the first row with 2 or more filled cells."""
    for i, r in enumerate(rows):
        if sum(1 for x in r if x) >= 2:
            header = [h or f"col{j + 1}" for j, h in enumerate(r)]
            data = [r + [""] * (len(header) - len(r)) for r in rows[i + 1:] if any(r)]
            return header, data, i + 1
    return [], [], 0


def excel_files(path):
    if os.path.isfile(path):
        return [path]
    out = []
    for root, dirs, files in os.walk(path):
        dirs[:] = [d for d in dirs if d not in (".git", "target", "node_modules", ".idea")]
        for f in files:
            if f.lower().endswith(EXCEL_EXT) and not f.startswith("~$"):
                out.append(os.path.join(root, f))
            elif f.lower().endswith(".xls"):
                print(f"SKIPPED (old .xls format, save a copy as .xlsx to read it): {os.path.join(root, f)}")
    return sorted(out)


def mask(header, row):
    return [("****" if v and SENSITIVE.search(h) else v) for h, v in zip(header, row)]


def pick_sheet(sheets, name):
    if name is None:
        return next(iter(sheets))
    for s in sheets:
        if s.lower() == name.lower():
            return s
    sys.exit(f"No sheet '{name}'. Sheets: {', '.join(sheets)}")


def matches(header, row, where):
    for cond in where or []:
        col, _, want = cond.partition("=")
        if col not in header:
            sys.exit(f"No column '{col}'. Columns: {', '.join(header)}")
        if row[header.index(col)].lower() != want.lower():
            return False
    return True


def cmd_list(a):
    for f in excel_files(a.path):
        print(f"\n== {f}")
        try:
            sheets = read_workbook(f)
        except Exception as e:  # noqa: BLE001 - report and continue with the next file
            print(f"   cannot read: {e}")
            continue
        for name, rows in sheets.items():
            header, data, hrow = table(rows)
            masked = [h + (" (masked)" if SENSITIVE.search(h) else "") for h in header]
            print(f"   sheet '{name}': {len(data)} rows, header on row {hrow}: {' | '.join(masked) or '(empty)'}")


def cmd_show(a):
    sheets = read_workbook(a.file)
    name = pick_sheet(sheets, a.sheet)
    header, data, hrow = table(sheets[name])
    cols = [c.strip() for c in a.columns.split(",")] if a.columns else header
    for c in cols:
        if c not in header:
            sys.exit(f"No column '{c}'. Columns: {', '.join(header)}")
    idx = [header.index(c) for c in cols]
    print(f"{a.file} | sheet '{name}'")
    print("| row | " + " | ".join(cols) + " |")
    shown = 0
    for n, r in enumerate(data):
        if matches(header, r, a.where):
            m = mask(header, r)
            print(f"| {hrow + 1 + n} | " + " | ".join(m[i] for i in idx) + " |")
            shown += 1
            if shown >= a.limit:
                print(f"(stopped at --limit {a.limit})")
                break
    if not shown:
        print("(no matching rows)")


def cmd_find(a):
    needle = a.text.lower()
    for f in excel_files(a.path):
        try:
            sheets = read_workbook(f)
        except Exception:  # noqa: BLE001
            continue
        for name, rows in sheets.items():
            header, data, hrow = table(rows)
            for n, r in enumerate(data):
                if any(needle in v.lower() for h, v in zip(header, r) if not SENSITIVE.search(h)):
                    m = mask(header, r)
                    print(f"{f} | sheet '{name}' | row {hrow + 1 + n}: " +
                          "; ".join(f"{h}={v}" for h, v in zip(header, m) if v))


def cmd_value(a):
    sheets = read_workbook(a.file)
    header, data, _ = table(sheets[pick_sheet(sheets, a.sheet)])
    if a.column not in header:
        sys.exit(f"No column '{a.column}'. Columns: {', '.join(header)}")
    hits = [r for r in data if matches(header, r, a.where)]
    if len(hits) != 1:
        sys.exit(f"Expected exactly 1 matching row, found {len(hits)}. Refine --where.")
    sys.stdout.write(hits[0][header.index(a.column)])


def main():
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = p.add_subparsers(dest="cmd", required=True)
    s = sub.add_parser("list"); s.add_argument("path"); s.set_defaults(fn=cmd_list)
    s = sub.add_parser("show"); s.add_argument("file"); s.add_argument("--sheet"); s.add_argument("--where", action="append")
    s.add_argument("--columns"); s.add_argument("--limit", type=int, default=50); s.set_defaults(fn=cmd_show)
    s = sub.add_parser("find"); s.add_argument("path"); s.add_argument("text"); s.set_defaults(fn=cmd_find)
    s = sub.add_parser("value"); s.add_argument("file"); s.add_argument("--sheet"); s.add_argument("--where", action="append", required=True)
    s.add_argument("--column", required=True); s.set_defaults(fn=cmd_value)
    a = p.parse_args()
    a.fn(a)


if __name__ == "__main__":
    main()
