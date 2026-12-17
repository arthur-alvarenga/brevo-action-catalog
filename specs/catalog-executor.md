# Catalog and executor contract

**Status** · Implemented

## Scope

Expose the Brevo operations required to find lists, create a contact, add it to a list, and verify membership, and to create and verify a draft email campaign ([campaign spec](email-campaign.md)). Read the connected account's contact attributes before assigning a first name. The MVP also exposes the public `list_forms` read through Brevo's official MCP server. The private `create_signup_form` action replays the captured form creation through a signed-in browser session. See the [private feasibility spec](private-action-feasibility.md).

## Catalog contract

- Give each action a stable ID, business description, visibility, transport, and source. Preserve REST parameters, request and response schemas, status codes, errors, and referenced components from the official OpenAPI. Record the input document's hash and the operation ID used for each action.
- Record MCP tool names and provider-declared input schemas from `tools/list`. When the provider supplies no output schema, distinguish fields observed in a real response from declared contracts.
- Mark availability from the actual connection. A REST API key enables the REST actions under its permissions. The Brevo MCP token enables the verified MCP read. A signed-in browser session that passed the programmatic read enables the private action. Represent missing permissions or connection failures explicitly.
- Record each private action with its sanitized capture: method, origin, path, request fields, response fields, and the separate read that confirmed it. Exclude cookies, header values, and personal data.
- Import every documented REST operation during discovery. Reads outside the registered workflows are marked `chat_read` and record their latest chat outcome. Other operations are documented contracts that the chat does not execute.

## Executor contract

- Build chat tools from registered workflows whose underlying actions are present in the saved catalog and available to the connection. The [public agent spec](public-agent.md) defines the first workflow and the arguments exposed to the model. The backend validates those arguments, constructs requests from catalog entries, and injects credentials outside the model context.
- Register `list_forms` against the cataloged `forms_get_forms` tool. The executor validates arguments against the advertised schema and uses MCP `tools/call` with the connected account's token. Expose only the registered forms read from the server's tool list. A protocol or tool error produces a failed read even if the HTTP response succeeded.
- Register `create_signup_form` against the captured route. The executor validates the name, checks the forms listing to confirm the name is unused, sends one `POST` through the browser context's HTTP client, and confirms the new name and ID in a separate listing. It never resends a write. A rejected write is `failed`, and an unconfirmed write keeps its form ID as `unverified`.
- Resolve an exact list name uniquely before writing. Read the account's attribute definitions to map the requested first name to the actual field. Confirm the name and membership with a separate contact read after writing. Brevo can take a few seconds to reflect a new membership, so retry only that read, up to three times.
- Expose every public REST read (`GET`) through two tools. `search_catalog` returns up to five read candidates with their parameters. `run_read_action` accepts only a `GET` action from the session's catalog, validates path and query parameters against the OpenAPI (required, type, enum, no unknown names), escapes path values, injects the API key, and sends one request with a timeout. Unknown actions, writes, and invalid parameters are refused without calling Brevo. HTTP `200` with JSON whose top level matches the documented response schema (container type, required fields, field types; `$ref` and `allOf` resolved, nulls accepted) is `verified`, and a mismatch is `unverified` with its details; `4xx` is `failed` with a reason, including `plan_or_permission_required`; timeouts and `5xx` are `unverified`. The model sees a summary under a fixed size with credential-like fields removed. See [future work](future-work.md#part-1--reads).
- Constrain the model around catalog reads. `run_read_action` is offered only after a search, as a strict schema whose branches admit only the actions that search returned and their documented parameters, so the provider rejects invented action IDs, parameter names, and enum values while generating. A path ID is sent only if it appeared in the user's messages or in an earlier read of the conversation; otherwise the request goes back to the model without calling Brevo. One turn can chain up to six searches and reads, for example a listing and then a detail read.
- Check every phrased answer. The model returns a `FinalAnswer` (Pydantic, structured output) with its status, text, and cited values. The backend rejects it when it claims success for a result that is not verified, or when a cited value, number, or email is absent from the result and the user's messages. A rejected answer is retried once with the reason, then replaced by the fixed summary. The answer language is detected from the user's message and stated to the model.
- Emit a structured outcome with the action ID, `verified`, `unverified`, or `failed`, known record IDs, and verification or error evidence. The UI renders this outcome. An HTTP success response alone is insufficient to verify membership.

## Acceptance for this milestone

- Import the official public contracts and preserve success and error responses. The bundled [snapshot](../catalog/brevo.json) keeps only the chat workflow routes for the offline fallback. Verify the contact and list flow against a real account using synthetic data. The [REST smoke test](../evidence/public-workflow-smoke.json) confirms both the first name and membership.
- Verify the MCP read from a fresh chat in the app using only an MCP connection and a model. [Evidence](../evidence/mcp-chat-evidence.json) · [provider control](../evidence/form-creation-control.json)
- Verify the private form creation from a fresh chat through the signed-in session. [Evidence](../evidence/private-chat-evidence.json)
