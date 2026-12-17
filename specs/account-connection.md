# Account connection and model setup

**Status** · Implemented

The Connect view guides a reviewer from a product URL to Brevo REST and MCP connections and a configured chat model. The reviewer uses their own account. The [MVP](mvp.md) also allows sign-in for guided discovery in a visible browser.

## Identify the product

The reviewer enters a product URL. Accept a bare hostname or an HTTPS URL, normalize the hostname, and match it against the hosts of the product profiles in `products/`. Brevo's profile, [products/brevo.json](../products/brevo.json), lists `brevo.com`, `www.brevo.com`, `app.brevo.com`, `login.brevo.com`, and `api.brevo.com`. Reject user information in URLs and custom ports, and reject unknown hosts with a message that names the supported products. Requests use the profile's service URLs; the entered URL only identifies the product.

After identification, detect each authentication method from what the product publishes, using the profile's URLs: the API key from the OpenAPI `securitySchemes` (including the header it is sent in), the MCP server key from the endpoint's `401` Bearer challenge to an anonymous `GET`, and the signed-in browser session from a password form on the sign-in page. List each method with its evidence, or **Not confirmed** and the reason, what it unlocks, and where to get it: an API key for public REST actions, an MCP server key for the public forms read, and a signed-in browser session for private actions. Connect shows a card for each, plus the chat model. A note explains that keys stay in local server memory for the session.

## Connect Brevo REST

1. Show where to create a Brevo API key in the account settings and provide a masked field for it. Submit the key to the app backend.
2. Validate the key with the `get_contact_attributes` route from the adapter's bundled [snapshot](../catalog/brevo.json), so the check works before discovery fills the session catalog. The backend calls `GET /v3/contacts/attributes` on `api.brevo.com` and requires HTTP `200` with an attributes collection. This confirms that the connection can read contact attributes. Report write permissions from execution results as they are observed.
3. Show whether the connection is ready, the key was rejected, access to that read was denied, or the service could not be reached. Keep catalog browsing available and keep public write tools unavailable until the connection check passes.
4. Entering a new key replaces the connection, and **Disconnect accounts** removes it. Changing the connection clears pending workflow state from the previous connection. The next tool call uses the currently validated connection.

## Connect Brevo MCP

1. Show a separate masked field for the Brevo MCP key. Guide the reviewer to **SMTP & API → API Keys** and have them enable **Create MCP server API key** when generating the key. The backend uses it as a Bearer token against the official MCP endpoint configured in the catalog. [Brevo MCP connection guide](https://developers.brevo.com/docs/mcp-protocol)
2. Initialize the MCP connection and call `tools/list`. Mark the connection ready for the form read when its listing contains `forms_get_forms` and a usable input schema. Report a rejected key, an unavailable tool, or a temporary connection failure separately.
3. Replacing or disconnecting the MCP key invalidates MCP readiness and tool availability. REST readiness remains independent. Apply the same session-only credential handling as for the REST key.

## Configure the model

Display the model provider and model selected by the local app configuration. Use the provider adapter to configure one model with structured tool calls for the first milestone. When the provider requires a reviewer-supplied key, show a separate masked field with provider-specific instructions. The backend checks the configured model and credentials with a minimal request that has no Brevo data. A ready model and at least one ready Brevo connection enable chat: a validated REST key with a discovered catalog, a validated MCP key, or a signed-in browser session ready for private execution. Each tool requires its corresponding connection.

## Guide browser sign-in

The Brevo adapter opens `https://login.brevo.com/` in a visible browser for guided discovery. The reviewer enters credentials and completes any device verification on the official page. Keep that browser context open through discovery and confirm sign-in with an authenticated forms listing. Then send one programmatic forms read through the context's HTTP client. When it succeeds, report private execution ready. The private chat tool sends its requests through the same client and never clicks or types in the Brevo UI. Closing the browser or disconnecting removes the tool. Show browser readiness separately from REST readiness, in its own Connect card and in the discovery stage. [Observed browser connection](private-action-feasibility.md#browser-connection-check)

## Credential handling

Keep reviewer-supplied keys in server-side memory for the local app session. Return only readiness and sanitized errors to the browser. Exclude keys from the catalog, chat context, logs, persisted frontend state, and exported evidence. Credentials entered on the Brevo sign-in page and the session cookies stay in the browser context. The app never reads, stores, or exports them. The app clears its stored key on disconnect or session expiry. A local restart requires reviewers to reconnect.

## Acceptance criteria

- A clean local launch recognizes the supported Brevo URLs and offers REST, MCP, and browser sign-in instructions. An unsupported URL causes zero provider requests.
- A valid REST key passes the read-only check. Rejected credentials, denied access, and a temporary connection failure each produce distinct feedback and leave public writes unavailable.
- A valid MCP key discovers `forms_get_forms`. A missing, rejected, or disconnected MCP key leaves the form read unavailable and preserves the REST connection. An MCP-only account connection can list forms through a ready chat model.
- Model setup errors preserve both Brevo connections. Model readiness and the matching provider connection determine tool availability.
- Disconnecting removes the write tools, including the private tool, from subsequent chat turns. Replacing the key requires validation and clears pending state from the old connection.
- Browser sign-in handles a device verification prompt and reaches the authenticated read. A successful programmatic read reports private execution ready. Public REST and model setup can proceed independently.
