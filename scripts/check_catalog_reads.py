"""Replay catalog reads from fresh chats against a real Brevo account and record the coverage.

Runs the app in process with the real Brevo REST API and chat model. Each read gets its own new
chat with a prompt built from the action's description. Pass 1 covers reads without required
parameters. Pass 2 covers reads that need one path value, such as a list ID or a domain name.

Pass 2 first harvests a real value, outside the chat: it calls the parent listing directly
through the REST API and takes the field that matches the parameter's name from its records.
The parent is the listing at the path before the parameter (/contacts/lists for
/contacts/lists/{listId}), or else a listing that ends with the same collection name
(/loyalty/config/programs for /loyalty/offer/programs/{pid}/offers). Harvesting only finds a
value; the fresh chat still has to pick the action and run it with that value.

Needs BREVO_API_KEY and OPENAI_API_KEY in the environment (OPENAI_MODEL is optional).
The report keeps action IDs, statuses, and reasons, not account data: harvested values are
replaced with placeholders in the report and in the exported catalog's prompts.
"""

import argparse
import json
import os
from pathlib import Path
import re
import sys
from time import monotonic, sleep

import httpx
from fastapi.testclient import TestClient

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from app.catalog_reads import read_actions  # noqa: E402
from app.main import create_app  # noqa: E402
from app.public import BASE_URL  # noqa: E402

RUN_ID = "catalog_read_coverage_run"
RUN_DESCRIPTION = (
    "scripts/check_catalog_reads.py: one fresh chat per documented read through search_catalog and "
    "run_read_action, REST key only. Reads that need one path value get a value harvested from the "
    "parent listing first."
)


def required(action, place):
    return [p for p in action.get("parameters", []) if p.get("in") == place and (p.get("required") or place == "path")]


def static_prefix(path):
    """The path before its first parameter, without a trailing slash."""
    return path.split("{", 1)[0].rstrip("/")


def singular(word):
    return word[:-1] if len(word) > 3 and word.endswith("s") else word


def listings(reads):
    """Reads that run without any required value: the candidates for a parent listing."""
    return [a for a in reads.values() if not required(a, "path") and not required(a, "query")]


def parent_candidates(action, parents):
    """Listings that may hold the value for the action's path parameter, best first.

    The listing at the path before the parameter is authoritative: when it exists, it is the only
    candidate, so an empty collection is reported as empty rather than read from a lookalike such
    as /crm/attributes/companies.
    """
    prefix = static_prefix(action["path"])
    exact = [p for p in parents if p["path"] == prefix]
    if exact:
        return exact
    collection = singular(prefix.rsplit("/", 1)[-1].lower())
    tags = set(action.get("tags") or [])
    by_name = [p for p in parents if singular(p["path"].rstrip("/").rsplit("/", 1)[-1].lower()) == collection]
    by_name.sort(key=lambda p: not tags & set(p.get("tags") or []))
    return by_name


def snake(name):
    return re.sub(r"([a-z0-9])([A-Z])", r"\1_\2", name).lower()


def field_names(parameter):
    """Record fields that may carry a path parameter's value, most specific first."""
    names = [parameter, snake(parameter)]
    lower = parameter.lower()
    if lower.endswith("name") and len(parameter) > 4:
        names += ["name"]
    if lower.endswith("id") or lower in {"identifier", "uuid"}:
        names += ["id"]
    if lower == "identifier":
        names += ["email"]
    return list(dict.fromkeys(names))


def records(value, depth=0):
    """Yield every dict that sits in a list of the payload, outermost first."""
    if depth > 4:
        return
    if isinstance(value, list):
        for item in value:
            if isinstance(item, dict):
                yield item
        for item in value:
            yield from records(item, depth + 1)
    elif isinstance(value, dict):
        for item in value.values():
            yield from records(item, depth + 1)


def harvest_value(payload, parameter):
    """Return the first usable value for the parameter from the payload's records, or None."""
    rows = list(records(payload))
    for name in field_names(parameter):
        for row in rows:
            value = row.get(name)
            if isinstance(value, bool) or value is None:
                continue
            if isinstance(value, int) or (isinstance(value, str) and value.strip()):
                return value
    return None


def harvest(http, key, action, parents):
    """Find a real value for the action's single path parameter. Returns (value, reason, parent_id)."""
    name = required(action, "path")[0]["name"]
    candidates = parent_candidates(action, parents)
    if not candidates:
        return None, "no_parent_listing", None
    reason = "parent_rejected"
    for parent in candidates:
        try:
            response = http.get(BASE_URL + parent["path"], headers={"api-key": key, "Accept": "application/json"})
        except httpx.HTTPError:
            continue
        if response.status_code != 200:
            continue
        try:
            payload = response.json()
        except ValueError:
            continue
        if next(records(payload), None) is None:
            if reason == "parent_rejected":
                reason = "parent_empty"
            continue
        value = harvest_value(payload, name)
        if value is not None:
            return value, None, parent["id"]
        reason = "no_matching_field"
    return None, reason, None


def connect(client, brevo_key, model_key):
    client.get("/").raise_for_status()  # starts the session cookie
    client.post("/api/product", json={"url": "app.brevo.com"}).raise_for_status()
    client.post("/api/connect/brevo", json={"key": brevo_key}).raise_for_status()
    client.post("/api/connect/model", json={"key": model_key}).raise_for_status()
    client.post("/api/discover").raise_for_status()
    end = monotonic() + 120
    while monotonic() < end:
        state = client.get("/api/state").json()
        if state["stages"][0]["status"] in {"done", "failed"} and state["catalog_ready"]:
            return state
        sleep(0.5)
    raise SystemExit("Discovery did not finish.")


def replay(client, action, prompt):
    chat = client.post("/api/chats").json()["id"]
    response = client.post(f"/api/chats/{chat}/messages", json={"message": prompt})
    if response.status_code != 200:
        return {"target": action["id"], "status": "chat_error", "http_status": response.status_code}, None
    result = response.json()["result"] or {}
    record = {
        "target": action["id"], "tool": result.get("tool"),
        "chosen": result.get("action_id"), "status": result.get("status", "no_tool_call"),
    }
    if result.get("error"):
        record["reason"] = result["error"]["reason"]
    if result.get("steps"):
        record["http_status"] = result["steps"][-1].get("http_status")
    return record, result


HARVESTED_VALUE = re.compile(r" Use (\w+) (.+)\.$")


def redact_prompts(export, names):
    """Replace each harvested value, the text after "Use <name>" in a pass-2 prompt, with <name>.

    Only that exact position is replaced, so a short value such as 1 never alters other text.
    """
    for action in export["actions"]:
        attempt = action.get("chat_read_attempt")
        if attempt and attempt.get("prompt"):
            attempt["prompt"] = HARVESTED_VALUE.sub(
                lambda m: f" Use {m[1]} <{m[1]}>." if m[1] in names else m[0], attempt["prompt"],
            )


def merge_previous(export, previous, run_id=RUN_ID, description=RUN_DESCRIPTION,
                   evidence="evidence/catalog-read-coverage.json"):
    """Merge this run's export into the previous catalog file without losing what other runs recorded.

    Fresh-chat marks from other sessions stay with those sessions, even if this run verified the same
    action again. Attempt details and summaries this run did not produce (reads in a write run, writes
    in a read run) are carried over.
    """
    previous = previous or {}
    before = {a["id"]: a for a in previous.get("actions", [])}
    earlier = {
        i: a["fresh_chat_source"] for i, a in before.items()
        if a.get("fresh_chat_verified") and a.get("fresh_chat_source") not in {None, run_id}
    }
    added = []
    for action in export["actions"]:
        old = before.get(action["id"], {})
        for detail in ("chat_read_attempt", "chat_write_attempt"):
            if detail in old and detail not in action:
                action[detail] = old[detail]
        if action["id"] in earlier:
            action["fresh_chat_verified"], action["fresh_chat_source"] = True, earlier[action["id"]]
        elif action.get("fresh_chat_verified"):
            action["fresh_chat_source"] = run_id
            added.append(action["id"])
    old_summary = previous.get("summary", {})
    summary = export["summary"]
    if not summary.get("chat_reads", {}).get("attempted") and old_summary.get("chat_reads"):
        summary["chat_reads"] = old_summary["chat_reads"]
    if not summary.get("chat_writes", {}).get("confirmed") and old_summary.get("chat_writes"):
        summary["chat_writes"] = old_summary["chat_writes"]
    sessions = [s for s in old_summary.get("replay_sessions", []) if s["id"] != run_id]
    sessions.append({"id": run_id, "description": description, "evidence": [evidence], "actions": sorted(added)})
    verified = sorted(a["id"] for a in export["actions"] if a.get("fresh_chat_verified"))
    summary.update(fresh_chat_verified=verified, fresh_chat_verified_count=len(verified), replay_sessions=sessions)
    return export


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--limit", type=int, help="Replay at most this many reads per pass.")
    parser.add_argument("--pause", type=float, default=1.0, help="Seconds between chats, to respect rate limits.")
    parser.add_argument("--report", default=str(ROOT / "evidence/catalog-read-coverage.json"))
    parser.add_argument("--export", default=str(ROOT / "catalog/brevo-catalog.json"))
    args = parser.parse_args()
    brevo_key, model_key = os.getenv("BREVO_API_KEY"), os.getenv("OPENAI_API_KEY")
    if not brevo_key or not model_key:
        raise SystemExit("Set BREVO_API_KEY and OPENAI_API_KEY.")
    export_path = Path(args.export)
    previous = json.loads(export_path.read_text()) if export_path.exists() else None

    with TestClient(create_app()) as client, httpx.Client(timeout=15) as http:
        state = connect(client, brevo_key, model_key)
        catalog = client.get("/api/catalog").json()
        actions = [a for a in catalog["actions"] if a.get("chat_read")]
        free = [a for a in actions if not required(a, "path") and not required(a, "query")]
        with_id = [a for a in actions if len(required(a, "path")) == 1 and not required(a, "query")]
        parents = listings(read_actions(catalog))
        records_out, harvested = [], set()

        for action in free[: args.limit]:
            record, _ = replay(client, action, f"{action['description'].rstrip('.')}.")
            record["pass"] = 1
            records_out.append(record)
            print(f"[1] {action['id']}: {record['status']} {record.get('reason', '')}", flush=True)
            sleep(args.pause)

        attempted = 0
        for action in with_id:
            if args.limit is not None and attempted >= args.limit:
                break
            name = required(action, "path")[0]["name"]
            value, reason, parent_id = harvest(http, brevo_key, action, parents)
            if value is None:
                records_out.append({"target": action["id"], "pass": 2, "status": "skipped", "reason": reason})
                print(f"[2] {action['id']}: skipped {reason}", flush=True)
                continue
            attempted += 1
            harvested.add(name)
            record, _ = replay(client, action, f"{action['description'].rstrip('.')}. Use {name} {value}.")
            record.update({"pass": 2, "value_from": parent_id})
            records_out.append(record)
            print(f"[2] {action['id']}: {record['status']} {record.get('reason', '')}", flush=True)
            sleep(args.pause)

        export = client.get("/api/catalog/export").json()

    redact_prompts(export, harvested)
    merge_previous(export, previous)
    export_path.write_text(json.dumps(export, indent=2) + "\n")

    replayed = [r for r in records_out if r["status"] != "skipped"]
    report = {
        "model": state["model_name"], "catalog_source": state["catalog_source"],
        "readable_actions": len(actions), "pass_1_candidates": len(free), "pass_2_candidates": len(with_id),
        "replayed": len(replayed),
        "verified": sorted({r["chosen"] for r in replayed if r["status"] == "verified"}),
        "chose_another_action": sorted(r["target"] for r in replayed if r.get("chosen") and r["chosen"] != r["target"]),
        "plan_or_permission_required": sorted(
            r["target"] for r in replayed if r.get("reason") == "plan_or_permission_required"
        ),
        "skipped_by_reason": {
            reason: sorted(r["target"] for r in records_out if r["status"] == "skipped" and r["reason"] == reason)
            for reason in sorted({r["reason"] for r in records_out if r["status"] == "skipped"})
        },
        "fresh_chat_verified_total": export["summary"]["fresh_chat_verified_count"],
        "records": records_out,
    }
    Path(args.report).write_text(json.dumps(report, indent=2) + "\n")
    print(f"Verified {len(report['verified'])} reads; {report['fresh_chat_verified_total']} actions verified in fresh chats.")


if __name__ == "__main__":
    main()
