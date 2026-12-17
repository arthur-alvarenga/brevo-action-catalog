import json
from unittest import TestCase

import httpx

from scripts.check_catalog_reads import (
    RUN_ID, field_names, harvest, harvest_value, merge_previous, parent_candidates, redact_prompts,
)


def read(action_id, path, param=None, tags=()):
    parameters = [{"name": param, "in": "path", "required": True, "schema": {"type": "string"}}] if param else []
    return {"id": action_id, "path": path, "method": "GET", "transport": "rest", "visibility": "public",
            "tags": list(tags), "parameters": parameters}


PARENTS = [
    read("getLists", "/contacts/lists"),
    read("getLPList", "/loyalty/config/programs", tags=["Program"]),
    read("getInvitedUsers", "/organization/invited/users"),
    read("getCompanies", "/companies"),
    read("getCompanyAttributes", "/crm/attributes/companies"),
    read("getDomains", "/senders/domains"),
]


class ParentTest(TestCase):
    def test_the_listing_before_the_parameter_is_the_only_parent(self):
        target = read("getList", "/contacts/lists/{listId}", "listId")
        self.assertEqual([p["id"] for p in parent_candidates(target, PARENTS)], ["getLists"])
        companies = read("getCompany", "/companies/{id}", "id")
        self.assertEqual([p["id"] for p in parent_candidates(companies, PARENTS)], ["getCompanies"])

    def test_without_that_listing_one_with_the_same_collection_name_is_used(self):
        offers = read("getOffers", "/loyalty/offer/programs/{pid}/offers", "pid", tags=["Program"])
        self.assertEqual([p["id"] for p in parent_candidates(offers, PARENTS)], ["getLPList"])
        permissions = read("getPermissions", "/organization/user/{email}/permissions", "email")
        self.assertEqual([p["id"] for p in parent_candidates(permissions, PARENTS)], ["getInvitedUsers"])
        self.assertEqual(parent_candidates(read("getMessage", "/conversations/messages/{id}", "id"), PARENTS), [])


class HarvestTest(TestCase):
    def test_field_names_follow_the_parameter(self):
        self.assertEqual(field_names("campaignId"), ["campaignId", "campaign_id", "id"])
        self.assertEqual(field_names("domainName"), ["domainName", "domain_name", "name"])
        self.assertEqual(field_names("identifier"), ["identifier", "id", "email"])
        self.assertEqual(field_names("type"), ["type"])

    def test_values_come_from_nested_records_by_the_most_specific_field(self):
        payload = {"count": 1, "domains": [{"id": 4, "domain_name": "example.org", "verified": True}]}
        self.assertEqual(harvest_value(payload, "domainName"), "example.org")
        self.assertEqual(harvest_value({"lists": [{"id": 8, "name": "Newsletter"}]}, "listId"), 8)
        self.assertEqual(harvest_value([{"type": "trigger"}], "type"), "trigger")
        self.assertIsNone(harvest_value({"items": [{"name": "no id"}]}, "id"))
        self.assertIsNone(harvest_value({"lists": [{"id": True}]}, "listId"))

    def harvest(self, responses, target):
        def handler(request):
            status, body = responses[request.url.path.removeprefix("/v3")]
            self.assertEqual(request.headers["api-key"], "synthetic-key")
            return httpx.Response(status, json=body)

        with httpx.Client(transport=httpx.MockTransport(handler)) as http:
            return harvest(http, "synthetic-key", target, PARENTS)

    def test_harvest_reports_why_no_value_was_found(self):
        target = read("getCompany", "/companies/{id}", "id")
        self.assertEqual(self.harvest({"/companies": (200, {"items": [{"id": "c1"}]})}, target), ("c1", None, "getCompanies"))
        self.assertEqual(self.harvest({"/companies": (200, {"items": [], "pager": {}})}, target),
                         (None, "parent_empty", None))
        self.assertEqual(self.harvest({"/companies": (403, {"code": "permission_denied"})}, target),
                         (None, "parent_rejected", None))
        self.assertEqual(self.harvest({}, read("getMessage", "/conversations/messages/{id}", "id")),
                         (None, "no_parent_listing", None))


class ExportTest(TestCase):
    def test_harvested_values_leave_the_exported_prompts(self):
        export = {"actions": [{"id": "getPermissions", "chat_read_attempt": {
            "prompt": "Get user permissions. Use email owner@example.org.",
        }}]}
        export["actions"].append({"id": "getPipeline", "chat_read_attempt": {"prompt": "Get a pipeline. Use pipelineID aa1bd31."}})
        export["actions"].append({"id": "getAccount", "chat_read_attempt": {"prompt": "Get your account information."}})
        redact_prompts(export, {"email", "pipelineID"})
        self.assertNotIn("owner@example.org", json.dumps(export))
        prompts = [a["chat_read_attempt"]["prompt"] for a in export["actions"]]
        self.assertEqual(prompts, ["Get user permissions. Use email <email>.", "Get a pipeline. Use pipelineID <pipelineID>.",
                                   "Get your account information."])

    def test_marks_from_other_sessions_survive_a_new_run(self):
        previous = {"actions": [
            {"id": "create_contact", "fresh_chat_verified": True, "fresh_chat_source": "earlier_app_session"},
            {"id": "getAccount", "fresh_chat_verified": True, "fresh_chat_source": RUN_ID},
        ], "summary": {"replay_sessions": [
            {"id": "earlier_app_session", "actions": ["create_contact"]}, {"id": RUN_ID, "actions": ["getAccount"]},
        ]}}
        export = {"actions": [
            {"id": "create_contact", "fresh_chat_verified": False},
            {"id": "getAccount", "fresh_chat_verified": True},
            {"id": "getList", "fresh_chat_verified": True},
            {"id": "getSenders", "fresh_chat_verified": False},
        ], "summary": {}}
        merge_previous(export, previous)
        sources = {a["id"]: a.get("fresh_chat_source") for a in export["actions"]}
        self.assertEqual(sources, {"create_contact": "earlier_app_session", "getAccount": RUN_ID,
                                   "getList": RUN_ID, "getSenders": None})
        self.assertEqual(export["summary"]["fresh_chat_verified_count"], 3)
        self.assertEqual([s["id"] for s in export["summary"]["replay_sessions"]], ["earlier_app_session", RUN_ID])
        self.assertEqual(export["summary"]["replay_sessions"][-1]["actions"], ["getAccount", "getList"])
