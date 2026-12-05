"""Strategy library. Each strategy maps closed bars to a signal array.

signals[i] = +1 (long), -1 (short) or 0, decided with data up to and including bar i.
The entry fills at the open of bar i+1 (see backtest.py). Every strategy is tested for
look-ahead: the value at i must not change if later bars are removed.

Origins:
  Northline      7 trend / momentum / mean-reversion rules
  FutureAdmiral  2 pullback + range-breakout setups (with v5.0 anti-climax guard)
  DeepPocket     4 whale-volume + Smart Money Concepts (Liquidity Sweep, CVD Breakdown, EMA20 Pullback)
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Callable

import numpy as np

from . import indicators as ix
from .models import Bars


@dataclass(frozen=True)
class Strategy:
    id: str
    origin: str
    description: str
    fn: Callable[[Bars], np.ndarray]
    warmup: int = 60


def _out(n: int) -> np.ndarray:
    return np.zeros(n, dtype=np.int8)


def _combine(long: np.ndarray, short: np.ndarray, warmup: int) -> np.ndarray:
    long = np.nan_to_num(long.astype(float)).astype(bool)
    short = np.nan_to_num(short.astype(float)).astype(bool)
    out = _out(len(long))
    out[long & ~short] = 1
    out[short & ~long] = -1
    out[:warmup] = 0
    return out


def _cross_up(a, b):
    return (a > b) & (ix.shift(a) <= ix.shift(b))


def _cross_down(a, b):
    return (a < b) & (ix.shift(a) >= ix.shift(b))


def ema_cross(b: Bars) -> np.ndarray:
    f, s = ix.ema(b.c, 9), ix.ema(b.c, 21)
    a = ix.adx(b.h, b.l, b.c)
    trend = a >= 20
    return _combine(_cross_up(f, s) & trend, _cross_down(f, s) & trend, 60)


def macd_cross(b: Bars) -> np.ndarray:
    line, sig = ix.macd(b.c)
    base = ix.ema(b.c, 100)
    return _combine(_cross_up(line, sig) & (b.c > base), _cross_down(line, sig) & (b.c < base), 120)


def rsi_reversion(b: Bars) -> np.ndarray:
    r = ix.rsi(b.c, 14)
    pr = ix.shift(r)
    return _combine((pr < 30) & (r >= 30), (pr > 70) & (r <= 70), 30)


def bollinger_breakout(b: Bars) -> np.ndarray:
    mid, up, lo = ix.bollinger(b.c, 20, 2.0)
    vavg = ix.shift(ix.sma(b.v, 20))
    vol = b.v > 1.2 * vavg
    return _combine((b.c > up) & (ix.shift(b.c) <= ix.shift(up)) & vol,
                    (b.c < lo) & (ix.shift(b.c) >= ix.shift(lo)) & vol, 40)


def bollinger_reversion(b: Bars) -> np.ndarray:
    mid, up, lo = ix.bollinger(b.c, 20, 2.0)
    r = ix.rsi(b.c, 14)
    long = (ix.shift(b.c) < ix.shift(lo)) & (b.c > lo) & (r < 45)
    short = (ix.shift(b.c) > ix.shift(up)) & (b.c < up) & (r > 55)
    return _combine(long, short, 40)


def supertrend_flip(b: Bars) -> np.ndarray:
    d = ix.supertrend(b.h, b.l, b.c, 10, 3.0)
    pd = np.roll(d, 1)
    pd[0] = 0
    return _combine((d == 1) & (pd == -1), (d == -1) & (pd == 1), 30)


def donchian_breakout(b: Bars) -> np.ndarray:
    hi = ix.shift(ix.rolling_max(b.h, 20))
    lo = ix.shift(ix.rolling_min(b.l, 20))
    a = ix.adx(b.h, b.l, b.c)
    return _combine((b.c > hi) & (a >= 18), (b.c < lo) & (a >= 18), 45)


def _trend_state(b: Bars, e20, e50) -> np.ndarray:
    """FutureAdmiral trend_state on one timeframe: +1 / -1 / 0."""
    slope = e50 - ix.shift(e50, 6)
    up = (b.c > e50) & (e20 > e50) & (slope > 0)
    dn = (b.c < e50) & (e20 < e50) & (slope < 0)
    return np.where(up, 1, np.where(dn, -1, 0))


def admiral_pullback(b: Bars) -> np.ndarray:
    e20, e50 = ix.ema(b.c, 20), ix.ema(b.c, 50)
    a = ix.atr(b.h, b.l, b.c)
    r = ix.rsi(b.c)
    lmin, hmax = ix.rolling_min(b.l, 8), ix.rolling_max(b.h, 8)
    ts = _trend_state(b, e20, e50)
    long = ((lmin <= e20 + 0.25 * a) & (lmin >= e50 - 0.5 * a) & (b.c > e20) & (b.c > b.o)
            & ~((b.c - e20) > 1.5 * a) & (r >= 40) & (r <= 68) & (e20 > e50) & (ts == 1))
    short = ((hmax >= e20 - 0.25 * a) & (hmax <= e50 + 0.5 * a) & (b.c < e20) & (b.c < b.o)
             & ~((e20 - b.c) > 1.5 * a) & (r >= 32) & (r <= 60) & (e20 < e50) & (ts == -1))
    return _combine(long, short, 60)


def admiral_breakout(b: Bars) -> np.ndarray:
    """FutureAdmiral 24-bar breakout with v5.0 anti-climax exhaustion guard."""
    e20 = ix.ema(b.c, 20)
    a = ix.atr(b.h, b.l, b.c)
    r = ix.rsi(b.c)
    adx_ = ix.adx(b.h, b.l, b.c)
    hi24 = ix.shift(ix.rolling_max(b.h, 24))
    lo24 = ix.shift(ix.rolling_min(b.l, 24))
    vavg = ix.shift(ix.sma(b.v, 20))
    with np.errstate(divide="ignore", invalid="ignore"):
        vol_ratio = np.where(vavg > 0, b.v / vavg, 0.0)
    rng = b.h - b.l
    body = np.abs(b.c - b.o)
    common = (vol_ratio >= 1.5) & (rng > 0) & (body >= 0.5 * rng) & (adx_ >= 18)
    # v5.0 Anti-Climax Guard: avoid chasing 4.5x+ climax exhaustion candles
    no_climax_long = ~((vol_ratio >= 4.5) & (r >= 64.5))
    no_climax_short = ~((vol_ratio >= 4.5) & (r <= 35.5))
    long = (b.c > hi24) & ((b.c - e20) <= 2.2 * a) & (r <= 75) & (b.c > b.o) & common & no_climax_long
    short = (b.c < lo24) & ((e20 - b.c) <= 2.2 * a) & (r >= 25) & (b.c < b.o) & common & no_climax_short
    return _combine(long, short, 60)


def deeppocket_whale(b: Bars) -> np.ndarray:
    mid, _, _ = ix.bollinger(b.c, 20, 2.0)
    e9, e21 = ix.ema(b.c, 9), ix.ema(b.c, 21)
    r = ix.rsi(b.c)
    vavg = ix.shift(ix.sma(b.v, 20))
    with np.errstate(divide="ignore", invalid="ignore"):
        spike = np.where(vavg > 0, b.v / vavg, 0.0) >= 3.0
    long = spike & (b.c > b.o) & (b.c > mid) & (e9 > e21) & (r >= 45) & (r < 70)
    short = spike & (b.c < b.o) & (b.c < mid) & (e9 < e21) & (r <= 55) & (r > 30)
    return _combine(long, short, 40)


def smc_liquidity_sweep(b: Bars) -> np.ndarray:
    """DeepPocket SMC #1: Stop-hunt sweep of 20-bar Swing High/Low with rejection wick & volume."""
    prev_hi = ix.shift(ix.rolling_max(b.h, 20))
    prev_lo = ix.shift(ix.rolling_min(b.l, 20))
    vavg = ix.shift(ix.sma(b.v, 20))
    rng = b.h - b.l
    with np.errstate(divide="ignore", invalid="ignore"):
        vol_ok = np.where(vavg > 0, b.v / vavg, 0.0) >= 1.15
        upper_wick = np.where(rng > 0, (b.h - np.maximum(b.o, b.c)) / rng, 0.0)
        lower_wick = np.where(rng > 0, (np.minimum(b.o, b.c) - b.l) / rng, 0.0)
    long = (b.l < prev_lo) & (b.c > prev_lo) & (b.c > b.o) & (lower_wick >= 0.32) & vol_ok
    short = (b.h > prev_hi) & (b.c < prev_hi) & (b.c < b.o) & (upper_wick >= 0.32) & vol_ok
    return _combine(long, short, 40)


def smc_cvd_breakdown(b: Bars) -> np.ndarray:
    """DeepPocket SMC #2: impulsive 12-bar range break with >=1.35x volume & strong directional close.

    Despite the historic id (smc_cvd_breakdown) this uses only candles and volume; no cumulative-volume-delta is computed.
    """
    hi12 = ix.shift(ix.rolling_max(b.h, 12))
    lo12 = ix.shift(ix.rolling_min(b.l, 12))
    vavg = ix.shift(ix.sma(b.v, 20))
    rng = b.h - b.l
    with np.errstate(divide="ignore", invalid="ignore"):
        vol_ok = np.where(vavg > 0, b.v / vavg, 0.0) >= 1.35
        close_pos = np.where(rng > 0, (b.c - b.l) / rng, 0.5)
    r = ix.rsi(b.c, 14)
    long = (b.c > hi12) & (b.c > b.o) & (close_pos >= 0.72) & vol_ok & (r <= 74)
    short = (b.c < lo12) & (b.c < b.o) & (close_pos <= 0.28) & vol_ok & (r >= 26)
    return _combine(long, short, 35)


def smc_ema20_pullback(b: Bars) -> np.ndarray:
    """DeepPocket SMC #3: Stair-step EMA20/EMA50 trend pullback with rejection candle."""
    e20, e50 = ix.ema(b.c, 20), ix.ema(b.c, 50)
    r = ix.rsi(b.c, 14)
    long = (e20 > e50) & (b.l <= e20 * 1.002) & (b.c > e20) & (b.c > b.o) & (r >= 44) & (r <= 68)
    short = (e20 < e50) & (b.h >= e20 * 0.998) & (b.c < e20) & (b.c < b.o) & (r >= 32) & (r <= 56)
    return _combine(long, short, 60)


STRATEGIES: dict[str, Strategy] = {s.id: s for s in [
    Strategy("ema_cross", "Northline", "EMA 9/21 cross with ADX>=20", ema_cross),
    Strategy("macd_cross", "Northline", "MACD cross in the direction of EMA100", macd_cross, 120),
    Strategy("rsi_reversion", "Northline", "RSI 14 re-entry from 30/70", rsi_reversion, 30),
    Strategy("bollinger_breakout", "Northline", "Close beyond Bollinger(20,2) on 1.2x volume", bollinger_breakout, 40),
    Strategy("bollinger_reversion", "Northline", "Close back inside the band with RSI filter", bollinger_reversion, 40),
    Strategy("supertrend_flip", "Northline", "Supertrend(10,3) direction flip", supertrend_flip, 30),
    Strategy("donchian_breakout", "Northline", "20-bar Donchian break with ADX>=18", donchian_breakout, 45),
    Strategy("admiral_pullback", "FutureAdmiral", "Trend pullback to EMA20, reclaimed", admiral_pullback),
    Strategy("admiral_breakout", "FutureAdmiral", "24-bar range break on 1.5x vol + v5 anti-climax guard", admiral_breakout),
    Strategy("deeppocket_whale", "DeepPocket", "3x volume spike + BB mid + EMA9/21 + RSI (a volume proxy: no wallet or order-flow data)", deeppocket_whale, 40),
    Strategy("smc_liquidity_sweep", "DeepPocket", "20-bar swing stop-hunt sweep with rejection wick & volume", smc_liquidity_sweep, 40),
    Strategy("smc_cvd_breakdown", "DeepPocket", "12-bar range breakout on 1.35x volume, strong close (price/volume only: no order-flow or CVD data is used)", smc_cvd_breakdown, 35),
    Strategy("smc_ema20_pullback", "DeepPocket", "Stair-step EMA20/EMA50 trend pullback rejection", smc_ema20_pullback, 60),
]}


def get(ids: list[str] | None = None) -> list[Strategy]:
    if not ids:
        return list(STRATEGIES.values())
    missing = [i for i in ids if i not in STRATEGIES]
    if missing:
        raise KeyError(f"Unknown strategies: {missing}. Known: {sorted(STRATEGIES)}")
    return [STRATEGIES[i] for i in ids]
