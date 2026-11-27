# Northline Apex Enterprise `v5.1`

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

## What is inside

**Terminal (11 views, keyboard-first: `Ctrl+K` palette, `1-9/0` views, `/` search, `R` refresh)**
Command Center (market pulse, TradingView + zoomable Apex quant chart, live order book, trade calculator) ·
Watchlist Desk · DeepPocket Radar (7-factor regime, ETF flows, news, smart-money screener) · Liquidity & OI ·
AI War Room (6 agents) · Auto-Selector · Backtest Lab · Portfolio & Journal (profit factor, expectancy, drawdown,
streaks, per-strategy) · **Risk Desk** (fee- and leverage-aware sizing, correlation matrix) · Settings & Keys ·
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
src/unified/   engine, data, web server (web.py), security.py, analytics.py, cloud.py, cli.py
src/unified/ui/  index.html, css/app.css, js/{theme,core,charts,views,app}.js
config/config.toml   universe, gates, backtest costs, execution caps, [cloud]
tests/         120+ tests (engine, security, HTTP end-to-end, cloud build)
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

## Known limits (read these)

* "Liquidity pools" are **estimates** from swing highs/lows and leverage maths, not exchange liquidation data.
* Live Binance/Bybit/TradingView behaviour cannot be exercised offline; run `check --discord` and one demo scan first.
* GitHub-hosted runners may be geo-blocked by Binance futures (HTTP 451); the data layer falls back, but demo
  orders from such a runner may be refused. Use Docker on a VPS for execution.
* The Windows run-lock (`msvcrt`) is written to the documented API but was not executed on Windows here.
