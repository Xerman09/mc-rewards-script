"use strict";

const $ = (sel) => document.querySelector(sel);
let state = { accounts: [], settings: {}, job: {}, mobile_job: {}, login: {} };
let historyData = { days: [], by_account: {} };
let expandedHistoryDates = new Set();
let toastTimer = null;
let logCounter = 0;
let levelFilter = "";
let lastTotalPts = 0;
let lastTodayPts = 0;
let refreshInFlight = false;
let logEventSource = null;

const COUPON_PRESETS = {
  puregold_1000: { label: "Puregold ₱1,000", php: 1000, pts: 23930 },
  puregold_500: { label: "Puregold ₱500", php: 500, pts: 11965 },
  puregold_100: { label: "Puregold ₱100", php: 100, pts: 2400 },
  sm_500: { label: "SM Gift Pass ₱500", php: 500, pts: 11965 },
  sm_100: { label: "SM Gift Pass ₱100", php: 100, pts: 2400 },
  robinsons_500: { label: "Robinsons ₱500", php: 500, pts: 11965 },
  grab_200: { label: "GrabGifts ₱200", php: 200, pts: 4800 },
  ewallet_100: { label: "GCash / Maya ₱100", php: 100, pts: 2400 },
};

const fmtPhp = (v) =>
  "₱" + (Number(v) || 0).toLocaleString("en-PH", { minimumFractionDigits: 2, maximumFractionDigits: 2 });

function getActiveCoupon() {
  const key = $("#coupon-preset").value;
  let php = 500;
  let pts = 11965;
  if (key === "custom") {
    php = Math.max(1, Number($("#custom-php").value) || 500);
    pts = Math.max(1, Number($("#custom-pts").value) || 11965);
  } else if (COUPON_PRESETS[key]) {
    php = COUPON_PRESETS[key].php;
    pts = COUPON_PRESETS[key].pts;
  }
  const voucher = $("#gold-voucher").checked;
  const effectivePts = voucher ? Math.max(1, pts - 200) : pts;
  return { php, pts: effectivePts, rawPts: pts, voucher };
}

function renderValuation() {
  const { php, pts, voucher } = getActiveCoupon();
  const ratePerPt = php / pts;
  const totalPhp = lastTotalPts * ratePerPt;
  const todayPhp = lastTodayPts * ratePerPt;
  const redeemableCount = Math.floor(lastTotalPts / pts);
  const ptsToNext = pts - (lastTotalPts % pts);

  $("#custom-coupon-row").classList.toggle("hidden", $("#coupon-preset").value !== "custom");
  $("#stat-points-php").textContent = fmtPhp(totalPhp);
  $("#stat-today-php").textContent = `+${fmtPhp(todayPhp)}`;
  $("#val-total-php").textContent = fmtPhp(totalPhp);
  $("#val-total-pts").textContent = `${fmt(lastTotalPts)} PTS`;
  $("#val-today-php").textContent = `+${fmtPhp(todayPhp)}`;
  $("#val-today-pts").textContent = `+${fmt(lastTodayPts)} PTS`;
  $("#val-redeemable").textContent = `${redeemableCount}× ₱${fmt(php)}`;
  $("#val-next-coupon").textContent =
    redeemableCount > 0 && lastTotalPts % pts === 0
      ? "READY TO REDEEM"
      : `${fmt(ptsToNext)} PTS TO NEXT`;
  $("#val-rate-1k").textContent = fmtPhp(ratePerPt * 1000);
  $("#val-rate-unit").textContent = voucher ? `PER 1K PTS (${fmt(pts)} COST)` : `PER 1K PTS`;

  const simRaw = $("#sim-pts").value;
  const simPts = simRaw === "" ? lastTotalPts : Math.max(0, Number(simRaw) || 0);
  const simPhp = simPts * ratePerPt;
  const simCoupons = Math.floor(simPts / pts);
  $("#sim-php").textContent = fmtPhp(simPhp);
  $("#sim-coupons").textContent =
    simPts > 0 ? `${simCoupons}× ₱${fmt(php)} COUPON${simCoupons === 1 ? "" : "S"}` : "";
}

function loadValuationPrefs() {
  try {
    const saved = JSON.parse(localStorage.getItem("atech_val_prefs") || "{}");
    if (saved.preset && ($("#coupon-preset").querySelector(`option[value="${saved.preset}"]`))) {
      $("#coupon-preset").value = saved.preset;
    }
    if (typeof saved.voucher === "boolean") $("#gold-voucher").checked = saved.voucher;
    if (saved.customPhp) $("#custom-php").value = saved.customPhp;
    if (saved.customPts) $("#custom-pts").value = saved.customPts;
  } catch (_) { /* ignore */ }
}

function saveValuationPrefs() {
  try {
    localStorage.setItem(
      "atech_val_prefs",
      JSON.stringify({
        preset: $("#coupon-preset").value,
        voucher: $("#gold-voucher").checked,
        customPhp: $("#custom-php").value,
        customPts: $("#custom-pts").value,
      })
    );
  } catch (_) { /* ignore */ }
}

function getSortedAccounts(accounts) {
  const mode = $("#roster-sort") ? $("#roster-sort").value : "oldest";
  const list = accounts.map((a, idx) => ({ a, idx }));
  const ptsOf = (a) => (a.status && a.status.status ? Number(a.status.status.total_points) || 0 : -1);
  const todayOf = (a) => (a.status && a.status.status ? Number(a.status.status.points_earned_today) || 0 : -1);

  const isCapMet = (a) => {
    const s = a.status && a.status.status;
    return !!(s && s.total_search_max > 0 && s.remaining_search_points <= 0);
  };
  const remOf = (a) => {
    const s = a.status && a.status.status;
    return s && s.total_search_max > 0 ? Number(s.remaining_search_points) || 0 : 9999;
  };

  if (mode === "incomplete_first") {
    list.sort((x, y) => Number(isCapMet(x.a)) - Number(isCapMet(y.a)) || remOf(y.a) - remOf(x.a) || x.idx - y.idx);
  } else if (mode === "newest") {
    list.sort((x, y) => y.idx - x.idx);
  } else if (mode === "highest") {
    list.sort((x, y) => ptsOf(y.a) - ptsOf(x.a) || todayOf(y.a) - todayOf(x.a) || x.idx - y.idx);
  } else if (mode === "lowest") {
    list.sort((x, y) => ptsOf(x.a) - ptsOf(y.a) || todayOf(x.a) - todayOf(y.a) || x.idx - y.idx);
  } else if (mode === "today_desc") {
    list.sort((x, y) => todayOf(y.a) - todayOf(x.a) || ptsOf(y.a) - ptsOf(x.a) || x.idx - y.idx);
  }
  return list.map((x) => x.a);
}

function renderRoster(accounts, busy) {
  $("#empty").classList.toggle("hidden", accounts.length > 0);
  $("#accounts").innerHTML = getSortedAccounts(accounts).map((a) => cardHtml(a, busy)).join("");
}

function loadSortPrefs() {
  try {
    const r = localStorage.getItem("atech_roster_sort");
    if (r && $("#roster-sort") && $("#roster-sort").querySelector(`option[value="${r}"]`)) {
      $("#roster-sort").value = r;
    }
    const h = localStorage.getItem("atech_history_sort");
    if (h && $("#history-sort") && $("#history-sort").querySelector(`option[value="${h}"]`)) {
      $("#history-sort").value = h;
    }
  } catch (_) { /* ignore */ }
}

// ---------------------------------------------------------------- helpers
async function api(path, body, timeoutMs = 8000) {
  const ctrl = new AbortController();
  const timer = setTimeout(() => ctrl.abort(), timeoutMs);
  try {
    const res = await fetch(path, {
      method: body === undefined ? "GET" : "POST",
      headers: { "Content-Type": "application/json" },
      body: body === undefined ? undefined : JSON.stringify(body),
      signal: ctrl.signal,
    });
    const data = await res.json().catch(() => ({}));
    if (!res.ok || data.ok === false) throw new Error(data.error || `Request failed (${res.status})`);
    return data;
  } finally {
    clearTimeout(timer);
  }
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
const esc = (s) =>
  String(s ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));

function fmtElapsed(startedAt) {
  if (!startedAt) return "";
  const secs = Math.max(0, Math.floor(Date.now() / 1000 - startedAt));
  const h = String(Math.floor(secs / 3600)).padStart(2, "0");
  const m = String(Math.floor((secs % 3600) / 60)).padStart(2, "0");
  const s = String(secs % 60).padStart(2, "0");
  return `${h}:${m}:${s}`;
}

function updateClock() {
  const now = new Date();
  const str = now.toLocaleTimeString("en-GB", { timeZone: "Asia/Manila", hour12: false });
  $("#clock").textContent = `${str} PHT`;

  const webRunning = !!(state.job && state.job.running && state.job.started_at);
  const mobRunning = !!(state.mobile_job && state.mobile_job.running && state.mobile_job.started_at);
  if (webRunning && mobRunning) {
    $("#status-meta").textContent = `[WEB ${fmtElapsed(state.job.started_at)} · MOB ${fmtElapsed(state.mobile_job.started_at)}]`;
  } else if (webRunning) {
    const pid = state.job.pid ? `PID ${state.job.pid} · ` : "";
    $("#status-meta").textContent = `[${pid}${fmtElapsed(state.job.started_at)}]`;
  } else if (mobRunning) {
    const pid = state.mobile_job.pid ? `PID ${state.mobile_job.pid} · ` : "";
    $("#status-meta").textContent = `[${pid}${fmtElapsed(state.mobile_job.started_at)}]`;
  } else {
    $("#status-meta").textContent = "";
  }
}

// ---------------------------------------------------------------- render
function render() {
  const { accounts, job, login } = state;
  const mobileJob = state.mobile_job || {};
  const busy = job.running || login.running;
  const mobileRunning = !!mobileJob.running;
  const anyJobRunning = job.running || mobileRunning;

  // status strip
  const pill = $("#status-pill");
  pill.className = "cmd-status" + (anyJobRunning ? " running" : login.running ? " login" : "");
  if (job.running) {
    const mode =
      job.mode === "daemon"
        ? "DAEMON"
        : job.mode === "finish-caps"
          ? "FINISH-CAPS"
          : job.mode === "mobile-app"
            ? "MOBILE-APP"
            : job.mode === "referral-search"
              ? "REF-SEARCH"
              : job.mode === "welcome-quest"
                ? "WELCOME-QUEST"
                : job.mode === "sync"
                  ? "SYNC"
                  : "RUN";
    const tgt = (job.account || (job.mode === "finish-caps" ? "INCOMPLETE" : "ALL")).toUpperCase();
    $("#status-text").textContent = mobileRunning
      ? `SYS: ${mode} // ${tgt} + MOBILE-APP`
      : `SYS: ${mode} // ${tgt}`;
  } else if (mobileRunning) {
    const mtgt = (mobileJob.account || "ALL").toUpperCase();
    $("#status-text").textContent = `SYS: MOBILE-APP // ${mtgt}`;
  } else if (login.running) {
    $("#status-text").textContent = `SYS: AUTH // ${(login.account || "").toUpperCase()}`;
  } else {
    $("#status-text").textContent = "SYS: IDLE";
  }
  updateClock();

  // controls (mobile-app runs independently via ADB alongside web jobs)
  $("#btn-run").disabled = busy;
  $("#btn-daemon").disabled = busy;
  $("#btn-ref-search").disabled = busy;
  $("#btn-welcome-quest").disabled = busy;
  $("#btn-mobile-app").disabled = mobileRunning;
  $("#btn-sync").disabled = busy;
  $("#btn-stop").disabled = !anyJobRunning;

  // selects
  syncSelect($("#target-select"), accounts.map((a) => a.name), "ALL ENABLED");
  syncSelect($("#log-filter"), accounts.map((a) => a.name), "ALL PROFILES");
  syncSelect($("#history-filter"), accounts.map((a) => a.name), "ALL ACCOUNTS");

  // login banner
  $("#login-banner").classList.toggle("hidden", !login.running);
  $("#login-name").textContent = (login.account || "").toUpperCase();

  // KPIs
  let total = 0, today = 0, done = 0, enabledCount = 0, incompleteEnabled = 0;
  accounts.forEach((a) => {
    if (a.enabled) enabledCount++;
    const s = a.status && a.status.status;
    const capMet = !!(s && s.total_search_max > 0 && s.remaining_search_points <= 0);
    if (s) {
      total += s.total_points || 0;
      today += s.points_earned_today || 0;
      if (capMet) done++;
    }
    if (a.enabled && !capMet) incompleteEnabled++;
  });
  lastTotalPts = total;
  lastTodayPts = today;
  $("#stat-accounts").textContent = `${enabledCount} / ${accounts.length}`;
  $("#stat-points").innerHTML = `${fmt(total)} <small>PTS</small>`;
  $("#stat-today").innerHTML = `+${fmt(today)} <small>PTS</small>`;
  $("#stat-done").textContent = `${done} / ${accounts.length}`;
  $("#btn-finish-caps-label").textContent =
    incompleteEnabled > 0 ? `FINISH CAPS (${incompleteEnabled})` : "CAPS DONE";
  $("#btn-finish-caps").disabled = busy || incompleteEnabled === 0;
  renderValuation();
  renderHistory();

  // roster cards
  renderRoster(accounts, busy);
}

function syncSelect(sel, names, allLabel) {
  const current = sel.value;
  const wanted = ["", ...names];
  const existing = Array.from(sel.options).map((o) => o.value);
  if (wanted.join("|") !== existing.join("|")) {
    sel.innerHTML =
      `<option value="">${allLabel}</option>` +
      names.map((n) => `<option value="${esc(n)}">${esc(n)}</option>`).join("");
    sel.value = names.includes(current) ? current : "";
  }
}

function cardHtml(a, busy) {
  const st = a.status || null;
  const s = st && st.status;
  const name = esc(a.name);

  let ledClass = "bad";
  let authTag = `<span class="tag bad">NO AUTH</span>`;
  if (st && st.authenticated === false) {
    ledClass = "bad";
    authTag = `<span class="tag bad">SIGNED OUT</span>`;
  } else if (s) {
    ledClass = "ok";
    authTag = `<span class="tag ok">ONLINE</span>`;
  } else if (a.has_profile) {
    ledClass = "warn";
    authTag = `<span class="tag warn">STANDBY</span>`;
  }

  const tier = s ? s.tier : null;
  const tierTag = tier ? `<span class="tag tier-${tier.toLowerCase()}">${esc(tier)}</span>` : "";
  const capMet = !!(s && s.total_search_max > 0 && s.remaining_search_points <= 0);
  const capTag =
    s && s.total_search_max > 0
      ? capMet
        ? `<span class="tag cap-done" title="Daily search cap reached (${s.total_search_earned}/${s.total_search_max})">CAP DONE</span>`
        : `<span class="tag warn" title="Daily search cap not met yet (${s.remaining_search_points} pts left)">${s.remaining_search_points} LEFT</span>`
      : "";
  const refTag = a.referred_by ? `<span class="tag ref" title="Referred by ${esc(a.referred_by)}">REF → ${esc(a.referred_by)}</span>` : "";
  const mobileTag = a.on_mobile ? `<span class="tag mobile" title="Added to Bing Mobile App on phone">PHONE ✓</span>` : "";
  const disTag = a.enabled ? "" : `<span class="tag">MUTED</span>`;

  const refDone = Number(a.referral_searches_today) || 0;
  const refTarget = Number(a.referral_daily_searches) || 0;
  const refMet = refTarget > 0 && refDone >= refTarget;
  const refRunBtn = !refMet && refTarget > 0
    ? `<button class="btn primary ref-run-btn" data-act="ref-search" ${busy || !a.enabled ? "disabled" : ""} title="Run remaining referral searches in cooldown-safe batches">FINISH REF</button>`
    : "";
  const welcomeBtn = a.referred_by
    ? `<button class="btn amber ref-run-btn" data-act="welcome-quest" ${busy || !a.enabled ? "disabled" : ""} title="Finish +1,320 Welcome Quest web tasks (Set a Goal, Earn now, Learn more, Daily Set)">WELCOME</button>`
    : "";
  const refStrip = a.referred_by
    ? `<div class="ref-strip ${refMet ? "met" : ""}">
         <span>REFERRAL (${esc(a.referred_by)})</span>
         <div class="ref-strip-right">
           <span>${refDone}/${refTarget}</span>
           ${welcomeBtn}
           ${refRunBtn}
         </div>
       </div>`
    : "";

  const totalPts = s ? s.total_points : 0;
  const goal = a.goal_points || 1;
  const pct = Math.min(100, (totalPts / goal) * 100);
  const searchTxt = s ? `${s.total_search_earned}/${s.total_search_max}` : "--/--";
  const eta = st && st.goal_reached
    ? "GOAL REACHED"
    : st && st.estimated_days_left
      ? `ETA ~${st.estimated_days_left}D`
      : "ETA --";
  const isLoggingIn = state.login.running && state.login.account === a.name;
  const isRunningThis = state.job.running && (state.job.account === a.name || (!state.job.account && a.enabled));

  const primaryRowHtml = isLoggingIn
    ? `<div class="acct-actions-row auth-confirm-row">
        <button class="btn success sm" data-act="login-done" title="Confirm you finished signing in to save session">CONFIRM SIGNED IN</button>
        <button class="btn ghost sm" data-act="login-cancel" title="Cancel sign-in and close browser">CANCEL</button>
      </div>`
    : `<div class="acct-actions-row primary-row">
        <button class="btn primary sm" data-act="run" ${busy || !a.enabled ? "disabled" : ""}>RUN</button>
        <button class="btn ghost sm" data-act="sync" ${busy ? "disabled" : ""} title="Refresh live points, tier, and daily caps for this account only">SYNC</button>
        <button class="btn ${a.has_profile ? "ghost" : "primary"} sm" data-act="login" ${busy ? "disabled" : ""}>${a.has_profile ? "RE-AUTH" : "AUTH"}</button>
      </div>`;

  return `
  <article class="acct-card ${a.enabled ? "" : "disabled"} ${isRunningThis ? "active-run" : ""} ${isLoggingIn ? "active-auth" : ""}" data-name="${name}">
    <div class="acct-top">
      <div class="acct-id">
        <span class="led ${ledClass}"></span>
        <span class="acct-name" title="${name}">${name}</span>
      </div>
      <div class="tag-row">${authTag}${tierTag}${capTag}${mobileTag}${refTag}${disTag}</div>
    </div>

    ${refStrip}

    <div class="telem-row">
      <div class="telem-cell"><span>BALANCE</span><b>${s ? fmt(totalPts) : "--"}</b></div>
      <div class="telem-cell"><span>TODAY</span><b>${s ? "+" + fmt(s.points_earned_today) : "--"}</b></div>
      <div class="telem-cell"><span>SEARCHES</span><b>${searchTxt}</b></div>
    </div>

    <div class="goal-block">
      <div class="goal-meta">
        <span class="goal-title" title="${esc(a.goal_name)}">${esc(a.goal_name)}</span>
        <span>${pct.toFixed(1)}% · ${fmt(goal)}</span>
      </div>
      <div class="bar-track"><div class="bar-fill ${pct >= 100 ? "done" : ""}" style="width:${pct}%"></div></div>
      <div class="acct-foot">
        <span>${st && st.updated_at ? "SYNC " + esc(st.updated_at.slice(11)) : "NO SYNC"}</span>
        <span>${esc(eta)}</span>
      </div>
    </div>

    <div class="acct-actions">
      ${primaryRowHtml}
      <div class="acct-actions-row util-row">
        <button class="btn ghost sm" data-act="rename" ${busy ? "disabled" : ""}>RENAME</button>
        <button class="btn ghost sm" data-act="ref" ${busy ? "disabled" : ""} title="Tag as referred by another account">REF</button>
        <button class="btn ${a.on_mobile ? "success" : "ghost"} sm" data-act="mobile" title="${a.on_mobile ? "Already added on mobile phone (click to unmark)" : "Mark as added on mobile phone"}">${a.on_mobile ? "PHONE ✓" : "PHONE"}</button>
        <button class="btn ghost sm" data-act="toggle" ${busy ? "disabled" : ""}>${a.enabled ? "MUTE" : "ON"}</button>
        <button class="btn ghost sm" data-act="goal">GOAL</button>
        <button class="btn ghost sm danger-ghost" data-act="remove" ${busy ? "disabled" : ""} title="Remove profile from config">DEL</button>
      </div>
    </div>
  </article>`;
}

// ---------------------------------------------------------------- history
function getFilteredHistoryRows() {
  const acct = $("#history-filter") ? $("#history-filter").value : "";
  const raw = acct
    ? (historyData.by_account && historyData.by_account[acct]) || []
    : historyData.days || [];
  const mode = $("#history-sort") ? $("#history-sort").value : "newest";
  const rows = raw.slice();
  if (mode === "oldest") {
    rows.sort((a, b) => String(a.date).localeCompare(String(b.date)));
  } else if (mode === "highest") {
    rows.sort((a, b) => (Number(b.earned) || 0) - (Number(a.earned) || 0) || String(b.date).localeCompare(String(a.date)));
  } else if (mode === "lowest") {
    rows.sort((a, b) => (Number(a.earned) || 0) - (Number(b.earned) || 0) || String(b.date).localeCompare(String(a.date)));
  } else {
    rows.sort((a, b) => String(b.date).localeCompare(String(a.date)));
  }
  return { acct, rows };
}

function renderHistory() {
  const body = $("#history-body");
  if (!body) return;
  const { acct, rows } = getFilteredHistoryRows();
  const { php, pts } = getActiveCoupon();
  const ratePerPt = php / pts;

  $("#history-days-count").textContent = `${rows.length} DAY${rows.length === 1 ? "" : "S"}`;
  $("#hist-col-last").textContent = acct ? "TIER" : "ACCOUNTS";
  $("#history-empty").classList.toggle("hidden", rows.length > 0);

  if (!rows.length) {
    body.innerHTML = "";
    $("#hist-days").textContent = "0";
    $("#hist-range").textContent = "--";
    $("#hist-total").textContent = "+0";
    $("#hist-total-php").textContent = fmtPhp(0);
    $("#hist-avg").textContent = "0";
    $("#hist-avg-php").textContent = `${fmtPhp(0)} / DAY`;
    $("#hist-best").textContent = "+0";
    $("#hist-best-date").textContent = "--";
    return;
  }

  let totalGathered = 0;
  let best = rows[0];
  let maxEarned = 1;
  let minDate = rows[0].date;
  let maxDate = rows[0].date;
  rows.forEach((r) => {
    const e = Number(r.earned) || 0;
    totalGathered += e;
    if (e > (Number(best.earned) || 0)) best = r;
    if (e > maxEarned) maxEarned = e;
    if (r.date < minDate) minDate = r.date;
    if (r.date > maxDate) maxDate = r.date;
  });
  const avg = totalGathered / rows.length;

  $("#hist-days").textContent = String(rows.length);
  $("#hist-range").textContent =
    rows.length > 1 ? `${minDate} → ${maxDate}` : minDate;
  $("#hist-total").textContent = `+${fmt(totalGathered)}`;
  $("#hist-total-php").textContent = fmtPhp(totalGathered * ratePerPt);
  $("#hist-avg").textContent = fmt(Math.round(avg));
  $("#hist-avg-php").textContent = `${fmtPhp(avg * ratePerPt)} / DAY`;
  $("#hist-best").textContent = `+${fmt(best.earned)}`;
  $("#hist-best-date").textContent = best.date;

  const html = [];
  rows.forEach((r) => {
    const e = Number(r.earned) || 0;
    const barPct = Math.max(2, Math.min(100, (e / maxEarned) * 100));
    const isAll = !acct && Array.isArray(r.accounts) && r.accounts.length > 0;
    const isOpen = isAll && expandedHistoryDates.has(r.date);
    const caret = isAll ? `<span class="hist-caret">${isOpen ? "▾" : "▸"}</span>` : "";
    const lastCol = acct
      ? `<span class="tag tier-${String(r.tier || "member").toLowerCase()}">${esc(r.tier || "Member")}</span>`
      : `<span class="hist-meta">${r.accounts_count || 0} ACCTS</span>`;

    html.push(`
      <tr class="history-row ${isAll ? "expandable" : ""}" data-date="${esc(r.date)}">
        <td class="hist-date">${caret}${esc(r.date)}</td>
        <td>
          <div class="hist-bar-cell">
            <span class="hist-earned">+${fmt(e)}</span>
            <div class="hist-mini-bar"><div style="width:${barPct.toFixed(1)}%"></div></div>
          </div>
        </td>
        <td class="hist-php">${fmtPhp(e * ratePerPt)}</td>
        <td class="hist-bal">${fmt(r.total)}</td>
        <td>${lastCol}</td>
      </tr>
    `);

    if (isOpen) {
      const chips = r.accounts
        .map(
          (a) =>
            `<div class="hist-detail-chip"><span class="d-name" title="${esc(a.name)}">${esc(a.name)}</span><span class="d-pts">+${fmt(a.earned)} (${fmt(a.total)})</span></div>`
        )
        .join("");
      html.push(`<tr class="hist-detail-row"><td colspan="5"><div class="hist-detail-grid">${chips}</div></td></tr>`);
    }
  });
  body.innerHTML = html.join("");
}

function exportHistoryCsv() {
  const { acct, rows } = getFilteredHistoryRows();
  if (!rows.length) {
    toast("NO HISTORY TO EXPORT", "error");
    return;
  }
  const { php, pts } = getActiveCoupon();
  const ratePerPt = php / pts;
  const lines = [acct ? "date,account,points_gathered,php_value,total_balance,tier" : "date,points_gathered,php_value,combined_balance,accounts_count"];
  rows.forEach((r) => {
    const val = ((Number(r.earned) || 0) * ratePerPt).toFixed(2);
    if (acct) {
      lines.push(`${r.date},"${acct.replace(/"/g, '""')}",${r.earned},${val},${r.total},${r.tier || "Member"}`);
    } else {
      lines.push(`${r.date},${r.earned},${val},${r.total},${r.accounts_count || 0}`);
    }
  });
  const blob = new Blob([lines.join("\n") + "\n"], { type: "text/csv;charset=utf-8" });
  const a = document.createElement("a");
  a.href = URL.createObjectURL(blob);
  a.download = `atech-mc-rewards-history-${acct || "all"}.csv`;
  a.click();
  URL.revokeObjectURL(a.href);
  toast("HISTORY CSV EXPORTED");
}

// ---------------------------------------------------------------- data
async function refresh() {
  if (refreshInFlight) return;
  refreshInFlight = true;
  try {
    const [st, hist] = await Promise.all([api("/api/state"), api("/api/history").catch(() => historyData)]);
    state = st;
    if (hist && Array.isArray(hist.days)) historyData = hist;
    render();
  } catch (e) {
    $("#status-pill").className = "cmd-status";
    $("#status-text").textContent = "SYS: OFFLINE";
  } finally {
    refreshInFlight = false;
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

function lineMatches(line, cls) {
  const acct = $("#log-filter").value;
  if (acct && !(line.includes(`[${acct}]`) || line.includes(`'${acct}'`) || line.includes(`${acct}/`) || line.startsWith("[GUI]"))) {
    return false;
  }
  if (levelFilter === "warn" && cls !== "warn" && cls !== "error") return false;
  if (levelFilter === "error" && cls !== "error") return false;
  return true;
}

function applyLogFilters() {
  let visible = 0;
  document.querySelectorAll(".log-line").forEach((el) => {
    const show = lineMatches(el.dataset.raw, el.dataset.cls);
    el.hidden = !show;
    if (show) visible++;
  });
  $("#log-count").textContent = `${visible} LINES`;
  if ($("#autoscroll").checked) $("#logs").scrollTop = $("#logs").scrollHeight;
}

function appendLog(line) {
  const logs = $("#logs");
  logCounter++;
  const cls = classifyLine(line);
  const row = document.createElement("div");
  row.className = "log-line" + (cls ? " " + cls : "");
  row.dataset.raw = line;
  row.dataset.cls = cls;

  const num = document.createElement("span");
  num.className = "log-num";
  num.textContent = String(logCounter).padStart(3, "0");

  const msg = document.createElement("span");
  msg.textContent = line;

  row.appendChild(num);
  row.appendChild(msg);
  row.hidden = !lineMatches(line, cls);
  logs.appendChild(row);

  while (logs.childElementCount > 2500) logs.firstElementChild.remove();
  const visibleCount = logs.querySelectorAll(".log-line:not([hidden])").length;
  $("#log-count").textContent = `${visibleCount} LINES`;
  if ($("#autoscroll").checked && !row.hidden) logs.scrollTop = logs.scrollHeight;
}

function connectLogs() {
  if (logEventSource) {
    try { logEventSource.close(); } catch (_) { /* ignore */ }
  }
  const es = new EventSource("/api/logs");
  logEventSource = es;
  es.onmessage = (ev) => {
    try { appendLog(JSON.parse(ev.data).line); } catch (_) { /* ignore */ }
  };
  es.onerror = () => { /* auto-reconnects via Last-Event-ID */ };
}

window.addEventListener("beforeunload", () => {
  if (logEventSource) {
    try { logEventSource.close(); } catch (_) { /* ignore */ }
    logEventSource = null;
  }
});
window.addEventListener("pagehide", () => {
  if (logEventSource) {
    try { logEventSource.close(); } catch (_) { /* ignore */ }
    logEventSource = null;
  }
});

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

function openRefModal(name) {
  const acc = state.accounts.find((a) => a.name === name);
  const others = state.accounts.map((a) => a.name).filter((n) => n !== name);
  const sel = $("#ref-by-select");
  sel.innerHTML =
    `<option value="">-- NONE (REMOVE REFERRAL TAG) --</option>` +
    others.map((n) => `<option value="${esc(n)}">${esc(n)}</option>`).join("");
  if (acc && acc.referred_by && !others.includes(acc.referred_by)) {
    sel.innerHTML += `<option value="${esc(acc.referred_by)}">${esc(acc.referred_by)}</option>`;
  }
  sel.value = acc && acc.referred_by ? acc.referred_by : "";
  $("#ref-account-name").value = name;
  $("#ref-title").textContent = `REFERRAL LINK // ${name.toUpperCase()}`;
  $("#ref-daily-target").value = acc ? acc.referral_daily_searches || 20 : 20;
  $("#ref-modal").classList.remove("hidden");
}
const closeRefModal = () => $("#ref-modal").classList.add("hidden");

function setView(viewName) {
  const isHist = viewName === "history";
  $("#view-ops").classList.toggle("hidden", isHist);
  $("#view-history").classList.toggle("hidden", !isHist);
  $("#nav-ops").classList.toggle("active", !isHist);
  $("#nav-history").classList.toggle("active", isHist);
  if (location.hash !== `#${isHist ? "history" : "ops"}`) {
    history.replaceState(null, "", `#${isHist ? "history" : "ops"}`);
  }
  if (isHist) renderHistory();
}

// ---------------------------------------------------------------- events
function bind() {
  $("#nav-ops").addEventListener("click", () => setView("ops"));
  $("#nav-history").addEventListener("click", () => setView("history"));
  $("#btn-back-ops").addEventListener("click", () => setView("ops"));
  $("#btn-run").addEventListener("click", () =>
    act(() => api("/api/run", { mode: "run", account: $("#target-select").value || null, headed: $("#headed-check").checked }), "RUN DISPATCHED"));
  $("#btn-daemon").addEventListener("click", () =>
    act(() => api("/api/run", { mode: "daemon", account: $("#target-select").value || null, headed: $("#headed-check").checked }), "DAEMON STARTED"));
  $("#btn-finish-caps").addEventListener("click", () =>
    act(() => api("/api/run", { mode: "finish-caps", account: null, headed: $("#headed-check").checked }), "FINISHING INCOMPLETE CAPS..."));
  $("#btn-ref-search").addEventListener("click", () =>
    act(() => api("/api/run", { mode: "referral-search", account: $("#target-select").value || null, headed: $("#headed-check").checked }), "REFERRAL SEARCH STARTED"));
  $("#btn-welcome-quest").addEventListener("click", () =>
    act(() => api("/api/run", { mode: "welcome-quest", account: $("#target-select").value || null, headed: $("#headed-check").checked }), "WELCOME QUEST STARTED"));
  $("#btn-mobile-app").addEventListener("click", () =>
    act(() => api("/api/run", { mode: "mobile-app", account: $("#target-select").value || null }), "MOBILE APP ADB STARTED"));
  $("#btn-sync").addEventListener("click", () =>
    act(() => api("/api/run", { mode: "sync", account: $("#target-select").value || null, headed: $("#headed-check").checked }), "SYNCING ACCOUNT POINTS..."));
  $("#btn-stop").addEventListener("click", () => act(() => api("/api/stop", {}), "ABORT SIGNAL SENT"));

  $("#add-form").addEventListener("submit", (e) => {
    e.preventDefault();
    const input = $("#add-name");
    const name = input.value.trim();
    if (!name) {
      input.focus();
      toast("ENTER A PROFILE NAME FIRST (E.G. acc2)", "error");
      return;
    }
    act(async () => { await api("/api/accounts/add", { name }); input.value = ""; }, `PROFILE '${name}' ADDED`);
  });

  $("#accounts").addEventListener("click", (e) => {
    const btn = e.target.closest("button[data-act]");
    if (!btn) return;
    const name = btn.closest(".acct-card").dataset.name;
    const actName = btn.dataset.act;
    if (actName === "login") act(() => api("/api/login/start", { name }), `AUTH BROWSER OPENED FOR ${name}`);
    else if (actName === "login-done") act(() => api("/api/login/done", {}), "SAVING AUTH SESSION...");
    else if (actName === "login-cancel") act(() => api("/api/login/cancel", {}), "AUTH CANCELLED");
    else if (actName === "run") act(() => api("/api/run", { mode: "run", account: name, headed: $("#headed-check").checked }), `RUN DISPATCHED: ${name}`);
    else if (actName === "sync") act(() => api("/api/run", { mode: "sync", account: name, headed: $("#headed-check").checked }), `SYNCING POINTS: ${name}`);
    else if (actName === "ref-search") act(() => api("/api/run", { mode: "referral-search", account: name, headed: $("#headed-check").checked }), `REFERRAL SEARCH STARTED: ${name}`);
    else if (actName === "welcome-quest") act(() => api("/api/run", { mode: "welcome-quest", account: name, headed: $("#headed-check").checked }), `WELCOME QUEST STARTED: ${name}`);
    else if (actName === "rename") {
      const next = prompt(`Rename profile "${name}" to:`, name);
      if (next === null) return;
      const trimmed = next.trim();
      if (!trimmed || trimmed === name) return;
      act(() => api("/api/accounts/rename", { old_name: name, new_name: trimmed }), `RENAMED '${name}' -> '${trimmed}'`);
    } else if (actName === "ref") {
      openRefModal(name);
    } else if (actName === "mobile") {
      const acc = state.accounts.find((a) => a.name === name);
      const next = !(acc && acc.on_mobile);
      act(() => api("/api/accounts/mobile", { name }), next ? `MARKED '${name}' ON PHONE` : `UNMARKED '${name}' ON PHONE`);
    } else if (actName === "toggle") act(() => api("/api/accounts/toggle", { name }));
    else if (actName === "remove") {
      if (confirm(`Remove "${name}" from config.json?\n(Browser profile folder on disk will be kept.)`))
        act(() => api("/api/accounts/remove", { name }), `PROFILE '${name}' REMOVED`);
    } else if (actName === "goal") {
      const acc = state.accounts.find((a) => a.name === name);
      const pts = prompt(`Goal points for ${name}:`, acc ? acc.goal_points : 11965);
      if (pts === null) return;
      const gname = prompt("Goal name:", acc ? acc.goal_name : "");
      act(() => api("/api/accounts/goal", { name, goal_points: pts, goal_name: gname || undefined }), "GOAL UPDATED");
    }
  });

  $("#btn-login-done").addEventListener("click", () => act(() => api("/api/login/done", {}), "SAVING AUTH SESSION..."));
  $("#btn-login-cancel").addEventListener("click", () => act(() => api("/api/login/cancel", {}), "AUTH CANCELLED"));

  $("#btn-settings").addEventListener("click", openSettings);
  $("#btn-close-settings").addEventListener("click", closeSettings);
  $("#btn-cancel-settings").addEventListener("click", closeSettings);
  $("#settings-modal").addEventListener("click", (e) => { if (e.target.id === "settings-modal") closeSettings(); });
  $("#btn-close-ref").addEventListener("click", closeRefModal);
  $("#btn-cancel-ref").addEventListener("click", closeRefModal);
  $("#ref-modal").addEventListener("click", (e) => { if (e.target.id === "ref-modal") closeRefModal(); });
  document.addEventListener("keydown", (e) => { if (e.key === "Escape") { closeSettings(); closeRefModal(); } });

  $("#ref-form").addEventListener("submit", (e) => {
    e.preventDefault();
    const name = $("#ref-account-name").value;
    const referred_by = $("#ref-by-select").value;
    const referral_daily_searches = $("#ref-daily-target").value;
    act(
      async () => {
        await api("/api/accounts/referral", { name, referred_by, referral_daily_searches });
        closeRefModal();
      },
      referred_by ? `TAGGED '${name}' -> REF BY '${referred_by}'` : `CLEARED REFERRAL TAG ON '${name}'`
    );
  });

  $("#settings-form").addEventListener("submit", (e) => {
    e.preventDefault();
    const payload = {};
    Array.from(e.target.elements).forEach((el) => {
      if (!el.name) return;
      payload[el.name] = el.type === "checkbox" ? el.checked : el.value;
    });
    act(async () => { await api("/api/settings", payload); closeSettings(); }, "CONFIG WRITTEN");
  });

  $("#log-filter").addEventListener("change", applyLogFilters);
  $("#lvl-pills").addEventListener("click", (e) => {
    const pill = e.target.closest(".pill");
    if (!pill) return;
    levelFilter = pill.dataset.lvl || "";
    $("#lvl-pills").querySelectorAll(".pill").forEach((p) => p.classList.toggle("active", p === pill));
    applyLogFilters();
  });

  $("#btn-clear").addEventListener("click", () =>
    act(async () => {
      await api("/api/logs/clear", {});
      $("#logs").innerHTML = "";
      logCounter = 0;
      $("#log-count").textContent = "0 LINES";
    }));

  const onValChange = () => { saveValuationPrefs(); renderValuation(); renderHistory(); };
  $("#coupon-preset").addEventListener("change", onValChange);
  $("#gold-voucher").addEventListener("change", onValChange);
  $("#custom-php").addEventListener("input", onValChange);
  $("#custom-pts").addEventListener("input", onValChange);
  $("#sim-pts").addEventListener("input", renderValuation);

  $("#roster-sort").addEventListener("change", () => {
    try { localStorage.setItem("atech_roster_sort", $("#roster-sort").value); } catch (_) { /* ignore */ }
    if (state) renderRoster(state.accounts || [], !!(state.job.running || state.login.running));
  });
  $("#history-sort").addEventListener("change", () => {
    try { localStorage.setItem("atech_history_sort", $("#history-sort").value); } catch (_) { /* ignore */ }
    renderHistory();
  });

  $("#history-filter").addEventListener("change", () => {
    expandedHistoryDates.clear();
    renderHistory();
  });
  $("#btn-export-csv").addEventListener("click", exportHistoryCsv);
  $("#history-body").addEventListener("click", (e) => {
    const row = e.target.closest("tr.history-row.expandable");
    if (!row) return;
    const d = row.dataset.date;
    if (expandedHistoryDates.has(d)) expandedHistoryDates.delete(d);
    else expandedHistoryDates.add(d);
    renderHistory();
  });
}

loadValuationPrefs();
loadSortPrefs();
bind();
setView(location.hash === "#history" ? "history" : "ops");
updateClock();
refresh().finally(() => connectLogs());
setInterval(refresh, 3000);
setInterval(updateClock, 1000);
