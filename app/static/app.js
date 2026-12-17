const byId = id => document.getElementById(id);
const state = {};
let chatId;
let chatBusy = false;
let catalogSignature;

function element(tag, text, className) {
  const node = document.createElement(tag);
  if (text !== undefined) node.textContent = text;
  if (className) node.className = className;
  return node;
}

async function api(path, body) {
  const response = await fetch(path, body === undefined ? {} : {
    method: "POST",
    headers: {"Content-Type": "application/json"},
    body: JSON.stringify(body)
  });
  const payload = await response.json();
  if (!response.ok) throw new Error(payload.detail || "The request failed.");
  return payload;
}

function notice(text) {
  byId("notice").hidden = !text;
  byId("notice").textContent = text || "";
}

const STAGE_LABEL = {idle: "Not run", running: "Running", done: "Done", failed: "Failed"};

function tone(status) {
  if (status === "Ready") return "ok";
  if (status === "Disconnected" || status === "Not connected") return "neutral";
  return "error";
}

function setChip(id, text) {
  const chip = byId(id);
  chip.textContent = text;
  chip.className = `chip ${tone(text)}`;
}

function renderStages(stages) {
  byId("stages").replaceChildren(...stages.map(stage => {
    const item = element("li", undefined, "stage");
    const heading = element("div", undefined, "panel-heading");
    const status = {done: "ok", failed: "error", running: "pending", idle: "neutral"}[stage.status];
    heading.append(element("strong", stage.label), element("span", STAGE_LABEL[stage.status], `chip ${status}`));
    item.append(heading, element("p", stage.detail, "detail"));
    return item;
  }));
}

function renderState(next) {
  if (state.chat_ready && !next.chat_ready) {
    chatId = undefined;
    byId("conversation").replaceChildren();
  }
  Object.assign(state, next);
  byId("product-status").textContent = next.product ? `${next.product_name} identified from ${next.product}` : "Waiting for product identification";
  setChip("rest-status", next.rest);
  setChip("mcp-status", next.mcp);
  setChip("model-status", next.model);
  setChip("private-status", next.private);
  byId("auth-methods").hidden = !next.auth_methods.length;
  byId("auth-method-list").replaceChildren(...next.auth_methods.map(method => {
    const item = element("li");
    item.append(element("strong", method.label), ` · ${method.unlocks}. `, element("span", method.where, "detail"));
    item.append(element("small", `${method.detected ? "Detected" : "Not confirmed"}: ${method.evidence}`,
      method.detected ? "detail evidence" : "detail evidence unconfirmed"));
    return item;
  }));
  byId("browser-connect").disabled = !next.product || next.private === "Ready";
  byId("export-catalog").hidden = !next.action_count;
  byId("model-name").textContent = next.model_name;
  byId("browser-status").textContent = next.browser;
  byId("discovery-status").textContent = `${next.action_count} actions · ${next.catalog_source}`;
  renderStages(next.stages);
  byId("connection-summary").textContent = next.chat_ready ? "Ready to run public actions" : "Local workspace";
  byId("ready-dot").classList.toggle("ready", next.chat_ready);
  const capabilities = [
    next.rest === "Ready" && next.catalog_ready && "REST · contact and list · draft campaign",
    next.mcp === "Ready" && "MCP · list forms",
    next.private === "Ready" && "Private · create sign-up form"
  ].filter(Boolean);
  const waitingForCatalog = next.rest === "Ready" && !next.catalog_ready
    ? " Run Start discovery in Catalog to enable the contact workflow." : "";
  byId("chat-status").textContent = (next.chat_ready
    ? capabilities.join(" · ") : "Validate the OpenAI API key and either Brevo REST or MCP in Connect.") + waitingForCatalog;
  byId("send").disabled = chatBusy || !next.chat_ready;
  byId("export").hidden = !next.demo_available;
  byId("export-mcp").hidden = !next.mcp_demo_available;
  byId("export-private").hidden = !next.private_demo_available;
  byId("export-campaign").hidden = !next.campaign_demo_available;
  byId("campaign-example").hidden = next.rest !== "Ready" || !next.catalog_ready;
  byId("campaign-example").dataset.example = next.campaign_example.replace("Monarch draft 01", `Monarch draft ${Date.now().toString(36)}`);
  byId("private-example").hidden = next.private !== "Ready";
  byId("private-example").dataset.example = next.private_example.replace("monarch-chat-form", `monarch-chat-${Date.now().toString(36)}`);
  byId("disconnect-mcp").disabled = next.mcp === "Disconnected";
  byId("browser").disabled = !next.product;
  byId("discover").disabled = !next.product;
}

function showView() {
  const [target, actionId] = location.hash.slice(1).split("/");
  const current = ["connect", "catalog", "chat"].includes(target) ? target : "connect";
  document.querySelectorAll(".view").forEach(view => { view.hidden = view.id !== current; });
  document.querySelectorAll("[data-nav]").forEach(link => {
    if (link.dataset.nav === current) link.setAttribute("aria-current", "page");
    else link.removeAttribute("aria-current");
  });
  if (current === "catalog") {
    refreshCatalog().then(() => revealAction(actionId)).catch(error => notice(error.message));
  }
}

function revealAction(actionId) {
  const entry = actionId && byId(`action-${actionId}`);
  if (!entry) return;
  entry.open = true;
  entry.scrollIntoView({block: "start"});
}

function link(text, href, download) {
  const anchor = element("a", text);
  anchor.href = href;
  if (download) anchor.setAttribute("download", "");
  return anchor;
}

const READ_REASONS = {
  plan_or_permission_required: "Brevo refused it: plan or API key permissions",
  api_key_rejected: "API key rejected",
  not_found: "record not found",
  invalid_parameters: "invalid parameters",
};

function readAttempt(attempt) {
  const where = attempt.fresh_chat ? "fresh chat" : "chat";
  if (attempt.status === "verified") return `Read verified in a ${where} · HTTP ${attempt.http_status}`;
  const reason = READ_REASONS[attempt.reason] || (attempt.reason || "unknown").replaceAll("_", " ");
  const status = attempt.http_status ? ` · HTTP ${attempt.http_status}` : "";
  return `Read ${attempt.status} in a ${where} · ${reason}${status}`;
}

function writeAttempt(attempt) {
  const where = attempt.fresh_chat ? "fresh chat" : "chat";
  const reason = attempt.reason ? ` · ${(READ_REASONS[attempt.reason] || attempt.reason).replaceAll("_", " ")}` : "";
  const status = attempt.http_status ? ` · HTTP ${attempt.http_status}` : "";
  return `Confirmed write ${attempt.status} in a ${where}${reason}${status}`;
}

function freshChatEvidence(action) {
  const actionId = action.id;
  if (action.chat_read || action.chat_write) return element("span", "Verified in a fresh chat");
  const [available, href] = actionId === "create_signup_form"
    ? [state.private_demo_available, "/api/evidence/private"]
    : actionId === "list_forms"
      ? [state.mcp_demo_available, "/api/evidence/mcp"]
      : ["list_senders", "create_email_campaign", "get_email_campaign"].includes(actionId)
        ? [state.campaign_demo_available, "/api/evidence/campaign"]
      : [state.demo_available, "/api/evidence/public"];
  return available ? link("Verified in a fresh chat", href, true) : element("span", "Verified in a fresh chat");
}

function describeAction(action) {
  const item = element("details", undefined, "panel action");
  item.id = `action-${action.id}`;
  const title = element("summary");
  title.append(element("strong", action.description), element("span", action.visibility, `chip visibility-${action.visibility}`));
  item.append(title);
  const route = action.method ? `${action.method} ${action.path}` : `MCP ${action.tool_name}`;
  item.append(element("p", action.private_route ? `Public · ${route}` : route, "route"));
  if (action.private_route) {
    const privateRoute = action.private_route;
    item.append(element("p", `Private · ${privateRoute.method} ${privateRoute.path} · signed-in session (${privateRoute.used_by})`, "route"));
  }
  const availability = action.visibility === "private"
    ? (action.available
      ? "Available through the signed-in browser session · sent as HTTP requests, without UI automation"
      : "Private execution needs Open Brevo sign-in · the chat replays the captured route without UI automation")
    : action.chat_read
      ? (action.available ? "Readable from chat through catalog search" : "Readable from chat once the REST API key is connected")
    : action.chat_write
      ? (action.available
        ? "Writable from chat through catalog search · sent only after you confirm the exact request"
        : "Writable from chat once the REST API key is connected · sent only after you confirm")
    : action.chat_workflow === false
      ? "Documented contract · not exposed to the chat"
      : action.available ? "Available to the connected executor" : "Execution unavailable";
  item.append(element("p", availability, "detail"));
  if (action.chat_read_attempt) {
    const attempt = action.chat_read_attempt;
    item.append(element("p", readAttempt(attempt), `detail read-${attempt.status}`));
  }
  if (action.chat_write_attempt) {
    const attempt = action.chat_write_attempt;
    item.append(element("p", writeAttempt(attempt), `detail read-${attempt.status}`));
  }
  const evidence = element("p", undefined, "evidence");
  const items = [
    action.script_verified && link("Verified by REST script", "/api/evidence/script", true),
    action.evidence && link("Captured in the UI and verified by a listing read", "/api/evidence/form", true),
    action.fresh_chat_verified && freshChatEvidence(action)
  ].filter(Boolean);
  items.forEach((entry, index) => evidence.append(...(index ? [" · ", entry] : [entry])));
  if (items.length) item.append(evidence);
  const shape = {
    source: action.source || (action.transport === "rest" ? "Brevo OpenAPI" : "Brevo MCP tools/list"),
    authentication: action.auth,
    preconditions: action.preconditions,
    verification: action.verification || (action.id === "get_contact"
      ? "Confirms contact attributes and list membership in the public chat workflow." : undefined),
    inputs: action.input_fields || action.request_body || action.input_schema || action.parameters,
    responses: action.responses || action.observed_form_fields
  };
  item.append(element("pre", JSON.stringify(shape, null, 2)));
  return item;
}

async function refreshCatalog() {
  const catalog = await api("/api/catalog");
  const signature = JSON.stringify(catalog);
  if (signature === catalogSignature) return;
  catalogSignature = signature;
  byId("action-list").replaceChildren(...catalog.actions.map(describeAction));
}

async function refresh() {
  renderState(await api("/api/state"));
  if (location.hash === "#catalog") await refreshCatalog();
}

function connectForm(id, path, field) {
  const form = byId(id);
  form.addEventListener("submit", async event => {
    event.preventDefault();
    const button = form.querySelector("button");
    const input = form.elements[field];
    button.disabled = true;
    notice("");
    try {
      renderState(await api(path, {[field]: input.value}));
      if (field === "key" && id !== "mcp-form") {
        chatId = undefined;
        byId("conversation").replaceChildren();
      }
    } catch (error) {
      notice(error.message);
    } finally {
      if (field === "key") input.value = "";
      button.disabled = false;
    }
  });
}

function actionButton(id, path) {
  byId(id).addEventListener("click", async () => {
    notice("");
    try {
      renderState(await api(path, {}));
    } catch (error) {
      notice(error.message);
    }
  });
}

connectForm("product-form", "/api/product", "url");
connectForm("brevo-form", "/api/connect/brevo", "key");
connectForm("mcp-form", "/api/connect/mcp", "key");
connectForm("model-form", "/api/connect/model", "key");
actionButton("disconnect", "/api/disconnect");
actionButton("disconnect-mcp", "/api/disconnect/mcp");
actionButton("discover", "/api/discover");
actionButton("browser", "/api/discover/browser");
actionButton("browser-connect", "/api/discover/browser");

byId("example").addEventListener("click", () => { byId("message").value = byId("example").dataset.example; });
byId("campaign-example").addEventListener("click", () => {
  byId("message").value = byId("campaign-example").dataset.example;
});
byId("private-example").addEventListener("click", () => {
  byId("message").value = byId("private-example").dataset.example;
});
byId("forms-example").addEventListener("click", () => {
  byId("message").value = byId("forms-example").dataset.example;
});
byId("new-chat").addEventListener("click", () => {
  if (chatBusy) return;
  chatId = undefined;
  byId("conversation").replaceChildren();
  notice("");
});

function renderTurn(turn) {
  const conversation = byId("conversation");
  conversation.append(element("p", turn.answer, "reply"));
  if (!turn.result) return;
  const details = element("details", undefined, "execution");
  details.open = true;
  details.append(element("summary", `Execution · ${turn.result.status.replaceAll("_", " ")}`));
  details.append(element("p", `Tool · ${turn.result.tool}`, "detail"));
  const list = element("ol");
  turn.result.steps.forEach((step, index) => {
    const row = element("li");
    const independentRead = step.action_id === "get_contact" && index === turn.result.steps.length - 1;
    row.append(link(step.action_id, `#catalog/${step.action_id}`), [
      "", step.provider_tool, step.http_status && `HTTP ${step.http_status}`,
      independentRead && "independent read"
    ].filter(item => item !== undefined && item !== false).join(" · "));
    list.append(row);
  });
  details.append(list);
  if (turn.result.forms?.length) {
    const forms = element("ul");
    for (const form of turn.result.forms) forms.append(element("li", `${form.name} · ID ${form.id}`));
    details.append(forms);
  }
  if (turn.result.verification) {
    const verified = Object.entries(turn.result.verification).map(([key, value]) =>
      `${key.replaceAll("_", " ")}: ${Array.isArray(value) ? value.join(", ") || "none"
        : typeof value === "boolean" ? (value ? "yes" : "no") : value}`
    );
    details.append(element("p", verified.join(" · "), "detail"));
  }
  if (turn.result.action) {
    details.append(element("p", `${turn.result.action.route} · ${turn.result.action.description}`, "route"));
  }
  if (turn.result.searches?.length) {
    const searched = turn.result.searches.map(search => `"${search.query}" → ${search.candidates.join(", ") || "no match"}`);
    details.append(element("p", `Catalog search · ${searched.join(" · ")}`, "detail"));
  }
  if (turn.result.parameters && Object.keys(turn.result.parameters).length) {
    details.append(element("p", `Parameters · ${JSON.stringify(turn.result.parameters)}`, "detail"));
  }
  if (turn.result.error) {
    const error = turn.result.error;
    const reason = READ_REASONS[error.reason] || error.reason.replaceAll("_", " ");
    details.append(element("p", [reason, error.message, ...(error.details || [])].filter(Boolean).join(" · "), "detail"));
  }
  if (turn.result.answer_check) {
    const check = turn.result.answer_check;
    details.append(element("p", check.grounded
      ? "Answer checked against the result"
      : `Model answer rejected (${check.reason}) · showing the fixed summary`, "detail"));
  }
  if (turn.result.body !== undefined && turn.result.body !== null) {
    details.append(element("p", "Request body", "detail"));
    details.append(element("pre", JSON.stringify(turn.result.body, null, 2)));
  }
  if (turn.result.response !== undefined) {
    details.append(element("p", "Brevo response", "detail"));
    details.append(element("pre", JSON.stringify(turn.result.response, null, 2)));
  }
  if (turn.result.status === "needs_confirmation") details.append(confirmation(turn.result));
  if (turn.result.data !== undefined) {
    const total = turn.result.total_items !== undefined ? ` · ${turn.result.total_items} item(s)` : "";
    details.append(element("p", `Summarized response${total}`, "detail"));
    details.append(element("pre", JSON.stringify(turn.result.data, null, 2)));
  }
  conversation.append(details);
}

function confirmation(result) {
  const row = element("p", undefined, "confirmation");
  const send = element("button", `Confirm and send ${result.action.route}`);
  const cancel = element("button", "Cancel", "secondary");
  for (const [button, approve] of [[send, true], [cancel, false]]) {
    button.type = "button";
    button.addEventListener("click", async () => {
      if (chatBusy) return;
      chatBusy = true;
      send.disabled = cancel.disabled = true;
      notice("");
      try {
        renderTurn(await api(`/api/chats/${chatId}/confirm`, {confirmation_id: result.confirmation_id, approve}));
      } catch (error) {
        notice(error.message);
      } finally {
        chatBusy = false;
        refresh().catch(error => notice(error.message));
      }
    });
  }
  row.append(send, " ", cancel);
  return row;
}

byId("chat-form").addEventListener("submit", async event => {
  event.preventDefault();
  if (chatBusy || !state.chat_ready) return;
  const input = byId("message");
  const message = input.value.trim();
  if (!message) return;
  notice("");
  chatBusy = true;
  byId("send").disabled = true;
  try {
    chatId ||= (await api("/api/chats", {})).id;
    byId("conversation").append(element("p", message, "message"));
    input.value = "";
    renderTurn(await api(`/api/chats/${chatId}/messages`, {message}));
  } catch (error) {
    notice(error.message);
  } finally {
    chatBusy = false;
    refresh().catch(error => notice(error.message));
  }
});

addEventListener("hashchange", showView);
refresh().then(showView).catch(error => notice(error.message));
async function poll() {
  try {
    await refresh();
  } catch {
    // The next interactive request reports any connection problem.
  }
  setTimeout(poll, 3000);
}
setTimeout(poll, 3000);
