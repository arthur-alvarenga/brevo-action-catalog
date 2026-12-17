"""Read the single registered Brevo MCP tool over Streamable HTTP."""

import json
from time import monotonic, sleep

import httpx
from jsonschema import Draft202012Validator
from jsonschema.exceptions import SchemaError
from referencing import Registry
from referencing.exceptions import Unresolvable

from scripts.build_public_catalog import MCP_URL

ACTION = "list_forms"
PROVIDER_TOOL = "forms_get_forms"
EXAMPLE = "List my sign-up forms."
PROTOCOL = "2025-06-18"
# Brevo's MCP server leaves some requests hanging (about half of them in a bad hour) while good
# answers arrive within two seconds. Each request gets a short timeout and is resent up to
# REQUEST_TRIES times; a session that still fails is reopened after RETRY_DELAYS; DEADLINE caps
# the whole operation. Only reads and the protocol handshake go through MCP, so a resend never
# repeats a write.
REQUEST_TIMEOUT = httpx.Timeout(6.0, connect=5.0)
REQUEST_TRIES = 3
RETRY_DELAYS = (1,)
DEADLINE = 45
RETRYABLE_STATUS = {429, 500, 502, 503, 504}
FIELDS = {"type", "limit", "offset"}
TOOL = {
    "type": "function",
    "name": ACTION,
    "description": "List forms on the connected Brevo account. Use subscription for sign-up forms.",
    "strict": True,
    "parameters": {
        "type": "object",
        "properties": {
            "type": {"enum": ["subscription", "unsubscription", "update", None]},
            "limit": {"type": ["integer", "null"]},
            "offset": {"type": ["integer", "null"]},
        },
        "required": ["type", "limit", "offset"],
        "additionalProperties": False,
    },
}


class MCPError(Exception):
    def __init__(self, reason, http_status=None):
        self.reason = reason
        self.http_status = http_status


def response_messages(response):
    content_type = response.headers.get("Content-Type", "").split(";", 1)[0].strip()
    if content_type == "application/json":
        response.read()
        yield response.json()
        return
    if content_type != "text/event-stream":
        raise MCPError("invalid_mcp_content_type")
    end = monotonic() + 20
    data = []
    for line in response.iter_lines():
        if monotonic() > end:
            raise MCPError("mcp_response_timeout")
        if line.startswith("data:"):
            data.append(line[5:].removeprefix(" "))
        elif not line and data:
            yield json.loads("\n".join(data))
            data = []
    if data:
        yield json.loads("\n".join(data))


class BrevoMCP:
    def __init__(self, http, key, deadline=None):
        self.http = http
        self.deadline = deadline if deadline is not None else monotonic() + DEADLINE
        self.resends = 0
        self.headers = {
            "Authorization": f"Bearer {key}",
            "Accept": "application/json, text/event-stream",
        }
        self.request_id = 0

    def __enter__(self):
        try:
            details = self.request("initialize", {
                "protocolVersion": PROTOCOL, "capabilities": {},
                "clientInfo": {"name": "brevo-action-catalog", "version": "1"},
            })
            version = details.get("protocolVersion")
            if version not in {PROTOCOL, "2025-03-26", "2025-11-25"}:
                raise MCPError("unsupported_mcp_protocol")
            self.headers["MCP-Protocol-Version"] = version
            self.request("notifications/initialized", notification=True)
        except MCPError:
            self.__exit__(None, None, None)
            raise
        return self

    def __exit__(self, *_error):
        if self.headers.get("Mcp-Session-Id"):
            try:
                self.http.delete(MCP_URL, headers=self.headers)
            except httpx.RequestError:
                pass

    def request(self, method, params=None, *, notification=False):
        for attempt in range(1, REQUEST_TRIES + 1):
            try:
                return self.send(method, params, notification=notification)
            except MCPError as error:
                if attempt == REQUEST_TRIES or not retryable(error) or monotonic() >= self.deadline:
                    raise
                self.resends += 1

    def send(self, method, params=None, *, notification=False):
        payload = {"jsonrpc": "2.0", "method": method}
        if params is not None:
            payload["params"] = params
        if not notification:
            self.request_id += 1
            payload["id"] = self.request_id
        try:
            with self.http.stream(
                "POST", MCP_URL, json=payload, headers=self.headers, timeout=REQUEST_TIMEOUT,
            ) as response:
                if not response.is_success:
                    raise MCPError("mcp_http_error", response.status_code)
                if method == "initialize" and response.headers.get("Mcp-Session-Id"):
                    self.headers["Mcp-Session-Id"] = response.headers["Mcp-Session-Id"]
                if notification:
                    return None
                for message in response_messages(response):
                    if not isinstance(message, dict) or message.get("id") != payload["id"]:
                        continue
                    if message.get("jsonrpc") != "2.0" or "error" in message or not isinstance(message.get("result"), dict):
                        raise MCPError("mcp_protocol_error")
                    return message["result"]
        except httpx.RequestError:
            raise MCPError("mcp_connection_error") from None
        except (ValueError, UnicodeError):
            raise MCPError("invalid_mcp_response") from None
        raise MCPError("missing_mcp_response")

    def discover(self):
        params = {}
        seen = set()
        for _ in range(100):
            result = self.request("tools/list", params)
            tools = result.get("tools")
            if not isinstance(tools, list):
                raise MCPError("invalid_mcp_tool_list")
            for tool in tools:
                if isinstance(tool, dict) and tool.get("name") == PROVIDER_TOOL:
                    return catalog_entry(tool)
            cursor = result.get("nextCursor")
            if cursor is None:
                raise MCPError("mcp_forms_tool_unavailable")
            if not isinstance(cursor, str) or cursor in seen:
                raise MCPError("invalid_mcp_tool_list")
            seen.add(cursor)
            params = {"cursor": cursor}
        raise MCPError("invalid_mcp_tool_list")


def retryable(error):
    return error.reason == "mcp_connection_error" or error.http_status in RETRYABLE_STATUS


def with_mcp(http, key, operation, attempts=None):
    """Open an MCP session and run a read on it, reopening it after a hang or a 5xx.

    Inside a session each hanging request is resent (see BrevoMCP.request). A rejected key
    (401/403) or a protocol error fails at once. `attempts`, a list, receives the number of
    sessions opened.
    """
    deadline = monotonic() + DEADLINE
    for attempt, delay in enumerate((*RETRY_DELAYS, None), 1):
        if attempts is not None:
            attempts.append(attempt)
        try:
            with BrevoMCP(http, key, deadline) as mcp:
                return operation(mcp)
        except MCPError as error:
            if delay is None or not retryable(error) or monotonic() + delay >= deadline:
                raise
            sleep(delay)


def catalog_entry(tool):
    schema = tool.get("inputSchema")
    if not isinstance(schema, dict) or schema.get("type") != "object":
        raise MCPError("invalid_mcp_input_schema")
    try:
        Draft202012Validator.check_schema(schema)
    except SchemaError:
        raise MCPError("invalid_mcp_input_schema") from None
    properties = schema.get("properties", {})
    if not FIELDS <= properties.keys() or set(schema.get("required", [])) - FIELDS:
        raise MCPError("invalid_mcp_input_schema")
    return {
        "id": ACTION,
        "description": "List forms on the connected Brevo account.",
        "visibility": "public",
        "transport": "mcp",
        "auth": "brevo_mcp_token",
        "source": "Brevo MCP tools/list",
        "tool_name": PROVIDER_TOOL,
        "input_schema": schema,
        "observed_form_fields": {"id": "string", "name": "string"},
    }


def form_rows(result):
    if result.get("isError") is True:
        raise MCPError("mcp_tool_error")
    payload = result.get("structuredContent")
    if payload is None:
        content = result.get("content", [])
        if not isinstance(content, list):
            raise MCPError("invalid_mcp_form_list")
        for item in content:
            if isinstance(item, dict) and item.get("type") == "text" and isinstance(item.get("text"), str):
                try:
                    payload = json.loads(item["text"])
                except ValueError:
                    continue
                break
    if isinstance(payload, dict):
        payload = payload["forms"] if "forms" in payload else payload.get("data")
    if isinstance(payload, dict):
        payload = payload.get("forms")
    if not isinstance(payload, list):
        raise MCPError("invalid_mcp_form_list")
    rows = []
    for row in payload:
        if not isinstance(row, dict) or not isinstance(row.get("id"), str) or not isinstance(row.get("name"), str):
            raise MCPError("invalid_mcp_form_list")
        rows.append({"id": row["id"], "name": row["name"]})
    return rows


def execute_list_forms(http, key, entry, raw_arguments):
    result = {"tool": ACTION, "steps": []}
    try:
        arguments = json.loads(raw_arguments)
        if not isinstance(arguments, dict) or arguments.keys() - FIELDS:
            raise ValueError
        arguments = {key: value for key, value in arguments.items() if value is not None}
        schema = Draft202012Validator(entry["input_schema"], registry=Registry())
        if not schema.is_valid(arguments):
            raise ValueError
    except (ValueError, TypeError):
        return dict(result, status="failed", error={"action_id": ACTION, "reason": "invalid_mcp_arguments"})
    except Unresolvable:
        return dict(result, status="failed", error={"action_id": ACTION, "reason": "invalid_mcp_input_schema"})

    step = {"action_id": ACTION, "provider_tool": PROVIDER_TOOL}
    result["steps"].append(step)
    attempts = []
    try:
        response = with_mcp(
            http, key, lambda mcp: mcp.request("tools/call", {"name": PROVIDER_TOOL, "arguments": arguments}), attempts,
        )
        forms = form_rows(response)
    except MCPError as error:
        if error.http_status:
            step["http_status"] = error.http_status
        return dict(result, status="failed", error={"action_id": ACTION, "reason": error.reason})
    finally:
        if len(attempts) > 1:
            step["attempts"] = len(attempts)
    return dict(result, status="verified", forms=forms, arguments=arguments, verification={"read_completed": True})
