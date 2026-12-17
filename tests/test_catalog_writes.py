import json
from unittest import TestCase
from unittest.mock import patch

import httpx

from app.catalog_writes import (
    compare, execute_write, prepare_write, search_writes, verifying_read, write_actions,
)


def op(action_id, method, path, description, parameters=(), body=None):
    action = {"id": action_id, "description": description, "visibility": "public", "transport": "rest",
              "method": method, "path": path, "parameters": list(parameters), "tags": ["Folders"],
              "responses": {"200": {"description": "ok"}}}
    if body is not None:
        action["request_body"] = {"required": True, "content": {"application/json": {"schema": body}}}
    return action


FOLDER_ID = [{"name": "folderId", "in": "path", "required": True, "schema": {"type": "integer"}}]
CATALOG = {"components": {"schemas": {"FolderName": {"type": "string", "maxLength": 20}}}, "actions": [
    op("createFolder", "POST", "/contacts/folders", "Create a folder",
       body={"type": "object", "required": ["name"], "properties": {"name": {"$ref": "#/components/schemas/FolderName"}}}),
    op("getFolder", "GET", "/contacts/folders/{folderId}", "Returns a folder's details", FOLDER_ID),
    op("updateFolder", "PUT", "/contacts/folders/{folderId}", "Update a folder", FOLDER_ID,
       body={"type": "object", "properties": {"name": {"type": "string"}}}),
    op("deleteFolder", "DELETE", "/contacts/folders/{folderId}", "Delete a folder", FOLDER_ID),
    op("sendTestEmail", "POST", "/emailCampaigns/{campaignId}/sendTest", "Send a test email",
       [{"name": "campaignId", "in": "path", "required": True, "schema": {"type": "integer"}}], body={"type": "object"}),
    op("createDoiContact", "POST", "/contacts/doubleOptinConfirmation", "Create a DOI contact", body={"type": "object"}),
    op("removeContacts", "POST", "/contacts/lists/{listId}/contacts/remove", "Remove contacts from a list",
       [{"name": "listId", "in": "path", "required": True, "schema": {"type": "integer"}}], body={"type": "object"}),
    op("create_contact", "POST", "/contacts", "Create a contact", body={"type": "object"}),
    op("uploadImage", "POST", "/emailCampaigns/images", "Upload an image", body={"type": "object"}),
]}


class AllowedWritesTest(TestCase):
    def test_deletes_sends_removals_and_registered_workflows_are_never_offered(self):
        self.assertEqual(sorted(write_actions(CATALOG)), ["createFolder", "updateFolder", "uploadImage"])

    def test_search_returns_body_fields_from_resolved_components(self):
        found = search_writes(CATALOG, "create folder")["candidates"]
        self.assertEqual(found[0]["action_id"], "createFolder")
        self.assertEqual(found[0]["body"]["fields"], [{"name": "name", "type": "string", "required": True}])
        self.assertNotIn("deleteFolder", [c["action_id"] for c in search_writes(CATALOG, "delete folder")["candidates"]])


class PrepareTest(TestCase):
    def test_a_valid_proposal_is_kept_without_sending_anything(self):
        pending, refusal = prepare_write(CATALOG, "createFolder", {}, '{"name": "Monarch"}')
        self.assertIsNone(refusal)
        self.assertEqual((pending["route"], pending["body"]), ("POST /contacts/folders", {"name": "Monarch"}))
        self.assertTrue(pending["confirmation_id"])

    def test_invalid_proposals_are_refused_with_the_reason(self):
        cases = [
            ("deleteFolder", {"folderId": 1}, "", "not_an_allowed_write"),
            ("createFolder", {}, "", "invalid_body"),
            ("createFolder", {}, "not json", "invalid_body"),
            ("createFolder", {}, '{"name": 5}', "invalid_body"),
            ("createFolder", {}, json.dumps({"name": "x" * 21}), "invalid_body"),
            ("updateFolder", {}, '{"name": "x"}', "invalid_parameters"),
            ("updateFolder", {"folderId": "seven"}, '{"name": "x"}', "invalid_parameters"),
        ]
        for action_id, parameters, body, reason in cases:
            with self.subTest(action_id=action_id, body=body):
                pending, refusal = prepare_write(CATALOG, action_id, parameters, body)
                self.assertIsNone(pending)
                self.assertEqual(refusal["error"]["reason"], reason)


class VerifyTest(TestCase):
    def test_the_verifying_read_follows_the_method(self):
        writes = write_actions(CATALOG)
        read, values = verifying_read(writes["createFolder"], CATALOG, {}, {"id": 42})
        self.assertEqual((read["id"], values), ("getFolder", {"folderId": 42}))
        read, values = verifying_read(writes["updateFolder"], CATALOG, {"folderId": 7}, {})
        self.assertEqual((read["id"], values), ("getFolder", {"folderId": 7}))
        self.assertIsNone(verifying_read(writes["createFolder"], CATALOG, {}, {}))
        self.assertIsNone(verifying_read(writes["uploadImage"], CATALOG, {}, {"id": 3}))

    def test_compare_reports_matching_and_different_fields(self):
        self.assertEqual(compare({"name": "A", "tags": ["x"], "size": 2}, {"name": "A", "size": 3}), (["name"], ["size"]))
        self.assertEqual(compare({"name": "Acme", "attributes": {"industry": "Retail"}},
                                 {"id": "c1", "attributes": {"name": "Acme", "industry": "Retail"}}),
                         (["name", "attributes.industry"], []))
        self.assertEqual(compare({"sender": {"id": 1}}, {"sender": {"id": 2}}), ([], ["sender.id"]))


class ExecuteTest(TestCase):
    def setUp(self):
        delays = patch("app.catalog_writes.VERIFY_DELAYS", (0, 0, 0))
        delays.start()
        self.addCleanup(delays.stop)

    def run_write(self, action_id, parameters, body, handler):
        pending, refusal = prepare_write(CATALOG, action_id, parameters, json.dumps(body) if body is not None else "")
        self.assertIsNone(refusal)
        self.requests = []

        def record(request):
            self.requests.append((request.method, request.url.path))
            self.assertEqual(request.headers["api-key"], "synthetic-key")
            return handler(request)

        with httpx.Client(transport=httpx.MockTransport(record)) as http:
            return execute_write(http, "synthetic-key", CATALOG, pending)

    def test_a_created_record_read_back_by_its_id_is_verified(self):
        def handler(request):
            if request.method == "POST":
                return httpx.Response(201, json={"id": 42})
            return httpx.Response(200, json={"id": 42, "name": "Monarch"})

        result = self.run_write("createFolder", {}, {"name": "Monarch"}, handler)
        self.assertEqual(result["status"], "verified")
        self.assertEqual(self.requests, [("POST", "/v3/contacts/folders"), ("GET", "/v3/contacts/folders/42")])
        self.assertEqual(result["verification"]["fields_matched"], ["name"])

    def test_an_update_whose_read_differs_is_unverified(self):
        def handler(request):
            if request.method == "PUT":
                return httpx.Response(204)
            return httpx.Response(200, json={"id": 7, "name": "Old name"})

        with self.subTest("no retry of the write"):
            result = self.run_write("updateFolder", {"folderId": 7}, {"name": "New name"}, handler)
        self.assertEqual(result["status"], "unverified")
        self.assertEqual(result["error"]["reason"], "write_not_confirmed_by_read")
        self.assertEqual([m for m, _ in self.requests].count("PUT"), 1)

    def test_server_errors_and_timeouts_are_unverified_and_never_resent(self):
        result = self.run_write("createFolder", {}, {"name": "A"}, lambda request: httpx.Response(502))
        self.assertEqual((result["status"], self.requests), ("unverified", [("POST", "/v3/contacts/folders")]))

        def timeout(request):
            raise httpx.ReadTimeout("slow", request=request)

        result = self.run_write("createFolder", {}, {"name": "A"}, timeout)
        self.assertEqual((result["status"], result["error"]["reason"]), ("unverified", "no_response"))
        self.assertEqual(len(self.requests), 1)

    def test_a_rejection_fails_and_a_write_without_a_read_stays_unverified(self):
        result = self.run_write("createFolder", {}, {"name": "A"},
                                lambda request: httpx.Response(400, json={"code": "duplicate_parameter", "message": "exists"}))
        self.assertEqual((result["status"], result["error"]["reason"]), ("failed", "brevo_rejected_request"))
        result = self.run_write("uploadImage", {}, {"imageUrl": "https://example.com/a.png"},
                                lambda request: httpx.Response(201, json={"url": "https://img"}))
        self.assertEqual((result["status"], result["error"]["reason"]), ("unverified", "no_verifying_read"))
