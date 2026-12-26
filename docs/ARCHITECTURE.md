# Architecture

```
browser (ui/) --HTTP--> web.py Handler --> security.Guard --> TerminalApp --> engine / data / analytics
                                                   |                |--> TTLCache (single-flight, stale-on-error)
static host (Cloudflare Pages) <-- cloud.py <------+                '--> Store (atomic JSON) + AuditLog
```

| Module | Job |
|---|---|
| `data.py` | Providers (Binance CDN, Bybit, Binance futures), cooldown/failover, closed candles only, order book |
| `indicators.py` | Causal numpy indicators |
| `strategies.py` | 13 strategies, one contract: closed bars -> +1/-1/0 |
| `backtest.py` | Next-open fills, ATR stop/target, costs, Wilson bound, stats in R |
| `ranking.py` | Gates, holdout, pooled guard + t-stat significance gate, leaderboard |
| `engine.py` | Scan pipeline, tracker, live gate, risk caps, daily-loss halt |
| `executor.py` | Signed Binance DEMO REST, sizing, bracket orders, emergency close |
| `deeppocket.py`, `macro_etf.py`, `derivatives.py` | Regime, ETF flows/news, funding/OI/liquidity estimates |
| `agents.py` | 6-agent war room (deterministic engine, optional LLM) |
| `desk.py` | Auto Paper Desk: ranker (E[PnL], shrinkage, capital turnover), paper execution, risk limits, decision log, dashboard view, replay feed |
| `tracking.py` | Forward-test outcome tracking on fine candles (shared by engine and shadow lab) |
| `shadow.py` | Paper-tracks screener Tier A/B ideas so their accuracy can be measured |
| `journal.py` | Manual desk trades (validated, lock-waiting, never counted as engine accuracy) |
| `analytics.py` | Performance stats, correlation, position sizing, CSV (pure functions) |
| `security.py` | Guard, validators, redaction, safe `.env` writer, audit log, CSP |
| `web.py` | `TerminalApp` (logic) + HTTP handler + static UI hosting |
| `cloud.py` | Static snapshot builder |
| `state.py` | Atomic JSON writes, cross-platform run lock |
| `ui/` | `index.html`, `css/app.css`, `js/core|charts|views|app.js` (no inline JS, no build step) |

State (`state/`): `leaderboard.json`, `signals.json`, `live_stats.json`, `runs.json`, `account.json`, `audit.log`;
demo data lives in `state/demo/`.

Adding a strategy: write `fn(bars) -> int8 array`, register it in `STRATEGIES` (the no-look-ahead test covers it automatically).
Adding an endpoint: add a method on `TerminalApp`, route it in `api_get`/`api_post`, add the path to
`security.MUTATING_PATHS` if it changes state, add a test in `tests/test_web.py`.
