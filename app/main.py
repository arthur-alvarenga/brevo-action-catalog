"""Local reviewer application for Brevo action discovery and public chat."""

from copy import deepcopy
from dataclasses import dataclass, field
import json
import os
from pathlib import Path
import re
from secrets import token_urlsafe
from concurrent.futures import CancelledError, Future, TimeoutError as FutureTimeout
from queue import Empty, Queue
from threading import Event, Lock, Thread
from time import monotonic

import httpx
import yaml
from fastapi import FastAPI, HTTPException, Request, Response
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from openai import APIStatusError, OpenAIError
from pydantic import BaseModel, Field, SecretStr, ValidationError
from starlette.middleware.trustedhost import TrustedHostMiddleware

from app.agent import Model, TOOL_NAME, run_turn, summarize_write
from app.catalog_reads import READ_TOOL_NAME, read_actions, read_tool, run_read_action, search_catalog
from app.catalog_writes import (
    WRITE_TOOL_NAME, execute_write, prepare_write, propose_tool, search_writes, write_actions,
)
from app.discovery import TEST_FORM_NAME, append_private_action, classify_both, import_public_catalog, observe_forms
from app.mcp import ACTION as FORMS_ACTION, EXAMPLE as FORMS_EXAMPLE, MCPError, execute_list_forms, with_mcp
from scripts.build_public_catalog import OPENAPI_URL
from app.campaign import EXAMPLE as CAMPAIGN_EXAMPLE, TOOL_NAME as CAMPAIGN_ACTION
from app.private import (
    ACTION as PRIVATE_ACTION, EXAMPLE as PRIVATE_EXAMPLE, FormArguments, captured_route, execute_create_form,
)
from app.product import detect_auth_methods, https_host, identify, load_profiles
from app.public import ROUTES, BrevoClient, public_routes
from scripts.check_public_workflow import UnexpectedResponse

ROOT = Path(__file__).resolve().parent.parent
COOKIE = "brevo_session"
SESSION_TTL = 3600
EXAMPLE = "Create a contact for Eduardo (eduardo@example.com) and add him to the Newsletter list."
DEMO_EMAIL = re.compile(r"eduardo(?:-[a-z0-9]{1,24})?@example\.com")
APP_DIR = ROOT / "app"


class ProductInput(BaseModel):
    url: str = Field(min_length=1, max_length=512)


class KeyInput(BaseModel):
    key: SecretStr


class ChatInput(BaseModel):
    message: str = Field(min_length=1, max_length=3000)


class ConfirmInput(BaseModel):
    confirmation_id: str = Field(min_length=1, max_length=64)
    approve: bool


@dataclass
class Session:
    id: str
    catalog: dict
    seen: float = field(default_factory=monotonic)
    lock: Lock = field(default_factory=Lock)
    browser_stop: Event = field(default_factory=Event)
    product: str | None = None
    product_name: str | None = None
    auth_methods: list = field(default_factory=list)
    rest: str = "Disconnected"
    brevo_key: str | None = None
    mcp: str = "Disconnected"
    mcp_key: str | None = None
    mcp_discovery: str = "Bundled MCP contract"
    model: str = "Disconnected"
    model_key: str | None = None
    browser: str = "Not started"
    private: str = "Not connected"
    private_jobs: Queue | None = None
    private_demo: dict | None = None
    campaign_demo: dict | None = None
    importing: bool = False
    watching: bool = False
    discovery: str = "Not started"
    catalog_source: str = "Start discovery to build the catalog"
    chats: dict = field(default_factory=dict)
    verified_actions: set = field(default_factory=set)
    # Latest chat read per catalog action: status, reason and whether it ran in a fresh chat.
    read_attempts: dict = field(default_factory=dict)
    # Latest confirmed chat write per catalog action, recorded the same way.
    write_attempts: dict = field(default_factory=dict)
    capture_source: str = "none"
    stages: dict = field(default_factory=lambda: {
        "import": {"status": "idle", "detail": "Start discovery to import every documented operation."},
        "validate": {"status": "idle", "detail": "Waiting for the import."},
    })
    demo: dict | None = None
    mcp_demo: dict | None = None

    def rest_ready(self):
        return bool(self.brevo_key and ROUTES.keys() <= public_routes(self.catalog).keys())

    def private_route(self):
        if self.private == "Ready" and self.private_jobs is not None:
            return captured_route(self.catalog)

    def mcp_entry(self):
        if self.mcp_key:
            return next((entry for entry in self.catalog["actions"] if entry["id"] == FORMS_ACTION), None)

    def capture_stage(self):
        if self.private == "Ready":
            return {"status": "done", "detail": "Signed-in session ready. A fresh chat can create a sign-up form programmatically."}
        if self.private == "Programmatic read rejected":
            return {"status": "failed", "detail": "Signed in, but Brevo rejected the programmatic forms read."}
        if self.capture_source == "session":
            return {"status": "done", "detail": f"{TEST_FORM_NAME} captured in this session and confirmed by a listing read."}
        if self.capture_source == "saved" and self.browser in {"Not started", "Browser closed"}:
            return {"status": "done", "detail": (
                f"Loaded the verified capture saved in evidence/playwright-form-creation.json. "
                "Open Brevo sign-in to capture it again in this session."
            )}
        detail = {
            "Not started": "Open Brevo sign-in and create the test form to capture a private action.",
            "Capture could not be saved": "The capture could not be saved.",
            "Could not open Chromium": "Chromium could not open.",
        }.get(self.browser, self.browser)
        status = "failed" if self.browser in {"Capture could not be saved", "Could not open Chromium"} else (
            "idle" if self.browser in {"Not started", "Browser closed"} else "running"
        )
        return {"status": status, "detail": detail}

    def mcp_stage(self):
        if not self.mcp_key:
            if any(action["id"] == FORMS_ACTION for action in self.catalog["actions"]):
                return {"status": "done", "detail": "Forms tool contract from the saved MCP control. Connect MCP to import it live."}
            return {"status": "idle", "detail": "Connect MCP or start discovery to add the forms tool."}
        if self.mcp_discovery.startswith("Discovering"):
            return {"status": "running", "detail": self.mcp_discovery}
        if self.mcp_discovery == "Forms tool imported from Brevo MCP":
            return {"status": "done", "detail": self.mcp_discovery}
        return {"status": "failed", "detail": self.mcp_discovery}

    def state(self, model_name):
        return {
            "auth_methods": self.auth_methods,
            "stages": [
                {"id": "import", "label": "Import public contracts", **self.stages["import"]},
                {"id": "capture", "label": "Observe a signed-in action", **self.capture_stage()},
                {"id": "mcp", "label": "Discover the MCP read", **self.mcp_stage()},
                {"id": "validate", "label": "Validate and save", **self.stages["validate"]},
            ],
            "action_count": len(self.catalog["actions"]),
            "catalog_ready": ROUTES.keys() <= public_routes(self.catalog).keys(),
            "product": self.product, "product_name": self.product_name, "rest": self.rest, "mcp": self.mcp, "model": self.model,
            "model_name": model_name, "browser": self.browser, "discovery": self.discovery,
            "catalog_source": self.catalog_source, "demo_available": self.demo is not None,
            "mcp_discovery": self.mcp_discovery, "mcp_demo_available": self.mcp_demo is not None,
            "private": self.private, "private_demo_available": self.private_demo is not None,
            "private_example": PRIVATE_EXAMPLE,
            "campaign_example": CAMPAIGN_EXAMPLE, "campaign_demo_available": self.campaign_demo is not None,
            "chat_ready": bool(self.model_key and (self.rest_ready() or self.mcp_entry() or self.private_route())),
        }


def load_json(path):
    return json.loads(path.read_text())


def default_http():
    return httpx.Client(timeout=12, follow_redirects=False)


PRIVATE_TIMEOUT = 90


def create_app(
    http_factory=default_http, model_factory=Model, runtime=None, browser_runner=observe_forms, profiles=None,
):
    app = FastAPI(title="Brevo action catalog")
    app.add_middleware(TrustedHostMiddleware, allowed_hosts=["localhost", "127.0.0.1", "[::1]", "testserver"])
    app.mount("/static", StaticFiles(directory=APP_DIR / "static"), name="static")
    templates = Jinja2Templates(directory=APP_DIR / "templates")
    model_name = os.getenv("OPENAI_MODEL", "gpt-5.4-mini")
    # Used only as the offline fallback during discovery and to check a REST key at connection time.
    snapshot = load_json(ROOT / "catalog/brevo.json")
    scripted = load_json(ROOT / "evidence/public-brief-example.json")
    control = load_json(ROOT / "evidence/form-creation-control.json")
    saved_capture = load_json(ROOT / "evidence/playwright-form-creation.json")
    runtime = Path(runtime) if runtime else ROOT / ".runtime"
    sessions = {}
    sessions_lock = Lock()
    profiles = load_profiles() if profiles is None else profiles

    def persist_catalog(session):
        runtime.mkdir(mode=0o700, parents=True, exist_ok=True)
        path = runtime / f"catalog-{session.id}.json"
        staging = path.with_suffix(".tmp")
        staging.write_text(json.dumps(session.catalog, indent=2) + "\n")
        staging.replace(path)

    def update_mcp_entry(session, entry):
        previous = session.catalog["actions"]
        session.catalog["actions"] = [action for action in previous if action["id"] != FORMS_ACTION] + [entry]
        try:
            persist_catalog(session)
        except OSError:
            session.catalog["actions"] = previous
            raise

    def start_session():
        session = Session(token_urlsafe(24), {"sources": {}, "actions": [], "components": {}})
        with sessions_lock:
            sessions[session.id] = session
        return session

    def find_session(request, *, required=True):
        now = monotonic()
        with sessions_lock:
            expired = [key for key, session in sessions.items() if now - session.seen > SESSION_TTL]
            for key in expired:
                old = sessions.pop(key)
                old.browser_stop.set()
                (runtime / f"catalog-{key}.json").unlink(missing_ok=True)
            session = sessions.get(request.cookies.get(COOKIE))
            if session:
                session.seen = now
        if not session and required:
            raise HTTPException(401, "Reload the local app to start a new session.")
        return session

    def require_product(session):
        if session.product is None:
            raise HTTPException(409, "Identify your Brevo account URL first.")

    def text_key(value):
        key = value.key.get_secret_value().strip()
        if not key or len(key) > 4096 or not key.isascii() or any(ord(char) < 33 for char in key):
            raise HTTPException(400, "Enter a valid API key.")
        return key

    @app.middleware("http")
    async def local_posts(request, call_next):
        if request.method == "POST":
            origin = request.headers.get("origin")
            if origin and origin != str(request.base_url).rstrip("/"):
                return JSONResponse({"detail": "Open the app directly on localhost."}, status_code=403)
        response = await call_next(request)
        response.headers["Cache-Control"] = "no-store"
        return response

    @app.exception_handler(RequestValidationError)
    async def invalid_request(_request, _error):
        return JSONResponse({"detail": "Check the submitted fields."}, status_code=422)

    @app.get("/")
    def index(request: Request):
        session = find_session(request, required=False) or start_session()
        response = templates.TemplateResponse(request, "index.html", {
            "example": EXAMPLE, "form_name": TEST_FORM_NAME, "forms_example": FORMS_EXAMPLE,
        })
        response.set_cookie(COOKIE, session.id, httponly=True, samesite="strict", max_age=SESSION_TTL)
        return response

    @app.get("/api/state")
    def state(request: Request):
        session = find_session(request)
        with session.lock:
            return session.state(model_name)

    @app.post("/api/product")
    def select_product(request: Request, body: ProductInput):
        session = find_session(request)
        host = https_host(body.url)
        if not host:
            raise HTTPException(400, "Enter an HTTPS URL.")
        profile = identify(host, profiles)
        if not profile:
            supported = ", ".join(p["name"] for p in profiles)
            raise HTTPException(400, f"No product profile matches {host}. Supported: {supported}. Add one in products/.")
        # Detection runs before taking the lock: it makes up to three network requests.
        with http_factory() as http:
            methods = detect_auth_methods(http, profile)
        with session.lock:
            session.product, session.product_name, session.auth_methods = host, profile["name"], methods
            return session.state(model_name)

    @app.post("/api/connect/brevo")
    def connect_brevo(request: Request, body: KeyInput):
        session = find_session(request)
        key = text_key(body)
        with session.lock, http_factory() as http:
            require_product(session)
            session.brevo_key = None
            session.chats.clear()
            session.verified_actions.difference_update(ROUTES)
            session.demo = session.campaign_demo = None
            try:
                # A connection check, not a catalog execution: it works before discovery.
                client = BrevoClient(http, key, snapshot)
                attributes = client.call("get_contact_attributes", 200).get("attributes")
                if not isinstance(attributes, list):
                    raise UnexpectedResponse("get_contact_attributes", "invalid_response_shape")
            except UnexpectedResponse as error:
                session.rest = {
                    401: "Key rejected",
                    403: "Access to contact attributes denied",
                }.get(error.http_status, "Could not validate the Brevo connection")
            else:
                session.brevo_key = key
                session.rest = "Ready"
            return session.state(model_name)

    def clear_mcp(session):
        session.mcp_key = None
        session.mcp = "Disconnected"
        session.mcp_discovery = "Catalog contract only. Connect MCP to refresh."
        session.mcp_demo = None
        session.verified_actions.discard(FORMS_ACTION)

    def mcp_error_status(error):
        return {
            "mcp_forms_tool_unavailable": "Forms tool not advertised",
            "invalid_mcp_input_schema": "Invalid forms tool schema",
            "mcp_connection_error": "Could not reach Brevo MCP",
        }.get(error.reason) or {
            401: "MCP key rejected",
            403: "MCP access denied",
        }.get(error.http_status, "Could not validate the MCP connection")

    @app.post("/api/connect/mcp")
    def connect_mcp(request: Request, body: KeyInput):
        session = find_session(request)
        key = text_key(body)
        with session.lock, http_factory() as http:
            require_product(session)
            clear_mcp(session)
            try:
                entry = with_mcp(http, key, lambda mcp: mcp.discover())
                update_mcp_entry(session, entry)
            except MCPError as error:
                session.mcp = mcp_error_status(error)
            except OSError:
                session.mcp = "Could not save the MCP contract"
            else:
                session.mcp_key = key
                session.mcp = "Ready"
                session.mcp_discovery = "Forms tool imported from Brevo MCP"
            return session.state(model_name)

    @app.post("/api/disconnect/mcp")
    def disconnect_mcp(request: Request):
        session = find_session(request)
        with session.lock:
            clear_mcp(session)
            return session.state(model_name)

    @app.post("/api/connect/model")
    def connect_model(request: Request, body: KeyInput):
        session = find_session(request)
        key = text_key(body)
        with session.lock:
            session.model_key = None
            session.chats.clear()
            model = model_factory(key, model_name)
            try:
                if model.check():
                    session.model_key = key
                    session.model = "Ready"
                else:
                    session.model = "Model did not complete the tool check"
            except APIStatusError as error:
                session.model = {
                    401: "Model key rejected", 403: "Model access denied", 404: "Configured model unavailable",
                    429: "Model quota or rate limit reached",
                }.get(error.status_code, "Could not validate the model connection")
            except OpenAIError:
                session.model = "Could not reach the model provider"
            finally:
                model.close()
            return session.state(model_name)

    @app.post("/api/disconnect")
    def disconnect(request: Request):
        session = find_session(request)
        with session.lock:
            clear_mcp(session)
            session.brevo_key = session.model_key = None
            session.rest = session.model = "Disconnected"
            session.chats.clear()
            session.verified_actions.clear()
            session.read_attempts.clear()
            session.write_attempts.clear()
            session.demo = session.private_demo = session.campaign_demo = None
            session.browser_stop.set()
            return session.state(model_name)

    def catalog_view(session):
        view = classify_both(deepcopy(session.catalog))
        reads = read_actions(session.catalog)
        writes = write_actions(session.catalog)
        for action in view["actions"]:
            action_id = action["id"]
            action["available"] = (
                bool(session.private_route()) if action_id == PRIVATE_ACTION
                else bool(session.mcp_entry()) if action_id == FORMS_ACTION
                else bool(session.brevo_key and action_id in public_routes(session.catalog))
                or bool(session.brevo_key and action_id in reads)
            )
            if action_id in reads and action_id not in public_routes(session.catalog):
                action["chat_read"] = True
            if action_id in writes:
                action["chat_write"] = True
                action["available"] = bool(session.brevo_key)
            if action_id in session.write_attempts:
                action["chat_write_attempt"] = session.write_attempts[action_id]
            if action_id in session.read_attempts:
                action["chat_read_attempt"] = session.read_attempts[action_id]
            action["script_verified"] = action_id in {
                "get_contact_attributes", "find_contact_lists", "create_contact", "add_contact_to_list", "get_contact",
            } and scripted["status"] == "verified"
            action["fresh_chat_verified"] = action_id in session.verified_actions
        return view

    @app.get("/api/catalog")
    def catalog(request: Request):
        session = find_session(request)
        with session.lock:
            return catalog_view(session)

    @app.get("/api/catalog/export")
    def export_catalog(request: Request):
        session = find_session(request)
        with session.lock:
            if not session.catalog["actions"]:
                raise HTTPException(404, "Start discovery to build the catalog first.")
            view = catalog_view(session)
            view["summary"] = {
                "actions": len(view["actions"]),
                "by_visibility": {
                    label: sum(1 for a in view["actions"] if a["visibility"] == label)
                    for label in ("public", "private", "both")
                },
                "executable_by_chat": sorted(
                    a["id"] for a in view["actions"]
                    if a.get("chat_workflow") is not False or a.get("chat_read") or a.get("chat_write")
                ),
                "fresh_chat_verified": sorted(session.verified_actions),
                "fresh_chat_verified_count": len(session.verified_actions),
                "chat_reads": {
                    "readable": sum(1 for a in view["actions"] if a.get("chat_read")),
                    "attempted": len(session.read_attempts),
                    "by_outcome": {
                        status: sorted(i for i, a in session.read_attempts.items() if a["status"] == status)
                        for status in ("verified", "failed", "unverified")
                    },
                    "plan_or_permission_required": sorted(
                        i for i, a in session.read_attempts.items() if a.get("reason") == "plan_or_permission_required"
                    ),
                },
                "chat_writes": {
                    "writable": sum(1 for a in view["actions"] if a.get("chat_write")),
                    "confirmed": len(session.write_attempts),
                    "by_outcome": {
                        status: sorted(i for i, a in session.write_attempts.items() if a["status"] == status)
                        for status in ("verified", "failed", "unverified")
                    },
                },
            }
            return JSONResponse(view, headers={"Content-Disposition": 'attachment; filename="brevo-catalog.json"'})

    def stage(session, name, status, detail):
        with session.lock:
            session.stages[name] = {"status": status, "detail": detail}

    def discover(session):
        try:
            source = "Official Brevo OpenAPI"
            try:
                with http_factory() as http:
                    imported = import_public_catalog(http, control)
                operations = sum(1 for action in imported["actions"] if action.get("transport") == "rest")
                stage(session, "import", "done", f"{operations} operations imported from {OPENAPI_URL}")
            except (httpx.HTTPError, ValueError, KeyError, TypeError, yaml.YAMLError):
                # Offline fallback: the snapshot keeps the chat workflow usable, and the stage says so.
                imported = deepcopy(snapshot)
                source = "Bundled snapshot (live import failed)"
                stage(session, "import", "failed", (
                    f"Could not import {OPENAPI_URL}. Loaded the bundled snapshot with "
                    f"{len(imported['actions'])} actions instead."
                ))
            stage(session, "validate", "running", "Checking workflow routes and saving the catalog")
            if not ROUTES.keys() <= public_routes(imported).keys():
                stage(session, "validate", "failed", "The imported contracts are missing a chat workflow route.")
                return
            with session.lock:
                captured = next((a for a in session.catalog["actions"] if a["visibility"] == "private"), None)
                if session.mcp_entry():
                    imported["actions"] = [item for item in imported["actions"] if item["id"] != FORMS_ACTION]
                    imported["actions"].append(session.mcp_entry())
                append_private_action(imported, captured["evidence"] if captured else saved_capture)
                if not captured:
                    session.capture_source = "saved"
                previous = session.catalog
                session.catalog = imported
                try:
                    persist_catalog(session)
                except OSError:
                    session.catalog = previous
                    session.stages["validate"] = {"status": "failed", "detail": "The catalog could not be saved."}
                    return
                session.discovery = "Discovered"
                session.catalog_source = source
                session.stages["validate"] = {
                    "status": "done",
                    "detail": f"{len(imported['actions'])} actions saved. The chat workflow routes are present.",
                }
        finally:
            try:
                refresh_mcp(session)
            finally:
                with session.lock:
                    session.importing = False

    def refresh_mcp(session):
        with session.lock:
            key = session.mcp_key
            if not key:
                return
            session.mcp_discovery = "Discovering the forms tool via MCP"
        try:
            with http_factory() as http:
                entry = with_mcp(http, key, lambda mcp: mcp.discover())
            with session.lock:
                if session.mcp_key == key:
                    update_mcp_entry(session, entry)
                    session.mcp_discovery = "Forms tool imported from Brevo MCP"
        except MCPError as error:
            with session.lock:
                if session.mcp_key == key:
                    session.mcp_discovery = mcp_error_status(error)
                    if error.http_status in {401, 403} or error.reason in {
                        "mcp_forms_tool_unavailable", "invalid_mcp_input_schema",
                    }:
                        failure = session.mcp_discovery
                        clear_mcp(session)
                        session.mcp = session.mcp_discovery = failure
        except OSError:
            with session.lock:
                if session.mcp_key == key:
                    session.mcp_discovery = "Could not save the MCP contract"

    @app.post("/api/discover")
    def start_discovery(request: Request):
        session = find_session(request)
        with session.lock:
            require_product(session)
            if not session.importing:
                session.importing = True
                session.discovery = "Importing the official Brevo OpenAPI"
                session.stages["import"] = {"status": "running", "detail": "Fetching the official Brevo OpenAPI"}
                session.stages["validate"] = {"status": "idle", "detail": "Waiting for the import."}
                Thread(target=discover, args=(session,), daemon=True).start()
            return session.state(model_name)

    @app.post("/api/discover/browser")
    def start_browser(request: Request):
        session = find_session(request)
        with session.lock:
            require_product(session)
            if session.watching:
                return session.state(model_name)
            session.watching = True
            session.browser_stop = Event()
            session.browser = "Opening Chromium"
            jobs = session.private_jobs = Queue()

        def update(status, evidence):
            with session.lock:
                if status in {"private_ready", "private_rejected"}:
                    session.private = "Ready" if status == "private_ready" else "Programmatic read rejected"
                    return
                if status == "browser_ready" and session.browser in {"Capture verified", "Waiting for a confirmation read"}:
                    return
                session.browser = {
                    "waiting_for_sign_in": "Waiting for login and device verification",
                    "browser_ready": "Signed in. Create the test form in Marketing → Forms.",
                    "capture_waiting_for_read": "Waiting for a confirmation read",
                    "capture_verified": "Capture verified",
                    "browser_closed": "Browser closed",
                    "browser_unavailable": "Could not open Chromium",
                }[status]
                if evidence:
                    previous = deepcopy(session.catalog)
                    append_private_action(session.catalog, evidence)
                    try:
                        persist_catalog(session)
                        session.capture_source = "session"
                    except OSError:
                        session.catalog = previous
                        session.browser = "Capture could not be saved"

        def watch():
            try:
                browser_runner(update, session.browser_stop, jobs)
            finally:
                with session.lock:
                    session.watching = False
                    session.private = "Not connected"
                    if session.private_jobs is jobs:
                        session.private_jobs = None
                # Release any chat still waiting on a request the closed browser never ran.
                while True:
                    try:
                        _, future = jobs.get_nowait()
                    except Empty:
                        break
                    future.cancel()

        Thread(target=watch, daemon=True).start()
        with session.lock:
            return session.state(model_name)

    @app.post("/api/chats")
    def new_chat(request: Request):
        session = find_session(request)
        with session.lock:
            chat_id = token_urlsafe(16)
            session.chats[chat_id] = {"messages": [], "pending": None}
            return {"id": chat_id}

    @app.post("/api/chats/{chat_id}/messages")
    def chat_turn(request: Request, chat_id: str, body: ChatInput):
        session = find_session(request)
        message = body.message.strip()
        if not message:
            raise HTTPException(400, "Enter a message.")
        with session.lock:
            if chat_id not in session.chats:
                raise HTTPException(404, "Start a new chat.")
            if not session.state(model_name)["chat_ready"]:
                raise HTTPException(409, "Connect Brevo REST or MCP and the chat model first.")
            model = model_factory(session.model_key, model_name)
            try:
                with http_factory() as http:
                    client = BrevoClient(http, session.brevo_key, session.catalog) if session.rest_ready() else None
                    entry = session.mcp_entry()

                    def read_forms(arguments):
                        return execute_list_forms(http, session.mcp_key, entry, arguments)

                    route, jobs = session.private_route(), session.private_jobs

                    def create_form(raw_arguments):
                        try:
                            arguments = FormArguments.model_validate_json(raw_arguments)
                        except ValidationError:
                            return None
                        future = Future()
                        jobs.put((lambda request: execute_create_form(request, route, arguments), future))
                        # The browser thread updates session state while it works, so wait unlocked.
                        session.lock.release()
                        try:
                            return future.result(timeout=PRIVATE_TIMEOUT)
                        except (FutureTimeout, CancelledError):
                            # The write may still land; report it as unverified and never resend it.
                            future.cancel()
                            return {
                                "tool": PRIVATE_ACTION, "name": arguments.name, "steps": [],
                                "status": "unverified",
                                "error": {"action_id": PRIVATE_ACTION, "reason": "browser_session_unavailable"},
                            }
                        finally:
                            session.lock.acquire()

                    class CatalogReads:
                        @staticmethod
                        def search(query):
                            return search_catalog(session.catalog, query)

                        @staticmethod
                        def path_parameters(action_id):
                            action = read_actions(session.catalog).get(action_id) or {}
                            return {p["name"] for p in action.get("parameters", []) if p.get("in") == "path"}

                        @staticmethod
                        def tool(action_ids):
                            reads = read_actions(session.catalog)
                            return read_tool([reads[i] for i in action_ids if i in reads])

                        @staticmethod
                        def run(action_id, parameters):
                            return run_read_action(http, session.brevo_key, session.catalog, action_id, parameters)

                    class CatalogWrites:
                        @staticmethod
                        def search(query):
                            return search_writes(session.catalog, query)

                        @staticmethod
                        def path_parameters(action_id):
                            action = write_actions(session.catalog).get(action_id) or {}
                            return {p["name"] for p in action.get("parameters", []) if p.get("in") == "path"}

                        @staticmethod
                        def tool(action_ids):
                            writes = write_actions(session.catalog)
                            return propose_tool([writes[i] for i in action_ids if i in writes])

                        @staticmethod
                        def prepare(action_id, parameters, body_json):
                            return prepare_write(session.catalog, action_id, parameters, body_json)

                    turn = run_turn(
                        model, client, session.chats[chat_id], message,
                        read_forms if entry else None, create_form if route else None,
                        CatalogReads if session.brevo_key and read_actions(session.catalog) else None,
                        CatalogWrites if session.brevo_key and write_actions(session.catalog) else None,
                    )
            except OpenAIError:
                raise HTTPException(502, "The model did not respond. Check the model connection.") from None
            finally:
                model.close()
            result = turn["result"]
            fresh_turn = len(session.chats[chat_id]["messages"]) == 2
            if result and result["tool"] in {READ_TOOL_NAME, WRITE_TOOL_NAME}:
                # A turn may chain reads (a listing, then a detail, or a lookup before a proposed write);
                # each one is recorded on its own. A proposed write is recorded when the user confirms it.
                reads = result.get("reads", [result] if result["tool"] == READ_TOOL_NAME else [])
                for read in reads:
                    if not read["steps"]:
                        continue
                    previous = session.read_attempts.get(read["action_id"])
                    # A verified fresh-chat read is the replay mark; a later failure must not hide it.
                    if not (previous and previous["status"] == "verified" and previous["fresh_chat"]):
                        session.read_attempts[read["action_id"]] = {
                            "status": read["status"], "fresh_chat": fresh_turn, "prompt": message, "model": model_name,
                            "http_status": read["steps"][-1].get("http_status"),
                            **({"reason": read["error"]["reason"]} if read.get("error") else {}),
                            **({"message": read["error"]["message"]} if read.get("error", {}).get("message") else {}),
                        }
                    if fresh_turn and read["status"] == "verified":
                        session.verified_actions.add(read["action_id"])
                return turn
            if fresh_turn and result and result["status"] == "verified":
                session.verified_actions.update(step["action_id"] for step in result["steps"])
                if result["tool"] == PRIVATE_ACTION:
                    session.private_demo = {
                        "source": "app_fresh_chat", "model": model_name, "prompt": message,
                        "tool": PRIVATE_ACTION, "transport": "signed_in_browser_session_http",
                        "ui_automation": False, "steps": result["steps"], "status": "verified",
                        "form": {"id": result["form_id"], "name": result["name"]},
                        "verification": {
                            "read": "GET /forms-api/forms (separate listing)",
                            **result["verification"],
                        },
                    }
                    return turn
                if result["tool"] == FORMS_ACTION:
                    session.mcp_demo = {
                        "source": "app_fresh_chat", "model": model_name, "tool": FORMS_ACTION,
                        "steps": result["steps"], "status": "verified", "verification": result["verification"],
                        "arguments": result["arguments"], "form_count": len(result["forms"]),
                        "returned_fields": ["id", "name"] if result["forms"] else [],
                    }
                    if message == FORMS_EXAMPLE:
                        session.mcp_demo["prompt"] = FORMS_EXAMPLE
                    return turn
                if result["tool"] == CAMPAIGN_ACTION:
                    session.campaign_demo = {
                        "source": "app_fresh_chat", "model": model_name, "prompt": message,
                        "tool": CAMPAIGN_ACTION, "steps": result["steps"], "status": "verified",
                        "campaign": {"id": result["campaign_id"], "name": result["name"], "subject": result["subject"]},
                        "sent": False, "verification": {
                            "read": "GET /emailCampaigns/{campaignId}", **result["verification"],
                        },
                    }
                    return turn
                email = result["email"]
                if (
                    DEMO_EMAIL.fullmatch(email)
                    and message == EXAMPLE.replace("eduardo@example.com", email)
                    and result["first_name"] == "Eduardo" and result["list_name"] == "Newsletter"
                ):
                    session.demo = {
                        "source": "app_fresh_chat",
                        "model": model_name, "prompt": message, "tool": TOOL_NAME,
                        "steps": result["steps"], "verification": result["verification"], "status": "verified",
                    }
            return turn

    @app.post("/api/chats/{chat_id}/confirm")
    def confirm_write(request: Request, chat_id: str, body: ConfirmInput):
        """Send the write the chat proposed, once, only on the user's confirmation; or drop it."""
        session = find_session(request)
        with session.lock:
            chat = session.chats.get(chat_id)
            if chat is None:
                raise HTTPException(404, "Start a new chat.")
            pending = chat.get("pending_write")
            if not pending or pending["confirmation_id"] != body.confirmation_id:
                raise HTTPException(409, "This request is no longer pending. Ask again in the chat.")
            chat["pending_write"] = None
            if not body.approve:
                result = {"tool": WRITE_TOOL_NAME, "action_id": pending["action_id"], "steps": [], "status": "cancelled"}
            elif not session.brevo_key:
                raise HTTPException(409, "Connect the Brevo REST API key first.")
            else:
                with http_factory() as http:
                    result = execute_write(http, session.brevo_key, session.catalog, pending)
                # The proposal came from the chat's first turn, so the write counts as a fresh-chat replay.
                fresh = len(chat["messages"]) == 2
                session.write_attempts[pending["action_id"]] = {
                    "status": result["status"], "fresh_chat": fresh, "model": model_name,
                    "prompt": chat["messages"][-2]["content"],
                    "http_status": result["steps"][0].get("http_status") if result["steps"] else None,
                    **({"reason": result["error"]["reason"]} if result.get("error") else {}),
                }
                if fresh and result["status"] == "verified":
                    session.verified_actions.add(pending["action_id"])
            answer = summarize_write(result)
            chat["messages"].append({"role": "assistant", "content": answer})
            return {"answer": answer, "result": result}

    @app.get("/api/evidence/mcp")
    def export_mcp_evidence(request: Request):
        session = find_session(request)
        with session.lock:
            if not session.mcp_demo:
                raise HTTPException(404, "Run the forms read in a fresh chat to export its evidence.")
            return JSONResponse(session.mcp_demo, headers={
                "Content-Disposition": 'attachment; filename="mcp-chat-evidence.json"',
            })

    @app.get("/api/evidence/public")
    def export_public_evidence(request: Request):
        session = find_session(request)
        with session.lock:
            if not session.demo:
                raise HTTPException(404, "Run the exact public demo successfully to export its evidence.")
            return JSONResponse(session.demo, headers={
                "Content-Disposition": 'attachment; filename="public-chat-evidence.json"',
            })

    @app.get("/api/evidence/campaign")
    def export_campaign_evidence(request: Request):
        session = find_session(request)
        with session.lock:
            if not session.campaign_demo:
                raise HTTPException(404, "Create a draft campaign in a fresh chat to export its evidence.")
            return JSONResponse(session.campaign_demo, headers={
                "Content-Disposition": 'attachment; filename="campaign-chat-evidence.json"',
            })

    @app.get("/api/evidence/private")
    def export_private_evidence(request: Request):
        session = find_session(request)
        with session.lock:
            if not session.private_demo:
                raise HTTPException(404, "Create a sign-up form in a fresh chat to export its evidence.")
            return JSONResponse(session.private_demo, headers={
                "Content-Disposition": 'attachment; filename="private-chat-evidence.json"',
            })

    @app.get("/api/evidence/script")
    def export_script_evidence():
        return JSONResponse(scripted, headers={
            "Content-Disposition": 'attachment; filename="public-brief-example.json"',
        })

    @app.get("/api/evidence/form")
    def export_form_evidence(request: Request):
        session = find_session(request)
        with session.lock:
            form = next(action for action in session.catalog["actions"] if action["id"] == "create_signup_form")
            return JSONResponse(form["evidence"], headers={
                "Content-Disposition": 'attachment; filename="form-capture-evidence.json"',
            })

    return app


app = create_app()
