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
  ok(!$("mode-ribbon").hidden && /cloud|snapshot/i.test($("mode-ribbon").textContent), "cloud ribbon visible (fresh or stale notice)");
  ok($("btn-briefing").disabled, "local-only discord briefing disabled in cloud mode");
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

// ---- auto desk
const hasDesk = mode !== "cloud" || !!(await (await fetch(base + "/data/snapshot.json")).json()).desk;
if (hasDesk) {
  await tab("desk", () => /\$/.test($("dk-equity").textContent) && $("dk-mini").querySelectorAll("div").length >= 6 && $("dk-ring").querySelector("svg"), "auto desk wallet, KPI tiles and signal ring render");
  ok($("dk-ring").querySelectorAll(".ring-node").length >= 3, "signal ring has coin nodes");
  ok(d.querySelectorAll("#dk-log .ln").length > 5 && d.querySelector("#dk-log .tag.OPEN, #dk-log .tag.RANK"), "decision log is populated with tagged lines");
  ok(d.querySelectorAll("#dk-feed .fcard").length >= 1, "live trades feed has cards");
  ok(d.querySelectorAll("#dk-risk .gauge").length === 3, "three risk gauges");
  ok(/PAPER MONEY/.test(d.querySelector("#tab-desk").textContent), "desk is clearly labelled paper money");
  if (mode === "live") ok(!$("dk-demo").hidden, "demo desk is flagged as synthetic");
  ok(d.querySelector("#dk-btn-tick").disabled === true, "desk controls are locked for a demo / cloud desk");
  const ring = d.querySelector("#dk-ring .ring-node"); ring.dispatchEvent(new w.MouseEvent("click", { bubbles: true }));
  ok(/ · /.test($("dk-seed-sym").textContent) && $("dk-seeds").querySelectorAll(".dk-seed").length === 5, "clicking a coin on the ring shows its five seeds");
  for (const tabName of ["coins", "tf", "trades", "equity"]) { A().deskTab(tabName); await sleep(50); }
  A().deskTab("trades");
  ok(d.querySelectorAll("#dk-pane-trades tr").length > 1, "desk trades table renders");
  w.__pwn = 0;
  const bad = JSON.parse(JSON.stringify(w.eval("DESK.d"))), evilx = `<img src=x onerror="window.__pwn=9">`;
  bad.open = [{ id: 1, symbol: evilx, tf: evilx, strategy: evilx, mode: evilx, side: evilx, entry: 1, stop: 1, tp: 2, last: 1, upnl: 0, p: .5, e_usd: 1, progress: .5, expires_ms: Date.now() + 6e5, opened_ms: Date.now() }];
  bad.closed = [{ symbol: evilx, tf: evilx, side: evilx, reason: evilx, result_r: 1, pnl: 1, hold_min: 1, closed_ms: Date.now() }]; bad.log = [{ ts: Date.now(), kind: evilx, symbol: evilx, msg: evilx }];
  bad.board = [{ key: `${evilx}|${evilx}|${evilx}`, mode: evilx, win_rate: .5, wilson: .4, n: 9, pf: 1, hold_bars: 3, live_wins: 0, live_n: 0, paused_until_ms: 0 }]; bad.notes = [evilx]; bad.seeds = { [`${evilx}|${evilx}`]: { momentum: .2, trend: .1, volume: 0, volatility: 0, consensus: .5 } };
  w.renderDesk(bad); await sleep(200);
  ok(w.__pwn === 0 && !d.querySelector('#tab-desk img[src="x"]'), "hostile desk data (symbols, strategies, log, notes) stays inert");
  w.switchTab("cmd");
}

// ---- accuracy lab + ideas strip
const hasAcc = mode !== "cloud" || !!(await (await fetch(base + "/data/snapshot.json")).json()).accuracy;
if (hasAcc) {
  await tab("accuracy", () => rows("acc-engine") >= 1 && rows("acc-ideas") === 2 && $("acc-kpis").querySelectorAll(".kpi").length === 5, "accuracy lab renders engine + idea tables");
  ok(/break.?even/i.test($("acc-notes").textContent), "accuracy notes explain break-even");
  ok(d.querySelector("#acc-engine .ci") !== null, "confidence-interval bars drawn");
} else {
  await tab("accuracy", () => /next cloud scan/i.test($("acc-engine").textContent), "old snapshot without accuracy shows a friendly waiting message");
}
if (mode === "live") ok(/DEMO DATA/.test($("acc-notes").textContent), "demo accuracy data is labelled synthetic");
ok(!/seedha|jabardasti|BUY LONG|SELL SHORT/i.test($("actionable-strip").textContent + d.querySelector("#tab-cmd").textContent), "no imperative trade-advice wording");
w.switchTab("cmd");

// ---- manual trades are separate from engine accuracy
if (mode !== "cloud") {
  w.selectSymbol("ETHUSDT"); await sleep(600);
  $("tt-entry").value = "100"; $("tt-sl").value = "98"; $("tt-tp1").value = "102"; $("tt-tp2").value = "104";
  $("tt-sl").value = "105"; await A().trackTicket();
  ok(/stop must be below/i.test($("toasts").textContent), "wrong-side levels rejected before any request");
  $("tt-sl").value = "98"; await A().trackTicket(); await sleep(900);
  ok(/MANUAL/.test($("cmd-open-body").textContent), "tracked trade shows a MANUAL badge");
  ok(/AUTO/.test($("cmd-open-body").textContent) || $("cmd-open-body").querySelectorAll("tr").length === 1, "engine signals are not hand-closable");
  $("cmd-open-body").querySelector('[data-act="closeSig"][data-out="sl"]').click(); await sleep(900);
  ok(/MANUAL/.test($("hist-body").textContent), "closed manual trade appears in history with its badge");
  $("pf-scope").value = "manual"; await w.loadAnalytics(); await sleep(300);
  ok(/Closed trades/i.test($("pf-kpis").textContent) && $("pf-kpis").querySelector(".kpi-val").textContent.trim() === "1", "portfolio scope 'manual' counts only the hand-tracked trade");
  $("pf-scope").value = "engine"; await w.loadAnalytics();
}

// ---- cloud: GitHub trigger is least-privilege and never writes the journal
if (mode === "cloud") {
  $("in-gh-repo").value = "me/repo"; $("in-gh-token").value = "ghp_" + "a".repeat(36); A().saveCloudRemote();
  ok(/Classic tokens/.test($("toasts").textContent), "classic GitHub tokens are refused");
  $("in-gh-token").value = "github_pat_" + "A".repeat(30); $("in-gh-remember").checked = false; A().saveCloudRemote();
  ok(w.sessionStorage.getItem("na_gh_token") && !w.localStorage.getItem("na_gh_token_saved"), "token is kept in sessionStorage unless 'remember' is ticked");
  const calls = [], orig = w.fetch;
  w.fetch = (u, o = {}) => String(u).includes("api.github.com") ? (calls.push([String(u), o]), Promise.resolve({ status: 204 })) : orig(u, o);
  w.selectSymbol("SOLUSDT"); $("tt-entry").value = "100"; $("tt-sl").value = "98"; $("tt-tp1").value = "102"; $("tt-tp2").value = "104";
  await A().trackTicket(); await sleep(200);
  ok(calls.length === 1 && calls[0][0].endsWith("/actions/workflows/scan.yml/dispatches") && calls[0][1].method === "POST", "manual trade is sent through workflow_dispatch");
  const sent = JSON.parse(calls[0][1].body);
  ok(sent.inputs && JSON.parse(sent.inputs.manual_signal).symbol === "SOLUSDT", "dispatch carries the validated trade JSON");
  ok(!calls.some(c => c[1].method === "PUT") && !calls.some(c => /contents/.test(c[0])), "the browser never writes files into the repository");
  w.fetch = orig;
}

// ---- command palette + shortcuts
d.dispatchEvent(new w.KeyboardEvent("keydown", { key: "k", ctrlKey: true, bubbles: true }));
ok(!$("palette").hidden, "Ctrl+K opens palette");
$("palette-input").value = "sol"; $("palette-input").dispatchEvent(new w.Event("input", { bubbles: true }));
ok([...d.querySelectorAll(".palette-item")].some(e => /Chart SOLUSDT/.test(e.textContent)), "palette finds SOL");
d.dispatchEvent(new w.KeyboardEvent("keydown", { key: "Enter", bubbles: true }));
ok(S().sym === "SOLUSDT" && $("palette").hidden, "palette Enter selects coin and closes");
d.body.dispatchEvent(new w.KeyboardEvent("keydown", { key: "3", bubbles: true }));
ok(d.querySelector(".nav-item.active").dataset.tab === "watchlist", "number shortcut switches tab (3 = Watchlist, 2 = Auto Desk)");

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
if (S().accuracy && hasAcc) {
  w.renderAccuracy({ ...S().accuracy, notes: [evil], engine: [{ strategy: evil, n: 30, wins: 20, win_rate: .66, ci_low: .5, ci_high: .8, avg_r: .3, total_r: 9, verdict: evil, vs_backtest: evil, backtest_win_rate: .5 }] });
  w.renderActionableStrip(); await sleep(200);
  ok(w.__pwn === 0 && !d.querySelector('#tab-accuracy img'), "hostile strategy names / notes stay inert in the Accuracy Lab");
}

console.log(errors.length ? "\nRuntime errors:\n - " + errors.join("\n - ") : "\n  ok  no runtime errors / console.error");
if (errors.length) fails.push("runtime errors");
console.log(fails.length ? `\nFAILED (${fails.length}): ${fails.join("; ")}` : "\nALL UI CHECKS PASSED");
process.exit(fails.length ? 1 : 0);
