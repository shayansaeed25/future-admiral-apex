"use strict";
/* Views: every renderer escapes dynamic data (esc/safeUrl); no silent catches (reportError); no inline handlers. */

const TABS = [
  ["autodesk", "Quant Auto-Desk"], ["cmd", "Command Center"], ["watchlist", "Watchlist Desk"], ["radar", "DeepPocket Radar"], ["liquidity", "Liquidity & OI"],
  ["warroom", "AI War Room"], ["selector", "Auto-Selector"], ["backtest", "Backtest Lab"], ["portfolio", "Portfolio & Journal"],
  ["accuracy", "Accuracy Lab"], ["risk", "Risk Desk"], ["settings", "Settings & Keys"], ["system", "System & Security"],
];
const originCls = o => o === "DeepPocket" ? "purple" : o === "FutureAdmiral" ? "amber" : "cyan";
const sideCls = s => s === "LONG" ? "green" : s === "SHORT" ? "rose" : "muted";
const empty = (cols, msg) => `<tr><td colspan="${cols}" class="empty">${msg}</td></tr>`;
const symLink = s => `<a class="sym-link" data-act="pickSym" data-sym="${esc(s)}">${esc(s)}</a>`;
const setText = (id, v) => { const el = $(id); if (el) el.textContent = v; };
const withBusy = async (btn, busyText, fn) => {
  const old = btn ? btn.textContent : ""; if (btn) { btn.disabled = true; btn.textContent = busyText; }
  try { return await fn(); } finally { if (btn) { btn.disabled = false; btn.textContent = old; } }
};
const usdM = (v, d = 1) => (num(v) === null ? "—" : (v >= 0 ? "+" : "-") + "$" + Math.abs(v).toFixed(d) + "M");
const readOnly = () => NL.cloud || (NL.meta && NL.meta.readonly);
function staleCheck(d, what) { if (d && d._meta && d._meta.stale) toast(`${what}: provider unreachable, showing cached data (${Math.round(d._meta.age_s)}s old).`, "warn"); }

/* ---------------- theme / chrome / navigation ---------------- */
function applyTheme() {
  document.documentElement.setAttribute("data-theme", STATE.theme);
  setText("theme-btn", STATE.theme === "dark" ? "☀️ Light Mode" : "🌙 Dark Mode"); pref("theme", STATE.theme);
  if (STATE.chartMode === "tv") renderTradingView(); else drawChart(); redrawCurves();
}
ACT.toggleTheme = () => { STATE.theme = STATE.theme === "dark" ? "light" : "dark"; applyTheme(); };
ACT.toggleSidebar = () => { $("sidebar").classList.toggle("collapsed"); setTimeout(drawChart, 240); };
ACT.openGuide = () => $("guide-modal").classList.add("open");
ACT.closeGuide = () => $("guide-modal").classList.remove("open");
function tickClocks() {
  const now = new Date(); setText("clk-utc", now.toISOString().slice(11, 19));
  setText("clk-pkt", new Date(now.getTime() + 5 * 3600e3).toISOString().slice(11, 19));
}

function switchTab(tab) {
  if (!TABS.some(t => t[0] === tab)) tab = "cmd";
  document.querySelectorAll(".nav-item").forEach(b => b.classList.toggle("active", b.dataset.tab === tab));
  document.querySelectorAll(".tab-pane").forEach(p => p.classList.toggle("active", p.id === "tab-" + tab));
  try { history.replaceState(null, "", "#/" + tab); } catch (e) { /* ignore */ }
  STATE.tab = tab;
  const lazy = { autodesk: () => loadAutoDesk(), watchlist: () => !STATE.watchlist && loadWatchlist(false), radar: () => !STATE.radar && loadDeepPocket(false), liquidity: () => !STATE.deriv && loadDerivatives(false),
    portfolio: () => loadAnalytics(), accuracy: () => loadAccuracy(), risk: () => { populateRiskSignals(); loadCorrelation(false); calcRisk(); }, system: () => loadSystem(), settings: () => hydrateSettings() };
  if (lazy[tab]) lazy[tab]();
  if (tab === "cmd" && STATE.chartMode === "quant") setTimeout(drawChart, 40);
}
ACT.switchTab = switchTab;
function refreshCurrent() {
  const t = STATE.tab || "cmd";
  const map = { autodesk: loadAutoDesk, cmd: () => { loadOverview(); loadTickers(); loadChart(); }, watchlist: () => loadWatchlist(true), radar: () => loadDeepPocket(true), liquidity: () => loadDerivatives(true),
    portfolio: loadAnalytics, accuracy: loadAccuracy, risk: () => loadCorrelation(true), system: loadSystem, selector: loadOverview, settings: loadOverview };
  if (map[t]) map[t]();
}
ACT.refreshCurrent = refreshCurrent;

/* ---------------- symbol selection ---------------- */
function initSelects() {
  const opts = STATE.symbols.map(s => `<option value="${esc(s)}">${esc(s)}</option>`).join("");
  ["ch-sym", "ai-sym", "bt-sym"].forEach(id => { $(id).innerHTML = opts; });
  $("ch-sym").addEventListener("change", e => selectSymbol(e.target.value));
  $("ch-tf").addEventListener("change", e => { STATE.tf = e.target.value; setText("ch-tf-badge", STATE.tf.toUpperCase()); loadChart(); if (STATE.chartMode === "tv") renderTradingView(); });
  $("quick-search").addEventListener("keydown", e => {
    if (e.key !== "Enter") return;
    const v = e.target.value.trim().toUpperCase().replace(/[^A-Z0-9]/g, ""); if (!v) return;
    e.target.value = ""; selectSymbol(v.endsWith("USDT") ? v : v + "USDT"); switchTab("cmd");
  });
}
function selectSymbol(sym) {
  sym = String(sym).toUpperCase().replace(/[^A-Z0-9]/g, ""); if (!sym) return;
  STATE.sym = sym;
  if (![...$("ch-sym").options].some(o => o.value === sym)) { const o = document.createElement("option"); o.value = sym; o.textContent = sym; $("ch-sym").appendChild(o); }
  $("ch-sym").value = sym; const known = STATE.symbols.includes(sym) ? sym : "BTCUSDT"; $("ai-sym").value = known; $("bt-sym").value = known;
  setText("ch-title", sym);
  document.querySelectorAll(".t-chip").forEach(c => c.classList.toggle("active", c.dataset.sym === sym));
  loadChart(); if (STATE.chartMode === "tv") renderTradingView(); loadOrderbook(); connectOrderbookWs(sym); updateCoinLiquidityBox(sym);
}
ACT.pickSym = el => { selectSymbol(el.dataset.sym); switchTab("cmd"); };
ACT.setChartMode = mode => {
  STATE.chartMode = mode; $("cm-tv").classList.toggle("active", mode === "tv"); $("cm-quant").classList.toggle("active", mode === "quant");
  $("tv-wrap").style.display = mode === "tv" ? "block" : "none"; $("quant-wrap").style.display = mode === "quant" ? "block" : "none"; $("quant-controls").style.display = mode === "quant" ? "flex" : "none";
  if (mode === "tv") renderTradingView(); else setTimeout(drawChart, 30);
};
ACT.toggleInd = k => { STATE.ind[k] = !STATE.ind[k]; $("tog-" + k).classList.toggle("on", STATE.ind[k]); drawChart(); };
ACT.cycleOsc = () => { STATE.ind.osc = STATE.ind.osc === "rsi" ? "macd" : "rsi"; setText("tog-osc", STATE.ind.osc === "rsi" ? "RSI(14)" : "MACD(12,26,9)"); drawChart(); };
ACT.zoomChart = zoomChart; ACT.resetZoom = resetZoom;
ACT.switchDesk = w => {
  $("desk-ob").style.display = w === "ob" ? "block" : "none"; $("desk-calc").style.display = w === "calc" ? "block" : "none";
  $("desk-ob-btn").classList.toggle("active", w === "ob"); $("desk-calc-btn").classList.toggle("active", w === "calc");
};

/* ---------------- tape / chart / orderbook loaders ---------------- */
async function loadTickers() {
  try {
    const d = await api("/api/tickers"), list = d.tickers || []; if (!list.length) return;
    $("ticker-strip").innerHTML = list.map(t => `<div class="t-chip ${t.symbol === STATE.sym ? "active" : ""}" data-act="pickSym" data-sym="${esc(t.symbol)}"><span class="t-sym">${esc(t.symbol.replace("USDT", ""))}</span><span>${fmt(t.price)}</span><span class="t-chg ${cls(t.change_pct)}">${sgn(t.change_pct)}%</span></div>`).join("");
  } catch (e) { reportError("Ticker tape", e, true); }
}
async function loadChart() {
  const sym = STATE.sym;
  try {
    const d = await api(`/api/candles?symbol=${encodeURIComponent(sym)}&tf=${encodeURIComponent(STATE.tf)}&limit=240`);
    if (sym !== STATE.sym) return;                                  // user switched while loading
    STATE.bars = d.bars || []; STATE.lastPrice = d.last_price || 0; STATE.lastAtr = d.atr || STATE.lastPrice * 0.01;
    STATE.zoom = { start: Math.max(0, STATE.bars.length - 120), end: STATE.bars.length };
    setText("ch-title", d.symbol); setText("ch-tf-badge", d.tf.toUpperCase()); setText("ch-chg", `${sgn(d.change_pct)}%`); $("ch-chg").className = "mono " + cls(d.change_pct);
    setText("ch-meta", `Feed: ${d.provider} · Last: ${fmt(d.last_price)} · ATR(14): ${fmt(d.atr)}`); setText("prov-name", String(d.provider).toUpperCase().slice(0, 16));
    if (!$("tt-entry").value || $("tt-entry").dataset.sym !== STATE.sym) autoFillAtr();
    if (STATE.chartMode === "quant") drawChart();
  } catch (e) { reportError(`Chart ${sym}`, e); }
}
async function loadOrderbook() {
  try { const d = await api(`/api/orderbook?symbol=${encodeURIComponent(STATE.sym)}`); if (d.bids && d.bids.length) renderOrderbookData(d.bids, d.asks, d.provider); }
  catch (e) { reportError("Order book", e, true); }
}

/* ---------------- Command Center / overview ---------------- */
async function loadOverview() {
  try {
    const d = await api("/api/overview"); STATE.overview = d; renderOverview(d); applyModeChrome();
  } catch (e) { reportError("Overview", e); }
}
function renderOverview(d) {
  const s = d.summary;
  { const ob = $("onboard"); if (ob) ob.hidden = !(!s.tested && pref("onboard") !== "0"); }
  setText("prov-name", String(d.active_provider || "cdn").toUpperCase().slice(0, 16)); setText("sess-name", d.session ? d.session.name : "—"); setText("mode-name", d.mode);
  setText("ver-tag", "v" + (d.version || "5.5")); setText("k-sel", s.selected_count); setText("nb-setups", s.selected_count); setText("k-sel-sub", `${s.passed} passed / ${s.tested} tested`);
  setText("k-open", s.open_signals); setText("nb-open", s.open_signals); setText("cmd-open-pill", `${s.open_signals} active`);
  setText("k-wr", s.forward_win_rate === null ? "—" : (s.forward_win_rate * 100).toFixed(1) + "%"); setText("k-wr-sub", `${s.forward_wins}/${s.closed_signals} closed trades`);
  setText("k-totr", `${sgn(s.forward_total_r)}R`); $("k-totr").className = "kpi-val " + cls(s.forward_total_r);
  setText("board-ts", s.board_generated_at ? `Ranked ${s.board_generated_at.slice(0, 16).replace("T", " ")} UTC` : "Not ranked yet");

  const sel = d.leaderboard.selected || [];
  $("cmd-setups-body").innerHTML = sel.length ? sel.map(c => `<tr><td>${symLink(c.symbol)}</td><td class="mono">${esc(c.tf)}</td><td class="mono">${esc(c.strategy)}</td><td><span class="pill ${originCls(c.origin)}">${esc(c.origin || "Northline")}</span></td>
    <td class="mono up" data-v="${c.all.win_rate}">${(c.all.win_rate * 100).toFixed(1)}%</td><td class="mono" data-v="${c.all.wilson}">${(c.all.wilson * 100).toFixed(1)}%</td><td class="mono">${c.all.pf.toFixed(2)}</td>
    <td class="mono up">+${c.all.expectancy.toFixed(2)}R</td><td class="mono">PF ${c.hold.pf.toFixed(2)} (${c.hold.n})</td></tr>`).join("") : empty(9, "No qualified setups yet. Click <b>Force Re-Rank</b> above.");
  const open = mergeCloudSignals(d.signals.open || []);
  setText("k-open", open.length); setText("nb-open", open.length); setText("cmd-open-pill", `${open.length} active`);
  const manualPill = `<span class="pill amber" title="Tracked by hand: self-reported, excluded from engine accuracy">MANUAL</span>`;
  $("cmd-open-body").innerHTML = open.length ? open.map(o => `<tr><td>${symLink(o.symbol)}</td><td><span class="pill ${sideCls(o.side)}">${esc(o.side)}</span></td><td class="mono" style="font-size:12px">${isManualRec(o) ? manualPill : esc(o.strategy)}</td><td class="mono">${fmt(o.entry)}</td><td class="mono" style="font-size:12px"><span class="dn">${fmt(o.stop)}</span> / <span class="up">${fmt(o.tp)}</span></td><td>${isManualRec(o) ? `<button class="btn btn-sm btn-emerald" title="Mark TP hit (self-reported)" data-act="closeSig" data-key="${esc(o.key || "")}" data-out="tp">TP</button> <button class="btn btn-sm" style="color:var(--rose)" title="Mark SL hit (self-reported)" data-act="closeSig" data-key="${esc(o.key || "")}" data-out="sl">SL</button>` : `<span class="pill muted" title="Engine signals close automatically from market data">AUTO</span>`}</td></tr>`).join("") : empty(6, "No open signals right now. Use <b>📌 Track Trade</b> or click <b>Run Scan</b>.");
  const hist = d.signals.history || [];
  $("hist-body").innerHTML = hist.length ? hist.map(h => { const r = Number(h.result_r || 0); return `<tr><td>${symLink(h.symbol)}</td><td class="mono">${esc(h.tf)}</td><td><span class="pill ${sideCls(h.side)}">${esc(h.side)}</span></td><td class="mono">${isManualRec(h) ? manualPill : esc(h.strategy)}</td><td class="mono">${fmt(h.entry)}</td>
    <td class="mono"><span class="dn">${fmt(h.stop)}</span> / <span class="up">${fmt(h.tp)}</span></td><td><span class="pill ${r > 0 ? "green" : r < 0 ? "rose" : "muted"}">${esc(h.outcome || "CLOSED")}</span></td><td class="mono ${cls(r)}">${sgn(r)}R</td></tr>`; }).join("") : empty(8, "No closed signals yet.");
  const strat = arr => arr.length ? arr.map(x => `<tr><td class="mono">${esc(x.strategy)}</td><td class="mono">${x.passed}</td><td class="mono">${(x.win_rate * 100).toFixed(1)}%</td><td class="mono">${Number(x.pf || 0).toFixed(2)}</td><td class="mono ${cls(x.avg_r)}">${sgn(x.avg_r)}R</td></tr>`).join("") : empty(5, "Run Force Re-Rank to populate.");
  $("sel-active").innerHTML = strat(d.leaderboard.active_strategies || []); $("sel-kicked").innerHTML = strat(d.leaderboard.kicked_strategies || []);
  $("sel-registry").innerHTML = (d.strategies || []).map(st => `<tr><td class="mono cy">${esc(st.id)}</td><td><span class="pill ${originCls(st.origin)}">${esc(st.origin)}</span></td><td class="mono">${st.warmup} bars</td><td style="white-space:normal;color:var(--muted)">${esc(st.description)}</td></tr>`).join("");
  populateRiskSignals(); renderActionableStrip();
}

/* ---------------- Watchlist / Radar / Pulse ---------------- */
async function loadWatchlist(force = false) {
  $("wl-body").innerHTML = empty(10, `<span class="skeleton"></span>`);
  try { STATE.watchlist = await api(`/api/watchlist${force ? "?refresh=1" : ""}`); staleCheck(STATE.watchlist, "Watchlist"); renderWatchlist(); }
  catch (e) { $("wl-body").innerHTML = empty(10, "Could not load: " + esc(e.message)); reportError("Watchlist", e); }
}
function renderWatchlist() {
  const d = STATE.watchlist; if (!d) return; const b = d.breadth || {};
  const alerts = (d.high_alerts || []).map(s => { const sym = s.endsWith("USDT") ? s : s + "USDT"; return `<span class="pill amber" style="cursor:pointer" data-act="pickSym" data-sym="${esc(sym)}">🔥 ${esc(s.replace("USDT", ""))}</span>`; }).join("");
  $("wl-breadth").innerHTML = `<span class="pill green">🟢 ${b.bullish || 0} Bullish</span><span class="pill rose">🔴 ${b.bearish || 0} Bearish</span><span class="pill muted">⚪ ${b.mixed || 0} Mixed</span><span style="color:var(--muted);font-size:13px;margin-left:8px">High-Alert Radar:</span> ${alerts || '<span style="color:var(--dim)">None</span>'}`;
  const f = $("wl-filter").value, rows = (d.rows || []).filter(r => f === "ALERT" ? r.high_alert : f === "BULL" ? r.h1 === "BULLISH" : f === "BEAR" ? r.h1 === "BEARISH" : true);
  const badge = t => `<span class="pill ${t === "BULLISH" ? "green" : t === "BEARISH" ? "rose" : "muted"}">${t === "BULLISH" ? "BULL" : t === "BEARISH" ? "BEAR" : "MIX"}</span>`;
  $("wl-body").innerHTML = rows.length ? rows.map(r => `<tr><td>${symLink(r.symbol)}</td><td class="mono">${fmt(r.price)}</td><td>${badge(r.d1)}</td><td>${badge(r.h4)}</td><td>${badge(r.h1)}</td><td class="mono">${esc(r.adx4)}</td>
    <td class="mono ${r.rsi1 > 65 ? "up" : r.rsi1 < 35 ? "dn" : ""}">${esc(r.rsi1)}</td><td class="mono">${sgn(r.ema20_dist)}%</td>
    <td style="white-space:normal;max-width:320px;font-size:12.5px;color:var(--muted)">${r.high_alert ? '<span class="pill amber" style="margin-right:6px">HIGH ALERT</span>' : ""}${esc(r.note || "")}</td>
    <td><button class="btn btn-sm btn-purple" data-act="openAi" data-sym="${esc(r.symbol)}">🤖 AI</button></td></tr>`).join("") : empty(10, "No pairs match this filter.");
}
ACT.renderWatchlist = renderWatchlist; ACT.loadWatchlist = loadWatchlist;

async function loadDeepPocket(force = false) {
  try {
    const d = await api(`/api/deeppocket?tf=${encodeURIComponent($("dp-tf").value || "1h")}${force ? "&refresh=1" : ""}`); STATE.radar = d; staleCheck(d, "DeepPocket"); renderRadar(d);
  } catch (e) { reportError("DeepPocket", e); }
}
function renderRadar(d) {
  const r = d.regime, sc = Number(r.score || 0), col = sc >= 15 ? "up" : sc <= -15 ? "dn" : "warn";
  setText("k-reg", sgn(sc, 1)); $("k-reg").className = "kpi-val " + col; setText("k-reg-sub", r.label); setText("nb-regime", sgn(Math.round(sc), 0));
  setText("dp-score", sgn(sc, 1)); $("dp-score").className = "mono " + col; setText("dp-label", r.label); renderMarketPulse(r); renderActionableStrip();
  $("dp-macro-tape").innerHTML = `<b>Global Macro Tape:</b> ${esc(r.macro?.tape || "—")}`;
  const etf = r.etf || {}, btc = etf.BTC || {};
  if (btc.latest_usd_m != null) { setText("k-etf", usdM(btc.latest_usd_m)); $("k-etf").className = "kpi-val " + cls(btc.latest_usd_m); setText("k-etf-sub", `7D: ${usdM(btc.seven_day_usd_m || 0)} (${btc.source})`); }
  $("dp-etf-cards").innerHTML = ["BTC", "ETH", "SOL"].map(k => { const x = etf[k] || {}, v = x.latest_usd_m; return `<div style="background:var(--bg);border:1px solid var(--border);border-radius:10px;padding:12px"><div style="font-size:11.5px;font-weight:700;color:var(--muted)">${k} SPOT ETF</div><div class="mono ${cls(v)}" style="font-size:18px;font-weight:800;margin-top:4px">${v != null ? usdM(v) : "N/A"}</div><div style="font-size:11.5px;color:var(--dim);margin-top:2px">7D: ${x.seven_day_usd_m != null ? "$" + x.seven_day_usd_m.toFixed(1) + "M" : "—"}</div></div>`; }).join("");
  $("dp-factors").innerHTML = Object.values(r.components || {}).map(c => { const pct = Math.max(4, Math.min(100, (c.score + 100) / 2)), fc = c.score >= 15 ? "var(--emerald)" : c.score <= -15 ? "var(--rose)" : "var(--amber)"; return `<div class="factor-row"><div class="factor-top"><b>${esc(c.label)}</b><span class="mono" style="color:${fc}">${sgn(c.score, 0)}</span></div><div class="factor-bar"><div class="factor-fill" style="width:${pct}%;background:${fc}"></div></div><div class="factor-det">${esc(c.detail)}</div></div>`; }).join("");
  const news = (r.news || []).slice(0, 10);
  $("dp-news").innerHTML = news.map(n => `<div style="padding:10px 12px;background:var(--bg);border:1px solid var(--border);border-radius:9px"><a href="${esc(safeUrl(n.link))}" target="_blank" rel="noopener noreferrer nofollow" style="color:var(--accent);font-size:13.5px;font-weight:600;text-decoration:none">${esc(n.title)}</a><div style="margin-top:5px;display:flex;gap:8px;align-items:center"><span class="pill ${n.sentiment === "BULLISH" ? "green" : n.sentiment === "BEARISH" ? "rose" : "muted"}">${esc(n.sentiment)}</span><span style="font-size:12px;color:var(--dim)">${esc(n.source || "")}</span></div></div>`).join("") || `<div style="color:var(--dim)">No news loaded.</div>`;
  $("dp-screener-body").innerHTML = (d.screener || []).map(x => `<tr><td>${symLink(x.symbol)}</td><td class="mono">${fmt(x.price)}</td><td><span class="pill ${sideCls(x.side)}">${esc(x.side)}</span></td><td><span class="pill ${x.tier === "A" ? "green" : x.tier === "B" ? "cyan" : "muted"}">TIER ${esc(x.tier)}</span></td>
    <td class="mono" data-v="${x.quality}"><b>${esc(x.quality)}</b>/100</td><td class="mono">${esc(x.vol_ratio)}x</td><td class="mono">${esc(x.rsi)}</td><td>${(x.triggers || []).map(t => `<span class="pill purple">${esc(t)}</span>`).join(" ") || '<span style="color:var(--dim)">Trend watch</span>'}</td>
    <td class="mono" style="font-size:12.5px">${x.sl ? `<span class="dn">${fmt(x.sl)}</span> / <span class="up">${fmt(x.tp1)}</span> / <span class="up">${fmt(x.tp2)}</span>` : "—"}</td><td><button class="btn btn-sm btn-purple" data-act="openAi" data-sym="${esc(x.symbol)}">🤖 AI</button></td></tr>`).join("");
}
ACT.loadDeepPocket = loadDeepPocket;
function renderMarketPulse(r) {
  const sc = Number(r.score || 0), bull = Math.round(Math.max(5, Math.min(95, (sc + 100) / 2))), bear = 100 - bull;
  setText("pulse-bull-pct", `${bull}% BULLISH`); setText("pulse-bear-pct", `${bear}% BEARISH`); $("tug-bull").style.width = bull + "%"; $("tug-bear").style.width = bear + "%";
  let v, a;
  if (sc >= 15) { v = `<span class="pill green" style="font-size:15px;padding:6px 14px">🟢 MARKET BULLISH (${sgn(sc, 1)})</span>`; a = "Market mein buying momentum zyada hai — LONG pullbacks & breakouts prefer karein."; }
  else if (sc <= -15) { v = `<span class="pill rose" style="font-size:15px;padding:6px 14px">🔴 MARKET BEARISH (${sc.toFixed(1)})</span>`; a = "Market mein selling pressure zyada hai — SHORT setups ya tight SL & chhota risk rakhein."; }
  else { v = `<span class="pill amber" style="font-size:15px;padding:6px 14px">🟡 MIXED / CHOPPY (${sgn(sc, 1)})</span>`; a = "Market range-bound hai — sirf Tier A setups aur AI APPROVE trades hi lein."; }
  $("pulse-verdict").innerHTML = v; setText("pulse-advice", a);
  const chips = Object.values(r.components || {}).map(c => `<span class="pill ${c.score >= 12 ? "green" : c.score <= -12 ? "rose" : "muted"}" title="${esc(c.detail)}">${esc(c.label)}: ${sgn(Math.round(c.score), 0)}</span>`);
  if (r.volatility && r.volatility.state && r.volatility.state !== "UNKNOWN") {
    const vc = r.volatility.state === "SQUEEZE" ? "amber" : r.volatility.state === "EXPANSION" ? "rose" : "cyan";
    chips.push(`<span class="pill ${vc}" title="${esc(r.volatility.note || "")}">VOL: ${esc(r.volatility.state)}</span>`);
  }
  const nf = r.macro?.next_fomc;
  if (r.macro?.fomc_blackout) chips.push(`<span class="pill rose">🚨 FOMC BLACKOUT</span>`);
  else if (nf && nf.hours_away != null && nf.hours_away <= 168) chips.push(`<span class="pill ${nf.imminent ? "rose" : "amber"}" title="${esc(nf.at_utc || "")}">FOMC in ${Math.max(0, Math.round(nf.hours_away))}h</span>`);
  $("pulse-chips").innerHTML = chips.join("");
  const pb = r.playbook;
  const pbHtml = pb ? `<div class="playbook-hd"><span class="playbook-title">🧭 ${esc(pb.headline)}</span><span class="pill amber">RISK: ${esc(pb.risk_mode)}</span></div><div class="playbook-action">${esc(pb.action)}</div>${(pb.warnings && pb.warnings.length) ? `<div class="playbook-warns">${pb.warnings.map(w => `<span class="pill rose">⚠ ${esc(w)}</span>`).join("")}</div>` : ""}` : "";
  ["pulse-playbook", "dp-playbook"].forEach(id => { const el = $(id); if (!el) return; if (pbHtml) { el.innerHTML = pbHtml; el.hidden = false; } else { el.hidden = true; } });
}

/* ---------------- Derivatives & liquidity (ESTIMATES) ---------------- */
async function loadDerivatives(force = false) {
  try {
    const d = await api(`/api/derivatives${force ? "?refresh=1" : ""}`); STATE.deriv = d; staleCheck(d, "Derivatives"); const s = d.summary || {};
    setText("d-avg-fr", `${sgn(s.avg_funding_pct || 0, 4)}%`); $("d-avg-fr").className = "kpi-val " + (s.avg_funding_pct > 0.015 ? "dn" : s.avg_funding_pct < -0.005 ? "up" : "cy");
    setText("d-tot-oi", s.total_oi_usd_m ? `$${fmt(s.total_oi_usd_m, 1)}M` : "—"); setText("d-up-cnt", s.upper_magnets ?? "—"); setText("d-dn-cnt", s.lower_magnets ?? "—");
    $("deriv-body").innerHTML = (d.rows || []).map(r => {
      const lsTxt = r.ls_ratio != null ? `${r.ls_ratio.toFixed(2)}` : "—";
      const tkTxt = r.taker_ratio != null ? `${r.taker_ratio.toFixed(2)}` : "—";
      const trapCls = r.trap_alert === "LONG TRAP RISK" ? "rose" : r.trap_alert === "SHORT SQUEEZE RISK" ? "green" : "muted";
      return `<tr><td>${symLink(r.symbol)}</td><td class="mono">${fmt(r.price)}</td>
      <td class="mono ${r.funding_pct > 0.02 ? "dn" : r.funding_pct < 0 ? "up" : ""}">${r.funding_pct != null ? `${sgn(r.funding_pct, 4)}% (${esc(r.funding_ann_pct)}%/y)` : "—"}</td>
      <td><span class="pill ${r.crowd === "LONGS CROWDED" ? "rose" : r.crowd === "SHORTS CROWDED" ? "green" : "muted"}">${esc(r.crowd)}</span></td><td class="mono cy">${r.oi_usd_m != null ? `$${fmt(r.oi_usd_m, 1)}M` : "—"}</td>
      <td class="mono" style="font-size:12px">L/S <b>${lsTxt}</b> · Tk <b>${tkTxt}</b></td>
      <td class="mono dn">${fmt(r.upper_near)} (+${esc(r.upper_dist_pct)}%) <span style="color:var(--dim)">/ ${fmt(r.upper_major)}</span></td><td class="mono up">${fmt(r.lower_near)} (-${esc(r.lower_dist_pct)}%) <span style="color:var(--dim)">/ ${fmt(r.lower_major)}</span></td>
      <td><span class="pill ${r.magnet === "UPPER MAGNET" ? "rose" : r.magnet === "LOWER MAGNET" ? "green" : "cyan"}" title="${esc(r.magnet_note || "Estimate")}">≈ ${esc(r.magnet)}</span></td>
      <td><span class="pill ${trapCls}">${esc(r.trap_alert || "CLEAN")}</span></td></tr>`;
    }).join("");
    updateCoinLiquidityBox(STATE.sym);
  } catch (e) { reportError("Derivatives", e); }
}
ACT.loadDerivatives = loadDerivatives;
function updateCoinLiquidityBox(sym) {
  setText("lm-sym", sym); const rows = STATE.deriv?.rows || [], r = rows.find(x => x.symbol === sym) || rows[0]; if (!r) return;
  setText("lm-magnet", `≈ ${r.magnet} — ${r.magnet_note} (estimate)`); setText("lm-upper", `${fmt(r.upper_near)} (+${r.upper_dist_pct}%)`); setText("lm-lower", `${fmt(r.lower_near)} (-${r.lower_dist_pct}%)`);
  setText("lm-fund", r.funding_pct != null ? `${sgn(r.funding_pct, 4)}%` : "—"); setText("lm-oi", r.oi_usd_m != null ? `$${fmt(r.oi_usd_m, 1)}M` : "—");
}

/* ---------------- AI War Room ---------------- */
ACT.openAi = el => { const s = el.dataset.sym; $("ai-sym").value = STATE.symbols.includes(s) ? s : "BTCUSDT"; switchTab("warroom"); runWarRoom(); };
ACT.openAiForCurrent = () => { $("ai-sym").value = STATE.symbols.includes(STATE.sym) ? STATE.sym : "BTCUSDT"; switchTab("warroom"); runWarRoom(); };
async function runWarRoom() {
  const sym = $("ai-sym").value, tf = $("ai-tf").value;
  await withBusy($("btn-run-ai"), "⏳ Agents Debating...", async () => {
    $("ai-output").innerHTML = `<div style="padding:40px;text-align:center;color:var(--accent)">6 institutional agents analyzing ${esc(sym)} (${esc(tf)})...</div>`;
    try {
      const d = await post("/api/agents", { symbol: sym, tf }), ag = d.agents || {}, rm = ag.risk_manager || {}, tr = ag.trader || {}, v = rm.verdict || "WAIT", vc = v === "APPROVE" ? "green" : v === "VETO" ? "rose" : "amber";
      const cards = [["1. Technical & SMC Analyst", "CHART", ag.technical_analyst || ""], ["2. Macro & Regime Analyst", "REGIME", ag.regime_analyst || ""], ["3. Bull Researcher", "BULL CASE", ag.bull_researcher || ""], ["4. Bear Researcher", "BEAR CASE", ag.bear_researcher || ""],
        ["5. Trader Execution Plan", tr.side || "WAIT", `Side: ${tr.side} · Size: ${tr.size_suggestion || "—"}\nEntry: ${fmt(tr.entry)} · SL: ${fmt(tr.sl)} · TP1: ${fmt(tr.tp1)} · TP2: ${fmt(tr.tp2)} (Stop Risk ${tr.risk_pct || 0}%)`],
        ["6. Risk Manager Verdict", v, `${rm.reason || ""}${rm.warnings && rm.warnings.length ? "\n\nWarnings:\n• " + rm.warnings.join("\n• ") : ""}`]];
      window._LAST_AI = { symbol: d.symbol, side: tr.side, entry: tr.entry, sl: tr.sl, tp1: tr.tp1, tp2: tr.tp2 };
      $("ai-output").innerHTML = `<div style="display:flex;align-items:center;justify-content:space-between;flex-wrap:wrap;gap:14px;padding:18px;border-radius:12px;background:var(--bg);border:1px solid var(--border-hi)"><div>
        <div style="font-size:12.5px;color:var(--muted);text-transform:uppercase;font-weight:700">${esc(d.symbol)} (${esc(d.tf)}) · Engine: ${esc(d.engine)}</div>
        <div style="font-size:24px;font-weight:800;margin-top:4px;display:flex;align-items:center;gap:12px"><span class="pill ${vc}" style="font-size:15px;padding:5px 15px">${esc(v)}</span><span class="mono">${esc(tr.side || "WAIT")} · Confidence ${esc(rm.confidence || 0)}/100</span></div></div>
        <div style="display:flex;align-items:center;gap:12px;flex-wrap:wrap"><div class="mono" style="font-size:14px">Entry <b class="cy">${fmt(tr.entry)}</b> · SL <b class="dn">${fmt(tr.sl)}</b> · TP1 <b class="up">${fmt(tr.tp1)}</b> · TP2 <b class="up">${fmt(tr.tp2)}</b></div>
        ${tr.sl ? `<button class="btn btn-sm btn-emerald" data-act="loadAiToTicket">🎯 Load into Trade Calculator</button>` : ""}</div></div>
        <div class="agent-grid">${cards.map(a => `<div class="agent-card"><div class="agent-hd"><b>${esc(a[0])}</b><span class="pill cyan">${esc(a[1])}</span></div><div class="agent-body" style="white-space:pre-wrap">${esc(a[2])}</div></div>`).join("")}</div>`;
    } catch (e) { $("ai-output").innerHTML = `<div style="color:var(--rose);padding:20px">Error: ${esc(e.message)}</div>`; reportError("War Room", e, true); }
  });
}
ACT.runWarRoom = runWarRoom;
ACT.loadAiToTicket = () => {
  const x = window._LAST_AI; if (!x || !x.sl) return;
  selectSymbol(x.symbol); STATE.ticketSide = x.side === "SHORT" ? "SHORT" : "LONG"; $("tt-long").classList.toggle("active", STATE.ticketSide === "LONG"); $("tt-short").classList.toggle("active", STATE.ticketSide === "SHORT");
  $("tt-entry").value = x.entry; $("tt-entry").dataset.sym = x.symbol; $("tt-sl").value = x.sl; $("tt-tp1").value = x.tp1; $("tt-tp2").value = x.tp2;
  switchTab("cmd"); ACT.switchDesk("calc"); ACT.setChartMode("quant"); recalcTicket(); toast("AI War Room levels loaded onto the chart and trade calculator.", "ok");
};

/* ---------------- Backtest ---------------- */
let BT_STATE = { sym: "BTCUSDT", tf: "1h", rows: [], idx: 0, mode: "eq" };
function inspectBacktestRow(idx) {
  const r = BT_STATE.rows[idx]; if (!r) return;
  BT_STATE.idx = idx;
  document.querySelectorAll("#bt-body tr").forEach((tr, i) => tr.classList.toggle("selected-row", i === idx));
  const curve = BT_STATE.mode === "dd" ? (r.drawdown_curve || [0]) : (r.equity_curve || [0]);
  const lbl = BT_STATE.mode === "dd" ? `${r.strategy} Drawdown R (${BT_STATE.sym} ${BT_STATE.tf})` : `${r.strategy} Equity R (${BT_STATE.sym} ${BT_STATE.tf})`;
  drawLineCurve("bt-curve", curve, lbl);
  const insp = $("bt-inspector"); if (!insp) return;
  insp.hidden = false;
  setText("bt-insp-title", `${r.strategy} · ${BT_STATE.sym} ${BT_STATE.tf}`);
  setText("bt-insp-meta", `In-Sample PF ${(r.ins_pf || 0).toFixed(2)} (${r.ins_n || 0}t) · Holdout PF ${r.holdout_pf.toFixed(2)} (${r.holdout_n}t) · Partial-TP (1.2R+BE) ${sgn(r.partial_tp_total_r ?? r.total_r)}R`);
  const trades = r.sample_trades || [];
  $("bt-trades-body").innerHTML = trades.length ? trades.map(t => `<tr><td><span class="pill ${sideCls(t.side)}">${esc(t.side)}</span></td><td class="mono">${fmt(t.entry)}</td><td class="mono dn">${fmt(t.stop)}</td><td class="mono up">${fmt(t.tp)}</td><td class="mono">${fmt(t.exit)}</td><td><span class="pill ${t.reason === "TP" ? "green" : t.reason === "SL" ? "rose" : "amber"}">${esc(t.reason)}</span></td><td class="mono ${cls(t.r)}">${sgn(t.r, 2)}R</td></tr>`).join("") : empty(7, "No closed trades in window.");
}
ACT.inspectBacktestRow = (el) => inspectBacktestRow(Number(el.dataset.idx || 0));
ACT.toggleBtCurve = (mode) => { BT_STATE.mode = mode === "dd" ? "dd" : "eq"; inspectBacktestRow(BT_STATE.idx); };

async function runBacktest() {
  const sym = $("bt-sym").value, tf = $("bt-tf").value;
  await withBusy($("btn-run-bt"), "⏳ Backtesting...", async () => {
    try {
      const d = await post("/api/backtest", { symbol: sym, tf }), rows = d.results || [];
      BT_STATE = { sym, tf, rows, idx: 0, mode: "eq" };
      $("bt-body").innerHTML = rows.map((r, i) => `<tr class="bt-row-click" data-act="inspectBacktestRow" data-idx="${i}"><td class="mono cy">${esc(r.strategy)}</td><td><span class="pill ${originCls(r.origin)}">${esc(r.origin)}</span></td><td><span class="pill ${r.passed ? "green" : "rose"}" title="${esc((r.reasons || []).join("; "))}">${r.passed ? "PASS" : "FAIL"}</span></td><td class="mono">${r.n}</td><td class="mono">${(r.win_rate * 100).toFixed(1)}%</td><td class="mono">${(r.wilson * 100).toFixed(1)}%</td><td class="mono">${r.pf.toFixed(2)}</td><td class="mono ${cls(r.total_r)}">${sgn(r.total_r)}R</td><td class="mono ${cls(r.partial_tp_total_r ?? r.total_r)}">${sgn(r.partial_tp_total_r ?? r.total_r)}R</td><td class="mono dn">-${r.max_dd_r.toFixed(1)}R</td><td class="mono">${(r.sharpe_r ?? 0).toFixed(2)}</td><td class="mono">${r.holdout_pf.toFixed(2)} (${r.holdout_n})</td></tr>`).join("");
      if (rows.length) inspectBacktestRow(0);
      toast(`Backtested ${rows.length} strategies on ${d.bars_tested} bars`, "ok");
    } catch (e) { reportError("Backtest", e); }
  });
}
ACT.runBacktest = runBacktest;

/* ---------------- Portfolio / analytics ---------------- */
async function loadAnalytics() {
  try {
    if (NL.cloud && $("pf-scope")) { $("pf-scope").value = "engine"; $("pf-scope").disabled = true; }
    const scope = $("pf-scope") ? $("pf-scope").value : "engine";
    const d = await api("/api/analytics?scope=" + encodeURIComponent(scope)), n = d.total_trades;
    const k = (l, v, sub, c = "") => `<div class="kpi"><div class="kpi-lbl">${l}</div><div class="kpi-val ${c}">${v}</div><div class="kpi-sub">${sub}</div></div>`;
    const pf = d.pf_infinite ? "∞" : d.profit_factor != null ? d.profit_factor.toFixed(2) : "—";
    $("pf-kpis").innerHTML = [
      k("Closed trades", n, `${d.open_trades} open · ${d.executed} demo-executed`),
      k("Win rate", d.win_rate != null ? (d.win_rate * 100).toFixed(1) + "%" : "—", d.win_rate_wilson != null ? `95% lower bound ${(d.win_rate_wilson * 100).toFixed(1)}%` : "needs trades", "cy"),
      k("Expectancy", `${sgn(d.expectancy_r)}R`, "average R per trade", cls(d.expectancy_r)), k("Profit factor", pf, `avg win ${sgn(d.avg_win_r)}R · avg loss ${sgn(d.avg_loss_r)}R`),
      k("Max drawdown", `-${d.max_drawdown_r.toFixed(2)}R`, `current -${d.current_drawdown_r.toFixed(2)}R`, "dn"), k("R-Sharpe", d.r_sharpe != null ? d.r_sharpe.toFixed(2) : "—", "per trade, not annualised"),
      k("Streaks", `${d.max_win_streak}W / ${d.max_loss_streak}L`, `current ${d.current_streak > 0 ? "+" : ""}${d.current_streak}`), k("Avg hold", d.avg_hold_h != null ? d.avg_hold_h.toFixed(1) + "h" : "—", `best ${sgn(d.best_r)}R · worst ${sgn(d.worst_r)}R`)].join("");
    setText("an-summary", `${n} closed trades · ${d.wins}W / ${d.losses}L · Total ${sgn(d.total_r)}R · Max DD -${d.max_drawdown_r}R`);
    const pts = (d.equity_curve || []).map(x => x.cum_r); drawLineCurve("port-curve", pts.length ? pts : [0], "Forward Cumulative R");
    $("an-coins").innerHTML = (d.by_symbol || []).length ? d.by_symbol.map(c => `<tr><td class="mono cy">${esc(c.symbol)}</td><td class="mono">${c.trades}</td><td class="mono">${(c.win_rate * 100).toFixed(0)}%</td><td class="mono ${cls(c.total_r)}">${sgn(c.total_r)}R</td></tr>`).join("") : empty(4, "No closed trades yet.");
    $("an-strats").innerHTML = (d.by_strategy || []).length ? d.by_strategy.map(c => `<tr><td class="mono cy">${esc(c.strategy)}</td><td class="mono">${c.trades}</td><td class="mono">${(c.win_rate * 100).toFixed(0)}%</td><td class="mono ${cls(c.avg_r)}">${sgn(c.avg_r)}R</td><td class="mono ${cls(c.total_r)}">${sgn(c.total_r)}R</td></tr>`).join("") : empty(5, "No closed trades yet.");
    const o = d.outcomes || {}, side = d.by_side || [];
    $("an-mix").innerHTML = n ? `<div style="display:flex;gap:8px;flex-wrap:wrap;margin-bottom:12px">${["TP", "SL", "EXPIRED", "OTHER"].map(x => `<span class="pill ${x === "TP" ? "green" : x === "SL" ? "rose" : "muted"}">${x} ${o[x] || 0}</span>`).join("")}</div>
      ${side.map(s => `<div class="rk-cell" style="margin-bottom:8px"><span>${esc(s.side)}</span><b>${s.trades} trades · ${(s.win_rate * 100).toFixed(0)}% win · <span class="${cls(s.total_r)}">${sgn(s.total_r)}R</span></b></div>`).join("")}` : `<div class="empty">No closed trades yet.</div>`;
  } catch (e) { reportError("Analytics", e); }
}
ACT.loadAnalytics = loadAnalytics;

/* ---------------- Trade calculator (instant, local) + Risk Desk (authoritative, server) ---------------- */
function sizeLocal(p) {                                  // mirrors analytics.position_size() in Python
  const m = NL.meta || {}, fee = m.fee_bps ?? 4, slip = m.slippage_bps ?? 2, mmr = 0.005;
  const { equity, riskPct, entry, stop, tp, leverage } = p;
  if (!(equity > 0 && entry > 0 && stop > 0 && riskPct > 0 && leverage >= 1) || stop === entry) return null;
  const side = stop < entry ? "LONG" : "SHORT", dist = Math.abs(entry - stop), cost = entry * 2 * (fee + slip) / 1e4, lossU = dist + cost;
  if (tp && ((side === "LONG" && tp <= entry) || (side === "SHORT" && tp >= entry))) return null;
  let qty = equity * riskPct / 100 / lossU; const capped = [], capQ = equity * leverage / entry;
  if (qty > capQ) { qty = capQ; capped.push("leverage"); }
  const notional = qty * entry, actual = qty * lossU, liq = side === "LONG" ? entry * (1 - 1 / leverage + mmr) : entry * (1 + 1 / leverage - mmr), liqDist = Math.abs(entry - liq), warnings = [];
  if (capped.length) warnings.push(`Size reduced by leverage cap: actual risk ${(actual / equity * 100).toFixed(2)}% of equity.`);
  const ratio = dist / liqDist; if (ratio >= 1) warnings.push("STOP IS BEYOND THE ESTIMATED LIQUIDATION PRICE: you would be liquidated before the stop. Lower leverage."); else if (ratio >= 0.6) warnings.push(`Stop is ${(ratio * 100).toFixed(0)}% of the way to estimated liquidation.`);
  const out = { side, qty, notional, margin: notional / leverage, risk_amount: actual, risk_pct_actual: actual / equity * 100, round_trip_cost: cost * qty, liq_price_est: liq, liq_distance_pct: liqDist / entry * 100,
    stop_distance_pct: dist / entry * 100, capped_by: capped, warnings, rr: null, rr_net: null, reward_amount: null, breakeven_win_rate: null };
  if (tp) { const g = Math.abs(tp - entry), net = (g - cost) / lossU; out.rr = g / dist; out.rr_net = net; out.reward_amount = qty * (g - cost); out.breakeven_win_rate = net > 0 ? 100 / (1 + net) : null; if (net < 1) warnings.push(`Net reward:risk is only ${net.toFixed(2)} after costs.`); }
  return out;
}
function setTicketSide(side) { STATE.ticketSide = side; $("tt-long").classList.toggle("active", side === "LONG"); $("tt-short").classList.toggle("active", side === "SHORT"); autoFillAtr(); }
ACT.setTicketSide = setTicketSide;
function autoFillAtr() {
  const px = STATE.lastPrice || 100, atr = STATE.lastAtr || px * 0.012, m = STATE.ticketSide === "LONG" ? 1 : -1;
  $("tt-entry").value = Number(px.toPrecision(6)); $("tt-entry").dataset.sym = STATE.sym; $("tt-sl").value = Number((px - m * 1.5 * atr).toPrecision(6));
  $("tt-tp1").value = Number((px + m * 2.0 * atr).toPrecision(6)); $("tt-tp2").value = Number((px + m * 3.5 * atr).toPrecision(6)); recalcTicket();
}
ACT.autoFillAtr = autoFillAtr;
function recalcTicket() {
  const r = sizeLocal({ equity: num($("tt-eq").value), riskPct: num($("tt-risk").value), entry: num($("tt-entry").value), stop: num($("tt-sl").value), tp: num($("tt-tp2").value), leverage: Math.max(1, num($("tt-lev").value) || 1) });
  STATE.ticketCalc = r;
  if (!r) { ["cs-pos", "cs-mgn", "cs-rsk", "cs-rew", "cs-qty", "cs-liq"].forEach(id => setText(id, "—")); }
  else {
    setText("cs-pos", `$${fmt(r.notional, 0)}`); setText("cs-mgn", `$${fmt(r.margin, 0)}`); setText("cs-rsk", `-$${fmt(r.risk_amount, 2)}`);
    setText("cs-rew", r.reward_amount != null ? `+$${fmt(r.reward_amount, 2)} (1:${r.rr.toFixed(2)})` : "—"); setText("cs-qty", `${fmt(r.qty, 4)} ${STATE.sym.replace("USDT", "")}`); setText("cs-liq", `${fmt(r.liq_price_est)} (est.)`);
  }
  if (STATE.chartMode === "quant") drawChart();
}
ACT.recalcTicket = recalcTicket;
ACT.postTicketDiscord = async () => {
  if (NL.cloud) {
    await ACT.trackTicket();
    const sym = STATE.sym, side = STATE.ticketSide, e = $("tt-entry").value, sl = $("tt-sl").value, tp1 = $("tt-tp1").value, tp2 = $("tt-tp2").value;
    const msg = `🎯 **${side} ${sym}** (Future Admiral)\nEntry: \`${e}\` | SL: \`${sl}\` | TP1: \`${tp1}\` | TP2: \`${tp2}\``;
    try { await navigator.clipboard.writeText(msg); toast("✅ Trade tracked! Discord message copied to clipboard (paste in Discord).", "ok"); }
    catch (_) { toast("✅ Trade tracked in Active Open Signals!", "ok"); }
    return;
  }
  const r = STATE.ticketCalc; if (!r) { toast("Enter valid entry / stop levels first.", "warn"); return; }
  const res = await post("/api/signal/discord", { symbol: STATE.sym, side: STATE.ticketSide, entry: num($("tt-entry").value), sl: num($("tt-sl").value), tp1: num($("tt-tp1").value), tp2: num($("tt-tp2").value), rr: r.rr || 0, risk_usd: r.risk_amount.toFixed(2), pos_usd: r.notional.toFixed(0), leverage: num($("tt-lev").value) || 1 });
  toast(res.ok ? "Trade setup posted to Discord." : (res.detail || "Discord post failed"), res.ok ? "ok" : "err");
};

function renderRisk(r) {
  if (!r) return `<div class="empty">Enter a valid entry and stop (take-profit must be on the profit side).</div>`;
  const c = (l, v, k = "") => `<div class="rk-cell"><span>${l}</span><b class="${k}">${v}</b></div>`;
  return `<div class="rk-grid">${c("Side", esc(r.side), r.side === "LONG" ? "up" : "dn")}${c("Quantity", fmt(r.qty, 4))}${c("Position (notional)", "$" + fmt(r.notional, 2))}${c("Margin required", `$${fmt(r.margin, 2)}`)}
    ${c("Risk at stop (incl. costs)", `-$${fmt(r.risk_amount, 2)} (${r.risk_pct_actual.toFixed(2)}%)`, "dn")}${c("Round-trip cost", "$" + fmt(r.round_trip_cost, 2))}${c("Est. liquidation", `${fmt(r.liq_price_est)} (${r.liq_distance_pct.toFixed(1)}% away)`, "warn")}${c("Stop distance", r.stop_distance_pct.toFixed(2) + "%")}
    ${r.rr != null ? c("Reward (net)", `+$${fmt(r.reward_amount, 2)}`, "up") + c("R:R gross / net", `${r.rr.toFixed(2)} / ${r.rr_net.toFixed(2)}`) + c("Break-even win rate", r.breakeven_win_rate != null ? r.breakeven_win_rate.toFixed(1) + "%" : "n/a") : ""}</div>
    ${(r.warnings || []).map(w => `<div class="rk-warn ${/BEYOND|liquidat/i.test(w) ? "bad" : ""}">${esc(w)}</div>`).join("")}
    <div style="font-size:11.5px;color:var(--dim);margin-top:10px">Liquidation is an isolated-margin estimate (ignores funding and exchange tiers). Always verify on your exchange.</div>`;
}
let _riskTimer;
function calcRisk() {
  clearTimeout(_riskTimer);
  _riskTimer = setTimeout(async () => {
    const body = { equity: num($("rk-equity").value), risk_pct: num($("rk-risk").value), leverage: num($("rk-lev").value), entry: num($("rk-entry").value), stop: num($("rk-stop").value), tp: num($("rk-tp").value), apply_exec_caps: $("rk-caps").checked };
    if (!body.entry || !body.stop) { $("rk-out").innerHTML = `<div class="empty">Enter entry and stop to see the size.</div>`; return; }
    try {
      const r = NL.cloud ? sizeLocal({ equity: body.equity, riskPct: body.risk_pct, entry: body.entry, stop: body.stop, tp: body.tp, leverage: body.leverage || 1 }) : await post("/api/risk", body);
      $("rk-out").innerHTML = renderRisk(r);
    } catch (e) { $("rk-out").innerHTML = `<div class="rk-warn bad">${esc(e.message)}</div>`; }
  }, 150);
}
ACT.calcRisk = calcRisk;
function populateRiskSignals() {
  const sel = $("rk-load"); if (!sel) return; const open = STATE.overview?.signals?.open || [];
  sel.innerHTML = `<option value="">Load from an open signal…</option>` + open.map((o, i) => `<option value="${i}">${esc(o.symbol)} ${esc(o.side)} @ ${fmt(o.entry)}</option>`).join("");
}
ACT.loadRiskFromSignal = el => {
  const o = (STATE.overview?.signals?.open || [])[Number(el.value)]; if (!o) return;
  $("rk-entry").value = o.entry; $("rk-stop").value = o.stop; $("rk-tp").value = o.tp; calcRisk();
};

/* ---------------- correlation matrix ---------------- */
async function loadCorrelation(force = false) {
  const tf = $("cr-tf").value;
  try {
    const d = await api(`/api/correlation?tf=${encodeURIComponent(tf)}${force ? "&refresh=1" : ""}`); staleCheck(d, "Correlation");
    const s = d.symbols || []; if (!s.length) { $("cr-grid").innerHTML = `<div class="empty">Not enough overlapping candle history.</div>`; return; }
    const cell = v => { const a = Math.min(1, Math.abs(v)); return v >= 0 ? `rgba(244,63,94,${(a * 0.9).toFixed(2)})` : `rgba(14,165,233,${(a * 0.8).toFixed(2)})`; };
    const short = x => esc(x.replace("USDT", ""));
    $("cr-grid").innerHTML = `<table class="corr-t" data-nosort><thead><tr><th></th>${s.map(x => `<th>${short(x)}</th>`).join("")}</tr></thead><tbody>${d.matrix.map((row, i) => `<tr><th>${short(s[i])}</th>${row.map((v, j) => `<td style="background:${i === j ? "var(--panel2)" : cell(v)}" title="${esc(s[i])} / ${esc(s[j])}: ${v}">${i === j ? "·" : Math.round(v * 100)}</td>`).join("")}</tr>`).join("")}</tbody></table>`;
    $("cr-pairs").innerHTML = (d.pairs || []).length ? `<span style="color:var(--muted);font-size:12.5px;margin-right:6px">Highly correlated (≥0.80):</span>` + d.pairs.map(p => `<span class="pill amber">${short(p.a)}/${short(p.b)} ${p.corr.toFixed(2)}</span>`).join("") : `<span style="color:var(--muted);font-size:12.5px">No pair above 0.80 right now.</span>`;
    const warns = []; if (d.warning) warns.push(d.warning);
    (d.open_risk || []).forEach(o => warns.push(`Open ${o.side} positions ${o.a.replace("USDT", "")} and ${o.b.replace("USDT", "")} are ${o.corr.toFixed(2)} correlated: they behave like one bet.`));
    $("cr-warn").innerHTML = warns.map(w => `<div class="rk-warn">${esc(w)}</div>`).join("") + `<div style="font-size:12px;color:var(--dim);margin:6px 0">${d.lookback} returns on ${esc(d.tf)} candles · average correlation ${d.avg_correlation ?? "—"}</div>`;
  } catch (e) { $("cr-grid").innerHTML = `<div class="empty">${esc(e.message)}</div>`; reportError("Correlation", e, true); }
}
ACT.loadCorrelation = (force) => loadCorrelation(force === true);

/* ---------------- actions: scan / briefing / settings / checks ---------------- */
ACT.triggerScan = async (forceRank) => {
  const b = forceRank ? $("btn-rerank") : $("btn-scan");
  await withBusy(b, "⏳ Working...", async () => {
    toast(forceRank ? "Running full re-rank…" : "Scanning markets…");
    const r = await post("/api/scan", { force_rank: !!forceRank, dry_run: false }, { timeout: 300000 });
    if (r.status === "busy" || r.status === "error") toast(r.error || "Scan did not run.", "warn"); else toast(`Scan complete: ${r.signals || 0} new signals`, "ok");
    loadOverview();
  });
};
ACT.sendBriefing = async () => { const r = await post("/api/briefing/discord", {}); toast(r.ok ? "Market briefing sent to Discord." : (r.detail || "Discord failed"), r.ok ? "ok" : "err"); };
function hydrateSettings() {
  hydrateCloudRemote();
  const d = STATE.overview; if (!d) return;
  Object.entries(d.env_status || {}).forEach(([k, v]) => { const el = $("st-" + k); if (el) { const ok = v === "set" || v === "enabled"; el.textContent = ok ? "CONFIGURED" : "NOT SET"; el.className = "pill " + (ok ? "green" : "muted"); } });
  Object.entries(d.env_hints || {}).forEach(([k, v]) => { const el = $("in-" + k); if (el && v) el.placeholder = v + "  (leave blank to keep)"; });
  if ($("in-EXECUTE")) $("in-EXECUTE").checked = d.env_status?.EXECUTE === "enabled";
}
ACT.saveSettings = async () => {
  if ($("in-EXECUTE").checked && !confirm("Enable Binance DEMO order execution? Demo-environment orders will be placed automatically on every scan.")) return;
  const keys = ["DISCORD_WEBHOOK_URL", "CRYPTOETF_API_KEY", "OPENROUTER_API_KEY", "GOOGLE_API_KEY", "OPENAI_API_KEY", "BINANCE_API_KEY", "BINANCE_API_SECRET"], payload = { EXECUTE: $("in-EXECUTE").checked };
  keys.forEach(k => { payload[k] = $("in-" + k).value.trim(); });
  const r = await post("/api/settings", payload); keys.forEach(k => { $("in-" + k).value = ""; });
  toast(r.updated.length ? `Saved and applied: ${r.updated.join(", ")}` : "No changes to save.", "ok"); await loadOverview(); hydrateSettings();
};
ACT.checkConnections = async (ping) => {
  $("conn-results").innerHTML = `<div style="color:var(--accent)">Testing live connections...</div>`;
  try {
    const d = await post("/api/check", { discord: !!ping });
    $("conn-results").innerHTML = `<div style="display:grid;grid-template-columns:repeat(auto-fit,minmax(250px,1fr));gap:12px">` + Object.entries(d).map(([k, v]) => `<div style="padding:13px;border-radius:10px;background:var(--bg);border:1px solid ${v.ok ? "rgba(16,185,129,.45)" : "rgba(244,63,94,.45)"}"><div style="display:flex;justify-content:space-between;margin-bottom:5px"><b style="text-transform:uppercase;font-size:12px">${esc(k.replace(/_/g, " "))}</b><span class="pill ${v.ok ? "green" : "rose"}">${v.ok ? "OK" : "CHECK"}</span></div><div style="font-size:13px;color:var(--muted)">${esc(v.detail)}</div></div>`).join("") + `</div>`;
  } catch (e) { $("conn-results").innerHTML = `<div style="color:var(--rose)">Error: ${esc(e.message)}</div>`; }
};

/* ---------------- System & Security ---------------- */
async function loadSystem() {
  try {
    const [st, au] = await Promise.all([api("/api/status"), api("/api/audit").catch(() => ({ entries: [] }))]);
    if (st.cloud) {
      $("sy-kpis").innerHTML = `<div class="kpi"><div class="kpi-lbl">Mode</div><div class="kpi-val cy">CLOUD</div><div class="kpi-sub">static snapshot · read-only</div></div><div class="kpi"><div class="kpi-lbl">Snapshot built</div><div class="kpi-val">${esc(ago(st.built_at))}</div><div class="kpi-sub">${esc(st.built_at || "")}</div></div>`;
      $("sy-providers").innerHTML = empty(3, "Provider status is only available on a running terminal."); $("sy-integr").innerHTML = Object.keys(st.errors || {}).length ? Object.entries(st.errors).map(([k, v]) => `<div class="rk-warn">${esc(k)}: ${esc(v)}</div>`).join("") : `<div class="empty">All snapshot sections built successfully.</div>`;
      $("sy-audit").innerHTML = empty(5, "No audit log in cloud mode."); setText("nb-sys", "☁"); return;
    }
    const k = (l, v, sub, c = "") => `<div class="kpi"><div class="kpi-lbl">${l}</div><div class="kpi-val ${c}">${v}</div><div class="kpi-sub">${sub}</div></div>`, up = st.uptime_s;
    $("sy-kpis").innerHTML = [k("Version", esc(st.version), `Python ${esc(st.python)} · ${esc(st.platform)}`, "cy"), k("Mode", esc(st.mode), st.readonly ? "read-only" : "full access"), k("Uptime", up > 3600 ? (up / 3600).toFixed(1) + "h" : Math.round(up / 60) + "m", st.scan_busy ? "scan running" : "idle"),
      k("Access control", st.auth_required ? "TOKEN" : "LOCAL", st.auth_required ? "access key required" : "loopback only", st.auth_required ? "up" : "warn"), k("Cache", `${st.cache.hits}/${st.cache.misses}`, `hits/misses · ${st.cache.stale_served} stale served`)].join("");
    const cool = st.provider_health?.cooldowns || {}, provs = STATE.overview?.config?.universe?.data_providers || Object.keys(cool), active = STATE.overview?.active_provider;
    $("sy-providers").innerHTML = provs.map(p => { const c = cool[p]; return `<tr><td class="mono">${esc(p)}</td><td><span class="pill ${c ? "amber" : p === active ? "green" : "muted"}">${c ? "COOLING " + c + "s" : p === active ? "ACTIVE" : "STANDBY"}</span></td><td style="color:var(--muted);font-size:12.5px">${c ? "Temporarily skipped after errors" : "Healthy"}</td></tr>`; }).join("") || empty(3, "No provider data.");
    const i = st.integrations, row = (l, ok, note) => `<div style="display:flex;justify-content:space-between;padding:8px 0;border-bottom:1px solid var(--border)"><span>${l}</span><span class="pill ${ok ? "green" : "muted"}">${note}</span></div>`;
    $("sy-integr").innerHTML = row("Discord webhook", i.discord, i.discord ? "CONFIGURED" : "NOT SET") + row("Binance demo keys", i.binance_demo_keys, i.binance_demo_keys ? "CONFIGURED" : "NOT SET") + row("Order execution (demo)", !i.execution_enabled, i.execution_enabled ? "ENABLED" : "DISABLED · safe")
      + row("LLM provider", i.llm, i.llm ? "ACTIVE" : "QUANT ENGINE") + row("ETF API key", i.cryptoetf, i.cryptoetf ? "ACTIVE" : "PUBLIC FALLBACK") + (st.last_scan ? `<div style="font-size:12.5px;color:var(--muted);margin-top:10px">Last scan: ${esc(st.last_scan.at || "—")} · ${esc(st.last_scan.signals ?? 0)} signals</div>` : "");
    $("sy-audit").innerHTML = (au.entries || []).length ? au.entries.map(e => `<tr><td class="mono">${esc(e.ts)}</td><td class="mono cy">${esc(e.action)}</td><td><span class="pill ${e.ok ? "green" : "rose"}">${e.ok ? "OK" : "FAILED"}</span></td><td class="mono" style="font-size:12px">${esc(e.client)}</td><td style="color:var(--muted);font-size:12.5px;white-space:normal">${esc(e.detail)}</td></tr>`).join("") : empty(5, "No actions recorded yet.");
    setText("nb-sys", st.auth_required ? "🔒" : "OK");
  } catch (e) { reportError("System", e); }
}
ACT.loadSystem = loadSystem;
ACT.runSelfTest = async (el) => withBusy(el, "⏳ Testing…", async () => {
  const r = await post("/api/selftest", {}, { timeout: 300000 });
  toast(r.status === "ok" ? `Self-test passed: ${r.run.tested ?? r.run.combos ?? "all"} combinations evaluated on synthetic data (real state untouched).` : (r.error || "Self-test did not run."), r.status === "ok" ? "ok" : "warn");
});

/* ---------------- Trade ideas, each with its evidence ---------------- */
const isManualRec = o => !!(o.manual || /^(MANUAL|CLOUD)\|/.test(o.key || "") || o.strategy === "desk_manual");
const pc0 = x => (Number(x) * 100).toFixed(0) + "%";
function evidenceFor(it) {
  const acc = STATE.accuracy, min = (acc && acc.min_sample) || 20;
  if (it.kind === "engine") {
    const live = acc && (acc.engine || []).find(r => r.strategy === it.strategy);
    const liveTxt = live && live.n ? ` Live so far: ${live.wins}/${live.n} closed (${live.n < min ? "too few to judge" : "90% CI " + pc0(live.ci_low) + " to " + pc0(live.ci_high)}).` : " No live results for this strategy yet.";
    return `<b>Backtested:</b> ${pc0(it.win_rate)} win over ${Number(it.trades) || 0} trades (95% lower bound ${pc0(it.wilson)}).${liveTxt}`;
  }
  const t = acc && (acc.ideas || []).find(r => r.tier === it.tier), base = `<b>Not backtested.</b> The ${esc(it.quality)}/100 quality score is a heuristic.`;
  if (!t || !t.n) return base + ` Tier ${esc(it.tier)} has no closed live results yet.`;
  return base + ` Tier ${esc(it.tier)} so far: ${t.wins}/${t.n} won` + (t.n < min ? ` (only ${t.n}; ${min} needed to judge).` : ` (${pc0(t.win_rate)}, 90% CI ${pc0(t.ci_low)} to ${pc0(t.ci_high)}, break-even ${pc0(acc.breakeven_win_rate)}).`);
}
function renderActionableStrip() {
  const host = $("actionable-strip"); if (!host) return;
  const open = ((STATE.overview && STATE.overview.signals && STATE.overview.signals.open) || []).filter(o => !isManualRec(o));
  const scr = (STATE.radar && STATE.radar.screener) || [], items = [];
  open.slice(0, 3).forEach(o => items.push({ kind: "engine", symbol: o.symbol, side: o.side, entry: o.entry, sl: o.stop, tp1: o.tp, tp2: o.tp, tag: "ENGINE SIGNAL",
    reason: `${o.tf || "1h"} · ${o.strategy}`, strategy: o.strategy, win_rate: o.win_rate, wilson: o.wilson, trades: o.trades }));
  if (items.length < 3) scr.filter(x => (x.tier === "A" || x.tier === "B") && x.side !== "NEUTRAL" && x.sl).forEach(x => {
    if (items.length < 3 && !items.some(i => i.symbol === x.symbol)) items.push({ kind: "idea", symbol: x.symbol, side: x.side, entry: x.price, sl: x.sl, tp1: x.tp1, tp2: x.tp2, tier: x.tier, quality: x.quality,
      tag: `IDEA · TIER ${x.tier}`, reason: (x.triggers && x.triggers.length) ? `Trigger: ${x.triggers.slice(0, 2).join(", ")}` : `Volume ${x.vol_ratio}x · RSI ${x.rsi}` });
  });
  window._ACT_ITEMS = items;
  setText("act-count", items.length ? `${items.length} idea${items.length > 1 ? "s" : ""}` : "NONE");
  if (!items.length) {
    host.innerHTML = `<div style="display:flex;align-items:center;justify-content:space-between;flex-wrap:wrap;gap:10px;padding:8px 4px"><div><span class="pill amber">🟡 NO IDEA PASSES THE FILTERS RIGHT NOW</span>
      <span style="margin-left:10px;color:var(--muted);font-size:13.5px">That is normal. Not trading is a position; the engine waits for quality. Browse the Watchlist Desk meanwhile.</span></div>
      <button class="btn btn-sm" data-act="switchTab('watchlist')">📋 Open Watchlist</button></div>`;
    return;
  }
  host.innerHTML = `<div class="act-grid">` + items.map((it, idx) => `
    <div class="act-card ${it.side === "LONG" ? "long" : "short"}">
      <div class="act-hd"><div style="display:flex;align-items:center;gap:8px"><span class="pill ${it.side === "LONG" ? "green" : "rose"}" style="font-size:12.5px">${it.side === "LONG" ? "🟢 LONG idea" : "🔴 SHORT idea"}</span>${symLink(it.symbol)}</div><span class="pill ${it.kind === "engine" ? "cyan" : "amber"}">${esc(it.tag)}</span></div>
      <div style="font-size:12.5px;color:var(--muted)">${esc(it.reason)}</div>
      <div class="act-ev">${evidenceFor(it)}</div>
      <div class="act-lvls"><div><span>Entry</span><b class="cy">${fmt(it.entry)}</b></div><div><span>Stop Loss</span><b class="dn">${fmt(it.sl)}</b></div><div><span>TP 1 (1R)</span><b class="up">${fmt(it.tp1)}</b></div><div><span>TP 2 (2R)</span><b class="up">${fmt(it.tp2)}</b></div></div>
      <div style="display:flex;gap:8px"><button class="btn btn-sm btn-emerald" style="flex:1;justify-content:center" data-act="loadActToCalc" data-i="${idx}">🎯 Size it in the calculator</button>
        <button class="btn btn-sm btn-purple" data-act="openAiSym" data-sym="${esc(it.symbol)}">🤖 AI Check</button></div>
    </div>`).join("") + `</div>`;
}
ACT.openAiSym = el => ACT.openAi(el);                       // was referenced by the strip but never defined: the button did nothing
ACT.dismissOnboard = () => { pref("onboard", "0"); const ob = $("onboard"); if (ob) ob.hidden = true; };
ACT.loadActToCalc = el => {
  const it = (window._ACT_ITEMS || [])[Number(el.dataset.i)]; if (!it) return;
  selectSymbol(it.symbol); STATE.ticketSide = it.side === "SHORT" ? "SHORT" : "LONG";
  $("tt-long").classList.toggle("active", STATE.ticketSide === "LONG"); $("tt-short").classList.toggle("active", STATE.ticketSide === "SHORT");
  $("tt-entry").value = it.entry; $("tt-entry").dataset.sym = it.symbol; $("tt-sl").value = it.sl; $("tt-tp1").value = it.tp1; $("tt-tp2").value = it.tp2;
  ACT.switchDesk("calc"); recalcTicket(); toast(`${it.symbol} ${it.side} levels loaded in the trade calculator.`, "ok");
};

/* ---------------- Accuracy Lab ---------------- */
async function loadAccuracy() {
  try { STATE.accuracy = await api("/api/accuracy"); renderAccuracy(STATE.accuracy); renderActionableStrip(); }
  catch (e) {
    const waiting = /not in the latest snapshot/.test(e.message), msg = waiting ? "The next cloud scan will publish accuracy data (within about 30 minutes)." : e.message;
    ["acc-engine", "acc-ideas"].forEach(id => { if ($(id)) $(id).innerHTML = empty(8, esc(msg)); });
    if ($("acc-kpis")) $("acc-kpis").innerHTML = ""; if ($("acc-notes")) $("acc-notes").textContent = waiting ? "Waiting for the first cloud snapshot that includes accuracy data." : "";
    if (!waiting) reportError("Accuracy", e, true);
  }
}
ACT.loadAccuracy = loadAccuracy;
const VERDICT = { collecting: ["muted", "COLLECTING DATA"], above: ["green", "ABOVE BREAK-EVEN"], below: ["rose", "BELOW BREAK-EVEN"], inconclusive: ["amber", "INCONCLUSIVE"] };
const VS_BT = { above: ["green", "better"], below: ["rose", "worse"], consistent: ["cyan", "consistent"], "n/a": ["muted", "n/a"] };
function ciBar(r, be) {
  if (!r.n) return `<span style="color:var(--dim)">no closed trades</span>`;
  const lo = r.ci_low * 100, hi = r.ci_high * 100, p = (r.win_rate || 0) * 100;
  return `<div class="ci" title="Win rate ${p.toFixed(0)}%, 90% interval ${lo.toFixed(0)}% to ${hi.toFixed(0)}%, break-even ${(be * 100).toFixed(0)}%"><span class="ci-range" style="left:${lo.toFixed(1)}%;width:${Math.max(1, hi - lo).toFixed(1)}%"></span><i class="ci-be" style="left:${(be * 100).toFixed(1)}%"></i><b class="ci-pt" style="left:${p.toFixed(1)}%"></b></div>`;
}
function renderAccuracy(d) {
  const be = d.breakeven_win_rate, o = d.engine_overall, k = (l, v, sub, c = "") => `<div class="kpi"><div class="kpi-lbl">${l}</div><div class="kpi-val ${c}">${v}</div><div class="kpi-sub">${sub}</div></div>`;
  $("acc-notes").innerHTML = (d.synthetic ? `<div class="rk-warn">DEMO DATA: these closed trades are synthetic, generated only to preview this screen.</div>` : "") + d.notes.map(n => `<div style="font-size:13px;color:var(--muted);margin:3px 0">• ${esc(n)}</div>`).join("");
  const v = VERDICT[o.verdict] || VERDICT.collecting;
  $("acc-kpis").innerHTML = [k("Engine closed trades", o.n, `${d.engine_open} open now`), k("Live win rate", o.win_rate == null ? "—" : pc0(o.win_rate), o.n ? `90% CI ${pc0(o.ci_low)} to ${pc0(o.ci_high)}` : "no closed trades yet", "cy"),
    k("Break-even win rate", pc0(be), `${d.rr}R target, ${(d.cost_r * 100).toFixed(0)}% of risk lost to costs`, "warn"), k("Live expectancy", `${sgn(o.avg_r)}R`, `total ${sgn(o.total_r)}R`, cls(o.avg_r)),
    k("Verdict", `<span class="pill ${v[0]}">${v[1]}</span>`, o.n < d.min_sample ? `need ${d.min_sample - o.n} more closed trades` : "90% interval vs break-even")].join("");
  const row = r => { const vd = VERDICT[r.verdict] || VERDICT.collecting, bt = VS_BT[r.vs_backtest] || VS_BT["n/a"];
    return `<tr><td class="mono cy">${esc(r.strategy)}</td><td class="mono">${r.n}</td><td class="mono" data-v="${r.win_rate ?? -1}">${r.win_rate == null ? "—" : pc0(r.win_rate)}</td><td>${ciBar(r, be)}</td>
      <td class="mono">${r.backtest_win_rate == null ? "—" : pc0(r.backtest_win_rate)}</td><td><span class="pill ${bt[0]}">${bt[1]}</span></td><td class="mono ${cls(r.avg_r)}">${sgn(r.avg_r)}R</td><td><span class="pill ${vd[0]}">${vd[1]}</span></td></tr>`; };
  $("acc-engine").innerHTML = (d.engine || []).length ? d.engine.map(row).join("") : empty(8, "No closed engine signals yet. Signals appear after a scan finds one, and close when price reaches the stop or the target.");
  setText("acc-ideas-open", `${d.ideas_open} open`);
  $("acc-ideas").innerHTML = (d.ideas || []).map(r => { const vd = VERDICT[r.verdict] || VERDICT.collecting;
    return `<tr><td><span class="pill ${r.tier === "A" ? "green" : "cyan"}">TIER ${esc(r.tier)}</span></td><td class="mono">${r.n}</td><td class="mono">${r.win_rate == null ? "—" : pc0(r.win_rate)}</td><td>${ciBar(r, be)}</td><td class="mono ${cls(r.avg_r)}">${sgn(r.avg_r)}R</td><td class="mono ${cls(r.total_r)}">${sgn(r.total_r)}R</td><td><span class="pill ${vd[0]}">${vd[1]}</span></td></tr>`; }).join("");
}

/* ---------------- Cloud: run the GitHub Action from the page (least privilege) ---------------- */
const GH = {
  repoOk: r => /^[A-Za-z0-9_.-]+\/[A-Za-z0-9_.-]+$/.test(r),
  tokOk: t => /^github_pat_[A-Za-z0-9_]{20,}$/.test(t),          // fine-grained tokens only
  repo: () => { try { return localStorage.getItem("na_gh_repo") || ""; } catch (e) { return ""; } },
  token: () => { try { return sessionStorage.getItem("na_gh_token") || localStorage.getItem("na_gh_token_saved") || ""; } catch (e) { return ""; } },
};
ACT.saveCloudRemote = () => {
  const repo = ($("in-gh-repo").value || "").trim().replace(/^https?:\/\/github\.com\//i, "").replace(/\.git$/, ""), tok = ($("in-gh-token").value || "").trim();
  if (repo && !GH.repoOk(repo)) { toast("Repository must look like username/repository.", "warn"); return; }
  if (tok && /^gh[pousr]_/.test(tok)) { toast("Classic tokens can reach ALL your repositories, so they are refused. Create a fine-grained token limited to this repository with only Actions: Read and write.", "err"); return; }
  if (tok && !GH.tokOk(tok)) { toast("That does not look like a fine-grained GitHub token (github_pat_...).", "warn"); return; }
  try {
    if (repo) localStorage.setItem("na_gh_repo", repo);
    if (tok) { sessionStorage.setItem("na_gh_token", tok); if ($("in-gh-remember").checked) localStorage.setItem("na_gh_token_saved", tok); else localStorage.removeItem("na_gh_token_saved"); }
  } catch (e) { toast("Browser storage is blocked, nothing was saved.", "err"); }
  $("in-gh-token").value = ""; hydrateCloudRemote();
  toast(GH.repo() && GH.token() ? "Saved. Run Scan / Force Re-Rank on this page now start your GitHub Action." : "Enter both the repository and a token.", GH.repo() && GH.token() ? "ok" : "warn");
};
ACT.clearCloudRemote = () => { try { sessionStorage.removeItem("na_gh_token"); localStorage.removeItem("na_gh_token_saved"); } catch (e) { /* ignore */ } hydrateCloudRemote(); toast("GitHub token forgotten on this device.", "ok"); };
function hydrateCloudRemote() {
  const repo = GH.repo(), tok = GH.token();
  if ($("in-gh-repo") && repo) $("in-gh-repo").value = repo;
  const badge = $("st-gh-remote"); if (badge) { badge.textContent = repo && tok ? "READY" : "OPTIONAL"; badge.className = "pill " + (repo && tok ? "green" : "cyan"); }
}
async function dispatchWorkflow(inputs) {
  const repo = GH.repo(), tok = GH.token();
  if (!repo || !tok) { switchTab("settings"); toast("Add your repository and a fine-grained token in Settings first (the 24/7 scan also runs by itself every 30 minutes).", "warn"); return false; }
  try {
    const r = await fetch(`https://api.github.com/repos/${repo}/actions/workflows/scan.yml/dispatches`, { method: "POST",
      headers: { Accept: "application/vnd.github+json", Authorization: `Bearer ${tok}`, "Content-Type": "application/json", "X-GitHub-Api-Version": "2022-11-28" }, body: JSON.stringify({ ref: "main", inputs }) });
    if (r.status === 204) return true;
    const why = { 401: "GitHub rejected the token (expired or wrong).", 403: "The token lacks Actions: Read and write for this repository.", 404: "Repository, workflow file or branch 'main' not found, or the token has no access to it.", 422: "The workflow does not accept these inputs. Update .github/workflows/scan.yml." }[r.status] || `GitHub answered HTTP ${r.status}.`;
    toast(why, "err"); return false;
  } catch (e) { toast("Could not reach GitHub: " + e.message, "err"); return false; }
}
async function triggerCloudGithubScan(forceRank) {
  toast("Starting the cloud scan on GitHub Actions…");
  if (await dispatchWorkflow({ force_rank: String(!!forceRank) })) toast("Cloud scan started. The page and Discord update in about 90 seconds.", "ok");
}

/* ---------------- Hand-tracked (manual) trades: kept out of the engine's accuracy numbers ---------------- */
function getCloudLocalBook() { try { return JSON.parse(localStorage.getItem("na_cloud_book") || '{"open":[],"history":[]}'); } catch (e) { return { open: [], history: [] }; } }
function saveCloudLocalBook(b) { try { localStorage.setItem("na_cloud_book", JSON.stringify(b)); } catch (e) { /* storage full or blocked */ } }
function mergeCloudSignals(serverOpen) {
  if (!NL.cloud) return serverOpen;
  const loc = getCloudLocalBook(), keys = new Set(serverOpen.map(x => x.key)), closedKeys = new Set((loc.history || []).map(x => x.key));
  return [...serverOpen.filter(x => !closedKeys.has(x.key)), ...(loc.open || []).filter(x => !keys.has(x.key))];
}
function levelsError(side, entry, sl, tp) {
  if (!entry || !sl || !tp) return "Fill entry, stop loss and a take-profit first.";
  if (side === "LONG" && !(sl < entry && entry < tp)) return "For a LONG the stop must be below entry and the target above it.";
  if (side === "SHORT" && !(tp < entry && entry < sl)) return "For a SHORT the target must be below entry and the stop above it.";
  return "";
}
ACT.trackTicket = async () => {
  const entry = Number($("tt-entry").value) || 0, sl = Number($("tt-sl").value) || 0, tp1 = Number($("tt-tp1").value) || 0, tp2 = Number($("tt-tp2").value) || 0, side = STATE.ticketSide;
  const bad = levelsError(side, entry, sl, tp2 || tp1); if (bad) { toast(bad, "warn"); return; }
  if (NL.cloud) {
    const loc = getCloudLocalBook(), rec = { key: `CLOUD|${STATE.sym}|${side}|${Date.now()}`, symbol: STATE.sym, tf: STATE.tf, strategy: "desk_manual", origin: "FutureAdmiral", side, entry, stop: sl, tp: tp2 || tp1, status: "open", created_ms: Date.now(), manual: true };
    loc.open = [rec, ...(loc.open || []).filter(x => x.symbol !== STATE.sym)].slice(0, 30); saveCloudLocalBook(loc);
    if (STATE.overview) renderOverview(STATE.overview);
    if (GH.repo() && GH.token()) {
      const ok = await dispatchWorkflow({ force_rank: "false", manual_signal: JSON.stringify({ symbol: STATE.sym, side, entry, sl, tp: tp2 || tp1, tf: STATE.tf }) });
      toast(ok ? "Tracked here and sent to the 24/7 engine (it will close automatically at stop or target)." : "Tracked on this device only.", ok ? "ok" : "warn");
    } else toast("Tracked on this device only. Add the GitHub trigger in Settings to also record it in the 24/7 engine.", "ok");
    return;
  }
  try {
    const r = await post("/api/signal/track", { symbol: STATE.sym, side, entry, sl, tp1, tp2, tf: STATE.tf });
    toast(r.detail || "Trade tracked.", "ok"); loadOverview(); loadAnalytics();
  } catch (e) { reportError("Track trade", e); }
};
ACT.closeSig = async el => {
  const key = el.dataset.key, outcome = ["tp", "sl", "expired"].includes(el.dataset.out) ? el.dataset.out : "tp"; if (!key) return;
  if (NL.cloud) {
    const loc = getCloudLocalBook(), found = (loc.open || []).find(x => x.key === key);
    if (!found) { toast("Only trades you tracked on this device can be closed here; engine signals close by themselves.", "warn"); return; }
    const risk = Math.abs(found.entry - found.stop) || 1, rr = Math.abs(found.tp - found.entry) / risk;
    found.status = outcome; found.result_r = outcome === "tp" ? Number(rr.toFixed(2)) : outcome === "sl" ? -1.0 : 0; found.closed_ms = Date.now();
    loc.open = loc.open.filter(x => x.key !== key); loc.history = [found, ...(loc.history || [])].slice(0, 100); saveCloudLocalBook(loc);
    if (STATE.overview) renderOverview(STATE.overview);
    toast(`Closed ${found.symbol} (${outcome.toUpperCase()}, self-reported).`, "ok"); return;
  }
  const r = await post("/api/signal/close", { key, outcome });
  toast(r.detail || "Signal closed.", "ok"); loadOverview(); loadAnalytics();
};


/* ---------------- v7.0 Autonomous Paper/Demo Quant Desk ---------------- */
let AD_STATE = null, AD_SUBTAB = "candidates", AD_RING_TIMER = null;
const usdSigned = v => { const n = Number(v || 0); return `${n >= 0 ? "+" : "-"}$${Math.abs(n).toLocaleString(undefined, { minimumFractionDigits: 2, maximumFractionDigits: 2 })}`; };

function renderAutoDesk(d) {
  if (!d || !d.wallet) return;
  AD_STATE = d;
  const w = d.wallet, s = d.stats || {}, cfg = d.config || {}, opens = d.open_positions || [], closed = d.closed_trades || [];
  const totPnl = Number(w.realized_pnl || 0) + Number(w.unrealized_pnl || 0);
  setText("ad-equity", `$${Number(w.equity || 0).toLocaleString(undefined, { minimumFractionDigits: 2, maximumFractionDigits: 2 })}`);
  setText("ad-tot-pnl", `${usdSigned(totPnl)} (${sgn(w.total_return_pct || 0, 2)}%)`);
  if ($("ad-tot-pnl")) $("ad-tot-pnl").className = "mono " + cls(totPnl);
  setText("ad-today-pnl", usdSigned(w.today_pnl || 0));
  if ($("ad-today-pnl")) $("ad-today-pnl").className = "mono " + cls(w.today_pnl || 0);
  setText("ad-unreal-pnl", usdSigned(w.unrealized_pnl || 0));
  if ($("ad-unreal-pnl")) $("ad-unreal-pnl").className = "mono " + cls(w.unrealized_pnl || 0);
  setText("ad-margin", `$${fmt(w.margin_used || 0, 2)}`);
  setText("ad-dd", `-${Number(w.max_dd_pct || 0).toFixed(2)}%`);
  setText("ad-pf", Number(s.profit_factor || 0).toFixed(2));
  setText("ad-ticks", String(d.ticks || 0));
  setText("nb-ad", opens.length ? `${opens.length} LIVE` : (cfg.enabled ? "AUTO" : "OFF"));

  const sp = $("ad-status-pill");
  if (sp) {
    if (w.halted_today) { sp.textContent = "HALTED (DD)"; sp.className = "pill rose"; }
    else if (cfg.enabled) { sp.textContent = `AUTO ON · ${cfg.timeframe || "15m"}`; sp.className = "pill green"; }
    else { sp.textContent = "PAUSED"; sp.className = "pill amber"; }
  }
  const tog = $("btn-ad-toggle");
  if (tog) tog.textContent = cfg.enabled ? "⏸ Pause Auto" : "▶ Resume Auto";
  if ($("ad-tf") && cfg.timeframe) $("ad-tf").value = cfg.timeframe;
  if ($("ad-lev") && cfg.max_leverage) $("ad-lev").value = String(cfg.max_leverage);
  if ($("ad-risk") && cfg.risk_per_trade_pct) $("ad-risk").value = String(cfg.risk_per_trade_pct);

  const ro = !!(NL.cloud || NL.meta?.readonly);
  ["btn-ad-tick", "btn-ad-toggle", "btn-ad-reset", "ad-tf", "ad-lev", "ad-risk"].forEach(id => { const el = $(id); if (el) el.disabled = ro; });

  setText("ad-long-pnl", usdSigned(s.long_pnl || 0));
  setText("ad-long-sub", `${s.long_trades || 0} trades · ${s.long_wins || 0} wins`);
  setText("ad-short-pnl", usdSigned(s.short_pnl || 0));
  setText("ad-short-sub", `${s.short_trades || 0} trades · ${s.short_wins || 0} wins`);
  setText("ad-wr-txt", `WR ${Number(s.win_rate || 0).toFixed(1)}% (${s.wins || 0}W / ${s.losses || 0}L)`);
  if ($("ad-wr-fill")) $("ad-wr-fill").style.width = `${s.total_trades ? Math.max(4, Math.min(100, s.win_rate)) : 50}%`;

  const ring = d.strand_ring || {};
  setText("ad-ring-sym", ring.symbol || "BTCUSDT");
  const seedMeta = [
    ["momentum", "Momentum"], ["order_flow", "Order Flow"], ["funding", "Funding"],
    ["open_interest", "Open Interest"], ["liq_map", "Liq Map"], ["volatility", "Volatility"]
  ];
  if ($("ad-seed-list")) {
    $("ad-seed-list").innerHTML = seedMeta.map(([k, lbl]) => {
      const v = Number((ring.seeds || {})[k] || 0);
      const pct = Math.max(4, Math.min(100, (v + 100) / 2));
      const fc = v >= 12 ? "var(--emerald)" : v <= -12 ? "var(--rose)" : "var(--amber)";
      const det = (ring.seed_details || {})[k] || "";
      return `<div class="ad-seed-item"><div class="ad-seed-top"><span>${lbl}</span><span class="mono" style="color:${fc}">${v >= 0 ? "+" : ""}${v.toFixed(0)}</span></div><div class="ad-seed-bar"><div class="ad-seed-fill" style="width:${pct}%;background:${fc}"></div></div><div class="ad-seed-det" title="${esc(det)}">${esc(det || "—")}</div></div>`;
    }).join("");
  }
  drawStrandRing(ring);
  clearInterval(AD_RING_TIMER);
  if (STATE.tab === "autodesk") AD_RING_TIMER = setInterval(() => { if (STATE.tab === "autodesk" && AD_STATE) drawStrandRing(AD_STATE.strand_ring); }, 140);

  setText("ad-open-cnt", `${opens.length} / ${cfg.max_open_positions || 5} open`);
  if ($("ad-pos-list")) {
    $("ad-pos-list").innerHTML = opens.length ? opens.map(p => {
      const u = Number(p.unrealized_pnl || 0), upct = Number(p.unrealized_pct || 0);
      return `<div class="ad-pos-card ${p.side === "LONG" ? "long" : "short"}">
        <div class="ad-pos-top">
          <div style="display:flex;align-items:center;gap:7px">
            <b>${symLink(p.symbol)}</b>
            <span class="pill ${sideCls(p.side)}">${esc(p.side)} ${esc(p.leverage)}x</span>
            ${p.tp1_hit ? '<span class="pill amber">TP1+BE</span>' : ""}
          </div>
          <div style="display:flex;align-items:center;gap:8px">
            <span class="mono ${cls(u)}" style="font-size:14px;font-weight:800">${usdSigned(u)} (${sgn(upct, 1)}%)</span>
            ${ro ? "" : `<button class="btn btn-sm" data-act="closeAutoPos" data-id="${esc(p.id)}" title="Close at live price">✕</button>`}
          </div>
        </div>
        <div class="ad-pos-meta mono">
          <span>Entry ${fmt(p.entry)} → Live ${fmt(p.live_price || p.entry)}</span>
          <span>SL <b class="dn">${fmt(p.sl)}</b> · TP1 <b class="up">${fmt(p.tp1)}</b> · TP2 <b class="up">${fmt(p.tp2)}</b></span>
        </div>
        <div class="ad-pos-meta">
          <span>Margin $${fmt(p.margin, 2)} · Risk $${fmt(p.risk_usd, 2)}</span>
          <span>p=${Number(p.p_shrunk || 0.5).toFixed(2)} · Score ${Number(p.score || 0).toFixed(2)}</span>
        </div>
      </div>`;
    }).join("") : `<div style="color:var(--muted);font-size:13px;padding:8px 0">No open positions right now. ${ro ? "Cloud sync updates every 15 minutes." : "Click <b>⚡ Run Cycle Now</b> to evaluate &amp; open qualified setups."}</div>`;
  }

  const logs = [...(d.decision_log || [])].reverse();
  setText("ad-log-cnt", `${logs.length} events`);
  const kindCls = k => k === "OPEN" ? "green" : k === "CLOSE" ? "cyan" : k === "TP1" ? "amber" : (k === "HALT" || k === "WARN") ? "rose" : "muted";
  if ($("ad-log-list")) {
    $("ad-log-list").innerHTML = logs.slice(0, 60).map(l => `<div class="ad-log-row"><span class="ad-log-time">${esc(l.time || "")}</span><span class="pill ${kindCls(l.kind)}" style="font-size:10px;padding:1px 6px">${esc(l.kind)}</span><b style="font-size:11.5px;min-width:52px">${esc((l.symbol || "").replace("USDT", ""))}</b><span class="ad-log-msg" title="${esc(l.msg)}">${esc(l.msg)}</span>${l.pnl != null ? `<span class="mono ${cls(l.pnl)}" style="font-weight:700">${usdSigned(l.pnl)}</span>` : ""}</div>`).join("");
  }

  const cands = d.candidates || [];
  if ($("ad-cand-body")) {
    $("ad-cand-body").innerHTML = cands.length ? cands.map(c => `<tr><td>${symLink(c.symbol)}</td><td><span class="pill ${sideCls(c.side)}">${esc(c.side)}</span></td><td class="mono">${esc(c.agree_seeds)}/6</td><td class="mono">${Number(c.p_markov || 0.5).toFixed(2)}</td><td class="mono">${Number(c.p_shrunk || 0.5).toFixed(2)}</td><td class="mono ${cls(c.ev_usd)}">${usdSigned(c.ev_usd)}</td><td class="mono cy"><b>${Number(c.score || 0).toFixed(2)}</b></td><td><span class="pill ${c.qualified ? "green" : "muted"}" title="${esc(c.skip_reason)}">${c.qualified ? "READY" : "SKIP"}</span></td></tr>`).join("") : empty(8, "Run a cycle to rank all 12 coins.");
  }
  const coins = s.by_coin || [];
  const maxAbs = Math.max(1, ...coins.map(c => Math.abs(Number(c.pnl_usd || 0))));
  if ($("ad-pane-coins")) {
    $("ad-pane-coins").innerHTML = coins.length ? coins.map(c => {
      const p = Number(c.pnl_usd || 0), wPct = Math.max(5, Math.min(100, Math.abs(p) / maxAbs * 100));
      return `<div class="ad-coin-bar-row"><b class="mono">${esc(c.symbol.replace("USDT", ""))}</b><div class="ad-coin-track"><div class="ad-coin-fill" style="width:${wPct}%;background:${p >= 0 ? "var(--emerald)" : "var(--rose)"}"></div></div><span class="mono ${cls(p)}" style="text-align:right;font-weight:700">${usdSigned(p)}</span></div>`;
    }).join("") : `<div style="color:var(--muted);font-size:13px;padding:12px">Per-coin PnL appears once trades open or close.</div>`;
  }
  if ($("ad-trades-body")) {
    const revClosed = [...closed].reverse().slice(0, 60);
    $("ad-trades-body").innerHTML = revClosed.length ? revClosed.map(t => `<tr><td>${symLink(t.symbol)}</td><td><span class="pill ${sideCls(t.side)}">${esc(t.side)} ${esc(t.leverage)}x</span></td><td class="mono">${fmt(t.entry)} → ${fmt(t.exit)}</td><td><span class="pill ${t.reason === "TP" ? "green" : t.reason === "SL" ? "rose" : "amber"}">${esc(t.reason)}</span></td><td class="mono">${Number(t.hold_min || 0).toFixed(0)}m</td><td class="mono ${cls(t.pnl_usd)}"><b>${usdSigned(t.pnl_usd)}</b> (${sgn(t.result_r, 1)}R)</td></tr>`).join("") : empty(6, "No closed Auto-Desk trades yet.");
  }
  if (AD_SUBTAB === "equity") {
    const eqPts = (d.equity_curve || []).map(x => Number(x.equity || w.initial_equity));
    drawLineCurve("ad-eq-canvas", eqPts.length >= 2 ? eqPts : [w.initial_equity, w.equity], "Demo Wallet Equity ($)");
  }
}

async function loadAutoDesk() {
  try {
    const d = await api("/api/autodesk");
    renderAutoDesk(d);
  } catch (e) { reportError("Auto-Desk", e); }
}
ACT.loadAutoDesk = loadAutoDesk;

ACT.adSubTab = (tab) => {
  AD_SUBTAB = tab;
  document.querySelectorAll(".ad-subtab").forEach(b => b.classList.toggle("active", b.dataset.adsub === tab));
  ["candidates", "coins", "trades", "equity"].forEach(p => { const el = $("ad-pane-" + p); if (el) el.hidden = (p !== tab); });
  if (tab === "equity" && AD_STATE) {
    const w = AD_STATE.wallet, pts = (AD_STATE.equity_curve || []).map(x => Number(x.equity || w.initial_equity));
    setTimeout(() => drawLineCurve("ad-eq-canvas", pts.length >= 2 ? pts : [w.initial_equity, w.equity], "Demo Wallet Equity ($)"), 25);
  }
};

ACT.runAutoDeskTick = async (el) => {
  await withBusy(el || $("btn-ad-tick"), "⏳ Scanning...", async () => {
    try {
      const d = await post("/api/autodesk/tick", { force_open: true });
      renderAutoDesk(d);
      toast(`Auto-Desk cycle complete · ${d.open_positions.length} open · Equity $${fmt(d.wallet.equity, 2)}`, "ok");
    } catch (e) { reportError("Auto-Desk Cycle", e); }
  });
};

ACT.saveAutoDeskCfg = async () => {
  try {
    const d = await post("/api/autodesk/config", {
      timeframe: $("ad-tf").value,
      max_leverage: Number($("ad-lev").value),
      risk_per_trade_pct: Number($("ad-risk").value),
    });
    renderAutoDesk(d);
    toast(`Auto-Desk updated (${d.config.timeframe} · ${d.config.max_leverage}x · ${d.config.risk_per_trade_pct}% risk)`, "ok");
  } catch (e) { reportError("Auto-Desk Config", e); }
};

ACT.toggleAutoDesk = async () => {
  try {
    const next = !(AD_STATE?.config?.enabled ?? true);
    const d = await post("/api/autodesk/config", { enabled: next });
    renderAutoDesk(d);
    toast(next ? "Autonomous Desk RESUMED." : "Autonomous Desk PAUSED.", "ok");
  } catch (e) { reportError("Auto-Desk Toggle", e); }
};

ACT.closeAutoPos = async (el) => {
  const id = el?.dataset?.id; if (!id) return;
  try {
    const r = await post("/api/autodesk/close", { id });
    if (r.state) renderAutoDesk(r.state);
    toast(`Closed ${r.closed.symbol} (${usdSigned(r.closed.pnl_usd)})`, r.closed.pnl_usd >= 0 ? "ok" : "warn");
  } catch (e) { reportError("Close Position", e); }
};

ACT.resetAutoDesk = async () => {
  const amt = prompt("Enter starting Demo Wallet balance in USDT (e.g. 300 or 1000):", String(AD_STATE?.wallet?.initial_equity || 1000));
  if (!amt) return;
  try {
    const d = await post("/api/autodesk/reset", { initial_equity: Number(amt) });
    renderAutoDesk(d);
    toast(`Demo Wallet reset to $${fmt(d.wallet.initial_equity, 2)} USDT`, "ok");
  } catch (e) { reportError("Reset Wallet", e); }
};
