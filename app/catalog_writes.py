"""Propose, confirm, send and verify any documented write in the catalog through the REST API key.

The registered workflows hand-code their guarantees: lookups, a no-update guard, a stop on
ambiguity, and a verifying read. This module turns those guarantees into rules that hold for
every documented write, so the agent can use the whole catalog instead of a few workflows:

- The model can only propose. A proposal is validated (the action came from a search in this
  turn, the body matches the OpenAPI request schema, path IDs were seen in the conversation)
  and shown to the user with the exact request. Only the user's confirmation in the app sends it.
- A write is sent once and never resent. A timeout or a 5xx is reported as unverified.
- Success needs a separate read: the created record by the ID Brevo returns (POST) or the same
  resource (PUT, PATCH), whose fields must match what was sent. Without such a read the result
  stays unverified and does not count as a replay.
- DELETE and anything that sends messages, schedules sends, changes access or billing, or imports
  in bulk is never offered.
"""

import json
import re
from secrets import token_urlsafe
from time import sleep
from urllib.parse import quote

import httpx
from jsonschema import Draft4Validator
from jsonschema.exceptions import SchemaError

from app.catalog_reads import (
    rank, read_actions, rejection_reason, resolve, short, strict_parameter, summarize_payload, validate,
)
from app.public import BASE_URL, ROUTES

WRITE_SEARCH_TOOL_NAME = "search_write_actions"
PROPOSE_TOOL_NAME = "propose_write"
WRITE_TOOL_NAME = "run_write_action"
WRITE_METHODS = {"POST", "PUT", "PATCH"}
WRITE_TIMEOUT = 20
VERIFY_DELAYS = (0, 1, 2)
BODY_TEXT_LIMIT = 8000
MAX_BODY_ERRORS = 5
# Never offered: sends and schedules reach real recipients or spend credits; access, billing,
# account structure and bulk imports are hard to undo.
DENIED = re.compile(
    # Sends, schedules and confirmations that email someone.
    r"send|schedule|/status|doubleOptin|/smtp/email|/conversations|/whatsapp|"
    # Deletes and removals hidden in POST or PATCH routes, and redemptions.
    r"delete|remove|unlink|redeem|hardbounce|blocked|unsubscribe|"
    # Access, billing, account structure, sender identity and bulk transfers.
    r"corporate|organization|invite|revoke|payment|/accounts|/billing|/senders|/ips|domains|"
    r"activate|import|export|reset|authenticate|validate|/loyalty",
    re.IGNORECASE,
)

WRITE_SEARCH_TOOL = {
    "type": "function",
    "name": WRITE_SEARCH_TOOL_NAME,
    "description": (
        "Search the discovered Brevo catalog for write actions (create or update) that fulfil the request. "
        "Returns up to five candidates with their parameters and request body fields."
    ),
    "strict": True,
    "parameters": {
        "type": "object",
        "properties": {"query": {"type": "string", "description": "Business keywords in English, e.g. 'create folder'."}},
        "required": ["query"],
        "additionalProperties": False,
    },
}


def write_actions(catalog):
    """Documented writes the chat may propose: no DELETE, no registered workflow route, nothing denied."""
    registered = set(ROUTES)
    return {
        action["id"]: action for action in catalog.get("actions", [])
        if action.get("transport") == "rest" and action.get("method") in WRITE_METHODS
        and action.get("visibility") in {"public", "both"} and action["id"] not in registered
        and not DENIED.search(f"{action.get('operation_id') or action['id']} {action['path']}")
    }


def body_schema(action, components):
    content = ((action.get("request_body") or {}).get("content") or {}).get("application/json") or {}
    return inline(content.get("schema"), components)


def inline(schema, components, depth=0):
    """Replace every $ref with its component, so the schema validates on its own."""
    if depth > 8:
        return {}
    if isinstance(schema, dict):
        if "$ref" in schema:
            return inline(resolve({"$ref": schema["$ref"]}, components), components, depth + 1)
        return {key: inline(value, components, depth + 1) for key, value in schema.items()}
    if isinstance(schema, list):
        return [inline(item, components, depth + 1) for item in schema]
    return schema


def describe_body(schema):
    """Top-level body fields for the model: name, type, required, enum and a short description."""
    if not schema:
        return None
    required = set(schema.get("required") or [])
    fields = []
    for name, field in list((schema.get("properties") or {}).items())[:25]:
        entry = {"name": name, "type": field.get("type") or ("object" if "properties" in field else "any"),
                 "required": name in required}
        if "enum" in field:
            entry["enum"] = field["enum"]
        if field.get("description"):
            entry["description"] = short(field["description"], 100)
        fields.append(entry)
    return {"type": schema.get("type", "object"), "fields": fields}


def write_candidate(action, components):
    return {
        "action_id": action["id"], "description": short(action["description"]),
        "route": f"{action['method']} {action['path']}", "tags": action.get("tags", []),
        "parameters": [
            {"name": p["name"], "in": p["in"], "required": bool(p.get("required") or p["in"] == "path")}
            for p in action.get("parameters", []) if p.get("in") in {"path", "query"}
        ],
        "body": describe_body(body_schema(action, components)),
    }


def search_writes(catalog, query):
    components = catalog.get("components") or {}
    return {
        "tool": WRITE_SEARCH_TOOL_NAME, "query": query,
        "candidates": [write_candidate(a, components) for a in rank(write_actions(catalog).values(), query)],
    }


def propose_tool(actions):
    """A strict propose_write schema that only admits the offered writes and their documented parameters."""
    branches = []
    for action in actions:
        parameters = [p for p in action.get("parameters", []) if p.get("in") in {"path", "query"}]
        branches.append({
            "type": "object",
            "properties": {
                "action_id": {"type": "string", "enum": [action["id"]]},
                "parameters": {
                    "type": "object",
                    "properties": {p["name"]: strict_parameter(p) for p in parameters},
                    "required": [p["name"] for p in parameters],
                    "additionalProperties": False,
                },
                "body_json": {
                    "type": "string",
                    "description": "The request body as a JSON object text, or an empty string when there is no body.",
                },
            },
            "required": ["action_id", "parameters", "body_json"],
            "additionalProperties": False,
        })
    return {
        "type": "function",
        "name": PROPOSE_TOOL_NAME,
        "description": (
            "Propose one write action that search_write_actions returned. Nothing is sent: the user reviews "
            "the exact request and confirms it in the app."
        ),
        "strict": True,
        "parameters": {
            "type": "object",
            "properties": {"request": {"anyOf": branches}},
            "required": ["request"],
            "additionalProperties": False,
        },
    }


def parse_proposal(raw_arguments):
    """Return (action_id, parameters, body_json) from the strict tool's arguments, or None."""
    try:
        data = json.loads(raw_arguments)
        data = data.get("request", data)
        action_id, parameters, body_json = data["action_id"], data["parameters"], data["body_json"]
    except (ValueError, KeyError, TypeError, AttributeError):
        return None
    if not isinstance(action_id, str) or not isinstance(parameters, dict) or not isinstance(body_json, str):
        return None
    return action_id, parameters, body_json


def refused(action_id, reason, **extra):
    return {
        "tool": WRITE_TOOL_NAME, "action_id": action_id, "steps": [], "status": "failed",
        "error": {"action_id": action_id, "reason": reason, **extra},
    }


def prepare_write(catalog, action_id, parameters, body_json):
    """Validate a proposal. Returns (pending, None) to show for confirmation, or (None, refusal)."""
    action = write_actions(catalog).get(action_id)
    if action is None:
        return None, refused(action_id, "not_an_allowed_write")
    path_values, query, errors = validate(action, parameters)
    if errors:
        return None, refused(action_id, "invalid_parameters", details=errors)
    schema = body_schema(action, catalog.get("components") or {})
    body = None
    if body_json.strip():
        if len(body_json) > BODY_TEXT_LIMIT:
            return None, refused(action_id, "invalid_body", details=["body is too large"])
        try:
            body = json.loads(body_json)
        except ValueError:
            return None, refused(action_id, "invalid_body", details=["body is not JSON"])
    if schema:
        if body is None and (action.get("request_body") or {}).get("required"):
            return None, refused(action_id, "invalid_body", details=["a request body is required"])
        if body is not None:
            try:
                problems = sorted(Draft4Validator(schema).iter_errors(body), key=lambda e: list(e.path))
            except SchemaError:
                problems = []
            if problems:
                details = [
                    f"{'/'.join(map(str, e.path)) or 'body'}: {short(e.message, 160)}" for e in problems[:MAX_BODY_ERRORS]
                ]
                return None, refused(action_id, "invalid_body", details=details)
    elif body is not None:
        return None, refused(action_id, "invalid_body", details=["this action takes no request body"])
    pending = {
        "confirmation_id": token_urlsafe(12), "action_id": action_id, "description": action["description"],
        "method": action["method"], "route": f"{action['method']} {action['path']}",
        "path_values": path_values, "query": query, "body": body,
    }
    return pending, None


def proposal_result(pending):
    return {
        "tool": WRITE_TOOL_NAME, "action_id": pending["action_id"], "steps": [], "status": "needs_confirmation",
        "confirmation_id": pending["confirmation_id"],
        "action": {"id": pending["action_id"], "description": pending["description"], "route": pending["route"]},
        "parameters": {**pending["path_values"], **pending["query"]}, "body": pending["body"],
    }


def concrete_path(template, values):
    return template.format(**{name: quote(str(value), safe="") for name, value in values.items()})


def verifying_read(action, catalog, path_values, created):
    """The documented read that shows the written record, with its path values; None when there is none."""
    reads = read_actions(catalog)
    if action["method"] in {"PUT", "PATCH"}:
        same = next((r for r in reads.values() if r["path"] == action["path"]), None)
        return (same, path_values) if same else None
    record_id = created.get("id") if isinstance(created, dict) else None
    if record_id is None or isinstance(record_id, bool):
        return None
    pattern = re.compile(re.escape(action["path"].rstrip("/")) + r"/\{([^}/]+)\}$")
    for read in reads.values():
        match = pattern.match(read["path"])
        if match:
            return read, {**path_values, match.group(1): record_id}
    return None


def scalars(value, prefix=""):
    """Yield (dotted name, value) for every scalar field of nested objects; lists are skipped."""
    if isinstance(value, dict):
        for name, item in value.items():
            yield from scalars(item, f"{prefix}{name}.")
    elif isinstance(value, (str, int, float, bool)):
        yield prefix.rstrip("."), value


def lookup(observed, dotted):
    """The read's value for a sent field: at the same path, or under the same name one object down
    (Brevo's CRM returns a sent name as attributes.name). Returns (found, value)."""
    node = observed
    for part in dotted.split("."):
        if not isinstance(node, dict) or part not in node:
            break
        node = node[part]
    else:
        return True, node
    last = dotted.rsplit(".", 1)[-1]
    for child in observed.values() if isinstance(observed, dict) else ():
        if isinstance(child, dict) and last in child:
            return True, child[last]
    return False, None


def compare(sent, observed):
    """Scalar fields that were sent and read back: which match and which differ."""
    matched, differ = [], []
    if not isinstance(sent, dict) or not isinstance(observed, dict):
        return matched, differ
    for name, value in scalars(sent):
        found, seen = lookup(observed, name)
        if found:
            (matched if seen == value else differ).append(name)
    return matched, differ


def execute_write(http, key, catalog, pending):
    """Send the confirmed write once, then confirm it with a separate read."""
    action = write_actions(catalog).get(pending["action_id"])
    result = proposal_result(pending)
    result.pop("confirmation_id")
    result["status"] = "failed"
    if action is None:
        result["error"] = {"action_id": pending["action_id"], "reason": "not_an_allowed_write"}
        return result
    headers = {"api-key": key, "Accept": "application/json"}
    step = {"action_id": action["id"]}
    result["steps"].append(step)
    try:
        response = http.request(
            action["method"], BASE_URL + concrete_path(action["path"], pending["path_values"]),
            params=pending["query"] or None, json=pending["body"], headers=headers, timeout=WRITE_TIMEOUT,
        )
    except httpx.HTTPError:
        # The write may have landed: report it as uncertain and never resend it.
        result.update(status="unverified", error={"action_id": action["id"], "reason": "no_response"})
        return result
    step["http_status"] = response.status_code
    try:
        created = response.json() if response.content else {}
    except ValueError:
        created = {}
    if response.status_code >= 500:
        result.update(status="unverified", error={"action_id": action["id"], "reason": "brevo_server_error"})
        return result
    if not 200 <= response.status_code < 300:
        result["error"] = {"action_id": action["id"], "reason": rejection_reason(response.status_code, created)}
        if isinstance(created, dict) and created.get("message"):
            result["error"]["message"] = short(created["message"])
        return result
    if isinstance(created, dict) and created:
        result["response"], _ = summarize_payload(created)
    found = verifying_read(action, catalog, pending["path_values"], created)
    if found is None:
        result.update(status="unverified", error={"action_id": action["id"], "reason": "no_verifying_read"})
        return result
    read, values = found
    for delay in VERIFY_DELAYS:
        if delay:
            sleep(delay)
        read_step = {"action_id": read["id"]}
        try:
            observed = http.get(BASE_URL + concrete_path(read["path"], values), headers=headers, timeout=WRITE_TIMEOUT)
        except httpx.HTTPError:
            continue
        read_step["http_status"] = observed.status_code
        result["steps"].append(read_step)
        if observed.status_code != 200:
            continue
        try:
            body = observed.json()
        except ValueError:
            continue
        matched, differ = compare(pending["body"], body)
        result["verification"] = {
            "read": f"GET {read['path']}", "record_found": True,
            "fields_matched": matched, "fields_different": differ,
        }
        if not differ and (matched or action["method"] == "POST"):
            result["status"] = "verified"
            result.pop("error", None)
            return result
    result.update(status="unverified", error={"action_id": action["id"], "reason": "write_not_confirmed_by_read"})
    return result
