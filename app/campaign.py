"""Create a draft email campaign from catalog actions and verify it with a separate read."""

from time import sleep
from typing import Annotated

from pydantic import BaseModel, ConfigDict, Field, StringConstraints

from scripts.check_public_workflow import UnexpectedResponse, positive_id

TOOL_NAME = "create_email_campaign"
EXAMPLE = "Create a draft email campaign named Monarch draft 01 with subject Hello from Monarch."
ACTIONS = ("list_senders", "create_email_campaign", "get_email_campaign")
PLACEHOLDER_HTML = "<p>Draft created by the Brevo action catalog agent.</p>"
# Same read-only retry as the contact workflow: Brevo may reflect a new record after a delay.
VERIFY_DELAYS = (1, 2, 3)
DEFINITE_REJECTION = {400, 401, 403, 404, 405, 409, 422, 429}
TextInput = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=255)]
TOOL = {
    "type": "function",
    "name": TOOL_NAME,
    "description": (
        "Create an email campaign as a draft with a name and subject, then verify it through Brevo. "
        "It never sends or schedules the campaign."
    ),
    "strict": True,
    "parameters": {
        "type": "object",
        "properties": {
            "name": {"type": "string"},
            "subject": {"type": "string"},
            "sender_id": {"type": ["integer", "null"]},
        },
        "required": ["name", "subject", "sender_id"],
        "additionalProperties": False,
    },
}


class CampaignArguments(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name: TextInput
    subject: TextInput
    sender_id: int | None = Field(default=None, strict=True, gt=0)


def outcome(result, status, error=None):
    result["status"] = status
    if error:
        result["error"] = {"action_id": error.operation, "reason": error.reason}
    return result


def execute_campaign_workflow(client, args, pending=None):
    """List senders, create one draft, then confirm it by ID. The write is never resent."""
    result = {"tool": TOOL_NAME, "name": args.name, "subject": args.subject, "steps": client.steps}
    request = args.model_dump(exclude={"sender_id"})
    if args.sender_id is not None and (
        not pending or pending["arguments"] != request or args.sender_id not in pending["sender_ids"]
    ):
        return outcome(result, "failed", UnexpectedResponse("list_senders", "invalid_sender_selection"))

    try:
        senders = client.call("list_senders", 200).get("senders")
        if not isinstance(senders, list):
            raise UnexpectedResponse("list_senders", "invalid_response_shape")
    except UnexpectedResponse as error:
        return outcome(result, "failed", error)
    active = [
        sender for sender in senders
        if isinstance(sender, dict) and sender.get("active") is True and positive_id(sender.get("id"))
    ]
    if not active:
        return outcome(result, "failed", UnexpectedResponse("list_senders", "no_active_sender"))
    if len(active) > 1 and args.sender_id not in {sender["id"] for sender in active}:
        return dict(result, status="needs_clarification", senders=[
            {"id": sender["id"], "email": sender.get("email")} for sender in active
        ])
    sender_id = args.sender_id if args.sender_id is not None else active[0]["id"]
    result["sender_id"] = sender_id

    try:
        created = client.call("create_email_campaign", 201, body={
            "name": args.name, "subject": args.subject, "sender": {"id": sender_id},
            "htmlContent": PLACEHOLDER_HTML,
        })
        campaign_id = created.get("id")
        if not positive_id(campaign_id):
            raise UnexpectedResponse("create_email_campaign", "invalid_campaign_id")
    except UnexpectedResponse as error:
        status = "failed" if error.http_status in DEFINITE_REJECTION else "unverified"
        return outcome(result, status, error)
    result["campaign_id"] = campaign_id

    verification_error = None
    for delay in (0, *VERIFY_DELAYS):
        if delay:
            sleep(delay)
        try:
            observed = client.call("get_email_campaign", 200, campaignId=campaign_id)
        except UnexpectedResponse as error:
            verification_error = error
            continue
        sender = observed.get("sender")
        status = observed.get("status")
        result["verification"] = {
            "campaign_confirmed": observed.get("id") == campaign_id and observed.get("name") == args.name,
            "subject_confirmed": observed.get("subject") == args.subject,
            "sender_confirmed": isinstance(sender, dict) and sender.get("id") == sender_id,
            "draft_confirmed": status is None or status == "draft",
        }
        if all(result["verification"].values()):
            return outcome(result, "verified")
        verification_error = UnexpectedResponse("get_email_campaign", "requested_state_not_confirmed")
    return outcome(result, "unverified", verification_error)
