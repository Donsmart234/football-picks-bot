/* Fra Mini App: Cook (normal / fancy / mega / market) and Rollover (savings ladder). No emoji: plain text + SVG. */
(function () {
  "use strict";
  const tg = window.Telegram && window.Telegram.WebApp;
  const $ = (s, r = document) => r.querySelector(s);
  const esc = (s) => String(s == null ? "" : s).replace(/[&<>"]/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;" }[c]));
  const view = $("#view");
  const FULL = "\u25b0", EMPTY = "\u25b1";
  const MARKETS = ["no penalty", "cards", "corners", "3 in a row", "lead by 3", "red card", "clean sheet", "both halves",
    "GG", "over 1.5", "over 2.5", "home win", "double chance", "draw no bet"];
  const DEF = { normal: "5", fancy: "20-50", mega: "500-1000", market: "" };
  const st = { tab: "cook", mode: "fancy", odds: "20-50", window: "48h", date: "", league: "", markets: new Set(),
    busy: false, res: null, exclude: [], used: [] };

  if (tg) { try { tg.ready(); tg.expand(); tg.setHeaderColor("#070B14"); tg.setBackgroundColor("#070B14"); } catch (e) {} }

  function clock() {
    const t = new Date().toLocaleTimeString("en-GB", { timeZone: "Africa/Lagos", hour: "2-digit", minute: "2-digit" });
    $("#clock").textContent = t;
  }
  clock(); setInterval(clock, 20000);

  function toast(msg) {
    const t = $("#toast"); t.textContent = msg; t.classList.remove("hidden");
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
  function bar(p) { const n = Math.round(p / 10); return FULL.repeat(n) + EMPTY.repeat(10 - n) + "  " + String(p).padStart(3, " ") + "%"; }
  function openLink(u) { if (tg && tg.openLink) tg.openLink(u); else window.open(u, "_blank"); }
  function pct(p) { if (p == null) return "-"; return p >= 0.001 ? (p * 100).toFixed(1) + "%" : (p * 100).toFixed(3) + "%"; }

  // ---------------------------------------------------------------- Cook
  function cookForm() {
    const m = st.mode;
    return `
      <h1>Cook</h1><div class="sub">One SportyBet code from well-analysed legs. Estimates, not guarantees.</div>
      <div class="label">Type</div>
      <div class="seg" id="mode">${["normal", "fancy", "mega", "market"].map((x) =>
        `<button data-m="${x}" class="${x === m ? "on" : ""}">${x[0].toUpperCase() + x.slice(1)}</button>`).join("")}</div>
      <div class="label">Total odds</div>
      <input class="field num" id="odds" inputmode="decimal" placeholder="${m === "market" ? "No target: every passing match" : DEF[m]}"
        value="${esc(m === "market" ? "" : st.odds)}" ${m === "market" ? "disabled" : ""}>
      <div class="label">When</div>
      <div class="chips" id="win">${[["48h", "Next 48 h"], ["today", "Today"], ["tomorrow", "Tomorrow"], ["weekend", "Weekend"], ["week", "Week"], ["date", "Date"]]
        .map(([k, l]) => `<button class="chip ${st.window === k ? "on" : ""}" data-w="${k}">${l}</button>`).join("")}</div>
      <input class="field ${st.window === "date" ? "" : "hidden"}" id="date" type="date" value="${esc(st.date)}" style="margin-top:8px">
      <div class="label">Competition or team (optional)</div>
      <input class="field" id="league" placeholder="UCL, EPL, LaLiga, Arsenal ..." value="${esc(st.league)}">
      <div class="label">Markets (optional)</div>
      <div class="chips" id="mk">${MARKETS.map((x) => `<button class="chip ${st.markets.has(x) ? "on" : ""}" data-k="${esc(x)}">${esc(x)}</button>`).join("")}</div>
      <button class="btn" id="go">${st.busy ? "Cooking..." : "Cook and book"}</button>
      <div id="out">${st.res ? resultHtml(st.res) : ""}</div>`;
  }
  function resultHtml(r) {
    if (!r.legs || !r.legs.length) {
      const rej = r.rejected ? Object.entries(r.rejected).slice(0, 5).map(([k, v]) => `${esc(k)} ${v}`).join(", ") : "";
      return `<div class="card"><b>${esc(r.label || "Cook")}</b><div class="sub">${esc(r.rules || "")}</div>
        <div class="note err">${esc(r.error || "Nothing passed the bar.")}</div>${rej ? `<div class="sub">Rejected: ${rej}</div>` : ""}
        <button class="btn ghost small" data-act="recook">Recook</button></div>`;
    }
    const tgt = r.target ? ` <span class="sub">(target ${r.target[0]}-${r.target[1]})</span>` : "";
    const legs = r.legs.map((l, i) => `<div class="leg"><span class="r num"><b>${l.odds.toFixed(2)}</b><br><span class="sub">${Math.round(l.est * 100)}%</span></span>
        <b>${i + 1}. ${esc(l.home)} v ${esc(l.away)}</b>${l.fancy ? '<span class="tag f">fancy</span>' : ""}${l.wide ? '<span class="tag">wider league</span>' : ""}
        <div class="m">${esc(l.market)}: ${esc(l.pick)} · ${esc((l.kickoff_local || "").slice(-11))}</div></div>`).join("");
    const notes = (r.notes || []).map((n) => `<div class="note">${esc(n)}</div>`).join("");
    return `<div class="card">
      <div class="sub">${esc(r.rules || "")}</div>
      <div style="margin:12px 0 10px">${r.code ? `<div class="code">${esc(r.code)}</div>` : `<div class="err">${esc(r.book_error || "Not booked")}</div>`}</div>
      <div class="kv"><span>Total odds</span><span class="num"><b>${(r.total_odds || 0).toLocaleString("en", { minimumFractionDigits: 2, maximumFractionDigits: 2 })}</b>${tgt}</span>
        <span>Legs</span><span>${r.legs.length}${r.mode === "fancy" ? ` · fancy ${r.fancy_legs}/${r.legs.length}` : ""}</span>
        <span>Estimate</span><span>${pct(r.est_prob)} <span class="sub">estimates, not guarantees</span></span>
        <span>Kickoff</span><span>${esc(r.first_kickoff)}${r.last_kickoff !== r.first_kickoff ? " to " + esc(r.last_kickoff) : ""} WAT</span></div>
      ${notes}
      ${r.code ? `<button class="btn" data-act="open">Open in SportyBet</button>` : ""}
      <div class="btns"><button class="btn ghost small" data-act="recook">Recook</button>
        <button class="btn ghost small" data-act="img">Slip image</button></div>
      <div id="imgbox"></div>
    </div><div class="card">${legs}</div>`;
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
    if (st.window === "date" && !st.date) { toast("Pick a date first."); return; }
    st.busy = true; st.res = null; renderCook();
    const out = $("#out");
    let p = 2, stage = "starting";
    out.innerHTML = `<div class="card"><div class="loader" id="ld">${bar(p)}</div><div class="stage" id="sg">${stage}</div></div>`;
    const show = () => { const ld = $("#ld"), sg = $("#sg"); if (ld) ld.textContent = bar(p); if (sg) sg.textContent = stage; };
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
          p = Math.max(p, Math.min(99, Number(s2.pct) || p)); stage = s2.stage || stage; show();
        } else if (++misses > 8) { r = { error: s2.error || "Lost contact with the server. Try again in a minute." }; break; }
        if (Date.now() - t0 > 420000) { r = { error: "This cook is taking too long. Try a narrower ask or Recook." }; break; }
      }
    } catch (e) { r = { error: "No connection to the server." }; }
    st.busy = false; st.res = r;
    if (r.legs) {
      r.legs.forEach((l) => { st.exclude.push(`${l.event_id}|${l.market_id}|${l.specifier || ""}|${l.outcome_id}`); st.used.push(l.event_id); });
    }
    renderCook();
    if (tg && tg.HapticFeedback) { try { tg.HapticFeedback.notificationOccurred(r.code ? "success" : "warning"); } catch (e) {} }
  }
  async function slipImage() {
    const r = st.res; if (!r) return;
    const box = $("#imgbox"); box.innerHTML = `<div class="sub" style="margin-top:8px">Drawing...</div>`;
    const j = await api("/api/slipimg", r.record_id ? { history_id: r.record_id } : { code: r.code });
    if (j.error) { box.innerHTML = `<div class="note err">${esc(j.error)}</div>`; return; }
    box.innerHTML = `<img class="slip" src="${esc(j.url)}" alt="slip"><button class="btn ghost small" data-act="sendimg" data-tok="${esc(j.token)}">Send to chat</button>`;
  }

  // ---------------------------------------------------------------- Rollover
  let ro = null;
  async function renderRollover() {
    view.innerHTML = `<h1>Rollover</h1><div class="sub">16-day savings ladder, safest games only.</div><div class="card"><div class="loader">${bar(30)}</div><div class="stage">loading plan</div></div>`;
    ro = await api("/api/rollover");
    if (ro.error) { view.innerHTML += `<div class="note err">${esc(ro.error)}</div>`; return; }
    const a = ro.active, band = (ro.ladder_default_band || [1.5, 2]).join("-");
    let h = `<h1>Rollover</h1><div class="sub">${esc(ro.ladder_rules || "")}</div>`;
    if (a && a.data && a.data.mode === "ladder") {
      const d = a.data, la = ro.ladder_active || {};
      h += `<div class="card"><div class="kv">
        <span>Status</span><span><b>RUNNING</b> · ${esc((la.band || []).join("-"))} a day</span>
        <span>Start</span><span class="num">${Number(d.start).toLocaleString()}</span>
        <span>Day</span><span>${Math.min(d.current_day, 16)}/16</span>
        <span>Stake</span><span class="num">${Number(d.value || 0).toLocaleString()}</span>
        <span>Savings</span><span class="num">${Number(d.savings || 0).toLocaleString()}</span>
        <span>Restarts</span><span>${d.restarts || 0}</span></div>
        <div class="btns">${ro.day_locked ? "" : `<button class="btn ghost small" data-act="roskip">Skip today</button>`}<button class="btn ghost small" data-act="rostop">Stop plan</button></div></div>`;
      const t = (ro.tickets || []).slice(-10).reverse();
      h += `<div class="label">Tickets</div><div class="card">${t.length ? t.map((x) => `<div class="leg"><span class="r num"><b>${x.total_odds ? Number(x.total_odds).toFixed(2) : ""}</b></span>
          <b>Day ${x.day}</b> · ${esc(x.date)} · ${esc(String(x.status).replace("_", " ").toUpperCase())}${x.code ? ` · <span class="num">${esc(x.code)}</span>` : ""}${x.booked_label ? ` · <b>${esc(x.booked_label)}</b>` : ""}
          ${x.can_mark_booked ? `<div class="btns"><button class="btn ghost small" data-act="robooked" data-slip="${esc(x.slip_id)}">Booked</button></div>` : ""}
          <div class="m">${(x.legs || []).map((l) => esc(l.home + " v " + l.away + " · " + l.pick) + (l.widened ? ' <span class="tag">widened</span>' : "")).join("<br>")}${x.note && !x.legs.length ? esc(x.note) : ""}</div></div>`).join("") : `<div class="sub">No tickets yet: the first code comes at about 09:00 WAT.</div>`}</div>`;
    } else {
      h += `<div class="card"><div class="label" style="margin-top:0">Start a plan</div>
        <div class="row2"><input class="field num" id="rostake" inputmode="text" autocomplete="off" placeholder="Stake, e.g. 500, 5h, 1k" value="1000">
        <input class="field num" id="roband" placeholder="Daily odds" value="${esc(band)}"></div>
        <button class="btn" data-act="rostart">Start rollover</button>
        <button class="btn ghost small" data-act="roplan">Show the 16-day table</button><div id="plan"></div></div>`;
    }
    view.innerHTML = h;
  }
  async function showPlan() {
    const stake = ($("#rostake") || {}).value || 1000, band = ($("#roband") || {}).value || "";
    const j = await api(`/api/ladder/plan?stake=${encodeURIComponent(stake)}&band=${encodeURIComponent(band)}`);
    const box = $("#plan"); if (!box) return;
    if (j.error) { box.innerHTML = `<div class="note err">${esc(j.error)}</div>`; return; }
    box.innerHTML = `<table class="plan"><tr><th>Day</th><th>Stake</th><th>Return</th><th>Save</th></tr>${j.rows.map((r) =>
      `<tr><td>${r.day}</td><td class="num">${Number(r.stake).toLocaleString()}</td><td class="num">${Number(r["return"]).toLocaleString()}</td><td class="num">${r.save == null ? "end" : Number(r.save).toLocaleString()}</td></tr>`).join("")}</table>
      <div class="sub" style="margin-top:8px">Total ${Number(j.totals.final_return).toLocaleString()} winning + ${Number(j.totals.savings).toLocaleString()} savings at ${j.totals.plan_odds} a day.</div>`;
  }
  async function roAction(action, extra) {
    const j = await api("/api/rollover", Object.assign({ action }, extra || {}));
    if (j.error) toast(j.error); else toast(action === "start" ? "Plan started." : "Done.");
    renderRollover();
  }

  // ---------------------------------------------------------------- events
  document.addEventListener("click", (ev) => {
    const t = ev.target.closest("button"); if (!t) return;
    if (t.classList.contains("tabbtn")) {
      document.querySelectorAll(".tabbtn").forEach((b) => b.classList.toggle("active", b === t));
      st.tab = t.dataset.tab; st.tab === "cook" ? renderCook() : renderRollover(); return;
    }
    if (t.dataset.m) { st.mode = t.dataset.m; st.odds = DEF[st.mode]; renderCook(); return; }
    if (t.dataset.w) { st.window = t.dataset.w; renderCook(); return; }
    if (t.dataset.k) { const k = t.dataset.k; st.markets.has(k) ? st.markets.delete(k) : st.markets.add(k); t.classList.toggle("on"); return; }
    if (t.id === "go") { st.exclude = []; st.used = []; cook(false); return; }
    const act = t.dataset.act;
    if (act === "recook") cook(true);
    else if (act === "open" && st.res && st.res.link) openLink(st.res.link);
    else if (act === "img") slipImage();
    else if (act === "sendimg") api("/api/slipimg/send", { token: t.dataset.tok }).then((j) => toast(j.error || "Sent to your chat."));
    else if (act === "roplan") showPlan();
    else if (act === "rostart") roAction("start", { stake: ($("#rostake") || {}).value, band: ($("#roband") || {}).value });
    else if (act === "roskip") roAction("skip");
    else if (act === "robooked") {
      t.disabled = true;
      api("/api/rollover", { action: "booked", slip_id: t.dataset.slip }).then((j) => {
        toast(j.error || (j.label + ": code locked for today."));
        renderRollover();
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
  renderCook();
})();
