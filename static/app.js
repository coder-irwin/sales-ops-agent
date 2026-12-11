"use strict";

const $ = (selector, root = document) => root.querySelector(selector);
const $$ = (selector, root = document) => Array.from(root.querySelectorAll(selector));

const state = {
  health: null,
  history: [],
  records: [],
  changed: new Set(),
  filter: "all",
  search: "",
  selectedId: null,
  busy: false,
};

// Formatting

function esc(value) {
  return String(value ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
}

const inr = (v) => (typeof v === "number" ? "INR " + v.toLocaleString("en-US") : "-");

function statusLabel(record) {
  switch (record.follow_up_status) {
    case "overdue": return `Overdue ${record.days_overdue}d`;
    case "due_today": return "Due today";
    case "upcoming": return "Scheduled";
    case "missing": return "No date";
    case "invalid": return "Invalid date";
    default: return "Closed";
  }
}

function statusPill(record) {
  return `<span class="status status-${esc(record.follow_up_status)}">${esc(statusLabel(record))}</span>`;
}

const ridLink = (id) => `<span class="rid" data-rid="${esc(id)}" role="button" tabindex="0">${esc(id)}</span>`;

function inline(text) {
  // `text` is already escaped; this only adds a small amount of formatting.
  return text
    .replace(/`([^`]+)`/g, "<code>$1</code>")
    .replace(/\*\*([^*]+)\*\*/g, "<strong>$1</strong>")
    .replace(/(^|[\s(])_([^_]+)_(?=[\s).,;:]|$)/g, "$1<em>$2</em>")
    .replace(/\b(\d{4}-\d{2}-\d{2})\b/g, '<span class="nw">$1</span>')
    .replace(/\b(D-\d{4})\b/g, (m) => ridLink(m))
    .replace(/(Playbook\s*0?[1-8](?:\s*(?:,|and)\s*0?[1-8])*)\b/g, '<span class="pb">$1</span>');
}

// A deliberately small Markdown renderer: input is escaped first, then tables,
// headings, quotes, lists and paragraphs are formatted.
function renderMarkdown(source) {
  const lines = esc(source).split("\n");
  const isRow = (l) => /^\s*\|.*\|\s*$/.test(l);
  const isList = (l) => /^\s*([-*]|\d+\.)\s/.test(l);
  let html = "";
  let i = 0;

  while (i < lines.length) {
    const line = lines[i];

    if (isRow(line) && i + 1 < lines.length && /^\s*\|[\s:|-]+\|\s*$/.test(lines[i + 1])) {
      const cells = (row) => row.trim().replace(/^\||\|$/g, "").split("|").map((c) => inline(c.trim()));
      html += "<table class='data-table'><thead><tr>" + cells(line).map((c) => `<th>${c}</th>`).join("") + "</tr></thead><tbody>";
      i += 2;
      while (i < lines.length && isRow(lines[i])) {
        html += "<tr>" + cells(lines[i]).map((c) => `<td>${c}</td>`).join("") + "</tr>";
        i++;
      }
      html += "</tbody></table>";
      continue;
    }
    if (/^\s*(-{3,}|\*{3,}|_{3,})\s*$/.test(line)) {
      html += "<hr>";
      i++;
      continue;
    }
    if (/^#{1,4}\s/.test(line)) {
      html += `<h4>${inline(line.replace(/^#+\s/, ""))}</h4>`;
      i++;
      continue;
    }
    if (/^&gt;\s?/.test(line)) {
      const quoted = [];
      while (i < lines.length && /^&gt;\s?/.test(lines[i])) {
        quoted.push(inline(lines[i].replace(/^&gt;\s?/, "")));
        i++;
      }
      const isLabel = quoted[0].includes("Demo mode");
      html += `<blockquote${isLabel ? ' class="label"' : ""}>${quoted.join("<br>")}</blockquote>`;
      continue;
    }
    if (isList(line)) {
      const ordered = /^\s*\d+\.\s/.test(line);
      html += ordered ? "<ol>" : "<ul>";
      while (i < lines.length && isList(lines[i])) {
        html += `<li>${inline(lines[i].replace(/^\s*([-*]|\d+\.)\s/, ""))}</li>`;
        i++;
      }
      html += ordered ? "</ol>" : "</ul>";
      continue;
    }
    if (line.trim()) html += `<p>${inline(line)}</p>`;
    i++;
  }
  return html;
}

async function api(path, options = {}) {
  const response = await fetch(path, { headers: { "Content-Type": "application/json" }, ...options });
  const body = await response.json().catch(() => ({}));
  if (!response.ok) throw new Error(body.detail || `Request failed (${response.status})`);
  return body;
}

// Conversation

function scrollToEnd(el) {
  el.scrollIntoView({ behavior: "smooth", block: "start" });
}

function appendMessage(className, html) {
  $("#welcome")?.classList.add("hidden");
  const div = document.createElement("div");
  div.className = `msg ${className}`;
  div.innerHTML = html;
  $("#messages").appendChild(div);
  return div;
}

function addUserMessage(text) {
  const div = appendMessage("msg-user", `<div class="bubble"></div>`);
  $(".bubble", div).textContent = text;
  scrollToEnd(div);
}

function addThinking() {
  const text = state.health?.simulated ? "Running the data tools" : "Calling the model and the data tools";
  const div = appendMessage("msg-bot", `<div class="card thinking"><span class="dots"><span></span><span></span><span></span></span>${text}</div>`);
  scrollToEnd(div);
  return div;
}

function verificationBlock(res) {
  if (res.warnings.length) {
    return `<div class="verify warn"><strong>Check the following before relying on this answer:</strong><ul>${res.warnings.map((w) => `<li>${esc(w)}</li>`).join("")}</ul></div>`;
  }
  if (!res.tool_calls.length) return "";
  const records = res.evidence_records.length;
  const sections = res.playbook_sections.length;
  if (!records && !sections) return "";
  const parts = [];
  if (records) parts.push(`${records} record${records === 1 ? "" : "s"}`);
  if (sections) parts.push(`${sections} playbook section${sections === 1 ? "" : "s"}`);
  return `<div class="verify ok">Citations verified: every record ID and playbook section in this answer was returned by the data tools (${parts.join(", ")}).</div>`;
}

function evidenceTable(records) {
  if (!records.length) return `<p class="muted">This answer makes no record-level claims.</p>`;
  // Each record takes two rows: the figures, then its note and any flags across the full width.
  const rows = records.map((r) => `<tr class="fact-row">
      <td>${ridLink(r.record_id)}</td>
      <td>${esc(r.customer_name)}</td>
      <td>${esc(r.owner_name || "Unassigned")}</td>
      <td>${esc(r.deal_stage)}</td>
      <td class="num">${inr(r.deal_value_inr)}</td>
      <td class="nw">${esc(r.last_interaction_date)}</td>
      <td class="nw">${esc(r.next_follow_up_date || "-")}</td>
      <td>${statusPill(r)}</td>
    </tr>
    <tr class="note-row"><td></td><td colspan="7"><span class="note-label">Note</span>${esc(r.notes || "No notes.")}${r.note_flags.map((f) => `<div class="flag">${esc(f)}</div>`).join("")}</td></tr>`).join("");
  return `<div class="table-wrap"><table class="data-table evidence-table"><thead><tr><th>ID</th><th>Customer</th><th>Owner</th><th>Stage</th>
    <th>Value</th><th>Last contact</th><th>Follow-up</th><th>Status</th></tr></thead><tbody>${rows}</tbody></table></div>`;
}

function evidenceBlock(res) {
  const sections = res.playbook_sections.map((s) => `<details class="pbsec"><summary><span class="pb">Playbook ${esc(s.section)}</span> ${esc(s.title)}</summary><p>${esc(s.text)}</p></details>`).join("");
  const calls = res.tool_calls.map((c) => `<div><code>${esc(c.name)}(${esc(JSON.stringify(c.input))})</code>${c.is_error ? ' <span class="status status-overdue">error</span>' : ""}<pre>${esc(JSON.stringify(c.output, null, 2))}</pre></div>`).join("");
  return `<details class="evidence" open>
      <summary>Evidence: ${res.evidence_records.length} record(s), ${res.playbook_sections.length} playbook section(s), ${res.tool_calls.length} tool call(s)</summary>
      <h4>Records, as of this answer</h4>${evidenceTable(res.evidence_records)}
      <h4>Playbook sections</h4>${sections || `<p class="muted">No playbook guidance cited.</p>`}
      <details class="trace"><summary>Raw tool calls</summary>${calls || `<p class="muted">No tool calls.</p>`}</details>
    </details>`;
}

function addBotMessage(res) {
  const badge = res.simulated
    ? `<span class="badge demo">Simulated</span>`
    : `<span class="badge live">${esc(res.model)}</span>`;
  const div = appendMessage("msg-bot", `<div class="card">
      <div class="card-head">${badge}<span class="muted">Reference date ${esc(res.reference_date)}</span></div>
      <div class="answer">${renderMarkdown(res.answer)}</div>
      <div class="proposals"></div>
      ${verificationBlock(res)}
      ${evidenceBlock(res)}
    </div>`);
  const holder = $(".proposals", div);
  res.proposals.filter((p) => p.status === "pending").forEach((p) => holder.appendChild(proposalCard(p)));
  scrollToEnd(div);
}

function addErrorMessage(message) {
  const div = appendMessage("msg-bot msg-error", `<div class="card"><strong>The request failed.</strong> ${esc(message)}</div>`);
  scrollToEnd(div);
}

async function ask(question) {
  question = question.trim();
  if (!question || state.busy) return;
  state.busy = true;
  $("#ask-btn").disabled = true;
  addUserMessage(question);
  const pending = addThinking();
  try {
    const res = await api("/api/ask", { method: "POST", body: JSON.stringify({ question, history: state.history.slice(-6) }) });
    pending.remove();
    addBotMessage(res);
    state.history.push({ role: "user", content: question }, { role: "assistant", content: res.answer });
    if (res.proposals.length) refreshApprovals();
  } catch (err) {
    pending.remove();
    addErrorMessage(err.message);
  } finally {
    state.busy = false;
    $("#ask-btn").disabled = false;
    $("#question").focus();
  }
}

function resetConversation() {
  $$("#messages .msg").forEach((m) => m.remove());
  $("#welcome").classList.remove("hidden");
  state.history = [];
}

// Proposal card, used both in answers and in the record panel

function proposalCard(p, onDecided) {
  const card = document.createElement("div");
  card.className = "proposal";
  card.innerHTML = `
    <div class="proposal-head">
      <span class="proposal-title">Follow-up date change</span>
      <span class="proposal-status pending">Awaiting approval</span>
    </div>
    <div class="proposal-grid">
      <div><span class="field-label">Record</span>${ridLink(p.record_id)} ${esc(p.customer_name)}</div>
      <div><span class="field-label">Current date</span><span class="date-old">${esc(p.old_follow_up_date || "Not recorded")}</span></div>
      <div><span class="field-label">Proposed date</span><span class="date-new">${esc(p.new_follow_up_date)}</span></div>
    </div>
    ${p.warnings.map((w) => `<div class="proposal-warning">${esc(w)}</div>`).join("")}
    <div class="proposal-actions">
      <button type="button" class="btn btn-approve">Approve and save</button>
      <button type="button" class="btn btn-reject">Reject</button>
    </div>
    <div class="proposal-result"></div>`;

  const finish = (status, label, message) => {
    $$("button", card).forEach((b) => (b.disabled = true));
    const pill = $(".proposal-status", card);
    pill.className = `proposal-status ${status}`;
    pill.textContent = label;
    card.classList.add(`decided-${status}`);
    $(".proposal-result", card).innerHTML = message;
    refreshRecords();
    refreshApprovals();
    if (onDecided) onDecided(status);
  };

  $(".btn-approve", card).addEventListener("click", async () => {
    try {
      const r = await api(`/api/proposals/${p.proposal_id}/approve`, { method: "POST" });
      state.changed.add(r.record.record_id);
      finish("approved", "Approved", `Saved. ${ridLink(r.record.record_id)} now has follow-up date <strong>${esc(r.record.next_follow_up_date)}</strong> (${esc(statusLabel(r.record).toLowerCase())}).`);
    } catch (err) {
      finish("stale", "Not saved", `<span class="error">${esc(err.message)}</span>`);
    }
  });
  $(".btn-reject", card).addEventListener("click", async () => {
    try {
      const r = await api(`/api/proposals/${p.proposal_id}/reject`, { method: "POST" });
      finish("rejected", "Rejected", `Discarded. ${ridLink(r.record.record_id)} is unchanged; its follow-up date is still <strong>${esc(r.record.next_follow_up_date || "not recorded")}</strong>.`);
    } catch (err) {
      finish("stale", "Error", `<span class="error">${esc(err.message)}</span>`);
    }
  });
  return card;
}

// Side panel: records

function visibleRecords() {
  const q = state.search.toLowerCase();
  return state.records.filter((r) => {
    if (state.filter === "open" && !r.is_open) return false;
    if (state.filter === "overdue" && r.follow_up_status !== "overdue") return false;
    if (state.filter === "changed" && !state.changed.has(r.record_id)) return false;
    if (!q) return true;
    return [r.record_id, r.customer_id, r.customer_name, r.owner_name || "unassigned", r.deal_stage]
      .some((v) => String(v).toLowerCase().includes(q));
  });
}

function renderRecords() {
  const rows = visibleRecords().map((r) => {
    const classes = ["clickable"];
    if (state.changed.has(r.record_id)) classes.push("changed");
    if (r.record_id === state.selectedId) classes.push("selected");
    return `<tr class="${classes.join(" ")}" data-open="${esc(r.record_id)}">
        <td>${ridLink(r.record_id)}</td>
        <td>${esc(r.customer_name)}<div class="muted">${esc(r.owner_name || "Unassigned")}</div></td>
        <td>${esc(r.deal_stage)}</td>
        <td class="nw">${esc(r.next_follow_up_date || "-")}</td>
        <td>${statusPill(r)}</td>
      </tr>`;
  }).join("");
  $("#records-table").innerHTML = `<thead><tr><th>ID</th><th>Customer / owner</th><th>Stage</th><th>Follow-up</th><th>Status</th></tr></thead>
    <tbody>${rows || `<tr class="empty-row"><td colspan="5">No records match this view.</td></tr>`}</tbody>`;
}

async function refreshRecords() {
  const { records } = await api("/api/records");
  state.records = records;
  renderRecords();
  // Keep the record panel in sync even when it isn't the visible tab.
  const current = records.find((r) => r.record_id === state.selectedId);
  if (current) renderDetailFacts(current);
}

// Side panel: record detail

function showTab(name) {
  $$(".tab").forEach((t) => t.classList.toggle("active", t.dataset.tab === name));
  ["records", "detail", "approvals"].forEach((t) => $(`#tab-${t}`).classList.toggle("hidden", t !== name));
}

function renderDetailFacts(r) {
  const facts = $("#detail-facts");
  if (!facts) return;
  facts.innerHTML = `
    <div class="detail-head">
      <div><h3>${esc(r.record_id)} &middot; ${esc(r.customer_name)}</h3><span class="muted">${esc(r.customer_id)}, ${esc(r.city)}</span></div>
      ${statusPill(r)}
    </div>
    <div class="detail-grid">
      <div><span class="field-label">Stage</span>${esc(r.deal_stage)}</div>
      <div><span class="field-label">Value</span>${inr(r.deal_value_inr)}</div>
      <div><span class="field-label">Owner</span>${esc(r.owner_name ? `${r.owner_name} (${r.team})` : "Unassigned")}</div>
      <div><span class="field-label">Monthly target</span>${r.monthly_target_inr ? inr(r.monthly_target_inr) + " (" + esc(r.target_month) + ")" : "Not recorded"}</div>
      <div><span class="field-label">Created</span>${esc(r.created_date)}</div>
      <div><span class="field-label">Last interaction</span>${esc(r.last_interaction_date)}</div>
      <div><span class="field-label">Next follow-up</span>${esc(r.next_follow_up_date || "Not recorded")}</div>
      <div><span class="field-label">Changed this session</span>${state.changed.has(r.record_id) ? "Yes" : "No"}</div>
    </div>
    <div class="detail-section">
      <h4>Notes (treated as data)</h4>
      <div class="note-box">${esc(r.notes || "No notes.")}${r.note_flags.map((f) => `<div class="flag">${esc(f)}</div>`).join("")}</div>
    </div>
    ${r.data_issues.length ? `<div class="detail-section"><h4>Data issues</h4><ul class="muted">${r.data_issues.map((d) => `<li>${esc(d)}</li>`).join("")}</ul></div>` : ""}`;
}

async function openRecord(id) {
  let record;
  try {
    record = await api(`/api/records/${encodeURIComponent(id)}`);
  } catch (err) {
    return;
  }
  state.selectedId = record.record_id;
  $("#detail-tab").disabled = false;
  $("#record-detail").innerHTML = `
    <div id="detail-facts"></div>
    <div class="detail-section">
      <h4>Change follow-up date</h4>
      <form id="change-form" class="change-form">
        <label class="visually-hidden" for="new-date">New follow-up date</label>
        <input id="new-date" type="date" required value="${esc(record.next_follow_up_date || state.health.reference_date)}" />
        <button type="submit" class="btn btn-secondary">Propose change</button>
      </form>
      <div id="change-error" class="form-error"></div>
      <p class="muted">A proposal is created first. The record changes only after you approve it.</p>
      <div id="detail-proposal"></div>
    </div>`;
  renderDetailFacts(record);
  $("#change-form").addEventListener("submit", async (e) => {
    e.preventDefault();
    $("#change-error").textContent = "";
    try {
      const p = await api("/api/proposals", { method: "POST", body: JSON.stringify({ record_id: record.record_id, new_date: $("#new-date").value, reason: "Proposed from the record panel" }) });
      const holder = $("#detail-proposal");
      holder.innerHTML = "";
      holder.appendChild(proposalCard(p));
      refreshApprovals();
    } catch (err) {
      $("#change-error").textContent = err.message;
    }
  });
  renderRecords();
  showTab("detail");
}

// Side panel: approvals

async function refreshApprovals() {
  const [audit, pending] = await Promise.all([api("/api/audit"), api("/api/proposals?status=pending")]);
  const count = $("#pending-count");
  count.textContent = pending.length;
  count.classList.toggle("hidden", pending.length === 0);
  const rows = audit.slice().reverse().map((a) => `<tr title="Proposal ${esc(a.proposal_id)}">
      <td class="nw">${esc(a.at.slice(11, 19))}</td>
      <td><span class="event event-${esc(a.event)}">${esc(a.event)}</span></td>
      <td>${ridLink(a.record_id)}</td>
      <td class="nw">${esc(a.old_follow_up_date || "Not recorded")}</td>
      <td class="nw">${esc(a.new_follow_up_date)}</td>
    </tr>`).join("");
  $("#audit-table").innerHTML = `<thead><tr><th>Time (UTC)</th><th>Event</th><th>Record</th><th>From</th><th>To</th></tr></thead>
    <tbody>${rows || `<tr class="empty-row"><td colspan="5">No proposals yet.</td></tr>`}</tbody>`;
}

// Start-up

async function init() {
  const health = await api("/api/health");
  state.health = health;
  $("#ref-date").textContent = health.reference_date;
  $("#record-count").textContent = health.record_count;
  const badge = $("#mode-badge");
  badge.textContent = health.simulated ? "Demo mode" : `Live: ${health.model}`;
  badge.className = `badge ${health.simulated ? "demo" : "live"}`;
  $("#demo-banner").classList.toggle("hidden", !health.simulated);

  const customers = await api("/api/customers");
  $("#customer-select").insertAdjacentHTML("beforeend", customers
    .map((c) => `<option value="${esc(c.customer_name)} (${esc(c.customer_id)})">${esc(c.customer_name)} (${esc(c.customer_id)})</option>`)
    .join(""));

  $$(".suggestion").forEach((b) => b.addEventListener("click", () => ask(b.dataset.q)));
  $("#customer-select").addEventListener("change", (e) => ($("#next-step-btn").disabled = !e.target.value));
  $("#next-step-btn").addEventListener("click", () => {
    const customer = $("#customer-select").value;
    if (customer) ask(`What should we do next for ${customer}, and why?`);
  });

  $("#ask-form").addEventListener("submit", (e) => {
    e.preventDefault();
    const question = $("#question").value;
    $("#question").value = "";
    ask(question);
  });
  $("#question").addEventListener("keydown", (e) => {
    if (e.key === "Enter" && !e.shiftKey) {
      e.preventDefault();
      $("#ask-form").requestSubmit();
    }
  });
  $("#new-chat").addEventListener("click", resetConversation);

  $$(".tab").forEach((t) => t.addEventListener("click", () => !t.disabled && showTab(t.dataset.tab)));
  $$(".seg").forEach((s) => s.addEventListener("click", () => {
    state.filter = s.dataset.filter;
    $$(".seg").forEach((x) => x.classList.toggle("active", x === s));
    renderRecords();
  }));
  $("#record-search").addEventListener("input", (e) => {
    state.search = e.target.value.trim();
    renderRecords();
  });

  // Record IDs anywhere on the page open the record; table rows do too.
  document.addEventListener("click", (e) => {
    const link = e.target.closest("[data-rid]");
    if (link) return openRecord(link.dataset.rid);
    const row = e.target.closest("tr[data-open]");
    if (row) openRecord(row.dataset.open);
  });
  document.addEventListener("keydown", (e) => {
    const link = e.target.closest?.("[data-rid]");
    if (link && (e.key === "Enter" || e.key === " ")) {
      e.preventDefault();
      openRecord(link.dataset.rid);
    }
  });

  // Reset asks for a second click instead of a browser dialog.
  let resetArmed = null;
  $("#reset-btn").addEventListener("click", async () => {
    const btn = $("#reset-btn");
    if (!resetArmed) {
      btn.textContent = "Click again to confirm";
      resetArmed = setTimeout(() => { btn.textContent = "Reset data"; resetArmed = null; }, 3000);
      return;
    }
    clearTimeout(resetArmed);
    resetArmed = null;
    btn.textContent = "Reset data";
    await api("/api/reset", { method: "POST" });
    state.changed.clear();
    const staleProposal = $("#detail-proposal");
    if (staleProposal) staleProposal.innerHTML = "";
    await Promise.all([refreshRecords(), refreshApprovals()]);
  });

  await Promise.all([refreshRecords(), refreshApprovals()]);
  $("#question").focus();
}

init().catch((err) => addErrorMessage(`Could not load the application: ${err.message}`));
