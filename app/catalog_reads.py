"""Search the catalog and run any documented public read (GET) through the REST API key."""

import json
from math import log
import re
from urllib.parse import quote

import httpx
from pydantic import BaseModel, ConfigDict, Field, ValidationError

from app.public import BASE_URL

SEARCH_TOOL_NAME = "search_catalog"
READ_TOOL_NAME = "run_read_action"
MAX_CANDIDATES = 5
READ_TIMEOUT = 15
SUMMARY_BUDGET = 4000
TEXT_LIMIT = 200
PARAMETER_TEXT_LIMIT = 512
# Long enough for the examples official docs put at the end, such as equals(FIRSTNAME,"Antoine").
PARAMETER_DESCRIPTION_LIMIT = 500
# Field names that could carry credentials never reach the model.
SECRET_FIELD = re.compile(r"(api[_-]?key|token|secret|password)", re.IGNORECASE)
MAX_SHAPE_ERRORS = 5
STOP_WORDS = {"get", "all", "the", "a", "an", "of", "my", "me", "show", "for", "to", "and", "in", "on", "your", "with", "what"}
# Brevo answers a plan or permission gate with one of these statuses or words.
PLAN_GATE_WORDS = ("plan", "upgrade", "not enabled", "not activated", "subscription", "permission", "access")

SEARCH_TOOL = {
    "type": "function",
    "name": SEARCH_TOOL_NAME,
    "description": (
        "Search the discovered Brevo catalog for read actions (GET) that answer the request. "
        "Returns up to five candidates with their parameters."
    ),
    "strict": True,
    "parameters": {
        "type": "object",
        "properties": {"query": {"type": "string", "description": "Business keywords in English, e.g. 'list senders'."}},
        "required": ["query"],
        "additionalProperties": False,
    },
}
JSON_TYPES = {"integer": "integer", "number": "number", "boolean": "boolean", "string": "string", "array": "array"}
PYTHON_TYPES = {
    "integer": lambda v: type(v) is int, "number": lambda v: type(v) in {int, float},
    "boolean": lambda v: type(v) is bool, "string": lambda v: isinstance(v, str),
    "array": lambda v: isinstance(v, list), "object": lambda v: isinstance(v, dict),
}


class ReadRequest(BaseModel):
    """Arguments of run_read_action after the model's strict schema has been applied."""
    model_config = ConfigDict(extra="forbid")
    action_id: str = Field(min_length=1, max_length=200)
    parameters: dict = Field(default_factory=dict)


def parse_read_request(raw_arguments):
    """Unwrap {"request": {...}} from the strict tool and validate it; None when malformed."""
    try:
        data = json.loads(raw_arguments)
        data = data.get("request", data) if isinstance(data, dict) else data
        return ReadRequest.model_validate(data)
    except (ValueError, ValidationError):
        return None


def strict_parameter(parameter):
    schema = parameter.get("schema") or {}
    options = schema.get("oneOf") or schema.get("anyOf") or [schema]
    kinds = sorted({JSON_TYPES[o["type"]] for o in options if o.get("type") in JSON_TYPES}) or ["string"]
    entry = {"type": kinds if len(kinds) > 1 else kinds[0]}
    if "array" in kinds:
        item_type = (schema.get("items") or {}).get("type")
        entry["items"] = {"type": JSON_TYPES.get(item_type, "string")}
    if "enum" in schema and len(kinds) == 1 and kinds[0] != "array":
        entry["enum"] = list(schema["enum"])
    if set(kinds) <= {"integer", "number"}:
        # Bounds the provider enforces while generating, e.g. Brevo's limit of at most 50 rows.
        entry.update({bound: schema[bound] for bound in ("minimum", "maximum") if bound in schema})
    required = parameter.get("required") or parameter.get("in") == "path"
    if not required:
        # Strict mode lists every property as required; null means "not sent".
        entry["type"] = [*(entry["type"] if isinstance(entry["type"], list) else [entry["type"]]), "null"]
        if "enum" in entry:
            entry["enum"] = [*entry["enum"], None]
    if parameter.get("description"):
        entry["description"] = short(parameter["description"], PARAMETER_DESCRIPTION_LIMIT)
    return entry


def read_tool(actions):
    """A strict run_read_action schema that only admits the given actions and their documented parameters."""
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
            },
            "required": ["action_id", "parameters"],
            "additionalProperties": False,
        })
    return {
        "type": "function",
        "name": READ_TOOL_NAME,
        "description": (
            "Run one read action that search_catalog returned. Choose the branch of the action that "
            "answers the request and fill its parameters; use null for an optional parameter you do not need."
        ),
        "strict": True,
        "parameters": {
            "type": "object",
            "properties": {"request": {"anyOf": branches}},
            "required": ["request"],
            "additionalProperties": False,
        },
    }


def read_actions(catalog):
    return {
        action["id"]: action for action in catalog.get("actions", [])
        if action.get("transport") == "rest" and action.get("method") == "GET"
        and action.get("visibility") in {"public", "both"}
    }


def words(text):
    text = re.sub(r"([a-z])([A-Z])", r"\1 \2", str(text))
    return {
        word[:-1] if len(word) > 3 and word.endswith("s") else word
        for word in re.findall(r"[a-z0-9]+", text.lower()) if word not in STOP_WORDS
    }


def short(text, limit=TEXT_LIMIT):
    text = " ".join(str(text).split())
    return text if len(text) <= limit else text[: limit - 1] + "…"


def describe_parameter(parameter):
    schema = parameter.get("schema") or {}
    entry = {"name": parameter["name"], "in": parameter["in"], "required": bool(parameter.get("required"))}
    kind = schema.get("type") or [option.get("type") for option in schema.get("oneOf", []) if option.get("type")]
    if kind:
        entry["type"] = kind
    if "enum" in schema:
        entry["enum"] = schema["enum"]
    for bound in ("minimum", "maximum"):
        if bound in schema:
            entry[bound] = schema[bound]
    if parameter.get("description"):
        entry["description"] = short(parameter["description"], PARAMETER_DESCRIPTION_LIMIT)
    return entry


def candidate(action):
    return {
        "action_id": action["id"], "description": short(action["description"]),
        "route": f"GET {action['path']}", "tags": action.get("tags", []),
        "parameters": [describe_parameter(p) for p in action.get("parameters", []) if p.get("in") in {"path", "query"}],
    }


def required_count(action):
    return sum(1 for p in action.get("parameters", []) if p.get("required"))


def search_catalog(catalog, query):
    """Rank reads by matched query words, weighting rare words above common ones such as "list"."""
    return {
        "tool": SEARCH_TOOL_NAME, "query": query,
        "candidates": [candidate(action) for action in rank(read_actions(catalog).values(), query)],
    }


def rank(actions, query):
    """The best MAX_CANDIDATES actions for the query, rare words weighted above common ones."""
    query_words = words(query)
    reads = list(actions)
    fields = [
        (action, words(action["description"] + " " + action.get("summary", "")), words(" ".join(action.get("tags", []))),
         words(action["id"]) | words(action["path"]))
        for action in reads
    ]
    frequency = {word: sum(1 for _, *sets in fields if any(word in field for field in sets)) for word in query_words}
    weight = {word: 1 + log(len(reads) / count) for word, count in frequency.items() if count}
    scored = []
    for action, description, tags, route in fields:
        score = sum(
            weight[word] * (3 * (word in description) + 2 * (word in tags) + 2 * (word in route))
            for word in weight
        )
        if score:
            # Prefer descriptions the query covers fully, then general listings over specific records.
            score += 2 * len(description & query_words) / max(len(description), 1)
            scored.append((-round(score, 6), required_count(action), len(action["path"]), action["id"], action))
    scored.sort(key=lambda item: item[:4])
    top = [item[-1] for item in scored[:MAX_CANDIDATES]]
    # Always offer the listing of every record of a collection the query names, such as GET /contacts
    # for "contacts": short official descriptions ("Get all the contacts") lose to longer ones that share
    # more words, yet that listing is the one that can show whether a record exists.
    roots = [
        action for action in reads
        if action not in top and not required_count(action) and collection(action["path"]) in query_words
    ][:2]
    return top[: MAX_CANDIDATES - len(roots)] + roots


def collection(path):
    """The collection a one-segment path lists, singular like words(): /contacts -> contact."""
    segments = [segment for segment in path.split("/") if segment]
    if len(segments) != 1 or "{" in segments[0]:
        return None
    return next(iter(words(segments[0])), None)


def check_value(value, schema):
    """Return the value to send, or None when it does not match the documented schema."""
    options = schema.get("oneOf") or schema.get("anyOf") or [schema]
    for option in options:
        kind = option.get("type")
        if kind == "integer":
            if type(value) is int:
                accepted = value
            elif isinstance(value, str) and re.fullmatch(r"-?\d{1,18}", value):
                accepted = int(value)
            else:
                continue
        elif kind == "number":
            if type(value) not in {int, float}:
                continue
            accepted = value
        elif kind == "boolean":
            if type(value) is not bool:
                continue
            accepted = "true" if value else "false"
        elif kind == "array":
            if not isinstance(value, list) or len(value) > 50:
                continue
            items = [check_value(item, option.get("items") or {}) for item in value]
            if any(item is None for item in items):
                continue
            accepted = items
        elif kind in {"string", None}:
            if not isinstance(value, (str, int)) or type(value) is bool:
                continue
            accepted = str(value)
            if not accepted or len(accepted) > PARAMETER_TEXT_LIMIT:
                continue
        else:
            continue
        if "enum" in option and accepted not in option["enum"] and value not in option["enum"]:
            continue
        if kind in {"integer", "number"} and not (
            option.get("minimum", accepted) <= accepted <= option.get("maximum", accepted)
        ):
            continue
        return accepted
    return None


def validate(action, parameters):
    if not isinstance(parameters, dict):
        return None, None, ["parameters must be an object"]
    documented = {p["name"]: p for p in action.get("parameters", []) if p.get("in") in {"path", "query"}}
    errors = [f"unknown parameter {name}" for name in parameters if name not in documented]
    path, query = {}, {}
    for name, parameter in documented.items():
        required = parameter.get("required") or parameter["in"] == "path"
        if name not in parameters or parameters[name] is None:
            if required:
                errors.append(f"missing required parameter {name}")
            continue
        value = check_value(parameters[name], parameter.get("schema") or {})
        if value is None:
            errors.append(f"invalid value for {name}")
        elif parameter["in"] == "path":
            path[name] = value
        else:
            query[name] = value
    return path, query, errors


def compact(value, rows, depth=0):
    if isinstance(value, dict):
        if depth > 3:
            return f"{{{len(value)} fields}}"
        return {
            key: compact(item, rows, depth + 1) for key, item in value.items()
            if not SECRET_FIELD.search(str(key))
        }
    if isinstance(value, list):
        if depth > 3:
            return f"[{len(value)} items]"
        kept = [compact(item, rows, depth + 1) for item in value[:rows]]
        return kept if len(value) <= rows else {"first_items": kept, "total_items": len(value)}
    if isinstance(value, str):
        return short(value)
    return value


def summarize_payload(payload):
    """Keep the top-level fields and the first rows of each list under a fixed size."""
    for rows in (5, 3, 1, 0):
        summary = compact(payload, rows)
        if len(json.dumps(summary)) <= SUMMARY_BUDGET:
            return summary, rows
    if isinstance(payload, dict):
        return {"fields": sorted(key for key in payload if not SECRET_FIELD.search(str(key)))[:50]}, 0
    return {"total_items": len(payload)}, 0


def resolve(schema, components, depth=0):
    while isinstance(schema, dict) and "$ref" in schema and depth < 10:
        _, _, section, name = (schema["$ref"].split("/") + ["", "", "", ""])[:4]
        schema = (components.get(section) or {}).get(name) or {}
        depth += 1
    if isinstance(schema, dict) and "allOf" in schema and depth < 10:
        merged = {"properties": {}, "required": []}
        for part in schema["allOf"]:
            part = resolve(part, components, depth + 1)
            merged["properties"].update(part.get("properties") or {})
            merged["required"] += part.get("required") or []
            merged.setdefault("type", part.get("type"))
        return merged
    return schema if isinstance(schema, dict) else {}


def response_schema(action, components):
    content = (action.get("responses", {}).get("200") or {}).get("content") or {}
    return resolve((content.get("application/json") or {}).get("schema") or {}, components)


def shape_errors(schema, body, components):
    """Check the documented top level only: the container type, required fields, and field types.

    Nulls are accepted because Brevo's OpenAPI rarely marks nullable fields.
    """
    kind = schema.get("type") or ("object" if "properties" in schema else None)
    if kind in PYTHON_TYPES and not PYTHON_TYPES[kind](body):
        return [f"expected a JSON {kind} at the top level"]
    if not isinstance(body, dict):
        return []
    errors = [f"missing required field {name}" for name in schema.get("required") or [] if name not in body]
    for name, field in (schema.get("properties") or {}).items():
        expected = resolve(field, components).get("type")
        value = body.get(name)
        if value is not None and expected in PYTHON_TYPES and not PYTHON_TYPES[expected](value):
            errors.append(f"field {name} is not a {expected}")
    return errors[:MAX_SHAPE_ERRORS]


def rejection_reason(status, body):
    text = " ".join(str(body.get(key, "")) for key in ("code", "message")).lower() if isinstance(body, dict) else ""
    if status == 401:
        return "api_key_rejected"
    if status == 402 or any(word in text for word in PLAN_GATE_WORDS):
        return "plan_or_permission_required"
    if status == 403:
        return "plan_or_permission_required"
    if status == 404 or "does not exist" in text or "not found" in text:
        # Brevo answers some empty collections with 400 "... record does not exist".
        return "not_found"
    if status == 429:
        return "rate_limited"
    return "brevo_rejected_request"


def run_read_action(http, key, catalog, action_id, parameters):
    result = {"tool": READ_TOOL_NAME, "action_id": action_id, "steps": [], "status": "failed"}
    action = read_actions(catalog).get(action_id) if isinstance(action_id, str) else None
    if action is None:
        known = any(isinstance(a, dict) and a.get("id") == action_id for a in catalog.get("actions", []))
        result["error"] = {"action_id": action_id, "reason": "not_a_read" if known else "unknown_action"}
        return result
    result["action"] = {"id": action["id"], "description": action["description"], "route": f"GET {action['path']}"}
    path_values, query, errors = validate(action, parameters)
    if errors:
        result["error"] = {"action_id": action_id, "reason": "invalid_parameters", "details": errors}
        return result
    result["parameters"] = {**path_values, **query}
    path = action["path"].format(**{name: quote(str(value), safe="") for name, value in path_values.items()})
    step = {"action_id": action_id}
    result["steps"].append(step)
    try:
        response = http.request(
            "GET", BASE_URL + path, params=query or None, timeout=READ_TIMEOUT,
            headers={"api-key": key, "Accept": "application/json"},
        )
    except httpx.TimeoutException:
        result.update(status="unverified", error={"action_id": action_id, "reason": "timeout"})
        return result
    except httpx.RequestError:
        result.update(status="unverified", error={"action_id": action_id, "reason": "request_error"})
        return result
    step["http_status"] = response.status_code
    try:
        body = response.json()
    except ValueError:
        body = None
    if response.status_code >= 500:
        result.update(status="unverified", error={
            "action_id": action_id, "reason": "brevo_server_error", "http_status": response.status_code,
        })
        return result
    if response.status_code != 200:
        error = {"action_id": action_id, "reason": "unexpected_status", "http_status": response.status_code}
        if 400 <= response.status_code < 500:
            error["reason"] = rejection_reason(response.status_code, body)
            if isinstance(body, dict) and body.get("message"):
                error["message"] = short(body["message"])
        result["error"] = error
        return result
    if body is None:
        result["error"] = {"action_id": action_id, "reason": "non_json_response", "http_status": 200}
        return result
    if not isinstance(body, (dict, list)):
        result["error"] = {"action_id": action_id, "reason": "non_json_response", "http_status": 200}
        return result
    components = catalog.get("components") or {}
    result["data"], result["rows_kept"] = summarize_payload(body)
    if isinstance(body, list):
        result["total_items"] = len(body)
    errors = shape_errors(response_schema(action, components), body, components)
    if errors:
        # Brevo answered, but not with the documented contract: keep the data, do not call it verified.
        result.update(status="unverified", error={
            "action_id": action_id, "reason": "response_schema_mismatch", "http_status": 200, "details": errors,
        })
        return result
    result["status"] = "verified"
    return result
