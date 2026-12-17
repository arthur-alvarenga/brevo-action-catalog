"""Build the supported Brevo catalog from official REST and MCP contracts."""

import argparse
import hashlib
import json
from pathlib import Path

import yaml


# The contract URLs come from the product profile, the same file that identifies the product.
PROFILE = json.loads((Path(__file__).resolve().parent.parent / "products/brevo.json").read_text())
OPENAPI_URL = PROFILE["openapi_url"]
MCP_URL = PROFILE["mcp_url"]
HTTP_METHODS = ("get", "post", "put", "patch", "delete")
REST_ACTIONS = (
    ("get_contact_attributes", "get", "/contacts/attributes", "Find the contact fields available on this account."),
    ("find_contact_lists", "get", "/contacts/lists", "List contact lists, to find a list by its name."),
    ("create_contact", "post", "/contacts", "Create a contact with account-specific attributes."),
    ("add_contact_to_list", "post", "/contacts/lists/{listId}/contacts/add", "Add an existing contact to a list."),
    ("get_contact", "get", "/contacts/{identifier}", "Read back a contact's attributes and list memberships."),
    ("list_senders", "get", "/senders", "List the account's senders to pick an active one."),
    ("create_email_campaign", "post", "/emailCampaigns", "Create an email campaign as a draft."),
    ("get_email_campaign", "get", "/emailCampaigns/{campaignId}", "Read back an email campaign's name, sender and status."),
)


def component_refs(value):
    if isinstance(value, dict):
        ref = value.get("$ref")
        if ref is not None:
            if not isinstance(ref, str) or not ref.startswith("#/components/"):
                raise ValueError(f"Unsupported OpenAPI reference: {ref!r}")
            yield ref
        for child in value.values():
            yield from component_refs(child)
    elif isinstance(value, list):
        for child in value:
            yield from component_refs(child)


def collect_components(actions, original):
    components = {}
    pending = set(component_refs(actions))
    visited = set()
    while pending:
        ref = pending.pop()
        if ref in visited:
            continue
        visited.add(ref)
        _, _, group, name = ref.split("/", 3)
        name = name.replace("~1", "/").replace("~0", "~")
        definition = original[group][name]
        components.setdefault(group, {})[name] = definition
        pending.update(component_refs(definition))
    return components


def build_catalog(raw_openapi, mcp_evidence, full=False):
    """Build the workflow catalog; with full, also import every documented operation."""
    source = yaml.safe_load(raw_openapi)
    actions = []
    for action_id, method, path, description in REST_ACTIONS:
        route = source["paths"][path]
        operation = route[method]
        action = {
            "id": action_id,
            "description": description,
            "visibility": "public",
            "transport": "rest",
            "auth": "brevo_api_key",
            "method": method.upper(),
            "path": path,
            "operation_id": operation["operationId"],
            "parameters": route.get("parameters", []) + operation.get("parameters", []),
            "responses": operation["responses"],
        }
        # Keep the official wording next to the business description, so catalog search finds both.
        if operation.get("summary") and operation["summary"] != description:
            action["summary"] = operation["summary"]
        if operation.get("tags"):
            action["tags"] = operation["tags"]
        if "requestBody" in operation:
            action["request_body"] = operation["requestBody"]
        actions.append(action)
    workflow_routes = {(method, path) for _, method, path, _ in REST_ACTIONS}
    known_ids = {action["id"] for action in actions}
    for path, route in source["paths"].items() if full else ():
        for method in HTTP_METHODS:
            operation = route.get(method)
            if operation is None or (method, path) in workflow_routes:
                continue
            action_id = operation.get("operationId") or f"{method}_{path}"
            if action_id in known_ids:
                raise ValueError(f"Duplicate catalog action: {action_id}")
            known_ids.add(action_id)
            action = {
                "id": action_id,
                "description": operation.get("summary") or operation.get("description") or f"{method.upper()} {path}",
                "visibility": "public",
                "transport": "rest",
                "auth": "brevo_api_key",
                "method": method.upper(),
                "path": path,
                "operation_id": operation.get("operationId"),
                "tags": operation.get("tags", []),
                "parameters": route.get("parameters", []) + operation.get("parameters", []),
                "responses": operation["responses"],
                "chat_workflow": False,
            }
            if "requestBody" in operation:
                action["request_body"] = operation["requestBody"]
            actions.append(action)
    components = collect_components(actions, source["components"])

    check = mcp_evidence["official_mcp_check"]
    if not check["form_listing_tool_called"] or not check["matched_control_form_id_and_name"]:
        raise ValueError("MCP form listing has no confirmed control read.")
    mcp_action = {
        "id": "list_forms",
        "description": "List forms on the connected Brevo account.",
        "visibility": "public",
        "transport": "mcp",
        "auth": "brevo_mcp_token",
        "tool_name": check["matching_tool"],
        "input_schema": check["input_schema"],
    }
    if "output_schema" in check:
        mcp_action["output_schema"] = check["output_schema"]
    else:
        mcp_action["observed_form_fields"] = check["observed_form_fields"]
    actions.append(mcp_action)

    return {
        "sources": {
            "rest": {
                "spec_url": OPENAPI_URL,
                "openapi_version": source["openapi"],
                "spec_sha256": hashlib.sha256(raw_openapi).hexdigest(),
                "base_url": "https://api.brevo.com/v3",
            },
            "mcp": {"endpoint": MCP_URL, "schema_source": "tools/list"},
        },
        "actions": actions,
        "components": components,
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("openapi", type=Path, help="Local copy of the official OpenAPI YAML")
    parser.add_argument("--full", action="store_true", help="Import every documented operation")
    parser.add_argument("--mcp-evidence", type=Path, default=Path("evidence/form-creation-control.json"))
    args = parser.parse_args()
    catalog = build_catalog(args.openapi.read_bytes(), json.loads(args.mcp_evidence.read_text()), args.full)
    print(json.dumps(catalog, indent=2, ensure_ascii=False, sort_keys=True))


if __name__ == "__main__":
    main()
