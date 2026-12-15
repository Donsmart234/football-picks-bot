/* Fra Mini App: Home dashboard, Cook (normal / fancy / mega / market) and Rollover (savings ladder).
   No emoji anywhere: plain words, colour and SVG line icons. Same API contracts as before. */
(function () {
  "use strict";
  const tg = window.Telegram && window.Telegram.WebApp;
  const $ = (s, r = document) => r.querySelector(s);
  const esc = (s) => String(s == null ? "" : s).replace(/[&<>"]/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;" }[c]));
  const view = $("#view");
  const MARKETS = ["no penalty", "cards", "corners", "3 in a row", "lead by 3", "red card", "clean sheet", "both halves",
    "GG", "over 1.5", "over 2.5", "home win", "double chance", "draw no bet"];
  const DEF = { normal: "5", fancy: "20-50", mega: "500-1000", market: "" };
  const MODE_HINT = { normal: "A few strong legs, around 5 odds.", fancy: "Mixes fancy markets, 20 to 50 odds.",
    mega: "Long slip, 500 to 1000 odds.", market: "Every match that passes one market, no odds target." };
  const DISCLAIMER = "Estimates, not guarantees. 18+. Bet only what you can afford to lose.";
  const st = { tab: "home", mode: "fancy", odds: "20-50", window: "48h", date: "", league: "", markets: new Set(),
    busy: false, res: null, exclude: [], used: [], p: 0, stage: "", sub: null, hist: "plans" };
  let ro = null, roAt = 0;

  // ---------------------------------------------------------------- icons (24px line icons)
  const P = {
    home: '<path d="M4 10.5 12 4l8 6.5V19a1 1 0 0 1-1 1h-4.5v-5.5h-5V20H5a1 1 0 0 1-1-1z"/>',
    cook: '<path d="M13 3 5 13.5h6L10 21l8-10.5h-6z"/>',
    rollover: '<path d="M4 12a8 8 0 0 1 13.7-5.6L20 9M20 4v5h-5M20 12a8 8 0 0 1-13.7 5.6L4 15M4 20v-5h5"/>',
    history: '<path d="M3.5 12a8.5 8.5 0 1 0 2.5-6M3 4v4h4M12 7.5V12l3 2"/>',
    copy: '<rect x="8.5" y="8.5" width="11" height="11" rx="2.5"/><path d="M15.5 8.5V6a2 2 0 0 0-2-2H6a2 2 0 0 0-2 2v7.5a2 2 0 0 0 2 2h2.5"/>',
    check: '<path d="m5 12.5 4.5 4.5L19 7.5"/>',
    open: '<path d="M14 4h6v6M20 4l-9 9M18 14v4a2 2 0 0 1-2 2H6a2 2 0 0 1-2-2V8a2 2 0 0 1 2-2h4"/>',
    chev: '<path d="m9 6 6 6-6 6"/>',
    back: '<path d="m15 6-6 6 6 6"/>',
    plus: '<path d="M12 5v14M5 12h14"/>',
    alert: '<path d="M12 8v5M12 16.5v.5"/><circle cx="12" cy="12" r="9"/>',
    info: '<circle cx="12" cy="12" r="9"/><path d="M12 11v5M12 8v.5"/>',
    ticket: '<path d="M4 7a2 2 0 0 1 2-2h12a2 2 0 0 1 2 2v2.5a2.5 2.5 0 0 0 0 5V17a2 2 0 0 1-2 2H6a2 2 0 0 1-2-2v-2.5a2.5 2.5 0 0 0 0-5z"/><path d="M14 5v14" stroke-dasharray="2 2.5"/>',
    image: '<rect x="3.5" y="4.5" width="17" height="15" rx="2.5"/><circle cx="9" cy="10" r="1.6"/><path d="m4 17 5-4.5 4 3.5 3-2.5 4 3.5"/>',
    send: '<path d="M20.5 3.5 10 14M20.5 3.5 14 20.5l-4-6.5-6.5-4z"/>',
    refresh: '<path d="M20 11a8 8 0 0 0-14.6-4.5L4 8M4 4v4h4M4 13a8 8 0 0 0 14.6 4.5L20 16M20 20v-4h-4"/>',
    table: '<rect x="3.5" y="4.5" width="17" height="15" rx="2.5"/><path d="M3.5 9.5h17M3.5 14.5h17M9.5 9.5v10"/>',
    stop: '<rect x="6" y="6" width="12" height="12" rx="2.5"/>',
    skip: '<path d="m6 6 8 6-8 6zM18 6v12"/>',
    shield: '<path d="M12 3.5 5 6v5.5c0 4.2 2.9 7.6 7 9 4.1-1.4 7-4.8 7-9V6z"/><path d="m9 12 2.2 2.2L15.5 10"/>',
    empty: '<rect x="4" y="5" width="16" height="14" rx="2.5"/><path d="M4 10h16M9 14.5h6"/>',
  };
  const ic = (n, cls = "") => `<svg class="${cls}" viewBox="0 0 24 24" aria-hidden="true">${P[n] || ""}</svg>`;

  // ---------------------------------------------------------------- telegram
  const hap = {
    tap() { try { tg && tg.HapticFeedback && tg.HapticFeedback.impactOccurred("light"); } catch (e) {} },
    soft() { try { tg && tg.HapticFeedback && tg.HapticFeedback.impactOccurred("soft"); } catch (e) {} },
    sel() { try { tg && tg.HapticFeedback && tg.HapticFeedback.selectionChanged(); } catch (e) {} },
    note(t) { try { tg && tg.HapticFeedback && tg.HapticFeedback.notificationOccurred(t); } catch (e) {} },
  };
  if (tg) {
    try {
      tg.ready(); tg.expand();
      tg.setHeaderColor("#070B14"); tg.setBackgroundColor("#070B14");
      if (tg.setBottomBarColor) tg.setBottomBarColor("#080C16");
      if (tg.disableVerticalSwipes) tg.disableVerticalSwipes();
    } catch (e) {}
  }

  function clock() {
    $("#clock").textContent = new Date().toLocaleTimeString("en-GB", { timeZone: "Africa/Lagos", hour: "2-digit", minute: "2-digit" });
  }
  clock(); setInterval(clock, 20000);
  window.addEventListener("scroll", () => $("#topbar").classList.toggle("scrolled", window.scrollY > 4), { passive: true });

  function toast(msg, kind) {
    const t = $("#toast");
    t.innerHTML = (kind === "ok" ? ic("check", "sm") : kind === "err" ? ic("alert", "sm") : "") + `<span>${esc(msg)}</span>`;
    t.style.color = kind === "err" ? "var(--red)" : "";
    t.classList.remove("hidden");
    clearTimeout(toast._t); toast._t = setTimeout(() => t.classList.add("hidden"), 2600);
  }
  async function api(path, body) {
    const opt = { method: body ? "POST" : "GET", headers: { "X-Telegram-Init-Data": tg ? tg.initData : "" } };
    if (body) { opt.headers["Content-Type"] = "application/json"; opt.body = JSON.stringify(body); }
    const r = await fetch(path, opt);
    let j = {};
    try { j = await r.json(); } catch (e) {
      j = { error: r.status >= 500 || r.status === 0 ? `The server is restarting or busy (HTTP ${r.status}). Try again in a minute.`
                                                   : `Unexpected answer from the server (HTTP ${r.status}).` };
    }
    if (!r.ok && !j.error) j.error = "HTTP " + r.status;
    return j;
  }
  async function apiSafe(path, body) {
    try { return await api(path, body); } catch (e) { return { error: "No connection to the server." }; }
  }
  function openLink(u) { if (tg && tg.openLink) tg.openLink(u); else window.open(u, "_blank"); }
  const sbLink = (code) => `https://www.sportybet.com/?shareCode=${encodeURIComponent(code)}&c=ng`;
  function pct(p) { if (p == null) return "-"; return p >= 0.001 ? (p * 100).toFixed(1) + "%" : (p * 100).toFixed(3) + "%"; }
  const odds2 = (x) => (x == null || x === "" ? "-" : Number(x).toLocaleString("en", { minimumFractionDigits: 2, maximumFractionDigits: 2 }));
  const money = (x, dp = 0) => (x == null || x === "" ? "-" : "\u20a6" + Number(x).toLocaleString("en", { minimumFractionDigits: dp, maximumFractionDigits: dp }));
  async function copyText(txt, btn) {
    let ok = false;
    try { await navigator.clipboard.writeText(txt); ok = true; } catch (e) {
      const ta = document.createElement("textarea"); ta.value = txt; ta.setAttribute("readonly", ""); ta.style.position = "fixed"; ta.style.opacity = "0";
      document.body.appendChild(ta); ta.select(); try { ok = document.execCommand("copy"); } catch (e2) {} ta.remove();
    }
    if (ok) {
      hap.note("success");
      if (btn) { btn.classList.add("done"); const lb = btn.querySelector("span"); if (lb) lb.textContent = "Copied"; setTimeout(() => { btn.classList.remove("done"); if (lb) lb.textContent = "Copy"; }, 1600); }
      else toast("Code copied", "ok");
    } else toast("Couldn't copy. Long-press the code instead.", "err");
  }
  const copyBtn = (code) => `<button class="copy" data-act="copy" data-code="${esc(code)}" aria-label="Copy code ${esc(code)}">${ic("copy", "sm")}<span>Copy</span></button>`;

  // dates like "Tue 2026-12-15 1:28 PM WAT (UTC+01:00)" -> sortable number and a short label
  function parseWhen(s) {
    s = String(s || "");
    const m = /(\d{4})-(\d{2})-(\d{2})\s+(\d{1,2}):(\d{2})\s*(AM|PM)?/.exec(s);
    if (!m) { const t = Date.parse(s); return isNaN(t) ? 0 : t; }
    let h = Number(m[4]) % 12; if (m[6] === "PM") h += 12; if (!m[6]) h = Number(m[4]);
    return Date.UTC(+m[1], +m[2] - 1, +m[3], h, +m[5]) - 3600e3;
  }
  function shortWhen(ms) {
    if (!ms) return "";
    const d = new Date(ms), o = { timeZone: "Africa/Lagos" };
    const day = d.toLocaleDateString("en-GB", Object.assign({ day: "numeric", month: "short" }, o));
    const today = new Date().toLocaleDateString("en-GB", Object.assign({ day: "numeric", month: "short" }, o));
    const t = d.toLocaleTimeString("en-GB", Object.assign({ hour: "2-digit", minute: "2-digit" }, o));
    return (day === today ? "Today" : day) + ", " + t;
  }

  // status chip: words + colour, never emoji
  const STATUS = { won: ["won", "Won"], lost: ["lost", "Lost"], live: ["live", "Live"], pending: ["pending", "Pending"],
    check: ["check", "Checking"], void: ["", "Void"], replaced: ["", "Replaced"], no_slip: ["", "Held"], skipped: ["", "Skipped"],
    cancelled: ["", "Cancelled"], running: ["running", "Running"], stopped: ["", "Stopped"], active: ["running", "Running"],
    finished: ["won", "Finished"], booked: ["booked", "Booked"] };
  function chip(s) {
    const k = String(s || "").toLowerCase(), v = STATUS[k] || ["", k.replace(/_/g, " ") || "Unknown"];
    return `<span class="status ${v[0]}"><i></i>${esc(v[1])}</span>`;
  }

  // ---------------------------------------------------------------- local cook history (this device only)
  const LS = "fra.cooks.v1";
  function cooksGet() { try { return JSON.parse(localStorage.getItem(LS) || "[]"); } catch (e) { return []; } }
  function cooksAdd(r) {
    if (!r || !r.code) return;
    try {
      const all = cooksGet().filter((x) => x.code !== r.code);
      all.unshift(Object.assign({ saved_at: Date.now() }, r));
      localStorage.setItem(LS, JSON.stringify(all.slice(0, 12)));
    } catch (e) {}
  }

  // ---------------------------------------------------------------- skeletons / states
  const skLines = (n, w) => Array.from({ length: n }, (_, i) => `<div class="sk sk-line" style="width:${w ? w[i % w.length] : 100}%"></div>`).join("");
  const skHome = () => `<div class="greet"><div class="sk sk-line" style="width:30%"></div><div class="sk" style="height:28px;width:60%;margin-top:10px;border-radius:8px"></div></div>
    <div class="sk sk-hero"></div><div class="quick">${'<div class="sk" style="height:96px;border-radius:20px"></div>'.repeat(3)}</div>
    <div class="label">Recent slips</div><div class="list">${'<div class="sk sk-row"></div>'.repeat(3)}</div>`;
  function errState(msg, act) {
    return `<div class="card state err-state"><div class="icon-tile">${ic("alert")}</div><h2>Couldn't load this</h2><p>${esc(msg)}</p>
      <button class="btn ghost" data-act="${act || "retry"}">${ic("refresh")}Retry</button></div>`;
  }
  const disclaimer = () => `<div class="disclaimer">${ic("shield", "sm")}<span>${DISCLAIMER}</span></div>`;

  // ---------------------------------------------------------------- data
  async function loadRo(force) {
    if (!force && ro && !ro.error && Date.now() - roAt < 20000) return ro;
    ro = await apiSafe("/api/rollover"); roAt = Date.now();
    return ro;
  }
  const isLadder = (r) => !!(r && r.active && r.active.data && r.active.data.mode === "ladder");
  function todayTicket(r) {
    const t = (r.tickets || []).filter((x) => x.status !== "replaced");
    return t.length ? t[t.length - 1] : null;
  }

  // ---------------------------------------------------------------- Home
  function greeting() {
    const h = Number(new Date().toLocaleTimeString("en-GB", { timeZone: "Africa/Lagos", hour: "2-digit", hour12: false }));
    return h < 12 ? "Good morning" : h < 17 ? "Good afternoon" : "Good evening";
  }
  function dayBar(d, tickets) {
    const cur = Math.min(Number(d.current_day) || 1, 16), byDay = {};
    (tickets || []).forEach((t) => { if (t.status !== "replaced") byDay[t.day] = t.status; });
    let h = "";
    for (let i = 1; i <= 16; i++) {
      const s = byDay[i];
      h += `<i class="${s === "won" ? "done" : s === "lost" ? "lost" : i === cur ? "now" : i < cur ? "done" : ""}"></i>`;
    }
    return `<div class="days" aria-label="Day ${cur} of 16">${h}</div><div class="days-cap"><span>Progress</span><span class="num">${16 - cur} to go</span></div>`;
  }
  function bookedHtml(t) {
    if (!t) return "";
    if (t.booked_label) return `<div class="booked-chip">${ic("check", "sm")}${esc(t.booked_label)}</div>`;
    if (t.can_mark_booked) return `<button class="btn ghost small" data-act="robooked" data-slip="${esc(t.slip_id)}">${ic("check")}Mark as booked</button>`;
    return "";
  }
  function heroHtml(r) {
    if (!isLadder(r)) {
      return `<section class="hero hero-empty"><div class="hero-top"><span class="eyebrow">Rollover</span><span class="status"><i></i>No plan</span></div>
        <h2>Start a 16-day savings ladder</h2><p>One safe code a day at about 1.50 to 2.00 odds, with part of every win saved.</p>
        <button class="btn" data-go="rollover">${ic("plus")}Start a rollover</button></section>`;
    }
    const d = r.active.data, la = r.ladder_active || {}, t = todayTicket(r);
    const band = (la.band || d.band || []).map((x) => Number(x).toFixed(2)).join(" to ");
    const code = t && t.code;
    return `<section class="hero">
      <div class="hero-top"><span class="eyebrow">Rollover &middot; Day ${Math.min(d.current_day, 16)} of 16</span>${t ? chip(t.status) : chip("running")}</div>
      <div class="eyebrow" style="margin-top:18px">Today's stake</div><div class="hero-amount money" style="margin-top:6px">${money(d.value || d.stake)}</div>
      <div class="sub">${band ? `Daily odds ${esc(band)}` : ""}${d.savings ? ` &middot; saved ${money(d.savings)}` : ""}</div>
      ${dayBar(d, r.tickets)}
      ${code ? `<div class="codebar"><div class="grow"><div class="eyebrow">Today's code</div><div class="mono code-s">${esc(code)}</div></div>
          <div class="end" style="text-align:right;margin-right:4px"><div class="eyebrow">Odds</div><div class="num" style="font-weight:700;font-size:17px">${odds2(t.total_odds)}</div></div>
          ${copyBtn(code)}</div>
        <button class="btn" data-act="opencode" data-code="${esc(code)}">${ic("open")}Open in SportyBet</button>${bookedHtml(t)}`
      : `<div class="codebar"><div class="grow"><div class="eyebrow">Today's code</div><div class="sub" style="margin-top:2px">${esc(t && t.status === "no_slip" ? "Held today: no game cleared the safety bar." : "The day's code arrives at about 09:00 WAT.")}</div></div></div>`}
    </section>`;
  }
  function recentItems(r) {
    const out = [];
    (r && r.tickets || []).forEach((t) => { if (t.code && t.status !== "replaced") out.push({ kind: "ro", code: t.code, odds: t.total_odds, status: t.status, when: parseWhen(t.created_at), title: `Rollover day ${t.day}`, legs: t.n_legs, booked: t.booked_label }); });
    cooksGet().forEach((c, i) => out.push({ kind: "cook", idx: i, code: c.code, odds: c.total_odds, status: "pending", when: c.saved_at, title: c.label || "Cook", legs: (c.legs || []).length }));
    return out.sort((a, b) => b.when - a.when);
  }
  function slipRow(x) {
    return `<button class="row slip-row" data-act="${x.kind === "ro" ? "gorollover" : "opencook"}" data-idx="${x.idx == null ? "" : x.idx}">
      <div class="icon-tile ${x.kind === "ro" ? "g" : ""}">${ic(x.kind === "ro" ? "rollover" : "cook", "sm")}</div>
      <div class="grow"><div class="t"><span class="code-sm">${esc(x.code)}</span></div><div class="s">${esc(x.title)}${x.when ? " &middot; " + esc(shortWhen(x.when)) : ` &middot; ${x.legs || 0} legs`}</div></div>
      <div class="end"><b class="num">${odds2(x.odds)}</b>${x.kind === "ro" ? chip(x.status) : `<span class="status"><i></i>Cooked</span>`}</div>
    </button>`;
  }
  async function renderHome() {
    view.innerHTML = skHome();
    const r = await loadRo();
    if (st.tab !== "home") return;
    const name = tg && tg.initDataUnsafe && tg.initDataUnsafe.user ? tg.initDataUnsafe.user.first_name : "";
    const date = new Date().toLocaleDateString("en-GB", { timeZone: "Africa/Lagos", weekday: "long", day: "numeric", month: "long" });
    let h = `<div class="greet"><div class="eyebrow">${esc(date)}</div><h1>${greeting()}${name ? ", " + esc(name) : ""}</h1></div>`;
    h += r.error ? errState(r.error) : heroHtml(r);
    h += `<div class="quick">
      <button class="qa" data-go="cook"><div class="icon-tile g">${ic("cook", "sm")}</div><div><b>Cook</b><span>Book a code</span></div></button>
      <button class="qa" data-go="rollover"><div class="icon-tile">${ic("rollover", "sm")}</div><div><b>Rollover</b><span>Plan and tickets</span></div></button>
      <button class="qa" data-act="gotable"><div class="icon-tile">${ic("table", "sm")}</div><div><b>Plan table</b><span>16-day maths</span></div></button>
    </div>`;
    const items = r.error ? cooksGet().map((c, i) => ({ kind: "cook", idx: i, code: c.code, odds: c.total_odds, when: c.saved_at, title: c.label || "Cook", legs: (c.legs || []).length })) : recentItems(r);
    h += `<div class="label">Recent slips</div>`;
    h += items.length ? `<div class="list">${items.slice(0, 5).map(slipRow).join("")}</div>`
      : `<div class="card state"><div class="icon-tile">${ic("ticket")}</div><h2>No slips yet</h2><p>Cook a code or start a rollover and your slips show up here.</p>
         <button class="btn" data-go="cook">${ic("cook")}Cook a code</button></div>`;
    h += disclaimer();
    view.innerHTML = h;
  }

  // ---------------------------------------------------------------- Cook
  function cookForm() {
    const m = st.mode;
    return `
      <div class="page-head"><div><h1>Cook</h1><div class="sub" style="margin-top:6px">One SportyBet code from well-analysed legs.</div></div></div>
      <div class="seg" id="mode" role="tablist">${["normal", "fancy", "mega", "market"].map((x) =>
        `<button data-m="${x}" class="${x === m ? "on" : ""}" role="tab" aria-selected="${x === m}">${x[0].toUpperCase() + x.slice(1)}</button>`).join("")}</div>
      <div class="seg-hint">${esc(MODE_HINT[m])}</div>
      <div class="label">Total odds</div>
      <div class="field-wrap"><input class="field num" id="odds" inputmode="decimal" placeholder="${m === "market" ? "No target: every passing match" : DEF[m]}"
        value="${esc(m === "market" ? "" : st.odds)}" ${m === "market" ? "disabled" : ""}>${m === "market" ? "" : '<span class="suffix">odds</span>'}</div>
      <div class="label">When</div>
      <div class="chips" id="win">${[["48h", "Next 48 h"], ["today", "Today"], ["tomorrow", "Tomorrow"], ["weekend", "Weekend"], ["week", "Week"], ["date", "Date"]]
        .map(([k, l]) => `<button class="chip ${st.window === k ? "on" : ""}" data-w="${k}">${l}</button>`).join("")}</div>
      <input class="field ${st.window === "date" ? "" : "hidden"}" id="date" type="date" value="${esc(st.date)}" style="margin-top:8px">
      <div class="label">Competition or team <span class="muted" style="text-transform:none;letter-spacing:0;font-weight:500">Optional</span></div>
      <input class="field" id="league" placeholder="UCL, EPL, LaLiga, Arsenal ..." value="${esc(st.league)}">
      <div class="label">Markets <span class="muted" style="text-transform:none;letter-spacing:0;font-weight:500">Optional</span></div>
      <div class="chips" id="mk">${MARKETS.map((x) => `<button class="chip ${st.markets.has(x) ? "on" : ""}" data-k="${esc(x)}">${esc(x)}</button>`).join("")}</div>
      <button class="btn ${st.busy ? "is-loading" : ""}" id="go" ${st.busy ? "disabled" : ""}>${st.busy ? "Cooking" : ic("cook") + "Cook and book"}</button>
      <div id="out">${st.busy ? progressHtml() : st.res ? resultHtml(st.res) : ""}</div>
      ${disclaimer()}`;
  }
  const STEPS = [[0, "Reading SportyBet"], [10, "Checking team stats and form"], [72, "Widening the search if needed"], [92, "Picking the legs"], [95, "Booking the code"]];
  function stepIdx(p) { let k = 0; STEPS.forEach(([t], i) => { if (p >= t) k = i; }); return k; }
  function progressHtml() {
    const k = stepIdx(st.p);
    return `<div class="card stepper" id="stepper" aria-live="polite">
      <div class="step-head"><span class="eyebrow">Cooking your code</span><span class="step-pct num" id="ldp">${st.p}<small>%</small></span></div>
      <div class="progress" role="progressbar" aria-valuemin="0" aria-valuemax="100" aria-valuenow="${st.p}"><i id="ldbar" style="width:${st.p}%"></i></div>
      <ol class="steps" id="steps">${STEPS.map(([, l], i) => `<li class="${i < k ? "done" : i === k ? "now" : ""}"><span class="dotc">${i < k ? ic("check", "xs") : ""}</span>${l}</li>`).join("")}</ol>
      <div class="stage-line" id="sg">${esc(st.stage || "starting")}</div></div>`;
  }
  function showProgress() {
    const b = $("#ldbar"), p = $("#ldp"), s = $("#sg"), ol = $("#steps");
    if (b) { b.style.width = st.p + "%"; b.parentNode.setAttribute("aria-valuenow", st.p); }
    if (p) p.innerHTML = st.p + "<small>%</small>";
    if (s) s.textContent = st.stage;
    if (ol) {
      const k = stepIdx(st.p);
      [...ol.children].forEach((li, i) => {
        const cls = i < k ? "done" : i === k ? "now" : "";
        if (li.className !== cls) { li.className = cls; li.firstChild.innerHTML = i < k ? ic("check", "xs") : ""; if (cls === "done") hap.soft(); }
      });
    }
  }
  function resultHtml(r) {
    if (!r.legs || !r.legs.length) {
      const rej = r.rejected ? Object.entries(r.rejected).slice(0, 5).map(([k, v]) => `${esc(k)} ${v}`).join(", ") : "";
      return `<div class="card state err-state"><div class="icon-tile">${ic("alert")}</div><h2>${esc(r.label || "No code this time")}</h2>
        <p>${esc(r.error || "Nothing passed the bar.")}</p>${rej ? `<p class="muted">Rejected: ${rej}</p>` : ""}
        <button class="btn" data-act="recook">${ic("refresh")}Recook</button>
        ${r.rules ? `<details class="card flat rules" style="text-align:left;margin-top:16px"><summary class="eyebrow">Rules used</summary><div class="sub" style="margin-top:10px">${esc(r.rules)}</div></details>` : ""}</div>`;
    }
    const kick = `${esc(r.first_kickoff || "")}${r.last_kickoff && r.last_kickoff !== r.first_kickoff ? " to " + esc(r.last_kickoff) : ""}`;
    const t = { code: r.code, status: r.code ? "booked" : "check", total_odds: r.total_odds, est_prob: r.est_prob, legs: r.legs,
      note: (r.notes || []).join(" ") };
    const legsTxt = `${r.legs.length}${r.mode === "fancy" && r.fancy_legs != null ? `<small>${r.fancy_legs} fancy</small>` : ""}`;
    const extra = `<div class="btns"><button class="btn ghost small" data-act="recook">${ic("refresh")}Recook</button>
        <button class="btn ghost small" data-act="img">${ic("image")}Slip image</button></div><div id="imgbox"></div>`;
    let h = `<div class="label" style="margin-top:28px">Your code</div>`;
    h += ticketCard(t, { title: r.label || "Cook", link: r.link, stats: [["Odds", odds2(r.total_odds || 0)], ["Legs", legsTxt], ["Estimate", pct(r.est_prob)]],
      sub: (r.target ? `Target ${r.target[0]} to ${r.target[1]} &middot; ` : "") + (kick ? `Kickoff ${kick} WAT` : ""), extra });
    if (!r.code) h = h.replace('<div class="code-none">No code</div>', `<div class="code-none err">${esc(r.book_error || "Not booked")}</div>`)
      + `<div class="card">${extra}</div>`;
    if (r.rules) h += `<details class="card flat rules"><summary class="eyebrow">Rules used</summary><div class="sub" style="margin-top:10px">${esc(r.rules)}</div></details>`;
    return h;
  }
  function renderCook() { view.innerHTML = cookForm(); }
  function body(recook) {
    const b = { mode: st.mode, window: st.window === "date" ? st.date : st.window };
    if (st.mode !== "market") b.odds = (st.odds || DEF[st.mode]).trim();
    if (st.league.trim()) b.leagues = [st.league.trim()];
    if (st.markets.size) b.markets = Array.from(st.markets);
    if (recook) { b.exclude = st.exclude; b.used_events = st.used; }
    return b;
  }
  async function cook(recook) {
    if (st.busy) return;
    if (st.window === "date" && !st.date) { toast("Pick a date first.", "err"); return; }
    hap.tap();
    st.busy = true; st.res = null; st.p = 2; st.stage = "starting";
    if (st.tab === "cook") { renderCook(); const o = $("#out"); if (o) o.scrollIntoView({ behavior: "smooth", block: "center" }); }
    let r;
    try {
      // background job: POST returns a job id at once, then poll (a long cook can't time out the request)
      const j = await api("/api/cook", Object.assign(body(recook), { async: true }));
      if (!j.job) r = j.error ? j : { error: "The server didn't start the cook. Try again." };
      const t0 = Date.now();
      let misses = 0;
      while (!r) {
        await new Promise((ok) => setTimeout(ok, 1500));
        let s2;
        try { s2 = await api(`/api/cook/job?id=${encodeURIComponent(j.job)}`); } catch (e) { s2 = { error: "offline" }; }
        if (s2.status === "done") { r = s2.result || { error: "Empty answer from the server." }; break; }
        if (s2.status === "failed") { r = { error: s2.error || "Cooking failed on my side. Try again." }; break; }
        if (s2.status === "running") {
          misses = 0;
          st.p = Math.max(st.p, Math.min(99, Number(s2.pct) || st.p)); st.stage = s2.stage || st.stage; showProgress();
        } else if (++misses > 8) { r = { error: s2.error || "Lost contact with the server. Try again in a minute." }; break; }
        if (Date.now() - t0 > 420000) { r = { error: "This cook is taking too long. Try a narrower ask or Recook." }; break; }
      }
    } catch (e) { r = { error: "No connection to the server." }; }
    st.busy = false; st.res = r;
    if (r.legs) {
      r.legs.forEach((l) => { st.exclude.push(`${l.event_id}|${l.market_id}|${l.specifier || ""}|${l.outcome_id}`); st.used.push(l.event_id); });
    }
    if (r.code) cooksAdd(r);
    if (st.tab === "cook" && !st.sub) { renderCook(); const o = $("#out"); if (o) setTimeout(() => o.scrollIntoView({ behavior: "smooth", block: "start" }), 50); }
    else if (r.code) toast("Your cook is ready: " + r.code, "ok");
    hap.note(r.code ? "success" : "warning");
  }
  async function slipImage() {
    const r = st.res; if (!r) return;
    const box = $("#imgbox"); box.innerHTML = `<div class="sk" style="height:220px;border-radius:14px;margin-top:12px"></div>`;
    const j = await apiSafe("/api/slipimg", r.record_id ? { history_id: r.record_id } : { code: r.code });
    if (j.error) { box.innerHTML = `<div class="note err">${esc(j.error)}</div>`; return; }
    box.innerHTML = `<img class="slip" src="${esc(j.url)}" alt="Slip image"><button class="btn ghost small" data-act="sendimg" data-tok="${esc(j.token)}">${ic("send")}Send to chat</button>`;
  }

  // ---------------------------------------------------------------- ticket card (bank-card style)
  const CREST = (uid) => (uid && /^\d{1,9}$/.test(String(uid)) ? `https://img.sportradar.com/ls/crest/small/${uid}.png` : "");
  function hue(s) { let h = 0; for (const c of String(s || "")) h = (h * 31 + c.charCodeAt(0)) % 360; return h; }
  function initials(n) { const w = String(n || "").replace(/^(FC|AC|AS|SC|SV|CF|CD|PFC|SS)\s+/i, "").split(/\s+/).filter(Boolean); return ((w[0] || "?")[0] + ((w[1] || "")[0] || "")).toUpperCase(); }
  function crest(uid, name) {
    const u = CREST(uid);
    return `<span class="crest" style="--h:${hue(name)}" aria-hidden="true"><b>${esc(initials(name))}</b>${u ? `<img src="${u}" alt="" loading="lazy" decoding="async" onload="if(this.naturalWidth<8)this.remove();else this.style.opacity=1" onerror="this.remove()">` : ""}</span>`;
  }
  function scoreParts(s) { const m = /^(\d+)\s*-\s*(\d+)/.exec(String(s || "")); return m ? [m[1], m[2]] : null; }
  function kickShort(l) {
    const k = l.kickoff_local || "";
    const m = /(\w{3}) (\d{1,2}) (\w{3}) (\d{2}:\d{2})/.exec(k);
    return m ? `${m[1]} ${m[2]} ${m[3]}, ${m[4]}` : k;
  }
  function legRow(l) {
    const sc = scoreParts(l.score), est = Number(l.est) || 0, ls = String(l.status || "pending");
    const conf = Math.round(est * 100);
    return `<div class="leg">
      <div class="leg-teams">
        <div class="tm">${crest(l.home_uid, l.home)}<span>${esc(l.home)}</span>${sc ? `<b class="sc num">${sc[0]}</b>` : ""}</div>
        <div class="tm">${crest(l.away_uid, l.away)}<span>${esc(l.away)}</span>${sc ? `<b class="sc num">${sc[1]}</b>` : ""}</div>
      </div>
      <div class="leg-odds"><b class="num">${odds2(l.odds)}</b>${l.status ? chip(ls) : ""}</div>
      <div class="leg-market"><div class="leg-pick">${esc(l.market)} &middot; <b>${esc(l.pick)}</b></div></div>
      ${est ? `<div class="conf" title="Model confidence"><div class="conf-track"><div class="conf-fill ${conf < 80 ? "mid" : ""}" style="width:${Math.min(100, conf)}%"></div></div><span class="num">${conf}%</span></div>` : ""}
      <div class="leg-meta">${l.league ? `<span>${esc(l.league)}</span><span class="dot"></span>` : ""}<span class="num">${esc(kickShort(l))}</span>${l.fancy ? '<span class="tag f">fancy</span>' : ""}${l.widened || l.wide ? '<span class="tag">widened</span>' : ""}${l.note ? `<span class="dot"></span><span>${esc(l.note)}</span>` : ""}</div>
    </div>`;
  }
  function noteTitle(n) {
    const f = /fallback/i.test(n), w = /widened/i.test(n);
    return f && w ? "80% fallback and widened leagues" : f ? "80% fallback today" : w ? "Widened leagues today" : "About this ticket";
  }
  function ticketCard(t, o) {
    o = o || {};
    const code = t.code, legs = t.legs || [];
    const muted = ["no_slip", "skipped", "replaced", "cancelled", "void"].includes(t.status);
    const statsH = o.stats || [["Odds", odds2(t.total_odds)], ["Stake", money(t.stake)], ["Return", money(t.expected_return)]];
    return `<article class="ticket ${muted ? "muted-t" : ""}">
      <div class="ticket-face">
        <div class="ticket-top"><span class="ticket-title">${esc(o.title || `Day ${t.day}`)}${t.date ? ` &middot; <span class="num">${esc(t.date)}</span>` : ""}</span>${chip(t.status)}</div>
        ${o.sub ? `<div class="sub" style="margin-top:4px;font-size:12px">${o.sub}</div>` : ""}
        <div class="code-row">${code ? `<div class="code-big" aria-label="Booking code">${esc(code)}</div>${copyBtn(code)}` : `<div class="code-none">${t.status === "no_slip" ? "Held: no game cleared the bar" : "No code"}</div>`}</div>
        ${code || t.total_odds ? `<div class="stats">${statsH.map(([k, v]) => `<div class="stat"><div class="k">${k}</div><div class="v num">${v}</div></div>`).join("")}</div>` : ""}
      </div>
      ${code && !o.noActions ? `<div class="ticket-actions"><button class="btn" data-act="opencode" data-code="${esc(code)}" ${o.link ? `data-url="${esc(o.link)}"` : ""}>${ic("open")}Open in SportyBet</button>${bookedHtml(t)}${o.extra || ""}</div>` : ""}
      ${t.note && o.showNote !== false ? `<details class="ticket-note"><summary>${ic("info", "xs")}<span>${esc(noteTitle(t.note))}</span></summary><div>${esc(t.note.trim())}</div></details>` : ""}
      ${legs.length ? `<div class="legs"><div class="legs-h"><span class="eyebrow">${legs.length} ${legs.length === 1 ? "leg" : "legs"}</span>${t.est_prob && !o.stats ? `<span class="eyebrow">Estimate <span class="num">${pct(t.est_prob)}</span></span>` : ""}</div>${legs.map(legRow).join("")}</div>` : ""}
    </article>`;
  }

  // ---------------------------------------------------------------- sub-views (Telegram BackButton)
  function openSub(fn) {
    st.sub = fn; window.scrollTo(0, 0);
    try { tg && tg.BackButton && tg.BackButton.show(); } catch (e) {}
    view.classList.remove("enter"); void view.offsetWidth; view.classList.add("enter");
    fn();
  }
  function closeSub() {
    st.sub = null;
    try { tg && tg.BackButton && tg.BackButton.hide(); } catch (e) {}
    go(st.tab);
  }
  if (tg && tg.BackButton && tg.BackButton.onClick) { try { tg.BackButton.onClick(() => { hap.sel(); closeSub(); }); } catch (e) {} }
  const backLink = (label) => `<button class="back" data-act="back">${ic("back", "sm")}${esc(label || "Back")}</button>`;

  // ---------------------------------------------------------------- Rollover
  function planStats(d, r) {
    return `<div class="stats" style="margin-top:0">
      <div class="stat"><div class="k">Stake</div><div class="v num">${money(d.value || d.stake || 0)}</div></div>
      <div class="stat"><div class="k">Savings</div><div class="v num">${money(d.savings || 0)}</div></div>
      <div class="stat"><div class="k">Restarts</div><div class="v num">${d.restarts || 0}</div></div></div>`;
  }
  async function renderRollover(force) {
    const head = (extra) => `<div class="page-head"><div><h1>Rollover</h1><div class="sub" style="margin-top:6px">16-day savings ladder, safest games only.</div></div>${extra || ""}</div>`;
    view.innerHTML = head() + `<div class="sk sk-card" style="height:170px"></div><div class="sk sk-hero" style="height:330px"></div>`;
    const r = await loadRo(force);
    if (st.tab !== "rollover" || st.sub) return;
    if (r.error) { view.innerHTML = head() + errState(r.error, "retryro"); return; }
    let h;
    const band = (r.ladder_default_band || [1.5, 2]).join("-");
    if (isLadder(r)) {
      const d = r.active.data, la = r.ladder_active || {};
      const bandTxt = (la.band || d.band || []).map((x) => Number(x).toFixed(2)).join(" to ");
      h = head(chip("running"));
      h += `<div class="card pad-lg">
        <div class="ticket-top" style="margin-bottom:16px"><span class="eyebrow">Day ${Math.min(d.current_day, 16)} of 16 &middot; started at ${money(d.start)}</span></div>
        ${planStats(d, r)}
        ${dayBar(d, r.tickets)}
        <div class="sub" style="margin-top:14px">Daily odds ${esc(bandTxt)}. ${la.totals ? `If all 16 days win: ${money(la.totals.final_return)} plus ${money(la.totals.savings)} saved.` : ""}</div>
        <div class="btns">${r.day_locked ? "" : `<button class="btn ghost small" data-act="roskip">${ic("skip")}Skip today</button>`}<button class="btn danger small" data-act="rostop" ${r.day_locked ? 'style="grid-column:1/-1"' : ""}>${ic("stop")}Stop plan</button></div>
      </div>`;
      const all = (r.tickets || []).slice().reverse();
      const cur = all.find((x) => x.status !== "replaced");
      h += `<div class="label">Today's ticket</div>`;
      h += cur ? ticketCard(cur, { title: `Day ${cur.day}` })
        : `<div class="card state"><div class="icon-tile">${ic("ticket")}</div><h2>No ticket yet</h2><p>The day's code arrives at about 09:00 WAT.</p></div>`;
      const earlier = all.filter((x) => x !== cur).slice(0, 15);
      if (earlier.length) {
        h += `<div class="label">Earlier days</div><div class="list">${earlier.map((x) => ticketRow(x, "ro")).join("")}</div>`;
      }
      h += `<details class="card flat rules"><summary class="eyebrow">Plan rules</summary><div class="sub" style="margin-top:10px">${esc(la.rules || r.ladder_rules || "")}</div></details>`;
    } else {
      h = head();
      h += `<div class="card pad-lg"><div class="eyebrow">Start a plan</div>
        <div class="row2" style="margin-top:12px"><div><label class="field-label" for="rostake">Stake</label><input class="field num" id="rostake" inputmode="text" autocomplete="off" placeholder="500, 5h, 1k" value="1000"></div>
        <div><label class="field-label" for="roband">Daily odds</label><input class="field num" id="roband" placeholder="1.5-2" value="${esc(band)}"></div></div>
        <button class="btn" data-act="rostart">${ic("rollover")}Start rollover</button>
        <button class="btn ghost small" data-act="roplan">${ic("table")}Show the 16-day table</button><div id="plan"></div></div>
        <details class="card flat rules"><summary class="eyebrow">Plan rules</summary><div class="sub" style="margin-top:10px">${esc(r.ladder_rules || "")}</div></details>`;
    }
    h += disclaimer();
    view.innerHTML = h;
    if (st.wantTable) { st.wantTable = false; showPlan(); }
  }
  // compact ticket row; tapping opens the full ticket card
  const TKT = {};
  function ticketRow(x, src) {
    const id = src + ":" + (x.slip_id || "") + ":" + x.day + ":" + x.date + ":" + x.status;
    TKT[id] = x;
    const legsN = (x.legs || []).length || x.n_legs || 0;
    return `<button class="row slip-row" data-act="tdetail" data-tid="${esc(id)}">
      <div class="icon-tile ${x.status === "won" ? "g" : ""}"><span class="num" style="font-weight:700;font-size:13px">${x.day || "-"}</span></div>
      <div class="grow"><div class="t">${x.code ? `<span class="code-sm">${esc(x.code)}</span>` : `<span style="color:var(--text-2)">${x.status === "no_slip" ? "Held" : "No code"}</span>`}</div>
        <div class="s"><span class="num">${esc(x.date || "")}</span>${legsN ? ` &middot; ${legsN} legs` : ""}${x.booked_label ? ` &middot; ${esc(x.booked_label)}` : ""}</div></div>
      <div class="end">${x.total_odds ? `<b class="num">${odds2(x.total_odds)}</b>` : ""}${chip(x.status)}</div>
    </button>`;
  }
  function showTicket(id) {
    const x = TKT[id]; if (!x) return;
    openSub(() => { view.innerHTML = backLink() + ticketCard(x, { title: `Day ${x.day}` }) + disclaimer(); });
  }
  async function showPlan() {
    const stake = ($("#rostake") || {}).value || 1000, band = ($("#roband") || {}).value || "";
    const box = $("#plan"); if (!box) return;
    box.innerHTML = skLines(6, [100, 92, 96, 88]);
    const j = await apiSafe(`/api/ladder/plan?stake=${encodeURIComponent(stake)}&band=${encodeURIComponent(band)}`);
    if (j.error) { box.innerHTML = `<div class="note err">${esc(j.error)}</div>`; return; }
    box.innerHTML = `<table class="plan"><tr><th>Day</th><th>Stake</th><th>Return</th><th>Save</th></tr>${j.rows.map((r) =>
      `<tr><td>${r.day}</td><td>${Number(r.stake).toLocaleString()}</td><td>${Number(r["return"]).toLocaleString()}</td><td>${r.save == null ? "end" : Number(r.save).toLocaleString()}</td></tr>`).join("")}</table>
      <div class="sub" style="margin-top:10px">Total ${money(j.totals.final_return)} winning + ${money(j.totals.savings)} savings at ${j.totals.plan_odds} a day, if every day wins.</div>`;
  }
  async function roAction(action, extra) {
    const j = await apiSafe("/api/rollover", Object.assign({ action }, extra || {}));
    if (j.error) { toast(j.error, "err"); hap.note("error"); } else { toast(action === "start" ? "Plan started." : "Done.", "ok"); hap.note("success"); }
    ro = null; rerender();
  }
  function rerender() { if (st.sub) { st.sub = null; try { tg && tg.BackButton && tg.BackButton.hide(); } catch (e) {} } st.tab === "home" ? renderHome() : st.tab === "history" ? renderHistory(true) : renderRollover(true); }

  // ---------------------------------------------------------------- History (rollover plans from the server, cooks kept on this device)
  function planRow(p) {
    const d = p.data || {};
    const when = parseWhen(p.created_at);
    return `<button class="row" data-act="plan" data-plan="${esc(p.id)}">
      <div class="icon-tile ${p.status === "active" ? "g" : ""}">${ic("rollover", "sm")}</div>
      <div class="grow"><div class="t">Plan from ${esc(shortWhen(when).replace(/^Today/, "today"))}</div>
        <div class="s">Start <span class="num">${money(d.start || d.stake)}</span> &middot; day <span class="num">${Math.min(d.current_day || 1, 16)}</span> of 16${d.savings ? ` &middot; saved <span class="num">${money(d.savings)}</span>` : ""}</div></div>
      <div class="end">${chip(p.status)}</div>${ic("chev", "chev")}
    </button>`;
  }
  async function renderHistory(force) {
    const seg = `<div class="seg" style="grid-template-columns:1fr 1fr" role="tablist">
      <button data-h="plans" class="${st.hist === "plans" ? "on" : ""}" role="tab">Rollovers</button>
      <button data-h="cooks" class="${st.hist === "cooks" ? "on" : ""}" role="tab">Cooks</button></div>`;
    const head = `<div class="page-head"><div><h1>History</h1><div class="sub" style="margin-top:6px">Every plan and the codes you cooked.</div></div></div>${seg}`;
    if (st.hist === "cooks") {
      const c = cooksGet();
      view.innerHTML = head + `<div class="label">Cooked on this device</div>` + (c.length
        ? `<div class="list">${c.map((x, i) => slipRow({ kind: "cook", idx: i, code: x.code, odds: x.total_odds, when: x.saved_at, title: x.label || "Cook", legs: (x.legs || []).length })).join("")}</div>`
        : `<div class="card state"><div class="icon-tile">${ic("cook")}</div><h2>No cooks yet</h2><p>Codes you cook in this app are kept here on this phone.</p><button class="btn" data-go="cook">${ic("cook")}Cook a code</button></div>`) + disclaimer();
      return;
    }
    view.innerHTML = head + `<div class="label">Rollover plans</div><div class="list">${'<div class="sk sk-row"></div>'.repeat(4)}</div>`;
    const r = await loadRo(force);
    if (st.tab !== "history" || st.sub || st.hist !== "plans") return;
    if (r.error) { view.innerHTML = head + errState(r.error, "retryhist"); return; }
    const past = r.past || [];
    view.innerHTML = head + `<div class="label">Rollover plans</div>` + (past.length ? `<div class="list">${past.map(planRow).join("")}</div>`
      : `<div class="card state"><div class="icon-tile">${ic("rollover")}</div><h2>No plans yet</h2><p>Start a rollover and every day's ticket is kept here.</p><button class="btn" data-go="rollover">${ic("plus")}Start a rollover</button></div>`) + disclaimer();
  }
  function showPlanDetail(pid) {
    const draw = async () => {
      view.innerHTML = backLink("History") + `<div class="sk sk-card" style="height:150px"></div><div class="list">${'<div class="sk sk-row"></div>'.repeat(5)}</div>`;
      const j = await apiSafe(`/api/rollover/tickets?id=${encodeURIComponent(pid)}`);
      if (st.sub !== draw) return;
      if (j.error) { view.innerHTML = backLink("History") + errState(j.error, "retryplan\" data-plan=\"" + esc(pid)); return; }
      const p = j.plan || {}, d = p.data || {}, t = (j.tickets || []).slice().reverse();
      const shown = t.filter((x) => x.code || (x.legs || []).length);
      const held = t.length - shown.length;
      const won = t.filter((x) => x.status === "won").length, lost = t.filter((x) => x.status === "lost").length;
      let h = backLink("History") + `<div class="card pad-lg">
        <div class="ticket-top" style="margin-bottom:16px"><span class="eyebrow">Plan from ${esc(shortWhen(parseWhen(p.created_at)))}</span>${chip(p.status)}</div>
        ${planStats(d)}
        ${dayBar(d, j.tickets)}
        <div class="pill-row" style="margin-top:14px"><span class="status won"><i></i><span class="num">${won}</span>&nbsp;won</span><span class="status lost"><i></i><span class="num">${lost}</span>&nbsp;lost</span>${held ? `<span class="status"><i></i><span class="num">${held}</span>&nbsp;held</span>` : ""}</div>
      </div>`;
      h += `<div class="label">Tickets</div>` + (shown.length ? `<div class="list">${shown.map((x) => ticketRow(x, p.id)).join("")}</div>`
        : `<div class="card state"><div class="icon-tile">${ic("empty")}</div><h2>No codes in this plan</h2><p>${held ? `Every day was held: no game cleared the safety bar.` : "This plan never got a ticket."}</p></div>`);
      view.innerHTML = h + disclaimer();
    };
    openSub(draw);
  }

  // ---------------------------------------------------------------- router
  const TABS = [["home", "Home"], ["cook", "Cook"], ["rollover", "Rollover"], ["history", "History"]];
  $("#tabbar").style.gridTemplateColumns = `repeat(${TABS.length}, 1fr)`;
  function go(tab) {
    if (st.sub) { st.sub = null; try { tg && tg.BackButton && tg.BackButton.hide(); } catch (e) {} }
    st.tab = tab;
    document.querySelectorAll(".tabbtn").forEach((b) => { const on = b.dataset.tab === tab; b.classList.toggle("active", on); b.setAttribute("aria-selected", on); });
    view.classList.remove("enter"); void view.offsetWidth; view.classList.add("enter");
    window.scrollTo(0, 0);
    if (tab === "home") renderHome(); else if (tab === "cook") renderCook(); else if (tab === "history") renderHistory(); else renderRollover();
  }

  // ---------------------------------------------------------------- events
  document.addEventListener("click", (ev) => {
    const t = ev.target.closest("button"); if (!t) return;
    if (t.classList.contains("tabbtn")) { if (t.dataset.tab !== st.tab) hap.sel(); go(t.dataset.tab); return; }
    if (t.dataset.go) { hap.tap(); go(t.dataset.go); return; }
    if (t.dataset.m) { hap.sel(); st.mode = t.dataset.m; st.odds = DEF[st.mode]; renderCook(); return; }
    if (t.dataset.h) { hap.sel(); st.hist = t.dataset.h; renderHistory(); return; }
    if (t.dataset.w) { hap.sel(); st.window = t.dataset.w; renderCook(); return; }
    if (t.dataset.k) { hap.sel(); const k = t.dataset.k; st.markets.has(k) ? st.markets.delete(k) : st.markets.add(k); t.classList.toggle("on"); return; }
    if (t.id === "go") { st.exclude = []; st.used = []; cook(false); return; }
    const act = t.dataset.act;
    if (!act) return;
    if (act !== "copy") hap.tap();
    if (act === "copy") copyText(t.dataset.code, t);
    else if (act === "retry") { ro = null; renderHome(); }
    else if (act === "retryro") renderRollover(true);
    else if (act === "retryhist") renderHistory(true);
    else if (act === "back") closeSub();
    else if (act === "tdetail") showTicket(t.dataset.tid);
    else if (act === "plan") showPlanDetail(t.dataset.plan);
    else if (act === "retryplan") { st.sub = null; showPlanDetail(t.dataset.plan); }
    else if (act === "recook") cook(true);
    else if (act === "open" && st.res && st.res.link) openLink(st.res.link);
    else if (act === "opencode") openLink(t.dataset.url || sbLink(t.dataset.code));
    else if (act === "gorollover") go("rollover");
    else if (act === "gotable") { st.wantTable = true; go("rollover"); }
    else if (act === "opencook") { const c = cooksGet()[Number(t.dataset.idx)]; if (c) { st.res = c; go("cook"); setTimeout(() => { const o = $("#out"); if (o) o.scrollIntoView({ behavior: "smooth" }); }, 60); } }
    else if (act === "img") slipImage();
    else if (act === "sendimg") apiSafe("/api/slipimg/send", { token: t.dataset.tok }).then((j) => toast(j.error || "Sent to your chat.", j.error ? "err" : "ok"));
    else if (act === "roplan") showPlan();
    else if (act === "rostart") { t.classList.add("is-busy"); roAction("start", { stake: ($("#rostake") || {}).value, band: ($("#roband") || {}).value }); }
    else if (act === "roskip") roAction("skip");
    else if (act === "robooked") {
      t.disabled = true; t.classList.add("is-busy");
      apiSafe("/api/rollover", { action: "booked", slip_id: t.dataset.slip }).then((j) => {
        if (j.error) { toast(j.error, "err"); hap.note("error"); } else { toast(j.label + ": code locked for today.", "ok"); hap.note("success"); }
        ro = null; rerender();
      });
    }
    else if (act === "rostop") {
      if (tg && tg.showConfirm) tg.showConfirm("Stop the rollover plan?", (ok) => ok && roAction("stop"));
      else if (confirm("Stop the rollover plan?")) roAction("stop");
    }
  });
  document.addEventListener("input", (ev) => {
    const t = ev.target;
    if (t.id === "odds") st.odds = t.value;
    else if (t.id === "league") st.league = t.value;
    else if (t.id === "date") st.date = t.value;
  });
  const q = new URLSearchParams(location.search).get("tab");
  go(TABS.some((x) => x[0] === q) ? q : "home");
})();
