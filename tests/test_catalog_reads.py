import json
from unittest import TestCase

import httpx

from app.catalog_reads import SUMMARY_BUDGET, parse_read_request, read_tool, run_read_action, search_catalog


def action(action_id, method, path, description, parameters=(), tags=(), visibility="public", transport="rest",
           response_type="object"):
    return {
        "id": action_id, "description": description, "visibility": visibility, "transport": transport,
        "method": method, "path": path, "tags": list(tags), "parameters": list(parameters),
        "responses": {"200": {"content": {"application/json": {"schema": {"type": response_type}}}}},
    }


CATALOG = {"actions": [
    action("getSenders", "GET", "/senders", "Get the list of all your senders", tags=["Senders"], parameters=[
        {"name": "ip", "in": "query", "schema": {"type": "string"}},
    ]),
    action("getWebhooks", "GET", "/webhooks", "Get all webhooks", tags=["Webhooks"], parameters=[
        {"name": "type", "in": "query", "schema": {"type": "string", "enum": ["marketing", "transactional"]}},
        {"name": "limit", "in": "query", "schema": {"type": "integer", "minimum": 0, "maximum": 50}},
    ]),
    action("getList", "GET", "/contacts/lists/{listId}", "Get a list's details", tags=["Lists"], parameters=[
        {"name": "listId", "in": "path", "required": True, "schema": {"type": "integer"}},
    ]),
    action("getBalance", "GET", "/loyalty/balance", "Get balances", parameters=[
        {"name": "contactId", "in": "query", "required": True, "schema": {"type": "integer"}},
    ]),
    action("getIps", "GET", "/senders/ips", "Get all the dedicated IPs", response_type="array", tags=["Senders"]),
    action("deleteSender", "DELETE", "/senders/{senderId}", "Delete a sender", tags=["Senders"]),
    action("create_signup_form", "POST", "/forms-api/forms", "Create a sign-up form",
           visibility="private", transport="browser_session"),
]}


class CatalogReadsTest(TestCase):
    def setUp(self):
        self.requests = []
        self.reply = httpx.Response(200, json={"senders": []})

    def handler(self, request):
        self.requests.append(request)
        if isinstance(self.reply, Exception):
            raise self.reply
        return self.reply

    def run_read(self, action_id, parameters=None):
        with httpx.Client(transport=httpx.MockTransport(self.handler)) as http:
            return run_read_action(http, "synthetic-key", CATALOG, action_id, parameters or {})

    def test_search_ranks_reads_and_excludes_writes_and_private_actions(self):
        found = search_catalog(CATALOG, "list senders")
        ids = [c["action_id"] for c in found["candidates"]]
        self.assertEqual(ids[0], "getSenders")
        self.assertNotIn("deleteSender", ids)
        self.assertNotIn("create_signup_form", search_catalog(CATALOG, "sign-up form")["candidates"])
        self.assertEqual(search_catalog(CATALOG, "zzz")["candidates"], [])
        self.assertLessEqual(len(search_catalog(CATALOG, "get all list senders webhooks ips")["candidates"]), 5)
        self.assertEqual(found["candidates"][0]["parameters"][0]["name"], "ip")

    def test_verified_read_adds_the_key_and_builds_the_route(self):
        self.reply = httpx.Response(200, json={"id": 8, "name": "Newsletter"})
        result = self.run_read("getList", {"listId": "8"})
        self.assertEqual(result["status"], "verified")
        self.assertEqual(result["steps"], [{"action_id": "getList", "http_status": 200}])
        request = self.requests[0]
        self.assertEqual((request.method, request.url.path), ("GET", "/v3/contacts/lists/8"))
        self.assertEqual(request.headers["api-key"], "synthetic-key")
        self.assertNotIn("synthetic-key", json.dumps(result))

    def test_refusals_never_call_brevo(self):
        cases = [
            ("unknownAction", {}, "unknown_action"),
            ("deleteSender", {}, "not_a_read"),
            ("create_signup_form", {}, "not_a_read"),
            ("getList", {}, "invalid_parameters"),
            ("getList", {"listId": "eight"}, "invalid_parameters"),
            ("getWebhooks", {"type": "everything"}, "invalid_parameters"),
            ("getWebhooks", {"endpoint": "https://example.com"}, "invalid_parameters"),
            ("getBalance", {}, "invalid_parameters"),
            ("getWebhooks", {"limit": 500}, "invalid_parameters"),
            ("getWebhooks", {"limit": -1}, "invalid_parameters"),
        ]
        for action_id, parameters, reason in cases:
            with self.subTest(action_id=action_id, parameters=parameters):
                result = self.run_read(action_id, parameters)
                self.assertEqual((result["status"], result["error"]["reason"]), ("failed", reason))
                self.assertEqual(result["steps"], [])
        self.assertEqual(self.requests, [])
        self.assertEqual(self.run_read("getList", "not-an-object")["error"]["reason"], "invalid_parameters")

    def test_query_parameters_are_validated_and_sent(self):
        self.reply = httpx.Response(200, json={"webhooks": []})
        result = self.run_read("getWebhooks", {"type": "marketing", "limit": 2})
        self.assertEqual(result["status"], "verified")
        self.assertEqual(dict(self.requests[0].url.params), {"type": "marketing", "limit": "2"})

    def test_path_values_cannot_change_the_route(self):
        self.reply = httpx.Response(404, json={"code": "document_not_found", "message": "List not found"})
        sender = {**CATALOG["actions"][2], "id": "getByName", "parameters": [
            {"name": "listId", "in": "path", "required": True, "schema": {"type": "string"}},
        ]}
        with httpx.Client(transport=httpx.MockTransport(self.handler)) as http:
            result = run_read_action(http, "k", {"actions": [sender]}, "getByName", {"listId": "../../account"})
        self.assertEqual(self.requests[0].url.raw_path, b"/v3/contacts/lists/..%2F..%2Faccount")
        self.assertEqual(result["error"]["reason"], "not_found")

    def test_statuses(self):
        cases = [
            (httpx.Response(403, json={"code": "permission_denied", "message": "Not allowed"}),
             "failed", "plan_or_permission_required"),
            (httpx.Response(400, json={"code": "not_enabled", "message": "Ecommerce is not activated"}),
             "failed", "plan_or_permission_required"),
            (httpx.Response(401, json={"code": "unauthorized"}), "failed", "api_key_rejected"),
            (httpx.Response(429), "failed", "rate_limited"),
            (httpx.Response(400, json={"code": "invalid_parameter"}), "failed", "brevo_rejected_request"),
            (httpx.Response(204), "failed", "unexpected_status"),
            (httpx.Response(502), "unverified", "brevo_server_error"),
            (httpx.Response(200, text="<html>"), "failed", "non_json_response"),
            (httpx.Response(200, json=[1, 2]), "unverified", "response_schema_mismatch"),
            (httpx.ReadTimeout("slow"), "unverified", "timeout"),
            (httpx.ConnectError("down"), "unverified", "request_error"),
        ]
        for reply, status, reason in cases:
            with self.subTest(reason=reason):
                self.reply = reply
                result = self.run_read("getSenders")
                self.assertEqual((result["status"], result["error"]["reason"]), (status, reason))

    def test_large_responses_are_summarized_under_the_budget(self):
        rows = [{"id": i, "email": f"user{i}@example.com", "notes": "x" * 900, "apiKey": "hidden"} for i in range(500)]
        self.reply = httpx.Response(200, json={"count": 500, "senders": rows, "token": "hidden"})
        result = self.run_read("getSenders")
        self.assertEqual(result["status"], "verified")
        self.assertLessEqual(len(json.dumps(result["data"])), SUMMARY_BUDGET)
        self.assertEqual(result["data"]["count"], 500)
        self.assertEqual(result["data"]["senders"]["total_items"], 500)
        self.assertNotIn("hidden", json.dumps(result))

    def test_array_responses_report_their_total(self):
        self.reply = httpx.Response(200, json=[{"id": i, "ip": f"10.0.0.{i}"} for i in range(12)])
        result = self.run_read("getIps")
        self.assertEqual((result["status"], result["total_items"]), ("verified", 12))
        self.assertEqual(len(result["data"]["first_items"]), 5)

    def test_documented_response_schema_is_checked_at_the_top_level(self):
        documented = {**CATALOG["actions"][0], "id": "getDocumented", "responses": {"200": {"content": {
            "application/json": {"schema": {"$ref": "#/components/schemas/senders"}}}}}}
        catalog = {"actions": [documented], "components": {"schemas": {"senders": {
            "type": "object", "required": ["senders"],
            "properties": {"senders": {"type": "array"}, "count": {"type": "integer"}},
        }}}}
        cases = [
            ({"senders": [], "count": 0}, "verified", None),
            ({"senders": [], "count": None}, "verified", None),
            ({"count": 1}, "unverified", ["missing required field senders"]),
            ({"senders": "none"}, "unverified", ["field senders is not a array"]),
        ]
        for body, status, details in cases:
            with self.subTest(body=body):
                self.reply = httpx.Response(200, json=body)
                with httpx.Client(transport=httpx.MockTransport(self.handler)) as http:
                    result = run_read_action(http, "k", catalog, "getDocumented", {})
                self.assertEqual(result["status"], status)
                if details:
                    self.assertEqual(result["error"]["details"], details)
                    self.assertIn("data", result)

    def test_strict_read_tool_binds_each_action_to_its_parameters(self):
        actions = {a["id"]: a for a in CATALOG["actions"]}
        tool = read_tool([actions["getWebhooks"], actions["getList"]])
        self.assertTrue(tool["strict"])
        webhooks, list_read = tool["parameters"]["properties"]["request"]["anyOf"]
        self.assertEqual(webhooks["properties"]["action_id"]["enum"], ["getWebhooks"])
        parameters = webhooks["properties"]["parameters"]
        self.assertEqual(parameters["required"], ["type", "limit"])
        self.assertEqual(parameters["properties"]["type"]["enum"], ["marketing", "transactional", None])
        self.assertEqual(parameters["properties"]["limit"]["type"], ["integer", "null"])
        self.assertEqual((parameters["properties"]["limit"]["minimum"], parameters["properties"]["limit"]["maximum"]), (0, 50))
        self.assertFalse(parameters["additionalProperties"])
        self.assertEqual(list_read["properties"]["parameters"]["properties"]["listId"]["type"], "integer")

    def test_read_request_parsing(self):
        self.assertEqual(parse_read_request('{"request": {"action_id": "getList", "parameters": {"listId": 8}}}').action_id, "getList")
        self.assertEqual(parse_read_request('{"action_id": "getList", "parameters": {}}').parameters, {})
        for raw in ("not json", '{"request": {"action_id": ""}}', '{"request": {"action_id": "a", "extra": 1}}', "[]"):
            with self.subTest(raw=raw):
                self.assertIsNone(parse_read_request(raw))


class CollectionListingTest(TestCase):
    """The listing of a whole collection the query names is always a candidate."""

    LONG = "Filter the contacts on the basis of attributes. " + "Details. " * 30 + 'e.g. filter=equals(FIRSTNAME,"Antoine")'
    CONTACTS = {"actions": [
        action("getContacts", "GET", "/contacts", "Get all the contacts", tags=["Contacts"], parameters=[
            {"name": "filter", "in": "query", "schema": {"type": "string"}, "description": LONG},
        ]),
        action("getLists", "GET", "/contacts/lists", "List contact lists, to find a list by its name", tags=["Contacts"]),
        action("getListContacts", "GET", "/contacts/lists/{listId}/contacts", "Get contacts in a list by name", tags=["Contacts"],
               parameters=[{"name": "listId", "in": "path", "required": True, "schema": {"type": "integer"}}]),
        action("getFolderLists", "GET", "/contacts/folders/{folderId}/lists", "Get lists in a folder by name", tags=["Contacts"],
               parameters=[{"name": "folderId", "in": "path", "required": True, "schema": {"type": "integer"}}]),
        action("getAttributes", "GET", "/contacts/attributes", "List contact attributes and their names", tags=["Contacts"]),
        action("getContact", "GET", "/contacts/{identifier}", "Get a contact's details by email", tags=["Contacts"],
               parameters=[{"name": "identifier", "in": "path", "required": True, "schema": {"type": "string"}}]),
        action("getSegments", "GET", "/contacts/segments", "List contact segments by name", tags=["Contacts"]),
    ]}

    def test_the_collection_listing_is_offered_even_when_longer_descriptions_rank_higher(self):
        found = [c["action_id"] for c in search_catalog(self.CONTACTS, "list contacts search contact by name")["candidates"]]
        self.assertEqual(len(found), 5)
        self.assertIn("getContacts", found)

    def test_parameter_examples_at_the_end_of_long_descriptions_reach_the_model(self):
        candidate = search_catalog(self.CONTACTS, "contacts")["candidates"][0]
        self.assertIn('equals(FIRSTNAME,"Antoine")', candidate["parameters"][0]["description"])
