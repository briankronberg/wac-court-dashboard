"use strict";

/* WAC Lake Country court dashboard - front end.
   Talks only to the local server (/api/*). The server returns ALL of today's
   blocks (member + league) for the full club day; this client owns the
   visible view window (default: now-30m .. now+150m, adjustable 1-6 h on
   screen) and renders a vertical
   time grid - one column per court (left to right, config order), time
   flowing top to bottom in 30-minute rows. Earlier/Now/Later buttons shift
   the window client-side; scrolling never refetches. A day-navigation
   control (prev/next) moves the grid one day at a time; Now returns to
   today's date and time. */

const $ = (sel) => document.querySelector(sel);

let lastBoard = null;
let boardTimer = null;
let statusTimer = null;

/* Client-owned view window: start minute + whether we still track "now".
   follow=true keeps the window anchored to the current time (kiosk default);
   clicking Earlier/Later turns it off until Now is pressed again. */
let view = { start: null };
let follow = true;

/* ---- day navigation ----
   The grid shows one day; the prev/next control moves one day at a time
   (server range: +/-1 year). viewDate=null means "follow today". Past days
   are immutable server-side; future days refetch at most every 15 minutes.
   While a day is being fetched the server reports loading=true and the
   page polls every 3 s until the board arrives. */
const DAY_RANGE = 365;
let viewDate = null;   // "YYYY-MM-DD" or null (= today)

function localIso(d) {
  return d.getFullYear() + "-" + String(d.getMonth() + 1).padStart(2, "0") +
         "-" + String(d.getDate()).padStart(2, "0");
}
function todayIso() { return localIso(new Date()); }
function parseIso(iso) {
  const p = iso.split("-").map(Number);
  return new Date(p[0], p[1] - 1, p[2], 12, 0, 0);  // noon: DST-safe
}
function dayOffset(d) {
  return Math.round((d - parseIso(todayIso())) / 86400000);
}
function fmtDayLabel(iso) {
  const d = parseIso(iso);
  const base = d.toLocaleDateString([], { weekday: "short", month: "short", day: "numeric" });
  return d.getFullYear() !== new Date().getFullYear() ? base + ", " + d.getFullYear() : base;
}
function shiftDay(delta) {
  const cur = parseIso(viewDate || todayIso());
  const target = new Date(cur.getFullYear(), cur.getMonth(), cur.getDate() + delta, 12);
  if (Math.abs(dayOffset(target)) > DAY_RANGE) return;
  viewDate = localIso(target);
  fetchBoard();
}

async function api(path, opts) {
  const r = await fetch(path, opts);
  if (!r.ok) {
    let msg = "HTTP " + r.status;
    try { const j = await r.json(); msg = j.error || j.message || msg; } catch (e) { /* not json */ }
    throw new Error(msg);
  }
  return r.json();
}

function fmtMin(m) {
  m = ((Math.round(m) % 1440) + 1440) % 1440;
  const h = Math.floor(m / 60);
  const mm = String(m % 60).padStart(2, "0");
  const h12 = ((h + 11) % 12) + 1;
  return h12 + ":" + mm + (h >= 12 ? " PM" : " AM");
}

function nowMinutes() {
  const d = new Date();
  return d.getHours() * 60 + d.getMinutes() + d.getSeconds() / 60;
}

function escapeHtml(s) {
  return String(s).replace(/[&<>"']/g, (c) => (
    { "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
}

/* ---- grid font-size control ----
   Scales the TABLE text only (court heads, time gutter, blocks, chips,
   "Open"/"Blocked" labels) via the --grid-fs custom property; the topbar
   header is deliberately untouched. Grid geometry is font-independent -
   the body is exactly the scroller and rows are percentage bands - so the
   board always fits the screen and scrollbars never appear. Persisted in
   localStorage (a display preference, not a credential). */
const FS_MIN = 0.8, FS_MAX = 3.0, FS_STEP = 0.1;
function fsCurrent() {
  let v = 1;
  try { v = parseFloat(localStorage.getItem("wacDashGridFs")) || 1; } catch (e) { /* private mode */ }
  return Math.min(FS_MAX, Math.max(FS_MIN, Math.round(v * 10) / 10));
}
function fsApply(v) {
  v = Math.min(FS_MAX, Math.max(FS_MIN, Math.round(v * 10) / 10));
  document.documentElement.style.setProperty("--grid-fs", String(v));
  try { localStorage.setItem("wacDashGridFs", String(v)); } catch (e) { /* ignore */ }
  const lab = $("#font-label");
  if (lab) lab.textContent = "Font Size " + Math.round(v * 100) + "%";
  const dn = $("#btn-font-down"), up = $("#btn-font-up");
  if (dn) dn.disabled = v <= FS_MIN;
  if (up) up.disabled = v >= FS_MAX;
}

/* ---- view-length control ----
   How much of the day the table shows: 1-6 hours in 30-minute steps (on top
   of the 30-minute lookback). Persisted in localStorage like the font size;
   until the user picks one, the server's view_defaults.total_minutes applies. */
const VL_MIN = 60, VL_MAX = 360, VL_STEP = 30;
function viewTotal(board) {
  let v = null;
  try { v = parseInt(localStorage.getItem("wacDashViewMin"), 10); } catch (e) { /* private mode */ }
  if (!isNaN(v)) return Math.min(VL_MAX, Math.max(VL_MIN, Math.round(v / VL_STEP) * VL_STEP));
  return vd(board).total;
}
function viewLenLabel(min) {
  const h = min / 60;
  return "View " + (h % 1 === 0 ? h : h.toFixed(1)) + " h";
}
function viewLenUi(board) {
  const v = viewTotal(board);
  const lab = $("#viewlen-label");
  if (lab) lab.textContent = viewLenLabel(v);
  const dn = $("#btn-view-down"), up = $("#btn-view-up");
  if (dn) dn.disabled = v <= VL_MIN;
  if (up) up.disabled = v >= VL_MAX;
}
function viewLenApply(min) {
  const v = Math.min(VL_MAX, Math.max(VL_MIN, Math.round(min / VL_STEP) * VL_STEP));
  try { localStorage.setItem("wacDashViewMin", String(v)); } catch (e) { /* ignore */ }
  if (lastBoard) { viewLenUi(lastBoard); renderBoard(lastBoard); }
}

/* ---- views ---- */

function show(viewName) {
  $("#view-login").classList.toggle("hidden", viewName !== "login");
  $("#view-signin").classList.toggle("hidden", viewName !== "signin");
  $("#view-board").classList.toggle("hidden", viewName !== "board");
  $("#topbar-actions").classList.toggle("hidden", viewName === "login");
}

function showLoginError(msg) {
  const el = $("#login-error");
  el.textContent = msg || "";
  el.classList.toggle("hidden", !msg);
}

/* ---- view-window math ---- */

function vd(board) {
  const d = board.view_defaults || {};
  return {
    lookback: d.lookback_minutes != null ? d.lookback_minutes : 30,
    total: d.total_minutes != null ? d.total_minutes : 150,
    row: d.row_minutes != null ? d.row_minutes : 30,
  };
}

function viewHeight(board) {
  return vd(board).lookback + viewTotal(board);
}

function clampStart(start, board) {
  const lo = board.day_start_min, hi = board.day_end_min - viewHeight(board);
  return Math.max(lo, Math.min(start, Math.max(lo, hi)));
}

function defaultStart(board) {
  const d = vd(board);
  const t = Math.floor((nowMinutes() - d.lookback) / d.row) * d.row;
  return clampStart(t, board);
}

/* ---- board rendering ---- */

function renderBoard(data) {
  viewLenUi(data);
  const d = vd(data);
  const vh = viewHeight(data);
  const rowMin = d.row;
  if (follow || view.start == null) view.start = defaultStart(data);
  view.start = clampStart(view.start, data);
  const vStart = view.start, vEnd = vStart + vh;
  const pct = (m) => ((m - vStart) / vh) * 100;

  // Day label + navigation state (the label shows the day ON SCREEN).
  const dayLab = $("#day-label");
  if (dayLab && data.date) {
    dayLab.textContent = fmtDayLabel(data.date);
    dayLab.classList.toggle("off", !data.is_today);
  }
  const off = dayOffset(parseIso(data.date || todayIso()));
  const dPrev = $("#btn-day-prev"), dNext = $("#btn-day-next");
  if (dPrev) dPrev.disabled = off <= -DAY_RANGE;
  if (dNext) dNext.disabled = off >= DAY_RANGE;

  const rangeTxt = fmtMin(vStart) + " \u2013 " + fmtMin(vEnd);
  $("#range-label").textContent = data.is_today
    ? rangeTxt
    : fmtDayLabel(data.date) + " \u00B7 " + rangeTxt;
  $("#btn-earlier").disabled = vStart <= data.day_start_min;
  $("#btn-later").disabled = vStart >= data.day_end_min - vh;

  // Time gutter: one label at the top of each row.
  const gutter = $("#time-gutter");
  gutter.innerHTML = "";
  for (let m = vStart; m < vEnd; m += rowMin) {
    const lab = document.createElement("div");
    lab.className = "time-label" + (m === vStart ? " first" : "");
    lab.style.top = pct(m) + "%";
    lab.textContent = fmtMin(m);
    gutter.appendChild(lab);
  }

  // Court column headers (sticky, outside the scroller).
  const heads = $("#court-heads");
  heads.innerHTML = "";
  for (const court of data.courts) {
    const th = document.createElement("div");
    th.className = "court-head";
    th.textContent = court.label;
    heads.appendChild(th);
  }

  // Court columns with absolutely-positioned blocks, clipped to the window.
  const cols = $("#court-cols");
  cols.innerHTML = "";
  const rowPct = (rowMin / vh) * 100;
  for (const court of data.courts) {
    const col = document.createElement("div");
    col.className = "court-col";
    col.style.backgroundImage =
      "repeating-linear-gradient(to bottom, var(--line) 0, var(--line) 1px, " +
      "transparent 1px, transparent " + rowPct + "%)";
    if (court.note) {
      const note = document.createElement("div");
      note.className = "cell-note";
      note.textContent = court.note;
      col.appendChild(note);
    }
    for (const b of court.blocks) {
      if (b.end <= vStart || b.start >= vEnd) continue;
      col.appendChild(renderBlock(b, vStart, vEnd, pct));
    }
    // "Open" labels: whole 30-min slots inside the court's operating window
    // with no block of any kind (member, league or blocked).
    if (court.op_start != null && court.op_end != null) {
      const opLo = Math.max(court.op_start, vStart);
      const opHi = Math.min(court.op_end + 1, vEnd);
      for (let t = Math.ceil(opLo / rowMin) * rowMin; t + rowMin <= opHi; t += rowMin) {
        if (court.blocks.some((b) => b.start < t + rowMin && b.end > t)) continue;
        const lab = document.createElement("div");
        lab.className = "open-slot";
        lab.style.top = pct(t) + "%";
        lab.style.height = (pct(t + rowMin) - pct(t)) + "%";
        const sp = document.createElement("span");
        sp.textContent = "Open";
        lab.appendChild(sp);
        col.appendChild(lab);
      }
    }
    cols.appendChild(col);
  }

  // Now line + elapsed shading (only when "now" is inside the visible window).
  const nowMin = nowMinutes();
  const overlay = $("#now-overlay");
  if (nowMin >= vStart && nowMin <= vEnd) {
    overlay.classList.remove("hidden");
    const p = pct(nowMin);
    $("#now-shade").style.height = p + "%";
    $("#now-line").style.top = p + "%";
    const chip = $("#now-chip");
    chip.classList.remove("hidden");
    chip.style.top = p + "%";
  } else {
    overlay.classList.add("hidden");
    $("#now-chip").classList.add("hidden");
  }

  renderErrors(data.errors || {}, data);
}

function renderBlock(b, vStart, vEnd, pct) {
  const el = document.createElement("div");
  el.className = "block " + (b.kind === "league" ? "block-league"
    : b.kind === "blocked" ? "block-blocked" : "block-member");
  if (b.end <= nowMinutes()) el.classList.add("block-past");
  const s = Math.max(b.start, vStart), e = Math.min(b.end, vEnd);
  el.style.top = pct(s) + "%";
  el.style.height = Math.max(1.5, pct(e) - pct(s)) + "%";

  const names = document.createElement("div");
  names.className = "block-names";
  names.textContent = b.names || "";
  el.appendChild(names);

  // Short (30-min) blocks show just the start time; longer ones the range.
  const time = document.createElement("div");
  time.className = "block-time";
  time.textContent = (b.end - b.start) >= 60
    ? fmtMin(b.start) + " \u2013 " + fmtMin(b.end)
    : fmtMin(b.start);
  el.appendChild(time);

  const chips = document.createElement("div");
  chips.className = "block-chips";
  if (b.league) {
    const chip = document.createElement("span");
    chip.className = "chip chip-league";
    chip.textContent = b.league;
    chips.appendChild(chip);
  }
  if (b.machine) {
    const chip = document.createElement("span");
    chip.className = "chip chip-machine";
    chip.textContent = "\u25CF Ball Machine";
    chips.appendChild(chip);
  }
  if (chips.childNodes.length) el.appendChild(chips);

  el.title = fmtMin(b.start) + " \u2013 " + fmtMin(b.end) + " \u00B7 " + (b.names || "") +
    (b.league ? " \u00B7 " + b.league : "") + (b.machine ? " \u00B7 Ball machine" : "");
  return el;
}

/* Banner policy: critical problems only. TODAY: a source blip is NOT
   critical - the server retries every minute and recovers on its own, so
   transient errors stay out of the banner; today's board counts as broken
   only when its data has gone stale (no good refresh for STALE_MIN
   minutes). OTHER DAYS: the board was fetched on demand, so a failed fetch
   for that day IS the critical case and is shown immediately. */
const STALE_MIN = 15;
function renderErrors(errors, data) {
  const el = $("#banner");
  const msgs = [];
  if (data && data.is_today) {
    // Today: the stale rule - only a board with no good refresh for more
    // than STALE_MIN minutes is a critical problem; blips stay silent.
    let ageMin = null;
    if (data.last_refresh) {
      const p = String(data.last_refresh).split(":").map(Number);
      if (!p.some(isNaN)) {
        ageMin = (Date.now() - new Date().setHours(p[0] || 0, p[1] || 0, p[2] || 0)) / 60000;
      }
    }
    if (ageMin != null && ageMin > STALE_MIN) {
      msgs.push("Board data is stale (last good update " + data.last_refresh +
        "); the server is retrying every minute.");
      if (errors.lcrac) msgs.push("Club scheduler: " + errors.lcrac);
      if (errors.shc) msgs.push("WAC+ leagues: " + errors.shc);
      if (errors.board) msgs.push("Dashboard: " + errors.board);
    }
  } else {
    // Another day: only a failed fetch for THAT day is worth showing.
    if (errors.lcrac) msgs.push("Club scheduler: " + errors.lcrac);
    if (errors.shc) msgs.push("WAC+ leagues: " + errors.shc);
    if (errors.board) msgs.push("Dashboard: " + errors.board);
  }
  if (msgs.length) {
    el.classList.remove("hidden");
    el.innerHTML = msgs.map(escapeHtml).join("<br>");
  } else {
    el.classList.add("hidden");
  }
}

async function fetchBoard() {
  const q = viewDate ? "?date=" + viewDate : "";
  try {
    const r = await api("/api/board" + q);
    if (r.ready && r.board) {
      lastBoard = r.board;
      show("board");
      $("#day-loading").classList.add("hidden");
      renderBoard(r.board);
      $("#conn-error").classList.add("hidden");
      startBoardPolling();
    } else if (r.ready && r.loading) {
      // That day is being fetched in the background - poll faster.
      $("#day-loading").classList.remove("hidden");
      $("#day-loading-text").textContent = "Loading " +
        fmtDayLabel(r.date || viewDate || todayIso()) + "...";
      startBoardPolling(3000);
    }
  } catch (e) {
    $("#conn-error").classList.remove("hidden");
  }
}

/* ---- status polling / session ---- */

async function pollStatus() {
  try {
    const st = await api("/api/status");
    $("#conn-error").classList.add("hidden");
    if (st.phase === "ready") {
      stopStatusPolling();
      await fetchBoard();
      startBoardPolling();
    } else if (st.phase === "signing_in") {
      show("signin");
      $("#signin-msg").textContent = st.message || "Signing in...";
      startStatusPolling();
    } else if (st.phase === "error") {
      showLoginError(st.message || "Sign-in failed.");
      show("login");
      // A network-failed sign-in retries server-side every minute with the
      // cached credentials; keep watching so recovery lands on its own.
      startStatusPolling();
    } else {
      stopStatusPolling();
      stopBoardPolling();
      show("login");
    }
    return st;
  } catch (e) {
    $("#conn-error").classList.remove("hidden");
    startStatusPolling(); // server not up yet - keep trying; banner explains
    return null;
  }
}

function startStatusPolling() {
  stopStatusPolling();
  statusTimer = setInterval(pollStatus, 2000);
}
function stopStatusPolling() {
  if (statusTimer) { clearInterval(statusTimer); statusTimer = null; }
}
function startBoardPolling(ms) {
  stopBoardPolling();
  // Normal: 60 s. While a navigated-to day is still loading server-side, 3 s.
  boardTimer = setInterval(fetchBoard, ms || 60000);
}
function stopBoardPolling() {
  if (boardTimer) { clearInterval(boardTimer); boardTimer = null; }
}

/* ---- init ---- */

function init() {
  const tickClock = () => {
    const d = new Date();
    // Time big; the date (which day the header is on) slightly smaller so
    // the topbar stays one line even with the day-navigation controls.
    $("#clock").innerHTML =
      escapeHtml(d.toLocaleTimeString([], { hour: "numeric", minute: "2-digit" })) +
      ' <span class="clock-date">\u00B7 ' +
      escapeHtml(d.toLocaleDateString([], { weekday: "short", month: "short", day: "numeric" })) +
      "</span>";
  };
  tickClock();
  setInterval(tickClock, 1000);
  // Keep the now-line / elapsed shading fresh between data refreshes. If the
  // user has scrolled away from "now" (follow=false) their view is preserved.
  setInterval(() => {
    if (lastBoard && !$("#view-board").classList.contains("hidden")) renderBoard(lastBoard);
  }, 15000);

  $("#login-form").addEventListener("submit", async (ev) => {
    ev.preventDefault();
    showLoginError("");
    const f = ev.target;
    const body = {
      lcrac_user: f.lcrac_user.value.trim(),
      lcrac_pass: f.lcrac_pass.value,
    };
    if (!body.lcrac_user || !body.lcrac_pass) {
      showLoginError("Club scheduler username and password are required.");
      return;
    }
    try {
      await api("/api/login", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(body),
      });
      f.lcrac_pass.value = "";
      show("signin");
      $("#signin-msg").textContent =
        "Signing in to the club scheduler - this can take 10-30 seconds...";
      startStatusPolling();
    } catch (e) {
      showLoginError(e.message);
    }
  });

  $("#btn-earlier").addEventListener("click", () => {
    if (!lastBoard) return;
    follow = false;
    view.start = clampStart(view.start - 60, lastBoard);
    renderBoard(lastBoard);
  });
  $("#btn-later").addEventListener("click", () => {
    if (!lastBoard) return;
    follow = false;
    view.start = clampStart(view.start + 60, lastBoard);
    renderBoard(lastBoard);
  });
  $("#btn-now").addEventListener("click", () => {
    viewDate = null;  // back to today - date AND time
    follow = true;
    if (lastBoard && lastBoard.is_today) {
      view.start = defaultStart(lastBoard);
      renderBoard(lastBoard);
    }
    fetchBoard();  // today's board is cached server-side - arrives at once
  });

  fsApply(fsCurrent());
  $("#btn-font-down").addEventListener("click", () => fsApply(fsCurrent() - FS_STEP));
  $("#btn-font-up").addEventListener("click", () => fsApply(fsCurrent() + FS_STEP));

  $("#btn-view-down").addEventListener("click", () => viewLenApply(viewTotal(lastBoard || {}) - VL_STEP));
  $("#btn-view-up").addEventListener("click", () => viewLenApply(viewTotal(lastBoard || {}) + VL_STEP));

  $("#btn-day-prev").addEventListener("click", () => shiftDay(-1));
  $("#btn-day-next").addEventListener("click", () => shiftDay(+1));
  $("#day-label").textContent = fmtDayLabel(todayIso());

  $("#btn-refresh").addEventListener("click", async () => {
    const btn = $("#btn-refresh");
    btn.disabled = true;
    btn.innerHTML = "&#10227; Refreshing...";
    try {
      await api("/api/refresh", { method: "POST" });
      const before = lastBoard && lastBoard.last_refresh;
      for (let i = 0; i < 40; i++) {
        await new Promise((r) => setTimeout(r, 1000));
        const st = await api("/api/status").catch(() => null);
        if (st && st.last_refresh && st.last_refresh !== before) break;
      }
      await fetchBoard();
    } catch (e) { /* surfaced via banner */ }
    btn.disabled = false;
    btn.innerHTML = "&#10227; Refresh";
  });

  $("#btn-logout").addEventListener("click", async () => {
    try { await api("/api/logout", { method: "POST" }); } catch (e) { /* ignore */ }
    stopBoardPolling();
    stopStatusPolling();
    lastBoard = null;
    view = { start: null };
    follow = true;
    viewDate = null;
    $("#day-loading").classList.add("hidden");
    show("login");
  });

  pollStatus(); // self-sustaining: handles ready / signing_in / error / offline
}

init();