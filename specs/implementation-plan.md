# Implementation plan

**Status** · Steps 1–10 are done.

Every acceptance criterion of the [take-home MVP](mvp.md) has evidence from a fresh chat with the real model and the reviewer's Brevo account: the [public REST workflow](../evidence/public-chat-evidence.json), the [MCP forms read](../evidence/mcp-chat-evidence.json), and the [private form creation](../evidence/private-chat-evidence.json). The remaining work is the reviewer handoff.

## Technology choices

| Area | Technology | Role |
| --- | --- | --- |
| Local app | Python, FastAPI, Uvicorn, and Pydantic | Run one local web process and validate connection inputs, tool arguments, and results. [FastAPI documentation](https://fastapi.tiangolo.com/) |
| Web interface | Jinja2, CSS, and plain JavaScript | Render Connect, Catalog, and Chat. Use a small amount of JavaScript for discovery progress and chat updates. [FastAPI templates](https://fastapi.tiangolo.com/advanced/templates/) |
| Agent | OpenAI Python SDK and Responses API | Expose structured function tools and return their results to the model. Select the model in local configuration and document the one used in the demo. [Function calling](https://developers.openai.com/api/docs/guides/function-calling) |
| REST executor | HTTPX | Run the five Brevo REST operations with explicit timeouts. Reuse the existing workflow's attribute resolution, list matching, and verification behavior. [HTTPX timeouts](https://www.python-httpx.org/advanced/timeouts/) |
| MCP executor | Streamable HTTP to the official Brevo MCP server | Validate the MCP key by discovering `forms_get_forms` and execute the registered read through `tools/call`. [Brevo MCP documentation](https://developers.brevo.com/docs/mcp-protocol) |
| Guided discovery | Playwright for Python with visible Chromium | Let the reviewer sign in and observe a manual action. Save only a sanitized capture. [Playwright network events](https://playwright.dev/python/docs/network) |
| State and tests | Server-side session memory, JSON files, `unittest`, and FastAPI `TestClient` | Keep keys and chat state in the local app session. Save catalog and sanitized evidence as JSON. Run automated tests with simulated upstream responses. [FastAPI testing](https://fastapi.tiangolo.com/tutorial/testing/) |

## Build steps and acceptance criteria

| Step | Deliverable | Accept when | Status |
| --- | --- | --- | --- |
| 1 | **App shell and Connect.** Add a repeatable local launch and wire URL recognition, Brevo REST credentials, and model configuration. [Connection spec](account-connection.md) | A clean launch recognizes supported Brevo URLs. Unsupported URLs make zero provider calls. The REST key passes a read-only check and the model passes its own check. Failures are visible and unavailable connections disable the write tool. | Done |
| 2 | **Catalog-backed public executor.** Load the saved catalog and implement the contact-and-list workflow using the five registered operations. [Executor contract](catalog-executor.md) | An exact list resolves uniquely before any write. A missing or ambiguous list causes zero writes. A pre-existing contact is left untouched on a create conflict. A separate contact read is required for `verified`. A partial result identifies the contact that was created. | Done |
| 3 | **Fresh public chat.** Connect structured model tool calls to the executor and render evidence from the result. [Public agent spec](public-agent.md) | A real model in a fresh chat calls the workflow from the Eduardo request or a paraphrase. The UI shows the tool, catalog actions executed, and the independent read confirming membership in the unique test list `Newsletter`. Use a fresh synthetic email on reruns if needed. | Done · [evidence](../evidence/public-chat-evidence.json) |
| 4 | **Discovery and catalog view.** Import the official OpenAPI contracts, show discovery progress, and link entries to their evidence. Add the visible browser capture path. [Discovery spec](catalog-discovery.md) | Each session starts with an empty catalog. A reviewer can start discovery, see the outcome of each of the four stages, and browse the saved catalog used by chat. Public entries remain available while a browser connection is pending. The form capture appears as UI evidence. | Done |
| 5 | **MCP connection and fresh-chat form read.** Add MCP key setup, import the registered forms tool, and execute it from chat. | A reviewer connects MCP and runs `list_forms` from a fresh chat with a model and without a REST key. The app records the returned form names and IDs. Disconnecting MCP disables the read while preserving any REST connection. | Done · [evidence](../evidence/mcp-chat-evidence.json) |
| 6 | **Private replay from chat.** Keep the signed-in browser context open and expose the captured form creation to a fresh chat. [Feasibility spec](private-action-feasibility.md) | A fresh chat creates a sign-up form with a new name through the browser context's HTTP client, without UI automation, and a separate forms listing confirms the name and ID. Closing the browser removes the tool. | Done · [evidence](../evidence/private-chat-evidence.json) |
| 7 | **Reviewer handoff.** Write the README and record the demonstrations with sanitized evidence. | A reviewer can install, configure, connect, browse, and run the public and private examples using their own account. Automated tests pass with no live credentials. Each demo records the prompt, selected tool, actions run, and result. Credentials and session data are absent from the shared repository and exports, and so is the private context folder. | Done · published from a fresh history |

## Added after the MVP

| Step | Deliverable | Accept when | Status |
| --- | --- | --- | --- |
| 8 | **Draft email campaign from chat.** [Email campaign spec](email-campaign.md) | The spec's acceptance criteria pass, including a live fresh-chat run with evidence. | Done · [evidence](../evidence/campaign-chat-evidence.json) |
| 9 | **Catalog reads with harvested IDs.** [Future work, part 1](future-work.md#part-1--reads) | A fresh chat runs a read it was never given as a registered tool. Reads that need one path value get a real value from the parent listing, and the coverage run records why the others were skipped. | Done · [evidence](../evidence/catalog-read-coverage.json) |
| 10 | **Confirmed catalog writes.** [Future work, part 2](future-work.md#part-2--safe-writes) | The model only proposes; the user confirms the exact request; the write is sent once and verified by a separate read. Deletes, sends and account changes are never offered. | Done · [evidence](../evidence/catalog-write-coverage.json) |

[Decisions](decisions.md) records why each step was built this way and which scope was reduced for time. [Future work](future-work.md) covers the items beyond step 8.

## Handoff checklist

- The README covers launch, configuration, the four chat actions and catalog reads, tests, and known gaps.
- Local credentials live in `env/.env`, which stays out of the shared repository. The automated tests never need them.
- The repository shared with reviewers leaves out `just-context-documents/`, the local environment file, and any history that contains credentials or session captures.
