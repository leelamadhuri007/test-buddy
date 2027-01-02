"""Turn API descriptions into Test Buddy API plans: OpenAPI 3 / Swagger 2 (JSON or YAML) and Postman collections
(v2.0 / v2.1). Nothing is sent anywhere; the plans are written for a person to look at, fill in and run.

OpenAPI: one plan per tag (the API's sections), one request per operation in the document's order (deletes
last), each followed by a status check (the documented success code) and checks that the documented answer
fields are there. Path and query values come from the examples in the document and go into the plan's test data,
so they can be changed in one place; request bodies come from the examples, or are built from the schema with
made-up values ({{fake:email}} for an email field). Bearer / API key security becomes a header read from an
environment variable (API_TOKEN or API_KEY), never a value.

Postman: one plan per top-level folder, requests in order. {{baseUrl}}-style variables become the plan's address
and test data; secret-looking ones become env:NAME. Simple test scripts are converted (status checks,
pm.expect(...).to.eql(...), pm.environment.set("token", pm.response.json().token) -> save); everything else is
listed in the notes, never dropped silently.
"""
from __future__ import annotations

import json
import re
from urllib.parse import urlsplit

from .hints import python
from .testdata import SECRET_COLUMN, _typed
from .untrusted import TooComplex, load_json, load_yaml

MAX_OPERATIONS = 300
# A small file can ask for a huge plan (an object whose 50 fields each refer to that object again): stop there.
MAX_VALUES = 100_000                # values made up from schemas, in one document
MAX_PLAN_TEXT = 20_000_000          # characters in the plans made from one document
MAX_ADDRESS = 2000
LONG_ADDRESS = f"The server address in this document is too long (at most {MAX_ADDRESS} characters)."
MAX_TITLE = 200                     # it is repeated in every plan
_METHODS = ("get", "post", "put", "patch", "delete")
_FAKE_BY_NAME = [(r"e[-_]?mail", "{{fake:email}}"), (r"^first[-_]?name$", "{{fake:first_name}}"),
                 (r"^last[-_]?name$|^surname$", "{{fake:last_name}}"), (r"^(full[-_]?)?name$|^username$", "{{fake:name}}"),
                 (r"phone|mobile", "{{fake:phone}}"), (r"^city$", "{{fake:city}}"), (r"zip|postal", "{{fake:zip}}"),
                 (r"company|organi[sz]ation", "{{fake:company}}"), (r"address|street", "{{fake:address}}"),
                 (r"pass(word)?$", "{{fake:password}}")]
_POSTMAN_FAKES = {"randomEmail": "email", "randomExampleEmail": "email", "randomFirstName": "first_name",
                  "randomLastName": "last_name", "randomFullName": "name", "randomUserName": "name",
                  "randomPhoneNumber": "phone", "randomInt": "number", "guid": "uuid", "randomUUID": "uuid",
                  "randomWord": "word", "randomCity": "city", "randomCompanyName": "company",
                  "randomPassword": "password", "randomLoremSentence": "text", "randomStreetAddress": "address"}


class ImportError_(ValueError):
    """The file cannot be imported. The message says why."""


def _name(text: str) -> str:
    """A test data column / placeholder name from any parameter name."""
    n = re.sub(r"[^A-Za-z0-9_]", "_", str(text)).strip("_") or "value"
    return n if not n[0].isdigit() else "v_" + n


def _env_name(text: str) -> str:
    return re.sub(r"[^A-Z0-9]+", "_", str(text).upper()).strip("_") or "SECRET"


# ---------------------------------------------------------------------------------------------- reading files

def parse(text: str, filename: str = ""):
    """JSON or YAML text as data."""
    text = text.lstrip("﻿")
    try:
        return load_json(text)
    except TooComplex as e:
        raise ImportError_(str(e)) from None
    except ValueError:
        if filename.lower().endswith(".json"):
            raise ImportError_(f"{filename or 'The file'} is not valid JSON.") from None
    try:
        import yaml
        docs = load_yaml(text)
    except ImportError:
        raise ImportError_("This looks like YAML. Reading YAML needs PyYAML: in the Test Buddy folder run  "
                           f'{python()} -m pip install -e "engine[maestro]"  '
                           "(or save the file as JSON).") from None
    except TooComplex as e:
        raise ImportError_(str(e)) from None
    except (yaml.YAMLError, ValueError) as e:                # ValueError: e.g. a number with thousands of digits
        raise ImportError_(f"{filename or 'The file'} is not valid YAML or JSON: {e}") from None
    if len(docs) > 1:
        raise ImportError_(f"{filename or 'The file'} holds {len(docs)} YAML documents (separated by ---); an API "
                           "description is one.")
    return docs[0] if docs else None


def detect(text: str, filename: str = "") -> str:
    """'openapi', 'postman' or 'maestro' (raises ImportError_ when it is none of them)."""
    return _detect(text, filename)[0]


def _detect(text: str, filename: str) -> tuple[str, dict | None]:
    """(kind, the document), so a large file is read once. Maestro flows are read by maestro.py."""
    if re.search(r"^appId\s*:", text, re.M) and not re.search(r"^[ \t]*(openapi|swagger)[ \t]*:", text, re.M):
        return "maestro", None
    data = parse(text, filename)
    if isinstance(data, dict):
        if "openapi" in data or "swagger" in data:
            return "openapi", data
        schema = str((data.get("info") or {}).get("schema", "")) if isinstance(data.get("info"), dict) else ""
        if "postman" in schema or ("item" in data and "info" in data):
            return "postman", data
        if "requests" in data and "order" in data:
            raise ImportError_("This is a Postman collection in the old v1 format. In Postman, export it again as "
                               "Collection v2.1.")
    raise ImportError_("Test Buddy can import OpenAPI / Swagger (.yaml / .json), Postman collections (.json) and "
                       "Maestro flows (.yaml). This file is none of them.")


def import_text(text: str, filename: str = "", base_url: str = "") -> tuple[str, list[dict], list[str]]:
    """(kind, plans, notes) for any file Test Buddy can import."""
    kind, data = _detect(text, filename)
    if kind == "maestro":
        from .maestro import MaestroError, flow_to_plan
        stem = re.sub(r"\.[^.]+$", "", filename.rsplit("/", 1)[-1].rsplit("\\", 1)[-1]) or "Imported flow"
        try:
            plan, notes = flow_to_plan(text, name=stem)
        except MaestroError as e:
            raise ImportError_(str(e)) from None
        return kind, [plan], notes
    try:
        plans, notes = (openapi_to_plans if kind == "openapi" else postman_to_plans)(data, base_url)
    except ImportError_:
        raise
    except (AttributeError, IndexError, KeyError, TypeError, ValueError):       # a list where an object belongs, ...
        raise ImportError_(f"{filename or 'The file'} is not laid out like "
                           f"{'an OpenAPI description' if kind == 'openapi' else 'a Postman collection'}: a part of "
                           "it has the wrong type.") from None
    budget = _Budget()
    from .plan import PlanError, plan_from_dict
    from .testdata import check
    for p in plans:                                          # what we write must be a valid plan
        budget.add(p)
        try:
            plan_from_dict(p)
        except PlanError as e:
            raise ImportError_(f"Test Buddy made an invalid plan from this file ({p['name']}): {e}") from None
        for problem in check(p):
            notes.append(f"{p['name']}: {problem}")
    return kind, plans, notes


class _Budget:
    """How much text the plans of one document may hold. Counted piece by piece, so it stops early."""
    def __init__(self):
        self.used = 0

    def add(self, value) -> None:
        for piece in json.JSONEncoder(default=str).iterencode(value):
            self.used += len(piece)
            if self.used > MAX_PLAN_TEXT:
                raise ImportError_("This file would make plans that are far too large (it uses the same parts over "
                                   "and over). Import a smaller part of the API.")


# ---------------------------------------------------------------------------------------------- OpenAPI

class _Spec:
    def __init__(self, doc: dict):
        self.doc = doc
        self.budget = _Budget()
        self.values = 0

    def spend(self, values: int) -> None:
        self.values += values
        if self.values > MAX_VALUES:
            raise ImportError_("This API description is too large to import at once (its objects refer to each other "
                               "too often). Import a smaller part of it.")

    def ref(self, node, depth=0):
        """Follow local $refs (#/components/schemas/X, #/definitions/X)."""
        seen = 0
        while isinstance(node, dict) and "$ref" in node and seen < 20:
            ref = str(node["$ref"])
            if not ref.startswith("#/"):
                return {}
            cur = self.doc
            for part in ref[2:].split("/"):
                part = part.replace("~1", "/").replace("~0", "~")
                cur = cur.get(part) if isinstance(cur, dict) else None
            node = cur if isinstance(cur, dict) else {}
            seen += 1
        return node if isinstance(node, dict) else {}

    def example(self, schema, prop: str = "", depth: int = 0, combined: int = 0):
        """A value for a schema: its example, default or first enum, else made up from the type and field name.
        combined: how many allOf / oneOf / anyOf led here without a field between them (they can form a loop)."""
        s = self.ref(schema)
        self.spend(1 + len(s.get("allOf") or ()) + len(s.get("properties") or ()))
        if combined > 20:
            return {}
        for key in ("example", "default"):
            if key in s:
                return s[key]
        if s.get("enum"):
            return s["enum"][0]
        for combo in ("allOf", "oneOf", "anyOf"):
            if s.get(combo):
                if combo == "allOf":
                    merged = {"type": "object", "properties": {}, "required": []}
                    for part in s["allOf"]:
                        part = self.ref(part)
                        merged["properties"].update(part.get("properties") or {})
                        merged["required"] += part.get("required") or []
                    return self.example(merged, prop, depth, combined + 1)
                return self.example(s[combo][0], prop, depth, combined + 1)
        typ = s.get("type")
        if isinstance(typ, list):
            typ = next((t for t in typ if t != "null"), "string")
        if typ == "object" or "properties" in s:
            if depth > 3:
                return {}
            props = s.get("properties") or {}
            return {k: self.example(v, k, depth + 1) for k, v in props.items()
                    if not self.ref(v).get("readOnly")}
        if typ == "array":
            return [self.example(s.get("items") or {}, prop, depth + 1)] if depth <= 3 else []
        if typ == "integer":
            return 1
        if typ == "number":
            return 1
        if typ == "boolean":
            return True
        fmt = str(s.get("format", ""))
        if fmt == "email":
            return "{{fake:email}}"
        if fmt == "uuid":
            return "{{fake:uuid}}"
        if fmt in ("date", "date-time"):
            return "{{fake:today}}"
        if fmt == "password":
            return "{{fake:password}}"
        for pattern, fake in _FAKE_BY_NAME:
            if prop and re.search(pattern, prop, re.I):
                return fake
        return "test"


def _base_url(doc: dict, given: str, notes: list[str]) -> str:
    if given:
        return given if given.endswith("/") else given + "/"
    url = ""
    if doc.get("servers"):
        server = doc["servers"][0] if isinstance(doc["servers"][0], dict) else {}
        url = str(server.get("url", ""))
        for var, spec in (server.get("variables") or {}).items():
            value = str((spec or {}).get("default", ""))
            if max(len(url), len(value)) > MAX_ADDRESS:       # values may name other variables, and grow
                raise ImportError_(LONG_ADDRESS)
            url = url.replace("{" + var + "}", value)
    elif doc.get("host"):
        scheme = (doc.get("schemes") or ["https"])[0]
        url = f"{scheme}://{doc['host']}{doc.get('basePath', '')}"
    if len(url) > MAX_ADDRESS:
        raise ImportError_(LONG_ADDRESS)
    if not re.match(r"^https?://", url):
        notes.append("The document has no full server address" + (f" (only '{url}')" if url else "")
                     + ": the plans use http://localhost/ — change the API address in each plan, or import again "
                       "with the address.")
        url = "http://localhost/" + url.lstrip("/")
    return url if url.endswith("/") else url + "/"


def _security_headers(doc: dict, spec: _Spec, notes: list[str]) -> dict:
    schemes = (doc.get("components") or {}).get("securitySchemes") or doc.get("securityDefinitions") or {}
    used = set()
    for req in doc.get("security") or []:
        used.update((req or {}).keys())
    for path_item in (doc.get("paths") or {}).values():
        for method, op in (path_item or {}).items():
            if method in _METHODS and isinstance(op, dict):
                for req in op.get("security") or []:
                    used.update((req or {}).keys())
    headers = {}
    for name in sorted(used):
        s = spec.ref(schemes.get(name) or {})
        typ, scheme = s.get("type"), str(s.get("scheme", "")).lower()
        if (typ == "http" and scheme == "bearer") or typ in ("oauth2", "openIdConnect"):
            headers["Authorization"] = "Bearer {{env:API_TOKEN}}"
            notes.append("The API needs a login token: set the environment variable API_TOKEN before running"
                         + (" (get one through the API's OAuth login)." if typ != "http" else "."))
        elif typ == "apiKey" and s.get("in") == "header" and s.get("name"):
            headers[str(s["name"])] = "{{env:API_KEY}}"
            notes.append(f"The API needs a key in the {s['name']} header: set the environment variable API_KEY.")
        elif typ == "apiKey":
            notes.append(f"Security '{name}' sends a key in the {s.get('in')} ({s.get('name')}): not added; add it "
                         "to the requests that need it as {{env:API_KEY}}.")
        elif typ == "http" and scheme == "basic":
            notes.append("The API uses Basic login: add the header Authorization: Basic {{env:API_BASIC}} (the "
                         "base64 of user:password, kept in that environment variable).")
    return headers


def openapi_to_plans(doc: dict, base_url: str = "") -> tuple[list[dict], list[str]]:
    if not isinstance(doc, dict) or not isinstance(doc.get("paths"), dict):
        raise ImportError_("This OpenAPI document has no 'paths': nothing to test.")
    notes: list[str] = []
    spec = _Spec(doc)
    title = str((doc.get("info") or {}).get("title") or "API").strip()[:MAX_TITLE]
    url = _base_url(doc, base_url, notes)
    app_headers = _security_headers(doc, spec, notes)
    groups: dict[str, dict] = {}
    count = 0
    skipped_methods = 0
    for path, item in doc["paths"].items():
        item = spec.ref(item)
        shared = item.get("parameters") or []
        for method, op in item.items():
            if method not in _METHODS:
                if method in ("head", "options", "trace"):
                    skipped_methods += 1
                continue
            if not isinstance(op, dict) or op.get("deprecated"):
                continue
            count += 1
            if count > MAX_OPERATIONS:
                continue
            tag = str((op.get("tags") or ["default"])[0])
            g = groups.setdefault(tag, {"steps": [], "deletes": [], "row": {}, "secured": False})
            security = op["security"] if "security" in op else doc.get("security")
            g["secured"] |= any(bool(req) for req in security or [])
            before = len(notes)
            steps = _operation_steps(spec, path, method, op, shared, g["row"], notes)
            spec.budget.add([steps, notes[before:]])
            (g["deletes"] if method == "delete" else g["steps"]).extend(steps)
    if count > MAX_OPERATIONS:
        notes.append(f"The document has {count} operations; the first {MAX_OPERATIONS} were imported.")
    if skipped_methods:
        notes.append(f"{skipped_methods} HEAD / OPTIONS / TRACE operations were left out.")
    plans = []
    for tag, g in groups.items():
        steps = g["steps"] + g["deletes"]
        if not steps:
            continue
        name = title if (tag == "default" and len(groups) == 1) else f"{title}: {tag}"
        plan = {"name": name, "platform": "api",
                "instruction": f"Imported from the OpenAPI description of {title}"
                               + (f" (section {tag})" if tag != "default" else "")
                               + ": every operation answers with its documented status and fields.",
                "app": {"url": url, **({"headers": app_headers} if app_headers and g["secured"] else {})}}
        if g["row"]:
            plan["data"] = [g["row"]]
        plan["steps"] = steps
        plans.append(plan)
        if g["deletes"]:
            notes.append(f"{name}: delete requests are last and need approval when they run.")
    if not plans:
        raise ImportError_("The OpenAPI document has no GET, POST, PUT, PATCH or DELETE operations.")
    return plans, notes


def _operation_steps(spec: _Spec, path: str, method: str, op: dict, shared: list, row: dict,
                     notes: list[str]) -> list[dict]:
    label = str(op.get("summary") or op.get("operationId") or f"{method.upper()} {path}").strip()
    params = {}
    spec.spend(len(shared) + len(op.get("parameters") or ()))
    for p in list(shared) + list(op.get("parameters") or []):
        p = spec.ref(p)
        if p.get("name"):
            params[(p.get("in"), p["name"])] = p
    target = re.sub(r"\{([^{}]+)\}", lambda m: "{{" + _name(m.group(1)) + "}}", path)
    query, headers, body = [], {}, None
    for (where, pname), p in params.items():
        col = _name(pname)
        value = p.get("example")
        if value is None:
            value = spec.example(p.get("schema") or {k: p[k] for k in ("type", "format", "enum", "default") if k in p},
                                 pname)
        if isinstance(value, (dict, list)) or (isinstance(value, str) and "{{fake:" in value):
            value = "1" if (p.get("schema") or p).get("type") in ("integer", "number") else "test"
        if where == "path":
            row.setdefault(col, value)
        elif where == "query" and p.get("required"):
            row.setdefault(col, value)
            query.append(f"{pname}={{{{{col}}}}}")
        elif where == "header" and p.get("required") and pname.lower() not in ("authorization", "content-type"):
            if SECRET_COLUMN.search(col):
                headers[pname] = "{{env:" + _env_name(pname) + "}}"
            else:
                row.setdefault(col, value)
                headers[pname] = "{{" + col + "}}"
        elif where == "body":                                 # Swagger 2
            body = spec.example(p.get("schema") or {})
        elif where == "formData":
            notes.append(f"{method.upper()} {path}: form fields are not converted (Test Buddy sends JSON).")
    for col in list(row):
        if SECRET_COLUMN.search(col) and not str(row[col]).startswith(("env:", "{{fake:")):
            row[col] = "env:" + _env_name(col)
    if query:
        target += ("&" if "?" in target else "?") + "&".join(query)
    rb = spec.ref(op.get("requestBody") or {})
    content = rb.get("content") or {}
    media = next((v for k, v in content.items() if "json" in k), None)
    if media is not None:
        media = media or {}
        if "example" in media:
            body = media["example"]
        elif media.get("examples"):
            first = next(iter(media["examples"].values()))
            body = spec.ref(first).get("value") if isinstance(first, dict) else None
        if body is None:
            body = spec.example(media.get("schema") or {})
    elif content:
        notes.append(f"{method.upper()} {path}: the body type ({', '.join(content)}) is not converted (Test Buddy "
                     "sends JSON).")
    step = {"action": "request", "target": f"{method.upper()} {target}", "description": label}
    if body is not None:
        spec.budget.add(body)                                 # before it is copied
        login = bool(re.search(r"log-?in|sign-?in|session|auth|token", path, re.I))
        body, found = _secret_fields(body, login)
        if found and login:
            notes.append(f"{method.upper()} {path}: the password is read from the environment variable "
                         "API_PASSWORD (set it before running).")
        step["body"] = body
    if headers:
        step["headers"] = headers
    steps = [step]
    responses = op.get("responses") or {}
    codes = sorted(str(c) for c in responses if re.fullmatch(r"2\d\d", str(c)))
    status = codes[0] if codes else "2xx"
    steps.append({"action": "check_status", "value": status, "description": f"{label}: answers {status}"})
    if codes:
        resp = spec.ref(responses.get(codes[0]) or responses.get(int(codes[0])) or {})
        schema = resp.get("schema")                              # Swagger 2
        for k, v in (resp.get("content") or {}).items():
            if "json" in k:
                schema = (v or {}).get("schema")
        schema = spec.ref(schema or {})
        if schema.get("allOf"):
            merged = {"properties": {}, "required": []}
            spec.spend(len(schema["allOf"]))
            for part in schema["allOf"]:
                part = spec.ref(part)
                merged["properties"].update(part.get("properties") or {})
                merged["required"] += part.get("required") or []
            schema = merged
        fields = list(schema.get("required") or []) or list((schema.get("properties") or {}).keys())
        for f in fields[:3]:
            if re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", str(f)):
                steps.append({"action": "check", "target": f"json={f}", "description": f"{label}: the answer has {f}"})
    return steps


def _secret_fields(body, login: bool):
    """Never copy a password from the document: a login reads {{env:API_PASSWORD}}, anything else (a sign-up)
    gets a made-up one. Tokens and keys in bodies come from the environment too."""
    found = []

    def walk(node, key=""):
        if isinstance(node, dict):
            return {k: walk(v, k) for k, v in node.items()}
        if isinstance(node, list):
            return [walk(v, key) for v in node]
        if key and SECRET_COLUMN.search(key) and not (isinstance(node, str) and "{{" in node):
            found.append(key)
            if re.search(r"pass", key, re.I):
                return "{{env:API_PASSWORD}}" if login else "{{fake:password}}"
            return "{{env:" + _env_name(key) + "}}"
        return node
    return walk(body), found


# ---------------------------------------------------------------------------------------------- Postman

_VAR = re.compile(r"\{\{([^{}]+)\}\}")                   # the name may have spaces around it: strip() it


def _pm_items(items, folder=""):
    """(top-level folder, request item) in order, nested folders flattened into their top-level folder."""
    for it in items or []:
        if not isinstance(it, dict):
            continue
        if "item" in it:
            yield from _pm_items(it["item"], folder or str(it.get("name") or "Folder"))
        elif "request" in it:
            yield folder, it


def _pm_raw_url(url) -> str:
    if isinstance(url, str):
        return url
    if isinstance(url, dict):
        if url.get("raw"):
            return str(url["raw"])
        host = url.get("host") or []
        host = ".".join(host) if isinstance(host, list) else str(host)
        path = url.get("path") or []
        path = "/".join(str(p) for p in path) if isinstance(path, list) else str(path)
        query = "&".join(f"{q.get('key')}={q.get('value', '')}" for q in url.get("query") or []
                         if isinstance(q, dict) and not q.get("disabled"))
        proto = f"{url['protocol']}://" if url.get("protocol") else ""
        return f"{proto}{host}/{path}" + (f"?{query}" if query else "")
    return ""


def _pm_auth_headers(auth, notes: list[str], where: str) -> dict:
    if not isinstance(auth, dict) or not auth.get("type") or auth.get("type") == "noauth":
        return {}
    typ = auth["type"]
    fields = auth.get(typ)
    values = {f.get("key"): f.get("value") for f in fields if isinstance(f, dict)} if isinstance(fields, list) \
        else (fields if isinstance(fields, dict) else {})
    if typ == "bearer":
        token = str(values.get("token") or "")
        return {"Authorization": "Bearer " + (token if "{{" in token else "{{env:API_TOKEN}}")}
    if typ == "apikey" and values.get("in", "header") == "header":
        val = str(values.get("value") or "")
        return {str(values.get("key") or "X-API-Key"): val if "{{" in val else "{{env:API_KEY}}"}
    notes.append(f"{where}: '{typ}' login is not converted; add the header it needs (secrets as {{{{env:NAME}}}}).")
    return {}


def _pm_script(event_list, kind: str) -> str:
    for ev in event_list or []:
        if isinstance(ev, dict) and ev.get("listen") == kind:
            exe = (ev.get("script") or {}).get("exec") or []
            return "\n".join(exe) if isinstance(exe, list) else str(exe)
    return ""


_JSON_SRC = r"(?:pm\.response\.json\(\)|jsonData|json|response|responseJson|data|body|res)"
_JS_PATH = r"((?:\.[A-Za-z_$][\w$]*|\[\d+\])+)"


def _pm_path(js: str) -> str:
    return js.lstrip(".")


def _pm_tests(script: str, label: str, notes: list[str]) -> list[dict]:
    """Postman test script -> Test Buddy steps (only the simple, common lines)."""
    steps, unknown = [], 0
    for raw in script.splitlines():
        line = raw.strip().rstrip(";")
        if len(line) > 1000:                                  # the patterns below are slow on very long lines
            unknown += 1
            continue
        if not line or line.startswith("//") or re.fullmatch(r"[})\];,\s]*", line):
            continue
        m = (re.search(r"pm\.response\.to\.have\.status\((\d{3})\)", line)
             or re.search(r"pm\.expect\(pm\.response\.(?:code|status)\)\.to\.(?:eql|equal|be\.equal|be)\((\d{3})\)", line))
        if m:
            steps.append({"action": "check_status", "value": m.group(1), "description": f"{label}: answers {m.group(1)}"})
            continue
        m = re.search(r"pm\.(?:environment|collectionVariables|globals|variables)\.set\(\s*[\"'](\w+)[\"']\s*,\s*"
                      + _JSON_SRC + _JS_PATH + r"\s*\)", line)
        if m:
            steps.append({"action": "save", "target": "json=" + _pm_path(m.group(2)), "value": m.group(1),
                          "description": f"Keep {m.group(1)}"})
            continue
        m = re.search(r"pm\.expect\(\s*" + _JSON_SRC + _JS_PATH + r"\s*\)\.to\.(?:eql|equal|be\.equal)\(\s*(.+?)\s*\)$",
                      line)
        if m:
            val = m.group(2).strip()
            if re.fullmatch(r"([\"']).*\1", val):
                val = val[1:-1]
            if re.fullmatch(r"[\w.\-@ :/]*", val):
                steps.append({"action": "check", "target": "json=" + _pm_path(m.group(1)), "value": val,
                              "description": f"{label}: {_pm_path(m.group(1))} is {val}"})
                continue
        m = re.search(r"pm\.expect\(\s*" + _JSON_SRC + _JS_PATH + r"\s*\)\.to\.(?:exist|be\.ok|not\.be\.undefined)", line)
        if m:
            steps.append({"action": "check", "target": "json=" + _pm_path(m.group(1)),
                          "description": f"{label}: the answer has {_pm_path(m.group(1))}"})
            continue
        m = re.search(r"pm\.expect\(pm\.response\.responseTime\)\.to\.be\.below\((\d+)\)", line)
        if m:
            steps.append({"action": "check_time", "value": m.group(1), "description": f"{label}: fast enough"})
            continue
        if re.match(r"(var|let|const)\s+\w+\s*=\s*pm\.response\.json\(\)$", line) or line.startswith("pm.test("):
            continue
        unknown += 1
    if unknown:
        notes.append(f"{label}: {unknown} line(s) of its test script were not converted (only status checks, "
                     "simple value checks and pm.*.set(...) of answer fields are).")
    return steps


def postman_to_plans(coll: dict, base_url: str = "") -> tuple[list[dict], list[str]]:
    notes: list[str] = []
    title = str((coll.get("info") or {}).get("name") or "Postman collection").strip()[:MAX_TITLE]
    variables = {str(v.get("key")): v.get("value") for v in coll.get("variable") or []
                 if isinstance(v, dict) and v.get("key")}
    coll_auth = _pm_auth_headers(coll.get("auth"), notes, title)
    requests = list(_pm_items(coll.get("item")))
    if not requests:
        raise ImportError_("The Postman collection has no requests.")
    # the address all requests share: a {{baseUrl}}-style variable, or the first full address
    base, base_var = base_url, ""
    first = _pm_raw_url((requests[0][1].get("request") or {}).get("url"))
    m = re.match(r"\{\{\s*(\w+)\s*\}\}", first)
    if base and m:
        base_var = m.group(1)                                # --url given: still strip {{baseUrl}} from the paths
    if not base:
        if m and str(variables.get(m.group(1), "")).startswith("http"):
            base_var, base = m.group(1), str(variables[m.group(1)])
        elif m:
            base_var, base = m.group(1), "http://localhost/"
            notes.append(f"{{{{{m.group(1)}}}}} has no address in the collection (it comes from a Postman "
                         "environment): the plans use http://localhost/ — change the API address in each plan.")
        else:
            parts = urlsplit(first)
            base = f"{parts.scheme}://{parts.netloc}/" if parts.scheme else "http://localhost/"
    if len(base) > MAX_ADDRESS:
        raise ImportError_(f"The address in this collection is too long (at most {MAX_ADDRESS} characters).")
    base = base if base.endswith("/") else base + "/"
    budget = _Budget()
    groups: dict[str, list] = {}
    saved: set[str] = set()
    used_vars: set[str] = set()
    secrets: set[str] = set()
    for folder, it in requests:
        req = it.get("request") or {}
        if isinstance(req, str):
            req = {"method": "GET", "url": req}
        label = str(it.get("name") or "Request").strip()
        method = str(req.get("method") or "GET").upper()
        raw = _pm_raw_url(req.get("url"))
        if base_var:
            raw = re.sub(r"^\{\{\s*" + re.escape(base_var) + r"\s*\}\}/?", "", raw)
        elif raw.startswith(base):
            raw = raw[len(base):]
        path = raw if re.match(r"^https?://", raw) else "/" + raw.lstrip("/")
        headers = dict(coll_auth)
        headers.update(_pm_auth_headers(req.get("auth"), notes, label))
        for h in req.get("header") or []:
            if isinstance(h, dict) and h.get("key") and not h.get("disabled"):
                headers[str(h["key"])] = str(h.get("value", ""))
        step = {"action": "request", "target": f"{method} {path}", "description": label}
        body = req.get("body") or {}
        if body.get("mode") == "raw" and str(body.get("raw", "")).strip():
            text = str(body["raw"])
            # "qty": {{qty}} (a variable outside quotes) becomes "qty": "{{qty}}"; test data keeps it a number
            quoted = re.sub(r'([:\[,]\s*)(\{\{[^{}"]+\}\})(?=\s*[,}\]])', r'\1"\2"', text)
            try:
                login = bool(re.search(r"log-?in|sign-?in|session|auth|token", path, re.I))
                step["body"], found = _secret_fields(load_json(quoted), login)
                if found:
                    notes.append(f"{label}: the {', '.join(dict.fromkeys(found))} in its body is not copied; it is "
                                 "read from an environment variable (or made up for a sign-up).")
            except ValueError:
                step["body"] = text
                notes.append(f"{label}: the body is not JSON; it is sent as written.")
        elif body.get("mode") in ("urlencoded", "formdata", "file", "graphql"):
            notes.append(f"{label}: a {body['mode']} body is not converted (Test Buddy sends JSON).")
        if headers:
            step["headers"] = headers
        steps = [step]
        tests = _pm_tests(_pm_script(it.get("event"), "test"), label, notes)
        if _pm_script(it.get("event"), "prerequest").strip():
            notes.append(f"{label}: its pre-request script is not converted.")
        if not any(s["action"] == "check_status" for s in tests):
            steps.append({"action": "check_status", "value": "2xx", "description": f"{label}: answers 2xx"})
        steps += tests
        saved.update(s["value"] for s in tests if s["action"] == "save")
        budget.add(steps)
        groups.setdefault(folder, []).extend(steps)
        for s in steps:
            for text in [s.get("target", ""), json.dumps(s.get("body", "")), *s.get("headers", {}).values()]:
                used_vars.update(m.group(1).strip() for m in _VAR.finditer(str(text)))
    row, renames = {}, {}
    for var in sorted(used_vars):
        if var.startswith("env:") or var.startswith("fake:") or var in saved:
            continue
        if var.startswith("$"):
            fake = _POSTMAN_FAKES.get(var[1:])
            renames[var] = f"fake:{fake}" if fake else None
            if not fake:
                notes.append(f"{{{{{var}}}}} (a Postman dynamic value) has no Test Buddy match: put a value in "
                             f"the test data column {_name(var)}.")
                renames[var] = _name(var)
                row[_name(var)] = ""
            continue
        col = _name(var)
        if col != var:
            renames[var] = col
        if SECRET_COLUMN.search(col):
            row[col] = "env:" + _env_name(var)
            secrets.add(_env_name(var))
        elif var in variables:
            row[col] = _typed(str(variables[var])) if variables[var] not in (None, "") else ""   # Postman keeps all as text
        else:
            row[col] = ""
            notes.append(f"{{{{{var}}}}} comes from a Postman environment or a script: fill it in the test data "
                         "(column " + col + ").")
    if secrets:
        notes.append("Secrets are read from environment variables, never copied from the collection: set "
                     + ", ".join(sorted(secrets)) + " before running.")
    plans = []
    for folder, steps in groups.items():
        steps = [_rename(s, renames) for s in steps]
        plan = {"name": f"{title}: {folder}" if folder else title, "platform": "api",
                "instruction": f"Imported from the Postman collection {title}" + (f", folder {folder}" if folder else "")
                               + ".",
                "app": {"url": base}}
        cols = {c for s in steps for c in re.findall(r"\{\{\s*(\w+)\s*\}\}", json.dumps(s))} & row.keys()
        if cols:
            plan["data"] = [{c: row[c] for c in sorted(cols)}]
        plan["steps"] = steps
        plans.append(plan)
    return plans, notes


def _rename(step: dict, renames: dict) -> dict:
    if not renames:
        return step

    def sub(text: str) -> str:
        return _VAR.sub(lambda m: "{{" + (renames.get(m.group(1).strip()) or m.group(1).strip()) + "}}", text)

    def walk(node):
        if isinstance(node, str):
            return sub(node)
        if isinstance(node, dict):
            return {k: walk(v) for k, v in node.items()}
        if isinstance(node, list):
            return [walk(v) for v in node]
        return node
    return walk(step)
