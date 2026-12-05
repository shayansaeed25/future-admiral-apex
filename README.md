# Northline Apex Enterprise `v5.5` (Future Admiral edition)

Binance-first institutional crypto terminal: a backtest-ranked multi-strategy signal engine, a secured web
terminal (TradingView + order book + risk desk), Discord alerts, **Binance DEMO** execution, and a free 24/7
static dashboard for your phone. Live real-money trading is **not implemented on purpose**.

> Research and education tool. Signals are statistical candidates, not advice, and past or synthetic results
> prove the machinery, not an edge. Read [docs/VALIDATION.md](docs/VALIDATION.md) before trusting anything.

## Quick start (60 seconds)

| You want | Windows | macOS / Linux |
|---|---|---|
| Real terminal | double-click `start_terminal.bat` | `./start_terminal.sh` |
| Offline preview (synthetic data) | `start_demo.bat` | `./start_demo.sh` |
| Phone access over the internet | `start_cloudflare_tunnel.bat` | `./start_tunnel.sh` |

Needs Python 3.11+. Missing packages (`numpy`, `requests`) are installed automatically on first launch.
Run `python -m unified doctor` if anything looks wrong. Roman-Urdu guide: [docs/SETUP_URDU.md](docs/SETUP_URDU.md).

## Accuracy: measured, never promised
No software can promise accurate signals, so this one **measures** them. The **Accuracy Lab** shows, from closed forward trades only:
live win rate with a 90 % Wilson interval against the break-even win rate after costs (about 36 % for a 2R target), each strategy's
live result against its own backtest, and the realised hit rate of the screener's Tier A/B ideas, which are paper-tracked
(`shadow.py`) because nothing ever validated them. Fewer than 20 closed trades is shown as "collecting data", not as a verdict.
Your hand-tracked trades are kept separate and never count toward engine accuracy.

## What is inside

**Terminal (12 views, keyboard-first: `Ctrl+K` palette, `1-9/0` views, `/` search, `R` refresh)**
Command Center (market pulse, TradingView + zoomable Apex quant chart, live order book, trade calculator) ·
Watchlist Desk · DeepPocket Radar (7-factor regime, ETF flows, news, smart-money screener) · Liquidity & OI ·
AI War Room (6 agents) · Auto-Selector · Backtest Lab · Portfolio & Journal (profit factor, expectancy, drawdown,
streaks, per-strategy) · **Accuracy Lab** · **Risk Desk** (fee- and leverage-aware sizing, correlation matrix) · Settings & Keys ·
**System & Security** (providers, integrations, audit log).

**Engine**: 13 zero-look-ahead strategies · next-open fills with fees/slippage · Wilson lower bound · 30 % holdout ·
pooled multiple-testing guard **with a significance (t-stat) gate** · risk caps · daily-loss halt · Binance demo brackets.

**Operations**: failover data providers (Binance CDN → Bybit → Binance futures) with stale-on-error caching,
Discord briefings, GitHub Actions scanner, Cloudflare Pages snapshot, Docker, audit log, `doctor` command.

## Run modes

* **Local** - bound to `127.0.0.1` only. No token needed. Foreign `Host` / `Origin` headers are rejected.
* **Remote** (tunnel, VPS, Docker) - requires `APEX_ACCESS_TOKEN`; the server refuses to start without it.
  `python -m unified token --save` creates one. Add `--readonly` for a viewer-only deployment.
* **Cloud** - `python -m unified cloud-build` writes a static site (`site/`) fed by a JSON snapshot; the GitHub
  Action rebuilds it every 30 minutes. See [docs/CLOUD_DEPLOY_URDU.md](docs/CLOUD_DEPLOY_URDU.md).

## Security in one paragraph

Strict CSP (no inline JS), same-origin + JSON-only API, Host allow-list (anti DNS-rebinding), optional constant-time
token with brute-force lockout, validated inputs, secrets redacted from errors, `.env` writes are allow-listed,
format-checked and atomic, Discord webhook restricted to discord.com, mentions defused, CSV formula-injection
neutralised, audit log. Details and the threat model: [SECURITY.md](SECURITY.md).

## Project layout

```
src/unified/   engine, tracking.py (outcome tracking), shadow.py (idea lab), journal.py (manual trades), data, web.py, security.py, analytics.py, cloud.py, cli.py
src/unified/ui/  index.html, css/app.css, js/{theme,core,charts,views,app}.js
config/config.toml   universe, gates, backtest costs, execution caps, [cloud]
tests/         150+ tests (engine, security, HTTP end-to-end, cloud build)
tools/         ui_smoke.mjs (jsdom UI test), calibrate_fdr.py (false-discovery check)
docs/          ARCHITECTURE, API, VALIDATION, SETUP_URDU, CLOUD_DEPLOY_URDU
```

## Developing

```
make test        # python unit + HTTP end-to-end tests
make ui-test     # needs Node 18+: loads the real UI in jsdom, walks every view, tries XSS payloads
make calibrate   # false-discovery rate on pure noise (expect ~0 false picks)
make doctor      # environment check
```

## Cloud (GitHub Actions + GitHub Pages)
`.github/workflows/scan.yml` scans every 30 minutes, rebuilds `docs/` and commits `state/`. The page's optional "Run scan" button
starts that workflow through `workflow_dispatch` using a **fine-grained token limited to this repository (Actions: Read and write)**;
classic tokens are refused and the token stays in the tab unless you tick Remember. Hand-picked trades travel as a validated
workflow input, never as a file written from the browser. A public repository publishes `state/` to everyone: keep it private
(GitHub Pages then needs a paid plan) or set `[cloud] publish_journal = false` and accept that `state/` is visible.

## Known limits (read these)

* Tier A/B screener ideas are heuristics. Until the Accuracy Lab shows they beat break-even over 20+ closed trades, treat them as watch-list ideas.
* Outcome tracking is candle-based: signals are evaluated on 5m/15m/1h candles after creation (at most one fine candle unobserved). Stops and targets touched inside one candle resolve stop-first.

* "Liquidity pools" are **estimates** from swing highs/lows and leverage maths, not exchange liquidation data.
* Live Binance/Bybit/TradingView behaviour cannot be exercised offline; run `check --discord` and one demo scan first.
* GitHub-hosted runners may be geo-blocked by Binance futures (HTTP 451); the data layer falls back, but demo
  orders from such a runner may be refused. Use Docker on a VPS for execution.
* The Windows run-lock (`msvcrt`) is written to the documented API but was not executed on Windows here.
