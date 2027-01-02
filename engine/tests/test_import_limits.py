"""Small files that would use up the computer, or crash the importer, get a clear message instead. From engine:

    ..\\.venv\\Scripts\\python -m unittest tests.test_import_limits -v
"""
import json
import time
import unittest

from testbuddy.apiimport import ImportError_, detect, import_text
from testbuddy.maestro import MaestroError, flow_to_plan
from testbuddy.untrusted import MAX_DEPTH, TooComplex, load_json, load_yaml

REF = {"$ref": "#/components/schemas/A"}
OK = {"200": {"description": "ok"}}


def body(schema=None, example=None):
    media = {"schema": schema} if schema is not None else {"example": example}
    return {"requestBody": {"content": {"application/json": media}}, "responses": OK}


def openapi(post, **more):
    return json.dumps({"openapi": "3.0.0", "info": {"title": "T"}, "servers": [{"url": "http://x/"}],
                       "paths": {"/a": {"post": post}}, **more})


def postman(request, **more):
    return json.dumps({"info": {"name": "C", "schema": "postman v2.1"},
                       "item": [{"name": "R", "request": request, **more}]})


def yaml_bomb(levels, width=10):
    lines = ["openapi: 3.0.0", "info: {title: T}", "x0: &a0 [boom]"]
    lines += [f"x{i}: &a{i} [{', '.join([f'*a{i - 1}'] * width)}]" for i in range(1, levels)]
    return "\n".join(lines + [f"paths: {{/a: {{post: {{requestBody: {{content: {{application/json: {{example: "
                              f"*a{levels - 1}}}}}}}}}}}}}"])


class ImportLimitTests(unittest.TestCase):
    def refused(self, text, words, filename="a.json", seconds=10):
        started = time.perf_counter()
        with self.assertRaises(ImportError_) as e:
            import_text(text, filename)
        self.assertIn(words, str(e.exception))
        self.assertLess(time.perf_counter() - started, seconds)

    # ------------------------------------------------------------------ nesting

    def test_deep_json_is_refused(self):
        for levels in (MAX_DEPTH + 5, 100_000):
            with self.subTest(levels):
                self.refused('{"openapi": "3", "x": ' + "[" * levels + "]" * levels + "}", "nested too deeply")

    def test_deep_yaml_is_refused(self):
        self.refused("openapi: 3.0.0\nx: " + "[" * 5000, "nested too deeply", "a.yaml")
        with self.assertRaisesRegex(MaestroError, "nested too deeply"):
            flow_to_plan("appId: x\n---\n- tapOn: " + "[" * 5000)

    def test_nesting_limit_is_exact(self):
        fine = "[" * MAX_DEPTH + "]" * MAX_DEPTH
        load_json(fine)
        load_yaml(fine)
        for load in (load_json, load_yaml):
            with self.subTest(load.__name__), self.assertRaises(TooComplex):
                load("[" * (MAX_DEPTH + 1) + "]" * (MAX_DEPTH + 1))

    def test_deep_postman_folders_are_refused(self):
        item = {"name": "r", "request": "http://x/"}
        for _ in range(MAX_DEPTH):
            item = {"name": "f", "item": [item]}
        self.refused(json.dumps({"info": {"name": "C", "schema": "postman"}, "item": [item]}), "nested too deeply")

    def test_deep_body_inside_a_postman_request_is_refused(self):
        deep = "[" * 5000 + "]" * 5000
        self.refused(postman({"method": "POST", "url": "http://x/a", "body": {"mode": "raw", "raw": deep}}),
                     "the body is not valid JSON", "p.json")

    # ------------------------------------------------------------------ YAML shortcuts

    def test_yaml_bomb_is_refused(self):
        text = yaml_bomb(12)
        self.assertLess(len(text), 1500)
        self.refused(text, "repeats itself too much", "a.yaml")
        with self.assertRaisesRegex(MaestroError, "repeats itself too much"):
            flow_to_plan(text)

    def test_long_repeated_text_is_refused(self):
        self.refused("openapi: 3.0.0\nbig: &b " + "x" * 50_000 + "\nall: [" + ", ".join(["*b"] * 100) + "]",
                     "repeats itself too much", "a.yaml")

    def test_shortcuts_that_build_depth_are_refused(self):
        self.refused(yaml_bomb(MAX_DEPTH + 20, width=1), "nested too deeply", "a.yaml")

    def test_yaml_loop_is_refused(self):
        self.refused("openapi: 3.0.0\nx: &a {b: *a}\npaths: {/a: {get: *a}}", "in a loop", "a.yaml")

    def test_ordinary_shortcuts_still_work(self):
        text = ("openapi: 3.0.0\ninfo: {title: T}\nservers: [{url: 'http://x/'}]\n"
                "x-ok: &ok {'200': {description: ok}}\nx-base: &base {deprecated: false}\n"
                "paths:\n  /a: {get: {<<: *base, responses: *ok}}\n  /b: {get: {<<: *base, responses: *ok}}\n")
        _, plans, _ = import_text(text, "a.yaml")
        self.assertEqual([s["target"] for s in plans[0]["steps"] if s["action"] == "request"], ["GET /a", "GET /b"])
        self.assertEqual([s["value"] for s in plans[0]["steps"] if s["action"] == "check_status"], ["200", "200"])

    def test_yaml_dates_stay_text(self):
        text = openapi(body(example={"day": "DAY"})).replace('"DAY"', "2024-01-02")
        _, plans, _ = import_text(text, "a.yaml")
        self.assertEqual(plans[0]["steps"][0]["body"], {"day": "2024-01-02"})
        json.dumps(plans)                            # plans are saved as JSON

    def test_two_yaml_documents_are_refused(self):
        self.refused("openapi: 3.0.0\n---\nopenapi: 3.0.0\n", "2 YAML documents", "a.yaml")

    # ------------------------------------------------------------------ OpenAPI that grows

    def test_schema_that_refers_to_itself(self):
        for combo in ("allOf", "oneOf", "anyOf"):
            with self.subTest(combo):
                _, plans, _ = import_text(openapi(body(REF), components={"schemas": {"A": {combo: [REF]}}}), "a.json")
                self.assertEqual(plans[0]["steps"][0]["target"], "POST /a")

    def test_recursive_object_still_imports(self):
        node = {"type": "object", "properties": {"name": {"type": "string", "example": "n"}, "child": REF}}
        _, plans, _ = import_text(openapi(body(REF), components={"schemas": {"A": node}}), "a.json")
        self.assertEqual(plans[0]["steps"][0]["body"]["child"]["name"], "n")

    def test_objects_that_multiply_are_refused(self):
        wide = {"type": "object", "properties": {f"p{i}": REF for i in range(60)}}
        self.refused(openapi(body(REF), components={"schemas": {"A": wide}}), "too large to import at once")

    def test_large_example_used_many_times_is_refused(self):
        shared = {"requestBody": {"$ref": "#/big"}, "responses": OK}
        self.refused(json.dumps({"openapi": "3", "paths": {f"/a{i}": {"post": shared} for i in range(300)},
                                 "big": {"content": {"application/json": {"example": {"k": "x" * 500_000}}}}}),
                     "far too large")

    def test_server_variables_cannot_grow(self):
        names = "abcdefghijkl"
        variables = {n: {"default": ("{%s}" % m) * 10} for n, m in zip(names, names[1:] + "z")}
        self.refused(openapi(body(example={}), servers=[{"url": "http://{a}/", "variables": variables}]),
                     "address in this document is too long")
        _, plans, _ = import_text(openapi(body(example={}), servers=[
            {"url": "http://{host}/v1", "variables": {"host": {"default": "api.example.com"}}}]), "a.json")
        self.assertEqual(plans[0]["app"]["url"], "http://api.example.com/v1/")

    # ------------------------------------------------------------------ text that is slow to search

    def test_slow_patterns_are_quick(self):
        started = time.perf_counter()
        import_text(postman({"method": "POST", "url": "http://x/a", "body": {"mode": "raw", "raw": '{"a": {{' + " " * 50_000}}),
                    "p.json")
        script = "pm.expect(data.a).to.eql(" + " " * 50_000 + "x"
        _, _, notes = import_text(postman({"url": "http://x/a"}, event=[{"listen": "test", "script": {"exec": [script]}}]),
                                  "p.json")
        self.assertTrue(any("1 line(s)" in n for n in notes), notes)
        self.assertEqual(detect("appId: x\n" + "\n" * 200_000, "f.yaml"), "maestro")
        import_text(json.dumps({"openapi": "3", "paths": {"/" + "{" * 50_000: {"get": {}}}}), "a.json")
        self.assertLess(time.perf_counter() - started, 20)

    def test_postman_variables_still_work(self):
        text = postman({"method": "POST", "url": "http://x/items/{{ id }}",
                        "body": {"mode": "raw", "raw": '{"qty": {{ qty }}, "name": "{{name}}"}'}})
        _, plans, _ = import_text(text, "p.json")
        self.assertEqual(set(plans[0]["data"][0]), {"id", "name", "qty"})
        self.assertEqual(plans[0]["steps"][0]["body"]["name"], "{{name}}")

    # ------------------------------------------------------------------ wrong shapes

    def test_wrong_shapes_get_a_message(self):
        for text in ('{"openapi": "3", "info": [1], "paths": {"/a": {"get": {}}}}',
                     '{"openapi": "3", "paths": {"/a": {"get": {"tags": 5}}}}',
                     '{"openapi": "3", "paths": {"/a": {"get": {"parameters": 5}}}}',
                     '{"openapi": "3", "servers": 7, "paths": {"/a": {"get": {}}}}',
                     '{"info": {"schema": "postman"}, "item": 5}',
                     '{"info": {"schema": "postman"}, "item": [{"request": [1]}]}'):
            with self.subTest(text), self.assertRaises(ImportError_):
                import_text(text, "a.json")
        for flow in ("- tapOn: {text: a, index: many}", "- waitForAnimationToEnd: {timeout: soon}",
                     "- tapOn: {1: a, b: c}", "- swipe: 3"):
            with self.subTest(flow), self.assertRaises(MaestroError):
                flow_to_plan("appId: x\n---\n" + flow)


if __name__ == "__main__":
    unittest.main()
