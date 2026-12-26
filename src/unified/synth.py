"""Deterministic synthetic market for tests and `unified selftest` (no network needed)."""
from __future__ import annotations

import hashlib
import time

import numpy as np

from .models import Bars, TF_SECONDS


def make_bars(symbol: str, tf: str, n: int = 1000, seed: int | None = None, end_ms: int | None = None,
              start_price: float = 100.0) -> Bars:
    sec = TF_SECONDS[tf]
    if seed is None:
        seed = int(hashlib.sha1(f"{symbol}{tf}".encode()).hexdigest()[:8], 16)
    rng = np.random.default_rng(seed)
    # regimes of ~80 bars: trending up, trending down, ranging; volatility clusters
    ret = np.empty(n)
    i = 0
    while i < n:
        L = int(rng.integers(40, 140))
        drift = rng.choice([0.0012, -0.0012, 0.0])
        vol = rng.choice([0.004, 0.007, 0.012])
        ret[i:i + L] = rng.normal(drift, vol, size=min(L, n - i))
        i += L
    c = start_price * np.exp(np.cumsum(ret))
    o = np.concatenate([[start_price], c[:-1]])
    wick = np.abs(rng.normal(0, 0.003, n)) * c
    h = np.maximum(o, c) + wick * rng.uniform(0.2, 1.2, n)
    l = np.minimum(o, c) - wick * rng.uniform(0.2, 1.2, n)
    base = rng.uniform(800, 1200, n)
    spike = rng.random(n) < 0.04
    v = base * (1 + np.abs(ret) / 0.004) * np.where(spike, rng.uniform(3, 6, n), 1.0)
    end_ms = end_ms if end_ms is not None else (int(time.time()) // sec) * sec * 1000
    ts = end_ms - sec * 1000 * np.arange(n, 0, -1, dtype=np.int64)   # last bar opens one bar before end_ms
    return Bars(symbol, tf, ts.astype(np.int64), o, h, l, c, v)


class _P:
    name = "synthetic"


class FakeFeed:
    """Same surface as data.Feed, driven by make_bars."""

    def __init__(self, symbols: list[str], end_ms: int | None = None):
        self.symbols = symbols
        self.end_ms = end_ms
        self.errors: list[str] = []
        self.active = _P()
        self._cache: dict[tuple[str, str, int], Bars] = {}

    def universe(self, top_n: int) -> list[str]:
        return self.symbols[:top_n]

    def candles(self, symbol: str, tf: str, limit: int) -> Bars:
        sec = TF_SECONDS[tf]
        end = self.end_ms if self.end_ms is not None else (int(time.time()) // sec) * sec * 1000
        k = (symbol, tf, limit)
        if k not in self._cache:
            self._cache[k] = make_bars(symbol, tf, limit, end_ms=end)
        return self._cache[k]

    def prices(self, symbols: list[str]) -> dict[str, float]:
        return {s: float(self.candles(s, "1h", 1000).c[-1]) for s in symbols}

    def fetch_all(self, symbols, tfs, limit):
        return {(s, tf): self.candles(s, tf, limit) for s in symbols for tf in tfs}


# --------------------------------------------------------------------------- coherent multi-timeframe market (desk demo + tests)
COHERENT_TFS = ("1m", "5m", "15m", "30m", "1h")
_HOUR_MS = 3_600_000


def one_minute_bars(symbol, minutes, seed, start_ms, start_price=100.0):
    """One 1m random walk with trend/range regimes of 40-140 hours (hourly statistics like make_bars, scaled to 1m)."""
    rng = np.random.default_rng(seed)
    ret = np.empty(minutes)
    i = 0
    while i < minutes:
        L = int(rng.integers(40, 140)) * 60
        drift = rng.choice([0.0012, -0.0012, 0.0]) / 60
        vol = rng.choice([0.004, 0.007, 0.012]) / np.sqrt(60)
        ret[i:i + L] = rng.normal(drift, vol, size=min(L, minutes - i))
        i += L
    c = start_price * np.exp(np.cumsum(ret))
    o = np.concatenate([[start_price], c[:-1]])
    wick = np.abs(rng.normal(0, 0.0004, minutes)) * c
    h = np.maximum(o, c) + wick * rng.uniform(0.2, 1.2, minutes)
    l = np.minimum(o, c) - wick * rng.uniform(0.2, 1.2, minutes)
    v = rng.uniform(800, 1200, minutes) * (1 + np.abs(ret) / 0.0005)
    ts = start_ms + 60_000 * np.arange(minutes, dtype=np.int64)
    return Bars(symbol, "1m", ts, o, h, l, c, v)


def resample_bars(b, tf):
    """Aggregate 1m candles to `tf`, keeping only complete candles."""
    ms = TF_SECONDS[tf] * 1000
    bucket = b.ts - b.ts % ms
    uniq, first = np.unique(bucket, return_index=True)
    last = np.r_[first[1:], len(b)]
    keep = (last - first) == ms // 60_000
    first, last, uniq = first[keep], last[keep], uniq[keep]
    return Bars(b.symbol, tf, uniq.astype(np.int64), b.o[first], np.array([b.h[f:l].max() for f, l in zip(first, last)]),
                np.array([b.l[f:l].min() for f, l in zip(first, last)]), b.c[last - 1], np.array([b.v[f:l].sum() for f, l in zip(first, last)]))


def coherent_market(symbols, days, seed0=1, start_ms=1_700_000_000_000 - (1_700_000_000_000 % _HOUR_MS)):
    """{(symbol, tf): Bars} for 1m..1h that all describe the same price path, plus the end timestamp."""
    minutes = days * 24 * 60
    out = {}
    for k, s in enumerate(symbols):
        b1 = one_minute_bars(s, minutes, seed0 + k * 17, start_ms, start_price=50.0 + 30 * k)
        for tf in COHERENT_TFS:
            out[(s, tf)] = b1 if tf == "1m" else resample_bars(b1, tf)
    return out, start_ms + minutes * 60_000
