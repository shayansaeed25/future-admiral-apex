"""Causal numpy indicators. Value at index i only uses data up to and including i."""
from __future__ import annotations

import numpy as np
from numpy.lib.stride_tricks import sliding_window_view


def _nan(n: int) -> np.ndarray:
    return np.full(n, np.nan)


def rolling(a: np.ndarray, n: int, fn) -> np.ndarray:
    out = _nan(len(a))
    if len(a) >= n:
        out[n - 1:] = fn(sliding_window_view(a, n), axis=1)
    return out


def rolling_max(a: np.ndarray, n: int) -> np.ndarray:
    return rolling(a, n, np.max)


def rolling_min(a: np.ndarray, n: int) -> np.ndarray:
    return rolling(a, n, np.min)


def sma(a: np.ndarray, n: int) -> np.ndarray:
    return rolling(a, n, np.mean)


def rolling_std(a: np.ndarray, n: int) -> np.ndarray:
    return rolling(a, n, np.std)


def shift(a: np.ndarray, k: int = 1) -> np.ndarray:
    out = _nan(len(a))
    if k < len(a):
        out[k:] = a[:-k]
    return out


def ema(a: np.ndarray, n: int) -> np.ndarray:
    out = _nan(len(a))
    if len(a) < n:
        return out
    alpha = 2.0 / (n + 1)
    out[n - 1] = a[:n].mean()
    for i in range(n, len(a)):
        out[i] = alpha * a[i] + (1 - alpha) * out[i - 1]
    return out


def rma(a: np.ndarray, n: int) -> np.ndarray:
    """Wilder smoothing."""
    out = _nan(len(a))
    if len(a) < n:
        return out
    out[n - 1] = a[:n].mean()
    for i in range(n, len(a)):
        out[i] = (out[i - 1] * (n - 1) + a[i]) / n
    return out


def true_range(h, l, c) -> np.ndarray:
    pc = shift(c)
    tr = np.maximum(h - l, np.maximum(np.abs(h - pc), np.abs(l - pc)))
    tr[0] = h[0] - l[0]
    return tr


def atr(h, l, c, n: int = 14) -> np.ndarray:
    return rma(true_range(h, l, c), n)


def rsi(c: np.ndarray, n: int = 14) -> np.ndarray:
    d = np.diff(c, prepend=c[0])
    gain = np.where(d > 0, d, 0.0)
    loss = np.where(d < 0, -d, 0.0)
    ag, al = rma(gain, n), rma(loss, n)
    with np.errstate(divide="ignore", invalid="ignore"):
        rs = ag / al
        out = 100 - 100 / (1 + rs)
    out = np.where((al == 0) & (ag > 0), 100.0, out)
    out = np.where((al == 0) & (ag == 0), 50.0, out)
    out[np.isnan(ag)] = np.nan
    return out


def macd(c: np.ndarray, fast: int = 12, slow: int = 26, signal: int = 9):
    line = ema(c, fast) - ema(c, slow)
    sig = _nan(len(c))
    valid = ~np.isnan(line)
    if valid.sum() >= signal:
        start = int(np.argmax(valid))
        sig[start:] = ema(line[start:], signal)
    return line, sig


def bollinger(c: np.ndarray, n: int = 20, k: float = 2.0):
    mid = sma(c, n)
    sd = rolling_std(c, n)
    return mid, mid + k * sd, mid - k * sd


def adx(h, l, c, n: int = 14) -> np.ndarray:
    up = np.diff(h, prepend=h[0])
    dn = -np.diff(l, prepend=l[0])
    plus = np.where((up > dn) & (up > 0), up, 0.0)
    minus = np.where((dn > up) & (dn > 0), dn, 0.0)
    trn = rma(true_range(h, l, c), n)
    with np.errstate(divide="ignore", invalid="ignore"):
        pdi = 100 * rma(plus, n) / trn
        mdi = 100 * rma(minus, n) / trn
        dx = 100 * np.abs(pdi - mdi) / (pdi + mdi)
    dx = np.where(np.isfinite(dx), dx, np.nan)
    out = _nan(len(c))
    valid = ~np.isnan(dx)
    if valid.sum() >= n:
        start = int(np.argmax(valid))
        out[start:] = rma(dx[start:], n)
    return out


def supertrend(h, l, c, period: int = 10, mult: float = 3.0) -> np.ndarray:
    """Direction array: +1 up-trend, -1 down-trend, 0 before warmup."""
    a = atr(h, l, c, period)
    hl2 = (h + l) / 2
    ub, lb = hl2 + mult * a, hl2 - mult * a
    n = len(c)
    fub, flb = ub.copy(), lb.copy()
    direction = np.zeros(n, dtype=np.int8)
    for i in range(1, n):
        if np.isnan(a[i]):
            continue
        if np.isnan(fub[i - 1]) or np.isnan(a[i - 1]):
            direction[i] = 1 if c[i] >= hl2[i] else -1
            continue
        fub[i] = ub[i] if (ub[i] < fub[i - 1] or c[i - 1] > fub[i - 1]) else fub[i - 1]
        flb[i] = lb[i] if (lb[i] > flb[i - 1] or c[i - 1] < flb[i - 1]) else flb[i - 1]
        prev = direction[i - 1] or 1
        if prev == 1 and c[i] < flb[i]:
            direction[i] = -1
        elif prev == -1 and c[i] > fub[i]:
            direction[i] = 1
        else:
            direction[i] = prev
    return direction
