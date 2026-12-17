"""Replay catalog writes from fresh chats against a real Brevo account and record the coverage.

Runs the app in process with the real Brevo REST API and chat model. Each scenario is one new
chat with a plain-language request. The agent searches the catalog and proposes a write; the
script then plays the user and confirms it through the same endpoint the app's Confirm button
calls. The backend sends the write once and verifies it with a separate read. Update scenarios
open another fresh chat with the ID the create scenario returned.

Every record it creates is named monarch-write-<run tag>. Nothing is deleted, sent or scheduled:
those actions are not offered to the chat. The one existing record it changes is the draft email
campaign given with --campaign-id, which it renames.

Needs BREVO_API_KEY and OPENAI_API_KEY in the environment (OPENAI_MODEL is optional).
The report keeps prompts, action IDs, statuses, reasons and record IDs, not account data.
"""

import argparse
import json
import os
from pathlib import Path
import sys
from time import sleep, time

from fastapi.testclient import TestClient

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from app.main import create_app  # noqa: E402
from scripts.check_catalog_reads import connect, merge_previous  # noqa: E402

RUN_ID = "catalog_write_coverage_run"
EVIDENCE = "evidence/catalog-write-coverage.json"
DESCRIPTION = (
    "scripts/check_catalog_writes.py: one fresh chat per write through search_write_actions and propose_write, "
    "REST key only. The script confirms each proposal as the user would; the backend sends it once and "
    "verifies it with a separate read."
)


def scenarios(tag, campaign_id):
    """(name, prompt, needs) in order; a prompt may use the record ID an earlier scenario created."""
    return [
        ("create_folder", f"Create a contact folder named {tag}.", None),
        ("rename_folder", "Rename the contact folder {create_folder} to " + f"{tag}-renamed.", "create_folder"),
        ("create_list", f"Create a contact list named {tag} in the contact folder " + "{create_folder}.", "create_folder"),
        ("rename_list", "Rename the contact list {create_list} to " + f"{tag}-renamed.", "create_list"),
        ("create_company", f"Create a company named {tag} in the CRM.", None),
        ("rename_company", "Rename the CRM company {create_company} to " + f"{tag}-renamed.", "create_company"),
        ("create_deal", f"Create a CRM deal named {tag}.", None),
        ("rename_deal", "Rename the CRM deal {create_deal} to " + f"{tag}-renamed.", "create_deal"),
        ("create_note", f"Add a CRM note with the text '{tag}' to the CRM deal " + "{create_deal}.", "create_deal"),
        ("edit_note", "Change the text of the CRM note {create_note} to " + f"'{tag} edited'.", "create_note"),
        ("rename_campaign", f"Rename the email campaign {campaign_id} to {tag}.", None),
    ]


def run_scenario(client, prompt):
    chat = client.post("/api/chats").json()["id"]
    response = client.post(f"/api/chats/{chat}/messages", json={"message": prompt})
    if response.status_code != 200:
        return {"status": "chat_error", "http_status": response.status_code}
    proposal = response.json()["result"] or {}
    record = {"proposed": proposal.get("action_id"), "proposal_status": proposal.get("status", "no_tool_call")}
    if proposal.get("status") != "needs_confirmation":
        record["status"] = "not_proposed"
        if proposal.get("error"):
            record["reason"] = proposal["error"]["reason"]
        return record
    record["route"] = proposal["action"]["route"]
    confirmed = client.post(f"/api/chats/{chat}/confirm", json={
        "confirmation_id": proposal["confirmation_id"], "approve": True,
    }).json()["result"]
    record.update(status=confirmed["status"], steps=confirmed["steps"])
    if confirmed.get("error"):
        record["reason"] = confirmed["error"]["reason"]
    if confirmed.get("verification"):
        record["verification"] = confirmed["verification"]
    created = confirmed.get("response")
    if isinstance(created, dict) and created.get("id") is not None:
        record["record_id"] = created["id"]
    return record


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--campaign-id", type=int, required=True, help="A draft email campaign to rename.")
    parser.add_argument("--pause", type=float, default=1.0, help="Seconds between chats, to respect rate limits.")
    parser.add_argument("--report", default=str(ROOT / EVIDENCE))
    parser.add_argument("--export", default=str(ROOT / "catalog/brevo-catalog.json"))
    args = parser.parse_args()
    brevo_key, model_key = os.getenv("BREVO_API_KEY"), os.getenv("OPENAI_API_KEY")
    if not brevo_key or not model_key:
        raise SystemExit("Set BREVO_API_KEY and OPENAI_API_KEY.")
    export_path = Path(args.export)
    previous = json.loads(export_path.read_text()) if export_path.exists() else None
    tag = f"monarch-write-{int(time()):x}"

    records, created = [], {}
    with TestClient(create_app()) as client:
        state = connect(client, brevo_key, model_key)
        for name, prompt, needs in scenarios(tag, args.campaign_id):
            if needs and needs not in created:
                records.append({"scenario": name, "status": "skipped", "reason": f"{needs}_not_created"})
                print(f"{name}: skipped", flush=True)
                continue
            prompt = prompt.format(**created)
            record = {"scenario": name, "prompt": prompt, **run_scenario(client, prompt)}
            if record.get("record_id") is not None and record["status"] in {"verified", "unverified"}:
                created[name] = record["record_id"]
            records.append(record)
            print(f"{name}: {record['status']} {record.get('reason', '')}", flush=True)
            sleep(args.pause)
        export = client.get("/api/catalog/export").json()

    merge_previous(export, previous, RUN_ID, DESCRIPTION, EVIDENCE)
    export_path.write_text(json.dumps(export, indent=2) + "\n")
    report = {
        "model": state["model_name"], "catalog_source": state["catalog_source"], "record_prefix": tag,
        "writable_actions": export["summary"]["chat_writes"]["writable"],
        "scenarios": len(records),
        "verified": sorted({r["proposed"] for r in records if r["status"] == "verified"}),
        "unverified": sorted({r["proposed"] for r in records if r["status"] == "unverified"}),
        "fresh_chat_verified_total": export["summary"]["fresh_chat_verified_count"],
        "records": records,
    }
    Path(args.report).write_text(json.dumps(report, indent=2) + "\n")
    print(f"Verified {len(report['verified'])} writes; {report['fresh_chat_verified_total']} actions verified in fresh chats.")


if __name__ == "__main__":
    main()
