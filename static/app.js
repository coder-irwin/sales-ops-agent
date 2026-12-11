"use strict";

const $ = (sel) => document.querySelector(sel);
const state = { history: [], changed: new Set(), health: null };

// ---------------------------------------------------------------- helpers
function esc(s) {
  return String(s ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
}
const inr = (v) => (typeof v === "number" ? "INR " + v.toLocaleString("en-US") : "—");

function inline(s) {
  // s is already HTML-escaped
  return s
    .replace(/`([^`]+)`/g, "<code>$1</code>")
    .replace(/\*\*([^*]+)\*\*/g, "<strong>$1</strong>")
    .replace(/(^|[\s(])_([^_]+)_(?=[\s).,;:]|$)/g, "$1<em>$2</em>")
    .replace(/\b(D-\d{4})\b/g, '<span class="rid">$1</span>')
    .replace(/(Playbook\s*§?\s*0?[1-8])\b/g, '<span class="pb">$1</span>');
}

// Minimal, safe Markdown: everything is escaped first, then a small subset is formatted.
function md(text) {
  const lines = esc(text).split("\n");
  let html = "", i = 0;
  while (i < lines.length) {
    const l = lines[i];
    if (/^\s*\|.*\|\s*$/.test(l) && i + 1 < lines.length && /^\s*\|[\s:|-]+\|\s*$/.test(lines[i + 1])) {
      const cells = (row) => row.trim().replace(/^\||\|$/g, "").split("|").map((c) => inline(c.trim()));
      html += "<table class='md'><thead><tr>" + cells(l).map((c) => `<th>${c}</th>`).join("") + "</tr></thead><tbody>";
      i += 2;
      while (i < lines.length && /^\s*\|.*\|\s*$/.test(lines[i])) {
        html += "<tr>" + cells(lines[i]).map((c) => `<td>${c}</td>`).join("") + "</tr>";
        i++;
      }
      html += "</tbody></table>";
      continue;
    }
    if (/^#{1,4}\s/.test(l)) { const n = l.match(/^#+/)[0].length; html += `<h${n + 2}>${inline(l.replace(/^#+\s/, ""))}</h${n + 2}>`; i++; continue; }
    if (/^&gt;\s?/.test(l)) {
      let q = [];
      while (i < lines.length && /^&gt;\s?/.test(lines[i])) { q.push(inline(lines[i].replace(/^&gt;\s?/, ""))); i++; }
      html += `<blockquote>${q.join("<br>")}</blockquote>`;
      continue;
    }
    if (/^\s*([-*]|\d+\.)\s/.test(l)) {
      const ordered = /^\s*\d+\.\s/.test(l);
      html += ordered ? "<ol>" : "<ul>";
      while (i < lines.length && /^\s*([-*]|\d+\.)\s/.test(lines[i])) {
        html += `<li>${inline(lines[i].replace(/^\s*([-*]|\d+\.)\s/, ""))}</li>`;
        i++;
      }
      html += ordered ? "</ol>" : "</ul>";
      continue;
    }
    if (l.trim() === "") { i++; continue; }
    html += `<p>${inline(l)}</p>`;
    i++;
  }
  return html;
}

async function api(path, opts = {}) {
  const res = await fetch(path, { headers: { "Content-Type": "application/json" }, ...opts });
  const body = await res.json().catch(() => ({}));
  if (!res.ok) throw new Error(body.detail || `HTTP ${res.status}`);
  return body;
}

// ---------------------------------------------------------------- rendering
function addUserMessage(q) {
  const div = document.createElement("div");
  div.className = "msg user";
  div.textContent = q;
  $("#messages").appendChild(div);
  div.scrollIntoView({ behavior: "smooth", block: "end" });
}

function addPending() {
  const div = document.createElement("div");
  div.className = "msg bot pending";
  div.textContent = state.health?.simulated ? "Running data tools (demo mode)…" : "Thinking and calling data tools…";
  $("#messages").appendChild(div);
  return div;
}

function evidenceTable(records) {
  if (!records.length) return "<p class='muted'>No record-level evidence for this answer.</p>";
  const rows = records.map((r) => `<tr>
      <td><span class="rid">${esc(r.record_id)}</span></td><td>${esc(r.customer_name)}</td>
      <td>${esc(r.owner_name || "UNASSIGNED")}</td><td>${esc(r.deal_stage)}</td>
      <td class="num">${inr(r.deal_value_inr)}</td><td class="nw">${esc(r.last_interaction_date)}</td>
      <td class="nw">${esc(r.next_follow_up_date || "—")}</td><td><span class="st st-${esc(r.follow_up_status)}">${esc(r.follow_up_status)}${r.days_overdue ? " (" + r.days_overdue + "d)" : ""}</span></td>
      <td class="note">${esc(r.notes)}${r.note_flags.map((f) => `<div class="flag">${esc(f)}</div>`).join("")}</td>
    </tr>`).join("");
  return `<table class="evidence"><thead><tr><th>ID</th><th>Customer</th><th>Owner</th><th>Stage</th><th>Value</th>
    <th>Last interaction</th><th>Follow-up</th><th>Status</th><th>Notes (data)</th></tr></thead><tbody>${rows}</tbody></table>`;
}

function proposalCard(p) {
  const card = document.createElement("div");
  card.className = "proposal";
  card.innerHTML = `
    <div class="p-title">Proposed follow-up date change <span class="p-status pending">Pending approval</span></div>
    <div class="p-grid">
      <div><label>Record</label><span class="rid">${esc(p.record_id)}</span> ${esc(p.customer_name)}</div>
      <div><label>Current date</label><span class="old">${esc(p.old_follow_up_date || "(not recorded)")}</span></div>
      <div><label>Proposed date</label><span class="new">${esc(p.new_follow_up_date)}</span></div>
    </div>
    ${p.warnings.map((w) => `<div class="warn">⚠ ${esc(w)}</div>`).join("")}
    <div class="p-actions">
      <button class="approve">Approve and save</button>
      <button class="reject">Reject</button>
    </div>
    <div class="p-result"></div>`;
  const setDone = (cls, text, html) => {
    card.querySelectorAll("button").forEach((b) => (b.disabled = true));
    const st = card.querySelector(".p-status");
    st.className = "p-status " + cls;
    card.classList.add("decided-" + cls);
    st.textContent = text;
    card.querySelector(".p-result").innerHTML = html;
  };
  card.querySelector(".approve").onclick = async () => {
    try {
      const r = await api(`/api/proposals/${p.proposal_id}/approve`, { method: "POST" });
      state.changed.add(r.record.record_id);
      setDone("approved", "Approved", `Saved. <span class="rid">${esc(r.record.record_id)}</span> follow-up date is now
        <strong>${esc(r.record.next_follow_up_date)}</strong> (status: ${esc(r.record.follow_up_status)}).`);
      refreshSide();
    } catch (e) {
      setDone("stale", "Not saved", `<span class="err">${esc(e.message)}</span>`);
      refreshSide();
    }
  };
  card.querySelector(".reject").onclick = async () => {
    try {
      const r = await api(`/api/proposals/${p.proposal_id}/reject`, { method: "POST" });
      setDone("rejected", "Rejected", `Discarded. <span class="rid">${esc(r.record.record_id)}</span> is unchanged:
        follow-up date remains <strong>${esc(r.record.next_follow_up_date || "(not recorded)")}</strong>.`);
      refreshSide();
    } catch (e) {
      setDone("stale", "Error", `<span class="err">${esc(e.message)}</span>`);
    }
  };
  return card;
}

function addBotMessage(res) {
  const div = document.createElement("div");
  div.className = "msg bot";
  const badge = res.simulated
    ? `<span class="badge demo">Simulated (demo)</span>`
    : `<span class="badge live">${esc(res.model)}</span>`;
  div.innerHTML = `<div class="answer-head">${badge}<span class="muted">reference date ${esc(res.reference_date)}</span></div>
    <div class="answer">${md(res.answer)}</div>`;

  res.proposals.filter((p) => p.status === "pending").forEach((p) => div.appendChild(proposalCard(p)));

  if (res.warnings.length) {
    const w = document.createElement("div");
    w.className = "grounding-warn";
    w.innerHTML = "<strong>Grounding check:</strong><ul>" + res.warnings.map((x) => `<li>${esc(x)}</li>`).join("") + "</ul>";
    div.appendChild(w);
  }

  const ev = document.createElement("details");
  ev.className = "sources";
  ev.open = true;
  const pb = res.playbook_sections.map((s) => `<details class="pbsec"><summary><span class="pb">Playbook ${esc(s.section)}</span> ${esc(s.title)}</summary><p>${esc(s.text)}</p></details>`).join("");
  ev.innerHTML = `<summary>Sources: ${res.evidence_records.length} record(s), ${res.playbook_sections.length} playbook section(s), ${res.tool_calls.length} tool call(s)</summary>
    <h4>Records <span class="muted">(snapshot when answered)</span></h4>${evidenceTable(res.evidence_records)}
    <h4>Playbook sections</h4>${pb || "<p class='muted'>None cited.</p>"}
    <details class="trace"><summary>Tool calls (raw)</summary>${res.tool_calls.map((c) => `<div class="call"><code>${esc(c.name)}(${esc(JSON.stringify(c.input))})</code>${c.is_error ? ' <span class="err">error</span>' : ""}<pre>${esc(JSON.stringify(c.output, null, 2))}</pre></div>`).join("") || "<p class='muted'>No tool calls.</p>"}</details>`;
  div.appendChild(ev);

  $("#messages").appendChild(div);
  div.scrollIntoView({ behavior: "smooth", block: "start" });
}

async function ask(q) {
  if (!q.trim()) return;
  addUserMessage(q);
  const pending = addPending();
  $("#ask-btn").disabled = true;
  try {
    const res = await api("/api/ask", { method: "POST", body: JSON.stringify({ question: q, history: state.history.slice(-6) }) });
    pending.remove();
    addBotMessage(res);
    state.history.push({ role: "user", content: q }, { role: "assistant", content: res.answer });
    if (res.proposals.length) refreshSide();
  } catch (e) {
    pending.className = "msg bot error";
    pending.textContent = "Error: " + e.message;
  } finally {
    $("#ask-btn").disabled = false;
  }
}

// ---------------------------------------------------------------- side panel
async function refreshSide() {
  const { records } = await api("/api/records");
  $("#records-table").innerHTML = `<thead><tr><th>ID</th><th>Customer</th><th>Owner</th><th>Stage</th><th>Follow-up</th><th>Status</th></tr></thead><tbody>` +
    records.map((r) => `<tr class="${state.changed.has(r.record_id) ? "changed" : ""}">
      <td class="rid">${esc(r.record_id)}</td><td>${esc(r.customer_name)}</td><td>${esc(r.owner_name || "UNASSIGNED")}</td>
      <td>${esc(r.deal_stage)}</td><td class="nw">${esc(r.next_follow_up_date || "—")}</td>
      <td><span class="st st-${esc(r.follow_up_status)}">${esc(r.follow_up_status)}</span></td></tr>`).join("") + "</tbody>";
  const audit = await api("/api/audit");
  $("#audit-table").innerHTML = `<thead><tr><th>Time (UTC)</th><th>Event</th><th>Proposal</th><th>Record</th><th>Old → New</th></tr></thead><tbody>` +
    (audit.length ? audit.slice().reverse().map((a) => `<tr><td>${esc(a.at.replace("T", " ").slice(0, 19))}</td><td><span class="ev ev-${esc(a.event)}">${esc(a.event)}</span></td>
      <td class="nw">${esc(a.proposal_id)}</td><td class="rid">${esc(a.record_id)}</td><td>${esc(a.old_follow_up_date || "—")} → ${esc(a.new_follow_up_date)}</td></tr>`).join("")
      : `<tr><td colspan="5" class="muted">No proposals yet.</td></tr>`) + "</tbody>";
}

// ---------------------------------------------------------------- init
async function init() {
  const h = await api("/api/health");
  state.health = h;
  $("#ref-date").textContent = h.reference_date;
  $("#model-name").textContent = h.model;
  const badge = $("#mode-badge");
  badge.textContent = h.simulated ? "DEMO MODE · simulated model" : "LIVE · " + h.mode;
  badge.className = "badge " + (h.simulated ? "demo" : "live");
  $("#demo-banner").classList.toggle("hidden", !h.simulated);

  const customers = await api("/api/customers");
  $("#customer-select").innerHTML += customers.map((c) => `<option value="${esc(c.customer_name)} (${esc(c.customer_id)})">${esc(c.customer_name)} (${esc(c.customer_id)})</option>`).join("");

  document.querySelectorAll(".chip[data-q]").forEach((b) => (b.onclick = () => ask(b.dataset.q)));
  $("#next-step-btn").onclick = () => {
    const c = $("#customer-select").value;
    if (c) ask(`What should we do next for ${c}, and why?`);
  };
  $("#ask-form").onsubmit = (e) => {
    e.preventDefault();
    const q = $("#question").value;
    $("#question").value = "";
    ask(q);
  };
  $("#question").addEventListener("keydown", (e) => {
    if (e.key === "Enter" && !e.shiftKey) { e.preventDefault(); $("#ask-form").requestSubmit(); }
  });
  document.querySelectorAll(".tab").forEach((t) => (t.onclick = () => {
    document.querySelectorAll(".tab").forEach((x) => x.classList.toggle("active", x === t));
    $("#tab-records").classList.toggle("hidden", t.dataset.tab !== "records");
    $("#tab-audit").classList.toggle("hidden", t.dataset.tab !== "audit");
  }));
  $("#reset-btn").onclick = async () => {
    await api("/api/reset", { method: "POST" });
    state.changed.clear();
    refreshSide();
  };
  refreshSide();
}

init().catch((e) => {
  document.body.insertAdjacentHTML("afterbegin", `<div class="msg error">Failed to load: ${esc(e.message)}</div>`);
});
