"""Market data with CloudFront CDN priority, Bybit fallback, isolated cooldowns, TTL caching, and L2 orderbook.

Isolated cooldowns ensure an orderbook timeout NEVER demotes the fast candle feed.
"""
from __future__ import annotations

import logging
import threading
import time
import zlib
from concurrent.futures import ThreadPoolExecutor
from typing import Any, Protocol

import numpy as np
import requests
from requests.adapters import HTTPAdapter

from . import __version__
from .models import Bars, TF_SECONDS

log = logging.getLogger("unified.data")

_CACHE_LOCK = threading.Lock()
_CANDLE_CACHE: dict[tuple[str, str, int], tuple[float, Bars]] = {}
_PRICE_CACHE: dict[tuple[str, ...], tuple[float, dict[str, float]]] = {}
_ORDERBOOK_CACHE: dict[str, tuple[float, dict[str, Any]]] = {}
_CANDLE_COOLDOWN: dict[str, float] = {}
_OB_COOLDOWN: dict[str, float] = {}

CANDLE_TTL_S = 45.0
PRICE_TTL_S = 15.0
ORDERBOOK_TTL_S = 6.0
PROVIDER_COOLDOWN_S = 600.0  # 10 minutes


class DataError(RuntimeError):
    pass


class Provider(Protocol):
    name: str

    def universe(self, top_n: int) -> list[str]: ...
    def candles(self, symbol: str, tf: str, limit: int) -> Bars: ...
    def prices(self, symbols: list[str]) -> dict[str, float]: ...


def _session() -> requests.Session:
    s = requests.Session()
    adapter = HTTPAdapter(pool_connections=20, pool_maxsize=20)
    s.mount("https://", adapter)
    s.mount("http://", adapter)
    s.headers["User-Agent"] = f"NorthlineApex/{__version__}"
    return s


def _get(
    session: requests.Session,
    url: str,
    params: dict | None = None,
    retries: int = 2,
    timeout: float = 8.0,
):
    last: Exception | None = None
    for attempt in range(retries):
        try:
            r = session.get(url, params=params, timeout=timeout)
            if r.status_code in (418, 429):
                time.sleep(min(4.0, float(r.headers.get("Retry-After", 1.5 * (attempt + 1)))))
                last = DataError(f"HTTP {r.status_code} rate limit")
                continue
            if r.status_code in (403, 451):
                raise DataError(f"HTTP {r.status_code} geo/permission block on {url}")
            if r.status_code >= 500:
                last = DataError(f"HTTP {r.status_code}")
                time.sleep(0.4 * (attempt + 1))
                continue
            r.raise_for_status()
            return r.json()
        except DataError:
            raise
        except (requests.RequestException, ValueError) as exc:
            last = exc
            if attempt + 1 < retries:
                time.sleep(0.35 * (attempt + 1))
    raise DataError(f"GET {url} failed: {last}")


def _to_bars(symbol: str, tf: str, rows: list, close_time_idx: int = 6) -> Bars:
    now_ms = int(time.time() * 1000)
    rows = [r for r in rows if int(r[close_time_idx]) < now_ms]
    if len(rows) < 50:
        raise DataError(f"{symbol} {tf}: only {len(rows)} closed candles")
    a = np.array([[float(x) for x in r[:6]] for r in rows])
    return Bars(symbol, tf, a[:, 0].astype(np.int64), a[:, 1], a[:, 2], a[:, 3], a[:, 4], a[:, 5])


def _is_cooled(bucket: dict[str, float], name: str) -> bool:
    with _CACHE_LOCK:
        return time.time() < bucket.get(name, 0.0)


def _mark_cooled(bucket: dict[str, float], name: str, kind: str, reason: str) -> None:
    now = time.time()
    with _CACHE_LOCK:
        was = bucket.get(name, 0.0)
        bucket[name] = now + PROVIDER_COOLDOWN_S
    if now >= was:
        log.warning("%s provider %s paused 10m (%s); using fallback.", kind, name, reason)


def provider_health() -> dict[str, Any]:
    now = time.time()
    with _CACHE_LOCK:
        cd = {k: max(0, int(v - now)) for k, v in _CANDLE_COOLDOWN.items() if v > now}
    return {
        "cooldowns": cd,
        "cached_candles": len(_CANDLE_CACHE),
        "cached_orderbooks": len(_ORDERBOOK_CACHE),
    }


class BinanceFutures:
    name = "binance_futures"
    base = "https://fapi.binance.com"
    timeout = 5.0
    retries = 1

    def __init__(self, session: requests.Session | None = None, exclude: list[str] | None = None):
        self.s = session or _session()
        self.exclude = set(exclude or [])

    def universe(self, top_n: int) -> list[str]:
        info = _get(self.s, f"{self.base}/fapi/v1/exchangeInfo", retries=self.retries, timeout=self.timeout)
        ok = {
            x["symbol"]
            for x in info["symbols"]
            if x.get("quoteAsset") == "USDT"
            and x.get("contractType") == "PERPETUAL"
            and x.get("status") == "TRADING"
        }
        tick = _get(self.s, f"{self.base}/fapi/v1/ticker/24hr", retries=self.retries, timeout=self.timeout)
        rows = [t for t in tick if t["symbol"] in ok and t["symbol"] not in self.exclude]
        rows.sort(key=lambda t: float(t["quoteVolume"]), reverse=True)
        return [t["symbol"] for t in rows[:top_n]]

    def candles(self, symbol: str, tf: str, limit: int) -> Bars:
        rows = _get(
            self.s,
            f"{self.base}/fapi/v1/klines",
            {"symbol": symbol, "interval": tf, "limit": min(limit + 1, 1500)},
            retries=self.retries,
            timeout=self.timeout,
        )
        return _to_bars(symbol, tf, rows)

    def prices(self, symbols: list[str]) -> dict[str, float]:
        rows = _get(self.s, f"{self.base}/fapi/v1/ticker/price", retries=self.retries, timeout=self.timeout)
        want = set(symbols)
        return {r["symbol"]: float(r["price"]) for r in rows if r["symbol"] in want}


class BinanceSpot(BinanceFutures):
    """Public Binance market data via CloudFront CDN (data-api.binance.vision)."""

    name = "binance_spot"
    base = "https://data-api.binance.vision"
    timeout = 8.0
    retries = 2

    def universe(self, top_n: int) -> list[str]:
        tick = _get(self.s, f"{self.base}/api/v3/ticker/24hr", retries=self.retries, timeout=self.timeout)
        rows = [
            t
            for t in tick
            if t["symbol"].endswith("USDT")
            and t["symbol"] not in self.exclude
            and not any(t["symbol"].startswith(p) for p in ("USDC", "FDUSD", "TUSD", "BUSD", "EUR", "DAI", "USDP"))
            and not t["symbol"].endswith(("UPUSDT", "DOWNUSDT"))
        ]
        rows.sort(key=lambda t: float(t["quoteVolume"]), reverse=True)
        return [t["symbol"] for t in rows[:top_n]]

    def candles(self, symbol: str, tf: str, limit: int) -> Bars:
        rows = _get(
            self.s,
            f"{self.base}/api/v3/klines",
            {"symbol": symbol, "interval": tf, "limit": min(limit + 1, 1000)},
            retries=self.retries,
            timeout=self.timeout,
        )
        return _to_bars(symbol, tf, rows)

    def prices(self, symbols: list[str]) -> dict[str, float]:
        rows = _get(self.s, f"{self.base}/api/v3/ticker/price", retries=self.retries, timeout=self.timeout)
        want = set(symbols)
        return {r["symbol"]: float(r["price"]) for r in rows if r["symbol"] in want}


class BybitPerps:
    """Public Bybit Linear USDT perpetuals fallback (fast in South Asia/Global, no API key needed)."""

    name = "bybit_perps"
    base = "https://api.bybit.com"
    timeout = 7.0
    retries = 1
    TF_MAP = {"1m": "1", "5m": "5", "15m": "15", "30m": "30", "1h": "60", "4h": "240", "1d": "D"}

    def __init__(self, session: requests.Session | None = None, exclude: list[str] | None = None):
        self.s = session or _session()
        self.exclude = set(exclude or [])

    def universe(self, top_n: int) -> list[str]:
        j = _get(self.s, f"{self.base}/v5/market/tickers", {"category": "linear"}, retries=self.retries, timeout=self.timeout)
        rows = [
            x
            for x in j.get("result", {}).get("list", [])
            if x.get("symbol", "").endswith("USDT") and x["symbol"] not in self.exclude
        ]
        rows.sort(key=lambda t: float(t.get("turnover24h") or 0.0), reverse=True)
        return [r["symbol"] for r in rows[:top_n]]

    def candles(self, symbol: str, tf: str, limit: int) -> Bars:
        interval = self.TF_MAP.get(tf)
        if interval is None:
            raise DataError(f"{symbol}: timeframe {tf!r} is not supported by bybit_perps")
        j = _get(
            self.s,
            f"{self.base}/v5/market/kline",
            {"category": "linear", "symbol": symbol, "interval": interval, "limit": min(limit + 1, 1000)},
            retries=self.retries,
            timeout=self.timeout,
        )
        rows = list(j.get("result", {}).get("list", []))
        rows.reverse()  # Bybit returns newest-first -> oldest-first
        if len(rows) > 1:
            rows = rows[:-1]  # drop currently forming candle
        if len(rows) < 50:
            raise DataError(f"{symbol} {tf} (Bybit): only {len(rows)} closed candles")
        a = np.array([[float(r[0]), float(r[1]), float(r[2]), float(r[3]), float(r[4]), float(r[5])] for r in rows])
        return Bars(symbol, tf, a[:, 0].astype(np.int64), a[:, 1], a[:, 2], a[:, 3], a[:, 4], a[:, 5])

    def prices(self, symbols: list[str]) -> dict[str, float]:
        j = _get(self.s, f"{self.base}/v5/market/tickers", {"category": "linear"}, retries=self.retries, timeout=self.timeout)
        want = set(symbols)
        return {
            x["symbol"]: float(x["lastPrice"])
            for x in j.get("result", {}).get("list", [])
            if x.get("symbol") in want
        }


PROVIDERS = {
    "binance_spot": BinanceSpot,
    "bybit_perps": BybitPerps,
    "binance_futures": BinanceFutures,
}


class Feed:
    """Provider chain + isolated cooldown + TTL cache + parallel fetch."""

    def __init__(self, providers: list[Provider], fallback_universe: list[str], workers: int = 8):
        if not providers:
            raise ValueError("no data providers configured")
        self.providers = providers
        self.fallback_universe = fallback_universe
        self.workers = workers
        self.active: Provider = providers[0]
        self.errors: list[str] = []

    def _ordered_providers(self) -> list[Provider]:
        healthy = [p for p in self.providers if not _is_cooled(_CANDLE_COOLDOWN, p.name)]
        cooled = [p for p in self.providers if _is_cooled(_CANDLE_COOLDOWN, p.name)]
        if self.active in healthy:
            healthy = [self.active] + [p for p in healthy if p is not self.active]
        return healthy + cooled

    def _try(self, fn_name: str, *args):
        last: Exception | None = None
        for p in self._ordered_providers():
            try:
                res = getattr(p, fn_name)(*args)
                self.active = p
                return res
            except Exception as exc:  # noqa: BLE001
                last = exc
                msg = str(exc)
                if any(k in msg.lower() for k in ("timed out", "timeout", "451", "403", "connection")):
                    _mark_cooled(_CANDLE_COOLDOWN, p.name, "Candle", msg[:85])
                else:
                    log.debug("%s.%s failed: %s", p.name, fn_name, exc)
        raise DataError(f"all providers failed for {fn_name}: {last}")

    def universe(self, top_n: int) -> list[str]:
        try:
            syms = self._try("universe", top_n)
            if syms:
                return syms
        except DataError as exc:
            self.errors.append(str(exc))
        return self.fallback_universe[:top_n]

    def candles(self, symbol: str, tf: str, limit: int) -> Bars:
        key = (symbol, tf, limit)
        now = time.time()
        with _CACHE_LOCK:
            hit = _CANDLE_CACHE.get(key)
            if hit and (now - hit[0]) < CANDLE_TTL_S:
                return hit[1]
        bars = self._try("candles", symbol, tf, limit)
        with _CACHE_LOCK:
            if len(_CANDLE_CACHE) > 260:
                _CANDLE_CACHE.clear()
            _CANDLE_CACHE[key] = (now, bars)
        return bars

    def prices(self, symbols: list[str]) -> dict[str, float]:
        key = tuple(sorted(symbols))
        now = time.time()
        with _CACHE_LOCK:
            hit = _PRICE_CACHE.get(key)
            if hit and (now - hit[0]) < PRICE_TTL_S:
                return dict(hit[1])
        try:
            res = self._try("prices", symbols)
            with _CACHE_LOCK:
                _PRICE_CACHE[key] = (now, res)
            return res
        except DataError as exc:
            self.errors.append(str(exc))
            return {}

    def fetch_all(self, symbols: list[str], tfs: list[str], limit: int) -> dict[tuple[str, str], Bars]:
        for tf in tfs:
            if tf not in TF_SECONDS:
                raise ValueError(f"unsupported timeframe {tf}")
        jobs = [(s, tf) for s in symbols for tf in tfs]
        out: dict[tuple[str, str], Bars] = {}

        def one(job):
            s, tf = job
            try:
                return job, self.candles(s, tf, limit)
            except Exception as exc:  # noqa: BLE001
                return job, exc

        with ThreadPoolExecutor(max_workers=self.workers) as ex:
            for job, res in ex.map(one, jobs):
                if isinstance(res, Exception):
                    self.errors.append(f"{job[0]} {job[1]}: {res}")
                else:
                    out[job] = res
        return out


def fetch_orderbook(symbol: str, limit: int = 12, demo_data: bool = False, ref_price: float | None = None) -> dict[str, Any]:
    """Fetch live L2 orderbook depth + Bid/Ask Imbalance + Liquidity Wall detection."""
    sym = symbol.upper().strip()
    if not sym.endswith("USDT"):
        sym = f"{sym}USDT"

    if demo_data:
        px = ref_price or 62500.0
        step = px * 0.00035
        rng = np.random.default_rng(zlib.crc32(sym.encode()) & 0xFFFFFFFF)
        bids, asks = [], []
        for i in range(1, limit + 1):
            bp, ap = round(px - i * step, 6), round(px + i * step, 6)
            bq = round(float(rng.uniform(2.0, 22.0) * (1.8 if i == 4 else 1.0)), 3)
            aq = round(float(rng.uniform(2.0, 20.0) * (1.7 if i == 6 else 1.0)), 3)
            bids.append({"price": bp, "qty": bq, "notional": round(bp * bq, 2)})
            asks.append({"price": ap, "qty": aq, "notional": round(ap * aq, 2)})
        return _summarize_ob(sym, bids, asks, "synthetic")

    now = time.time()
    with _CACHE_LOCK:
        hit = _ORDERBOOK_CACHE.get(sym)
        if hit and (now - hit[0]) < ORDERBOOK_TTL_S:
            return hit[1]

    sess = _session()
    sources = [
        ("binance_vision", "https://data-api.binance.vision/api/v3/depth", {"symbol": sym, "limit": limit}, 7.0),
        ("binance_api", "https://api.binance.com/api/v3/depth", {"symbol": sym, "limit": limit}, 6.0),
        ("bybit_perps", "https://api.bybit.com/v5/market/orderbook", {"category": "linear", "symbol": sym, "limit": limit}, 6.0),
        ("binance_futures", "https://fapi.binance.com/fapi/v1/depth", {"symbol": sym, "limit": 20}, 5.0),
    ]
    for pname, url, params, tout in sources:
        if _is_cooled(_OB_COOLDOWN, pname):
            continue
        try:
            j = _get(sess, url, params=params, retries=1, timeout=tout)
            if pname == "bybit_perps":
                res_obj = j.get("result", {})
                raw_b, raw_a = res_obj.get("b", []), res_obj.get("a", [])
            else:
                raw_b, raw_a = j.get("bids", []), j.get("asks", [])
            if not raw_b or not raw_a:
                continue
            bids = [{"price": float(b[0]), "qty": float(b[1]), "notional": round(float(b[0]) * float(b[1]), 2)} for b in raw_b[:limit]]
            asks = [{"price": float(a[0]), "qty": float(a[1]), "notional": round(float(a[0]) * float(a[1]), 2)} for a in raw_a[:limit]]
            res = _summarize_ob(sym, bids, asks, pname)
            with _CACHE_LOCK:
                _ORDERBOOK_CACHE[sym] = (now, res)
            return res
        except Exception as exc:  # noqa: BLE001
            if any(k in str(exc).lower() for k in ("timed out", "timeout", "451", "403", "connection")):
                _mark_cooled(_OB_COOLDOWN, pname, "Orderbook", str(exc)[:75])
            continue
    return _summarize_ob(sym, [], [], "unavailable")


def _summarize_ob(sym: str, bids: list[dict], asks: list[dict], provider: str) -> dict[str, Any]:
    bid_vol = sum(b["notional"] for b in bids)
    ask_vol = sum(a["notional"] for a in asks)
    tot = bid_vol + ask_vol
    imbalance = round(((bid_vol - ask_vol) / tot) * 100.0, 1) if tot > 0 else 0.0
    best_bid = bids[0]["price"] if bids else 0.0
    best_ask = asks[0]["price"] if asks else 0.0
    mid = (best_bid + best_ask) / 2.0 if (best_bid and best_ask) else 0.0
    spread_bps = round(((best_ask - best_bid) / mid) * 10000.0, 2) if mid > 0 else 0.0
    max_bid = max(bids, key=lambda x: x["notional"]) if bids else None
    max_ask = max(asks, key=lambda x: x["notional"]) if asks else None
    max_n = max([b["notional"] for b in bids] + [a["notional"] for a in asks] + [1.0])
    for b in bids:
        b["depth_pct"] = round(b["notional"] / max_n * 100.0, 1)
    for a in asks:
        a["depth_pct"] = round(a["notional"] / max_n * 100.0, 1)
    bias = "BUY WALLS DOMINANT" if imbalance >= 15 else ("SELL WALLS DOMINANT" if imbalance <= -15 else "BALANCED BOOK")
    return {
        "symbol": sym,
        "provider": provider,
        "best_bid": best_bid,
        "best_ask": best_ask,
        "spread_bps": spread_bps,
        "bid_notional": round(bid_vol, 2),
        "ask_notional": round(ask_vol, 2),
        "imbalance_pct": imbalance,
        "bias": bias,
        "bid_wall": max_bid,
        "ask_wall": max_ask,
        "bids": bids,
        "asks": asks,
    }
