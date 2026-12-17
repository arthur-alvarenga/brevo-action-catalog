# Chat agent for public Brevo actions

**Status** · Implemented

The public chat supports a REST contact-and-list workflow and a read of sign-up forms through Brevo MCP. Both are backed by the [saved catalog](../catalog/brevo.json). The REST workflow has [live fresh-chat evidence](../evidence/public-chat-evidence.json). The chat also exposes the private `create_signup_form` tool when a signed-in browser session is ready. Its contract is in the [executor spec](catalog-executor.md). The MCP read has [provider control evidence](../evidence/form-creation-control.json) and a [fresh-chat run](../evidence/mcp-chat-evidence.json).

## What the agent sees

On each chat turn, the backend loads the saved catalog and builds the available tool definitions for the connected account. The first tool, `create_contact_and_add_to_list`, is available when the REST connection is validated and discovery has put its five action IDs in the catalog. Its schema requires a first name, an email address, and an existing list name. The agent asks for missing information before calling it. The tool also accepts an optional `selected_list_id` when resuming an ambiguous lookup. The backend checks that ID against the choices recorded for the pending request and the connected account. A fresh chat starts with an empty conversation and receives its tools from the saved catalog and the current connection.

For “Create a contact for Eduardo (eduardo@example.com) and add him to the Newsletter list,” the model makes this structured call.

```json
{
  "tool": "create_contact_and_add_to_list",
  "arguments": {
    "first_name": "Eduardo",
    "email": "eduardo@example.com",
    "list_name": "Newsletter"
  }
}
```

The backend accepts only the registered tool and its declared arguments, validates the email and nonempty values, and resolves the connection on the server. The model receives the tool schema and the structured result. The executor owns route selection, credentials, account field names, and record IDs. A composite tool keeps the order of writes and verification deterministic when the model interprets different phrasings of the same request.

## What the backend does

| Order | Catalog action | Decision or result |
| --- | --- | --- |
| 1 | `get_contact_attributes` | Read the connected account's contact attributes and resolve a supported first-name field, such as `NOME`. Stop before any write if the field cannot be mapped. |
| 2 | `find_contact_lists` | Page through list results and require one exact name match. If the list is missing or ambiguous, ask the user to choose an existing list before writing. When names are duplicated, offer identifiers from the lookup and accept a selection only from those candidates. |
| 3 | `create_contact` | Create the contact with the resolved field and `updateEnabled: false`. Require a valid contact ID before calling the membership action. If creation is explicitly rejected because the email exists, report the conflict and leave that contact untouched. |
| 4 | `add_contact_to_list` | Add the created contact ID to the resolved list ID. Preserve an explicit rejection or a per-contact failure as evidence. |
| 5 | `get_contact` | Read the created contact independently. Compare its ID, email, and first name, and check that its list IDs include the resolved list. Brevo can take a few seconds to reflect the membership, so the read is retried up to three times. The write is never resent. |

The executor uses the methods, paths, and documented input contracts in the catalog. Reuse the public smoke test's pagination, attribute mapping, and verification logic when implementing the executor. The smoke test can create test lists as setup. The chat workflow requires an existing list and has no list-creation tool.

## What the chat reports

- Return a clarification if information is missing or the list cannot be selected uniquely. The chat can resume the request once the user identifies a valid list.
- Return `verified` only when the independent read confirms the name and membership. Show which contact and list were confirmed.
- Return `failed` for a definitive rejection. If the contact was created and adding it was rejected, report that partial result and include the contact ID.
- Return `unverified` when a write may have reached Brevo or the read cannot confirm the requested state. Preserve known IDs and the affected step. Use an available read to reconcile an ambiguous write and avoid automatically resending a mutation.

Render these statuses from the structured backend result. The assistant explains the outcome in the language of the user's message, using only the result's status, record IDs, and names. If the model cannot phrase it, the app shows a fixed summary. Its text must reflect the executor's evidence, even when the request only partly succeeded.

## Acceptance criteria

1. In a fresh chat with a validated REST connection and one test list named `Newsletter`, ask for Eduardo using the brief's wording or a paraphrase. The model selects the same tool. The UI shows the executed catalog actions and the read that verified membership.
2. A missing email prompts a question. A missing or ambiguous list produces no write. Resolving an ambiguity uses the selected list from the lookup.
3. An existing email remains untouched after a create conflict. A definitive membership failure shows the already-created contact. A timeout or incomplete verification never appears as a success.
4. Without a validated REST connection, the write tool is unavailable and the chat shows how to connect. Model output cannot provide credentials, register extra tools, or select an arbitrary route.
5. Record one end-to-end run from the app with synthetic data. The evidence includes the prompt, tool selected, catalog action IDs run, and verification outcome, with credentials and session material excluded.

## MCP form listing

Expose `list_forms` to a ready chat model when the MCP connection has been validated and the action is in the saved catalog. A request such as “List my sign-up forms” selects this read with `type: subscription`. The backend validates the form type and pagination arguments against the MCP schema, calls the registered `forms_get_forms` provider tool, and returns observed form names and IDs. Show an empty result as an empty list and distinguish it from a provider error.

Acceptance requires a fresh chat to list forms on the reviewer's MCP connection without a REST key. Show the selected action and evidence of the read. With MCP unavailable, the forms tool is unavailable and the REST workflow remains available through its own validated connection.
