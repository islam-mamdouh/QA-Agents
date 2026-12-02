"""API definitions (OpenAPI 3, Swagger 2, Postman) -> endpoint list for the agents. No network."""
import json
import unittest
from pathlib import Path

import yaml

from tests.helpers import base_cfg, temp_dir
from qa_flow import apispec
from qa_flow.orchestrator import Orchestrator
from qa_flow.store import RunStore

OPENAPI = {
    "openapi": "3.0.3", "info": {"title": "Booking API", "version": "1.2"},
    "servers": [{"url": "https://api.example.com/v1"}],
    "security": [{"bearerAuth": []}],
    "components": {
        "securitySchemes": {"bearerAuth": {"type": "http", "scheme": "bearer"}},
        "schemas": {
            "Guest": {"type": "object", "required": ["name"],
                      "properties": {"name": {"type": "string", "minLength": 2, "maxLength": 50}}},
            "Booking": {"type": "object", "required": ["guest", "nights"], "properties": {
                "guest": {"$ref": "#/components/schemas/Guest"},
                "nights": {"type": "integer", "minimum": 1, "maximum": 30},
                "room": {"type": "string", "enum": ["single", "double"]},
                "id": {"type": "integer", "readOnly": True}}}}},
    "paths": {
        "/bookings": {
            "get": {"tags": ["Bookings"], "summary": "List bookings", "security": [],
                    "parameters": [{"name": "page", "in": "query", "schema": {"type": "integer", "minimum": 1}}],
                    "responses": {"200": {"description": "OK"}}},
            "post": {"tags": ["Bookings"], "summary": "Create a booking",
                     "requestBody": {"content": {"application/json": {"schema": {"$ref": "#/components/schemas/Booking"}}}},
                     "responses": {"201": {"description": "Created"}, "400": {"description": "Invalid booking"},
                                   "401": {"description": "Not logged in"}}}},
        "/bookings/{id}": {
            "parameters": [{"name": "id", "in": "path", "required": True, "schema": {"type": "integer"}}],
            "delete": {"tags": ["Bookings"], "summary": "Cancel", "deprecated": True,
                       "responses": {"204": {"description": "Cancelled"}, "404": {"description": "Not found"}}}}}}

SWAGGER2 = {
    "swagger": "2.0", "info": {"title": "Pet store", "version": "1"}, "host": "pets.example.com", "basePath": "/api",
    "schemes": ["https"], "securityDefinitions": {"api_key": {"type": "apiKey", "in": "header", "name": "X-Key"}},
    "definitions": {"Pet": {"required": ["name"], "properties": {"name": {"type": "string"}, "age": {"type": "integer"}}}},
    "paths": {"/pets": {"post": {"summary": "Add pet", "security": [{"api_key": []}],
                                 "parameters": [{"in": "body", "name": "pet", "schema": {"$ref": "#/definitions/Pet"}}],
                                 "responses": {"200": {"description": "OK"}, "405": {"description": "Invalid input"}}}}}}

POSTMAN = {"info": {"name": "Shop", "schema": "https://schema.getpostman.com/json/collection/v2.1.0/collection.json"},
           "auth": {"type": "bearer"},
           "item": [{"name": "Cart", "item": [
               {"name": "Add item", "request": {"method": "POST", "url": {"raw": "{{baseUrl}}/cart/items?dry=1",
                                                                          "query": [{"key": "dry", "value": "1"}]},
                                                "body": {"mode": "raw", "raw": "{\"sku\": \"A-1\", \"qty\": {{qty}}}"}}}]},
               {"name": "Health", "request": {"method": "GET", "url": "https://shop.example.com/health"}}]}


def write(data, name, as_yaml=False) -> str:
    path = temp_dir() / name
    path.write_text(yaml.safe_dump(data) if as_yaml else json.dumps(data))
    return str(path)


class OpenApiTest(unittest.TestCase):
    def setUp(self):
        self.api = apispec.parse(write(OPENAPI, "booking.yaml", as_yaml=True))
        self.by = {f"{e['method']} {e['path']}": e for e in self.api["endpoints"]}

    def test_endpoints_base_url_and_security(self):
        self.assertEqual(set(self.by), {"GET /bookings", "POST /bookings", "DELETE /bookings/{id}"})
        self.assertEqual(self.api["base_url"], "https://api.example.com/v1")
        self.assertEqual(self.by["POST /bookings"]["auth"], "bearerAuth")   # global security
        self.assertEqual(self.by["GET /bookings"]["auth"], "none")          # security: [] = public
        self.assertTrue(self.by["DELETE /bookings/{id}"]["deprecated"])

    def test_request_rules_come_from_the_schema(self):
        body = self.by["POST /bookings"]["body"]
        self.assertIn("nights (required, integer, min 1, max 30)", body)
        self.assertIn("room (optional, string, one of single|double)", body)
        self.assertIn("guest.name (required, string, min length 2, max length 50)", body)
        self.assertIn("id (optional, integer, read only)", body)
        self.assertIn("id in path (required, integer)", self.by["DELETE /bookings/{id}"]["params"])
        self.assertEqual(self.by["POST /bookings"]["responses"], ["201 Created", "400 Invalid booking", "401 Not logged in"])

    def test_markdown(self):
        text = apispec.to_markdown([self.api], 15000)
        self.assertIn("### Bookings", text)
        self.assertIn("- `POST /bookings` Create a booking | auth: bearerAuth", text)
        self.assertIn("  - body: guest (required, object)", text)
        self.assertIn("| DEPRECATED", text)

    def test_long_definitions_drop_details_first(self):
        text = apispec.to_markdown([self.api], 900)
        self.assertNotIn("  - body:", text)
        self.assertIn("`POST /bookings`", text)


class OtherFormatsTest(unittest.TestCase):
    def test_swagger2_body_parameter_and_api_key(self):
        api = apispec.parse(write(SWAGGER2, "pets.json"))
        e = api["endpoints"][0]
        self.assertEqual(api["base_url"], "https://pets.example.com/api")
        self.assertEqual(e["body"], ["name (required, string)", "age (optional, integer)"])
        self.assertEqual(e["auth"], "api_key")
        self.assertIn("api_key: apiKey header X-Key", api["auth"])

    def test_postman_collection(self):
        api = apispec.parse(write(POSTMAN, "shop.postman_collection.json"))
        by = {e["summary"]: e for e in api["endpoints"]}
        self.assertEqual(by["Add item"]["path"], "/cart/items")
        self.assertEqual(by["Add item"]["group"], "Cart")
        self.assertIn('sku (example: "A-1")', by["Add item"]["body"])
        self.assertEqual(by["Add item"]["params"], ["dry in query"])
        self.assertEqual(by["Health"]["path"], "/health")

    def test_not_an_api_definition(self):
        with self.assertRaises(apispec.ApiSpecError):
            apispec.parse(write({"hello": "world"}, "x.json"))
        with self.assertRaises(apispec.ApiSpecError):
            apispec.parse(str(temp_dir() / "missing.json"))


class LearnWithApiSpecTest(unittest.TestCase):
    def test_learn_with_only_an_api_definition_needs_no_agent(self):
        cfg = base_cfg()
        cfg["learn"]["api_specs"] = [write(OPENAPI, "booking.json")]
        store = RunStore.create(temp_dir(), "learn")
        path = Orchestrator(cfg, store).learn()   # no agent is called: no fakes needed
        self.assertEqual(path.name, "api_endpoints.md")
        self.assertIn("`POST /bookings`", Path(path).read_text())
        self.assertEqual(store.state["status"], "done")


if __name__ == "__main__":
    unittest.main()


class ApiCaseValidatorTest(unittest.TestCase):
    CASE = {"requirement": "R1", "summary": "Create booking without login", "module": "Bookings", "system": "API",
            "steps": ["Send the request without a token"], "expected_result": "API: 401", "type": "negative",
            "priority": "high", "api": {"method": "POST", "endpoint": "/bookings", "auth": "none",
                                        "expected_status": 401, "response_checks": ["no booking is created"]}}

    def check(self, **api_changes):
        from qa_flow.orchestrator import check_cases
        case = {**self.CASE, "api": {**self.CASE["api"], **api_changes}}
        check_cases(["R1"])({"test_cases": [case]})

    def test_valid_api_case_and_ui_case(self):
        from qa_flow.orchestrator import check_cases
        self.check()
        ui_case = {k: v for k, v in self.CASE.items() if k != "api"}
        check_cases(["R1"])({"test_cases": [ui_case]})

    def test_api_block_rules(self):
        for change, message in (({"method": "FETCH"}, "api.method"), ({"endpoint": "bookings"}, "api.endpoint"),
                                ({"expected_status": "401"}, "expected_status"), ({"expected_status": 42}, "expected_status"),
                                ({"response_checks": []}, "response_checks")):
            with self.assertRaisesRegex(ValueError, message):
                self.check(**change)
