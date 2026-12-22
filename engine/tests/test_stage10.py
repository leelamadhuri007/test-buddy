"""Stage 10: test data (tables, data files, made-up values) and importing OpenAPI / Swagger and Postman files.
The runs go against the Buddy Shop demo website and API on this computer (no device, no internet). From engine:

    ..\\.venv\\Scripts\\python -m unittest tests.test_stage10 -v
"""
import contextlib
import io
import json
import os
import shutil
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from testbuddy.apiimport import ImportError_, detect, import_text, openapi_to_plans, postman_to_plans
from testbuddy.cli import main
from testbuddy.export import export_plan
from testbuddy.plan import PlanError, load_plans, plans_from_dict
from testbuddy.testdata import DataError, Faker, check, expand, from_upload, load_rows, parse_csv

EXAMPLES = Path(__file__).resolve().parents[1] / "examples"
DEMO_PASSWORD = {"TB_WEB_PASSWORD": "buddy123", "TB_PLAN_VARIABLES": "TB_WEB_PASSWORD"}
API = {"name": "API", "platform": "api", "app": {"url": "http://127.0.0.1:1/api/"}}


def run_cli(args, env=None):
    with mock.patch.dict(os.environ, env or {}), contextlib.redirect_stdout(io.StringIO()) as out:
        code = main(args)
    return code, out.getvalue()


class TestDataTableTests(unittest.TestCase):
    def test_csv_values_get_types_but_codes_stay_text(self):
        rows = parse_csv("id,price,zip,ok,name\n1,49.99,01234,true,Desk Lamp\n\n2,9,90210,FALSE,\n")
        self.assertEqual(rows, [{"id": 1, "price": 49.99, "zip": "01234", "ok": True, "name": "Desk Lamp"},
                                {"id": 2, "price": 9, "zip": 90210, "ok": False, "name": ""}])

    def test_bad_tables_are_explained(self):
        with self.assertRaisesRegex(DataError, "more values than there are column names"):
            parse_csv("a,b\n1,2,3\n")
        with self.assertRaisesRegex(DataError, "column name 'my col'"):
            load_rows([{"my col": 1}])
        with self.assertRaisesRegex(DataError, "list of rows"):
            load_rows({"a": 1})
        with self.assertRaisesRegex(DataError, "not a file"):
            load_rows("users.csv")                                   # web app: no folder to read from
        with self.assertRaisesRegex(DataError, "was not found"):
            load_rows("missing.csv", EXAMPLES)

    def test_secrets_never_go_in_the_table(self):
        with self.assertRaisesRegex(DataError, "column password: looks like a secret"):
            load_rows([{"user": "a@example.com", "password": "hunter2"}])
        for col in ("api_key", "token", "user_password", "pin"):
            with self.assertRaises(DataError):
                load_rows([{col: "x"}])
        ok = load_rows([{"password": "env:PW"}, {"password": "{{fake:password}}"}, {"keyboard": "x", "passenger": "y"}])
        self.assertEqual(len(ok), 3)

    def test_data_file_next_to_the_plan(self):
        rows = load_rows("data-api-prices.csv", EXAMPLES)
        self.assertEqual(rows[2], {"product_id": 3, "name": "Desk Lamp", "quantity": 2, "total": 49})
        self.assertEqual(from_upload('[{"a": 1}]', "x.json"), [{"a": 1}])
        self.assertEqual(from_upload("a\n1\n", "x.csv"), [{"a": 1}])


class FillingTests(unittest.TestCase):
    def test_one_plan_per_row_with_values_filled(self):
        plan = {**API, "data": [{"id": 3, "qty": 2, "note": "red shoes"}, {"id": 4, "qty": 1, "note": "x"}],
                "steps": [{"action": "request", "target": "GET /search?q={{note}}&id={{id}}"},
                          {"action": "request", "target": "POST /cart", "body": {"product_id": "{{id}}", "qty": "{{qty}}",
                                                                              "text": "{{qty}} pieces"}},
                          {"action": "check", "target": "json=count", "value": "{{qty}}", "description": "Count is {{qty}}"}]}
        runs = plans_from_dict(plan)
        self.assertEqual([p.name for p in runs], ["API [row 1: red shoes]", "API [row 2: x]"])
        first = runs[0].steps
        self.assertEqual(first[0].target, "GET /search?q=red%20shoes&id=3")        # URL-encoded in the address
        self.assertEqual(json.loads(first[1].value), {"product_id": 3, "qty": 2, "text": "2 pieces"})   # numbers stay numbers
        self.assertEqual((first[2].value, first[2].description), ("2", "Count is 2"))
        self.assertEqual(runs[1].extra["test_data"], {"row": 2, "of": 2, "values": plan["data"][1], "made_up": {}})

    def test_secret_cells_stay_references(self):
        app = {"name": "Login", "app": {"package": "x"}, "data": [{"user": "a@example.com", "password": "env:A_PW"}],
               "steps": [{"action": "type", "target": "id=pw", "value": "{{password}}"},
                         {"action": "type", "target": "id=user", "value": "{{user}}"}]}
        steps = plans_from_dict(app)[0].steps
        self.assertTrue(steps[0].secret)
        self.assertEqual(steps[0].value, "env:A_PW")
        self.assertEqual(steps[0].shown_value(), "(hidden, from A_PW)")
        api = {**API, "data": [{"password": "env:A_PW"}],
               "steps": [{"action": "request", "target": "POST /login", "body": {"password": "{{password}}"}}]}
        self.assertEqual(json.loads(plans_from_dict(api)[0].steps[0].value), {"password": "{{env:A_PW}}"})
        inside = {**app, "steps": [{"action": "type", "target": "id=pw", "value": "x{{password}}"}]}
        with self.assertRaisesRegex(PlanError, "holds a secret"):
            plans_from_dict(inside)

    def test_made_up_values(self):
        plan = {"name": "Sign up", "platform": "web", "app": {"url": "http://x/"},
                "steps": [{"action": "type", "target": "id=email", "value": "{{fake:email}}"},
                          {"action": "type", "target": "id=email2", "value": "{{fake:email:2}}"},
                          {"action": "check", "target": "id=hello", "value": "Welcome {{fake:email}}"},
                          {"action": "type", "target": "id=phone", "value": "{{fake:phone}}"}]}
        steps = plans_from_dict(plan)[0].steps
        self.assertRegex(steps[0].value, r"^tb\.[a-z0-9]{8}@example\.com$")
        self.assertNotEqual(steps[0].value, steps[1].value)                # :2 is a different one
        self.assertEqual(steps[2].value, "Welcome " + steps[0].value)       # the same one again
        self.assertRegex(steps[3].value, r"^555-01\d\d$")                    # fictional phone numbers
        a, b = plans_from_dict(plan)[0], plans_from_dict(plan)[0]
        self.assertNotEqual(a.steps[0].value, b.steps[0].value)             # new for every run
        seeded = [plans_from_dict({**plan, "seed": 7})[0].steps[0].value for _ in range(2)]
        self.assertEqual(seeded[0], seeded[1])                               # seed: the same every time
        made = plans_from_dict(plan)[0].extra["test_data"]["made_up"]
        self.assertEqual(sorted(made), ["fake:email", "fake:email:2", "fake:phone"])
        for kind in ("name", "uuid", "date", "today", "password", "zip", "company", "number", "text"):
            self.assertTrue(Faker(1).get(kind))

    def test_wrong_placeholders_are_reported_before_running(self):
        plan = {"name": "x", "app": {"package": "p"}, "data": [{"user": "a"}, {"other": "b"}],
                "steps": [{"action": "type", "target": "id=a", "value": "{{usr}}"},
                          {"action": "type", "target": "id=b", "value": "{{fake:bogus}}"}]}
        problems = " ".join(check(plan))
        self.assertIn("{{usr}} has no value: add a test data column 'usr'", problems)
        self.assertIn("{{fake:bogus}} is not a made-up value", problems)
        self.assertIn("row 1 has no value for: other", problems)
        api = {**API, "steps": [{"action": "request", "target": "POST /login"},
                                {"action": "save", "target": "json=token", "value": "token"},
                                {"action": "request", "target": "GET /me", "headers": {"Authorization": "Bearer {{token}}",
                                                                                        "X-Key": "{{env:KEY}}"}}]}
        self.assertEqual(check(api), [])                                     # saved values and secrets are fine

    def test_data_in_a_locator(self):
        plan = {"name": "x", "platform": "web", "app": {"url": "http://x/"}, "data": [{"where": "id=welcome"}],
                "steps": [{"action": "check", "target": "{{where}}"}]}
        self.assertEqual(plans_from_dict(plan)[0].steps[0].target, "id=welcome")
        with self.assertRaisesRegex(PlanError, "is not a locator"):
            plans_from_dict({**plan, "data": [{"where": "welcome"}]})

    def test_export_uses_the_first_row(self):
        plan = json.loads((EXAMPLES / "data-api-prices.json").read_text(encoding="utf-8"))
        name, code = export_plan(plan, "api-python", base_dir=EXAMPLES)
        self.assertTrue(code.startswith("# Test data: this file uses row 1 of 4"))
        self.assertIn("products/1", code)
        self.assertNotIn("{{product_id}}", code)
        compile(code, name, "exec")
        plain = json.loads((EXAMPLES / "api-demo-cart.json").read_text(encoding="utf-8"))
        self.assertFalse(export_plan(plain, "api-python")[1].startswith("# Test data"))


class DataRunTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from testbuddy.demo_site import start
        cls.server, cls.url = start()

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()

    def setUp(self):
        self.out = tempfile.mkdtemp()

    def tearDown(self):
        shutil.rmtree(self.out, ignore_errors=True)

    def test_every_row_is_its_own_test(self):
        junit = Path(self.out) / "junit.xml"
        code, out = run_cli(["run", "--approve-api-changes", str(EXAMPLES / "data-api-prices.json"), "--server", self.url, "--out", self.out,
                             "--junit", str(junit), "--no-open", "--parallel", "4"], DEMO_PASSWORD)
        self.assertEqual(code, 1)                                            # rows 3 and 4 find the demo bugs
        self.assertIn("2 of 4 tests passed.", out)
        for row, mark in (("row 1: Trail Backpack", "PASS"), ("row 2: Bike Light", "PASS"),
                          ("row 3: Desk Lamp", "FAIL"), ("row 4: Broken Mug", "FAIL")):
            self.assertRegex(out, rf"\[\s*{mark}\] API: cart totals for each product \[{row}\]")
        self.assertEqual(junit.read_text(encoding="utf-8").count("<testcase"), 4)
        results = [json.loads((f / "results.json").read_text(encoding="utf-8"))
                   for f in Path(self.out).iterdir() if f.is_dir()]
        lamp = next(r for r in results if "Desk Lamp" in r["name"])
        self.assertEqual(lamp["test_data"]["values"]["quantity"], 2)
        self.assertEqual(lamp["diagnosis"]["label"], "Likely app bug")
        for f in Path(self.out).rglob("*"):
            if f.is_file() and f.suffix in (".json", ".txt", ".html", ".xml"):
                self.assertNotIn("buddy123", f.read_text(encoding="utf-8", errors="replace"), f)

    def test_made_up_values_in_a_website_test(self):
        try:
            import playwright  # noqa: F401
        except ImportError:
            self.skipTest("Playwright is not installed")
        code, out = run_cli(["run", "--approve-api-changes", str(EXAMPLES / "data-web-login.json"), "--server", self.url, "--out",
                             self.out, "--no-open"], DEMO_PASSWORD)
        if "Executable doesn't exist" in out or "playwright install" in out:
            self.skipTest("Playwright's browser is not installed")
        self.assertEqual(code, 0, out)
        self.assertIn("3 of 3 tests passed.", out)
        report = next(Path(self.out).glob("*row-2*/report.html")).read_text(encoding="utf-8")
        self.assertRegex(report, r"Made-up values: fake:email = tb\.[a-z0-9]{8}@example\.com")

    def test_check_command_lists_the_rows(self):
        code, out = run_cli(["check", str(EXAMPLES / "data-web-login.json"), "--seed", "3"])
        self.assertEqual(code, 0)
        self.assertIn("Test data: 3 rows, so 3 tests", out)
        self.assertIn("Made-up values (new for each run)", out)
        self.assertEqual(len(load_plans(EXAMPLES / "data-api-prices.json")), 4)


SWAGGER2 = {
    "swagger": "2.0", "info": {"title": "Pets", "version": "1"}, "host": "pets.example.com", "basePath": "/v2",
    "schemes": ["https"],
    "securityDefinitions": {"key": {"type": "apiKey", "in": "header", "name": "X-Api-Key"}},
    "security": [{"key": []}],
    "paths": {
        "/pets": {"get": {"summary": "Find pets", "parameters": [
            {"name": "status", "in": "query", "required": True, "type": "string", "enum": ["available", "sold"]},
            {"name": "limit", "in": "query", "type": "integer"}],
            "responses": {"200": {"description": "ok", "schema": {"type": "array", "items": {"$ref": "#/definitions/Pet"}}}}},
            "post": {"summary": "Add a pet", "parameters": [{"name": "body", "in": "body", "schema": {"$ref": "#/definitions/Pet"}}],
                     "responses": {"201": {"description": "made", "schema": {"$ref": "#/definitions/Pet"}}}}},
        "/pets/{pet-id}/photo": {"post": {"summary": "Upload", "consumes": ["multipart/form-data"], "parameters": [
            {"name": "pet-id", "in": "path", "required": True, "type": "integer"},
            {"name": "file", "in": "formData", "type": "file"}], "responses": {"200": {"description": "ok"}}}},
        "/login": {"post": {"summary": "Log in", "parameters": [{"name": "body", "in": "body", "schema": {
            "type": "object", "properties": {"username": {"type": "string", "example": "admin"},
                                             "password": {"type": "string", "example": "hunter2"}}}}],
            "responses": {"200": {"description": "ok"}}}},
        "/signup": {"post": {"summary": "Sign up", "parameters": [{"name": "body", "in": "body", "schema": {
            "type": "object", "properties": {"email": {"type": "string", "format": "email"},
                                             "password": {"type": "string", "example": "hunter2"}}}}],
            "responses": {"201": {"description": "ok"}}}}},
    "definitions": {"Pet": {"type": "object", "required": ["name"], "properties": {
        "id": {"type": "integer", "readOnly": True}, "name": {"type": "string", "example": "Rex"},
        "owner": {"$ref": "#/definitions/Pet"}}}},
}


class OpenApiTests(unittest.TestCase):
    def test_demo_description_becomes_plans(self):
        kind, plans, notes = import_text((EXAMPLES / "import" / "buddy-shop.openapi.yaml").read_text(encoding="utf-8"),
                                         "buddy-shop.openapi.yaml")
        self.assertEqual(kind, "openapi")
        self.assertEqual([p["name"] for p in plans], ["Buddy Shop API: products", "Buddy Shop API: cart"])
        products, cart = plans
        self.assertEqual(products["app"], {"url": "http://127.0.0.1:8765/demo-shop/api/"})   # public: no login header
        self.assertEqual(products["data"], [{"productId": 2}])
        self.assertEqual([s.get("target") for s in products["steps"] if s["action"] == "check"],
                         ["json=products", "json=id", "json=name", "json=price"])            # allOf merged
        self.assertEqual(cart["app"]["headers"], {"Authorization": "Bearer {{env:API_TOKEN}}"})
        requests = [s["target"] for s in cart["steps"] if s["action"] == "request"]
        self.assertEqual(requests, ["GET /cart", "POST /cart", "DELETE /cart"])               # deletes last
        self.assertEqual(cart["steps"][5]["body"], {"product_id": 1, "quantity": 1})
        self.assertIn("204", [s.get("value") for s in cart["steps"]])
        self.assertTrue(any("API_TOKEN" in n for n in notes))

    def test_swagger_2(self):
        plans, notes = openapi_to_plans(SWAGGER2)
        plan = plans[0]
        self.assertEqual(plan["app"], {"url": "https://pets.example.com/v2/", "headers": {"X-Api-Key": "{{env:API_KEY}}"}})
        steps = {s["description"]: s for s in plan["steps"] if s["action"] == "request"}
        self.assertEqual(steps["Find pets"]["target"], "GET /pets?status={{status}}")          # only required query
        self.assertEqual(steps["Add a pet"]["body"], {"name": "Rex", "owner": {"name": "Rex", "owner": {
            "name": "Rex", "owner": {"name": "Rex", "owner": {}}}}})                            # readOnly left out, cycle stops
        self.assertEqual(steps["Upload"]["target"], "POST /pets/{{pet_id}}/photo")
        self.assertEqual(plan["data"], [{"status": "available", "pet_id": 1}])
        self.assertTrue(any("form fields are not converted" in n for n in notes))

    def test_passwords_are_never_copied(self):
        plans, notes = openapi_to_plans(SWAGGER2)
        text = json.dumps(plans)
        self.assertNotIn("hunter2", text)
        steps = {s["description"]: s for s in plans[0]["steps"] if s["action"] == "request"}
        self.assertEqual(steps["Log in"]["body"], {"username": "admin", "password": "{{env:API_PASSWORD}}"})
        self.assertEqual(steps["Sign up"]["body"], {"email": "{{fake:email}}", "password": "{{fake:password}}"})
        self.assertTrue(any("API_PASSWORD" in n for n in notes))

    def test_address(self):
        doc = {"openapi": "3.0.0", "info": {"title": "T"}, "servers": [{"url": "/api/v1"}],
               "paths": {"/a": {"get": {"responses": {"200": {"description": "ok"}}}}}}
        plans, notes = openapi_to_plans(doc)
        self.assertEqual(plans[0]["app"]["url"], "http://localhost/api/v1/")
        self.assertTrue(any("no full server address" in n for n in notes))
        self.assertEqual(openapi_to_plans(doc, "https://staging.example.com/v1")[0][0]["app"]["url"],
                         "https://staging.example.com/v1/")
        templated = {**doc, "servers": [{"url": "https://{env}.example.com", "variables": {"env": {"default": "qa"}}}]}
        self.assertEqual(openapi_to_plans(templated)[0][0]["app"]["url"], "https://qa.example.com/")

    def test_not_importable(self):
        with self.assertRaisesRegex(ImportError_, "none of them"):
            detect('{"hello": 1}')
        with self.assertRaisesRegex(ImportError_, "no 'paths'"):
            openapi_to_plans({"openapi": "3.0.0"})
        with self.assertRaisesRegex(ImportError_, "old v1 format"):
            detect('{"name": "x", "requests": [], "order": []}')
        with self.assertRaisesRegex(ImportError_, "not valid JSON"):
            detect("{oops", "x.json")

    def test_imported_plans_run_against_the_demo(self):
        from testbuddy.demo_site import start
        server, url = start()
        out = tempfile.mkdtemp()
        try:
            folder = Path(out) / "plans"
            code, text = run_cli(["import", str(EXAMPLES / "import" / "buddy-shop.openapi.yaml"), "--out", str(folder),
                                  "--url", url + "api"])
            self.assertEqual(code, 0, text)
            self.assertEqual(sorted(p.name for p in folder.iterdir()), ["buddy-shop-cart.json", "buddy-shop-products.json"])
            import urllib.request
            req = urllib.request.Request(url + "api/login", method="POST", headers={"Content-Type": "application/json"},
                                         data=json.dumps({"email": "demo@example.com", "password": "buddy123"}).encode())
            token = json.loads(urllib.request.urlopen(req).read())["token"]
            with mock.patch("builtins.input", return_value="no"):          # a person says no to the delete
                code, text = run_cli(["run", "--approve-api-changes", str(folder), "--out", str(Path(out) / "runs"), "--no-open"],
                                     {"API_TOKEN": token,
                                      "TB_PLAN_VARIABLES": "API_TOKEN"})
            self.assertIn("[   PASS] Buddy Shop API: products", text)
            self.assertIn("[  BLOCK] Buddy Shop API: cart", text)                 # the delete waits for a person
            self.assertIn("Stopped before step 11", text)
            for f in (Path(out) / "runs").rglob("*.*"):
                self.assertNotIn(token, f.read_text(encoding="utf-8", errors="replace"))
        finally:
            server.shutdown()
            shutil.rmtree(out, ignore_errors=True)


class PostmanTests(unittest.TestCase):
    def setUp(self):
        self.coll = json.loads((EXAMPLES / "import" / "buddy-shop.postman_collection.json").read_text(encoding="utf-8"))

    def test_collection_becomes_plans(self):
        plans, notes = postman_to_plans(self.coll)
        shopping, health = plans
        self.assertEqual((shopping["name"], health["name"]), ("Buddy Shop: Shopping", "Buddy Shop: Health"))
        self.assertEqual(shopping["app"]["url"], "http://127.0.0.1:8765/demo-shop/api/")
        self.assertEqual(shopping["data"], [{"email": "demo@example.com", "password": "env:PASSWORD", "qty": 1}])
        actions = [(s["action"], s.get("target", ""), s.get("value", "")) for s in shopping["steps"]]
        self.assertEqual(actions[:4], [("request", "POST /login", ""), ("check_status", "", "200"),
                                       ("save", "json=token", "token"),
                                       ("check", "json=user.email", "demo@example.com")])
        self.assertIn(("check_status", "", "2xx"), actions)                  # no script: 2xx added
        self.assertIn(("check_time", "", "2000"), actions)
        self.assertIn(("check", "json=items.length", "1"), actions)
        cart = next(s for s in shopping["steps"] if s.get("target") == "POST /cart")
        self.assertEqual(cart["headers"], {"Authorization": "Bearer {{token}}"})
        self.assertEqual(cart["body"], {"product_id": 1, "quantity": "{{qty}}"})  # {{qty}} outside quotes
        self.assertEqual(health["steps"][0]["target"], "GET /stock?item={{fake:word}}")
        self.assertTrue(any("1 line(s) of its test script were not converted" in n for n in notes))
        self.assertTrue(any("set PASSWORD before running" in n for n in notes))

    def test_secrets_in_a_collection_are_not_copied(self):
        self.coll["variable"].append({"key": "apiKey", "value": "sk-real-looking-1234"})
        self.coll["item"][1]["item"][0]["request"]["header"] = [{"key": "X-Key", "value": "{{apiKey}}"}]
        self.coll["item"][0]["item"][0]["request"]["body"]["raw"] = '{"email": "demo@example.com", "password": "buddy123"}'
        plans, notes = postman_to_plans(self.coll)
        text = json.dumps(plans)
        self.assertNotIn("sk-real-looking-1234", text)
        self.assertNotIn("buddy123", text)
        self.assertIn('"apiKey": "env:APIKEY"', text)
        self.assertEqual(plans[0]["steps"][0]["body"]["password"], "{{env:API_PASSWORD}}")

    def test_variables_without_values(self):
        self.coll["variable"] = []
        plans, notes = postman_to_plans(self.coll)
        self.assertEqual(plans[0]["app"]["url"], "http://localhost/")
        self.assertTrue(any("comes from a Postman environment" in n for n in notes))
        plans, _ = postman_to_plans(self.coll, "https://staging.example.com/api")
        self.assertEqual(plans[0]["app"]["url"], "https://staging.example.com/api/")

    def test_imported_collection_runs_against_the_demo(self):
        from testbuddy.demo_site import start
        server, url = start()
        out = tempfile.mkdtemp()
        try:
            code, text = run_cli(["import", str(EXAMPLES / "import" / "buddy-shop.postman_collection.json"), "--out", out,
                                  "--url", url + "api"])
            self.assertEqual(code, 0, text)
            self.assertIn("Read a Postman collection.", text)
            code, text = run_cli(["run", "--approve-api-changes", out, "--out", str(Path(out) / "runs"), "--no-open"], {"PASSWORD": "buddy123",
                                                "TB_PLAN_VARIABLES": "PASSWORD"})
            self.assertEqual(code, 0, text)
            self.assertIn("2 of 2 tests passed.", text)
            code, text = run_cli(["import", str(EXAMPLES / "import" / "buddy-shop.postman_collection.json"), "--out", out])
            self.assertEqual(code, 3)                                         # no silent overwrite
            self.assertIn("already exists", text)
            code, text = run_cli(["import", str(EXAMPLES / "import" / "buddy-shop.postman_collection.json"), "--out",
                                  str(Path(out) / "one.json")])
            self.assertIn("give a folder for --out", text)
        finally:
            server.shutdown()
            shutil.rmtree(out, ignore_errors=True)

    def test_maestro_still_imports(self):
        kind, plans, notes = import_text("appId: com.x\n---\n- launchApp\n- tapOn: \"Go\"\n", "flow.yaml")
        self.assertEqual((kind, plans[0]["app"]["package"], plans[0]["name"]), ("maestro", "com.x", "flow"))


if __name__ == "__main__":
    unittest.main()
