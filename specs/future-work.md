# Future work

**Status** · Proposed. Item 1 (reads and safe writes) is implemented; the rest is not.

These items lift the scope reductions recorded in [decisions](decisions.md#time-boxed-scope). They are ordered by expected value for the evaluation criteria: coverage first, then reliability and operations.

## 1. Generic catalog executor

**Goal.** Let a fresh agent replay most of the catalog's reads, and later safe writes, instead of only the registered workflows.

**Why two tools instead of one per operation.** Sending 328 schemas on every turn would be costly and would make tool choice unreliable. Two search-backed tools keep the prompt small as coverage grows and keep the backend in charge of what can run. [Decision D5](decisions.md#d5--registered-workflows-instead-of-one-tool-per-operation)

### Starting point

The official OpenAPI has 128 reads (`GET`):

| Reads | Count | What they need |
| --- | --- | --- |
| No required parameters | 61 | Nothing. For example: list contacts, deals, companies, senders, templates, or webhooks. |
| A path ID, such as `/contacts/{identifier}` | 66 | An ID that another read returns first. |
| A required query parameter | 1 | A value the user supplies. |

Some reads belong to paid-plan areas (Ecommerce, Master account, WhatsApp) and will fail on a free account. The executor records that reason instead of hiding it.

### Part 1 · Reads

**Status** · Implemented in [app/catalog_reads.py](../app/catalog_reads.py), with the coverage run in [scripts/check_catalog_reads.py](../scripts/check_catalog_reads.py). Differences from the plan below:

- Search weights rare words above common ones such as "list", and returns each candidate's parameters with their types and enums.
- A turn may call `search_catalog` up to four times and ends with one `run_read_action`. A read that needs an ID from another read runs in a later turn, or in the coverage run's second pass.
- Each action keeps its latest chat read, including failures such as `plan_or_permission_required`, so paid-plan gates are visible in the catalog and the export.
- Live result with `gpt-5.4-mini` on a free account: 38 reads verified in fresh chats, 15 refused by the plan, 3 Brevo `500` errors, 4 turns without a tool call. With the 7 actions verified earlier, the catalog has 45 fresh-chat verified actions ([report](../evidence/catalog-read-coverage.json)). The second pass found a usable parent ID for only 5 of 49 ID reads; better ID discovery is the next lever.

Estimated effort: 3 to 4 hours.

1. **`search_catalog(query)`.** Score each catalog action by keyword matches in its ID, description, tags, and path. Return up to five candidates with their parameters and a one-line description. Exclude private and blocked actions.
2. **`run_read_action(action_id, parameters)`.** Accept only `GET` actions from the session's catalog. Validate path and query parameters against the action's OpenAPI parameters: required fields, types, and enums. Build the URL from the catalog route, add the API key on the server, and send one request with a timeout.
3. **Response handling.** Require HTTP `200` and a JSON body. Before the model sees it, keep the top-level fields and the first rows of each list, with the total count, under a fixed size. The chat panel shows the action, status, and the summarized result.
4. **Result status.** `verified` when the response is `200` with JSON of the expected shape. `failed` with the reason for `4xx` responses, which also covers paid-plan gates. `unverified` for timeouts and `5xx` responses.
5. **Replay marks.** A verified read in the first turn of a new chat marks the action as replayed in the catalog and the export, like the registered workflows.
6. **Coverage run.** A script opens a fresh chat for each of the 61 parameter-free reads, using a prompt built from the action's description, and records which pass. A second pass uses IDs from those results to try reads that need a path ID.
7. **Tests.** Simulated catalog actions cover parameter validation, a rejected unknown action, a write attempted through the read tool, oversized responses, and each status.

**Expected result.** Coverage grows from 10 actions to an estimated 40 to 55, mostly reads. The exact number depends on what the free plan allows. With `gpt-5.4-mini`, the coverage run costs a few cents of model usage.

**Risks and mitigations.**

| Risk | Mitigation |
| --- | --- |
| Keyword search picks the wrong action | Return several candidates with descriptions so the model chooses, and show the chosen action in the panel |
| Large responses overflow the model's context | Summarize under a fixed size before the model sees the result |
| Account data reaches the model | Reads already return account data to the chat. Keep the summary minimal and exclude keys and session data |

### Part 2 · Safe writes

**Status** · Implemented in [app/catalog_writes.py](../app/catalog_writes.py), with the coverage run in [scripts/check_catalog_writes.py](../scripts/check_catalog_writes.py). Differences from the plan below:

- **Denylist instead of an allowlist.** Every documented `POST`, `PUT` and `PATCH` is offered unless its route matches `DENIED` (sends, schedules, removals, access, billing, senders, domains, imports); `DELETE` is never offered. An allowlist by area would have to be rewritten per product, while the denylist names kinds of side effects. 56 writes remain.
- **Confirmation in the app, not in a chat turn.** The proposal shows the exact request with Confirm and Cancel buttons, so the model can never confirm on the user's behalf by misreading a reply.
- **Writes without a confirming read can run, as unverified.** They are sent only after confirmation and never count as replays. 31 of the 56 have a verifying read.
- **Paid-plan areas are not pre-blocked.** Brevo's refusal is recorded with its reason, as for reads.

Original plan, estimated at 3 to 4 more hours, with higher risk because mistakes create real data:

1. **Allowlist.** Create and update on contacts, companies, deals, tasks, notes, and draft campaigns only.
2. **Confirmation.** Before any write, the chat shows the action and arguments and waits for the user to confirm in a separate turn.
3. **Verification.** Each allowed write names a read that confirms it, for example creating a deal and then reading that deal by ID. A write without a confirming read is not allowed.
4. **Single send.** Writes are never resent, as in [decision D7](decisions.md#d7--writes-are-never-resent-automatically).
5. **Blocked actions.** Sends, deletions, schedules, and paid-plan areas are marked blocked in the catalog with a reason the agent can explain.

### Acceptance criteria

- A fresh chat can find and run a parameter-free read it was never given as a registered tool, and the panel shows the action and a verified result.
- The read tool refuses any non-`GET` action, unknown IDs, and invalid parameters without calling Brevo.
- The exported catalog marks each read a fresh chat verified, and the summary reports the new coverage.
- Part 2 adds no write that lacks confirmation and a verifying read.

## 2. More private actions

- Repeat the guided capture for other signed-in-only actions, using the same capture, replay, and independent-read procedure as the [feasibility spec](private-action-feasibility.md).
- Retry the saved segment, which failed with a separate Python client, through the browser context's HTTP client that fixed form creation.
- Complete the sign-up form by recording the wizard's later calls (list, design, confirmation, activation) and verifying the form's final state.

## 3. Packaging with Docker

- Ship a `Dockerfile` and a `docker compose` file that run the app, the REST and MCP connections, the chat, and discovery of public contracts.
- **Caveat.** Private actions need a **visible** Chromium window, where the reviewer signs in and completes Brevo's device verification. A container has no display. Options:
  - Run the private sign-in on the host, outside the container.
  - Expose the container's browser through noVNC in the reviewer's browser. This adds a service and a port to secure.
  - Forward X11 from a Linux host. This does not work on macOS or Windows without extra tools.
- Until one of these is chosen, the README keeps the local setup as the supported path for private actions.

## 4. Persistent state with Redis

Today, sessions, catalogs, chats, and replay marks live in process memory and end on restart. Redis would hold:

- **Sessions and connection state**, with an expiry matching the current one-hour session lifetime. This lets the app restart or run several worker processes.
- **The discovered catalog and its replay marks**, so coverage accumulates across sessions instead of resetting.
- **Chat history and pending clarifications** for each session.
- **A short-lived cache of Brevo reads** such as contact attributes, lists, and senders. This saves Brevo calls, not model calls.

Keys need more care than other state. Keeping them in memory only, or encrypting them at rest with a key that never leaves the host, preserves the current guarantee.

Redis should not cache model answers or the results of writes. Requests differ almost every time, and replaying a cached "contact created" would report a write that never happened.

## 5. Lower model cost

These reduce model usage without caching answers:

- **Drop the second model call per executed turn.** Show the fixed summary, translated without a model call, and call the model only for ambiguous or partial results.
- **Keep the prompt prefix stable.** Instructions and tool definitions come first and do not change, so the provider's automatic prompt caching can apply.
- **Send fewer tools.** Use catalog search ([item 1](#1-generic-catalog-executor)) instead of sending every schema.
- **Skip the model for fixed examples.** Route the README's example prompts directly to their tools and keep the model for free-form requests.

## 6. Other improvements

- **Persistent browser profile.** Reuse a signed-in browser profile so private execution does not repeat device verification every session. Protect the profile directory like a credential.
- **Adapter interface.** Move the Brevo-specific pieces in the README's adapter table behind one interface, so a second product adds an adapter instead of editing several modules.
- **Model provider adapter.** Support more than one provider behind the existing `Model` class.
- **Live test suite.** An opt-in suite run against a dedicated test account would catch provider behavior that simulations miss, such as delayed list membership.
