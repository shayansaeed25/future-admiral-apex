// Dev-only UI smoke test (needs Node 18+ and `npm i jsdom`). Usage: node ui_smoke.mjs <live|token|cloud> <baseUrl> [token]
// It loads the real terminal in jsdom, walks every view, tries XSS payloads and checks nothing throws.
import { JSDOM, VirtualConsole, ResourceLoader } from "jsdom";

const [mode, base, token] = process.argv.slice(2);
const errors = [], fails = [];
const ok = (cond, msg) => { if (!cond) fails.push(msg); else console.log("  ok  " + msg); };
const sleep = ms => new Promise(r => setTimeout(r, ms));
const EXPECTED_NET = /\[(Chart|Order book|Ticker tape|Cloud)/;

class Loader extends ResourceLoader { fetch(url, o) { return url.startsWith(base) ? super.fetch(url, o) : Promise.resolve(Buffer.from("")); } }
const vc = new VirtualConsole();
vc.on("jsdomError", e => errors.push("jsdomError: " + e.message));
vc.on("error", (...a) => { const m = a.map(String).join(" "); if (!(mode === "cloud" && EXPECTED_NET.test(m))) errors.push("console.error: " + m); });

const dom = await JSDOM.fromURL(base + "/", {
  runScripts: "dangerously", resources: new Loader(), pretendToBeVisual: true, virtualConsole: vc,
  beforeParse(w) {
    w.fetch = (u, o = {}) => { const url = new URL(u, base + "/"); if (!url.href.startsWith(base)) return Promise.reject(new Error("offline test: " + url.host)); return fetch(url, o); };
    w.WebSocket = class { close() {} };
    w.confirm = () => true;
    w.HTMLCanvasElement.prototype.getContext = () => new Proxy({}, { get: (t, k) => k === "createLinearGradient" ? () => ({ addColorStop() {} }) : k === "measureText" ? () => ({ width: 10 }) : () => {}, set: () => true });
    w.Element.prototype.getBoundingClientRect = () => ({ width: 900, height: 520, left: 0, top: 0, right: 900, bottom: 520 });
  },
});
const w = dom.window, d = w.document, $ = id => d.getElementById(id);
const S = () => w.eval("STATE"), A = () => w.eval("ACT");   // top-level const/let are not window properties
const until = async (fn, ms = 20000) => { const t = Date.now(); while (Date.now() - t < ms) { try { if (fn()) return true; } catch (e) { /* retry */ } await sleep(100); } return false; };
const rows = id => $(id).querySelectorAll("tr").length;
console.log(`UI smoke [${mode}] ${base}`);

if (mode === "token") {
  ok(await until(() => !$("lock-overlay").hidden), "lock screen shown without token");
  $("lock-token").value = "wrong"; A().unlock(); await sleep(600);
  ok(/Wrong/.test($("lock-err").textContent), "wrong key rejected");
  $("lock-token").value = token; A().unlock();
  ok(await until(() => $("lock-overlay").hidden && $("ticker-strip").querySelector(".t-chip")), "correct key unlocks and loads data");
}

ok(await until(() => $("ticker-strip").querySelector(".t-chip") || mode === "cloud"), "ticker tape rendered");
ok(await until(() => $("k-sel").textContent !== "—" && $("k-sel").textContent !== ""), "overview KPIs populated");
ok(await until(() => rows("cmd-setups-body") > 0), "qualified setups table has rows");
ok(!d.querySelector("[onclick],[oninput],[onchange]"), "no inline event handlers in DOM");
if (mode === "cloud") {
  ok(!$("mode-ribbon").hidden && /cloud/i.test($("mode-ribbon").textContent), "cloud ribbon visible");
  ok($("btn-scan").disabled && $("btn-rerank").disabled, "write actions disabled in cloud mode");
}
if (mode === "live") ok(/DEMO MODE/.test($("mode-ribbon").textContent), "demo ribbon visible");

// ---- walk every tab
const tab = async (name, check, label) => { w.switchTab(name); ok(await until(check, 15000), label); };
await tab("watchlist", () => rows("wl-body") >= 5 && !/Could not/.test($("wl-body").textContent), "watchlist rows");
await tab("radar", () => $("dp-factors").querySelectorAll(".factor-row").length >= 3 && rows("dp-screener-body") > 0, "radar factors + screener");
await tab("liquidity", () => rows("deriv-body") > 0, "liquidity table");
ok(/estimate/i.test(d.body.textContent), "liquidity labelled as ESTIMATE");
await tab("selector", () => rows("sel-registry") >= 10, "strategy registry");
await tab("portfolio", () => $("pf-kpis").querySelectorAll(".kpi").length === 8, "portfolio KPI strip");
await tab("risk", () => $("cr-grid").querySelector("table") || /Not enough|snapshot/.test($("cr-grid").textContent), "correlation matrix");
await tab("system", () => $("sy-kpis").querySelectorAll(".kpi").length >= 2, "system KPIs");
await tab("settings", () => true, "settings tab");
await tab("cmd", () => true, "back to command center");

if (mode !== "cloud") {
  $("ai-sym").value = "BTCUSDT"; w.runWarRoom();
  ok(await until(() => $("ai-output").querySelectorAll(".agent-card").length === 6, 40000), "war room renders 6 agents");
  w.runBacktest();
  ok(await until(() => rows("bt-body") >= 10, 60000), "backtest table rows");
  // risk desk (server) + local ticket mirror
  w.switchTab("risk");
  $("rk-entry").value = "100"; $("rk-stop").value = "95"; $("rk-tp").value = "112"; w.calcRisk();
  ok(await until(() => $("rk-out").querySelectorAll(".rk-cell").length >= 8), "risk desk result rendered");
  const body = { equity: 10000, risk_pct: 1, leverage: 10, entry: 100, stop: 95, tp: 112 };
  const headers = { "Content-Type": "application/json", ...(token ? { "X-Apex-Token": token } : {}) };
  for (const c of [body, { ...body, stop: 108, tp: 90, leverage: 5 }, { ...body, equity: 500, risk_pct: 5, leverage: 2 }]) {
    const srv = await (await fetch(base + "/api/risk", { method: "POST", headers, body: JSON.stringify(c) })).json();
    const loc = w.sizeLocal({ equity: c.equity, riskPct: c.risk_pct, entry: c.entry, stop: c.stop, tp: c.tp, leverage: c.leverage });
    const same = ["qty", "notional", "risk_amount", "liq_price_est", "rr_net"].every(k => Math.abs(srv[k] - loc[k]) < 1e-3 * Math.max(1, Math.abs(srv[k])));
    ok(same, `client sizing == server sizing (${c.stop > c.entry ? "short" : "long"}, lev ${c.leverage})`);
  }
}

// ---- command palette + shortcuts
d.dispatchEvent(new w.KeyboardEvent("keydown", { key: "k", ctrlKey: true, bubbles: true }));
ok(!$("palette").hidden, "Ctrl+K opens palette");
$("palette-input").value = "sol"; $("palette-input").dispatchEvent(new w.Event("input", { bubbles: true }));
ok([...d.querySelectorAll(".palette-item")].some(e => /Chart SOLUSDT/.test(e.textContent)), "palette finds SOL");
d.dispatchEvent(new w.KeyboardEvent("keydown", { key: "Enter", bubbles: true }));
ok(S().sym === "SOLUSDT" && $("palette").hidden, "palette Enter selects coin and closes");
d.body.dispatchEvent(new w.KeyboardEvent("keydown", { key: "3", bubbles: true }));
ok(d.querySelector(".nav-item.active").dataset.tab === "radar", "number shortcut switches tab");

// ---- click delegation
w.switchTab("watchlist"); await until(() => d.querySelector("#wl-body .sym-link"));
const link = d.querySelector("#wl-body .sym-link"); const want = link.dataset.sym; link.click();
ok(S().sym === want, "data-act delegation: clicking a symbol selects it");

// ---- XSS: hostile data must stay inert
w.__pwn = 0;
const evil = `<img src=x onerror="window.__pwn=1">`;
w.renderRadar({ regime: { score: 5, label: evil, components: { a: { label: evil, score: 10, detail: evil } }, news: [{ title: evil, link: "javascript:window.__pwn=2", sentiment: evil, source: evil }], etf: {}, macro: { tape: evil } }, screener: [{ symbol: `X'");window.__pwn=3;//`, side: evil, tier: evil, quality: evil, vol_ratio: evil, rsi: evil, triggers: [evil], price: 1 }] });
S().watchlist = { breadth: {}, high_alerts: [evil], rows: [{ symbol: `A'"><svg onload=window.__pwn=4>`, price: 1, d1: evil, h4: evil, h1: evil, note: evil }] };
w.switchTab("watchlist"); w.renderWatchlist();
w.renderOverview({ ...S().overview, leaderboard: { ...S().overview.leaderboard, selected: [], active_strategies: [{ strategy: evil, passed: 1, win_rate: 0.5, pf: 1, avg_r: 0.1 }], kicked_strategies: [] },
  signals: { open: [{ symbol: evil, side: evil, strategy: evil, entry: 1, stop: 1, tp: 1 }], history: [] }, strategies: [{ id: evil, origin: evil, description: evil, warmup: 1 }] });
await sleep(300);
ok(w.__pwn === 0, "no script executed from hostile data");
ok(!d.querySelector('img[src="x"], svg[onload]'), "hostile markup was escaped, not parsed");
const a = d.querySelector("#dp-news a"); ok(a && a.getAttribute("href") === "#", "javascript: news link neutralised");
w.renderRadar({ ...S().radar });                               // restore

console.log(errors.length ? "\nRuntime errors:\n - " + errors.join("\n - ") : "\n  ok  no runtime errors / console.error");
if (errors.length) fails.push("runtime errors");
console.log(fails.length ? `\nFAILED (${fails.length}): ${fails.join("; ")}` : "\nALL UI CHECKS PASSED");
process.exit(fails.length ? 1 : 0);
