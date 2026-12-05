"use strict";
/* Charts: Apex Quant candle chart (zoom/pan/crosshair), equity curve, TradingView embed, live order book. */

const STATE = {
  sym: "BTCUSDT", tf: "1h", bars: [], lastPrice: 0, lastAtr: 0, chartMode: "tv",
  theme: document.documentElement.getAttribute("data-theme") || "dark",
  ind: { ema: true, bb: false, osc: "rsi" }, zoom: { start: 0, end: 160 }, drag: { active: false, x0: 0, start0: 0, end0: 0 },
  ticketSide: "LONG", overview: null, radar: null, watchlist: null, deriv: null, obWs: null, obRetry: 0, hover: -1,
  symbols: ["BTCUSDT", "ETHUSDT", "SOLUSDT", "BNBUSDT", "XRPUSDT", "DOGEUSDT", "ADAUSDT", "AVAXUSDT", "LINKUSDT", "SUIUSDT"],
};
const isLight = () => STATE.theme === "light";
const COL = { up: "#0ecb81", dn: "#f6465d", cy: "#f0b90b", am: "#3b82f6", pu: "#a855f7" };

/* ---------------- TradingView embed (iframe, allowed by CSP frame-src) ---------------- */
function renderTradingView() {
  const box = $("tv-container"); if (!box) return;
  const interval = { "15m": "15", "1h": "60", "4h": "240", "1d": "D" }[STATE.tf] || "60";
  const theme = isLight() ? "light" : "dark", bg = isLight() ? "#ffffff" : "#0b0e11";
  box.textContent = "";
  const f = document.createElement("iframe");
  f.style.cssText = "width:100%;height:100%;border:0;";
  f.setAttribute("title", "TradingView chart for " + STATE.sym);
  f.setAttribute("referrerpolicy", "no-referrer");
  f.src = "https://s.tradingview.com/widgetembed/?frameElementId=tv_widget&symbol=" + encodeURIComponent("BINANCE:" + STATE.sym) +
    "&interval=" + interval + "&hidesidetoolbar=0&symboledit=1&saveimage=1&toolbarbg=" + encodeURIComponent(bg) +
    "&studies=RSI%40tv-basicstudies&theme=" + theme + "&style=1&timezone=Asia%2FKarachi&withdateranges=1&locale=en";
  box.appendChild(f);
}

/* ---------------- Apex Quant candle chart ---------------- */
function zoomChart(factor) {
  const n = STATE.bars.length; if (!n) return;
  const cur = STATE.zoom.end - STATE.zoom.start, len = Math.max(20, Math.min(n, Math.round(cur * factor)));
  const start = Math.max(0, STATE.zoom.end - len);
  STATE.zoom = { start, end: Math.min(n, start + len) }; drawChart();
}
function resetZoom() { const n = STATE.bars.length; STATE.zoom = { start: Math.max(0, n - 120), end: n }; drawChart(); }
const PAD = { l: 12, r: 78, t: 40, b: 24, osc: 100, gap: 16 };

function drawChart() {
  const canvas = $("main-chart");
  if (!canvas || !STATE.bars.length || STATE.chartMode !== "quant") return;
  const dpr = window.devicePixelRatio || 1, rect = canvas.parentElement.getBoundingClientRect();
  if (rect.width < 50) return;
  canvas.width = Math.floor(rect.width * dpr); canvas.height = Math.floor(rect.height * dpr);
  const ctx = canvas.getContext("2d"); if (!ctx) return;
  ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
  const W = rect.width, H = rect.height, mainH = H - PAD.t - PAD.b - PAD.osc - PAD.gap, oscTop = PAD.t + mainH + PAD.gap;
  const bars = STATE.bars.slice(STATE.zoom.start, STATE.zoom.end), n = bars.length; if (!n) return;
  const plotW = W - PAD.l - PAD.r, step = plotW / n, cw = Math.max(2, step * 0.68);
  const muted = isLight() ? "#475569" : "#94a3b8", grid = isLight() ? "rgba(15,23,42,.1)" : "rgba(148,163,184,.15)";
  let hi = -Infinity, lo = Infinity, maxV = 0;
  bars.forEach(b => {
    hi = Math.max(hi, b.h, STATE.ind.bb && b.bb_up ? b.bb_up : -Infinity); lo = Math.min(lo, b.l, STATE.ind.bb && b.bb_lo ? b.bb_lo : Infinity); maxV = Math.max(maxV, b.v);
  });
  const padY = (hi - lo) * 0.08 || 1; hi += padY; lo -= padY;
  const yOf = p => PAD.t + (hi - p) / (hi - lo) * mainH, xOf = i => PAD.l + i * step + step / 2;
  ctx.clearRect(0, 0, W, H); ctx.lineWidth = 1; ctx.font = "11.5px 'JetBrains Mono', monospace";
  for (let i = 0; i <= 5; i++) {
    const y = PAD.t + mainH / 5 * i;
    ctx.strokeStyle = grid; ctx.beginPath(); ctx.moveTo(PAD.l, y); ctx.lineTo(W - PAD.r, y); ctx.stroke();
    ctx.fillStyle = muted; ctx.fillText(fmt(hi - (hi - lo) * (i / 5)), W - PAD.r + 6, y + 4);
  }
  const volH = mainH * 0.18;
  bars.forEach((b, i) => { const vh = maxV ? b.v / maxV * volH : 0; ctx.fillStyle = b.c >= b.o ? "rgba(14,203,129,.24)" : "rgba(246,70,93,.24)"; ctx.fillRect(xOf(i) - cw / 2, PAD.t + mainH - vh, cw, vh); });
  const line = (key, col, w, dash) => {
    ctx.save(); ctx.strokeStyle = col; ctx.lineWidth = w; if (dash) ctx.setLineDash(dash); ctx.beginPath(); let s = false;
    bars.forEach((b, i) => { if (b[key] == null) return; const x = xOf(i), y = yOf(b[key]); if (!s) { ctx.moveTo(x, y); s = true; } else ctx.lineTo(x, y); });
    ctx.stroke(); ctx.restore();
  };
  if (STATE.ind.bb) { line("bb_up", "rgba(148,163,184,.6)", 1, [4, 4]); line("bb_lo", "rgba(148,163,184,.6)", 1, [4, 4]); }
  bars.forEach((b, i) => {
    const x = xOf(i), col = b.c >= b.o ? COL.up : COL.dn; ctx.strokeStyle = col; ctx.fillStyle = col; ctx.lineWidth = 1.3;
    ctx.beginPath(); ctx.moveTo(x, yOf(b.h)); ctx.lineTo(x, yOf(b.l)); ctx.stroke();
    const top = yOf(Math.max(b.o, b.c)), bot = yOf(Math.min(b.o, b.c)); ctx.fillRect(x - cw / 2, top, cw, Math.max(1.5, bot - top));
  });
  if (STATE.ind.ema) { line("ema20", COL.cy, 1.7); line("ema50", COL.am, 1.7); line("ema200", COL.pu, 1.7); }

  // Trade Ticket Entry / SL / TP1 / TP2 horizontal overlays
  const drawLvl = (pxVal, label, col, dash) => {
    const v = num(pxVal);
    if (!v || v < lo || v > hi) return;
    const y = yOf(v);
    ctx.save();
    ctx.strokeStyle = col; ctx.lineWidth = 1.25; ctx.setLineDash(dash);
    ctx.beginPath(); ctx.moveTo(PAD.l, y); ctx.lineTo(W - PAD.r, y); ctx.stroke();
    ctx.setLineDash([]);
    const tag = `${label} ${fmt(v)}`;
    const tw = Math.max(66, ctx.measureText(tag).width + 10);
    ctx.fillStyle = col; ctx.fillRect(PAD.l + 4, y - 9, tw, 17);
    ctx.fillStyle = "#0b0e11"; ctx.font = "bold 10.5px 'JetBrains Mono', monospace";
    ctx.fillText(tag, PAD.l + 9, y + 3.5);
    ctx.restore();
  };
  const elE = $("tt-entry"), elSL = $("tt-sl"), elT1 = $("tt-tp1"), elT2 = $("tt-tp2");
  if (elE && elSL) {
    drawLvl(elE.value, "ENTRY", "#f0b90b", [4, 3]);
    drawLvl(elSL.value, "SL", "#f6465d", [5, 3]);
    if (elT1) drawLvl(elT1.value, "TP1", "#0ecb81", [3, 4]);
    if (elT2) drawLvl(elT2.value, "TP2", "#0ecb81", [6, 3]);
  }

  // last-price line + tag
  const lastC = bars[n - 1].c, yl = yOf(lastC);
  ctx.save(); ctx.strokeStyle = lastC >= bars[n - 1].o ? COL.up : COL.dn; ctx.setLineDash([2, 3]); ctx.beginPath(); ctx.moveTo(PAD.l, yl); ctx.lineTo(W - PAD.r, yl); ctx.stroke(); ctx.restore();
  ctx.fillStyle = lastC >= bars[n - 1].o ? COL.up : COL.dn; ctx.fillRect(W - PAD.r, yl - 9, 72, 18); ctx.fillStyle = "#fff"; ctx.font = "bold 11px 'JetBrains Mono', monospace"; ctx.fillText(fmt(lastC), W - PAD.r + 5, yl + 4);

  // trade-ticket levels
  [[num($("tt-entry").value), COL.cy, "ENTRY"], [num($("tt-sl").value), COL.dn, "SL"], [num($("tt-tp1").value), COL.up, "TP1"], [num($("tt-tp2").value), "#059669", "TP2"]].forEach(([val, col, lbl]) => {
    if (!val || val < lo || val > hi) return; const y = yOf(val);
    ctx.save(); ctx.strokeStyle = col; ctx.lineWidth = 1.2; ctx.setLineDash([5, 4]); ctx.beginPath(); ctx.moveTo(PAD.l, y); ctx.lineTo(W - PAD.r, y); ctx.stroke(); ctx.restore();
    ctx.fillStyle = col; ctx.fillRect(W - PAD.r, y - 9, 72, 18); ctx.fillStyle = "#fff"; ctx.font = "bold 10.5px 'JetBrains Mono', monospace"; ctx.fillText(lbl, W - PAD.r + 6, y + 3.5);
  });

  // oscillator
  ctx.strokeStyle = grid; ctx.strokeRect(PAD.l, oscTop, plotW, PAD.osc);
  if (STATE.ind.osc === "rsi") {
    [70, 30].forEach(l => { const y = oscTop + (100 - l) / 100 * PAD.osc; ctx.save(); ctx.strokeStyle = "rgba(148,163,184,.35)"; ctx.setLineDash([3, 3]); ctx.beginPath(); ctx.moveTo(PAD.l, y); ctx.lineTo(W - PAD.r, y); ctx.stroke(); ctx.restore(); ctx.fillStyle = muted; ctx.font = "10.5px 'JetBrains Mono', monospace"; ctx.fillText(String(l), W - PAD.r + 6, y + 3); });
    ctx.strokeStyle = COL.pu; ctx.lineWidth = 1.8; ctx.beginPath(); let s = false;
    bars.forEach((b, i) => { if (b.rsi == null) return; const x = xOf(i), y = oscTop + (100 - b.rsi) / 100 * PAD.osc; if (!s) { ctx.moveTo(x, y); s = true; } else ctx.lineTo(x, y); }); ctx.stroke();
  } else {
    let mx = 1e-4; bars.forEach(b => { if (b.macd != null) mx = Math.max(mx, Math.abs(b.macd), Math.abs(b.macd_sig || 0), Math.abs(b.macd_hist || 0)); });
    const mid = oscTop + PAD.osc / 2;
    bars.forEach((b, i) => { if (b.macd_hist == null) return; const h = b.macd_hist / mx * PAD.osc * 0.44; ctx.fillStyle = b.macd_hist >= 0 ? "rgba(16,185,129,.55)" : "rgba(244,63,94,.55)"; ctx.fillRect(xOf(i) - cw / 2, h >= 0 ? mid - h : mid, cw, Math.abs(h)); });
    [["macd", COL.cy], ["macd_sig", COL.am]].forEach(([k, col]) => { ctx.strokeStyle = col; ctx.lineWidth = 1.5; ctx.beginPath(); let s = false; bars.forEach((b, i) => { if (b[k] == null) return; const x = xOf(i), y = mid - b[k] / mx * PAD.osc * 0.44; if (!s) { ctx.moveTo(x, y); s = true; } else ctx.lineTo(x, y); }); ctx.stroke(); });
  }

  // crosshair + HUD
  const idx = STATE.hover >= 0 && STATE.hover < n ? STATE.hover : n - 1, b = bars[idx];
  if (STATE.hover >= 0 && STATE.hover < n) {
    const x = xOf(idx); ctx.save(); ctx.strokeStyle = "rgba(14,165,233,.55)"; ctx.setLineDash([3, 3]); ctx.beginPath(); ctx.moveTo(x, PAD.t); ctx.lineTo(x, oscTop + PAD.osc); ctx.stroke();
    const y = yOf(b.c); ctx.beginPath(); ctx.moveTo(PAD.l, y); ctx.lineTo(W - PAD.r, y); ctx.stroke(); ctx.restore();
  }
  const dt = new Date(b.ts).toISOString().slice(5, 16).replace("T", " "), chg = b.o ? (b.c - b.o) / b.o * 100 : 0;
  $("ch-hud").innerHTML = `<span style="color:var(--muted)">${esc(dt)}</span><span>O <b>${fmt(b.o)}</b></span><span>H <b class="up">${fmt(b.h)}</b></span><span>L <b class="dn">${fmt(b.l)}</b></span><span>C <b class="cy">${fmt(b.c)}</b></span><span class="${cls(chg)}">${sgn(chg)}%</span>${b.rsi != null ? `<span>RSI <b style="color:var(--purple)">${b.rsi.toFixed(1)}</b></span>` : ""}`;
}

function initChartEvents() {
  const mc = $("main-chart"); if (!mc) return;
  mc.addEventListener("wheel", e => { e.preventDefault(); zoomChart(e.deltaY < 0 ? 0.82 : 1.22); }, { passive: false });
  mc.addEventListener("mousedown", e => { STATE.drag = { active: true, x0: e.clientX, start0: STATE.zoom.start, end0: STATE.zoom.end }; });
  window.addEventListener("mouseup", () => { STATE.drag.active = false; });
  mc.addEventListener("mousemove", e => {
    if (!STATE.bars.length) return;
    const rect = mc.getBoundingClientRect(), vis = STATE.zoom.end - STATE.zoom.start, plotW = rect.width - PAD.l - PAD.r;
    if (STATE.drag.active) {
      const shift = Math.round(-((e.clientX - STATE.drag.x0) / plotW) * vis), ns = Math.max(0, Math.min(STATE.bars.length - vis, STATE.drag.start0 + shift));
      STATE.zoom = { start: ns, end: ns + vis }; drawChart(); return;
    }
    STATE.hover = Math.max(0, Math.min(vis - 1, Math.floor((e.clientX - rect.left - PAD.l) / plotW * vis))); drawChart();
  });
  mc.addEventListener("mouseleave", () => { STATE.hover = -1; drawChart(); });
  let t; window.addEventListener("resize", () => { clearTimeout(t); t = setTimeout(() => { drawChart(); redrawCurves(); }, 80); });
}

/* ---------------- equity curve (backtest + forward portfolio) ---------------- */
const _curves = {};
function drawLineCurve(canvasId, vals, label) {
  _curves[canvasId] = [vals, label];
  const c = $(canvasId); if (!c) return;
  const dpr = window.devicePixelRatio || 1, rect = c.parentElement.getBoundingClientRect(); if (rect.width < 50) return;
  c.width = Math.max(200, Math.floor(rect.width * dpr)); c.height = Math.max(150, Math.floor(rect.height * dpr));
  const ctx = c.getContext("2d"); if (!ctx) return; ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
  const W = rect.width, H = rect.height, pl = 44, pr = 14, pt = 28, pb = 18;
  ctx.clearRect(0, 0, W, H);
  vals = vals && vals.length ? vals : [0];
  const mn = Math.min(0, ...vals), mx = Math.max(0.5, ...vals), rng = mx - mn || 1;
  const yOf = v => pt + (mx - v) / rng * (H - pt - pb), xOf = i => pl + i / Math.max(1, vals.length - 1) * (W - pl - pr);
  const muted = isLight() ? "#475569" : "#64748b";
  ctx.font = "11px 'JetBrains Mono', monospace"; ctx.fillStyle = muted; ctx.strokeStyle = "rgba(148,163,184,.14)"; ctx.lineWidth = 1;
  for (let i = 0; i <= 4; i++) { const v = mx - rng * i / 4, y = yOf(v); ctx.beginPath(); ctx.moveTo(pl, y); ctx.lineTo(W - pr, y); ctx.stroke(); ctx.fillText(v.toFixed(1) + "R", 4, y + 4); }
  ctx.save(); ctx.strokeStyle = "rgba(148,163,184,.5)"; ctx.setLineDash([4, 4]); ctx.beginPath(); ctx.moveTo(pl, yOf(0)); ctx.lineTo(W - pr, yOf(0)); ctx.stroke(); ctx.restore();
  const last = vals[vals.length - 1] || 0, col = last >= 0 ? COL.up : COL.dn;
  const g = ctx.createLinearGradient(0, pt, 0, H - pb); g.addColorStop(0, last >= 0 ? "rgba(16,185,129,.28)" : "rgba(244,63,94,.28)"); g.addColorStop(1, "rgba(0,0,0,0)");
  ctx.beginPath(); vals.forEach((v, i) => i ? ctx.lineTo(xOf(i), yOf(v)) : ctx.moveTo(xOf(i), yOf(v))); ctx.lineTo(xOf(vals.length - 1), yOf(0)); ctx.lineTo(xOf(0), yOf(0)); ctx.closePath(); ctx.fillStyle = g; ctx.fill();
  ctx.strokeStyle = col; ctx.lineWidth = 2.4; ctx.beginPath(); vals.forEach((v, i) => i ? ctx.lineTo(xOf(i), yOf(v)) : ctx.moveTo(xOf(i), yOf(v))); ctx.stroke();
  ctx.fillStyle = muted; ctx.font = "12.5px 'JetBrains Mono', monospace"; ctx.fillText(`${label}: ${sgn(last)}R`, pl, 17);
}
function redrawCurves() { Object.entries(_curves).forEach(([id, [v, l]]) => drawLineCurve(id, v, l)); }

/* ---------------- order book ---------------- */
function renderOrderbookData(bids, asks, provider) {
  if (!bids.length || !asks.length) return;
  const bidVol = bids.reduce((a, b) => a + b.notional, 0), askVol = asks.reduce((a, b) => a + b.notional, 0), tot = bidVol + askVol || 1;
  const imb = Number(((bidVol - askVol) / tot * 100).toFixed(1)), maxN = Math.max(...bids.map(x => x.notional), ...asks.map(x => x.notional), 1);
  const bestB = bids[0].price, bestA = asks[0].price, mid = (bestB + bestA) / 2, spread = mid ? ((bestA - bestB) / mid * 1e4).toFixed(2) : "0.00";
  const bias = imb >= 15 ? "BUY WALLS DOMINANT" : imb <= -15 ? "SELL WALLS DOMINANT" : "BALANCED BOOK", w = Math.max(5, Math.min(95, 50 + imb / 2));
  $("ob-imb-b").style.width = w + "%"; $("ob-imb-a").style.width = (100 - w) + "%";
  $("ob-bias").textContent = `${bias} (${sgn(imb, 1)}%)`; $("ob-bias").className = "pill " + (imb >= 15 ? "green" : imb <= -15 ? "rose" : "cyan");
  $("ob-spread").textContent = `Spread: ${spread} bps`; $("ob-bid-tot").textContent = `Bids $${fmt(bidVol, 0)}`; $("ob-ask-tot").textContent = `Asks $${fmt(askVol, 0)}`;
  $("ob-mid-px").textContent = fmt(mid); $("ob-prov").textContent = String(provider).toUpperCase();
  const row = (x, c, kind) => `<div class="ob-row"><div class="ob-bar ${kind}" style="width:${(x.notional / maxN * 100).toFixed(1)}%"></div><span class="${c}">${fmt(x.price)}</span><span style="text-align:right">${fmt(x.qty, 3)}</span><span style="text-align:right;color:var(--muted)">$${fmt(x.notional, 0)}</span></div>`;
  $("ob-asks").innerHTML = asks.slice(0, 8).reverse().map(a => row(a, "dn", "ask")).join("");
  $("ob-bids").innerHTML = bids.slice(0, 8).map(b => row(b, "up", "bid")).join("");
  const bw = bids.reduce((m, x) => x.notional > m.notional ? x : m, bids[0]), aw = asks.reduce((m, x) => x.notional > m.notional ? x : m, asks[0]);
  $("ob-walls").innerHTML = `🟢 Largest Bid Wall: <b>${fmt(bw.price)}</b> ($${fmt(bw.notional, 0)})<br>🔴 Largest Ask Wall: <b>${fmt(aw.price)}</b> ($${fmt(aw.notional, 0)})`;
}

function connectOrderbookWs(sym) {
  if (STATE.obWs) { STATE.obWs.onclose = null; STATE.obWs.close(); STATE.obWs = null; }
  if (NL.meta && NL.meta.mode === "DEMO_DATA") return;            // synthetic data: never mix with the real stream
  const mine = sym;
  try {
    const ws = new WebSocket(`wss://data-stream.binance.vision/ws/${encodeURIComponent(sym.toLowerCase())}@depth10@1000ms`);
    STATE.obWs = ws;
    ws.onopen = () => { STATE.obRetry = 0; };
    ws.onmessage = ev => {
      try {
        const j = JSON.parse(ev.data), map = x => ({ price: +x[0], qty: +x[1], notional: +x[0] * +x[1] });
        const bids = (j.bids || []).map(map), asks = (j.asks || []).map(map);
        if (bids.length && asks.length) renderOrderbookData(bids, asks, "BINANCE WS LIVE");
      } catch (e) { /* malformed frame */ }
    };
    ws.onclose = () => {                                           // exponential backoff reconnect (only for the current symbol)
      if (STATE.sym !== mine) return;
      const wait = Math.min(30000, 1500 * 2 ** STATE.obRetry++);
      setTimeout(() => { if (STATE.sym === mine && STATE.obWs === ws) connectOrderbookWs(mine); }, wait);
    };
  } catch (e) { console.warn("orderbook ws", e); }
}


/* ---------------- v7.0 6-Seed Orbital Strand Ring Canvas ---------------- */
let RING_PHASE = 0;
function drawStrandRing(ringData) {
  const canvas = $("ad-ring-canvas");
  if (!canvas) return;
  const rect = canvas.parentElement.getBoundingClientRect();
  if (rect.width < 60 || rect.height < 60) return;
  const dpr = window.devicePixelRatio || 1;
  canvas.width = Math.floor(rect.width * dpr);
  canvas.height = Math.floor(rect.height * dpr);
  const ctx = canvas.getContext("2d");
  if (!ctx) return;
  ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
  const W = rect.width, H = rect.height, cx = W / 2, cy = H / 2;
  const R = Math.min(W, H) * 0.36;
  ctx.clearRect(0, 0, W, H);

  const r = ringData || {};
  const side = r.side || "NEUTRAL";
  const cons = Number(r.consensus || 0);
  const seeds = r.seeds || {};
  const keys = ["momentum", "order_flow", "funding", "open_interest", "liq_map", "volatility"];
  const labels = ["MOM", "FLOW", "FUND", "OI", "LIQ", "VOL"];
  const accent = side === "LONG" ? "#0ecb81" : side === "SHORT" ? "#f6465d" : "#f0b90b";
  const glow = side === "LONG" ? "rgba(14,203,129,.22)" : side === "SHORT" ? "rgba(246,70,93,.22)" : "rgba(240,185,11,.18)";

  ctx.save();
  ctx.beginPath(); ctx.arc(cx, cy, R * 1.12, 0, Math.PI * 2);
  ctx.strokeStyle = glow; ctx.lineWidth = 14; ctx.stroke();

  const vals = keys.map(k => Number(seeds[k] || 0));
  for (let s = 0; s < 90; s++) {
    const a1 = (s / 90) * Math.PI * 2 + RING_PHASE;
    const v1 = vals[s % 6];
    const r1 = R * (0.76 + 0.24 * Math.sin(s * 0.7 + RING_PHASE * 2));
    const a2 = a1 + 1.35 + (v1 / 180);
    const r2 = R * (0.78 + 0.22 * Math.cos(s * 0.5 - RING_PHASE));
    ctx.beginPath();
    ctx.moveTo(cx + Math.cos(a1) * r1, cy + Math.sin(a1) * r1);
    ctx.quadraticCurveTo(cx + Math.cos((a1 + a2) / 2) * (R * 0.38), cy + Math.sin((a1 + a2) / 2) * (R * 0.38),
                         cx + Math.cos(a2) * r2, cy + Math.sin(a2) * r2);
    ctx.strokeStyle = v1 >= 12 ? "rgba(14,203,129,.24)" : v1 <= -12 ? "rgba(246,70,93,.24)" : "rgba(240,185,11,.16)";
    ctx.lineWidth = 0.9;
    ctx.stroke();
  }

  ctx.beginPath(); ctx.arc(cx, cy, R, 0, Math.PI * 2);
  ctx.strokeStyle = accent; ctx.lineWidth = 2.4; ctx.stroke();
  ctx.beginPath(); ctx.arc(cx, cy, R * 0.62, 0, Math.PI * 2);
  ctx.strokeStyle = "rgba(132,142,156,.28)"; ctx.lineWidth = 1.1; ctx.setLineDash([4, 4]); ctx.stroke();
  ctx.setLineDash([]);

  keys.forEach((k, idx) => {
    const ang = -Math.PI / 2 + (idx / 6) * Math.PI * 2;
    const v = Number(seeds[k] || 0);
    const nx = cx + Math.cos(ang) * R, ny = cy + Math.sin(ang) * R;
    const nc = v >= 12 ? "#0ecb81" : v <= -12 ? "#f6465d" : "#f0b90b";
    ctx.beginPath(); ctx.arc(nx, ny, 5.5, 0, Math.PI * 2);
    ctx.fillStyle = nc; ctx.fill();
    ctx.strokeStyle = "#0b0e11"; ctx.lineWidth = 1.5; ctx.stroke();
    const lx = cx + Math.cos(ang) * (R + 22), ly = cy + Math.sin(ang) * (R + 18);
    ctx.fillStyle = isLight() ? "#334155" : "#cbd5e1";
    ctx.font = "700 10px 'JetBrains Mono', monospace";
    ctx.textAlign = "center";
    ctx.fillText(`${labels[idx]} ${v >= 0 ? "+" : ""}${Math.round(v)}`, lx, ly + 3);
  });

  ctx.textAlign = "center";
  ctx.fillStyle = accent;
  ctx.font = "800 14px 'JetBrains Mono', monospace";
  ctx.fillText(String(r.verdict || "SCANNING"), cx, cy - 6);
  ctx.fillStyle = isLight() ? "#0f172a" : "#eaecef";
  ctx.font = "700 11.5px 'JetBrains Mono', monospace";
  ctx.fillText(`CONSENSUS ${cons >= 0 ? "+" : ""}${cons.toFixed(1)}`, cx, cy + 12);
  if (r.p_shrunk != null) {
    ctx.fillStyle = isLight() ? "#475569" : "#848e9c";
    ctx.font = "600 10.5px 'JetBrains Mono', monospace";
    ctx.fillText(`p=${Number(r.p_shrunk).toFixed(2)} · E=${Number(r.ev_usd || 0) >= 0 ? "+" : ""}$${Number(r.ev_usd || 0).toFixed(1)}`, cx, cy + 28);
  }
  ctx.restore();
  RING_PHASE = (RING_PHASE + 0.04) % (Math.PI * 2);
}
