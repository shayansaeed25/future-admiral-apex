"""Forward-test outcome tracking.

Why this module exists: a signal is created *inside* the candle that follows its signal bar. The old tracker only looked at
candles whose OPEN time was >= the creation time, so the rest of that first candle (30-60 min on 1h, hours on 4h, almost a
day on 1d) was never examined and a stop-out could be recorded as a take-profit. We now track on a finer timeframe
(`FINE_TF`) so the unobserved gap shrinks to at most one fine candle, and we price gaps through the stop at the open.

Rules are identical to backtest.py: stop-first when one candle touches both levels, costs charged in R.
When only same-timeframe candles are available the candle that contains the creation moment is kept (v6 rule) rather than skipped.
"""
from __future__ import annotations

import math
from typing import Any

import numpy as np

from .backtest import BacktestParams
from .models import Bars, Signal, TF_SECONDS

# signal timeframe -> finer timeframe used to evaluate it (5m is not offered by every provider; we fall back safely)
FINE_TF = {"15m": "5m", "1h": "15m", "4h": "15m", "1d": "1h"}
MAX_FINE_BARS = 1000


def resolve(s: Signal, bars: Bars, p: BacktestParams, expiry_bars: int) -> bool:
    """Update `s` in place if one of its levels (or its expiry) was reached. `bars` may be any resolution."""
    if not (s.risk > 0 and math.isfinite(s.risk)):          # degenerate levels (stop == entry, NaN): close flat instead of dividing by zero
        s.status, s.result_r, s.closed_ms = "expired", 0.0, int(bars.closed_at_ms(len(bars) - 1)) if len(bars) else s.created_ms
        return True
    cost = 2.0 * (p.fee_bps + p.slippage_bps) / 10_000.0 * s.entry / s.risk
    side = 1 if s.side == "LONG" else -1
    sig_ms = TF_SECONDS[s.tf] * 1000
    max_bars = max(1, math.ceil(expiry_bars * sig_ms / bars.tf_ms))
    if bars.tf_ms < sig_ms:     # fine candles: start with the first candle that OPENS after creation (nothing before the signal leaks in)
        idx = np.nonzero(bars.ts >= s.created_ms)[0]
    elif s.bar_ts and s.bar_ts > 0:   # same-timeframe fallback: keep the candle that contains the creation moment instead of dropping it
        idx = np.nonzero((bars.ts > s.bar_ts) & (bars.ts + bars.tf_ms > s.created_ms))[0]
    else:
        idx = np.nonzero(bars.ts + bars.tf_ms > s.created_ms)[0]
    for count, j in enumerate(idx, start=1):
        lo, hi, op = float(bars.l[j]), float(bars.h[j]), float(bars.o[j])
        if side == 1:
            hit_sl, hit_tp, gap = lo <= s.stop, hi >= s.tp, op < s.stop
        else:
            hit_sl, hit_tp, gap = hi >= s.stop, lo <= s.tp, op > s.stop
        if hit_sl:        # stop first when a candle touches both; a gap through the stop fills at the open (worse)
            fill = op if gap else s.stop
            s.status, s.result_r = "sl", side * (fill - s.entry) / s.risk - cost
        elif hit_tp:
            s.status, s.result_r = "tp", abs(s.tp - s.entry) / s.risk - cost
        elif count >= max_bars:
            s.status, s.result_r = "expired", side * (float(bars.c[j]) - s.entry) / s.risk - cost
        else:
            continue
        s.closed_ms = int(bars.closed_at_ms(j))
        return True
    return False


def tracking_bars(feed: Any, s: Signal, now_ms: int, fallback: Bars | None = None) -> Bars | None:
    """Best candles to evaluate `s` on: the finer timeframe when it covers the signal's whole life, else `fallback`."""
    fine = FINE_TF.get(s.tf)
    if feed is not None and fine:
        fine_ms = TF_SECONDS[fine] * 1000
        need = int(max(0, now_ms - s.created_ms) / fine_ms) + 3
        if need <= MAX_FINE_BARS:
            limit = min(MAX_FINE_BARS, max(60, math.ceil(need / 50) * 50))
            try:
                b = feed.candles(s.symbol, fine, limit)
                if len(b) and int(b.ts[0]) <= s.created_ms:       # covers the signal's entire life
                    return b
            except Exception:  # noqa: BLE001 - provider may not offer this interval; use the signal timeframe instead
                pass
    if fallback is not None:
        return fallback
    try:
        return feed.candles(s.symbol, s.tf, 200) if feed is not None else None
    except Exception:  # noqa: BLE001
        return None
