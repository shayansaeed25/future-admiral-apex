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
