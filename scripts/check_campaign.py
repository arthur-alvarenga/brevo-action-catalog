"""Create one draft email campaign from a fresh chat against a real Brevo account.

Runs the app in process with the real Brevo REST API and chat model, sends the campaign
example in a new chat, and saves the evidence the app exports. The campaign stays a draft:
the workflow never sends or schedules it.

Needs BREVO_API_KEY and OPENAI_API_KEY in the environment (OPENAI_MODEL is optional).
"""

import argparse
import json
import os
from pathlib import Path
import sys
from time import time

from fastapi.testclient import TestClient

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from app.campaign import EXAMPLE  # noqa: E402
from app.main import create_app  # noqa: E402
from scripts.check_catalog_reads import connect  # noqa: E402


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--evidence", default=str(ROOT / "evidence/campaign-chat-evidence.json"))
    args = parser.parse_args()
    brevo_key, model_key = os.getenv("BREVO_API_KEY"), os.getenv("OPENAI_API_KEY")
    if not brevo_key or not model_key:
        raise SystemExit("Set BREVO_API_KEY and OPENAI_API_KEY.")

    # A unique name, as the app's example button does, so reruns never collide.
    prompt = EXAMPLE.replace("Monarch draft 01", f"Monarch draft {int(time()):x}")
    with TestClient(create_app()) as client:
        connect(client, brevo_key, model_key)
        chat = client.post("/api/chats").json()["id"]
        response = client.post(f"/api/chats/{chat}/messages", json={"message": prompt})
        response.raise_for_status()
        turn = response.json()
        result = turn["result"] or {}
        print(f"Agent: {turn.get('answer') or ''}")
        print(f"Status: {result.get('status', 'no_tool_call')}")
        evidence = client.get("/api/evidence/campaign")
        if evidence.status_code != 200:
            raise SystemExit(f"No verified fresh-chat campaign: {json.dumps(result.get('error') or result.get('status'))}")
    Path(args.evidence).write_text(json.dumps(evidence.json(), indent=2) + "\n")
    print(f"Saved {args.evidence}")


if __name__ == "__main__":
    main()
