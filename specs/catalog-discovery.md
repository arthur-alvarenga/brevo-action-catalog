# Discovery and catalog browsing

**Status** · Implemented

The take-home brief asks reviewers to start discovery, follow its progress, and browse the business actions found, labeled `public`, `private`, or `both`. Each catalog entry carries the information behind an executable action: the route, schema, permissions, preconditions, and evidence that the action worked. The app exposes those fields in the catalog view.

## Discovery run

The reviewer selects **Start discovery** on the Brevo connection. Show each stage with its actual outcome.

Each session starts with an empty catalog. Only discovery fills it.

1. **Import public contracts.** Load every operation in the official OpenAPI source through the Brevo adapter. Show the source and the number of imported operations. The chat executes only registered workflows. The other operations are browsable contracts. If the live import fails, mark the stage failed and load the bundled snapshot so the chat workflow stays usable.
2. **Observe a signed-in action.** When the browser connection is ready, guide the reviewer to perform one action in Brevo while Playwright observes the request and response. Save the sanitized capture with its provenance. If the session needs attention, show that the capture is waiting and let public discovery proceed. Without a capture in the session, discovery loads the saved verified capture and labels it as saved. Once the forms listing loads, a programmatic read through the browser context confirms that the session can run the private action, and the stage reports it ready. [Account connection](account-connection.md) · [Form capture](../evidence/playwright-form-creation.json)
3. **Discover the MCP read.** When MCP is connected, import the registered forms tool and its input schema from `tools/list`. Otherwise add the forms tool contract from the saved MCP control and mark execution unavailable. Keep the status of the OpenAPI import and browser capture independent of MCP. [MCP connection](account-connection.md#connect-brevo-mcp)
4. **Validate and save.** Check route inputs, required catalog references, and the evidence attached to the action. Show the outcome for each source, including any failed step. Save valid entries to the catalog the chat loads. The executor enables tools only when their required actions and connection are available. [Catalog contract](catalog-executor.md) · [Public chat](public-agent.md)

## Browse actions

Show one row per business action. Each row shows its name, source, classification, and whether the connected account can execute it. A `both` action shows its public and signed-in routes. **Download catalog** exports the discovered catalog with availability, evidence, and fresh-chat replay marks, plus a summary by classification. Use the [MVP classification](mvp.md#documented-assumptions-and-open-decisions) for `public`, `private`, and `both`. Opening a row shows the documented or captured route, its input and response shapes, permission and connection requirements where known, preconditions, and the read used to verify the result.

Distinguish evidence that a script verified the outcome, that Playwright captured and verified a UI action, and that a fresh chat executed and verified an action. Show each status only when backed by its own evidence. For example, contact creation and list membership have a [verified REST script run](../evidence/public-brief-example.json). Form creation has a [verified UI capture](../evidence/playwright-form-creation.json) and a [verified fresh-chat replay](../evidence/private-chat-evidence.json). The private entry shows whether the signed-in session can run it now.

For the first public demo, the reviewer can trace **Create contact → Add to list → Verify membership** from catalog actions to the workflow in a new chat. Each step links back to its catalog entry and the final result identifies the independent read.

## Acceptance criteria

- Starting discovery surfaces progress and results for import, capture, and validation. A missing browser connection leaves the public entries available and shows what is pending.
- The reviewer can browse the saved entries, see their classifications, and open the details and evidence for each action.
- `list_forms` appears as a public MCP read with its advertised schema and connection status. The captured private form creation remains a distinct action with its own evidence and shows its availability through the signed-in session.
- The 321 imported operations outside the chat workflows appear as documented contracts that the chat does not execute.
- A fresh chat uses the saved catalog. Only a verified execution in that chat updates the corresponding fresh-chat evidence.
