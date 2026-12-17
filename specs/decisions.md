# Decisions and trade-offs

**Status** · Living record

This file records why the project is built the way it is. Each decision states the context, the choice, the alternatives considered, and the cost accepted. The brief allowed 72 hours, so several choices deliberately reduce scope. [Time-boxed scope](#time-boxed-scope) lists those reductions, and [future work](future-work.md) describes how each would be lifted.

## Technologies

### T1 · Python 3.12 or newer

- **Why.** Playwright, the OpenAI SDK, HTTP clients, and the OpenAPI tooling all have mature Python libraries. The feasibility scripts, the app, and the tests share one language and one environment.
- **Alternatives.** Node.js with TypeScript is equally strong for Playwright and web apps. Python kept the discovery scripts and the app in the same codebase without a second toolchain.
- **Trade-off.** Some Debian and Ubuntu installs lack the `venv` module by default, which the README documents.

### T2 · FastAPI and Uvicorn

- **Why.** Request validation through Pydantic models, a built-in test client, and little code for a JSON API with three views.
- **Alternatives.** Flask is smaller but validates less by default. Django brings an ORM, admin, and auth that a single-user local app does not need.
- **Trade-off.** FastAPI is async-first, but the handlers are synchronous because Playwright's synchronous API and the model calls run in threads. That is adequate for one reviewer, not for many concurrent users.

### T3 · Pydantic for every boundary

- **Why.** Tool arguments from the model are validated with strict models that forbid extra fields, check emails, and bound lengths. Keys arrive as `SecretStr`, so they are not printed by accident.
- **Alternatives.** Hand-written checks would be easy to get inconsistent across three workflows.
- **Trade-off.** Each tool has both a JSON schema for the model and a Pydantic model for the backend, and the two must be kept in step.

### T4 · Jinja2 templates, CSS, and plain JavaScript

- **Why.** Three views, no build step, nothing to install beyond Python.
- **Alternatives.** React or another framework would make the interface easier to grow, at the cost of a Node toolchain and a bundle.
- **Trade-off.** The page polls the server every 3 seconds instead of receiving pushed updates, and DOM code is written by hand.

### T5 · HTTPX for Brevo REST and MCP

- **Why.** Explicit timeouts, redirects off by default, and `MockTransport`, which lets the tests simulate Brevo REST and MCP without a network.
- **Alternatives.** `requests` has no built-in mock transport. The early feasibility scripts used `urllib`, which a private Brevo route rejected with HTTP `403`.
- **Trade-off.** None significant at this size.

### T6 · OpenAI Python SDK with the Responses API

- **Why.** Strict function schemas, a single tool call per turn, and `store=False` so conversations are not kept by the provider. See [D9](#d9--openai-responses-api-with-strict-function-calling).
- **Alternatives.** Other model providers offer equivalent tool calling. Agent frameworks such as LangChain would add abstraction between the model and the tool allowlist, which the backend must control exactly.
- **Trade-off.** The adapter is written for one provider.

### T7 · Playwright with a visible Chromium

- **Why.** Its network events capture the private action while the reviewer performs it, and its browser-context HTTP client sends private requests with the session cookies, without UI automation. See [D15](#d15--private-requests-use-the-browser-contexts-http-client).
- **Alternatives.** Selenium has weaker network capture. An intercepting proxy such as mitmproxy needs a trusted certificate on the reviewer's machine and records all traffic. Driving the Chrome DevTools Protocol directly would mean reimplementing what Playwright provides.
- **Trade-off.** Playwright's synchronous API is bound to one thread, so chat requests are queued to the browser thread. Chromium is a 130 MB download.

### T8 · MCP over Streamable HTTP with HTTPX

- **Why.** The app uses four protocol messages (`initialize`, the initialized notification, `tools/list`, and `tools/call`) for one tool, so a small client is enough and keeps every request visible. `jsonschema` validates arguments against the schema the provider advertises.
- **Alternatives.** The official MCP Python SDK would handle more of the protocol, and would be the choice for many tools.
- **Trade-off.** Protocol handling is maintained in [app/mcp.py](../app/mcp.py).

### T9 · PyYAML for the official OpenAPI

- **Why.** Brevo publishes its API definition as `swagger_definition_v3.yml`, which the import reads and hashes as provenance.
- **Alternatives.** Brevo's developer site also offers an OpenAPI 3.1 JSON. Either would work, and the YAML was the source first reviewed.
- **Trade-off.** The import uses `yaml.safe_load`, which is slower than JSON parsing, a cost paid once per discovery.

### T10 · JSON files and in-process memory for state

- **Why.** The catalog is a readable JSON file. Each session's catalog is also saved under `.runtime/`, which Git ignores. Keys, chats, and replay marks stay in memory.
- **Alternatives.** SQLite or Redis would persist state across restarts. Redis is in [future work](future-work.md#4-persistent-state-with-redis).
- **Trade-off.** A restart clears sessions, and reviewers reconnect.

### T11 · `unittest` with FastAPI's `TestClient`

- **Why.** It is in the standard library, so the suite needs no test dependency beyond the app's own.
- **Alternatives.** `pytest` has richer fixtures and output.
- **Trade-off.** More verbose setup in [tests/test_local_app.py](../tests/test_local_app.py).

## Architecture

### D1 · A local, single-process web app

- **Context.** Reviewers connect their own Brevo account and paste their own keys. The brief asks for a small web interface.
- **Decision.** One local Python process with FastAPI, Jinja2 templates, and plain JavaScript. Keys, chats, and catalogs stay in that process for the session.
- **Alternatives.** A hosted service would make the demo one click away, but it would hold reviewer's credentials on infrastructure they do not control. A single-page app framework would add a build step without adding capability at this size.
- **Trade-off.** One user per process, and state ends when the app restarts. Python also runs the discovery scripts, Playwright, and the tests, so the whole project uses one language.

### D2 · The catalog is a JSON document of business actions

- **Context.** A fresh agent needs to know which route to use, what to send, what comes back, and how to verify success.
- **Decision.** One JSON entry per action: ID, description, visibility, transport, authentication, route, the source's parameter and response schemas, preconditions, the verification read, and evidence. The export adds availability, replay marks, and a summary.
- **Alternatives.** A database or graph store would allow queries, but reviewers could not read or diff it. Embedding actions in a vector store would help search, but it would lose the exact contracts the executor needs.
- **Trade-off.** The full export is 1.4 MB and has no query layer. The agent finds actions through keyword search ranked by word rarity (D19). Embeddings used only to rank candidates, with the exact contracts still read from the JSON, would match phrasings the official descriptions do not use. They were not built, so search misses an action whose description shares no words with the request.

### D3 · Discovery combines three sources

- **Context.** The brief says public actions can rely on official documentation, while private actions need a capture.
- **Decision.** Import every operation from the official OpenAPI. Import the forms tool from Brevo's MCP `tools/list`. Observe one private action while the reviewer performs it in a visible, signed-in browser.
- **Alternatives.** An agent that explores the signed-in UI on its own could find more private actions. The brief rules out UI automation for replay, not for discovery, so this was a choice rather than a constraint. It was declined for three reasons. Exploring a real account means submitting forms to see which requests they make, and that creates records, triggers actions, or sends messages the reviewer did not ask for. Device verification needs a person at sign-in anyway. And a crawler can see a request without knowing which business action it serves or which read confirms it, which a person performing the action supplies. Importing a HAR file (the browser's export of every request on a page) would record session cookies, authorization headers, and personal data in request and response bodies, which the repository must not contain. The app's capture keeps only the observed route's method, path, status, and the body fields the action needs.
- **Trade-off.** Private discovery needs a person to perform the action once, so private coverage grows one guided capture at a time. Autonomous exploration would need a disposable test account, where side effects do no harm, and a way to label each captured request with the action it serves.

### D4 · Each session starts with an empty catalog

- **Context.** Discovery should visibly produce the catalog rather than show a prebuilt one.
- **Decision.** A new session has no actions. **Start discovery** fills it and shows four stages with their outcomes. If the live import fails, a bundled snapshot covering the chat workflows loads, and the stage is marked failed.
- **Alternatives.** Preloading the snapshot made the app look ready, but nothing was discovered. Failing hard without a fallback would block the demo on a network error.
- **Trade-off.** The chat cannot run the REST workflow until discovery runs. The REST key check uses the snapshot's route, so connecting works before discovery.

### D5 · Registered workflows instead of one tool per operation

- **Context.** The catalog has 328 actions. The model must not choose arbitrary routes or order writes incorrectly.
- **Decision.** Expose a small set of registered tools. Each tool maps to catalog actions and runs a fixed sequence of lookup, write, and verification in the backend. The model supplies only business arguments.
- **Alternatives.** One tool per operation would send 328 schemas to the model on every turn, which is costly and error-prone, and it would let the model chain writes without verification. A generic executor with catalog search is the scalable answer, described in [future work](future-work.md).
- **Trade-off.** The registered workflows cover only the brief's examples. Reads and then writes were later generalized: `search_catalog` and `run_read_action` let a fresh chat run any of the 123 documented reads outside the workflows while sending two tool schemas instead of 123 ([future work](future-work.md#part-1--reads)), and `search_write_actions` and `propose_write` do the same for writes ([part 2](future-work.md#part-2--safe-writes)).
- **Generic writes.** Hand-coding a workflow for each of the 328 actions does not scale, so writes were generalized too ([app/catalog_writes.py](../app/catalog_writes.py)). That gives the agent the freedom the registered workflows deny it, and it is the risk: a generic write lands in the reviewer's real account. The guarantees a workflow encodes by hand became rules for every write: the model only proposes, the backend validates the body against the OpenAPI, the user confirms the exact request in the app, the write is sent once, and a separate read of the written record decides `verified`. `DELETE` and routes that send, schedule, remove, or change access or billing are never offered. The registered workflows stay for the brief's examples, where hand-coded lookups (an existing list by name, the active sender) make the result more predictable.

## Execution and verification

### D6 · Success requires a separate read

- **Context.** An HTTP `2xx` response shows that a request was accepted, not that the requested state exists.
- **Decision.** Every workflow ends with an independent read: the contact read for list membership, the forms listing for a created form. Results are `verified`, `unverified`, or `failed`. Only a matching read produces `verified`.
- **Alternatives.** Trusting write responses would be faster and would have reported a false success in the first live test, where Brevo had not yet reflected a new membership.
- **Trade-off.** Extra requests and latency. Brevo can take seconds to reflect a membership, so the backend retries only the read, up to three times, waiting up to 6 seconds in total.

### D7 · Writes are never resent automatically

- **Context.** A timeout or an unconfirmed read does not mean the write failed.
- **Decision.** The backend sends each write once. Uncertain outcomes are `unverified` and keep any known record ID. Contact creation uses `updateEnabled: false`, so an existing contact is never modified, and form creation checks that the name is unused first.
- **Alternatives.** Automatic retries would hide transient errors and could create duplicates in the reviewer's account.
- **Trade-off.** Reruns need fresh test values, and a transient failure needs a person to check the account.

### D8 · Ambiguity stops before any write

- **Context.** List names in Brevo are not unique.
- **Decision.** Resolve the list by exact name. If none or several match, ask the user, and accept only an ID offered for that same pending request.
- **Alternatives.** Choosing the first match is simpler and can add a contact to the wrong list.
- **Trade-off.** One extra turn when names are duplicated.

## Model

### D9 · OpenAI Responses API with strict function calling

- **Context.** The model has to turn plain language into structured arguments for registered tools.
- **Decision.** Use the Responses API with `strict` function schemas, one tool call per turn, and `store=False`. The default model is `gpt-5.4-mini`, and `OPENAI_MODEL` changes it. Connecting the model runs a forced tool call to prove that the key and the model support function calling.
- **Alternatives.** A larger model would interpret more phrasings, at higher cost and latency. Because the backend owns routing, ordering, and verification, the model only extracts arguments, which a small model handles well.
- **Trade-off.** The model adapter is written for one provider. It is isolated in [app/agent.py](../app/agent.py).

### D10 · The model phrases results, the backend decides them

- **Context.** Reviewers write in different languages, and model text must never claim more than happened.
- **Decision.** After a tool runs, a second model call explains the structured result in the user's language under instructions to state only its status, IDs, and names. The execution panel always renders status and steps from the backend result. If the second call fails, a fixed summary is shown.
- **Alternatives.** Fixed English summaries only were reliable but ignored the user's language.
- **Trade-off.** Two model calls per executed turn. [Future work](future-work.md) lists ways to drop the second call.

## Connections and security

### D11 · Keys live only in server memory

- **Context.** The brief requires keeping passwords, API keys, and session data out of the repository, catalog, and examples.
- **Decision.** Keys are posted to the local server, validated, and held in memory for the session. They never enter the model's context, logs, the catalog, or exported evidence. Brevo passwords are typed only on Brevo's own page, and session cookies stay inside the browser context.
- **Alternatives.** Reading keys from an environment file would be convenient for the development but would invite committing them.
- **Trade-off.** Reviewers reconnect after each restart.

### D12 · Three authentication methods, each with its own scope

- **Context.** Brevo offers an API key, an MCP server key, and a signed-in session, and each unlocks different actions.
- **Decision.** Identify the product from its URL against the profiles in `products/` (Brevo is [products/brevo.json](../products/brevo.json)), then detect each method from what the product publishes: the API key from the OpenAPI `securitySchemes`, the MCP key from the endpoint's `401` Bearer challenge to an anonymous request, and the signed-in session from a password form on the sign-in page. Each method shows its evidence, or "Not confirmed" with the reason. Each connection is validated independently, and a chat tool is available only when its own connection is ready.
- **Alternatives.** A list of methods in the code was simpler but said nothing about the product. Probing any URL for an OpenAPI or MCP endpoint at well-known paths would need no profile, but it is heuristic (Brevo's OpenAPI lives at `/v3/swagger_definition_v3.yml`, which no common path finds) and a server fetching arbitrary URLs needs SSRF protection. Asking for every credential up front would block reviewers who only want the public demo.
- **Trade-off.** A new product needs a profile, a small JSON file, but no code for identification and detection. Identification makes three network requests, and an unreachable source leaves its method unconfirmed rather than hidden.

### D13 · The forms read goes through Brevo's MCP server

- **Context.** The public REST OpenAPI has no forms endpoints, but Brevo's official MCP server lists forms.
- **Decision.** Import `forms_get_forms` from `tools/list`, validate arguments against its advertised schema, and expose it as `list_forms`.
- **Alternatives.** Using only the signed-in forms route would make a public capability depend on a private session.
- **Trade-off.** One more key. It also shows that the catalog handles a second transport.

## Private action

### D14 · The private action is sign-up form creation

- **Context.** The brief requires at least one private action that a fresh agent replays programmatically and verifies.
- **Decision.** Create a sign-up form. It is available on the free plan, has no public API equivalent, and has an independent read in the forms listing.
- **Alternatives.** Saved segment creation passed the UI control, but the backend replay received HTTP `403`. Marketing folder creation was blocked by a paid-plan gate.
- **Trade-off.** The replay sends only the creation call that the UI makes first. Brevo lists the result as a Standard form, but the wizard's later steps (list, design, confirmation, activation) are not replayed. The feasibility spec accepted the persisted form as the scope, and completing the wizard was deferred for time.

### D15 · Private requests use the browser context's HTTP client

- **Context.** The brief forbids clicking through or automating the Brevo UI during replay.
- **Decision.** Keep the signed-in Playwright context open and send the captured request through its HTTP client, which carries the session cookies. The app never clicks or types in the Brevo page during replay. Playwright's synchronous API must run on the browser's thread, so chat requests are queued to that thread, and the chat releases its session lock while it waits.
- **Alternatives.** Copying cookies into a separate Python client received HTTP `403`. Driving the UI would violate the brief.
- **Trade-off.** A visible browser must stay open while chatting, and sign-in, including device verification, repeats each session.

### D16 · `both` is assigned only from observed routes

- **Context.** The brief asks to label actions public, private, or both.
- **Decision.** `public` means a documented route, `private` means observed only in the signed-in product, and `both` means both were identified for one capability. Listing forms is `both`: MCP exposes it publicly, and the signed-in app's forms route was observed during capture and is used to verify form creation.
- **Alternatives.** Inferring `both` from names alone would overstate private coverage.
- **Trade-off.** Few `both` labels, because only routes the app actually observed count.

## Evidence and testing

### D17 · Fresh-chat evidence is strict

- **Context.** The brief asks to mark which actions a fresh agent repeated.
- **Decision.** A replay counts only when it is the first turn of a new chat and verifies. The REST demo evidence is recorded only for the brief's Eduardo example. All evidence excludes keys, cookies, and header values.
- **Alternatives.** Counting any successful call would mark actions that ran with conversation context.
- **Trade-off.** Reviewers must open a new chat for each demonstration.

### D18 · Automated tests simulate every external service

- **Context.** Reviewers must be able to run the tests without credentials.
- **Decision.** `unittest` with FastAPI's `TestClient` and simulated Brevo REST, Brevo MCP, the model, and the signed-in browser.
- **Alternatives.** Live integration tests would catch provider behavior, but they need accounts and create real data.
- **Trade-off.** Provider behavior such as delayed membership and the `403` from copied cookies was found only in manual live runs. Those runs are recorded in `evidence/`.

## Agent design

### D19 · Meta-tools for the long tail, registered tools for the core

- **Context.** The brief rewards how much of the catalog a fresh agent replays, and the catalog has 328 actions. A tool per action does not scale, so most actions run through meta-tools: the agent searches the catalog, then calls one generic tool (`run_read_action`, `propose_write`) whose strict schema admits only what the search returned.
- **Decision.** Keep both. Registered tools cover the brief's examples and the private action, where a wrong choice is costly and the steps are known: lookups, the no-update guard, the ambiguity stop and the verifying read are hand-coded. Meta-tools cover everything else. Each meta-tool result is still checked by the backend: documented parameters, a verifying read for writes, and an answer checked against the result.
- **Alternatives.** Only registered tools would be predictable and cheap, but they would cover about a dozen actions. Only meta-tools would cover the brief's examples too, but with the variance below on the flows a reviewer tries first. At the far end, a fully generic agent would read the documentation and compose any HTTP request itself, with no catalog in between. It would reach every route, including undocumented ones, but nothing would check what it sends: no parameter validation, no list of denied routes, no verifying read tied to the action. Here the catalog is that check: the model can only pick what search returned, and the backend builds the request from the action's contract.
- **Trade-off.** Discovery quality moves from code to search and documentation, and it fails quietly. Asked "is there a user named Eduardo?", the agent read one empty list and answered no: the right listing, `GET /contacts`, has a short official description ("Get all the contacts") and ranked outside the five candidates, and the filter syntax was cut from its parameter description. The read was `verified` and the answer passed its check, because verification proves that Brevo returned what was asked, not that the right thing was asked. The same question also gave different answers in two chats, and a turn costs three or more model calls instead of one or two. The fixes are generic rather than per action: search always offers the listing of a collection the query names, parameter descriptions keep their examples, and the agent never infers absence from a partial read.
- **Private actions are not generic yet.** The meta-tools cover public routes only, because they validate against the OpenAPI. A private route has no published schema: its only contract is the captured request, so the backend cannot check a body the model proposes against anything but that one example. Each private action is therefore hand-coded ([app/private.py](../app/private.py)), with its payload, guards, and verifying read. A generic private executor would turn each capture into a template, let the model fill only the fields that varied across captures, and require a verifying read recorded with the capture. That needs several captures per action, which guided discovery (D3) produces slowly. For an unfamiliar product, this is the part of the hybrid that scales least.
- **Cost is not measured yet.** A meta-tool turn costs three or more model calls, against one or two for a registered workflow, but only one workflow turn has recorded token usage (575 input and 78 output tokens in [the public chat evidence](../evidence/public-chat-evidence.json)). The coverage scripts do not record tokens or latency, so the price of reach is stated, not measured.
- **How coverage is measured.** The coverage scripts use each action's own description as the prompt ("Get all the contacts."), so search matches it almost for free. The replay count shows that an action runs end to end from a fresh chat; it does not show that the agent finds it from a reviewer's own words. A set of natural prompts with the expected action, run as a live regression, would measure that. Paths that repeat and verify, such as finding a contact by name, can then be promoted to saved workflows: cheaper, deterministic and testable.

## Time-boxed scope

The 72-hour limit shaped these reductions. The README's known gaps summarize them.

| Reduced scope | Reason | How it would be lifted |
| --- | --- | --- |
| Deletes, sends, schedules and account changes do not run from chat | They are hard or impossible to undo in a real account (D5) | Per-action confirmation with an explicit warning, and a sandbox account for replay |
| Coverage is measured with each action's own description as the prompt | The scripts replay every action without hand-written prompts (D19) | A set of natural prompts with the expected action, run as a live regression |
| Private actions are hand-coded, one at a time | A private route has no schema to validate a proposed body against (D19) | Several captures per action, a template of the fields that vary, and a generic private executor |
| Private discovery is guided by a person | Autonomous exploration of a real account has side effects (D3) | A disposable test account and labelling of each captured request |
| Search is keyword-only | Enough for the official descriptions within the time limit (D2) | Embeddings to rank candidates, with contracts still read from the JSON |
| Model cost and latency are not recorded | Coverage runs record outcomes, not usage (D19) | Record tokens and time per turn in the coverage scripts |
| 25 allowed writes have no verifying read | Brevo documents no read for the written record | Map each to a listing that shows it, or accept them as unverified |
| One private action | Each private candidate needs capture, replay, and an independent read | Repeat the guided capture for more signed-in actions |
| Form wizard not replayed after creation | The feasibility spec accepted a persisted form | Record and replay the remaining wizard calls |
| Email campaigns are created as drafts only | Sending uses credits and reaches real recipients | Allow scheduling or test sends with explicit confirmation |
| Sessions in memory, sign-in each session | Simplest secure design for one local reviewer | Persistent session store and browser profile ([future work](future-work.md)) |
| Brevo-specific adapter code in several modules | One product was required | Adapter interface; see the README's adapter table |
