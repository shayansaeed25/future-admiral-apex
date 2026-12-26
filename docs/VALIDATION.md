# Validation notes

What was verified (offline, synthetic data, 120+ automated tests, jsdom UI smoke test for live / token / cloud modes):

* Indicators against hand-computed values; strategies never use future bars (with a negative-control cheater test).
* Backtester: TP, SL, same-candle touch = stop, gap through stop, next-open fill, time exit, open trade at end ignored, costs in R.
* Executor against a mocked Binance: order sequence, rounding, algo-order parameters, stop retry, emergency close,
  refusal of non-demo hosts, stale-signal rejection, sizing caps.
* Engine end to end: ranking, dedupe, stale bars, dry run, demo execution success/failure, daily loss halt, live gate,
  tracker outcomes, error heartbeat.

False-discovery calibration (pure random walks, 18 symbols x 13 strategies per run, shipped gates, `make calibrate`):

| Version | Runs that selected at least one setup on noise | Notes |
|---|---|---|
| <= 5.0 (docs said "about 2 of 30", measured with 10 strategies) | **7 / 30** re-measured with 13 strategies | per-combo gates alone pass ~3-4 % of combos; the pooled PF/expectancy guard was too weak |
| 5.1 (`min_pooled_tstat = 2.5`) | **0 / 40** | noise tops out near t = 1.9; real structure in the synthetic regimes scores t = 2.6 - 7.6 |

This is single-timeframe noise; production scans 3 timeframes, so keep the t-stat gate on.

NOT verified here (no network in the build environment):

* Live Binance responses (public data, demo account, algo-order replies). Run `python -m unified check --discord`
  and a first demo scan, and read the result before relying on it.
* Real-market profitability. Synthetic regimes prove the machinery, not an edge.
* GitHub-hosted runners can receive HTTP 451 from Binance futures; the data layer falls back to spot candles,
  but demo ORDERS from a US-hosted runner may be refused. Use Docker on a VPS for execution.
* Browsers: the UI is exercised in jsdom (DOM, events, XSS payloads, CSP-compatibility of markup), not in Chrome/Firefox.
  TradingView embed and Binance WebSockets cannot run offline.
* Windows-specific code (`msvcrt` run lock, `.bat` launchers) was written to the documented behaviour but not executed on Windows here.


## Forward-test integrity (5.5)
* Outcome tracking evaluates a signal on the finest practical candles after its creation (`tracking.py`). Regression tests reproduce the old failure
  (stop inside the first candle recorded as a win) and the gap-through-stop fill. Residual: at most one fine candle (5-15 min) after creation is unobserved,
  and a candle that touches both levels resolves stop-first.
* `accuracy_report()` compares live results with break-even (`(1+c)/(rr+1)`, about 36 % for 2R) and with each strategy's pooled backtest win rate using 90 % Wilson
  intervals; verdicts need 20+ closed trades. These are still small samples: an interval that touches break-even means "not proven", not "bad".
* Screener Tier A/B ideas were never backtested; they are shadow-tracked and reported separately. Funding/OI/liquidity values mix venues (Binance, Bybit, Hyperliquid, Kraken) and are estimates.


## Auto Paper Desk (6.1)
* Verified (synthetic, offline): the desk's accounting identity (`start + realised + unrealised = equity`) at every checkpoint of a 2-day replay, that no risk limit (positions, margin, risk per trade, one position per coin,
  hold time) is ever exceeded, that a candle is evaluated once, that opposite signals cancel, that negative-EV candidates never trade, daily/drawdown halts, and that a provider outage never corrupts state.
* NOT verified: profitability. On synthetic data with built-in trends some combinations make money by construction; that says nothing about real markets. Real 5m-1h results are dominated by costs: a 2R target needs about
  36 % wins just to break even after 12 bps of round-trip cost, funding and spikes in slippage are not modelled, and `explore` combinations are selected on the same history that ranks them.
* The profit screenshots in the videos you shared (hundreds of thousands of dollars, 66-67 % win rates) cannot be checked from a video and should be treated as marketing. Their ideas that are sound and implemented here:
  expected value per trade, ranking by capital turnover, probability shrinkage toward a baseline. Their Polymarket "Up/Down" strategies (pair ladders, settlement-floor hedging) trade binary contracts and need Polymarket's order book; they are not part of this Binance-style desk.
* Use `unified desk replay` (needs internet) for an indicative run on recent real candles, then let the desk run forward for at least a few hundred trades before believing any number.
