"""Execute catalog-backed Brevo contact operations."""

from time import sleep
from urllib.parse import parse_qs, quote, urlsplit

import httpx
from pydantic import BaseModel, ConfigDict, EmailStr, Field, StringConstraints
from typing import Annotated

from scripts.build_public_catalog import REST_ACTIONS
from scripts.check_public_workflow import (
    UnexpectedResponse,
    first_name_attribute,
    matching_lists,
    positive_id,
)

BASE_URL = "https://api.brevo.com/v3"
TOOL_NAME = "create_contact_and_add_to_list"
# Brevo can take a few seconds to reflect a new list membership in contact reads.
VERIFY_DELAYS = (1, 2, 3)
ROUTES = {action_id: (method.upper(), path) for action_id, method, path, _ in REST_ACTIONS}
DEFINITE_REJECTION = {400, 401, 403, 404, 409, 422, 429}
TextInput = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=255)]


class ContactArguments(BaseModel):
    model_config = ConfigDict(extra="forbid")
    first_name: TextInput
    email: EmailStr
    list_name: TextInput
    selected_list_id: int | None = Field(default=None, strict=True, gt=0)


def public_routes(catalog):
    return {
        action["id"]: action for action in catalog["actions"]
        if action.get("visibility") in {"public", "both"}
        and action.get("transport") == "rest"
        and (action.get("method"), action.get("path")) == ROUTES.get(action["id"])
    }


class BrevoClient:
    def __init__(self, http, key, catalog):
        self.http = http
        self.key = key
        self.routes = public_routes(catalog)
        self.steps = []

    def call(self, action, expected, *, body=None, query=None, **parameters):
        step = {"action_id": action}
        self.steps.append(step)
        route = self.routes.get(action)
        if route is None:
            raise UnexpectedResponse(action, "catalog_route_unavailable")
        responses = route["responses"]
        if str(expected) not in responses and expected not in responses:
            raise UnexpectedResponse(action, "catalog_route_unavailable")
        path = route["path"].format(**{k: quote(str(v), safe="") for k, v in parameters.items()})
        try:
            response = self.http.request(
                route["method"], BASE_URL + path, params=query, json=body,
                headers={"api-key": self.key, "Accept": "application/json"},
            )
        except httpx.RequestError:
            raise UnexpectedResponse(action, "request_error") from None
        step["http_status"] = response.status_code
        if response.status_code != expected:
            reason = "brevo_rejected_request"
            if action == "create_contact" and response.status_code in {400, 409}:
                try:
                    error = response.json()
                except ValueError:
                    error = {}
                if isinstance(error, dict) and error.get("code") in {"duplicate_parameter", "duplicate_request"}:
                    reason = "contact_already_exists"
            raise UnexpectedResponse(action, reason, response.status_code)
        try:
            payload = response.json()
        except ValueError:
            raise UnexpectedResponse(action, "invalid_response_shape") from None
        if not isinstance(payload, dict):
            raise UnexpectedResponse(action, "invalid_response_shape")
        return payload

    def lists_named(self, name):
        def read(_operation, _method, path, expected):
            query = {key: values[0] for key, values in parse_qs(urlsplit(path).query).items()}
            return self.call("find_contact_lists", expected, query=query)

        return matching_lists(read, name)

    def read_contact(self, identifier, identifier_type):
        return self.call("get_contact", 200, identifier=identifier, query={"identifierType": identifier_type})


def outcome(result, status, error=None):
    result["status"] = status
    if error:
        result["error"] = {"action_id": error.operation, "reason": error.reason}
    return result


def execute_contact_workflow(client, args, pending=None):
    result = {
        "tool": TOOL_NAME,
        "first_name": args.first_name,
        "email": args.email,
        "list_name": args.list_name,
        "steps": client.steps,
    }
    current_request = args.model_dump(exclude={"selected_list_id"})
    if args.selected_list_id is not None and (
        not pending or pending["arguments"] != current_request
        or args.selected_list_id not in pending["list_ids"]
    ):
        return outcome(result, "failed", UnexpectedResponse("find_contact_lists", "invalid_list_selection"))

    try:
        attributes = client.call("get_contact_attributes", 200).get("attributes")
        field = first_name_attribute(attributes)
        candidates = client.lists_named(args.list_name)
    except UnexpectedResponse as error:
        return outcome(result, "failed", error)

    if not candidates or (len(candidates) > 1 and args.selected_list_id not in candidates):
        return dict(result, status="needs_clarification", list_ids=candidates)
    list_id = args.selected_list_id if args.selected_list_id in candidates else candidates[0]
    if args.selected_list_id is not None and args.selected_list_id != list_id:
        return dict(result, status="needs_clarification", list_ids=candidates)
    result["list_id"] = list_id

    try:
        created = client.call("create_contact", 201, body={
            "email": args.email, "attributes": {field: args.first_name}, "updateEnabled": False,
        })
        contact_id = created.get("id")
        if not positive_id(contact_id):
            raise UnexpectedResponse("create_contact", "invalid_contact_id")
    except UnexpectedResponse as error:
        if error.http_status in DEFINITE_REJECTION:
            return outcome(result, "failed", error)
        try:
            observed = client.read_contact(args.email, "email_id")
            result["contact_observed_after_error"] = observed.get("email") == args.email
        except UnexpectedResponse:
            pass
        return outcome(result, "unverified", error)
    result["contact_id"] = contact_id

    addition_error = None
    try:
        addition = client.call("add_contact_to_list", 201, listId=list_id, body={"ids": [contact_id]})
        details = addition.get("contacts", addition)
        failure = details.get("failure") if isinstance(details, dict) else None
        if isinstance(failure, list) and any(item in failure for item in (contact_id, args.email)):
            addition_error = UnexpectedResponse("add_contact_to_list", "contact_rejected", 422)
    except UnexpectedResponse as error:
        addition_error = error

    # Retry only the read. Never resend a write to make verification pass.
    for delay in (0, *VERIFY_DELAYS) if addition_error is None else (0,):
        if delay:
            sleep(delay)
        try:
            observed = client.read_contact(contact_id, "contact_id")
            attributes = observed.get("attributes")
            list_ids = observed.get("listIds")
            result["verification"] = {
                "contact_confirmed": observed.get("id") == contact_id and observed.get("email") == args.email,
                "first_name_confirmed": isinstance(attributes, dict) and attributes.get(field) == args.first_name,
                "membership_confirmed": isinstance(list_ids, list) and list_id in list_ids,
            }
            if all(result["verification"].values()):
                return outcome(result, "verified")
            verification_error = UnexpectedResponse("get_contact", "requested_state_not_confirmed")
        except UnexpectedResponse as error:
            verification_error = error

    if addition_error and addition_error.http_status in DEFINITE_REJECTION:
        return outcome(result, "failed", addition_error)
    return outcome(result, "unverified", addition_error or verification_error)
