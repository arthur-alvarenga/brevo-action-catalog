"""Import Brevo contracts and observe a manual form creation."""

import json
import re
from urllib.parse import urlsplit

import httpx
import yaml

from scripts.build_public_catalog import OPENAPI_URL, build_catalog

FORMS_ORIGIN = "https://forms-api.brevo.com"
FORMS_PATH = "/forms-api/forms"
TEST_FORM_NAME = "monarch-form-discovery"


def import_public_catalog(http, control):
    response = http.get(OPENAPI_URL)
    response.raise_for_status()
    return build_catalog(response.content, control, full=True)


def append_private_action(catalog, evidence):
    capture = evidence["capture"]
    action = {
        "id": "create_signup_form",
        "description": "Create a sign-up form",
        "visibility": "private",
        "transport": "browser_session",
        "method": capture["method"],
        "path": capture["path"],
        "source": evidence["source"],
        "auth": "authenticated_brevo_browser",
        "input_fields": {"name": "string", "type": "subscription", "enableGDPR": "boolean"},
        "preconditions": ["Signed-in Brevo account"],
        "verification": "Match the new form's name and ID in a separate forms listing.",
        "evidence": evidence,
    }
    catalog["actions"] = [entry for entry in catalog["actions"] if entry["id"] != action["id"]]
    catalog["actions"].append(action)


def classify_both(catalog):
    """Mark list_forms as both once a signed-in forms listing was observed next to the public MCP tool."""
    private = next((a for a in catalog["actions"] if a["id"] == "create_signup_form"), None)
    observed = (private or {}).get("evidence", {}).get("independent_control_read")
    for action in catalog["actions"]:
        if action["id"] == "list_forms" and observed and observed.get("http_status") == 200:
            action["visibility"] = "both"
            action["private_route"] = {
                "transport": "browser_session",
                "auth": "authenticated_brevo_browser",
                "method": observed["method"],
                "origin": FORMS_ORIGIN,
                "path": observed["path"],
                "source": "signed_in_brevo_ui_playwright",
                "observed_status": observed["http_status"],
                "used_by": "create_signup_form verification read",
            }
    return catalog


class FormCapture:
    def __init__(self, on_change):
        self.on_change = on_change
        self.write = None
        self.listing_seen = False

    def on_response(self, response):
        from playwright.sync_api import Error

        url = urlsplit(response.url)
        if f"{url.scheme}://{url.netloc}" != FORMS_ORIGIN or url.path != FORMS_PATH:
            return
        method = response.request.method
        if method == "GET" and response.status == 200:
            self.listing_seen = True
            self.on_change("browser_ready", None)
            if self.write and self._match_listing(response):
                self.on_change("capture_verified", {
                    "action": "create_signup_form",
                    "source": "signed_in_brevo_ui_playwright",
                    "capture": self.write,
                    "independent_control_read": {
                        "method": "GET", "path": FORMS_PATH, "http_status": 200,
                        "matched_creation_id_and_name": True,
                    },
                })
        if method == "POST" and response.status == 201 and not self.write:
            try:
                request = response.request.post_data_json
                created = response.json()
            except (ValueError, Error):
                return
            if not isinstance(request, dict) or not isinstance(created, dict):
                return
            if request.get("name") != TEST_FORM_NAME or created.get("name") != TEST_FORM_NAME:
                return
            form_id = created.get("id")
            if not isinstance(form_id, str) or not re.fullmatch(r"[A-Za-z0-9_-]{1,128}", form_id):
                return
            if request.get("type") != "subscription" or type(request.get("enableGDPR")) is not bool:
                return
            self.write = {
                "method": "POST", "origin": FORMS_ORIGIN, "path": FORMS_PATH, "http_status": 201,
                "request": {field: request[field] for field in ("name", "type", "enableGDPR")},
                "response": {"id": form_id, "name": TEST_FORM_NAME},
            }
            self.on_change("capture_waiting_for_read", None)

    def _match_listing(self, response):
        from playwright.sync_api import Error

        try:
            payload = response.json()
        except (ValueError, Error):
            return False
        rows = payload.get("forms") if isinstance(payload, dict) else None
        return isinstance(rows, list) and any(
            isinstance(row, dict) and row.get("name") == TEST_FORM_NAME
            and row.get("id") == self.write["response"]["id"]
            for row in rows
        )


def session_request(context):
    """Send requests through the signed-in browser context's HTTP client, never through the UI."""
    from playwright.sync_api import Error

    from app.private import PrivateRejected

    headers = {"Accept": "application/json", "Origin": "https://app.brevo.com", "Referer": "https://app.brevo.com/"}

    def request(url, body=None):
        try:
            if body is None:
                response, expected = context.request.get(url, headers=headers, timeout=15_000), 200
            else:
                response = context.request.post(
                    url, headers={**headers, "Content-Type": "application/json"},
                    data=json.dumps(body), timeout=15_000,
                )
                expected = 201
        except Error:
            raise PrivateRejected(None) from None
        if response.status != expected:
            raise PrivateRejected(response.status)
        try:
            return response.json()
        except (Error, ValueError):
            raise PrivateRejected(response.status, "invalid_response_shape") from None

    return request


def run_jobs(jobs, request):
    # Jobs come from chat threads; Playwright's sync API must run on this thread.
    while not jobs.empty():
        job, future = jobs.get_nowait()
        if future.set_running_or_notify_cancel():
            try:
                future.set_result(job(request))
            except Exception as error:  # noqa: BLE001 - returned to the waiting chat thread
                future.set_exception(error)


def observe_forms(on_change, stop, jobs):
    from playwright.sync_api import Error, sync_playwright

    from app.private import PrivateRejected

    try:
        with sync_playwright() as playwright:
            browser = playwright.chromium.launch(headless=False)
            context = browser.new_context(no_viewport=True)
            capture = FormCapture(on_change)
            context.on("response", capture.on_response)
            request = session_request(context)
            probed = False
            page = context.new_page()
            page.goto("https://login.brevo.com/", wait_until="domcontentloaded", timeout=25_000)
            page.bring_to_front()
            on_change("waiting_for_sign_in", None)
            while not stop.is_set() and browser.is_connected() and context.pages:
                if capture.listing_seen and not probed:
                    probed = True
                    try:
                        request(f"{FORMS_ORIGIN}{FORMS_PATH}?type=subscription&limit=1&offset=0")
                        on_change("private_ready", None)
                    except PrivateRejected:
                        on_change("private_rejected", None)
                if probed:
                    run_jobs(jobs, request)
                try:
                    context.pages[0].wait_for_timeout(200)
                except Error:
                    if not browser.is_connected() or not context.pages:
                        break
                    raise
            on_change("browser_closed", None)
    except Error:
        on_change("browser_unavailable", None)
