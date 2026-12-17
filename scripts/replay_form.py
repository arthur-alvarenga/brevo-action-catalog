"""Create one test form and verify it through a separate signed-in read."""

import json
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode
from urllib.request import Request, build_opener
from uuid import uuid4

from scripts.check_segment import NoRedirect


FORMS_URL = "https://forms-api.brevo.com/forms-api/forms"


def find_forms(request, name):
    limit = 10
    matches = []
    seen = set()
    for offset in range(0, 1000, limit):
        query = urlencode({"type": "subscription", "limit": limit, "offset": offset})
        page = request(f"{FORMS_URL}?{query}")
        if not isinstance(page, dict) or not isinstance(page.get("forms"), list):
            raise ValueError("Unexpected form listing")
        total = page.get("totalRecords")
        rows = page["forms"]
        for row in rows:
            if (
                not isinstance(row, dict) or not isinstance(row.get("id"), str)
                or not isinstance(row.get("name"), str) or row["id"] in seen
            ):
                raise ValueError("Invalid or repeated form in listing")
            seen.add(row["id"])
            if row["name"] == name and row.get("type") == "subscription":
                matches.append(row["id"])
        if type(total) is not int or total < len(seen):
            raise ValueError("Unexpected form count")
        if len(seen) == total:
            return matches
        if len(rows) != limit:
            raise ValueError("Incomplete form listing")
    raise ValueError("Form listing exceeded the test limit")


def replay(request, name):
    result = {"action": "create_signup_form", "name": name}
    phase = "baseline"
    try:
        if find_forms(request, name):
            return dict(result, status="unverified", reason="name_already_exists")
        phase = "write"
        created = request(FORMS_URL, {"name": name, "type": "subscription", "enableGDPR": False})
        if not isinstance(created, dict) or created.get("name") != name or not created.get("id"):
            raise ValueError("Unexpected form creation response")
        phase = "verification"
        observed_ids = find_forms(request, name)
        if observed_ids != [created["id"]]:
            return dict(result, status="unverified", reason="id_and_name_not_confirmed")
    except HTTPError as error:
        status = "failed" if phase == "write" and error.code in {400, 401, 403, 404, 422} else "unverified"
        return dict(result, status=status, phase=phase, http_status=error.code)
    except (URLError, TimeoutError, ValueError):
        return dict(result, status="unverified", phase=phase, reason="request_or_response_error")
    return dict(result, status="verified", form_id=created["id"])


def run(cookie, control_name, control_id):
    opener = build_opener(NoRedirect())

    def request(url, body=None):
        headers = {
            "Accept": "application/json",
            "Cookie": cookie,
            "Origin": "https://app.brevo.com",
            "Referer": "https://app.brevo.com/",
        }
        data = None
        if body is not None:
            data = json.dumps(body).encode()
            headers["Content-Type"] = "application/json"
        with opener.open(Request(url, data=data, headers=headers), timeout=15) as response:
            if response.status != (201 if data is not None else 200):
                raise ValueError("Unexpected HTTP status")
            return json.load(response)

    result = {"action": "create_signup_form", "phase": "positive_control", "status": "unverified"}
    try:
        control = find_forms(request, control_name)
    except HTTPError as error:
        return dict(result, http_status=error.code)
    except (URLError, TimeoutError, ValueError):
        return dict(result, reason="request_or_response_error")
    if control_id not in control:
        return dict(result, reason="control_not_found")
    return replay(request, f"monarch-form-replay-{uuid4().hex[:12]}")
