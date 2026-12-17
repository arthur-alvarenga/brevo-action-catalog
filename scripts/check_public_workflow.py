"""Run the Brevo contact-and-list smoke test against a real account."""

import argparse
from contextlib import closing
from http.client import HTTPException, HTTPSConnection
import json
import os
from urllib.parse import urlencode
from uuid import uuid4


class UnexpectedResponse(Exception):
    def __init__(self, operation, reason, http_status=None):
        self.operation = operation
        self.reason = reason
        self.http_status = http_status


def public_request(connection, api_key, method, path, body=None):
    headers = {"api-key": api_key, "Accept": "application/json"}
    data = None
    if body is not None:
        headers["Content-Type"] = "application/json"
        data = json.dumps(body).encode()
    connection.request(method, "/v3" + path, body=data, headers=headers)
    response = connection.getresponse()
    data = response.read()
    if not 200 <= response.status < 300 or not data:
        return response.status, {}
    return response.status, json.loads(data)


def positive_id(value):
    return type(value) is int and value > 0


def first_name_attribute(definitions):
    if not isinstance(definitions, list):
        raise UnexpectedResponse("getAttributes", "invalid_attribute_definitions")
    text_fields = {
        item["name"] for item in definitions
        if isinstance(item, dict) and isinstance(item.get("name"), str)
        and item.get("category") == "normal" and item.get("type") == "text"
    }
    field = next((name for name in ("FIRSTNAME", "FIRST_NAME", "PRENOME", "NOME") if name in text_fields), None)
    if field is None:
        raise UnexpectedResponse("getAttributes", "first_name_field_not_recognized")
    return field


def matching_lists(call, name):
    matches = []
    seen = set()
    limit = 50
    for offset in range(0, 5000, limit):
        query = urlencode({"limit": limit, "offset": offset})
        page = call("getLists", "GET", f"/contacts/lists?{query}", 200)
        lists = page.get("lists")
        if not isinstance(lists, list):
            raise UnexpectedResponse("getLists", "invalid_list_collection")
        for item in lists:
            if (
                not isinstance(item, dict) or not positive_id(item.get("id"))
                or not isinstance(item.get("name"), str) or item["id"] in seen
            ):
                raise UnexpectedResponse("getLists", "invalid_or_repeated_list")
            seen.add(item["id"])
            if item["name"] == name:
                matches.append(item["id"])
        count = page.get("count")
        if count is not None and (type(count) is not int or count < len(seen)):
            raise UnexpectedResponse("getLists", "invalid_list_count")
        if count == len(seen) or (count is None and len(lists) < limit):
            return matches
        if len(lists) < limit:
            raise UnexpectedResponse("getLists", "incomplete_list_collection")
    raise UnexpectedResponse("getLists", "pagination_limit_exceeded")


def check_workflow(request, run_id, *, brief_example=False):
    email = "eduardo@example.com" if brief_example else f"eduardo-{run_id}@example.com"
    list_name = "Newsletter" if brief_example else f"Newsletter Smoke {run_id}"
    result = {"workflow": "create_contact_and_add_to_list", "email": email, "list_name": list_name, "steps": []}

    def call(operation, method, path, expected_status, body=None):
        step = {"operation": operation}
        result["steps"].append(step)
        try:
            status, payload = request(method, path, body)
        except (OSError, HTTPException, ValueError):
            raise UnexpectedResponse(operation, "request_or_response_error") from None
        step["http_status"] = status
        if status != expected_status:
            raise UnexpectedResponse(operation, "unexpected_http_status", status)
        if not isinstance(payload, dict):
            raise UnexpectedResponse(operation, "invalid_response_shape")
        return payload

    try:
        definitions = call("getAttributes", "GET", "/contacts/attributes", 200).get("attributes")
        name_field = first_name_attribute(definitions)
        result["first_name_field"] = name_field
        list_ids = matching_lists(call, list_name) if brief_example else []
        if len(list_ids) > 1:
            raise UnexpectedResponse("getLists", "ambiguous_list_name")
        if list_ids:
            list_id = list_ids[0]
        else:
            folders = call("getFolders", "GET", "/contacts/folders?limit=1", 200).get("folders")
            if not isinstance(folders, list) or not folders or not isinstance(folders[0], dict):
                raise UnexpectedResponse("getFolders", "test_account_requires_a_contact_folder")
            folder_id = folders[0].get("id")
            if not positive_id(folder_id):
                raise UnexpectedResponse("getFolders", "invalid_folder_id")
            setup = call("createList", "POST", "/contacts/lists", 201, {"name": list_name, "folderId": folder_id})
            list_id = setup.get("id")
            if not positive_id(list_id):
                raise UnexpectedResponse("createList", "invalid_list_id")
            result["created_test_list"] = True
            if matching_lists(call, list_name) != [list_id]:
                raise UnexpectedResponse("getLists", "list_resolution_did_not_match_setup")
        result["list_id"] = list_id

        contact = call("createContact", "POST", "/contacts", 201, {
            "email": email, "attributes": {name_field: "Eduardo"}, "updateEnabled": False,
        })
        contact_id = contact.get("id")
        if not positive_id(contact_id):
            raise UnexpectedResponse("createContact", "invalid_contact_id")
        result["contact_id"] = contact_id
        addition = call("addContactToList", "POST", f"/contacts/lists/{list_id}/contacts/add", 201, {"ids": [contact_id]})
        details = addition.get("contacts", addition)
        if not isinstance(details, dict):
            raise UnexpectedResponse("addContactToList", "invalid_addition_result")
        success = details.get("success")
        failure = details.get("failure")
        result["add_result"] = {
            "shape": "contacts" if "contacts" in addition else "top_level",
            "reported_success": any(value in success for value in (contact_id, email)) if isinstance(success, list) else None,
            "reported_failure": any(value in failure for value in (contact_id, email)) if isinstance(failure, list) else None,
        }
        observed = call("getContactInfo", "GET", f"/contacts/{contact_id}?identifierType=contact_id", 200)
        list_ids = observed.get("listIds")
        if observed.get("id") != contact_id or observed.get("email") != email or not isinstance(list_ids, list):
            raise UnexpectedResponse("getContactInfo", "invalid_contact_evidence")
        attributes = observed.get("attributes")
        first_name_confirmed = isinstance(attributes, dict) and attributes.get(name_field) == "Eduardo"
        result["verification"] = {"membership_confirmed": list_id in list_ids, "first_name_confirmed": first_name_confirmed}
        if list_id not in list_ids:
            raise UnexpectedResponse("getContactInfo", "membership_missing")
        if not first_name_confirmed:
            raise UnexpectedResponse("getContactInfo", "first_name_not_confirmed")
    except UnexpectedResponse as error:
        status = "failed" if error.http_status in {400, 401, 403, 404, 422} else "unverified"
        return dict(result, status=status, error={"operation": error.operation, "reason": error.reason})
    return dict(result, status="verified")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--brief-example", action="store_true", help="Use Eduardo and Newsletter from the brief in a test account")
    args = parser.parse_args()
    api_key = os.environ.get("BREVO_API_KEY")
    if not api_key:
        parser.error("Set BREVO_API_KEY in the local environment.")
    with closing(HTTPSConnection("api.brevo.com", timeout=15)) as connection:
        def request(method, path, body):
            return public_request(connection, api_key, method, path, body)

        result = check_workflow(request, uuid4().hex[:12], brief_example=args.brief_example)
    print(json.dumps(result, indent=2))
    return 0 if result["status"] == "verified" else 1


if __name__ == "__main__":
    raise SystemExit(main())
