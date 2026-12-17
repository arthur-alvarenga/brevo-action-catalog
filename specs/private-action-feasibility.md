# Private action feasibility

**Status** · Verified. The replay runs from a fresh chat in the app.
**Parent spec** · [MVP and acceptance criteria](mvp.md)

## Goal

Before building the app, prove that a business action available in a signed-in Brevo account can be captured, replayed programmatically with fresh input, and verified through a separate read. Use an owned free test account and synthetic data.

## Current candidate

Create a standard full-page or embedded sign-up form under **Marketing → Forms** with a unique internal name. Brevo lists sign-up forms on the Free plan. The reviewed public OpenAPI contains no equivalent operation to create a form. Use the default design and a test list, then check whether the initial create call persists a form before expanding the captured workflow.

[Sign-up form guide](https://help.brevo.com/hc/en-us/articles/208771869-Create-a-sign-up-form-in-Brevo) · [Free plan features](https://help.brevo.com/hc/en-us/articles/208589409-About-Brevo-s-pricing-plans) · [Public OpenAPI](https://developers.brevo.com/docs/api-clients)

## Browser connection check

After the reviewer signs in and completes any device verification, open **Marketing → Forms** in the same Playwright browser context. Look for a successful authenticated forms listing before creating the test form. For this connection check, record only the request method, route, and status. The listing confirms access for guided discovery. A programmatic read through the same context then confirms that the session can run the private action.

The visible Playwright browser observed `GET /forms-api/forms` return HTTP `200` when the reviewer opened Forms in the active Brevo session.

The [guided Playwright capture](../evidence/playwright-form-creation.json) recorded a successful UI creation and confirmed the new form's name and ID through a separate listing read.

The official MCP `forms_get_forms` tool is in the MVP as a public read and can serve as a separate read for checking form state. It exposes no creation tool. [Public MCP acceptance](mvp.md#requirements-and-acceptance-criteria)

## Test procedure

1. **Capture.** Create the form once through the signed-in UI. Record the call that persists the form, its request and response shapes, required inputs, and account-specific dependencies. Use the saved form as the test artifact. Keep only a sanitized capture in the deliverables. Exclude credentials, session data, and personal data.
2. **Check the positive control.** Identify a separate read through the forms listing and confirm it returns the manually created form by internal name and ID. Record the source of the read and switch candidates if a separate read cannot identify the form.
3. **Replay.** Confirm the fresh name is absent, then run a minimal backend check using the same authorized account and that fresh name. Confirm which values must be resolved for the connected account and how a reviewer would supply their own session to the app. Use the captured operation through a programmatic request without clicking through or automating the Brevo UI.
4. **Verify.** Use the separate forms listing read to confirm the new name and record its ID. Compare the ID with the write response if one is returned. If the read cannot conclusively confirm creation, record `unverified`. If the operation is conclusively rejected, record `failed`.
5. **Record the result.** Save the sanitized capture and a short record with the action, fresh input, observed write outcome, verification read, and final status. A confirmed match records `verified`. Note any dependencies or errors that matter for the catalog and executor contract.

## Decision

Proceed with the candidate once the free-account check, private classification, replay, independent verification, and reviewer session setup are demonstrated. Try another action if the candidate has a documented equivalent, is unavailable on the free plan, requires UI automation during replay, or lacks an independent verification path. Apply the same procedure to the replacement.

The [saved-segment attempt](../evidence/segment-creation-control.json) remains recorded. The UI creation and positive control passed, but the backend replay received HTTP `403` and the follow-up read found no new segment. The cause remains undetermined.

Marketing folder creation was dropped after the free test account showed a paid-plan gate. If the sign-up form requires a longer save sequence than the MVP can support, check whether the account allows duplicating a draft email campaign and confirm the copy by its new ID through the public campaign API.

The [sign-up form control](../evidence/form-creation-control.json) was confirmed in the signed-in browser. A first backend attempt with a separate Python client and copied session cookies received HTTP `403` on the read used as the positive control, so it stopped before sending a write. The result below replaced that approach.

## Result

The [feasibility probe](../evidence/private-replay-probe.json) replayed the action. The reviewer signed in and opened Forms. The probe sent requests through the Playwright browser context's HTTP client, which carries the session cookies, with `Origin` and `Referer` set to the Brevo app. The forms read returned HTTP `200`, the creation returned HTTP `201`, and a separate listing matched the new name and ID. The app's own requests carry only standard browser headers and cookies. The earlier `403` came from a separate Python client using copied cookies. The most likely cause is that Brevo rejects requests that do not come from a browser client. This cause was not isolated.

Brevo lists the replayed form as a Standard form. The UI wizard continues with list, design, confirmation, and activation steps, which the replay does not repeat. The candidate's acceptance was that the initial create call persists a form, so the gap is recorded and not expanded.

The app keeps the browser context open after sign-in and exposes `create_signup_form` to a fresh chat while the session is ready. A fresh chat with the real model created `monarch-chat-mxqqzub4`, and a separate listing confirmed its name and ID. [Fresh-chat evidence](../evidence/private-chat-evidence.json)

This meets the private replay criterion of the [MVP](mvp.md#requirements-and-acceptance-criteria). The executor contract is in the [catalog and executor spec](catalog-executor.md).
