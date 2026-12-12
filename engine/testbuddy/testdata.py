"""Test data: run one plan with many sets of values, and make up fresh values (a new e-mail for each sign-up).

A plan may have a "data" table. The plan then runs once per row, and {{column}} anywhere in the plan (a typed
value, a check, a request path, body or header, the start address) becomes that row's value:

    {"name": "Log in", "data": [{"user": "bod@example.com", "password": "env:BOD_PASSWORD", "greeting": "Hi Bod"},
                                {"user": "alice@example.com", "password": "env:ALICE_PASSWORD", "greeting": "Hi Alice"}],
     "steps": [{"action": "type", "target": "id=nameET", "value": "{{user}}"},
               {"action": "type", "target": "id=passwordET", "value": "{{password}}"},
               {"action": "check", "target": "id=hello", "value": "{{greeting}}"}]}

"data" can also name a file next to the plan: "data": "users.csv" (first line = column names) or "users.json"
(a list of objects). Secrets never go in the table: a column named like a password, token, key or secret must
hold env:NAME, and the value is read from the environment variable NAME when the step runs.

Made-up values: {{fake:email}}, {{fake:name}}, {{fake:first_name}}, {{fake:last_name}}, {{fake:phone}},
{{fake:number}}, {{fake:uuid}}, {{fake:word}}, {{fake:text}}, {{fake:date}}, {{fake:today}}, {{fake:city}},
{{fake:address}}, {{fake:zip}}, {{fake:company}}, {{fake:password}}. The same one twice in a run is the same value
(sign up with {{fake:email}}, then check {{fake:email}} is shown); {{fake:email:2}} is a second, different one.
Every value is new for each run and is written in the results, so a failure can be repeated. "seed": 7 in the
plan (or --seed) makes the values the same every time. Made-up e-mails use example.com and phone numbers the
555-01xx range: neither can reach a real person.
"""
from __future__ import annotations

import csv
import datetime as dt
import io
import json
import random
import re
import string
import uuid
from pathlib import Path
from urllib.parse import quote

PLACEHOLDER = re.compile(r"\{\{\s*([A-Za-z_][A-Za-z0-9_]*(?::[A-Za-z0-9_]+)*)\s*\}\}")
SECRET_COLUMN = re.compile(r"pass(word|wd|code)?($|_)|pwd|token|secret|api_?key|(^|_)key$|(^|_)pin$|(^|_)otp($|_)", re.I)
MAX_ROWS = 500
FAKES = ("email", "name", "first_name", "last_name", "phone", "number", "uuid", "word", "text", "date", "today",
         "city", "address", "zip", "company", "password")

_FIRST = ["Alex", "Sam", "Jordan", "Taylor", "Morgan", "Riley", "Casey", "Jamie", "Avery", "Quinn", "Priya", "Arjun",
          "Mei", "Lucas", "Sofia", "Omar", "Lena", "Mateo", "Aisha", "Noah"]
_LAST = ["Smith", "Patel", "Garcia", "Chen", "Kim", "Nguyen", "Brown", "Rossi", "Silva", "Khan", "Novak", "Larsen",
         "Okafor", "Tanaka", "Moreau", "Fischer", "Reyes", "Walker", "Iyer", "Costa"]
_WORDS = ["apple", "river", "candle", "orbit", "maple", "pixel", "harbor", "velvet", "summit", "lantern", "meadow",
          "copper", "breeze", "falcon", "garden", "puzzle"]
_CITIES = ["Springfield", "Riverton", "Lakeside", "Fairview", "Greenville", "Maplewood", "Oakridge", "Brookfield"]
_STREETS = ["Main St", "Oak Ave", "Pine Rd", "Cedar Ln", "Elm St", "Park Blvd", "Hill Rd", "Lake Dr"]
_COMPANIES = ["Acme Test Co", "Globex Demo Ltd", "Initech Sample Inc", "Umbrella Trial LLC", "Hooli Example GmbH"]


class DataError(ValueError):
    """The test data cannot be used. The message says what to fix."""


# ---------------------------------------------------------------------------------------------- the table

def load_rows(data, base_dir: str | Path | None = None) -> list[dict]:
    """The rows of a plan's "data": a list of objects, or a .csv / .json file (relative to the plan's folder)."""
    if data is None or data == []:
        return []
    if isinstance(data, str):
        path = Path(data)
        if base_dir is None:                             # e.g. the web app: never read a file from the server's disk
            raise DataError(f"'data' names the file {data}, but this plan is not a file: paste the rows into the "
                            "plan instead (Test data in the plan editor).")
        if not path.is_absolute():
            path = Path(base_dir) / path
        if not path.is_file():
            raise DataError(f"The test data file {path} was not found.")
        text = path.read_text(encoding="utf-8-sig")
        rows = parse_csv(text) if path.suffix.lower() == ".csv" else _json_rows(text, path.name)
    elif isinstance(data, list):
        rows = data
    else:
        raise DataError("'data' must be a list of rows like [{\"user\": \"a@example.com\"}] or a file name "
                        "(users.csv or users.json).")
    return check_rows(rows)


def parse_csv(text: str) -> list[dict]:
    """CSV text, first line = column names. Whole numbers and true/false become numbers and booleans when they
    fill a whole JSON value (a quantity in a request body); text like 01234 stays text."""
    reader = csv.DictReader(io.StringIO(text.lstrip("﻿")))
    if not reader.fieldnames or not any(f and f.strip() for f in reader.fieldnames):
        raise DataError("The CSV has no column names: its first line must name the columns, like user,password.")
    rows = []
    for raw in reader:
        if not any((v or "").strip() for v in raw.values() if isinstance(v, str)):
            continue                                         # empty line
        if None in raw:
            raise DataError(f"CSV line {reader.line_num} has more values than there are column names.")
        rows.append({k.strip(): _typed(v or "") for k, v in raw.items() if k and k.strip()})
    return rows


def _typed(v: str):
    v = v.strip()
    if re.fullmatch(r"-?(0|[1-9]\d{0,14})", v):
        return int(v)
    if re.fullmatch(r"-?(0|[1-9]\d*)\.\d+", v):
        return float(v)
    if v.lower() in ("true", "false"):
        return v.lower() == "true"
    return v


def _json_rows(text: str, name: str) -> list:
    try:
        rows = json.loads(text)
    except ValueError as e:
        raise DataError(f"{name} is not valid JSON: {e}") from None
    return rows


def check_rows(rows) -> list[dict]:
    if not isinstance(rows, list) or not all(isinstance(r, dict) for r in rows):
        raise DataError("Test data must be a list of rows, each like {\"user\": \"a@example.com\", \"qty\": 2}.")
    if len(rows) > MAX_ROWS:
        raise DataError(f"Test data has {len(rows)} rows; at most {MAX_ROWS} can run.")
    problems = []
    for i, row in enumerate(rows, 1):
        for col, val in row.items():
            if not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", str(col)):
                problems.append(f"row {i}: the column name '{col}' must be letters, digits and _ (used as {{{{{col}}}}}).")
            elif isinstance(val, (dict, list)):
                problems.append(f"row {i}, column {col}: a value must be text, a number or true/false.")
            elif SECRET_COLUMN.search(col) and not (isinstance(val, str) and (
                    re.fullmatch(r"env:[A-Za-z_][A-Za-z0-9_]*", val) or re.fullmatch(r"\{\{\s*fake:[\w:]+\s*\}\}", val))):
                problems.append(f"row {i}, column {col}: looks like a secret. Put env:NAME in the table and keep the "
                                "value in the environment variable NAME (never the real value in a test plan), or "
                                "{{fake:password}} for a made-up one.")
    if problems:
        raise DataError("The test data has problems:\n- " + "\n- ".join(dict.fromkeys(problems)))
    return rows


# ---------------------------------------------------------------------------------------------- made-up values

class Faker:
    """Made-up values for one run. The same key gives the same value again."""

    def __init__(self, seed=None):
        self.rng = random.Random(seed)
        self.values: dict[str, str] = {}

    def get(self, key: str) -> str:
        """key like 'email' or 'email:2'."""
        if key not in self.values:
            kind = key.split(":", 1)[0]
            if kind not in FAKES:
                raise DataError(f"{{{{fake:{key}}}}} is not a made-up value Test Buddy knows. Use one of: "
                                + ", ".join(FAKES) + ".")
            self.values[key] = self._make(kind)
        return self.values[key]

    def _make(self, kind: str) -> str:
        r = self.rng
        tag = "".join(r.choice(string.ascii_lowercase + string.digits) for _ in range(8))
        first, last = r.choice(_FIRST), r.choice(_LAST)
        return {
            "email": f"tb.{tag}@example.com",
            "name": f"{first} {last}",
            "first_name": first,
            "last_name": last,
            "phone": f"555-01{r.randint(0, 99):02d}",
            "number": str(r.randint(1, 9999)),
            "uuid": str(uuid.UUID(int=r.getrandbits(128), version=4)),
            "word": r.choice(_WORDS),
            "text": f"Test Buddy note {tag}: {r.choice(_WORDS)} {r.choice(_WORDS)} {r.choice(_WORDS)}.",
            "date": (dt.date.today() - dt.timedelta(days=r.randint(1, 5 * 365))).isoformat(),
            "today": dt.date.today().isoformat(),
            "city": r.choice(_CITIES),
            "address": f"{r.randint(1, 999)} {r.choice(_STREETS)}",
            "zip": f"{r.randint(10000, 99999)}",
            "company": r.choice(_COMPANIES),
            "password": "Tb-" + "".join(r.choice(string.ascii_letters + string.digits) for _ in range(12)) + "9!",
        }[kind]


# ---------------------------------------------------------------------------------------------- filling a plan

def placeholders(plan: dict) -> set[str]:
    """Every {{name}} used in the plan (also saved API values and env: secrets)."""
    found: set[str] = set()

    def walk(node):
        if isinstance(node, str):
            found.update(m.group(1) for m in PLACEHOLDER.finditer(node))
        elif isinstance(node, dict):
            for v in node.values():
                walk(v)
        elif isinstance(node, list):
            for v in node:
                walk(v)
    walk({k: v for k, v in plan.items() if k != "data"})
    return found


def uses_test_data(plan: dict) -> bool:
    return bool(plan.get("data")) or any(n.startswith("fake:") for n in placeholders(plan))


def _saved_names(plan: dict) -> set[str]:
    return {str(s.get("value", "")).strip() for s in plan.get("steps") or []
            if isinstance(s, dict) and s.get("action") == "save"}


def check(plan: dict, base_dir: str | Path | None = None) -> list[str]:
    """Problems with the plan's test data, in plain words (empty = fine)."""
    try:
        rows = load_rows(plan.get("data"), base_dir)
    except DataError as e:
        return [str(e)]
    columns = set().union(*(r.keys() for r in rows)) if rows else set()
    problems = []
    for row_no, row in enumerate(rows, 1):
        missing = columns - row.keys()
        if missing:
            problems.append(f"Test data row {row_no} has no value for: {', '.join(sorted(missing))}.")
    saved = _saved_names(plan)
    for name in sorted(placeholders(plan)):
        kind = name.split(":", 1)[0]
        if kind == "env" or name in columns or name in saved:
            continue
        if kind == "fake":
            if name.split(":")[1] not in FAKES:
                problems.append(f"{{{{{name}}}}} is not a made-up value Test Buddy knows. Use one of: fake:"
                                + ", fake:".join(FAKES) + ".")
            continue
        if (plan.get("platform") or "android") == "api":
            problems.append(f"{{{{{name}}}}} has no value: add a test data column '{name}', or save it in an earlier "
                            "step.")
        else:
            problems.append(f"{{{{{name}}}}} has no value: add a test data column '{name}'.")
    return problems


def _fill_text(text: str, row: dict, faker: Faker, api: bool, whole_value: bool, typed: bool = False,
               in_path: bool = False) -> object:
    """Replace data and made-up placeholders in one piece of text. A whole-value placeholder keeps the row's type
    (a number stays a number in a JSON body); env:NAME cells stay secret references."""
    m = PLACEHOLDER.fullmatch(text.strip()) if whole_value else None
    if m and m.group(1) in row:
        val = _cell(row[m.group(1)], faker)
        if isinstance(val, str) and val.startswith("env:"):
            return ("{{" + val + "}}") if api else val
        return val if typed else _as_text(val)

    def sub(mt):
        name = mt.group(1)
        if name.startswith("fake:"):
            return quote(faker.get(name[5:]), safe="@") if in_path else faker.get(name[5:])
        if name in row:
            val = _cell(row[name], faker)
            if isinstance(val, str) and val.startswith("env:"):
                if api:
                    return "{{" + val + "}}"
                raise DataError(f"{{{{{name}}}}} holds a secret ({val}): use it as the whole value of a step, "
                                "not inside other text.")
            return quote(_as_text(val), safe="@") if in_path else _as_text(val)
        return mt.group(0)                                   # a saved API value or {{env:NAME}}: filled later
    return PLACEHOLDER.sub(sub, text)


def _cell(val, faker: Faker):
    """A table cell may itself hold made-up values: "{{fake:email}}" (a new address for that row)."""
    if isinstance(val, str) and "{{" in val:
        return PLACEHOLDER.sub(lambda m: faker.get(m.group(1)[5:]) if m.group(1).startswith("fake:") else m.group(0),
                               val)
    return val


def _as_text(val) -> str:
    if isinstance(val, bool):
        return "true" if val else "false"
    return str(val)


def _fill(node, row, faker, api, key=""):
    if isinstance(node, str):
        if key == "body":                                    # a body written as JSON text: fill it as JSON
            try:
                return json.dumps(_fill(json.loads(node), row, faker, api, "body"), ensure_ascii=False)
            except ValueError:
                pass
        return _fill_text(node, row, faker, api, key in ("value", "body", "body_leaf"), typed=key == "body_leaf")
    if isinstance(node, dict):
        out = {k: _fill(v, row, faker, api, "body_leaf" if key in ("body", "body_leaf") else k)
               for k, v in node.items() if not (k == "target" and node.get("action") == "request")}
        if node.get("action") == "request" and isinstance(node.get("target"), str):
            method, _, path = node["target"].partition(" ")      # values in an address are URL-encoded
            out["target"] = (method + " " + _fill_text(path, row, faker, api, False, in_path=True)) if path else method
        return {k: out[k] for k in node if k in out}
    if isinstance(node, list):
        return [_fill(v, row, faker, api, "body_leaf" if key in ("body", "body_leaf") else key) for v in node]
    return node


def _label(row: dict, faker: Faker, rows: list[dict]) -> str:
    """A short name for the row: its value in the first column that differs between rows (not a secret)."""
    varying = [c for c in row if len({json.dumps(r.get(c), sort_keys=True) for r in rows}) > 1]
    # varying text first, then varying numbers, then the rest
    order = sorted(row, key=lambda c: (c not in varying, not (isinstance(row[c], str) and not row[c].isdigit())))
    for val in (_cell(row[c], faker) for c in order):
        if not (isinstance(val, str) and (val.startswith("env:") or "{{" in val)) and str(val).strip():
            text = str(val).strip()
            return text if len(text) <= 30 else text[:29] + "…"
    return ""


def expand(plan: dict, base_dir: str | Path | None = None, seed=None) -> list[dict]:
    """The plan once per data row (or once, when it has no table), with every placeholder filled. Each copy has
    "test_data": {row, of, values (secrets as env:NAME), made_up} for the results."""
    problems = check(plan, base_dir)
    if problems:
        raise DataError("The test data has problems:\n- " + "\n- ".join(problems))
    rows = load_rows(plan.get("data"), base_dir) or [{}]
    seed = plan.get("seed") if seed is None else seed
    api = (plan.get("platform") or "android") == "api"
    out = []
    for i, row in enumerate(rows, 1):
        faker = Faker(None if seed is None else f"{seed}:{i}")
        body = {k: v for k, v in plan.items() if k not in ("data", "seed", "test_data")}
        filled = _fill(body, row, faker, api)
        filled["name"] = plan.get("name", "")                # the name keeps its {{...}} as written
        if len(rows) > 1:
            label = _label(row, faker, rows)
            filled["name"] = f"{plan.get('name', '')} [row {i}{': ' + label if label else ''}]"
        if plan.get("data") or faker.values:
            filled["test_data"] = {"row": i, "of": len(rows) if row else 0, "values": dict(row),
                                   "made_up": {f"fake:{k}": v for k, v in faker.values.items()}}
        out.append(filled)
    return out


def from_upload(text: str, filename: str = "") -> list[dict]:
    """Rows from an uploaded .csv or .json file (the web page's Load file button)."""
    if filename.lower().endswith(".json") or text.lstrip().startswith("["):
        return check_rows(_json_rows(text, filename or "the file"))
    return check_rows(parse_csv(text))
