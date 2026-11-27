# Changelog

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
