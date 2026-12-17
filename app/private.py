"""Execute the captured private form creation through a signed-in browser session."""

from typing import Annotated

from pydantic import BaseModel, ConfigDict, StringConstraints

from scripts.replay_form import find_forms

ACTION = "create_signup_form"
LISTING = "list_signup_forms_session"
EXAMPLE = "Create a sign-up form named monarch-chat-form."
NameInput = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=100)]
TOOL = {
    "type": "function",
    "name": ACTION,
    "description": (
        "Create a sign-up form with the given internal name in the connected Brevo account, "
        "then confirm it in a separate forms listing."
    ),
    "strict": True,
    "parameters": {
        "type": "object",
        "properties": {"name": {"type": "string"}},
        "required": ["name"],
        "additionalProperties": False,
    },
}


class FormArguments(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name: NameInput


class PrivateRejected(Exception):
    def __init__(self, http_status, reason=None):
        super().__init__(http_status)
        self.http_status = http_status
        self.reason = reason


def captured_route(catalog):
    action = next((entry for entry in catalog["actions"] if entry["id"] == ACTION), None)
    capture = (action or {}).get("evidence", {}).get("capture", {})
    if action and action.get("visibility") == "private" and capture.get("method") == "POST":
        return f"{capture['origin']}{capture['path']}"
    return None


def execute_create_form(request, url, args):
    """Check the name is free, send one creation, then confirm name and ID in a separate read."""
    steps = []
    result = {"tool": ACTION, "name": args.name, "steps": steps}

    def tracked(target, body=None):
        step = {"action_id": ACTION if body is not None else LISTING}
        steps.append(step)
        try:
            payload = request(target, body)
        except PrivateRejected as error:
            step["http_status"] = error.http_status
            raise
        step["http_status"] = 201 if body is not None else 200
        return payload

    def outcome(status, phase, reason, http_status=None):
        result["status"] = status
        result["error"] = {"action_id": ACTION if phase == "write" else LISTING, "reason": reason}
        if http_status:
            result["error"]["http_status"] = http_status
        return result

    phase = "baseline"
    try:
        if find_forms(tracked, args.name):
            return outcome("failed", phase, "form_name_already_exists")
        phase = "write"
        created = tracked(url, {"name": args.name, "type": "subscription", "enableGDPR": False})
        form_id = created.get("id") if isinstance(created, dict) else None
        if not isinstance(form_id, str) or created.get("name") != args.name:
            return outcome("unverified", phase, "invalid_response_shape")
        result["form_id"] = form_id
        phase = "verification"
        matches = find_forms(tracked, args.name)
    except PrivateRejected as error:
        # Only a rejected write is definitive. A failed read leaves the state unknown.
        definitive = phase == "write" and error.http_status in {400, 401, 403, 404, 409, 422}
        if phase == "baseline":
            return outcome("failed", phase, error.reason or "session_read_rejected", error.http_status)
        return outcome("failed" if definitive else "unverified", phase,
                       error.reason or "brevo_rejected_request", error.http_status)
    except ValueError:
        return outcome("unverified" if phase != "baseline" else "failed", phase, "invalid_listing")
    result["verification"] = {"form_confirmed": matches == [form_id]}
    if matches != [form_id]:
        return outcome("unverified", phase, "requested_state_not_confirmed")
    result["status"] = "verified"
    return result
