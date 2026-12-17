import json
from pathlib import Path
from tempfile import TemporaryDirectory
from time import monotonic, sleep
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import patch

from fastapi.testclient import TestClient
import httpx

from app.main import EXAMPLE, create_app
from app.discovery import run_jobs
from app.mcp import EXAMPLE as FORMS_EXAMPLE, PROVIDER_TOOL
from app.private import PrivateRejected


def fake_openapi(extra=()):
    operations = [
        ("get", "/contacts/attributes", "200"), ("get", "/contacts/lists", "200"),
        ("post", "/contacts", "201"), ("post", "/contacts/lists/{listId}/contacts/add", "201"),
        ("get", "/contacts/{identifier}", "200"), ("get", "/senders", "200"),
        ("post", "/emailCampaigns", "201"), ("get", "/emailCampaigns/{campaignId}", "200"), *extra,
    ]
    paths = {}
    for index, (method, path, status, *details) in enumerate(operations):
        summary = details[0] if details else f"Operation {index}"
        parameters = details[1] if len(details) > 1 else []
        paths.setdefault(path, {})[method] = {
            "operationId": f"op{index}", "summary": summary, "parameters": parameters,
            "responses": {status: {"description": "ok"}},
        }
        if len(details) > 2:
            paths[path][method]["requestBody"] = details[2]
    return json.dumps({"openapi": "3.0.1", "paths": paths, "components": {"securitySchemes": {
        "api-key": {"type": "apiKey", "in": "header", "name": "api-key"},
        "partner-key": {"type": "apiKey", "in": "header", "name": "partner-key"},
    }}})


READ_OPERATIONS = (
    ("get", "/account", "200", "Get your account information, plan and credits details"),
    ("get", "/ecommerce/orders", "200", "Get order details"),
    ("get", "/contacts/lists/{listId}", "200", "Get a list's details",
     [{"name": "listId", "in": "path", "required": True, "schema": {"type": "integer"}}]),
    ("delete", "/contacts/lists/{listId}", "204", "Delete a list",
     [{"name": "listId", "in": "path", "required": True, "schema": {"type": "integer"}}]),
)


FOLDER_ID = [{"name": "folderId", "in": "path", "required": True, "schema": {"type": "integer"}}]
NAME_BODY = {"required": True, "content": {"application/json": {"schema": {
    "type": "object", "required": ["name"], "properties": {"name": {"type": "string"}},
}}}}
WRITE_OPERATIONS = (
    *READ_OPERATIONS,
    ("post", "/contacts/folders", "201", "Create a folder", [], NAME_BODY),
    ("get", "/contacts/folders/{folderId}", "200", "Returns a folder's details", FOLDER_ID),
    ("put", "/contacts/folders/{folderId}", "204", "Update a folder", FOLDER_ID, NAME_BODY),
    ("post", "/contacts/doubleOptinConfirmation", "201", "Create a contact and send a confirmation email", [], NAME_BODY),
    ("post", "/emailCampaigns/images", "201", "Upload an image to your account's image gallery", [], NAME_BODY),
)


class FakeModel:
    # Set by a test to make receive_result return this structured answer.
    final_answer = None

    def __init__(self, key, _name):
        self.key = key
        self.read_tools = []
        FakeModel.last = self

    def check(self):
        return self.key == "synthetic-model-key"

    def close(self):
        pass

    def decide(self, messages, tools):
        text = next(item["content"] for item in reversed(messages) if item.get("role") == "user")
        if text.startswith("Catalog read: "):
            # "Catalog read: <query> | <action_id> | <parameters JSON>"
            query, action_id, parameters = text.removeprefix("Catalog read: ").split(" | ")
            if "search_catalog" not in {t["name"] for t in tools}:
                return SimpleNamespace(output=[], output_text="No catalog reads.")
            outputs = [json.loads(m["output"]) for m in messages if m.get("type") == "function_call_output"]
            if outputs and outputs[-1].get("tool") == "run_read_action":
                return SimpleNamespace(output=[], output_text="Done reading.")
            if not outputs:
                return SimpleNamespace(output=[SimpleNamespace(
                    type="function_call", name="search_catalog", call_id="search", arguments=json.dumps({"query": query}),
                )])
            found = outputs[-1]
            if action_id == "first":
                action_id = found["candidates"][0]["action_id"]
            self.read_tools.append(next(t for t in tools if t["name"] == "run_read_action"))
            return SimpleNamespace(output=[SimpleNamespace(
                type="function_call", name="run_read_action", call_id="read",
                # GUESS stands for an ID the user never wrote.
                arguments=json.dumps({"request": {"action_id": action_id, "parameters": json.loads(parameters.replace("GUESS", "777"))}}),
            )])
        if text.startswith("Catalog write: "):
            # "Catalog write: <query> | <action_id or first> | <parameters JSON> | <body JSON>"
            query, action_id, parameters, body = text.removeprefix("Catalog write: ").split(" | ")
            if "search_write_actions" not in {t["name"] for t in tools}:
                return SimpleNamespace(output=[], output_text="No catalog writes.")
            outputs = [json.loads(m["output"]) for m in messages if m.get("type") == "function_call_output"]
            if outputs and outputs[-1].get("tool") == "run_write_action":
                return SimpleNamespace(output=[], output_text="The proposal was refused.")
            if not outputs:
                return SimpleNamespace(output=[SimpleNamespace(
                    type="function_call", name="search_write_actions", call_id="search",
                    arguments=json.dumps({"query": query}),
                )])
            found = outputs[-1]
            if action_id == "first":
                action_id = found["candidates"][0]["action_id"] if found["candidates"] else "none"
            if "propose_write" not in {t["name"] for t in tools}:
                return SimpleNamespace(output=[], output_text="Nothing to propose.")
            return SimpleNamespace(output=[SimpleNamespace(
                type="function_call", name="propose_write", call_id="propose",
                arguments=json.dumps({"request": {
                    "action_id": action_id, "parameters": json.loads(parameters.replace("GUESS", "777")),
                    "body_json": body,
                }}),
            )])
        if text == "Search forever":
            return SimpleNamespace(output=[SimpleNamespace(
                type="function_call", name="search_catalog", call_id="search", arguments=json.dumps({"query": "senders"}),
            )])
        if text.startswith("Create a sign-up form named "):
            if "create_signup_form" not in {t["name"] for t in tools}:
                return SimpleNamespace(output=[], output_text="Open Brevo sign-in first.")
            name = text.removeprefix("Create a sign-up form named ").rstrip(".")
            return SimpleNamespace(output=[SimpleNamespace(
                type="function_call", name="create_signup_form", call_id="test", arguments=json.dumps({"name": name}),
            )])
        if text.startswith("Create a draft email campaign named "):
            name, _, subject = text.removeprefix("Create a draft email campaign named ").rstrip(".").partition(" with subject ")
            sender = int(text.rsplit(" sender ", 1)[1]) if " sender " in text else None
            if sender is not None:
                name, subject = "Monarch draft", "Hello"
            return SimpleNamespace(output=[SimpleNamespace(
                type="function_call", name="create_email_campaign", call_id="test",
                arguments=json.dumps({"name": name, "subject": subject, "sender_id": sender}),
            )])
        if text == "Ask for an email":
            return SimpleNamespace(output=[], output_text="What is the contact email?")
        if text in {FORMS_EXAMPLE, "List forms with invalid limit", "List forms with unknown field"}:
            if "list_forms" not in {t["name"] for t in tools}:
                return SimpleNamespace(output=[], output_text="Connect Brevo MCP first.")
            arguments = {"type": "subscription"}
            if text == "List forms with invalid limit":
                arguments["limit"] = 101
            if text == "List forms with unknown field":
                arguments["endpoint"] = "unused"
            return SimpleNamespace(output=[SimpleNamespace(
                type="function_call", name="list_forms", call_id="test", arguments=json.dumps(arguments),
            )])
        arguments = {"first_name": "Eduardo", "email": "eduardo@example.com", "list_name": "Newsletter"}
        if text.startswith("Use list "):
            arguments["selected_list_id"] = int(text.removeprefix("Use list "))
        call = SimpleNamespace(type="function_call", name="create_contact_and_add_to_list", call_id="test")
        call.arguments = json.dumps(arguments)
        return SimpleNamespace(output=[call])

    def receive_result(self, _items, _result, _language, _feedback=None):
        return FakeModel.final_answer


class LocalAppTest(TestCase):
    def setUp(self):
        runtime = TemporaryDirectory()
        self.addCleanup(runtime.cleanup)
        self.calls = []
        self.lists = [{"id": 8, "name": "Newsletter"}]
        self.create_status = 201
        self.add_status = 201
        self.member = True
        self.reads_before_member = 0
        self.openapi = fake_openapi()
        FakeModel.final_answer = None
        self.senders = [{"id": 1, "email": "owner@example.com", "active": True}]
        self.campaign_create_status = 201
        self.campaign_reads_before_visible = 0
        self.campaign = None
        self.forms = [{"id": "existing-form", "name": "Existing form", "type": "subscription"}]
        self.form_requests = []
        self.form_write_status = 201
        self.form_listed_after_write = True
        self.browser_done = False
        self.addCleanup(setattr, self, "browser_done", True)
        self.mcp_methods = []
        self.mcp_has_forms = True
        self.mcp_rows = [{"id": "form-id", "name": "Test sign-up form", "internal": "excluded"}]
        self.mcp_error = False
        self.mcp_protocol_error = False
        self.mcp_hangs = 0  # requests that time out before the server answers
        self.mcp_auth_attempts = 0
        self.folders = {}
        self.folder_create_status = 201
        self.folder_read_differs = False
        self.sign_in_page = '<form><input name="email"><input type="password" name="password"></form>'
        retry = patch("app.mcp.RETRY_DELAYS", (0,))
        retry.start()
        self.addCleanup(retry.stop)
        app = create_app(
            lambda: httpx.Client(transport=httpx.MockTransport(self.brevo)),
            FakeModel,
            Path(runtime.name),
            self.fake_browser,
        )
        self.client = TestClient(app)
        self.addCleanup(self.client.close)
        for target in ("app.public.VERIFY_DELAYS", "app.campaign.VERIFY_DELAYS", "app.catalog_writes.VERIFY_DELAYS"):
            delays = patch(target, (0, 0, 0))
            delays.start()
            self.addCleanup(delays.stop)
        self.assertEqual(self.client.get("/").status_code, 200)

    def fake_browser(self, on_change, stop, jobs):
        on_change("browser_ready", None)
        on_change("private_ready", None)
        while not stop.is_set() and not self.browser_done:
            run_jobs(jobs, self.signed_in_request)
            sleep(0.005)

    def signed_in_request(self, url, body=None):
        self.form_requests.append("GET" if body is None else "POST")
        if body is None:
            return {"forms": self.forms, "totalRecords": len(self.forms)}
        if self.form_write_status != 201:
            raise PrivateRejected(self.form_write_status)
        created = {"id": f"form-{len(self.forms)}", "name": body["name"], "type": body["type"]}
        if self.form_listed_after_write:
            self.forms.append(created)
        return created

    def open_browser(self):
        self.client.post("/api/discover/browser").raise_for_status()
        end = monotonic() + 3
        while monotonic() < end:
            state = self.client.get("/api/state").json()
            if state["private"] == "Ready":
                return state
            sleep(0.01)
        self.fail("Private session did not become ready")

    def member_visible(self):
        self.reads_before_member -= 1
        return self.reads_before_member < 0

    def brevo(self, request):
        if request.url.host == "mcp.brevo.com":
            return self.mcp(request)
        if request.url.host == "login.brevo.com":
            return httpx.Response(200, text=self.sign_in_page)
        self.assertEqual(request.url.host, "api.brevo.com")
        if request.url.path == "/v3/swagger_definition_v3.yml":
            return httpx.Response(200, text=self.openapi) if self.openapi else httpx.Response(503)
        self.calls.append((request.method, request.url.path))
        if request.headers["api-key"] != "synthetic-brevo-key":
            return httpx.Response(401)
        path = request.url.path
        if path == "/v3/contacts/attributes":
            return httpx.Response(200, json={"attributes": [{"category": "normal", "type": "text", "name": "NOME"}]})
        if path == "/v3/contacts/lists":
            return httpx.Response(200, json={"count": len(self.lists), "lists": self.lists})
        if path == "/v3/contacts":
            self.assertFalse(json.loads(request.content)["updateEnabled"])
            payload = {"id": 15} if self.create_status == 201 else {"code": "duplicate_parameter"}
            return httpx.Response(self.create_status, json=payload)
        if path.endswith("/contacts/add"):
            return httpx.Response(self.add_status, json={"contacts": {"success": [15]}})
        if path == "/v3/senders":
            return httpx.Response(200, json={"senders": self.senders})
        if path == "/v3/emailCampaigns":
            body = json.loads(request.content)
            self.assertEqual(set(body), {"name", "subject", "sender", "htmlContent"})
            if self.campaign_create_status != 201:
                return httpx.Response(self.campaign_create_status, json={"code": "invalid_parameter"})
            self.campaign = {"id": 31, "name": body["name"], "subject": body["subject"],
                             "sender": {"id": body["sender"]["id"]}, "status": "draft"}
            return httpx.Response(201, json={"id": 31})
        if path == "/v3/emailCampaigns/31":
            self.campaign_reads_before_visible -= 1
            if self.campaign_reads_before_visible >= 0:
                return httpx.Response(404, json={"code": "document_not_found"})
            return httpx.Response(200, json=self.campaign)
        if path == "/v3/contacts/folders" and request.method == "POST":
            self.folders[42] = json.loads(request.content)["name"]
            return httpx.Response(self.folder_create_status, json={"id": 42})
        if path.startswith("/v3/contacts/folders/") and request.method == "PUT":
            self.folders[int(path.rsplit("/", 1)[1])] = json.loads(request.content)["name"]
            return httpx.Response(204)
        if path.startswith("/v3/contacts/folders/"):
            folder_id = int(path.rsplit("/", 1)[1])
            if folder_id not in self.folders:
                return httpx.Response(404, json={"code": "document_not_found", "message": "Folder not found"})
            name = self.folders[folder_id] if not self.folder_read_differs else "Something else"
            return httpx.Response(200, json={"id": folder_id, "name": name})
        if path == "/v3/account":
            return httpx.Response(200, json={"email": "owner@example.com", "plan": [{"type": "free", "credits": 300}]})
        if path == "/v3/ecommerce/orders":
            return httpx.Response(403, json={"code": "permission_denied", "message": "Ecommerce is not enabled on your plan"})
        if path == "/v3/contacts/lists/8":
            return httpx.Response(200, json={"id": 8, "name": "Newsletter", "uniqueSubscribers": 3})
        if path == "/v3/contacts/15":
            return httpx.Response(200, json={
                "id": 15, "email": "eduardo@example.com", "attributes": {"NOME": "Eduardo"},
                "listIds": [8] if self.member and self.member_visible() else [],
            })
        self.fail(f"Unexpected request {request.method} {path}")

    def mcp(self, request):
        self.assertEqual(request.url.path, "/v1/brevo/mcp")
        if "Authorization" not in request.headers:
            # The detection probe: Brevo answers an anonymous request with a Bearer challenge.
            return httpx.Response(401, headers={"WWW-Authenticate": 'Bearer error="invalid_token"'})
        if request.headers.get("Authorization") != "Bearer synthetic-mcp-key":
            self.mcp_auth_attempts += 1
            return httpx.Response(401)
        if self.mcp_hangs and request.method == "POST":
            self.mcp_hangs -= 1
            raise httpx.ReadTimeout("Brevo MCP did not answer", request=request)
        if request.method == "DELETE":
            self.assertEqual(request.headers["Mcp-Session-Id"], "fixture-session-id")
            return httpx.Response(405)
        self.assertEqual(request.method, "POST")
        data = json.loads(request.content)
        method = data["method"]
        self.mcp_methods.append(method)
        if method != "initialize":
            self.assertEqual(request.headers["Mcp-Session-Id"], "fixture-session-id")
            self.assertEqual(request.headers["MCP-Protocol-Version"], "2025-03-26")
        if method == "notifications/initialized":
            self.assertNotIn("id", data)
            return httpx.Response(202)
        headers = {}
        if method == "initialize":
            result = {"protocolVersion": "2025-03-26"}
            headers["Mcp-Session-Id"] = "fixture-session-id"
        elif method == "tools/list":
            tools = [{"name": "forms_create_form", "inputSchema": {"type": "object"}}]
            if data["params"] == {}:
                result = {"tools": tools, "nextCursor": "next-page"}
            else:
                self.assertEqual(data["params"], {"cursor": "next-page"})
                if self.mcp_has_forms:
                    tools.append({"name": PROVIDER_TOOL, "inputSchema": {
                        "type": "object", "properties": {
                            "type": {"type": "string", "enum": ["subscription", "unsubscription", "update"]},
                            "limit": {"type": "integer", "minimum": 1, "maximum": 100},
                            "offset": {"type": "integer", "minimum": 0},
                        },
                    }})
                result = {"tools": tools}
        else:
            self.assertEqual(method, "tools/call")
            self.assertEqual(data["params"], {"name": PROVIDER_TOOL, "arguments": {"type": "subscription"}})
            if self.mcp_protocol_error:
                return httpx.Response(200, json={
                    "jsonrpc": "2.0", "id": data["id"],
                    "error": {"code": -32603, "message": "Upstream details"},
                })
            result = {"isError": self.mcp_error, "content": [
                {"type": "text", "text": json.dumps({"forms": self.mcp_rows})},
            ]}
            message = json.dumps({"jsonrpc": "2.0", "id": data["id"], "result": result})
            return httpx.Response(
                200, headers={"Content-Type": "text/event-stream"},
                text=f'event: message\ndata: {{"jsonrpc":"2.0","method":"notifications/progress"}}\n\n'
                f"event: message\ndata: {message}\n\n",
            )
        return httpx.Response(200, headers=headers, json={"jsonrpc": "2.0", "id": data["id"], "result": result})

    def connect(self, discover=True):
        self.client.post("/api/product", json={"url": "app.brevo.com"}).raise_for_status()
        self.client.post("/api/connect/brevo", json={"key": "synthetic-brevo-key"}).raise_for_status()
        state = self.client.post("/api/connect/model", json={"key": "synthetic-model-key"}).json()
        if discover:
            self.client.post("/api/discover").raise_for_status()
            state = self.wait_for_discovery()
            self.assertTrue(state["chat_ready"])
        self.calls.clear()
        return state

    def new_chat(self):
        return self.client.post("/api/chats").json()["id"]

    def send(self, chat_id, prompt=EXAMPLE):
        return self.client.post(f"/api/chats/{chat_id}/messages", json={"message": prompt})

    def test_connect_and_verify_public_demo(self):
        self.connect()
        result = self.send(self.new_chat()).json()["result"]
        self.assertEqual(result["status"], "verified")
        self.assertEqual([method for method, _ in self.calls], ["GET", "GET", "POST", "POST", "GET"])
        evidence = self.client.get("/api/evidence/public").json()
        self.assertEqual(evidence["source"], "app_fresh_chat")
        self.assertEqual(evidence["prompt"], EXAMPLE)
        self.assertNotIn("synthetic-", json.dumps(evidence))
        catalog = self.client.get("/api/catalog").json()["actions"]
        self.assertEqual(sum(action["fresh_chat_verified"] for action in catalog), 5)
        private = next(action for action in catalog if action["id"] == "create_signup_form")
        self.assertFalse(private["available"])

    def test_url_and_credentials_gate_execution(self):
        response = self.client.post("/api/product", json={"url": "https://brevo.com.invalid"})
        self.assertEqual(response.status_code, 400)
        self.assertEqual(self.calls, [])
        self.client.post("/api/product", json={"url": "brevo.com"}).raise_for_status()
        state = self.client.post("/api/connect/brevo", json={"key": "rejected-key"}).json()
        self.assertEqual(state["rest"], "Key rejected")
        self.assertEqual(self.send(self.new_chat()).status_code, 409)
        self.assertTrue(all(method == "GET" for method, _ in self.calls))

    def test_ambiguous_list_requires_a_candidate_from_the_same_chat(self):
        self.connect()
        self.lists.append({"id": 19, "name": "Newsletter"})
        chat = self.new_chat()
        result = self.send(chat).json()["result"]
        self.assertEqual(result["list_ids"], [8, 19])
        self.assertEqual(result["status"], "needs_clarification")
        self.assertTrue(all(method == "GET" for method, _ in self.calls))
        self.assertEqual(self.send(self.new_chat(), "Use list 8").json()["result"]["status"], "failed")
        self.assertEqual(self.send(chat, "Use list 8").json()["result"]["status"], "verified")

    def test_read_cannot_confirm_membership(self):
        self.connect()
        self.member = False
        result = self.send(self.new_chat()).json()["result"]
        self.assertEqual(result["status"], "unverified")
        self.assertEqual(result["contact_id"], 15)
        self.assertEqual(self.client.get("/api/evidence/public").status_code, 404)

    def test_membership_read_is_retried_until_brevo_reflects_it(self):
        self.connect()
        self.reads_before_member = 2
        result = self.send(self.new_chat()).json()["result"]
        self.assertEqual(result["status"], "verified")
        self.assertEqual([method for method, _ in self.calls], ["GET", "GET", "POST", "POST", "GET", "GET", "GET"])

    def test_duplicate_does_not_add_existing_contact(self):
        self.connect()
        self.create_status = 400
        result = self.send(self.new_chat()).json()["result"]
        self.assertEqual(result["error"]["reason"], "contact_already_exists")
        self.assertEqual([method for method, _ in self.calls], ["GET", "GET", "POST"])

    def test_add_rejection_reports_partial_result(self):
        self.connect()
        self.member = False
        self.add_status = 403
        result = self.send(self.new_chat()).json()["result"]
        self.assertEqual(result["status"], "failed")
        self.assertEqual(result["contact_id"], 15)
        self.assertEqual(result["error"]["action_id"], "add_contact_to_list")

    def test_missing_email_and_disconnect(self):
        self.connect()
        result = self.send(self.new_chat(), "Ask for an email").json()
        self.assertIn("email", result["answer"])
        self.assertEqual(self.calls, [])
        self.client.post("/api/disconnect").raise_for_status()
        self.assertEqual(self.send(self.new_chat()).status_code, 409)

    def connect_mcp(self, key="synthetic-mcp-key"):
        self.client.post("/api/product", json={"url": "app.brevo.com"}).raise_for_status()
        response = self.client.post("/api/connect/mcp", json={"key": key})
        response.raise_for_status()
        return response.json()

    def test_mcp_only_chat_lists_forms_and_exports_read_evidence(self):
        state = self.connect_mcp()
        self.assertEqual(state["mcp"], "Ready")
        self.assertEqual(state["rest"], "Disconnected")
        self.assertFalse(state["chat_ready"])
        state = self.client.post("/api/connect/model", json={"key": "synthetic-model-key"}).json()
        self.assertTrue(state["chat_ready"])
        catalog = self.client.get("/api/catalog").json()["actions"]
        self.assertEqual([a["id"] for a in catalog if a["available"]], ["list_forms"])
        result = self.send(self.new_chat(), FORMS_EXAMPLE).json()["result"]
        self.assertEqual(result["status"], "verified")
        self.assertEqual(result["forms"], [{"id": "form-id", "name": "Test sign-up form"}])
        self.assertEqual(self.calls, [])
        self.assertEqual(self.mcp_methods, [
            "initialize", "notifications/initialized", "tools/list", "tools/list",
            "initialize", "notifications/initialized", "tools/call",
        ])
        evidence = self.client.get("/api/evidence/mcp").json()
        self.assertEqual(evidence["prompt"], FORMS_EXAMPLE)
        self.assertEqual(evidence["form_count"], 1)
        self.assertNotIn("synthetic-mcp-key", json.dumps(evidence))
        self.assertNotIn("Test sign-up form", json.dumps(evidence))

    def test_mcp_disconnect_and_rejected_key_leave_rest_ready(self):
        self.connect()
        self.assertEqual(self.connect_mcp("rejected-mcp-key")["mcp"], "MCP key rejected")
        self.assertEqual(self.connect_mcp()["mcp"], "Ready")
        state = self.client.post("/api/disconnect/mcp").json()
        self.assertEqual(state["mcp"], "Disconnected")
        self.assertEqual(state["rest"], "Ready")
        calls = list(self.mcp_methods)
        self.assertIn("Connect Brevo MCP", self.send(self.new_chat(), FORMS_EXAMPLE).json()["answer"])
        self.assertEqual(self.mcp_methods, calls)
        self.assertEqual(self.send(self.new_chat()).json()["result"]["status"], "verified")

    def test_mcp_validates_arguments_before_a_provider_call(self):
        self.connect()
        self.connect_mcp()
        calls = list(self.mcp_methods)
        for prompt in ("List forms with invalid limit", "List forms with unknown field"):
            result = self.send(self.new_chat(), prompt).json()["result"]
            self.assertEqual(result["error"]["reason"], "invalid_mcp_arguments")
        self.assertEqual(self.mcp_methods, calls)

    def test_unadvertised_mcp_tool_is_unavailable(self):
        self.mcp_has_forms = False
        self.assertEqual(self.connect_mcp()["mcp"], "Forms tool not advertised")
        self.assertNotIn("tools/call", self.mcp_methods)

    def test_openapi_failure_does_not_block_mcp_discovery(self):
        self.openapi = None
        self.connect_mcp()
        self.mcp_methods.clear()
        self.client.post("/api/discover").raise_for_status()
        end = monotonic() + 3
        while monotonic() < end:
            state = self.client.get("/api/state").json()
            if state["stages"][0]["status"] == "failed" and len(self.mcp_methods) == 4:
                break
            sleep(0.02)
        self.assertEqual(self.mcp_methods, ["initialize", "notifications/initialized", "tools/list", "tools/list"])
        self.assertEqual(state["mcp"], "Ready")
        self.assertTrue(state["catalog_source"].startswith("Bundled snapshot"))

    def wait_for_discovery(self):
        end = monotonic() + 3
        while monotonic() < end:
            state = self.client.get("/api/state").json()
            if state["stages"][0]["status"] not in {"running", "idle"} and state["stages"][3]["status"] != "running":
                return state
            sleep(0.02)
        self.fail("Discovery did not finish")

    def test_catalog_starts_empty_until_discovery(self):
        state = self.connect(discover=False)
        self.assertEqual(state["action_count"], 0)
        self.assertFalse(state["catalog_ready"])
        self.assertFalse(state["chat_ready"])
        self.assertEqual(state["rest"], "Ready")
        self.assertEqual([stage["status"] for stage in state["stages"]], ["idle"] * 4)
        self.assertEqual(self.client.get("/api/catalog").json()["actions"], [])

    def test_discovery_imports_every_documented_operation(self):
        self.openapi = fake_openapi([("delete", "/contacts/{identifier}", "204")])
        state = self.connect()
        stages = {stage["id"]: stage for stage in state["stages"]}
        self.assertEqual(stages["import"]["status"], "done")
        self.assertIn("9 operations imported", stages["import"]["detail"])
        self.assertEqual(stages["validate"]["status"], "done")
        self.assertEqual(stages["capture"]["status"], "done")
        self.assertEqual(state["catalog_source"], "Official Brevo OpenAPI")
        self.assertEqual(state["action_count"], 11)
        catalog = self.client.get("/api/catalog").json()["actions"]
        extra = next(action for action in catalog if action["id"] == "op8")
        self.assertFalse(extra["chat_workflow"])
        self.assertFalse(extra["available"])
        self.assertEqual(self.send(self.new_chat()).json()["result"]["status"], "verified")

    def test_product_lists_auth_methods_and_catalog_exports_with_both(self):
        self.assertEqual(self.client.get("/api/state").json()["auth_methods"], [])
        self.assertEqual(self.client.get("/api/catalog/export").status_code, 404)
        state = self.connect()
        self.assertEqual([m["id"] for m in state["auth_methods"]], ["rest", "mcp", "browser"])
        self.assertTrue(all(m["detected"] for m in state["auth_methods"]))
        self.assertEqual(state["product_name"], "Brevo")
        catalog = self.client.get("/api/catalog").json()["actions"]
        forms = next(action for action in catalog if action["id"] == "list_forms")
        self.assertEqual(forms["visibility"], "both")
        self.assertEqual(forms["private_route"]["path"], "/forms-api/forms")
        self.send(self.new_chat())
        export = self.client.get("/api/catalog/export")
        self.assertIn("attachment", export.headers["content-disposition"])
        summary = export.json()["summary"]
        self.assertEqual(summary["by_visibility"], {"public": 8, "private": 1, "both": 1})
        self.assertIn("create_contact", summary["fresh_chat_verified"])
        self.assertNotIn("synthetic-", export.text)

    def test_auth_methods_are_detected_from_live_signals(self):
        state = self.client.post("/api/product", json={"url": "https://www.brevo.com"}).json()
        methods = {m["id"]: m for m in state["auth_methods"]}
        self.assertEqual(methods["rest"]["label"], "API key (header api-key)")
        self.assertIn("also declared: partner-key", methods["rest"]["evidence"])
        self.assertIn("Bearer challenge", methods["mcp"]["evidence"])
        self.assertIn("password form", methods["browser"]["evidence"])
        self.assertEqual(self.mcp_auth_attempts, 0)

    def test_unconfirmed_methods_stay_listed_with_the_reason(self):
        self.openapi = None
        self.sign_in_page = "<p>Maintenance</p>"
        methods = {m["id"]: m for m in self.client.post("/api/product", json={"url": "brevo.com"}).json()["auth_methods"]}
        self.assertEqual([methods[i]["detected"] for i in ("rest", "mcp", "browser")], [False, True, False])
        self.assertIn("Could not read the OpenAPI", methods["rest"]["evidence"])
        self.assertIn("without a password form", methods["browser"]["evidence"])

    def test_unknown_product_names_the_supported_profiles(self):
        response = self.client.post("/api/product", json={"url": "https://example.com"})
        self.assertEqual(response.status_code, 400)
        self.assertIn("Supported: Brevo", response.json()["detail"])

    def test_failed_import_falls_back_to_the_labeled_snapshot(self):
        self.openapi = None
        state = self.connect()
        stages = {stage["id"]: stage for stage in state["stages"]}
        self.assertEqual(stages["import"]["status"], "failed")
        self.assertIn("bundled snapshot", stages["import"]["detail"])
        self.assertEqual(stages["validate"]["status"], "done")
        self.assertTrue(state["catalog_source"].startswith("Bundled snapshot"))
        self.assertEqual(self.client.get("/api/evidence/script").json()["status"], "verified")

    def test_fresh_chat_creates_private_form_through_session(self):
        self.connect()
        state = self.open_browser()
        self.assertTrue(state["chat_ready"])
        self.assertEqual(state["stages"][1]["status"], "done")
        prompt = "Create a sign-up form named monarch-chat-1."
        result = self.send(self.new_chat(), prompt).json()["result"]
        self.assertEqual(result["status"], "verified")
        self.assertEqual(self.form_requests, ["GET", "POST", "GET"])
        self.assertEqual([step["action_id"] for step in result["steps"]],
                         ["list_signup_forms_session", "create_signup_form", "list_signup_forms_session"])
        evidence = self.client.get("/api/evidence/private").json()
        self.assertEqual(evidence["form"]["name"], "monarch-chat-1")
        self.assertFalse(evidence["ui_automation"])
        self.assertNotIn("synthetic-", json.dumps(evidence))
        catalog = self.client.get("/api/catalog").json()["actions"]
        private = next(action for action in catalog if action["id"] == "create_signup_form")
        self.assertTrue(private["available"])
        self.assertTrue(private["fresh_chat_verified"])

    def test_private_form_never_writes_a_duplicate_name(self):
        self.connect()
        self.open_browser()
        result = self.send(self.new_chat(), "Create a sign-up form named Existing form.").json()["result"]
        self.assertEqual(result["status"], "failed")
        self.assertEqual(result["error"]["reason"], "form_name_already_exists")
        self.assertNotIn("POST", self.form_requests)

    def test_private_form_rejection_and_missing_read(self):
        self.connect()
        self.open_browser()
        self.form_write_status = 403
        result = self.send(self.new_chat(), "Create a sign-up form named rejected.").json()["result"]
        self.assertEqual(result["status"], "failed")
        self.form_write_status = 201
        self.form_listed_after_write = False
        result = self.send(self.new_chat(), "Create a sign-up form named unlisted.").json()["result"]
        self.assertEqual(result["status"], "unverified")
        self.assertTrue(result["form_id"])
        self.assertEqual(self.client.get("/api/evidence/private").status_code, 404)

    def test_private_tool_needs_the_browser_session(self):
        self.connect()
        answer = self.send(self.new_chat(), "Create a sign-up form named closed.").json()
        self.assertIsNone(answer["result"])
        self.open_browser()
        self.client.post("/api/disconnect").raise_for_status()
        end = monotonic() + 3
        while monotonic() < end and self.client.get("/api/state").json()["private"] != "Not connected":
            sleep(0.01)
        self.assertEqual(self.client.get("/api/state").json()["private"], "Not connected")

    CAMPAIGN = "Create a draft email campaign named Monarch draft with subject Hello."

    def test_fresh_chat_creates_and_verifies_a_draft_campaign(self):
        self.connect()
        self.campaign_reads_before_visible = 1
        result = self.send(self.new_chat(), self.CAMPAIGN).json()["result"]
        self.assertEqual(result["status"], "verified")
        self.assertEqual(result["campaign_id"], 31)
        self.assertEqual(self.calls, [
            ("GET", "/v3/senders"), ("POST", "/v3/emailCampaigns"),
            ("GET", "/v3/emailCampaigns/31"), ("GET", "/v3/emailCampaigns/31"),
        ])
        self.assertFalse(any(path.endswith(("/sendNow", "/sendTest", "/schedule")) for _, path in self.calls))
        evidence = self.client.get("/api/evidence/campaign").json()
        self.assertFalse(evidence["sent"])
        self.assertEqual(evidence["campaign"]["name"], "Monarch draft")
        catalog = {a["id"]: a for a in self.client.get("/api/catalog").json()["actions"]}
        self.assertTrue(catalog["create_email_campaign"]["fresh_chat_verified"])

    def test_campaign_sender_ambiguity_and_rejections(self):
        self.connect()
        self.senders = [
            {"id": 1, "email": "a@example.com", "active": True},
            {"id": 2, "email": "b@example.com", "active": True},
            {"id": 3, "email": "c@example.com", "active": False},
        ]
        chat = self.new_chat()
        result = self.send(chat, self.CAMPAIGN).json()["result"]
        self.assertEqual(result["status"], "needs_clarification")
        self.assertEqual([s["id"] for s in result["senders"]], [1, 2])
        self.assertNotIn("POST", [method for method, _ in self.calls])
        self.assertEqual(self.send(self.new_chat(), self.CAMPAIGN + " sender 2").json()["result"]["status"], "failed")
        self.assertEqual(self.send(chat, self.CAMPAIGN + " sender 2").json()["result"]["sender_id"], 2)
        self.senders = [{"id": 3, "email": "c@example.com", "active": False}]
        result = self.send(self.new_chat(), self.CAMPAIGN).json()["result"]
        self.assertEqual(result["error"]["reason"], "no_active_sender")
        self.senders = [{"id": 1, "email": "a@example.com", "active": True}]
        self.campaign_create_status = 400
        self.assertEqual(self.send(self.new_chat(), self.CAMPAIGN).json()["result"]["status"], "failed")
        self.campaign_create_status = 201
        self.campaign_reads_before_visible = 10
        result = self.send(self.new_chat(), self.CAMPAIGN).json()["result"]
        self.assertEqual(result["status"], "unverified")
        self.assertEqual(result["campaign_id"], 31)

    def test_mcp_distinguishes_empty_list_from_tool_and_protocol_errors(self):
        self.connect()
        self.connect_mcp()
        self.mcp_error = True
        result = self.send(self.new_chat(), FORMS_EXAMPLE).json()["result"]
        self.assertEqual(result["error"]["reason"], "mcp_tool_error")
        self.assertEqual(self.client.get("/api/evidence/mcp").status_code, 404)
        self.mcp_error = False
        self.mcp_protocol_error = True
        result = self.send(self.new_chat(), FORMS_EXAMPLE).json()["result"]
        self.assertEqual(result["error"]["reason"], "mcp_protocol_error")
        self.mcp_protocol_error = False
        self.mcp_rows = []
        result = self.send(self.new_chat(), FORMS_EXAMPLE).json()["result"]
        self.assertEqual(result["status"], "verified")
        self.assertEqual(result["forms"], [])

    def connect_reads(self):
        self.openapi = fake_openapi(READ_OPERATIONS)
        self.connect()

    def action_id(self, path, method="GET"):
        actions = self.client.get("/api/catalog").json()["actions"]
        return next(a["id"] for a in actions if a.get("path") == path and a.get("method") == method)

    def test_fresh_chat_finds_and_verifies_an_unregistered_read(self):
        self.connect_reads()
        account = self.action_id("/account")
        turn = self.send(self.new_chat(), "Catalog read: account plan credits | first | {}").json()
        result = turn["result"]
        self.assertEqual((result["tool"], result["action_id"], result["status"]), ("run_read_action", account, "verified"))
        self.assertEqual(result["searches"][0]["candidates"][0], account)
        self.assertEqual(result["data"]["plan"][0]["type"], "free")
        self.assertEqual(self.calls, [("GET", "/v3/account")])
        entry = next(a for a in self.client.get("/api/catalog").json()["actions"] if a["id"] == account)
        self.assertTrue(entry["chat_read"] and entry["available"] and entry["fresh_chat_verified"])
        self.assertEqual(entry["chat_read_attempt"]["status"], "verified")
        summary = self.client.get("/api/catalog/export").json()["summary"]
        self.assertIn(account, summary["fresh_chat_verified"])
        self.assertIn(account, summary["executable_by_chat"])
        self.assertEqual(summary["chat_reads"]["by_outcome"]["verified"], [account])

    def test_path_id_read_and_later_turns_do_not_mark_replay(self):
        self.connect_reads()
        list_read = self.action_id("/contacts/lists/{listId}")
        chat = self.new_chat()
        self.send(chat, "Ask for an email").raise_for_status()
        result = self.send(chat, f'Catalog read: list details | {list_read} | {{"listId": 8}}').json()["result"]
        self.assertEqual(result["status"], "verified")
        self.assertEqual(self.calls, [("GET", "/v3/contacts/lists/8")])
        entry = next(a for a in self.client.get("/api/catalog").json()["actions"] if a["id"] == list_read)
        self.assertFalse(entry["fresh_chat_verified"])
        self.assertFalse(entry["chat_read_attempt"]["fresh_chat"])

    def test_plan_gate_is_recorded_as_failed_with_its_reason(self):
        self.connect_reads()
        orders = self.action_id("/ecommerce/orders")
        turn = self.send(self.new_chat(), f"Catalog read: orders | {orders} | {{}}").json()
        self.assertEqual(turn["result"]["error"]["reason"], "plan_or_permission_required")
        self.assertIn("plan", turn["answer"])
        entry = next(a for a in self.client.get("/api/catalog").json()["actions"] if a["id"] == orders)
        self.assertFalse(entry["fresh_chat_verified"])
        self.assertEqual(entry["chat_read_attempt"]["http_status"], 403)
        summary = self.client.get("/api/catalog/export").json()["summary"]
        self.assertEqual(summary["chat_reads"]["plan_or_permission_required"], [orders])

    def test_read_tool_refuses_writes_and_invalid_parameters_without_calling_brevo(self):
        self.connect_reads()
        delete = self.action_id("/contacts/lists/{listId}", "DELETE")
        list_read = self.action_id("/contacts/lists/{listId}")
        for prompt, reason in [
            (f'Catalog read: delete list | {delete} | {{"listId": 8}}', "not_from_search"),
            ('Catalog read: list | invented_action | {}', "not_from_search"),
            (f'Catalog read: list details | {list_read} | {{}}', "invalid_parameters"),
            (f'Catalog read: list details | {list_read} | {{"listId": "eight"}}', "invalid_parameters"),
        ]:
            with self.subTest(prompt=prompt):
                result = self.send(self.new_chat(), prompt).json()["result"]
                self.assertEqual((result["status"], result["error"]["reason"]), ("failed", reason))
        self.assertEqual(self.calls, [])
        self.assertEqual(self.client.get("/api/catalog/export").json()["summary"]["chat_reads"]["attempted"], 0)

    def test_search_loop_is_bounded(self):
        self.connect_reads()
        turn = self.send(self.new_chat(), "Search forever").json()
        self.assertIsNone(turn["result"])
        self.assertEqual(self.calls, [])

    def test_registered_workflows_still_run(self):
        self.connect_reads()
        self.assertEqual(self.send(self.new_chat()).json()["result"]["status"], "verified")

    def test_read_tool_is_strict_and_offers_only_searched_actions(self):
        self.connect_reads()
        account = self.action_id("/account")
        self.send(self.new_chat(), "Catalog read: account plan credits | first | {}").raise_for_status()
        tool = FakeModel.last.read_tools[0]
        self.assertTrue(tool["strict"])
        offered = [b["properties"]["action_id"]["enum"][0] for b in tool["parameters"]["properties"]["request"]["anyOf"]]
        self.assertEqual(offered[0], account)
        self.assertTrue(all(i in {a["id"] for a in self.client.get("/api/catalog").json()["actions"]
                                  if a.get("method") == "GET"} for i in offered))

    def test_grounded_answer_is_shown_and_ungrounded_answer_falls_back(self):
        from app.agent import FinalAnswer
        self.connect_reads()
        FakeModel.final_answer = FinalAnswer(
            status="verified", answer="Your plan is free with 300 credits.", cited_values=["free", "300"])
        turn = self.send(self.new_chat(), "Catalog read: account plan credits | first | {}").json()
        self.assertEqual(turn["answer"], "Your plan is free with 300 credits.")
        self.assertEqual(turn["result"]["answer_check"], {"grounded": True})
        for final in (
            FinalAnswer(status="verified", answer="You have 5000 credits.", cited_values=["5000"]),
            FinalAnswer(status="verified", answer="You have 9000 credits.", cited_values=[]),
            FinalAnswer(status="failed", answer="It failed.", cited_values=[]),
            FinalAnswer(status="verified", answer="Owner is boss@example.com.", cited_values=[]),
        ):
            with self.subTest(answer=final.answer):
                FakeModel.final_answer = final
                turn = self.send(self.new_chat(), "Catalog read: account plan credits | first | {}").json()
                self.assertNotEqual(turn["answer"], final.answer)
                self.assertFalse(turn["result"]["answer_check"]["grounded"])

    def test_ids_nobody_supplied_are_refused_without_calling_brevo(self):
        self.connect_reads()
        list_read = self.action_id("/contacts/lists/{listId}")
        chat = self.new_chat()
        turn = self.send(chat, f'Catalog read: newsletter details | {list_read} | {{"listId": GUESS}}').json()
        self.assertEqual(turn["result"]["error"]["reason"], "id_not_seen_in_conversation")
        self.assertEqual(turn["result"]["error"]["details"], ["listId=777"])
        self.assertEqual(self.calls, [])

    def test_a_turn_can_chain_a_listing_and_a_detail_read(self):
        from app.agent import run_turn
        from app.catalog_reads import read_tool, run_read_action, search_catalog, read_actions
        self.connect_reads()
        catalog = {"actions": self.client.get("/api/catalog").json()["actions"], "components": {}}
        lists_id, detail_id = self.action_id("/contacts/lists"), self.action_id("/contacts/lists/{listId}")
        http = httpx.Client(transport=httpx.MockTransport(self.brevo))
        self.addCleanup(http.close)

        class Reads:
            search = staticmethod(lambda q: search_catalog(catalog, q))
            tool = staticmethod(lambda ids: read_tool([read_actions(catalog)[i] for i in ids]))
            path_parameters = staticmethod(lambda i: {p["name"] for p in read_actions(catalog)[i]["parameters"] if p["in"] == "path"})
            run = staticmethod(lambda i, params: run_read_action(http, "synthetic-brevo-key", catalog, i, params))

        script = iter([
            ("search_catalog", {"query": "contact lists"}),
            ("run_read_action", {"request": {"action_id": lists_id, "parameters": {}}}),
            ("search_catalog", {"query": "list details"}),
            ("run_read_action", {"request": {"action_id": detail_id, "parameters": {"listId": 8}}}),
        ])

        class Scripted:
            def decide(self, _messages, _tools):
                step = next(script, None)
                if step is None:
                    return SimpleNamespace(output=[], output_text="done")
                return SimpleNamespace(output=[SimpleNamespace(
                    type="function_call", name=step[0], call_id=step[0], arguments=json.dumps(step[1]))])

            def receive_result(self, *_args):
                return None

        chat = {"messages": []}
        turn = run_turn(Scripted(), None, chat, "How many subscribers does Newsletter have?", catalog_reads=Reads)
        result = turn["result"]
        self.assertEqual((result["action_id"], result["status"]), (detail_id, "verified"))
        self.assertEqual([r["action_id"] for r in result["reads"]], [lists_id, detail_id])
        self.assertEqual(self.calls, [("GET", "/v3/contacts/lists"), ("GET", "/v3/contacts/lists/8")])

    def test_language_detection(self):
        from app.agent import detect_language
        self.assertEqual(detect_language("Quantos inscritos tem a lista Newsletter?"), "Portuguese")
        self.assertEqual(detect_language("Liste minhas listas de contatos"), "Portuguese")
        self.assertEqual(detect_language("Show my SMS campaigns"), "English")
        self.assertEqual(detect_language("¿Cuáles son mis remitentes?"), "Spanish")
        self.assertEqual(detect_language("Newsletter"), "English")

    def test_mcp_connection_retries_a_hanging_server_but_not_a_rejected_key(self):
        self.client.post("/api/product", json={"url": "app.brevo.com"}).raise_for_status()
        self.mcp_hangs = 2
        self.assertEqual(self.client.post("/api/connect/mcp", json={"key": "synthetic-mcp-key"}).json()["mcp"], "Ready")
        self.assertEqual(self.mcp_hangs, 0)
        self.client.post("/api/disconnect/mcp").raise_for_status()
        self.mcp_hangs = 6  # three resends of initialize in each of the two sessions
        state = self.client.post("/api/connect/mcp", json={"key": "synthetic-mcp-key"}).json()
        self.assertEqual(state["mcp"], "Could not reach Brevo MCP")
        state = self.client.post("/api/connect/mcp", json={"key": "wrong-key"}).json()
        self.assertEqual((state["mcp"], self.mcp_auth_attempts), ("MCP key rejected", 1))

    def test_forms_read_retries_a_hanging_server(self):
        self.client.post("/api/product", json={"url": "app.brevo.com"}).raise_for_status()
        self.client.post("/api/connect/model", json={"key": "synthetic-model-key"}).raise_for_status()
        self.client.post("/api/connect/mcp", json={"key": "synthetic-mcp-key"}).raise_for_status()
        self.mcp_hangs = 4  # absorbed by resends, then by a second session
        result = self.send(self.new_chat(), FORMS_EXAMPLE).json()["result"]
        self.assertEqual(result["status"], "verified")
        self.assertEqual((result["steps"][0]["attempts"], self.mcp_hangs), (2, 0))


    def connect_writes(self):
        self.openapi = fake_openapi(WRITE_OPERATIONS)
        self.connect()

    def confirm(self, chat, result, approve=True):
        return self.client.post(f"/api/chats/{chat}/confirm", json={
            "confirmation_id": result["confirmation_id"], "approve": approve,
        })

    def test_fresh_chat_proposes_a_write_and_sends_it_only_after_confirmation(self):
        self.connect_writes()
        create = self.action_id("/contacts/folders", "POST")
        chat = self.new_chat()
        turn = self.send(chat, 'Catalog write: create folder | first | {} | {"name": "Monarch"}').json()
        result = turn["result"]
        self.assertEqual((result["tool"], result["action_id"], result["status"]), ("run_write_action", create, "needs_confirmation"))
        self.assertEqual(result["body"], {"name": "Monarch"})
        self.assertIn("Nothing has been sent", turn["answer"])
        self.assertEqual(self.calls, [])
        confirmed = self.confirm(chat, result).json()
        self.assertEqual(confirmed["result"]["status"], "verified")
        self.assertEqual(self.calls, [("POST", "/v3/contacts/folders"), ("GET", "/v3/contacts/folders/42")])
        self.assertEqual(self.confirm(chat, result).status_code, 409)
        entry = next(a for a in self.client.get("/api/catalog").json()["actions"] if a["id"] == create)
        self.assertTrue(entry["chat_write"] and entry["fresh_chat_verified"])
        self.assertEqual(entry["chat_write_attempt"]["status"], "verified")
        summary = self.client.get("/api/catalog/export").json()["summary"]
        self.assertIn(create, summary["fresh_chat_verified"])
        self.assertEqual(summary["chat_writes"]["by_outcome"]["verified"], [create])

    def test_cancel_and_a_new_turn_drop_the_proposal_without_sending(self):
        self.connect_writes()
        chat = self.new_chat()
        result = self.send(chat, 'Catalog write: create folder | first | {} | {"name": "Monarch"}').json()["result"]
        cancelled = self.confirm(chat, result, approve=False).json()
        self.assertEqual(cancelled["result"]["status"], "cancelled")
        result = self.send(chat, 'Catalog write: create folder | first | {} | {"name": "Again"}').json()["result"]
        self.send(chat, "Ask for an email").raise_for_status()
        self.assertEqual(self.confirm(chat, result).status_code, 409)
        self.assertEqual(self.calls, [])

    def test_unseen_ids_denied_routes_and_bad_bodies_are_refused_before_brevo(self):
        self.connect_writes()
        update = self.action_id("/contacts/folders/{folderId}", "PUT")
        doi = self.action_id("/contacts/doubleOptinConfirmation", "POST")
        for prompt, reason in [
            (f'Catalog write: update folder | {update} | {{"folderId": GUESS}} | {{"name": "x"}}', "id_not_seen_in_conversation"),
            (f'Catalog write: double opt-in contact | {doi} | {{}} | {{"name": "x"}}', "not_from_search"),
            ('Catalog write: create folder | first | {} | {"title": 5}', "invalid_body"),
        ]:
            with self.subTest(prompt=prompt):
                result = self.send(self.new_chat(), prompt).json()["result"]
                self.assertEqual((result["status"], result["error"]["reason"]), ("failed", reason))
        self.assertEqual(self.calls, [])

    def test_a_later_turn_write_is_recorded_but_not_marked_as_a_replay(self):
        self.connect_writes()
        create = self.action_id("/contacts/folders", "POST")
        chat = self.new_chat()
        self.send(chat, "Ask for an email").raise_for_status()
        result = self.send(chat, 'Catalog write: create folder | first | {} | {"name": "Monarch"}').json()["result"]
        self.assertEqual(self.confirm(chat, result).json()["result"]["status"], "verified")
        entry = next(a for a in self.client.get("/api/catalog").json()["actions"] if a["id"] == create)
        self.assertFalse(entry["fresh_chat_verified"])
        self.assertFalse(entry["chat_write_attempt"]["fresh_chat"])

    def test_a_write_whose_read_differs_is_unverified(self):
        self.connect_writes()
        self.folder_read_differs = True
        chat = self.new_chat()
        result = self.send(chat, 'Catalog write: create folder | first | {} | {"name": "Monarch"}').json()["result"]
        confirmed = self.confirm(chat, result).json()
        self.assertEqual(confirmed["result"]["status"], "unverified")
        self.assertEqual(confirmed["result"]["verification"]["fields_different"], ["name"])

class ProductProfileTest(TestCase):
    """A second product needs only a profile: identification and detection run unchanged."""

    PROFILE = {
        "name": "Acme Mail", "hosts": ["app.acme.test"],
        "openapi_url": "https://api.acme.test/openapi.json", "mcp_url": "https://mcp.acme.test/mcp",
        "sign_in_url": "https://app.acme.test/login",
        "credentials": {
            "rest": {"scheme": "bearerAuth", "unlocks": "REST", "where": "Settings → Tokens"},
            "mcp": {"unlocks": "MCP", "where": "Settings → MCP"},
            "browser": {"unlocks": "Private", "where": "Sign in"},
        },
    }

    @staticmethod
    def acme(request):
        if request.url.host == "api.acme.test":
            return httpx.Response(200, json={"openapi": "3.1.0", "paths": {}, "components": {"securitySchemes": {
                "bearerAuth": {"type": "http", "scheme": "bearer"},
            }}})
        if request.url.host == "mcp.acme.test":
            return httpx.Response(404)
        return httpx.Response(200, text='<input type="password">')

    def test_a_new_profile_is_identified_and_probed_without_code_changes(self):
        with TemporaryDirectory() as runtime:
            app = create_app(lambda: httpx.Client(transport=httpx.MockTransport(self.acme)), FakeModel,
                             Path(runtime), profiles=[self.PROFILE])
            with TestClient(app) as client:
                client.get("/")
                state = client.post("/api/product", json={"url": "https://app.acme.test/dashboard"}).json()
        methods = {m["id"]: m for m in state["auth_methods"]}
        self.assertEqual(state["product_name"], "Acme Mail")
        self.assertEqual(methods["rest"]["label"], "API key (bearer)")
        self.assertEqual([methods[i]["detected"] for i in ("rest", "mcp", "browser")], [True, False, True])
