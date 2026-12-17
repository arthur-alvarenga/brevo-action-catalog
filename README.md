# Brevo Action Catalog

A local take-home app for connecting a Brevo account, discovering its actions, and running public and private actions through a fresh chat.

| Chat action | Kind | Route | Connection | Fresh-chat evidence |
| --- | --- | --- | --- | --- |
| Create a contact and add it to a list | public | 5 Brevo REST operations | Brevo API key | [public-chat-evidence.json](evidence/public-chat-evidence.json) |
| Create a draft email campaign | public | 3 Brevo REST operations | Brevo API key | [campaign-chat-evidence.json](evidence/campaign-chat-evidence.json) |
| List sign-up forms | public | Brevo MCP `forms_get_forms` | Brevo MCP key | [mcp-chat-evidence.json](evidence/mcp-chat-evidence.json) |
| Create a sign-up form | private | Captured `POST /forms-api/forms` | Signed-in browser session | [private-chat-evidence.json](evidence/private-chat-evidence.json) |
| Any documented read | public | 123 more `GET` operations, found through catalog search | Brevo API key | [catalog-read-coverage.json](evidence/catalog-read-coverage.json) |
| Any allowed create or update | public | 56 `POST`, `PUT` and `PATCH` operations, found through catalog search and sent only after you confirm | Brevo API key | [catalog-write-coverage.json](evidence/catalog-write-coverage.json) |

**Identify product** matches the URL against the product profiles in [products/](products/) and then detects each authentication method from what the product publishes: the API key from the OpenAPI `securitySchemes`, the MCP key from the endpoint's `401` Bearer challenge, and the signed-in session from the password form on the sign-in page. **Connect** lists each method with its evidence (or **Not confirmed** and the reason), what it unlocks, and where to get it. Keys go only to the local server, stay in its memory for the session, and never reach disk, logs, the catalog, exported evidence, or the model's context.

The catalog labels each action `public` (documented API route), `private` (observed only in the signed-in product), or `both`. Listing forms is `both`: Brevo MCP exposes it publicly, and the signed-in app uses `GET /forms-api/forms`, which the private executor also uses to verify form creation. **Download catalog** exports the discovered catalog with each action's availability, evidence, and fresh-chat replay marks.

The [exported catalog](catalog/brevo-catalog.json) holds 328 actions (326 public, 1 private, 1 both). **Fresh chats replayed and verified 64 of them** against a real free account, in four sessions that `summary.replay_sessions` lists and each action names in `fresh_chat_source`:

| Session | Verified in a fresh chat | Evidence |
| --- | --- | --- |
| App session with the REST key, the MCP key, and the signed-in browser | 7: the 5 REST contact and list operations, `list_forms` (MCP, both), `create_signup_form` (private) | [public](evidence/public-chat-evidence.json), [MCP](evidence/mcp-chat-evidence.json), [private](evidence/private-chat-evidence.json) |
| [Campaign run](#try-the-public-workflow) through `scripts/check_campaign.py`, REST key only, `gpt-5.4-mini` | 3: `list_senders`, `create_email_campaign` (draft, never sent), `get_email_campaign` | [campaign](evidence/campaign-chat-evidence.json) |
| [Read coverage run](#try-a-catalog-read) through catalog search, REST key only, `gpt-5.4-mini` | 44 documented reads: account, senders and their IPs, campaigns, templates, segments, folders and their lists, list members, contact campaign stats, CRM deals, companies, tasks, notes, files, pipelines, automation, reports, and more | [catalog-read-coverage.json](evidence/catalog-read-coverage.json) |
| [Write coverage run](#try-a-catalog-write) through catalog search, REST key only, `gpt-5.4-mini` | 10 documented writes: create and rename a contact folder and a contact list, create and rename a CRM company, create a CRM deal, add and edit a CRM note, rename a draft email campaign | [catalog-write-coverage.json](evidence/catalog-write-coverage.json) |

The read run recorded 17 reads that the free plan refuses (Master account, WhatsApp, Ecommerce, coupons, custom roles) and 3 that Brevo answered with HTTP `500`; the write run recorded one rename that Brevo accepted but no read could confirm. Each keeps its reason in the catalog. [catalog/brevo.json](catalog/brevo.json) is the smaller offline snapshot that discovery falls back to.

## Run locally

Python 3.12 or newer is required. From the repo root:

```bash
make up      # the first run creates .venv, installs requirements and Chromium, then starts the app
make down    # stops it
```

`make up` runs the app in the background at http://127.0.0.1:8000 and writes its PID and log to `.runtime/`. `make status`, `make logs`, `make restart` and `make test` do what they say; `PORT=8001 make up` changes the port. Without `make`, the same steps are:

```bash
python3 -m venv .venv
source .venv/bin/activate
python -m pip install -r requirements.txt
python -m playwright install chromium
python -m uvicorn app.main:app --host 127.0.0.1 --port 8000
```

On Debian or Ubuntu, `python3 -m venv` fails if the `python3-venv` package for your Python version is missing. Install it, or create the environment with `python3 -m venv --without-pip .venv` and bootstrap pip with the official `get-pip.py`.

Open [the local app](http://127.0.0.1:8000). Chromium is needed for guided discovery. The public flow works through REST.

The chat uses the OpenAI Responses API with function calling. The default model is [`gpt-5.4-mini`](https://developers.openai.com/api/docs/models/gpt-5.4-mini). Set `OPENAI_MODEL` before launching to use another supported model. The keys entered in Connect stay in server memory for the local session. Restarting the app requires a new connection.

## Try the public workflow

1. In **Connect**, identify `https://www.brevo.com`. Enter a Brevo API key from **SMTP & API → API Keys** in your own account. Enter an OpenAI project API key in **OpenAI API key**.
2. In **Catalog**, select **Start discovery**. Each session starts with an empty catalog. Discovery imports every operation in the official Brevo OpenAPI, adds the forms tool and the saved private capture, then validates and saves the catalog. Each of the four stages shows its own outcome. If the live import fails, the stage is marked failed and the bundled [snapshot](catalog/brevo.json) is loaded so the chat workflow still works. The chat runs the registered workflows and, through catalog search, any documented read (`GET`) and any allowed create or update after you confirm it. Deletes, sends, schedules and account changes stay documented contracts that the chat does not execute.
3. In Brevo, have one test list named `Newsletter` and an unused synthetic email. In **Chat**, start a new chat and select **Use Eduardo example**. If the example email already exists, use a fresh synthetic address. The workflow does not update existing contacts.
4. Inspect the execution details. The contact read independently confirms the name and membership. The Eduardo example in a fresh chat enables a sanitized evidence download when it succeeds. If the address already exists, change only the address to a unique `eduardo-<suffix>@example.com` to retain the export.

To try the campaign workflow, open a new chat and select **Use campaign example**. The agent picks the account's active sender (or asks when there are several), creates the campaign as a draft, and confirms its name, subject, sender, and draft status with a separate read. It never sends or schedules. A verified run in a fresh chat enables **Download campaign evidence**. See the [campaign spec](specs/email-campaign.md).

To repeat the live run without the browser, run `python scripts/check_campaign.py` with `BREVO_API_KEY` and `OPENAI_API_KEY` set (see [Try a catalog read](#try-a-catalog-read)). It opens a fresh chat, sends the campaign example with a unique name, and saves the app's export to [evidence/campaign-chat-evidence.json](evidence/campaign-chat-evidence.json). The recorded run created draft #5 and confirmed its name, subject, sender, and draft status with a separate read.

The [REST example](evidence/public-brief-example.json) is evidence from the real Brevo smoke script. The [fresh-chat evidence](evidence/public-chat-evidence.json) records a separate run through the app with the real OpenAI model and Brevo account.

## Try a catalog read

Any of the 128 documented reads can run from chat: 5 run inside the registered workflows, and the other 123 run without a registered tool. The agent calls `search_catalog` with keywords, picks one of up to five candidates, and calls `run_read_action` with its parameters. The candidates always include the listing of a whole collection the query names (`GET /contacts` for *contacts*), because only that listing can show whether a record exists, and the agent is told never to infer absence from a partial read such as one list. The backend accepts only `GET` actions from the session's catalog, validates path and query parameters against the OpenAPI (required fields, types, enums, and bounds), adds the API key itself, and sends one request. `run_read_action` is a strict schema built from the search results, so the model cannot name an action or parameter that search did not return. A path ID must come from the user or from an earlier read; the agent may chain a listing and a detail read in one turn. The final answer is structured output that the backend checks against the result before showing it. Large responses are cut to the top-level fields and the first rows of each list before the model sees them.

1. Connect the Brevo API key and the model, then run discovery so the catalog holds every documented operation.
2. In a new chat, ask for something like *Show my account plan and credits* or *List my senders*. The execution details show the search, the chosen action and route, the parameters, and the summarized response.
3. In **Catalog**, the action shows the outcome of its latest chat read. A verified read in the first turn of a new chat marks it **Verified in a fresh chat**, and the export lists it.

Results are `verified` for HTTP `200` with JSON of the documented shape, `failed` for `4xx`, and `unverified` for timeouts and `5xx`. Some areas (Ecommerce, Master account, WhatsApp, Loyalty) need a paid plan. Brevo refuses them on a free account, and the catalog records the read as failed with **plan or API key permissions** as the reason, so the gate is visible instead of hidden.

To measure coverage against your own account, run the replay script. It opens a fresh chat for each parameter-free read. For each read that needs one path value (a list ID, a campaign ID, a user's email), it first calls the parent listing directly, such as `/contacts/lists` for `/contacts/lists/{listId}`, and takes the field that matches the parameter's name; the fresh chat then gets only that value and must still find and run the read itself. It writes [evidence/catalog-read-coverage.json](evidence/catalog-read-coverage.json) with action IDs, statuses, and reasons, replaces each harvested value with a placeholder, and merges the session's export into `catalog/brevo-catalog.json` (`--export`) without dropping marks from other runs. Last run: 72 reads replayed, 44 verified, 17 refused by the plan, 3 Brevo `500` errors, 4 turns where the model answered without reading. Of the 49 reads that need a value, 14 got one and 10 verified; the other 35 had an empty listing on this account (17), a listing the plan refuses (10), or no listing to take it from (8).

```bash
cp env/.env.example env/.env    # once, then fill in the keys
set -a; . env/.env; set +a
python scripts/check_catalog_reads.py            # add --limit 5 for a quick trial
```

## Try a catalog write

Hand-coding 328 actions does not scale, so writes also run from the catalog. The guarantees the registered workflows encode by hand become rules that hold for every write:

- **The model only proposes.** It calls `search_write_actions`, then `propose_write` with the action, its parameters, and a JSON body. The backend checks that search offered the action, that every path ID appeared in the conversation, and that the body matches the OpenAPI request schema. The chat then shows the exact request with **Confirm and send** and **Cancel**. Nothing reaches Brevo until you confirm, and a new message drops an unconfirmed proposal.
- **One send, never resent.** A timeout or a `5xx` is `unverified`, because the write may have landed.
- **A separate read decides success.** After a `POST`, the backend reads the record by the ID Brevo returned; after a `PUT` or `PATCH`, it reads the same resource. Every sent field the read shows, at the same path or one object down (the CRM returns a sent `name` as `attributes.name`), must match. A `POST` whose record is found counts as `verified` even when no field can be compared; an update needs at least one matching field. Without a read, the result stays `unverified` and is not a replay.
- **Never offered.** `DELETE`, and any route that sends or schedules messages, removes or unlinks records, or changes access, billing, senders, domains or imports (`DENIED` in [app/catalog_writes.py](app/catalog_writes.py)). That leaves 56 writes, 31 of them with a verifying read.

1. Connect the Brevo API key and the model, and run discovery.
2. In a new chat, ask for something like *Create a contact folder named Test* or *Rename the CRM company 6b2… to Acme*. Review the request in the execution details and select **Confirm and send**.
3. The execution details show the write, the verifying read, and which fields matched. A verified write confirmed from the first turn of a new chat marks the action **Verified in a fresh chat**.

To record write coverage, run `python scripts/check_catalog_writes.py --campaign-id <a draft campaign ID>` with the same environment as the read script. Each scenario is a fresh chat; the script confirms each proposal as a user would. It creates records named `monarch-write-<tag>` (a contact folder and a list in it, a CRM company, deal and note), renames or edits each, and renames the given draft campaign. It never deletes, sends or schedules. Last run: 11 confirmed writes, 10 verified; renaming the deal stayed `unverified` because Brevo reads a deal's name back as `deal_name`, so no sent field could be compared.

## Try the MCP form read

1. In **Connect**, identify the Brevo URL and validate your OpenAI key. Generate a Brevo key with **Create MCP server API key** enabled and paste it into **Brevo MCP**. [Brevo MCP guide](https://developers.brevo.com/docs/mcp-protocol)
2. In **Catalog**, open **List forms** to inspect the schema discovered from Brevo's `forms_get_forms` tool. An MCP-only connection can run this read.
3. In a new **Chat**, select **Use forms example** and send it. The app shows each returned form's name and ID. The evidence download records the action, filter, and result count while keeping form names and IDs in the chat view. The [MCP chat evidence](evidence/mcp-chat-evidence.json) records a run with the real model and Brevo MCP.
4. Select **Disconnect MCP**. The forms read leaves the chat, and a validated REST connection keeps the contact workflow available.

## Try guided discovery and the private action

Creating a sign-up form has no equivalent in Brevo's public API. The app discovers it from the signed-in product and replays it from chat.

1. In **Connect → Brevo sign-in · private actions** or in **Catalog**, select **Open Brevo sign-in**. Sign in to your own account in the visible Chromium window and complete any device verification Brevo requests.
2. Open **Marketing → Forms**. When the forms list loads, the app sends one programmatic read through the browser session. The sign-in card shows **Ready**, and the **Observe a signed-in action** stage reports that the session is ready for private execution.
3. To capture the action again, create a subscription form named `monarch-form-discovery`, then return to the list. The stage confirms the capture, and the form's catalog entry offers the sanitized download. Without a new capture, discovery loads the [saved verified capture](evidence/playwright-form-creation.json) and labels it as saved.
4. Keep Chromium open. Validate the OpenAI key in **Connect**, start a new **Chat**, and select **Use private example**. The example uses a unique form name.
5. The agent calls `create_signup_form`. The backend checks that the name is unused, sends one `POST /forms-api/forms` through the browser context's HTTP client with the session cookies, then confirms the new name and ID in a separate forms listing. It never clicks or types in the Brevo UI. A verified run in a fresh chat enables **Download private action evidence**.

Closing Chromium or disconnecting removes the private tool from the chat. The [feasibility probe](evidence/private-replay-probe.json) records the first programmatic replay. See the [private feasibility spec](specs/private-action-feasibility.md).

## Tests

```bash
make test    # or: python -m unittest discover -s tests -v
```

The app tests simulate Brevo REST, Brevo MCP, the signed-in browser session, and the model. [tests/test_catalog_reads.py](tests/test_catalog_reads.py) covers search, parameter validation, refused writes, statuses, and response summaries. [tests/test_catalog_writes.py](tests/test_catalog_writes.py) covers the allowed writes, body validation, the verifying read, and single sends; the app tests cover proposal, confirmation, cancellation, and replay marks. Use your own credentials in the app for a live end-to-end run.

## Known gaps

- **Private form completeness.** The replay sends the creation call the UI makes first. Brevo lists the result as a Standard form, but the later wizard steps (list, design, confirmation, and activation) are not replayed. The feasibility spec accepted the initial create call as the scope.
- **Coverage.** 64 of 328 actions are verified in fresh chats. Most of the rest are out of reach on this account, not unsupported: 42 deletes and the sends, schedules and account changes are never offered to the chat; paid-plan areas fail on a free account and are recorded as such; 17 reads need a record from an empty listing; and 25 allowed writes have no documented read to confirm them, so they can run but stay `unverified`. The write run covered 10 of the 31 verifiable writes; more scenarios would raise it, and seeding the empty listings with the writes would unlock their detail reads.
- **How coverage is measured.** The coverage scripts prompt each fresh chat with the action's own description, so they show that an action runs end to end, not that the agent finds it from a reviewer's own words. Meta-tools trade predictability for reach; [D19](specs/decisions.md#d19--meta-tools-for-the-long-tail-registered-tools-for-the-core) records what that costs and how it is mitigated.
- **Private session.** Private execution needs a visible sign-in with device verification in each app session. Sessions, keys, and chats live in server memory and end when the app restarts.
- **One private action.** Only form creation is replayed. A saved-segment replay received HTTP `403` and stays recorded as unverified.
- **Offline fallback.** If the live OpenAPI import fails, discovery loads a bundled snapshot that covers the chat workflow only.

## With more time

The [future work spec](specs/future-work.md) details each item:

1. **Wider write coverage.** Run more write scenarios, seed the empty listings so their detail reads can run, and map renamed fields (`name` to `deal_name`) per action so more updates verify.
2. **More private actions.** Complete the form wizard and capture more signed-in actions.
3. **Docker.** Package the app. The visible sign-in browser needs the host, noVNC, or X11 forwarding.
4. **Redis.** Persist sessions, the catalog, replay marks, and chats across restarts, and cache Brevo reads.
5. **Lower model cost.** Drop the second model call per turn, keep a stable prompt prefix for provider caching, and send fewer tools.

## Why it is built this way

[decisions.md](specs/decisions.md) records each design decision with its context, alternatives, and trade-off. It also lists the scope reduced to fit the 72-hour limit.

## Adapting to another product

The catalog format, discovery stages, chat loop, and verification rules are product-neutral. These parts are Brevo-specific and would change for another product:

| Concern | Where it lives |
| --- | --- |
| Hostnames, OpenAPI and MCP URLs, sign-in page, and where to get each key | A profile in [products/](products/), such as [products/brevo.json](products/brevo.json). No code: [app/product.py](app/product.py) identifies the product and detects its methods from the profile |
| Operations behind the chat workflows | `REST_ACTIONS` in [scripts/build_public_catalog.py](scripts/build_public_catalog.py) |
| The MCP forms tool | [app/mcp.py](app/mcp.py) |
| Signed-in route to observe, its test name, and the confirmation read | `FormCapture` in [app/discovery.py](app/discovery.py) |
| Private request payload and verification | [app/private.py](app/private.py) |
| Contact-and-list workflow, including first-name attribute mapping | [app/public.py](app/public.py) |
| Catalog reads: API base URL, credential header, and plan-gate wording | [app/catalog_reads.py](app/catalog_reads.py) |
| Catalog writes: the routes never offered | `DENIED` in [app/catalog_writes.py](app/catalog_writes.py) |

A new product needs a profile for identification and detection; a test runs a second, data-only profile through both. The remaining rows are per-product code. The campaign workflow lives in [app/campaign.py](app/campaign.py). The registered workflows are written per product. Catalog reads and writes need no per-action code, so another product's come from its OpenAPI alone.
