import unittest
from unittest.mock import Mock

from scripts.check_public_workflow import check_workflow


RUN_ID = "fixture"
EMAIL = "eduardo-fixture@example.com"
ATTRIBUTES = (200, {"attributes": [{"name": "NOME", "category": "normal", "type": "text"}]})
FOLDERS = (200, {"folders": [{"id": 1}]})
LIST = (201, {"id": 2})
LIST_ROW = {"id": 2, "name": "Newsletter Smoke fixture"}
LISTS = (200, {"count": 1, "lists": [LIST_ROW]})
CONTACT = (201, {"id": 3})


class PublicWorkflowTest(unittest.TestCase):
    def test_documents_both_addition_response_shapes(self):
        for addition in ({"contacts": {"success": [3]}}, {"success": [EMAIL]}):
            with self.subTest(addition=addition):
                observed = {"id": 3, "email": EMAIL, "attributes": {"NOME": "Eduardo"}, "listIds": [2]}
                request = Mock(side_effect=[ATTRIBUTES, FOLDERS, LIST, LISTS, CONTACT, (201, addition), (200, observed)])
                result = check_workflow(request, RUN_ID)
                self.assertEqual(result["status"], "verified")
                self.assertTrue(result["add_result"]["reported_success"])
                request.assert_any_call("POST", "/contacts", {"email": EMAIL, "attributes": {"NOME": "Eduardo"}, "updateEnabled": False})
                request.assert_called_with("GET", "/contacts/3?identifierType=contact_id", None)

    def test_ambiguous_list_stops_before_creating_contact(self):
        ambiguous = (200, {"count": 2, "lists": [LIST_ROW, dict(LIST_ROW, id=9)]})
        request = Mock(side_effect=[ATTRIBUTES, FOLDERS, LIST, ambiguous])
        result = check_workflow(request, RUN_ID)
        self.assertEqual(result["error"]["reason"], "list_resolution_did_not_match_setup")
        self.assertEqual(request.call_count, 4)

    def test_http_201_alone_does_not_verify_membership(self):
        observed = {"id": 3, "email": EMAIL, "attributes": {"NOME": "Eduardo"}, "listIds": []}
        request = Mock(side_effect=[ATTRIBUTES, FOLDERS, LIST, LISTS, CONTACT, (201, {"success": [3]}), (200, observed)])
        result = check_workflow(request, RUN_ID)
        self.assertEqual(result["status"], "unverified")
        self.assertEqual(result["error"]["reason"], "membership_missing")

    def test_unknown_name_attribute_prevents_writes(self):
        request = Mock(return_value=(200, {"attributes": []}))
        result = check_workflow(request, RUN_ID)
        self.assertEqual(result["error"]["reason"], "first_name_field_not_recognized")
        request.assert_called_once_with("GET", "/contacts/attributes", None)

    def test_brief_example_reuses_a_unique_newsletter_list(self):
        email = "eduardo@example.com"
        lists = (200, {"count": 1, "lists": [{"id": 2, "name": "Newsletter"}]})
        observed = {"id": 3, "email": email, "attributes": {"NOME": "Eduardo"}, "listIds": [2]}
        request = Mock(side_effect=[ATTRIBUTES, lists, CONTACT, (201, {"contacts": {"success": [3]}}), (200, observed)])
        result = check_workflow(request, RUN_ID, brief_example=True)
        self.assertEqual(result["status"], "verified")
        self.assertEqual(result["list_name"], "Newsletter")
        self.assertEqual(result["email"], email)
        self.assertNotIn("created_test_list", result)
