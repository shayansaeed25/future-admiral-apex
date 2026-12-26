# Changelog

## 6.1.0 - Auto Paper Desk + one merged codebase
### Merge (your v6.0.0 + my 5.5)
Your repository had diverged: `v6.0.0` (partial take-profit / break-even in the backtester, 10-factor regime with playbook, FOMC calendar, fractal-pivot trap alerts,
multi-source macro) and my `5.5` (tracking fix, Accuracy Lab, journal separation, shadow tracking, security work). They were combined with a 3-way merge against the
common 5.4 ancestor: 10 conflicts, all resolved by hand, 158 tests of both lineages pass together. Where both fixed the same bug (the skipped first candle) the rules were
unified: fine candles are used when available, and the same-timeframe fallback keeps the creation candle (v6's rule). Zero-risk signals now close flat instead of dividing by zero.
Note: `partial_tp_r` (v6) exists only in the backtester; keep it 0.0 for engine signals because live tracking does not implement partial exits. The desk always ignores it.
### New: Auto Paper Desk (`desk.py`)
Autonomous paper trading, long and short, 5m/15m/30m/1h: probability shrinkage, E[PnL] and capital-turnover ranking, strict vs explore tiers, risk limits (per-trade, leverage, margin, daily loss, drawdown),
intraday time stop, full decision log, equity curve, per-coin / timeframe / strategy results, live-vs-break-even verdict. CLI: `unified desk tick|run|status|export|pause|resume|reset|replay`.
Runs on your PC (`start_desk.bat`), inside the terminal (`serve --desk`), in GitHub Actions (`desk.yml`, opt-in via `DESK_ENABLED`), or in Docker (`--profile desk`).
New **Auto Desk** dashboard tab (wallet, long vs short, risk gauges, seeds, signal ring, live trades, decision log, equity/coins/timeframes/trades, open positions, ranker, honesty panel); works on the cloud page from `data/desk.json`.
### Fixed
* **Discord message every 30 minutes:** the scan posted a heartbeat on every run (`heartbeat = "always"`). Default is now `"signals"` (only when a signal is found); `"daily"` sends one summary a day.
* The desk re-ranked every minute when no combination qualified, and retried every minute during a data outage; both now wait (6 h / 10 min).
* Bybit fallback rejected 1m/5m/30m candles; now supported. `Store.lock` takes a lock name so the desk and the scanner never block each other.
* Cloud build no longer deletes `docs/data/desk.json` (it belongs to the desk worker).
### Tests
199 Python tests (32 desk tests incl. a 2-day replay with accounting-identity and risk-limit invariants, web/CLI/cloud integration) and an extended jsdom UI smoke test (desk panels, hostile-data XSS check, live/token/cloud).

## 5.5.0 - Accuracy you can audit (Future Admiral edition)
### Accuracy / correctness
* **Fixed forward-test outcome tracking.** The tracker only examined candles that *opened* after a signal was created, so the rest of the first candle (30-60 min on 1h, hours on 4h, almost a day on 1d) was never looked at. Reproduced: a stop hit 10 minutes after creation was recorded as a take-profit (+1.9R). Signals are now evaluated on 5m/15m/1h candles (`tracking.py`), gaps through the stop fill at the open, expiry is time-based.
* **Manual desk trades no longer pollute engine accuracy.** They are flagged (`MANUAL`), excluded from win rate / expectancy / live-pause logic and from the engine's open-signal caps and cooldowns, and engine signals can no longer be "closed" by hand. Portfolio has an Engine / Manual / Both switch.
* **New Accuracy Lab** (`/api/accuracy`): live win rate with 90 % Wilson intervals vs break-even and vs each strategy's backtest; screener Tier A/B ideas are shadow-tracked (`shadow.py`) so their real hit rate becomes measurable. Verdicts need 20+ closed trades.
* Screener targets now use the engine's rule (1R / 2R, stop 1.5 ATR) so the measured plan equals the displayed plan.
### Security
* **Removed the browser-to-repository write of `state/signals.json`.** It replaced the journal with a truncated copy (last 80 closed trades, empty `seen`): lost history, duplicate Discord alerts, and an empty journal when `publish_journal=false`. Manual trades now travel as a validated `workflow_dispatch` input handled by `unified track-manual`.
* GitHub token handling: fine-grained tokens only (classic refused), kept in `sessionStorage` unless "Remember" is ticked, repo/token format validated, precise error messages.
* GitHub Pages cannot send headers: the strict CSP is now embedded as a `<meta>` tag in the published page; `api.github.com` is allowed only in the cloud build.
* The unconditional background auto-scan (it ran on every open terminal and posted Discord alerts, duplicating the cloud scanner) is now opt-in: `[live] auto_scan_minutes = 0`; when enabled it is audited and visible in System status.
* Closing/tracking a trade while a scan runs returned HTTP 500; it now waits up to 20 s, then answers 409. Windows lock file is opened without truncation.
### Data
* Kraken funding fallback treated an absolute per-hour amount as a fraction (a unit error that could read as "crowded longs"); now divided by mark price and bounds-checked.
* Hyperliquid / Kraken / macro fallbacks no longer swallow errors silently; derivative rows carry their venue.
* `smc_cvd_breakdown` / `deeppocket_whale` descriptions state that no order-flow or wallet data is used.
### UI
* Ideas strip: "LONG/SHORT idea" with an evidence line (backtest numbers or "Not backtested" + realised tier results) instead of "seedha dekh kar trade lo". The AI Check button called an undefined action and did nothing: fixed. First-run guide card, updated in-app guide, wording for GitHub Pages.
### Tooling
* `unified track-manual`, `--no-shadow`, workflow input `manual_signal`, safer `sync_from_github.bat` (backs up local state, takes the cloud copy). 30 new tests (151 total) and an extended jsdom UI smoke test (accuracy lab, manual trades, GitHub hardening).

## 5.1.0 - Enterprise hardening release
### Security (critical)
* **Fixed unauthenticated control of the terminal.** v5.0 exposed `/api/settings`, `/api/scan` and Discord posting
  with no auth, Origin or Host checks while shipping a one-click public tunnel. Verified exploit: a foreign-origin
  `text/plain` POST rewrote `.env`. Added token auth, Host/Origin/Content-Type guards, read-only mode, audit log.
* **Fixed `.env` newline injection** (values could plant `EXECUTE=true` / attacker keys). Writer is now validated, atomic and comment-preserving.
* Fixed XSS: inline handlers removed, strict CSP, all dynamic output escaped (RSS titles/links and LLM text were rendered raw).
* Secrets masking now shows only the last 4 characters; errors/logs redacted; Discord mentions defused; CSV formula injection neutralised.
### Correctness
* `analytics`, CSV export and the journal read fields that do not exist (`outcome`, `opened_at`, `closed_at`); outcomes were always "OTHER" and timestamps blank. Fixed (`status`, `created_ms`, `closed_ms`).
* JSON serialiser turned `true/false` into `1/0`.
* "Offline preview" / `--demo-data` wrote synthetic data into the real state folder. Demo now uses `state/demo`; self-test uses a throw-away store.
* Ticker tape listed different symbols in UI and server (SUI/NEAR stayed blank). The server now owns the list (`/api/meta`).
* Bybit provider silently mapped unknown timeframes to 1h; Binance futures depth used an invalid limit; synthetic order book was non-deterministic.
* Invalid query/body numbers returned HTTP 500; now 400 with a clear message. Scan lock contention returns a "busy" status instead of an error.
* Calculator ignored fees, slippage and leverage caps and used a heuristic liquidation price; replaced by one tested implementation (`analytics.position_size`).
* UI swallowed every error silently; errors now surface as toasts / a connection banner. Order-book WebSocket now reconnects with backoff and never mixes real data into demo mode.
* Windows run-lock added (`msvcrt`); `report` no longer overwrites the cloud `index.html`.
### Statistics
* Re-measured false-discovery rate with all 13 strategies: **7 of 30 pure-noise runs selected at least one setup** (docs claimed ~2/30, measured with 10 strategies). Added a pooled t-statistic gate (`min_pooled_tstat = 2.5`): **0 of 40** noise runs now select anything, structured data still detected.
* "Liquidity magnets" relabelled as estimates everywhere (UI, API `method` field, docs).
### New
* Risk Desk (position sizing incl. costs, correlation matrix, correlated-open-risk warnings), richer analytics (profit factor, expectancy, drawdown, streaks, R-Sharpe, by strategy/side/exit), System & Security view, command palette, shortcuts, auto-refresh, sortable tables, lock screen, light/dark without flash, cloud staleness banner, `doctor` and `token` commands, TTL cache with stale-on-error, gzip, ETag, health checks, Docker web profile, 55+ new tests and a jsdom UI smoke test.
### Structure
* UI split into `ui/index.html`, `css/`, `js/` modules; `web.py` split into `security.py`, `analytics.py`, `cloud.py`; package data declared so `pip install .` ships the UI; versions unified (`5.1.0`).
