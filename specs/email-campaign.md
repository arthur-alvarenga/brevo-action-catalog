# Draft email campaign from chat

**Status** · Implemented in [app/campaign.py](../app/campaign.py). Verified live in a fresh chat: [evidence/campaign-chat-evidence.json](../evidence/campaign-chat-evidence.json), recorded by [scripts/check_campaign.py](../scripts/check_campaign.py).

The brief lists creating an email campaign among its example actions. The discovered catalog already contains the public contracts. This spec adds a registered chat workflow that creates a **draft** campaign and verifies it, without sending anything. It follows the same rules as the contact workflow: registered tool, backend-owned sequence, a single write, and a separate read. [Decisions D5–D7](decisions.md#d5--registered-workflows-instead-of-one-tool-per-operation)

## Tool

`create_email_campaign` is available when the REST connection is validated and discovery has put its three actions in the catalog.

```json
{
  "tool": "create_email_campaign",
  "arguments": {"name": "Monarch draft 01", "subject": "Hello from Monarch", "sender_id": null}
}
```

`name` and `subject` are required, nonempty, and at most 255 characters. `sender_id` is used only to resume an ambiguous sender choice, and the backend accepts only an ID it offered for the same pending request. The tool accepts no recipients, schedule, or content, so the agent cannot send or schedule a campaign.

## Backend sequence

| Order | Catalog action | Route | Decision or result |
| --- | --- | --- | --- |
| 1 | `list_senders` | `GET /senders` | Keep active senders. One active sender is used directly. Several ask the user to choose by ID. None fails with `no_active_sender` before any write. |
| 2 | `create_email_campaign` | `POST /emailCampaigns` | Send `name`, `subject`, `sender: {id}`, and a one-line placeholder `htmlContent`. Require HTTP `201` with a positive `id`. Send it once. |
| 3 | `get_email_campaign` | `GET /emailCampaigns/{campaignId}` | Confirm the ID, name, subject, and sender ID. If the response has a status, it must be `draft`. Retry only this read, up to three times. |

The three action IDs are added to the registered REST actions in [build_public_catalog.py](../scripts/build_public_catalog.py), so they also appear in the offline snapshot.

## Results

- `verified` when the read confirms every field. The chat shows the campaign ID and name.
- `needs_clarification` when several senders are active. The answer lists their IDs and emails.
- `failed` for a definitive rejection or when no sender is active. Nothing is created.
- `unverified` when the write may have landed but the read cannot confirm it. The campaign ID is kept when known, and the write is not resent.

A verified first turn in a new chat marks the three actions as replayed and enables an evidence download, in the same format as the other fresh-chat evidence.

## Why a draft

- Sending uses email credits and reaches real recipients. A draft proves that the agent can create the business object and that it was verified.
- The draft is visible in **Campaigns** in Brevo and can be deleted there after the demo.
- Brevo's free plan allows campaign drafts. Sending would also require a verified sender domain for good deliverability, which is outside a reviewer's test setup.

## Acceptance criteria

1. In a fresh chat with a validated REST connection and discovery complete, “Create a draft email campaign named Monarch draft 01 with subject Hello from Monarch” selects `create_email_campaign` and returns `verified`, with the campaign visible as a draft in Brevo.
2. A missing name or subject prompts a question. Several active senders produce a clarification and no write. A selection outside the offered IDs fails without a write.
3. No send, schedule, or test-send endpoint is called in any path.
4. A failed read after a successful write is `unverified` and keeps the campaign ID.
5. Automated tests cover each path with simulated Brevo responses.
