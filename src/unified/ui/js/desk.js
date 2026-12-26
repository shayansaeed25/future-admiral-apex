"use strict";
/* Auto Desk: live view of the autonomous PAPER trading desk. Every value comes from /api/desk (or data/desk.json in the cloud);
   every dynamic string is escaped. Nothing here can place a real order. */

const DESK = { d: null, tab: "equity", range: "all", sel: null };
const money = (v, d = 2) => { const n = num(v); return n === null ? "—" : (n < 0 ? "-" : "") + "$" + Math.abs(n).toLocaleString(undefined, { minimumFractionDigits: d, maximumFractionDigits: d }); };
const pnlTxt = (v, d = 2) => { const n = num(v); return n === null ? "—" : (n >= 0 ? "+" : "-") + "$" + Math.abs(n).toLocaleString(undefined, { minimumFractionDigits: d, maximumFractionDigits: d }); };
const clock = ms => new Date(Number(ms) || 0).toISOString().slice(11, 19);
const short = s => esc(String(s || "").replace("USDT", ""));
const STATE_PILL = { RUNNING: "green", STALE: "amber", IDLE: "muted", HALTED: "rose", PAUSED: "amber" };
const SEED_LABEL = { momentum: "Momentum", trend: "Trend", volume: "Volume", volatility: "Volatility", consensus: "Strategies" };

async function loadDesk() {
  try { DESK.d = await api("/api/desk"); renderDesk(DESK.d); }
  catch (e) {
    const waiting = /not in the latest snapshot/.test(e.message);
    if (STATE.tab === "desk" && !waiting) reportError("Auto Desk", e);
    setText("nb-desk", "—");
    if (waiting) { const h = $("dk-help"); if (h) h.hidden = false; setText("dk-state", "NO DATA"); }
  }
}

function gauge(label, used, limit, text) {
  const pct = Math.max(0, Math.min(100, limit > 0 ? used / limit * 100 : 0)), cl = pct >= 85 ? "bad" : pct >= 60 ? "warn" : "";
  return `<div class="gauge ${cl}"><div class="gh"><span>${esc(label)}</span><b class="mono">${esc(text)}</b></div><div class="gb"><i style="width:${pct.toFixed(0)}%"></i></div></div>`;
}

function renderDesk(d) {
  const a = d.account, k = d.kpis, s = d.status, cfg = d.config, locked = !!(NL.cloud || (d.worker && d.worker.readonly) || d.synthetic);
  $("dk-demo").hidden = !d.synthetic;
  $("dk-help").hidden = !((s.state === "STALE" || s.state === "IDLE") && !d.synthetic);
  $("dk-state").textContent = s.state; $("dk-state").className = "pill " + (STATE_PILL[s.state] || "muted");
  $("dk-age").textContent = s.age_s == null ? "never ran" : `last cycle ${s.age_s < 90 ? Math.round(s.age_s) + " s" : Math.round(s.age_s / 60) + " min"} ago · ${s.ticks} cycles`;
  $("dk-sub").textContent = `${cfg.mode.toUpperCase()} mode · ${cfg.timeframes.join(" ")} · ≤${cfg.max_leverage}x · ${s.strict} strict + ${s.combos - s.strict} explore combos`;
  ["dk-btn-tick", "dk-btn-pause", "dk-btn-resume", "dk-btn-reset"].forEach(id => { const b = $(id); if (b) b.disabled = locked; });
  $("dk-btn-pause").hidden = s.state === "PAUSED"; $("dk-btn-resume").hidden = !(s.state === "PAUSED" || s.state === "HALTED");

  const up = a.pnl_total >= 0;
  $("dk-equity").textContent = money(a.equity); $("dk-equity").className = "dk-big " + (up ? "up" : "dn");
  $("dk-pnl").innerHTML = `<span class="${up ? "up" : "dn"}">${pnlTxt(a.pnl_total)} <small>(${sgn(a.pnl_pct)}% · ×${Number(a.multiple).toFixed(2)})</small></span>`;
  $("dk-today").innerHTML = `<span>Today ${money(a.equity - a.today_pnl, 0)} → <b>${money(a.equity)}</b></span><b class="${a.today_pnl >= 0 ? "up" : "dn"}">${pnlTxt(a.today_pnl)} (${sgn(a.today_pct)}%)</b>`;
  const tile = (l, v) => `<div><span>${l}</span><b>${v}</b></div>`;
  $("dk-mini").innerHTML = tile("Trades", k.trades) + tile("Win rate", k.win_rate == null ? "—" : (k.win_rate * 100).toFixed(0) + "%") + tile("Profit factor", k.profit_factor == null ? "—" : k.profit_factor.toFixed(2))
    + tile("Avg hold", k.avg_hold_min == null ? "—" : (k.avg_hold_min < 120 ? k.avg_hold_min.toFixed(0) + " min" : (k.avg_hold_min / 60).toFixed(1) + " h")) + tile("Drawdown", a.drawdown_pct.toFixed(1) + "%") + tile("Open", `${d.open.length}/${cfg.max_open}`);
  setText("nb-desk", s.state === "RUNNING" ? `${a.today_pct >= 0 ? "+" : ""}${a.today_pct.toFixed(1)}%` : s.state.slice(0, 4));

  const side = (label, cl, row) => `<div><div class="t ${cl}">${label}</div><div class="n ${cl}">${row.n}</div><div class="s">${row.win_rate == null ? "no trades" : (row.win_rate * 100).toFixed(0) + "% win"}</div><div class="p ${row.pnl >= 0 ? "up" : "dn"}">${pnlTxt(row.pnl)}</div></div>`;
  $("dk-ls").innerHTML = side("LONGS", "up", k.today_longs) + side("SHORTS", "dn", k.today_shorts);
  $("dk-ls-all").innerHTML = side("LONGS", "up", k.longs) + side("SHORTS", "dn", k.shorts);
  const L = (k.today_longs.n || k.longs.n), S = (k.today_shorts.n || k.shorts.n), tot = L + S || 1;
  $("dk-split-l").style.width = (L / tot * 100).toFixed(1) + "%"; $("dk-split-s").style.width = (S / tot * 100).toFixed(1) + "%";

  const dayStart = a.equity - a.today_pnl, dayLimit = cfg.daily_loss_pct / 100 * dayStart;
  const vd = (typeof VERDICT !== "undefined" && VERDICT[d.verdict.verdict]) || ["muted", "COLLECTING DATA"];
  $("dk-risk").innerHTML = gauge("Daily loss limit", Math.max(0, -a.today_pnl), dayLimit, `${money(Math.max(0, -a.today_pnl))} / ${money(dayLimit)}`)
    + gauge("Drawdown from peak", a.drawdown_pct, cfg.max_drawdown_pct, `${a.drawdown_pct.toFixed(1)}% / ${cfg.max_drawdown_pct}%`)
    + gauge("Margin in use", a.margin_pct, cfg.max_margin_pct || 60, `${money(a.margin_used, 0)} · ${a.margin_pct.toFixed(0)}%`)
    + (s.halt_reason ? `<div class="rk-warn bad">${esc(s.halt_reason)}</div>` : "");
  $("dk-verdict").innerHTML = `<div style="font-size:11px;color:var(--muted);margin-bottom:5px">LIVE WIN RATE vs BREAK-EVEN (${Math.round(k.breakeven_win_rate * 100)}%)</div>${ciBar({ n: d.verdict.n, ci_low: d.verdict.ci_low, ci_high: d.verdict.ci_high, win_rate: d.verdict.win_rate }, k.breakeven_win_rate)}
    <div style="margin-top:6px"><span class="pill ${vd[0]}">${esc(vd[1])}</span> <span style="font-size:11.5px;color:var(--muted)">${k.trades} closed · ${k.trades < k.min_sample ? "need " + (k.min_sample - k.trades) + " more for a verdict" : "90% interval"}</span></div>`;

  renderSeeds(); renderRing(); renderFeed(); renderLog(); renderOpen(); renderBoard(); renderNotes(); renderPane();
}

/* ---------------- seeds + ring ---------------- */
function bestSeedPerCoin(d) {
  const by = {};
  Object.entries(d.seeds || {}).forEach(([key, v]) => { const [sym, tf] = key.split("|"); if (!by[sym] || Math.abs(v.consensus) >= Math.abs(by[sym].v.consensus)) by[sym] = { tf, v }; });
  return by;
}
function renderSeeds() {
  const d = DESK.d; if (!d) return; const by = bestSeedPerCoin(d), coins = Object.keys(by);
  if (!coins.length) { $("dk-seeds").innerHTML = `<div class="empty">No readings yet.</div>`; setText("dk-seed-sym", ""); return; }
  const sym = coins.includes(DESK.sel) ? DESK.sel : ((d.open[0] && by[d.open[0].symbol]) ? d.open[0].symbol : coins[0]), v = by[sym].v;
  setText("dk-seed-sym", `${sym.replace("USDT", "")} · ${by[sym].tf}`);
  $("dk-seeds").innerHTML = Object.keys(SEED_LABEL).map(k => { const x = Math.max(-1, Math.min(1, Number(v[k]) || 0)), w = Math.abs(x) * 50;
    return `<div class="dk-seed"><span>${SEED_LABEL[k]}</span><div class="bar"><i style="left:${x >= 0 ? 50 : 50 - w}%;width:${w}%;background:${x >= 0 ? "var(--emerald)" : "var(--rose)"}"></i></div><span class="v ${x >= 0 ? "up" : "dn"}">${sgn(x, 2)}</span></div>`; }).join("")
    + `<div style="font-size:11.5px;color:var(--muted);margin-top:10px">When seeds agree they reinforce, when they disagree they cancel. Click a coin on the ring to inspect it.</div>`;
}
function renderRing() {
  const d = DESK.d, by = bestSeedPerCoin(d), syms = Object.keys(by).slice(0, 14);
  if (!syms.length) { $("dk-ring").innerHTML = `<div class="empty" style="padding:70px 10px;text-align:center">The ring fills as soon as the desk has looked at the markets.</div>`; return; }
  const open = new Set(d.open.map(p => p.symbol)), cx = 200, cy = 200, R = 150, n = syms.length, KEYS = Object.keys(SEED_LABEL); let strands = "", nodes = "";
  syms.forEach((sym, i) => {
    const a = i / n * Math.PI * 2 - Math.PI / 2, x = cx + R * Math.cos(a), y = cy + R * Math.sin(a), v = by[sym].v, col = v.consensus > 0.15 ? "#10b981" : v.consensus < -0.15 ? "#f43f5e" : "#64748b";
    KEYS.forEach((k, j) => { const val = Number(v[k]) || 0, a2 = a + (j - 2) * 0.12, mx = cx + 70 * Math.cos(a2), my = cy + 70 * Math.sin(a2);
      strands += `<path d="M${x.toFixed(1)} ${y.toFixed(1)} Q${mx.toFixed(1)} ${my.toFixed(1)} ${cx} ${cy}" stroke="${val >= 0 ? "#10b981" : "#f43f5e"}" stroke-opacity="${(0.1 + Math.abs(val) * 0.65).toFixed(2)}" stroke-width="${(0.6 + Math.abs(val) * 1.8).toFixed(2)}" fill="none"/>`; });
    const r = 10 + Math.abs(Number(v.momentum) || 0) * 7, sel = DESK.sel === sym;
    nodes += `<g class="ring-node" data-act="deskSel" data-sym="${esc(sym)}"><circle class="nd ${open.has(sym) ? "ring-pulse" : ""}" cx="${x.toFixed(1)}" cy="${y.toFixed(1)}" r="${r.toFixed(1)}" fill="${col}" fill-opacity=".85" stroke="${sel ? "#fff" : col}" stroke-width="2"/>
      <text x="${x.toFixed(1)}" y="${(y + 3).toFixed(1)}" text-anchor="middle" font-size="8.5" font-weight="700" fill="#fff" pointer-events="none">${short(sym).slice(0, 5)}</text></g>`;
  });
  const top = d.open[0];
  $("dk-ring").innerHTML = `<svg viewBox="0 0 400 400" role="img" aria-label="Signal ring"><g class="ring-spin"><circle cx="200" cy="200" r="180" fill="none" stroke="rgba(251,146,60,.35)" stroke-dasharray="2 7"/><circle cx="200" cy="200" r="120" fill="none" stroke="rgba(148,163,184,.15)"/></g>${strands}${nodes}
    <circle cx="200" cy="200" r="44" fill="#0b1120" stroke="#fb923c" stroke-width="1.5"/><text x="200" y="193" text-anchor="middle" font-size="11" font-weight="800" fill="#fb923c" letter-spacing="1.5">${top ? esc(top.side) + " " + short(top.symbol) : "WATCHING"}</text>
    <text x="200" y="209" text-anchor="middle" font-size="9" fill="#94a3b8">${d.open.length} open · ${d.account.margin_pct.toFixed(0)}% margin</text></svg>`;
}
ACT.deskSel = el => { DESK.sel = el.dataset.sym; renderSeeds(); renderRing(); };

/* ---------------- feed / log / tables ---------------- */
function renderFeed() {
  const d = DESK.d, cards = [];
  d.open.forEach(p => cards.push(`<div class="fcard open"><div class="r1"><span><span class="pill ${p.side === "LONG" ? "green" : "rose"}">${esc(p.side)}</span> ${short(p.symbol)} ${esc(p.tf)}</span><span class="mono ${p.upnl >= 0 ? "up" : "dn"}">${pnlTxt(p.upnl)}</span></div><div class="r2">open · ${esc(p.strategy)} · ${esc(p.mode)} · since ${clock(p.opened_ms)} UTC</div></div>`));
  d.closed.slice(0, 10).forEach(t => cards.push(`<div class="fcard ${t.pnl >= 0 ? "win" : "loss"}"><div class="r1"><span><span class="pill ${t.side === "LONG" ? "green" : "rose"}">${esc(t.side)}</span> ${short(t.symbol)} ${esc(t.tf)}</span><span class="mono ${t.pnl >= 0 ? "up" : "dn"}">${pnlTxt(t.pnl)}</span></div><div class="r2">${esc(t.reason)} · ${sgn(t.result_r)}R · ${Math.round(t.hold_min)} min · ${clock(t.closed_ms)} UTC</div></div>`));
  $("dk-feed").innerHTML = cards.join("") || `<div class="empty">No trades yet. The desk opens one only when a combination has positive expected value on a fresh candle.</div>`;
}
function renderLog() {
  const d = DESK.d;
  setText("dk-log-n", d.status.log_lines ? `· ${d.status.log_lines} lines` : "");
  $("dk-log").innerHTML = (d.log || []).slice(0, 70).map(l => `<div class="ln"><span style="color:var(--dim)">${clock(l.ts)}</span><span class="tag ${/^[A-Z]+$/.test(l.kind) ? esc(l.kind) : "SYS"}">${esc(l.kind)}</span><span>${short(l.symbol) || "-"}</span><span>${esc(l.msg)}</span></div>`).join("") || `<div class="empty">The log fills with every seed, rank, open, fill and exit.</div>`;
}
function renderOpen() {
  const d = DESK.d; setText("dk-open-n", d.open.length);
  $("dk-open").innerHTML = d.open.length ? d.open.map(p => { const left = Math.max(0, (p.expires_ms - Date.now()) / 60000);
    return `<tr><td>${symLink(p.symbol)}</td><td><span class="pill ${p.side === "LONG" ? "green" : "rose"}">${esc(p.side)}</span></td><td class="mono">${esc(p.tf)}</td><td class="mono" style="font-size:12px">${esc(p.strategy)} <span class="pill ${p.mode === "strict" ? "cyan" : "amber"}">${esc(p.mode)}</span></td>
      <td class="mono">${fmt(p.entry)}</td><td class="mono">${fmt(p.last)}</td><td><div class="prog"><b style="left:${(p.progress * 100).toFixed(0)}%"></b></div><div style="font-size:10.5px;color:var(--dim);display:flex;justify-content:space-between"><span class="dn">${fmt(p.stop)}</span><span class="up">${fmt(p.tp)}</span></div></td>
      <td class="mono ${p.upnl >= 0 ? "up" : "dn"}">${pnlTxt(p.upnl)}</td><td class="mono">${(p.p * 100).toFixed(0)}% / ${pnlTxt(p.e_usd)}</td><td class="mono">${left > 90 ? (left / 60).toFixed(1) + " h" : Math.round(left) + " min"}</td></tr>`; }).join("") : empty(10, "Flat. Waiting for the next qualified signal.");
}
function renderBoard() {
  const d = DESK.d;
  $("dk-board").innerHTML = (d.board || []).length ? d.board.map(b => { const [sym, tf, sid] = String(b.key).split("|");
    return `<tr><td>${symLink(sym)}</td><td class="mono">${esc(tf)}</td><td class="mono cy">${esc(sid)}</td><td><span class="pill ${b.mode === "strict" ? "cyan" : "amber"}">${esc(b.mode)}</span></td><td class="mono">${(b.win_rate * 100).toFixed(0)}% <small style="color:var(--dim)">(≥${(b.wilson * 100).toFixed(0)}%)</small></td><td class="mono">${b.n}</td><td class="mono">${Number(b.pf).toFixed(2)}</td><td class="mono">${Number(b.hold_bars).toFixed(1)} bars</td><td class="mono">${b.live_wins}/${b.live_n}${b.paused_until_ms > Date.now() ? ' <span class="pill rose">paused</span>' : ""}</td></tr>`; }).join("")
    : empty(9, "No combination qualified at the last ranking, so the desk is waiting. That is the honest outcome when nothing beats costs.");
}
function renderNotes() {
  const d = DESK.d, c = d.config;
  const errs = (d.status.errors || []).filter(Boolean);
  $("dk-notes").innerHTML = (errs.length ? `<div class="rk-warn">Last cycle reported problems (market data or provider): ${errs.map(esc).join(" · ")}</div>` : "") + (d.notes || []).map(n => `<div style="font-size:13px;color:var(--muted);margin:4px 0">• ${esc(n)}</div>`).join("")
    + `<div class="note" style="margin-top:10px">Rules: risk ${c.risk_pct}% per strict trade (${c.explore_risk_pct}% explore) · max ${c.max_open} positions · leverage ≤${c.max_leverage}x · daily loss ${c.daily_loss_pct}% · drawdown stop ${c.max_drawdown_pct}% · time stop ${c.max_hold_minutes} min · costs ${Number(c.fee_bps) + Number(c.slippage_bps)} bps per side. Edit them in <code>config/config.toml</code> under <code>[desk]</code>.</div>`;
}

/* ---------------- right-hand panes ---------------- */
ACT.deskTab = t => { DESK.tab = t; renderPane(); };
ACT.deskRange = r => { DESK.range = r; $("dk-r-today").classList.toggle("btn-primary", r === "today"); $("dk-r-all").classList.toggle("btn-primary", r === "all"); renderPane(); };
function hbars(rows, key) {
  const mx = Math.max(1, ...rows.map(r => Math.abs(r.pnl)));
  return rows.map(r => `<div class="hbar"><span class="mono">${short(r[key])}</span><div class="tr"><i style="left:${r.pnl >= 0 ? 50 : 50 - Math.abs(r.pnl) / mx * 50}%;width:${Math.abs(r.pnl) / mx * 50}%;background:${r.pnl >= 0 ? "var(--emerald)" : "var(--rose)"}"></i></div><span class="mono ${r.pnl >= 0 ? "up" : "dn"}">${pnlTxt(r.pnl)}</span></div>`).join("") || `<div class="empty">No closed trades yet.</div>`;
}
function renderPane() {
  const d = DESK.d; if (!d) return;
  document.querySelectorAll(".dk-tab").forEach(b => b.classList.toggle("active", b.dataset.dtab === DESK.tab));
  ["equity", "coins", "tf", "trades"].forEach(t => { const p = $("dk-pane-" + t); if (p) p.hidden = t !== DESK.tab; });
  if (DESK.tab === "equity") drawDeskEquity(d);
  if (DESK.tab === "coins") $("dk-pane-coins").innerHTML = hbars(d.by_symbol, "symbol");
  if (DESK.tab === "tf") {
    const tbl = (rows, key, title) => `<div style="font-size:11px;letter-spacing:.1em;color:var(--muted);margin:10px 0 4px">${title}</div><table data-nosort><thead><tr><th>${key}</th><th>Trades</th><th>Win</th><th>Avg R</th><th>PnL</th></tr></thead><tbody>${rows.map(r => `<tr><td class="mono">${esc(r[key.toLowerCase()])}</td><td class="mono">${r.n}</td><td class="mono">${r.win_rate == null ? "—" : (r.win_rate * 100).toFixed(0) + "%"}</td><td class="mono ${cls(r.avg_r)}">${sgn(r.avg_r)}R</td><td class="mono ${r.pnl >= 0 ? "up" : "dn"}">${pnlTxt(r.pnl)}</td></tr>`).join("") || empty(5, "none yet")}</tbody></table>`;
    $("dk-pane-tf").innerHTML = tbl(d.by_tf, "TF", "BY TIMEFRAME") + tbl(d.by_mode, "MODE", "STRICT vs EXPLORE") + tbl(d.by_strategy.slice(0, 8), "STRATEGY", "BY STRATEGY");
  }
  if (DESK.tab === "trades") $("dk-pane-trades").innerHTML = `<div class="tbl-wrap" style="max-height:340px"><table><thead><tr><th>Closed</th><th>Coin</th><th>Side</th><th>TF</th><th>Why</th><th>R</th><th>PnL</th></tr></thead><tbody>${d.closed.map(t => `<tr><td class="mono">${clock(t.closed_ms)}</td><td>${short(t.symbol)}</td><td><span class="pill ${t.side === "LONG" ? "green" : "rose"}">${esc(t.side)}</span></td><td class="mono">${esc(t.tf)}</td><td>${esc(t.reason)}</td><td class="mono ${cls(t.result_r)}">${sgn(t.result_r)}</td><td class="mono ${t.pnl >= 0 ? "up" : "dn"}">${pnlTxt(t.pnl)}</td></tr>`).join("") || empty(7, "No closed trades yet.")}</tbody></table></div>`;
}
function drawDeskEquity(d) {
  const c = $("dk-eq"); if (!c) return;
  const dpr = window.devicePixelRatio || 1, rect = c.parentElement.getBoundingClientRect(); if (rect.width < 50) return;
  c.width = Math.floor(rect.width * dpr); c.height = Math.floor(300 * dpr); const ctx = c.getContext("2d"); if (!ctx) return; ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
  const W = rect.width, H = 300, pl = 56, pr = 14, pt = 22, pb = 24, now = new Date(), dayStart = Date.UTC(now.getUTCFullYear(), now.getUTCMonth(), now.getUTCDate());
  let pts = (d.curve || []).filter(p => DESK.range === "all" || p[0] >= dayStart); if (pts.length < 2) pts = (d.curve || []).slice(-2);
  ctx.clearRect(0, 0, W, H); if (pts.length < 2) return;
  const ys = pts.map(p => p[1]), start = d.account.start, mn = Math.min(start, ...ys), mx = Math.max(start, ...ys), pad = (mx - mn) * 0.1 || 1, lo = mn - pad, hi = mx + pad;
  const t0 = pts[0][0], t1 = pts[pts.length - 1][0] || t0 + 1, X = t => pl + (t - t0) / Math.max(1, t1 - t0) * (W - pl - pr), Y = v => pt + (hi - v) / (hi - lo) * (H - pt - pb), last = ys[ys.length - 1], col = last >= start ? "#10b981" : "#f43f5e";
  ctx.font = "11px 'JetBrains Mono', monospace"; ctx.strokeStyle = "rgba(148,163,184,.14)"; ctx.fillStyle = isLight() ? "#475569" : "#64748b";
  for (let i = 0; i <= 4; i++) { const v = hi - (hi - lo) * i / 4, y = Y(v); ctx.beginPath(); ctx.moveTo(pl, y); ctx.lineTo(W - pr, y); ctx.stroke(); ctx.fillText("$" + v.toFixed(v > 1000 ? 0 : 1), 4, y + 4); }
  ctx.save(); ctx.setLineDash([5, 4]); ctx.strokeStyle = "rgba(251,146,60,.6)"; ctx.beginPath(); ctx.moveTo(pl, Y(start)); ctx.lineTo(W - pr, Y(start)); ctx.stroke(); ctx.restore();
  const g = ctx.createLinearGradient(0, pt, 0, H - pb); g.addColorStop(0, last >= start ? "rgba(16,185,129,.32)" : "rgba(244,63,94,.32)"); g.addColorStop(1, "rgba(0,0,0,0)");
  ctx.beginPath(); pts.forEach((p, i) => i ? ctx.lineTo(X(p[0]), Y(p[1])) : ctx.moveTo(X(p[0]), Y(p[1]))); ctx.lineTo(X(t1), Y(start)); ctx.lineTo(X(t0), Y(start)); ctx.closePath(); ctx.fillStyle = g; ctx.fill();
  ctx.strokeStyle = col; ctx.lineWidth = 2.2; ctx.beginPath(); pts.forEach((p, i) => i ? ctx.lineTo(X(p[0]), Y(p[1])) : ctx.moveTo(X(p[0]), Y(p[1]))); ctx.stroke();
  ctx.fillStyle = col; ctx.fillRect(Math.min(W - pr - 74, X(t1) - 74), Y(last) - 10, 74, 18); ctx.fillStyle = "#fff"; ctx.font = "bold 11px 'JetBrains Mono', monospace"; ctx.fillText(money(last), Math.min(W - pr - 70, X(t1) - 70), Y(last) + 3);
  ctx.fillStyle = isLight() ? "#475569" : "#64748b"; ctx.font = "10.5px 'JetBrains Mono', monospace"; ctx.fillText(new Date(t0).toISOString().slice(5, 16).replace("T", " "), pl, H - 6); ctx.fillText(new Date(t1).toISOString().slice(5, 16).replace("T", " "), W - pr - 82, H - 6);
}

/* ---------------- controls ---------------- */
ACT.deskTick = async el => withBusy(el, "⏳ Cycle…", async () => { const r = await post("/api/desk/tick", {}, { timeout: 180000 }); toast(`Cycle done: ${r.opened || 0} opened, ${r.closed || 0} closed.`, "ok"); await loadDesk(); });
ACT.deskControl = async action => { const r = await post("/api/desk/control", { action }); toast(r.detail || "Done.", "ok"); loadDesk(); };
ACT.deskReset = async () => {
  if (!confirm("Reset the PAPER account to its starting balance and erase its trade history?")) return;
  const r = await post("/api/desk/control", { action: "reset", confirm: true }); toast(r.detail || "Desk reset.", "ok"); loadDesk();
};
setInterval(() => { if (STATE.tab === "desk" && !document.hidden) loadDesk(); }, 8000);
window.addEventListener("resize", () => { if (STATE.tab === "desk" && DESK.d) drawDeskEquity(DESK.d); });
