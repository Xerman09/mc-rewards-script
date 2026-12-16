"use strict";

const $ = (sel) => document.querySelector(sel);
let state = { accounts: [], settings: {}, job: {}, login: {} };
let toastTimer = null;

// ---------------------------------------------------------------- helpers
async function api(path, body) {
  const res = await fetch(path, {
    method: body === undefined ? "GET" : "POST",
    headers: { "Content-Type": "application/json" },
    body: body === undefined ? undefined : JSON.stringify(body),
  });
  const data = await res.json().catch(() => ({}));
  if (!res.ok || data.ok === false) throw new Error(data.error || `Request failed (${res.status})`);
  return data;
}

function toast(msg, kind = "ok") {
  const el = $("#toast");
  el.textContent = msg;
  el.className = `toast ${kind}`;
  clearTimeout(toastTimer);
  toastTimer = setTimeout(() => el.classList.add("hidden"), 3200);
}

async function act(fn, okMsg) {
  try {
    await fn();
    if (okMsg) toast(okMsg);
    await refresh();
  } catch (e) {
    toast(e.message, "error");
  }
}

const fmt = (n) => (Number(n) || 0).toLocaleString("en-US");
const esc = (s) => String(s ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));

// ---------------------------------------------------------------- render
function render() {
  const { accounts, job, login } = state;
  const busy = job.running || login.running;

  // status pill
  const pill = $("#status-pill");
  pill.className = "status-pill" + (job.running ? " running" : login.running ? " login" : "");
  $("#status-text").textContent = job.running
    ? `${job.mode === "daemon" ? "Daemon" : "Running"} · ${job.account || "all accounts"}`
    : login.running ? `Signing in · ${login.account}` : "Idle";

  // controls
  $("#btn-run").disabled = busy;
  $("#btn-daemon").disabled = busy;
  $("#btn-stop").disabled = !job.running;

  // target + filter selects (preserve selection)
  syncSelect($("#target-select"), accounts.map((a) => a.name), "All enabled accounts");
  syncSelect($("#log-filter"), accounts.map((a) => a.name), "All");

  // login banner
  $("#login-banner").classList.toggle("hidden", !login.running);
  $("#login-name").textContent = login.account || "";

  // stats
  let total = 0, today = 0, done = 0;
  accounts.forEach((a) => {
    const s = a.status && a.status.status;
    if (s) {
      total += s.total_points || 0;
      today += s.points_earned_today || 0;
      if (s.total_search_max > 0 && s.remaining_search_points <= 0) done++;
    }
  });
  $("#stat-accounts").textContent = accounts.length;
  $("#stat-points").textContent = fmt(total);
  $("#stat-today").textContent = fmt(today);
  $("#stat-done").textContent = `${done}/${accounts.length}`;

  // cards
  $("#empty").classList.toggle("hidden", accounts.length > 0);
  $("#accounts").innerHTML = accounts.map((a) => cardHtml(a, busy)).join("");
}

function syncSelect(sel, names, allLabel) {
  const current = sel.value;
  const wanted = ["", ...names];
  const existing = Array.from(sel.options).map((o) => o.value);
  if (wanted.join("|") !== existing.join("|")) {
    sel.innerHTML = `<option value="">${allLabel}</option>` + names.map((n) => `<option value="${esc(n)}">${esc(n)}</option>`).join("");
    sel.value = names.includes(current) ? current : "";
  }
}

function cardHtml(a, busy) {
  const st = a.status || null;
  const s = st && st.status;
  const name = esc(a.name);

  let authBadge;
  if (st && st.authenticated === false) authBadge = `<span class="badge bad">Signed out</span>`;
  else if (s) authBadge = `<span class="badge ok">Signed in</span>`;
  else if (a.has_profile) authBadge = `<span class="badge warn">Not checked yet</span>`;
  else authBadge = `<span class="badge bad">Needs sign-in</span>`;

  const tier = s ? s.tier : null;
  const tierBadge = tier ? `<span class="badge tier-${tier.toLowerCase()}">${esc(tier)}</span>` : "";
  const enabledBadge = a.enabled ? "" : `<span class="badge">Disabled</span>`;

  const totalPts = s ? s.total_points : 0;
  const goal = a.goal_points || 1;
  const pct = Math.min(100, (totalPts / goal) * 100);
  const searchTxt = s ? `${s.total_search_earned}/${s.total_search_max}` : "—";
  const eta = st && st.goal_reached ? "Goal reached 🎉" : st && st.estimated_days_left ? `~${st.estimated_days_left} days left` : "";
  const isLoggingIn = state.login.running && state.login.account === a.name;

  return `
  <article class="card glass ${a.enabled ? "" : "disabled"}" data-name="${name}">
    <div class="card-head">
      <div class="avatar">${esc(a.name.charAt(0).toUpperCase())}</div>
      <div class="card-title">
        <h3 title="${name}">${name}</h3>
        <div class="badges">${authBadge}${tierBadge}${enabledBadge}</div>
      </div>
    </div>
    <div class="metrics">
      <div class="metric"><span>Points</span><b>${s ? fmt(totalPts) : "—"}</b></div>
      <div class="metric"><span>Today</span><b>${s ? fmt(s.points_earned_today) : "—"}</b></div>
      <div class="metric"><span>Searches</span><b>${searchTxt}</b></div>
    </div>
    <div>
      <div class="goal-row"><span title="${esc(a.goal_name)}">${esc(a.goal_name)} · ${fmt(goal)} pts</span><span>${pct.toFixed(1)}%</span></div>
      <div class="progress"><div style="width:${pct}%"></div></div>
      <div class="goal-row" style="margin-top:6px"><span class="updated">${st && st.updated_at ? "Updated " + esc(st.updated_at) : "No run yet"}</span><span>${esc(eta)}</span></div>
    </div>
    <div class="card-actions">
      <button class="btn ${a.has_profile ? "ghost" : "primary"} small" data-act="login" ${busy ? "disabled" : ""}>${isLoggingIn ? "Signing in…" : a.has_profile ? "Re-sign in" : "Sign in"}</button>
      <button class="btn primary small" data-act="run" ${busy || !a.enabled ? "disabled" : ""}>▶ Run</button>
      <button class="btn ghost small" data-act="toggle" ${busy ? "disabled" : ""}>${a.enabled ? "Disable" : "Enable"}</button>
      <button class="btn ghost small" data-act="goal">🎯 Goal</button>
      <button class="btn ghost small" data-act="remove" ${busy ? "disabled" : ""} title="Remove from list">🗑</button>
    </div>
  </article>`;
}

// ---------------------------------------------------------------- data
async function refresh() {
  try {
    state = await api("/api/state");
    render();
  } catch (e) {
    $("#status-text").textContent = "GUI server offline";
  }
}

// ---------------------------------------------------------------- logs
function classifyLine(line) {
  if (line.startsWith("[GUI]")) return "gui";
  if (/\|\s*(ERROR|CRITICAL)\s*\|/.test(line) || /Traceback|Error:/.test(line)) return "error";
  if (/\|\s*WARNING\s*\|/.test(line)) return "warn";
  if (/complete|GOAL REACHED|Completed \d+\/\d+/i.test(line)) return "good";
  return "";
}

function lineMatchesFilter(line, filter) {
  if (!filter) return true;
  return line.includes(`[${filter}]`) || line.includes(`'${filter}'`) || line.includes(`${filter}/`) || line.startsWith("[GUI]");
}

function appendLog(line) {
  const logs = $("#logs");
  const div = document.createElement("div");
  div.className = "log-line " + classifyLine(line);
  div.textContent = line;
  div.dataset.raw = line;
  div.hidden = !lineMatchesFilter(line, $("#log-filter").value);
  logs.appendChild(div);
  while (logs.childElementCount > 2500) logs.firstElementChild.remove();
  if ($("#autoscroll").checked && !div.hidden) logs.scrollTop = logs.scrollHeight;
}

function connectLogs() {
  const es = new EventSource("/api/logs");
  es.onmessage = (ev) => {
    try { appendLog(JSON.parse(ev.data).line); } catch (_) { /* ignore */ }
  };
  es.onerror = () => { /* EventSource auto-reconnects with Last-Event-ID */ };
}

// ---------------------------------------------------------------- settings
function openSettings() {
  const form = $("#settings-form");
  const s = state.settings || {};
  Array.from(form.elements).forEach((el) => {
    if (!el.name) return;
    if (el.type === "checkbox") el.checked = !!s[el.name];
    else el.value = s[el.name] ?? "";
  });
  $("#settings-modal").classList.remove("hidden");
}
const closeSettings = () => $("#settings-modal").classList.add("hidden");

// ---------------------------------------------------------------- events
function bind() {
  $("#btn-run").addEventListener("click", () =>
    act(() => api("/api/run", { mode: "run", account: $("#target-select").value || null, headed: $("#headed-check").checked }), "Run started"));
  $("#btn-daemon").addEventListener("click", () =>
    act(() => api("/api/run", { mode: "daemon", account: $("#target-select").value || null, headed: $("#headed-check").checked }), "Daemon started"));
  $("#btn-stop").addEventListener("click", () => act(() => api("/api/stop", {}), "Stopping…"));

  $("#add-form").addEventListener("submit", (e) => {
    e.preventDefault();
    const input = $("#add-name");
    const name = input.value.trim();
    if (!name) return;
    act(async () => { await api("/api/accounts/add", { name }); input.value = ""; }, `Added ${name}. Click “Sign in” next.`);
  });

  $("#accounts").addEventListener("click", (e) => {
    const btn = e.target.closest("button[data-act]");
    if (!btn) return;
    const name = btn.closest(".card").dataset.name;
    const actName = btn.dataset.act;
    if (actName === "login") act(() => api("/api/login/start", { name }), "Browser opening — sign in there");
    else if (actName === "run") act(() => api("/api/run", { mode: "run", account: name, headed: $("#headed-check").checked }), `Running ${name}`);
    else if (actName === "toggle") act(() => api("/api/accounts/toggle", { name }));
    else if (actName === "remove") {
      if (confirm(`Remove "${name}" from the list?\n(Its saved browser login folder stays on disk.)`))
        act(() => api("/api/accounts/remove", { name }), `Removed ${name}`);
    } else if (actName === "goal") {
      const acc = state.accounts.find((a) => a.name === name);
      const pts = prompt(`Goal points for ${name}:`, acc ? acc.goal_points : 11965);
      if (pts === null) return;
      const gname = prompt("Goal name:", acc ? acc.goal_name : "");
      act(() => api("/api/accounts/goal", { name, goal_points: pts, goal_name: gname || undefined }), "Goal updated");
    }
  });

  $("#btn-login-done").addEventListener("click", () => act(() => api("/api/login/done", {}), "Saving session…"));
  $("#btn-login-cancel").addEventListener("click", () => act(() => api("/api/login/cancel", {}), "Sign-in cancelled"));

  $("#btn-settings").addEventListener("click", openSettings);
  $("#btn-close-settings").addEventListener("click", closeSettings);
  $("#btn-cancel-settings").addEventListener("click", closeSettings);
  $("#settings-modal").addEventListener("click", (e) => { if (e.target.id === "settings-modal") closeSettings(); });
  document.addEventListener("keydown", (e) => { if (e.key === "Escape") closeSettings(); });
  $("#settings-form").addEventListener("submit", (e) => {
    e.preventDefault();
    const payload = {};
    Array.from(e.target.elements).forEach((el) => {
      if (!el.name) return;
      payload[el.name] = el.type === "checkbox" ? el.checked : el.value;
    });
    act(async () => { await api("/api/settings", payload); closeSettings(); }, "Settings saved");
  });

  $("#log-filter").addEventListener("change", () => {
    const f = $("#log-filter").value;
    document.querySelectorAll(".log-line").forEach((el) => { el.hidden = !lineMatchesFilter(el.dataset.raw, f); });
    $("#logs").scrollTop = $("#logs").scrollHeight;
  });
  $("#btn-clear").addEventListener("click", () => act(async () => { await api("/api/logs/clear", {}); $("#logs").innerHTML = ""; }));
}

bind();
refresh();
connectLogs();
setInterval(refresh, 3000);
