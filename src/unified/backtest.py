"""Bar-by-bar backtester with fees, slippage and conservative intrabar handling.

Rules (all documented because buyers will ask):
  * signal on the close of bar i, fill at the OPEN of bar i+1 (no look-ahead)
  * stop = entry -/+ atr_mult * ATR(i); target = entry +/- rr * risk
  * if a bar touches both stop and target, the STOP is assumed hit first
  * a gap through the stop fills at the open, which is worse than the stop
  * costs: taker fee and slippage charged on entry and exit, expressed in R
  * one position at a time per (symbol, timeframe, strategy)
  * a trade still open at the end of the data is not counted
"""
from __future__ import annotations

import math
from dataclasses import dataclass

import numpy as np

from . import indicators as ix
from .models import Bars, Trade


@dataclass(frozen=True)
class BacktestParams:
    atr_mult: float = 1.5
    rr: float = 2.0
    fee_bps: float = 4.0
    slippage_bps: float = 2.0
    max_hold_bars: int = 48


def run(bars: Bars, signals: np.ndarray, p: BacktestParams) -> list[Trade]:
    n = len(bars)
    a = ix.atr(bars.h, bars.l, bars.c)
    cost_frac = 2.0 * (p.fee_bps + p.slippage_bps) / 10_000.0
    trades: list[Trade] = []
    i = 0
    while i < n - 1:
        side = int(signals[i])
        if side == 0 or not np.isfinite(a[i]) or a[i] <= 0:
            i += 1
            continue
        k = i + 1
        entry = float(bars.o[k])
        risk = p.atr_mult * float(a[i])
        if risk <= 0 or entry <= 0:
            i += 1
            continue
        stop = entry - side * risk
        tp = entry + side * p.rr * risk
        exit_px, reason, j = None, "", k
        last = min(n - 1, k + p.max_hold_bars)
        for j in range(k, last + 1):
            lo, hi, op = bars.l[j], bars.h[j], bars.o[j]
            if side == 1:
                if lo <= stop:
                    exit_px, reason = (op if op < stop else stop), "SL"
                    break
                if hi >= tp:
                    exit_px, reason = tp, "TP"
                    break
            else:
                if hi >= stop:
                    exit_px, reason = (op if op > stop else stop), "SL"
                    break
                if lo <= tp:
                    exit_px, reason = tp, "TP"
                    break
        else:
            if last - k >= p.max_hold_bars:
                exit_px, reason, j = float(bars.c[last]), "TIME", last
        if exit_px is None:
            break  # still open at the end of data
        r = side * (exit_px - entry) / risk - cost_frac * entry / risk
        trades.append(Trade(side, i, k, j, entry, stop, tp, float(exit_px), float(r), reason,
                            int(bars.ts[k]), int(bars.ts[j])))
        i = j  # the next signal may be taken from the exit bar's close
    return trades


def wilson_lower(wins: int, n: int, z: float = 1.645) -> float:
    """Lower bound of the win rate (90% one-sided). Penalises lucky small samples."""
    if n == 0:
        return 0.0
    p = wins / n
    denom = 1 + z * z / n
    centre = p + z * z / (2 * n)
    margin = z * math.sqrt((p * (1 - p) + z * z / (4 * n)) / n)
    return max(0.0, (centre - margin) / denom)


def stats(trades: list[Trade]) -> dict:
    n = len(trades)
    if n == 0:
        return {"n": 0, "wins": 0, "win_rate": 0.0, "wilson": 0.0, "pf": 0.0, "expectancy": 0.0,
                "total_r": 0.0, "max_dd_r": 0.0, "avg_win": 0.0, "avg_loss": 0.0, "gp": 0.0, "gl": 0.0, "r2": 0.0}
    r = np.array([t.r for t in trades])
    wins = int((r > 0).sum())
    gp, gl = r[r > 0].sum(), -r[r < 0].sum()
    pf = float(gp / gl) if gl > 0 else (99.0 if gp > 0 else 0.0)
    curve = np.cumsum(r)
    peak = np.maximum.accumulate(np.concatenate([[0.0], curve]))[1:]
    return {
        "n": n, "wins": wins, "win_rate": wins / n, "wilson": wilson_lower(wins, n),
        "pf": min(pf, 99.0), "expectancy": float(r.mean()), "total_r": float(r.sum()),
        "max_dd_r": float((peak - curve).max()),
        "avg_win": float(r[r > 0].mean()) if wins else 0.0,
        "avg_loss": float(r[r < 0].mean()) if wins < n else 0.0,
        "gp": float(gp), "gl": float(gl), "r2": float((r * r).sum()),
    }
