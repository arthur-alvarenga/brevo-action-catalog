"""Select a registered workflow through the OpenAI Responses API."""

import json
import re
from typing import Literal

from openai import OpenAI, OpenAIError
from pydantic import BaseModel, ConfigDict, Field, ValidationError

from app.campaign import (
    CampaignArguments, TOOL as CAMPAIGN_TOOL, TOOL_NAME as CAMPAIGN_ACTION, execute_campaign_workflow,
)
from app.catalog_reads import READ_TOOL_NAME, SEARCH_TOOL, SEARCH_TOOL_NAME, parse_read_request
from app.catalog_writes import (
    PROPOSE_TOOL_NAME, WRITE_SEARCH_TOOL, WRITE_SEARCH_TOOL_NAME, WRITE_TOOL_NAME, parse_proposal, proposal_result,
    refused as refused_write,
)
from app.mcp import ACTION as FORMS_ACTION, TOOL as FORMS_TOOL
from app.private import ACTION as PRIVATE_ACTION, TOOL as PRIVATE_TOOL
from app.public import ContactArguments, TOOL_NAME, execute_contact_workflow

INSTRUCTIONS = (
    "Help the reviewer use the connected Brevo account. Interpret their request in their language. "
    "Use the create_contact_and_add_to_list tool only when asked to create a contact and add it to "
    "an existing list. When the request gives a first name, an email and a list name, call the tool "
    "right away without asking for confirmation. Ask only for a missing first name, email or list name. "
    "For an ambiguous list, ask for one of the candidate IDs and include it in the next tool call. "
    "Use list_forms for form listing requests when available. Use type subscription for sign-up forms. "
    "Use create_signup_form when asked to create a sign-up form; ask for the form name if it is missing. "
    "Use create_email_campaign when asked to create an email campaign; it only creates a draft and never "
    "sends. Ask for a missing campaign name or subject. For several senders, ask which sender ID to use "
    "and include it in the next call. "
    "For any other request to look up or list something in Brevo, call search_catalog with English "
    "keywords, pick the candidate whose description matches, and call run_read_action with it. "
    "run_read_action only accepts actions a search in this turn returned; search again with other "
    "keywords when no candidate fits. Prefer the registered tools above when they fit. "
    "To create or update something no registered tool covers, call search_write_actions with English "
    "keywords and then propose_write with the matching candidate, its parameters and a JSON body built "
    "from the request and the candidate's body fields. Do not ask for confirmation yourself: the app shows "
    "the exact request and the user confirms it there. Never claim a write happened. Deleting, sending "
    "and scheduling are not available: say so. "
    "Always search the catalog before saying Brevo data is unavailable or asking what the user means. "
    "When the user gives an ID or an email, use it directly in the read. Use a record ID only when the "
    "user gave it or an earlier read in this conversation returned it. To "
    "read a record known by name, first run the listing read that returns its ID, then the detail read. "
    "Ask the user for a required parameter you cannot get from the request. "
    "Reads change nothing: run them without asking for permission. To find a record by name or another "
    "attribute, search for the listing of all records of that kind, not one list or folder of them, and use "
    "its filter parameter when it has one. "
    "Call a tool only when its purpose matches the request: list_forms only lists forms. When no "
    "available tool fits, call none and say what would enable it: catalog reads and the contact and "
    "campaign workflows need the Brevo REST API key and Start discovery; listing forms needs the Brevo "
    "MCP key; creating a sign-up form needs the Brevo sign-in. "
    "Do not invent a record, capability, or result."
)
MAX_TOOL_CALLS = 6
RESULT_INSTRUCTIONS = (
    "Explain the tool result to the user in one or two short sentences, in the language of their last "
    "message. State only what the structured result shows: its status, record IDs, list names and form "
    "names. Never call a result successful unless its status is verified. If it needs clarification, "
    "ask the question it requires, including candidate list IDs when present. When there is an error, "
    "explain its reason in plain words; for id_not_seen_in_conversation, ask the user for the record or its ID; for contact_already_exists, say a contact with that email "
    "already exists and was left unchanged. A read covers only what it returned: one list, one page, one "
    "filter. When it shows nothing, say exactly what was checked and never claim the record does not exist "
    "elsewhere. For a catalog read, answer the request from its data in a "
    "few short sentences or a short list, and mention total_items when the list was cut. When a read "
    "failed with plan_or_permission_required, say the Brevo plan or the API key's permissions do not "
    "allow it. Write natural prose, not field names or raw status labels. Use - for list items, never "
    "numbered lists. Mention no number, ID, email or name that the result does not contain, and do not "
    "compute new figures from it. Fill status with the result's status exactly, and cited_values with "
    "every number, ID, email and name your answer mentions, each as a single exact value copied from the "
    "result, never a phrase. Use status needs_clarification when you ask the user a question."
)
NUMBER = re.compile(r"\d+(?:[.,]\d+)*")
EMAIL = re.compile(r"[\w.+-]+@[\w-]+(?:\.[\w-]+)+")


class FinalAnswer(BaseModel):
    """Structured phrasing of a tool result; the backend checks it before showing it."""
    model_config = ConfigDict(extra="forbid")
    status: Literal["verified", "failed", "unverified", "needs_clarification"]
    answer: str = Field(min_length=1, max_length=2000)
    cited_values: list[str] = Field(max_length=60)


def digits(text):
    return re.sub(r"\D", "", text)


LANGUAGE_WORDS = {
    "Portuguese": {"que", "não", "nao", "meus", "minhas", "meu", "minha", "quais", "quantos", "quantas", "mostre",
                   "liste", "tem", "tenho", "eu", "os", "as", "uma", "um", "da", "do", "das", "dos", "para", "com",
                   "é", "são", "qual", "lista", "listas", "detalhes", "contatos", "você", "por", "favor", "mostrar"},
    "Spanish": {"qué", "cuáles", "cuántos", "muestra", "mis", "mi", "tengo", "los", "las", "una", "del", "para",
                "con", "es", "son", "lista", "listas", "detalles", "contactos", "por", "favor"},
    "English": {"the", "my", "show", "list", "what", "which", "how", "many", "do", "i", "have", "of", "in", "is",
                "are", "details", "contacts", "please", "get", "me", "all"},
}


def detect_language(text):
    """Name the language of the user's message, defaulting to English, so the answer does not drift."""
    tokens = re.findall(r"[a-záàâãéêíóôõúç]+", text.lower())
    scores = {name: sum(token in vocabulary for token in tokens) for name, vocabulary in LANGUAGE_WORDS.items()}
    best = max(scores, key=scores.get)
    if re.search(r"[ãõç]", text.lower()):
        return "Portuguese"
    return best if scores[best] else "English"


def list_lengths(value):
    if isinstance(value, dict):
        for item in value.values():
            yield from list_lengths(item)
    elif isinstance(value, list):
        yield len(value)
        for item in value:
            yield from list_lengths(item)


def check_answer(final, result, message, history=""):
    """Accept the model's phrasing only when it matches the result's status and cites only known values.

    Known values are the result itself, the user's messages, and the sizes of the lists it holds.
    """
    actual = result.get("status")
    if final.status == "verified" and actual != "verified":
        return f"the answer claims success but the result is {actual}"
    if actual == "verified" and final.status in {"failed", "unverified"}:
        return f"the answer reports {final.status} but the result is verified"
    checked = {key: value for key, value in result.items() if key != "answer_check"}
    source = (json.dumps(checked, ensure_ascii=False) + " " + message + " " + history).lower()
    for value in final.cited_values:
        if value.strip() and value.strip().lower() not in source:
            return f"cited value {value!r} is not in the result"
    known = {digits(n) for n in NUMBER.findall(source)} | {str(n) for n in list_lengths(checked)}
    for number in NUMBER.findall(final.answer):
        if digits(number) not in known:
            return f"number {number} is not in the result"
    for email in EMAIL.findall(final.answer):
        if email.lower() not in source:
            return f"email {email} is not in the result"
    return None


TOOL = {
    "type": "function",
    "name": TOOL_NAME,
    "description": "Create a contact and add it to an existing list. Verify both through Brevo.",
    "strict": True,
    "parameters": {
        "type": "object",
        "properties": {
            "first_name": {"type": "string"},
            "email": {"type": "string"},
            "list_name": {"type": "string"},
            "selected_list_id": {"type": ["integer", "null"]},
        },
        "required": ["first_name", "email", "list_name", "selected_list_id"],
        "additionalProperties": False,
    },
}


class Model:
    def __init__(self, key, name):
        self.name = name
        self.client = OpenAI(api_key=key, timeout=20, max_retries=0)

    def close(self):
        self.client.close()

    def check(self):
        # Force a harmless tool call so setup proves the model can use function tools.
        probe = {
            "type": "function", "name": "confirm_connection", "description": "Confirm model setup.",
            "strict": True,
            "parameters": {"type": "object", "properties": {}, "required": [], "additionalProperties": False},
        }
        response = self.client.responses.create(
            model=self.name, input="Call confirm_connection.", store=False,
            tools=[probe], tool_choice={"type": "function", "name": "confirm_connection"},
            max_output_tokens=128,
        )
        return any(
            item.type == "function_call" and item.name == "confirm_connection"
            for item in response.output
        )

    def decide(self, messages, tools):
        return self.client.responses.create(
            model=self.name, instructions=INSTRUCTIONS, input=messages, store=False,
            tools=tools, parallel_tool_calls=False, max_output_tokens=512,
        )

    def receive_result(self, items, _result, language, feedback=None):
        instructions = f"{RESULT_INSTRUCTIONS} Write the answer in {language}."
        if feedback:
            instructions += f" {feedback}"
        response = self.client.responses.parse(
            model=self.name, instructions=instructions, input=items, store=False,
            max_output_tokens=1024, text_format=FinalAnswer,
        )
        return response.output_parsed


READ_FAILURES = {
    "unknown_action": "That action is not in the discovered catalog.",
    "not_a_read": "That action changes data: it runs only as a confirmed write, not as a read.",
    "not_from_search": "The model chose an action that the catalog search did not return.",
    "invalid_request": "The model sent an invalid read request. Please rephrase.",
    "id_not_seen_in_conversation": "Which record do you mean? Give its name or ID so I can look it up.",
    "invalid_parameters": "The read needs different parameters. See the execution details.",
    "plan_or_permission_required": "Brevo refused this read: the account plan or the API key's permissions do not allow it.",
    "api_key_rejected": "Brevo rejected the API key.",
    "not_found": "Brevo found no record for that read.",
    "rate_limited": "Brevo is rate limiting requests. Try again in a moment.",
}


def summarize_read(result):
    action = result.get("action", {}).get("description") or result["action_id"] or "The read"
    if result["status"] == "verified":
        if "total_items" in result:
            return f"{action}: Brevo returned {result['total_items']} item(s). See the execution details."
        return f"{action}: Brevo returned the data shown in the execution details."
    reason = result.get("error", {}).get("reason")
    if result["status"] == "unverified":
        return f"{action} did not complete ({(reason or 'unknown').replace('_', ' ')}). Try again later."
    return READ_FAILURES.get(reason, f"{action} could not run. See the execution details.")


WRITE_FAILURES = {
    "not_an_allowed_write": "That change is not available from chat: deleting, sending, scheduling and account changes are excluded.",
    "not_from_search": "The model chose a write that the catalog search did not return.",
    "invalid_request": "The model sent an invalid write request. Please rephrase.",
    "id_not_seen_in_conversation": "Which record do you mean? Give its name or ID so I can look it up first.",
    "invalid_parameters": "The write needs different parameters. See the execution details.",
    "invalid_body": "The request body does not match the documented contract. See the execution details.",
    "plan_or_permission_required": "Brevo refused this change: the account plan or the API key's permissions do not allow it.",
    "brevo_rejected_request": "Brevo rejected the request. See the execution details.",
}


def summarize_write(result):
    action = result.get("action", {}).get("description") or result["action_id"] or "The change"
    reason = result.get("error", {}).get("reason")
    if result["status"] == "needs_confirmation":
        return (f"I prepared this request: {action} ({result['action']['route']}). Nothing has been sent. "
                "Review it in the execution details and confirm to send it, or cancel.")
    if result["status"] == "cancelled":
        return "Cancelled. Nothing was sent to Brevo."
    created = (result.get("response") or {}).get("id") if isinstance(result.get("response"), dict) else None
    record = f" Record ID {created}." if created is not None else ""
    if result["status"] == "verified":
        return f"{action}: Brevo accepted it and a separate read confirmed it.{record}"
    if result["status"] == "unverified":
        if reason == "no_verifying_read":
            return f"{action}: Brevo accepted it, but no documented read can confirm the result.{record}"
        return f"{action}: the outcome is uncertain ({(reason or 'unknown').replace('_', ' ')}). Check the account before trying again.{record}"
    return WRITE_FAILURES.get(reason, f"{action} could not run. See the execution details.")


def summarize(result):
    if result["tool"] == READ_TOOL_NAME:
        return summarize_read(result)
    if result["tool"] == WRITE_TOOL_NAME:
        return summarize_write(result)
    if result["tool"] == CAMPAIGN_ACTION:
        if result["status"] == "verified":
            return f"Draft campaign #{result['campaign_id']} {result['name']} was created and verified. Nothing was sent."
        if result["status"] == "needs_clarification":
            options = ", ".join(f"{s['id']} ({s['email']})" for s in result["senders"])
            return f"Several senders are active. Which sender ID should I use? {options}."
        if result.get("error", {}).get("reason") == "no_active_sender":
            return "The account has no active sender, so no campaign was created."
        if result.get("campaign_id"):
            return f"Campaign #{result['campaign_id']} was created, but a separate read could not confirm it."
        return "The campaign could not be created. See the execution details."
    if result["tool"] == PRIVATE_ACTION:
        if result["status"] == "verified":
            return f"Sign-up form {result['name']} was created and confirmed with ID {result['form_id']}."
        if result.get("error", {}).get("reason") == "form_name_already_exists":
            return "A form with that name already exists. Nothing was created."
        if result.get("form_id"):
            return f"Form {result['form_id']} was created, but a separate read could not confirm it."
        return "The form could not be created. See the execution details."
    if result["tool"] == FORMS_ACTION:
        if result["status"] != "verified":
            return "The Brevo MCP form listing could not complete. See the read details."
        count = len(result["forms"])
        return f"Brevo returned {count} form(s)." if count else "No matching forms were returned."
    if result["status"] == "verified":
        return f"Contact #{result['contact_id']} was created and verified in {result['list_name']}."
    if result["status"] == "needs_clarification":
        if result["list_ids"]:
            options = ", ".join(map(str, result["list_ids"]))
            return f"Multiple lists match. Which list ID should I use? {options}."
        return "That list was not found. Which existing list should I use?"
    if result.get("error", {}).get("reason") == "contact_already_exists":
        return "A contact with that email already exists. The existing contact was left untouched."
    if result.get("contact_id"):
        return f"Contact #{result['contact_id']} was created. List membership is {result['status']}."
    if result["status"] == "unverified":
        return "The request reached an uncertain state. Check the account before trying again."
    return "The workflow could not complete. See the execution details."


def contact_result(client, chat, raw_arguments):
    try:
        arguments = ContactArguments.model_validate_json(raw_arguments)
    except ValidationError:
        return None
    result = execute_contact_workflow(client, arguments, chat["pending"])
    chat["pending"] = None
    if result["status"] == "needs_clarification":
        chat["pending"] = {
            "arguments": arguments.model_dump(exclude={"selected_list_id"}),
            "list_ids": result["list_ids"],
        }
    return result


def campaign_result(client, chat, raw_arguments):
    try:
        arguments = CampaignArguments.model_validate_json(raw_arguments)
    except ValidationError:
        return None
    result = execute_campaign_workflow(client, arguments, chat.get("pending_campaign"))
    chat["pending_campaign"] = None
    if result["status"] == "needs_clarification":
        chat["pending_campaign"] = {
            "arguments": arguments.model_dump(exclude={"sender_id"}),
            "sender_ids": [sender["id"] for sender in result["senders"]],
        }
    return result


def tool_items(decision):
    return [
        item.model_dump(exclude_none=True) if hasattr(item, "model_dump") else dict(vars(item))
        for item in decision.output if item.type in {"message", "function_call"}
    ]


def call_output(call_id, output):
    return {"type": "function_call_output", "call_id": call_id, "output": json.dumps(output)}


def refused_read(action_id, reason, **extra):
    return {
        "tool": READ_TOOL_NAME, "action_id": action_id, "steps": [], "status": "failed",
        "error": {"action_id": action_id, "reason": reason, **extra},
    }


def evidence_text(messages):
    """What the conversation has shown so far: user and assistant text and earlier read results.

    The model's own tool arguments and search listings are left out, so an ID it guessed does
    not become evidence for itself.
    """
    parts = []
    for item in messages:
        if item.get("role") in {"user", "assistant"}:
            parts.append(str(item.get("content", "")))
        elif item.get("type") == "function_call_output":
            output = json.loads(item["output"])
            # Only reads that reached Brevo count; a refusal would echo the guessed ID back.
            if output.get("tool") == READ_TOOL_NAME and output.get("steps"):
                parts.append(item["output"])
    return "\n".join(parts)


def unseen_path_values(request, catalog_reads, messages):
    return unseen_values(request.parameters, catalog_reads.path_parameters(request.action_id), messages)


def unseen_values(parameters, path_names, messages):
    seen = evidence_text(messages)
    return [
        f"{name}={value}" for name, value in parameters.items()
        if name in path_names and value is not None
        and not re.search(rf"(?<![\w.@-]){re.escape(str(value))}(?![\w@-])", seen)
    ]


def execute_read(call, offered, catalog_reads, messages):
    request = parse_read_request(call.arguments)
    if request is None:
        return refused_read(None, "invalid_request")
    if request.action_id not in offered:
        return refused_read(request.action_id, "not_from_search")
    unseen = unseen_path_values(request, catalog_reads, messages)
    if unseen:
        # Never read a record by an ID nobody supplied: send the model back to find it first.
        return refused_read(request.action_id, "id_not_seen_in_conversation", details=unseen)
    return catalog_reads.run(request.action_id, request.parameters)


def propose(call, offered, catalog_writes, chat, messages):
    """Validate a proposed write and keep it for the user's confirmation; nothing is sent here."""
    proposal = parse_proposal(call.arguments)
    if proposal is None:
        return refused_write(None, "invalid_request")
    action_id, parameters, body_json = proposal
    if action_id not in offered:
        return refused_write(action_id, "not_from_search")
    unseen = unseen_values(parameters, catalog_writes.path_parameters(action_id), messages)
    if unseen:
        return refused_write(action_id, "id_not_seen_in_conversation", details=unseen)
    pending, refusal = catalog_writes.prepare(action_id, parameters, body_json)
    if refusal:
        return refusal
    chat["pending_write"] = pending
    return proposal_result(pending)


def combine_reads(reads):
    """The last read is the turn's result; earlier reads stay attached for the panel and the answer check."""
    result = dict(reads[-1])
    if len(reads) > 1:
        result["reads"] = reads
        result["steps"] = [step for read in reads for step in read["steps"]]
    return result


def phrase(model, items, result, message, history):
    """Ask for a structured answer, check it, retry once with the reason, else keep the fixed summary."""
    language = detect_language(message)
    feedback, problem = None, None
    for _ in range(2):
        try:
            final = model.receive_result(items, result, language, feedback)
        except (OpenAIError, ValidationError):
            final = None
        if not isinstance(final, FinalAnswer):
            break
        problem = check_answer(final, result, message, history)
        result["answer_check"] = {"grounded": problem is None, **({"reason": problem} if problem else {})}
        if problem is None:
            return final.answer.strip()
        feedback = f"Your previous answer was rejected because {problem}. Answer again without that error."
    return summarize(result)


def run_turn(model, client, chat, message, read_forms=None, create_form=None, catalog_reads=None, catalog_writes=None):
    """Run one chat turn. Searches and reads go back to the model; a workflow call or a text answer ends it."""
    user_messages = [*chat["messages"], {"role": "user", "content": message}]
    history = " ".join(str(m["content"]) for m in user_messages if m.get("role") == "user")
    messages = list(user_messages)
    tools = []
    if client:
        tools.extend([TOOL, CAMPAIGN_TOOL])
    if read_forms:
        tools.append(FORMS_TOOL)
    if create_form:
        tools.append(PRIVATE_TOOL)
    if catalog_reads:
        tools.append(SEARCH_TOOL)
    if catalog_writes:
        tools.append(WRITE_SEARCH_TOOL)
    # A new turn drops any proposal the user did not confirm.
    chat["pending_write"] = None
    loop_names = ({SEARCH_TOOL_NAME, READ_TOOL_NAME} if catalog_reads else set()) | (
        {WRITE_SEARCH_TOOL_NAME, PROPOSE_TOOL_NAME} if catalog_writes else set())
    searches, offered, attempts, offered_writes, proposals = [], [], [], [], []
    for _ in range(MAX_TOOL_CALLS):
        # run_read_action and propose_write appear only after a search, and their strict schemas admit
        # only the actions that search offered.
        turn_tools = [*tools, *([catalog_reads.tool(offered)] if offered else []),
                      *([catalog_writes.tool(offered_writes)] if offered_writes else [])]
        decision = model.decide(messages, turn_tools)
        calls = [item for item in decision.output if item.type == "function_call"]
        if len(calls) != 1 or calls[0].name not in loop_names \
                or calls[0].name not in {tool["name"] for tool in turn_tools}:
            break
        call = calls[0]
        if call.name == WRITE_SEARCH_TOOL_NAME:
            try:
                query = json.loads(call.arguments)["query"]
            except (ValueError, KeyError, TypeError):
                query = ""
            output = catalog_writes.search(query) if isinstance(query, str) and query.strip() else {
                "tool": WRITE_SEARCH_TOOL_NAME, "query": query, "candidates": [], "error": "query must be text",
            }
            searches.append({"query": output["query"], "candidates": [c["action_id"] for c in output["candidates"]]})
            offered_writes += [c["action_id"] for c in output["candidates"] if c["action_id"] not in offered_writes]
        elif call.name == SEARCH_TOOL_NAME:
            try:
                query = json.loads(call.arguments)["query"]
            except (ValueError, KeyError, TypeError):
                query = ""
            output = catalog_reads.search(query) if isinstance(query, str) and query.strip() else {
                "tool": SEARCH_TOOL_NAME, "query": query, "candidates": [], "error": "query must be text",
            }
            searches.append({"query": output["query"], "candidates": [c["action_id"] for c in output["candidates"]]})
            offered += [c["action_id"] for c in output["candidates"] if c["action_id"] not in offered]
        elif call.name == PROPOSE_TOOL_NAME:
            output = propose(call, offered_writes, catalog_writes, chat, messages)
            proposals.append(output)
            if output["status"] == "needs_confirmation":
                break
            # A refused proposal goes back to the model, which may fix the body or look up an ID.
        else:
            output = execute_read(call, offered, catalog_reads, messages)
            attempts.append(output)
        messages = [*messages, *tool_items(decision), call_output(call.call_id, output)]
    else:
        calls = None
    reads = [attempt for attempt in attempts if attempt["steps"]]
    if proposals and (proposals[-1]["status"] == "needs_confirmation" or calls is None or not calls):
        result = proposals[-1]
        result["searches"] = searches
        if reads:
            result["reads"] = reads
        # The proposal's wording is fixed: it must state exactly what will be sent and that nothing was.
        answer = summarize_write(result) if result["status"] == "needs_confirmation" else phrase(
            model, messages, result, message, history)
    elif attempts and (calls is None or not calls):
        # The model finished reading: phrase what Brevo returned, or the last refusal if nothing ran.
        result = combine_reads(reads) if reads else attempts[-1]
        result["searches"] = searches
        answer = phrase(model, messages, result, message, history)
    elif calls is None:
        answer, result = "I could not find a matching read in the catalog. Try naming what to look up.", None
    elif not calls:
        answer = decision.output_text or "Which Brevo action would you like to run?"
        result = None
    elif len(calls) != 1 or calls[0].name not in {tool["name"] for tool in tools}:
        answer, result = "The model requested an unsupported operation.", None
    else:
        call = calls[0]
        if call.name == FORMS_ACTION:
            result = read_forms(call.arguments)
        elif call.name == PRIVATE_ACTION:
            result = create_form(call.arguments)
        elif call.name == CAMPAIGN_ACTION:
            result = campaign_result(client, chat, call.arguments)
        else:
            result = contact_result(client, chat, call.arguments)
        if result is None:
            answer = {
                PRIVATE_ACTION: "Please provide a valid form name.",
                CAMPAIGN_ACTION: "Please provide a campaign name and subject.",
            }.get(call.name, "Please provide a valid email, first name, and existing list name.")
        else:
            items = [*messages, *tool_items(decision), call_output(call.call_id, result)]
            answer = phrase(model, items, result, message, history)
    # Only the user's text and the answer persist; search and read rounds stay inside this turn.
    chat["messages"] = [*user_messages, {"role": "assistant", "content": answer}]
    return {"answer": answer, "result": result}
