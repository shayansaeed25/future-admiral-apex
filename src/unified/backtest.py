"""Bar-by-bar backtester with fees, slippage, optional partial-TP+BE, and conservative intrabar handling."""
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
    partial_tp_r: float = 0.0


def run(bars: Bars, signals: np.ndarray, p: BacktestParams) -> list[Trade]:
    n = len(bars)
    a = ix.atr(bars.h, bars.l, bars.c)
    cost_frac = 2.0 * (p.fee_bps + p.slippage_bps) / 10_000.0
    use_partial = 0.0 < p.partial_tp_r < p.rr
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
        tp1 = entry + side * p.partial_tp_r * risk if use_partial else None
        cur_stop = stop
        scaled = False
        realized_r = 0.0
        exit_px, reason, j = None, "", k
        last = min(n - 1, k + p.max_hold_bars)
        for j in range(k, last + 1):
            lo, hi, op = bars.l[j], bars.h[j], bars.o[j]
            if side == 1:
                if lo <= cur_stop:
                    exit_px = op if op < cur_stop else cur_stop
                    reason = "BE" if scaled else "SL"
                    break
                if use_partial and not scaled and tp1 is not None and hi >= tp1:
                    scaled = True
                    realized_r = 0.5 * p.partial_tp_r
                    cur_stop = entry
                if hi >= tp:
                    exit_px, reason = tp, "TP"
                    break
            else:
                if hi >= cur_stop:
                    exit_px = op if op > cur_stop else cur_stop
                    reason = "BE" if scaled else "SL"
                    break
                if use_partial and not scaled and tp1 is not None and lo <= tp1:
                    scaled = True
                    realized_r = 0.5 * p.partial_tp_r
                    cur_stop = entry
                if lo <= tp:
                    exit_px, reason = tp, "TP"
                    break
        else:
            if last - k >= p.max_hold_bars:
                exit_px, reason, j = float(bars.c[last]), "TIME", last
        if exit_px is None:
            break
        rem_weight = 0.5 if scaled else 1.0
        gross_r = realized_r + rem_weight * side * (exit_px - entry) / risk
        r = gross_r - cost_frac * entry / risk
        trades.append(Trade(side, i, k, j, entry, stop, tp, float(exit_px), float(r), reason,
                            int(bars.ts[k]), int(bars.ts[j])))
        i = j
    return trades


def wilson_lower(wins: int, n: int, z: float = 1.645) -> float:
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
                "total_r": 0.0, "max_dd_r": 0.0, "avg_win": 0.0, "avg_loss": 0.0, "gp": 0.0, "gl": 0.0,
                "r2": 0.0, "sharpe_r": 0.0}
    r = np.array([t.r for t in trades])
    wins = int((r > 0).sum())
    gp, gl = r[r > 0].sum(), -r[r < 0].sum()
    pf = float(gp / gl) if gl > 0 else (99.0 if gp > 0 else 0.0)
    curve = np.cumsum(r)
    peak = np.maximum.accumulate(np.concatenate([[0.0], curve]))[1:]
    sd = float(r.std(ddof=1)) if n >= 2 else 0.0
    return {
        "n": n, "wins": wins, "win_rate": wins / n, "wilson": wilson_lower(wins, n),
        "pf": min(pf, 99.0), "expectancy": float(r.mean()), "total_r": float(r.sum()),
        "max_dd_r": float((peak - curve).max()),
        "avg_win": float(r[r > 0].mean()) if wins else 0.0,
        "avg_loss": float(r[r < 0].mean()) if wins < n else 0.0,
        "gp": float(gp), "gl": float(gl), "r2": float((r * r).sum()),
        "sharpe_r": round(float(r.mean() / sd), 3) if sd > 1e-12 else 0.0,
    }
