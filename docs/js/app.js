"use strict";
/* App shell: boot sequence, live/cloud/locked detection, command palette, shortcuts, auto-refresh. */

/* ---------------- mode chrome (ribbon, disabled buttons, cloud pill) ---------------- */
function applyModeChrome() {
  const m = NL.meta || {}, rib = $("mode-ribbon"); let msg = "", kind = "";
  const lockBtns = ["btn-scan", "btn-rerank", "btn-briefing"];
  if (NL.cloud) {
    const s = NL.snapshot || {}, ageMin = s.built_at ? (Date.now() - Date.parse(s.built_at)) / 60000 : null, stale = ageMin !== null && ageMin > (s.stale_after_min || 90);
    $("cloud-pill").hidden = false; $("cloud-pill").style.display = "inline-flex"; $("cloud-pill").textContent = `☁️ CLOUD · synced ${ago(s.built_at)}`;
    msg = stale ? `Snapshot is ${Math.round(ageMin / 60)}h old: the scheduled GitHub Action may have failed. Check the Actions tab of your repository.` : `Public cloud snapshot (read-only). Built ${ago(s.built_at)}. Live prices are streamed directly from Binance.`;
    if (s.journal_public) msg += " The signal journal is part of this public site.";
    kind = stale ? "bad" : "info"; setText("mode-name", "CLOUD_24x7");
  } else if (m.mode === "DEMO_DATA") { msg = "DEMO MODE: all prices and signals are synthetic. Nothing on this screen is real market data."; }
  else if (m.readonly) { msg = "Read-only terminal: scanning, settings and Discord actions are disabled on this deployment."; kind = "info"; }
  rib.hidden = !msg; rib.textContent = msg; rib.className = "ribbon " + kind;
  if (NL.cloud) {
    const b1 = $("btn-scan"), b2 = $("btn-rerank"), b3 = $("btn-briefing");
    if (b1) { b1.disabled = false; b1.title = "Trigger 24/7 Cloud Scan on GitHub Actions"; b1.onclick = e => { e.stopImmediatePropagation(); triggerCloudGithubScan(false); }; }
    if (b2) { b2.disabled = false; b2.title = "Trigger Cloud Force Re-Rank on GitHub Actions"; b2.onclick = e => { e.stopImmediatePropagation(); triggerCloudGithubScan(true); }; }
    if (b3) { b3.disabled = true; b3.title = "Discord briefings are sent automatically by GitHub Actions"; }
  } else if (readOnly()) {
    lockBtns.forEach(id => { const b = $(id); if (b) { b.disabled = true; b.title = "Read-only deployment"; } });
  }
  document.querySelectorAll('[data-act="saveSettings"],[data-act^="checkConnections"],[data-act="runSelfTest"],[data-act="postTicketDiscord"]').forEach(b => { b.disabled = !!readOnly(); });
}

/* ---------------- command palette ---------------- */
let palSel = 0, palItems = [];
function paletteCommands(q) {
  const t = q.trim().toLowerCase(), out = [];
  TABS.forEach(([id, name]) => out.push({ label: "Go to " + name, hint: "view", run: () => switchTab(id), key: name.toLowerCase() }));
  [["Run scan", () => ACT.triggerScan(false, $("btn-scan"))], ["Force re-rank", () => ACT.triggerScan(true, $("btn-rerank"))], ["Refresh current view", refreshCurrent], ["Toggle light / dark theme", ACT.toggleTheme],
    ["Export signals CSV", downloadCsv], ["Open Roman-Urdu guide", ACT.openGuide], ["Send Discord briefing", ACT.sendBriefing]].forEach(([l, f]) => out.push({ label: l, hint: "action", run: f, key: l.toLowerCase() }));
  const syms = new Set(STATE.symbols);
  const typed = t.toUpperCase().replace(/[^A-Z0-9]/g, ""); if (typed.length >= 2) syms.add(typed.endsWith("USDT") ? typed : typed + "USDT");
  syms.forEach(s => out.push({ label: "Chart " + s, hint: "coin", run: () => { selectSymbol(s); switchTab("cmd"); }, key: s.toLowerCase() }));
  return t ? out.filter(i => i.key.includes(t) || i.label.toLowerCase().includes(t)).slice(0, 12) : out.slice(0, 12);
}
function renderPalette() {
  palItems = paletteCommands($("palette-input").value); palSel = Math.min(palSel, Math.max(0, palItems.length - 1));
  $("palette-list").innerHTML = palItems.map((it, i) => `<div class="palette-item ${i === palSel ? "sel" : ""}" data-i="${i}"><span>${esc(it.label)}</span><small>${esc(it.hint)}</small></div>`).join("") || `<div class="empty" style="padding:14px">No matches.</div>`;
}
ACT.openPalette = () => { $("palette").hidden = false; $("palette-input").value = ""; palSel = 0; renderPalette(); setTimeout(() => $("palette-input").focus(), 10); };
ACT.closePalette = () => { $("palette").hidden = true; };
function runPalette(i) { const it = palItems[i]; if (!it) return; ACT.closePalette(); try { const r = it.run(); if (r && r.catch) r.catch(e => reportError("Command", e)); } catch (e) { reportError("Command", e); } }

/* ---------------- auto refresh ---------------- */
let autoTimer = null;
ACT.setAutoRefresh = el => {
  const s = Number(el.value) || 0; pref("auto", String(s)); clearInterval(autoTimer);
  if (s) autoTimer = setInterval(() => { if (!document.hidden && !NL.offline) refreshCurrent(); }, s * 1000);
  if (s) toast(`Auto-refresh every ${s >= 60 ? s / 60 + " min" : s + " s"}.`, "ok");
};

/* ---------------- keyboard ---------------- */
document.addEventListener("keydown", e => {
  const typing = /^(INPUT|TEXTAREA|SELECT)$/.test((e.target.tagName || ""));
  if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === "k") { e.preventDefault(); $("palette").hidden ? ACT.openPalette() : ACT.closePalette(); return; }
  if (!$("palette").hidden) {
    if (e.key === "Escape") ACT.closePalette();
    else if (e.key === "ArrowDown") { e.preventDefault(); palSel = Math.min(palItems.length - 1, palSel + 1); renderPalette(); }
    else if (e.key === "ArrowUp") { e.preventDefault(); palSel = Math.max(0, palSel - 1); renderPalette(); }
    else if (e.key === "Enter") { e.preventDefault(); runPalette(palSel); }
    return;
  }
  if (e.key === "Escape") { ACT.closeGuide(); return; }
  if (typing || e.ctrlKey || e.metaKey || e.altKey) return;
  if (e.key === "/") { e.preventDefault(); $("quick-search").focus(); }
  else if (e.key.toLowerCase() === "r") refreshCurrent();
  else if (/^[0-9]$/.test(e.key)) { const t = TABS[(Number(e.key) + 9) % 10]; if (t) switchTab(t[0]); }
});
document.addEventListener("input", e => { if (e.target.id === "palette-input") { palSel = 0; renderPalette(); } });
document.addEventListener("click", e => { const it = e.target.closest(".palette-item"); if (it) runPalette(Number(it.dataset.i)); });

/* ---------------- boot ---------------- */
async function detectMode() {
  try {
    const r = await fetch("/api/health", { headers: { Accept: "application/json" } });
    if ((r.headers.get("content-type") || "").includes("json")) { const h = await r.json(); if (h && h.ok === true) { NL.health = h; return "live"; } }
  } catch (e) { /* no local API: static host */ }
  return "cloud";
}
async function loadMeta() {
  try { NL.meta = await api("/api/meta"); } catch (e) { if (e.message === "Access key required") throw e; reportError("Meta", e, true); NL.meta = NL.meta || {}; }
  if (NL.meta.symbols && NL.meta.symbols.length) { STATE.symbols = NL.meta.symbols; initSelects(); }
  if (NL.meta.max_leverage) $("tt-lev").value = NL.meta.max_leverage;
}
async function startApp() {
  await loadMeta();
  applyModeChrome(); loadOverview(); loadTickers(); loadChart(); loadOrderbook(); connectOrderbookWs(STATE.sym); loadDeepPocket(false); loadDerivatives(false);
  setInterval(loadTickers, NL.cloud ? 15000 : 20000); setInterval(loadOrderbook, 15000);
  const a = pref("auto"); if (a && ["30", "60", "300"].includes(a)) { $("auto-refresh").value = a; ACT.setAutoRefresh($("auto-refresh")); }
  const m = /^#\/(\w+)/.exec(location.hash || ""); if (m) switchTab(m[1]);
}
async function bootstrap() {
  loadStoredToken(); tickClocks(); setInterval(tickClocks, 1000);
  STATE.theme = pref("theme") || STATE.theme;
  initSelects(); initChartEvents(); makeTablesSortable();
  document.querySelectorAll(".nav-item").forEach(b => b.addEventListener("click", () => switchTab(b.dataset.tab)));
  applyTheme();
  const mode = await detectMode(); NL.cloud = mode === "cloud";
  if (NL.cloud) {
    try { NL.snapshot = await (await fetch("data/snapshot.json?t=" + Date.now())).json(); } catch (e) { reportError("Cloud snapshot", e); }
    NL.meta = (NL.snapshot && NL.snapshot.meta) || {}; return startApp();
  }
  NL.onUnlocked = () => startApp().catch(e => reportError("Start", e));
  if (NL.health && NL.health.auth_required && !NL.token) { showLock(); return; }
  try { await startApp(); } catch (e) { if (e.message !== "Access key required") reportError("Start", e); }
}
bootstrap();
