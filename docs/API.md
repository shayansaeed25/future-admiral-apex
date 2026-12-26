# REST API (local server)

All responses are JSON unless noted. Errors: `{"error": "message"}` with 4xx/5xx. POST bodies must be
`Content-Type: application/json`. When a token is configured send `X-Apex-Token: <token>` (or `Authorization: Bearer`).
Cached endpoints accept `?refresh=1` (rate limited to once per 5 s) and return `_meta: {age_s, stale}`.

| Method | Path | Notes |
|---|---|---|
| GET | `/api/health` | public; `{ok, version, mode, auth_required, readonly}` |
| GET | `/api/meta` | tape + symbol lists, timeframes, fee model, limits |
| GET | `/api/status` | uptime, providers, cache, integrations, last scan |
| GET | `/api/overview` | leaderboard, signals, config, env status (never secrets) |
| GET | `/api/tickers` | 24 h tape for `meta.tape` |
| GET | `/api/candles?symbol=&tf=&limit=` | OHLCV + EMA/BB/RSI/MACD (limit 60-500) |
| GET | `/api/orderbook?symbol=` | L2 depth, imbalance, walls |
| GET | `/api/deeppocket?tf=` | regime, ETF flows, news, screener |
| GET | `/api/watchlist` | 20-pair multi-timeframe desk |
| GET | `/api/derivatives` | funding, OI, structural liquidity ESTIMATES (see `method`) |
| GET | `/api/analytics?scope=engine\|manual\|all` | forward-test statistics (default: engine signals only) |
| GET | `/api/accuracy` | live vs break-even vs backtest, shadow-tracked idea tiers, verdicts |
| GET | `/api/correlation?tf=` | log-return correlation matrix + stacked open risk |
| GET | `/api/export.csv` | signal journal (UTF-8 BOM, formula-safe) |
| GET | `/api/audit` | last 60 audited actions |
| POST | `/api/risk` | `{equity, risk_pct, entry, stop, tp?, leverage?, apply_exec_caps?}` -> sizing |
| POST | `/api/scan` | `{force_rank?, dry_run?}` (blocked in read-only) |
| POST | `/api/backtest`, `/api/agents` | `{symbol, tf}` |
| POST | `/api/check` | `{discord?: bool}` (blocked in read-only) |
| POST | `/api/settings` | allow-listed key updates (blocked in read-only) |
| POST | `/api/signal/discord`, `/api/briefing/discord` | 4 s cooldown (blocked in read-only) |
| POST | `/api/selftest` | pipeline check on synthetic data in a throw-away store |
| POST | `/api/auth/verify` | `{ok:true}` when the token is valid |

| POST | `/api/signal/track` | `{symbol, side, entry, sl, tp2?, tp1?, tf?}` hand-tracked trade (flagged manual) |
| POST | `/api/signal/close` | `{key, outcome: tp\|sl\|expired}` manual trades only; engine signals return 400 |
| GET | `/api/desk` | Auto Paper Desk view: account, KPIs, open/closed trades, curve, decision log, ranker board, seeds, verdict |
| POST | `/api/desk/tick` | run one desk cycle now (blocked in read-only and demo) |
| POST | `/api/desk/control` | `{action: pause\|resume\|reset, confirm?: true}` (reset needs `confirm: true`) |
