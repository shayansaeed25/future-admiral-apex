"use strict";
/* Northline Apex - core runtime: helpers, API client (auth + timeouts + error surfacing),
   safe event delegation (no inline JS, strict CSP), toasts and the static-cloud adapter. */

const NL = { token: "", cloud: false, snapshot: null, meta: null, health: null, offline: false, onUnlocked: null };
const ACT = {};                       // every UI action callable from data-act / data-input / data-change
const $ = id => document.getElementById(id);

/* ---------------- formatting / escaping ---------------- */
const ESC_MAP = { "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" };
const esc = s => String(s ?? "").replace(/[&<>"']/g, c => ESC_MAP[c]);
function safeUrl(u) {                 // RSS links are untrusted: allow only http(s)
  try { const x = new URL(String(u)); return (x.protocol === "https:" || x.protocol === "http:") ? x.href : "#"; } catch (e) { return "#"; }
}
const num = v => (v === null || v === undefined || v === "" || Number.isNaN(Number(v))) ? null : Number(v);
function fmt(n, d = 2) {
  const v = num(n); if (v === null) return "—";
  if (Math.abs(v) >= 1000) return v.toLocaleString(undefined, { maximumFractionDigits: 2 });
  if (Math.abs(v) >= 1) return v.toFixed(d);
  return v.toPrecision(5);
}
function fmtUsd(n, d = 0) { const v = num(n); return v === null ? "—" : "$" + v.toLocaleString(undefined, { minimumFractionDigits: d, maximumFractionDigits: d }); }
function sgn(n, d = 2) { const v = num(n); return v === null ? "—" : (v >= 0 ? "+" : "") + v.toFixed(d); }
const cls = v => ((num(v) ?? 0) >= 0 ? "up" : "dn");
function ago(iso) {
  const t = typeof iso === "number" ? iso : Date.parse(iso || "");
  if (!t) return "—";
  const s = Math.max(0, (Date.now() - t) / 1000);
  if (s < 90) return Math.round(s) + "s ago";
  if (s < 5400) return Math.round(s / 60) + "m ago";
  if (s < 172800) return Math.round(s / 3600) + "h ago";
  return Math.round(s / 86400) + "d ago";
}
function fmtTime(ms) { return ms ? new Date(Number(ms)).toISOString().replace("T", " ").slice(0, 16) + "Z" : "—"; }
function pref(key, value) {
  try { if (value === undefined) return localStorage.getItem("na_" + key); localStorage.setItem("na_" + key, value); } catch (e) { /* blocked */ }
  return null;
}
const sleep = ms => new Promise(r => setTimeout(r, ms));

/* ---------------- toasts + connection banner ---------------- */
function toast(msg, kind = "info") {
  const host = $("toasts"); if (!host) return;
  const el = document.createElement("div");
  el.className = "toast-item " + kind; el.textContent = String(msg);
  host.appendChild(el);
  while (host.children.length > 4) host.firstChild.remove();
  setTimeout(() => el.remove(), kind === "err" ? 6500 : 4200);
}
const _errAt = {};
function reportError(scope, e, quiet = false) {
  console.error("[" + scope + "]", e);
  if (quiet || (e && e.message === "Access key required")) return;
  const now = Date.now();
  if (_errAt[scope] && now - _errAt[scope] < 20000) return;     // do not spam
  _errAt[scope] = now;
  toast(scope + ": " + ((e && e.message) || e), "err");
}
function markOffline(off) {
  if (NL.offline === off) return;
  NL.offline = off;
  const b = $("conn-banner"); if (!b) return;
  b.hidden = !off;
  b.textContent = off ? "Connection to the terminal server lost. Retrying…" : "";
}

/* ---------------- lock screen / token ---------------- */
function showLock(msg) {
  const o = $("lock-overlay"); if (!o) return;
  o.hidden = false; $("lock-err").textContent = msg || ""; setTimeout(() => $("lock-token") && $("lock-token").focus(), 50);
}
ACT.unlock = async function () {
  const t = ($("lock-token").value || "").trim();
  if (!t) { $("lock-err").textContent = "Enter your access key."; return; }
  try {
    const r = await fetch("/api/auth/verify", { method: "POST", headers: { "Content-Type": "application/json", "X-Apex-Token": t }, body: "{}" });
    if (r.status === 401) { $("lock-err").textContent = "Wrong access key."; return; }
    if (r.status === 429) { $("lock-err").textContent = "Too many attempts. Wait a minute."; return; }
    if (!r.ok) { $("lock-err").textContent = "Server error (" + r.status + ")."; return; }
    NL.token = t; try { sessionStorage.setItem("na_token", t); } catch (e) { /* ignore */ }
    $("lock-overlay").hidden = true; $("lock-token").value = "";
    if (NL.onUnlocked) NL.onUnlocked();
  } catch (e) { $("lock-err").textContent = "Cannot reach the server."; }
};
function loadStoredToken() {
  const m = /[#&]token=([^&]+)/.exec(location.hash || "");
  if (m) {                                                   // launcher opens http://host/#token=...
    try { sessionStorage.setItem("na_token", decodeURIComponent(m[1])); } catch (e) { /* ignore */ }
    history.replaceState(null, "", location.pathname + location.search);
  }
  try { NL.token = sessionStorage.getItem("na_token") || ""; } catch (e) { NL.token = ""; }
}

/* ---------------- API client ---------------- */
async function api(url, opts = {}) {
  if (NL.cloud) return cloudApi(url, opts);
  const headers = { Accept: "application/json", ...(opts.headers || {}) };
  if (NL.token) headers["X-Apex-Token"] = NL.token;
  if (opts.method === "POST") headers["Content-Type"] = "application/json";
  const ctl = new AbortController();
  const timer = setTimeout(() => ctl.abort(), opts.timeout || 90000);
  let r;
  try { r = await fetch(url, { method: opts.method || "GET", headers, body: opts.body, signal: ctl.signal }); }
  catch (e) { clearTimeout(timer); markOffline(true); throw new Error(e.name === "AbortError" ? "Request timed out" : "Cannot reach the terminal server"); }
  clearTimeout(timer); markOffline(false);
  if (r.status === 401) { showLock("Session expired. Enter your access key."); throw new Error("Access key required"); }
  const j = await r.json().catch(() => ({ error: "Invalid server response" }));
  if (!r.ok) throw new Error(j.error || ("HTTP " + r.status));
  return j;
}
const post = (url, data = {}, opts = {}) => api(url, { method: "POST", body: JSON.stringify(data), ...opts });

async function downloadCsv() {
  try {
    if (NL.cloud) { window.open("data/signals.csv", "_blank", "noopener"); return; }
    const r = await fetch("/api/export.csv", { headers: NL.token ? { "X-Apex-Token": NL.token } : {} });
    if (!r.ok) throw new Error("HTTP " + r.status);
    const blob = await r.blob(), a = document.createElement("a");
    a.href = URL.createObjectURL(blob); a.download = "northline-apex-signals.csv"; document.body.appendChild(a); a.click();
    setTimeout(() => { URL.revokeObjectURL(a.href); a.remove(); }, 500);
  } catch (e) { reportError("Export", e); }
}
ACT.exportCsv = downloadCsv;

/* ---------------- static cloud adapter: /api/* answered from data/snapshot.json ---------------- */
const BINANCE_REST = "https://data-api.binance.vision";
async function cloudApi(url, opts = {}) {
  const u = new URL(url, location.href), p = u.pathname, s = NL.snapshot || {};
  if (opts.method === "POST") throw new Error("Read-only cloud dashboard: actions are available in your local terminal.");
  const need = (v, what) => { if (v === null || v === undefined) throw new Error(what + " is not in the latest snapshot yet."); return v; };
  if (p === "/api/overview") return need(s.overview, "Overview");
  if (p === "/api/meta") return need(s.meta, "Meta");
  if (p === "/api/tickers") return need(s.tickers, "Tickers");
  if (p === "/api/deeppocket") return need(s.deeppocket, "DeepPocket radar");
  if (p === "/api/watchlist") return need(s.watchlist, "Watchlist");
  if (p === "/api/derivatives") return need(s.derivatives, "Derivatives");
  if (p === "/api/analytics") return need(s.analytics, "Analytics");
  if (p === "/api/correlation") return need(s.correlation, "Correlation");
  if (p === "/api/accuracy") return need(s.accuracy, "Accuracy");
  if (p === "/api/desk") {                                   // the desk worker publishes data/desk.json more often than the scan publishes the snapshot
    try { const r = await fetch("data/desk.json?t=" + Date.now()); if (r.ok) return await r.json(); } catch (e) { /* fall back to the snapshot */ }
    return need(s.desk, "Auto Desk");
  }
  if (p === "/api/status") return { version: s.version, mode: "CLOUD_PAGES", cloud: true, built_at: s.built_at, errors: s.errors || {} };
  if (p === "/api/audit") return { entries: [] };
  if (p === "/api/candles") return cloudCandles(u.searchParams.get("symbol") || "BTCUSDT", u.searchParams.get("tf") || "1h", Number(u.searchParams.get("limit") || 240));
  if (p === "/api/orderbook") return cloudOrderbook(u.searchParams.get("symbol") || "BTCUSDT");
  throw new Error("Not available in the cloud snapshot.");
}
async function cloudCandles(symbol, tf, limit) {
  const sym = String(symbol).toUpperCase().replace(/[^A-Z0-9]/g, "");
  const r = await fetch(`${BINANCE_REST}/api/v3/klines?symbol=${encodeURIComponent(sym)}&interval=${encodeURIComponent(tf)}&limit=${Math.min(500, Math.max(60, limit + 220))}`);
  if (!r.ok) throw new Error("Binance public candles unavailable (HTTP " + r.status + ")");
  const raw = await r.json();
  const o = raw.map(k => +k[1]), h = raw.map(k => +k[2]), l = raw.map(k => +k[3]), c = raw.map(k => +k[4]), v = raw.map(k => +k[5]);
  const ind = computeIndicators(o, h, l, c);
  const start = Math.max(0, raw.length - limit);
  const bars = [];
  for (let i = start; i < raw.length; i++) {
    bars.push({ ts: raw[i][0], o: o[i], h: h[i], l: l[i], c: c[i], v: v[i], ema20: ind.ema20[i], ema50: ind.ema50[i], ema200: ind.ema200[i],
      bb_up: ind.bbUp[i], bb_lo: ind.bbLo[i], rsi: ind.rsi[i], macd: ind.macd[i], macd_sig: ind.sig[i], macd_hist: ind.macd[i] != null && ind.sig[i] != null ? ind.macd[i] - ind.sig[i] : null });
  }
  const last = c[c.length - 1];
  return { symbol: sym, tf, provider: "binance_public (browser)", count: bars.length, last_price: last, atr: ind.atr, change_pct: +((last - bars[0].c) / bars[0].c * 100).toFixed(2), bars };
}
async function cloudOrderbook(symbol) {
  const sym = String(symbol).toUpperCase().replace(/[^A-Z0-9]/g, "");
  const r = await fetch(`${BINANCE_REST}/api/v3/depth?symbol=${encodeURIComponent(sym)}&limit=12`);
  if (!r.ok) throw new Error("Order book unavailable");
  const j = await r.json();
  const map = x => ({ price: +x[0], qty: +x[1], notional: +x[0] * +x[1] });
  return { symbol: sym, bids: j.bids.map(map), asks: j.asks.map(map), provider: "binance_public" };
}
function emaArr(a, n) { const out = new Array(a.length).fill(null), k = 2 / (n + 1); let prev = null; for (let i = 0; i < a.length; i++) { if (i < n - 1) continue; prev = prev === null ? a.slice(0, n).reduce((x, y) => x + y, 0) / n : a[i] * k + prev * (1 - k); out[i] = prev; } return out; }
function computeIndicators(o, h, l, c) {
  const rsi = new Array(c.length).fill(null); let ag = 0, al = 0;
  for (let i = 1; i < c.length; i++) {
    const d = c[i] - c[i - 1], g = Math.max(d, 0), ls = Math.max(-d, 0);
    if (i <= 14) { ag += g / 14; al += ls / 14; } else { ag = (ag * 13 + g) / 14; al = (al * 13 + ls) / 14; }
    if (i >= 14) rsi[i] = al === 0 ? 100 : 100 - 100 / (1 + ag / al);
  }
  const bbUp = new Array(c.length).fill(null), bbLo = new Array(c.length).fill(null);
  for (let i = 19; i < c.length; i++) { const w = c.slice(i - 19, i + 1), m = w.reduce((x, y) => x + y, 0) / 20, sd = Math.sqrt(w.reduce((x, y) => x + (y - m) ** 2, 0) / 20); bbUp[i] = m + 2 * sd; bbLo[i] = m - 2 * sd; }
  const e12 = emaArr(c, 12), e26 = emaArr(c, 26), macd = c.map((_, i) => e12[i] != null && e26[i] != null ? e12[i] - e26[i] : null);
  const first = macd.findIndex(x => x !== null), sig = new Array(c.length).fill(null);
  if (first >= 0) { const s = emaArr(macd.slice(first), 9); s.forEach((x, i) => { sig[first + i] = x; }); }
  let atr = 0; const tr = c.map((_, i) => i ? Math.max(h[i] - l[i], Math.abs(h[i] - c[i - 1]), Math.abs(l[i] - c[i - 1])) : h[i] - l[i]);
  atr = tr.slice(-14).reduce((x, y) => x + y, 0) / 14;
  return { ema20: emaArr(c, 20), ema50: emaArr(c, 50), ema200: emaArr(c, 200), rsi, bbUp, bbLo, macd, sig, atr };
}

/* ---------------- safe event delegation (replaces inline onclick/oninput/onchange) ---------------- */
function splitArgs(s) {
  const out = []; let cur = "", q = null;
  for (const ch of s) {
    if (q) { cur += ch; if (ch === q) q = null; } else if (ch === "'" || ch === '"') { q = ch; cur += ch; }
    else if (ch === ",") { out.push(cur); cur = ""; } else cur += ch;
  }
  out.push(cur); return out;
}
function parseLit(t) {
  t = t.trim();
  if (/^'.*'$|^".*"$/.test(t)) return t.slice(1, -1);
  if (t === "true") return true; if (t === "false") return false;
  if (/^-?\d+(\.\d+)?$/.test(t)) return Number(t);
  return t;
}
function dispatch(attr, el, ev) {
  const m = /^\s*([A-Za-z_]\w*)\s*(?:\(([^)]*)\))?\s*$/.exec(el.getAttribute(attr) || "");
  if (!m) return;
  const fn = ACT[m[1]];
  if (typeof fn !== "function") { console.warn("Unknown UI action:", m[1]); return; }
  const args = m[2] !== undefined && m[2].trim() !== "" ? splitArgs(m[2]).map(parseLit) : [];
  try {
    const out = fn(...args, el, ev);
    if (out && typeof out.catch === "function") out.catch(e => reportError(m[1], e));
  } catch (e) { reportError(m[1], e); }
}
document.addEventListener("click", ev => {
  const th = ev.target.closest("th.sortable"); if (th) { sortTable(th); return; }
  const el = ev.target.closest("[data-act]"); if (!el) return;
  if (el.dataset.self && ev.target !== el) return;
  dispatch("data-act", el, ev);
});
document.addEventListener("input", ev => { const el = ev.target.closest("[data-input]"); if (el) dispatch("data-input", el, ev); });
document.addEventListener("change", ev => { const el = ev.target.closest("[data-change]"); if (el) dispatch("data-change", el, ev); });

/* ---------------- click-to-sort for every table ---------------- */
function sortTable(th) {
  const table = th.closest("table"), tb = table.tBodies[0]; if (!tb) return;
  const idx = [...th.parentNode.children].indexOf(th);
  const dir = th.classList.contains("asc") ? "desc" : "asc";
  table.querySelectorAll("th").forEach(x => x.classList.remove("asc", "desc")); th.classList.add(dir);
  const val = td => { if (!td) return ""; const t = (td.dataset.v ?? td.textContent).trim(); const n = parseFloat(t.replace(/[$,%x+\s,]/g, "")); return Number.isNaN(n) ? t.toLowerCase() : n; };
  const rows = [...tb.rows].filter(r => r.cells.length > 1);
  rows.sort((a, b) => { const x = val(a.cells[idx]), y = val(b.cells[idx]); const c = (typeof x === "number" && typeof y === "number") ? x - y : String(x).localeCompare(String(y)); return dir === "asc" ? c : -c; });
  rows.forEach(r => tb.appendChild(r));
}
function makeTablesSortable() {
  document.querySelectorAll(".tbl-wrap table:not([data-nosort]) thead th").forEach(th => th.classList.add("sortable"));
}
