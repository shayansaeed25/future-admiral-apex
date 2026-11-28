"""Derivatives & Liquidity Engine (Funding Rate, Open Interest, structural upper/lower liquidity estimates).

Zero API key required. Uses Bybit linear & Binance public endpoints with fast timeouts,
plus structural swing-high/low & isolated-margin liquidation-distance math (25x / 50x).

IMPORTANT: the "liquidity pools" are ESTIMATES derived from recent swing highs/lows and leverage maths.
They are NOT exchange liquidation-heatmap data and must never be presented as such.
"""
from __future__ import annotations

import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from typing import Any

import numpy as np
import requests

import logging

from . import __version__
from .data import Feed

log = logging.getLogger("unified.derivatives")
UA = {"User-Agent": f"NorthlineApex/{__version__}"}

METHOD_NOTE = (
    "Structural ESTIMATE: swing highs/lows of the last 120 x 1h bars plus isolated-margin liquidation distance "
    "(about 1/leverage). Not exchange liquidation-heatmap data; funding/OI come from public Bybit/Binance endpoints."
)

TOP_DERIV_SYMS = [
    "BTCUSDT", "ETHUSDT", "SOLUSDT", "BNBUSDT", "XRPUSDT", "DOGEUSDT",
    "ADAUSDT", "AVAXUSDT", "LINKUSDT", "SUIUSDT", "LTCUSDT", "NEARUSDT",
]


def _fetch_funding_oi_map(symbols: list[str], demo_data: bool = False) -> dict[str, dict[str, Any]]:
    """Fetch live funding rate & open interest USD for all symbols in 1 fast call."""
    if demo_data:
        rng = np.random.default_rng(42)
        out = {}
        for s in symbols:
            fr = round(float(rng.uniform(-0.015, 0.028)), 4)  # %
            oi_m = round(float(rng.uniform(45.0, 2800.0 if s == "BTCUSDT" else 650.0)), 1)
            out[s] = {"funding_pct": fr, "oi_usd_m": oi_m, "source": "synthetic"}
        return out

    want = set(symbols)
    out: dict[str, dict[str, Any]] = {}

    # 1. Bybit v5 linear tickers returns BOTH fundingRate AND openInterestValue in ONE fast call!
    try:
        r = requests.get(
            "https://api.bybit.com/v5/market/tickers",
            params={"category": "linear"},
            timeout=6.0,
            headers=UA,
        )
        if r.ok:
            for x in r.json().get("result", {}).get("list", []):
                sym = x.get("symbol", "")
                if sym in want:
                    fr = float(x.get("fundingRate") or 0.0) * 100.0
                    oi_val = float(x.get("openInterestValue") or 0.0) / 1e6
                    out[sym] = {
                        "funding_pct": round(fr, 4),
                        "oi_usd_m": round(oi_val, 2),
                        "source": "bybit_linear",
                    }
    except Exception as exc:  # noqa: BLE001
        log.debug("bybit funding/OI fetch failed: %s", exc)

    # 2. Fill any missing symbols from Binance premiumIndex (funding)
    missing = [s for s in symbols if s not in out]
    if missing:
        try:
            r = requests.get(
                "https://fapi.binance.com/fapi/v1/premiumIndex",
                timeout=4.5,
                headers=UA,
            )
            if r.ok:
                for x in r.json():
                    sym = x.get("symbol", "")
                    if sym in want and sym not in out:
                        fr = float(x.get("lastFundingRate") or 0.0) * 100.0
                        out[sym] = {"funding_pct": round(fr, 4), "oi_usd_m": None, "source": "binance_fapi"}
        except Exception as exc:  # noqa: BLE001
            log.debug("binance premiumIndex fetch failed: %s", exc)

    # 3. Hyperliquid metaAndAssetCtxs (100% US-accessible on GitHub Actions! Gives live Funding + OI for all coins)
    missing = [s for s in symbols if s not in out or out[s].get("oi_usd_m") is None]
    if missing:
        try:
            r = requests.post(
                "https://api.hyperliquid.xyz/info",
                json={"type": "metaAndAssetCtxs"},
                timeout=6.0,
                headers={"User-Agent": "NorthlineApex/5.4"},
            )
            if r.ok:
                data = r.json()
                uni = data[0].get("universe", [])
                ctxs = data[1]
                hl_map = {m.get("name", "").upper(): c for m, c in zip(uni, ctxs)}
                for sym in missing:
                    coin = sym.replace("USDT", "")
                    ctx = hl_map.get(coin)
                    if ctx:
                        # Hyperliquid funding is 1h -> multiply by 8 for standard 8h % rate
                        fr_pct = round(float(ctx.get("funding") or 0.0) * 8.0 * 100.0, 4)
                        mark = float(ctx.get("markPx") or 0.0)
                        oi_coins = float(ctx.get("openInterest") or 0.0)
                        oi_m = round((oi_coins * mark) / 1e6, 2) if (mark > 0 and oi_coins > 0) else None
                        out[sym] = {
                            "funding_pct": fr_pct,
                            "oi_usd_m": oi_m,
                            "source": "hyperliquid",
                        }
        except Exception:
            pass

    return out


def _liquidity_zones_from_bars(bars) -> dict[str, Any]:
    """Compute structural Upper Liquidity (Short Stops/Liqs) & Lower Liquidity (Long Stops/Liqs)."""
    h, l, c, v = bars.h, bars.l, bars.c, bars.v
    px = float(c[-1])
    win = min(len(c), 120)
    hh = h[-win:]
    ll = l[-win:]

    # Structural swing highs above current price & swing lows below current price
    above_highs = [float(x) for x in hh if x > px * 1.003]
    below_lows = [float(x) for x in ll if x < px * 0.997]

    # Upper Liquidity Pool (nearest dense cluster above price: blend of swing high & 25x/50x short liqs)
    if above_highs:
        upper_near = float(np.percentile(above_highs, 45))
        upper_major = float(np.max(above_highs))
    else:
        upper_near = px * 1.022
        upper_major = px * 1.048

    # Lower Liquidity Pool (nearest dense cluster below price: blend of swing low & 25x/50x long liqs)
    if below_lows:
        lower_near = float(np.percentile(below_lows, 55))
        lower_major = float(np.min(below_lows))
    else:
        lower_near = px * 0.978
        lower_major = px * 0.952

    up_dist = round((upper_near - px) / px * 100.0, 2)
    dn_dist = round((px - lower_near) / px * 100.0, 2)
    up_maj_dist = round((upper_major - px) / px * 100.0, 2)
    dn_maj_dist = round((px - lower_major) / px * 100.0, 2)

    # Estimated leverage liquidation levels around current price
    short_liq_25x = round(px * 1.038, 6)
    short_liq_50x = round(px * 1.019, 6)
    long_liq_25x = round(px * 0.962, 6)
    long_liq_50x = round(px * 0.981, 6)

    # Magnet bias: price naturally gravitates toward the closer high-density liquidity pool
    if up_dist < dn_dist * 0.85:
        magnet = "UPPER MAGNET"
        magnet_note = f"Short stops/liq closer above (+{up_dist:.2f}%)"
    elif dn_dist < up_dist * 0.85:
        magnet = "LOWER MAGNET"
        magnet_note = f"Long stops/liq closer below (-{dn_dist:.2f}%)"
    else:
        magnet = "BALANCED POOLS"
        magnet_note = f"Upper +{up_dist:.2f}% vs Lower -{dn_dist:.2f}%"

    return {
        "price": px,
        "upper_near": round(upper_near, 6),
        "upper_major": round(upper_major, 6),
        "upper_dist_pct": up_dist,
        "upper_major_pct": up_maj_dist,
        "lower_near": round(lower_near, 6),
        "lower_major": round(lower_major, 6),
        "lower_dist_pct": dn_dist,
        "lower_major_pct": dn_maj_dist,
        "short_liq_50x": short_liq_50x,
        "short_liq_25x": short_liq_25x,
        "long_liq_50x": long_liq_50x,
        "long_liq_25x": long_liq_25x,
        "magnet": magnet,
        "magnet_note": magnet_note,
    }


def compute_derivatives_liquidity(
    feed: Feed,
    symbols: list[str] | None = None,
    demo_data: bool = False,
) -> dict[str, Any]:
    syms = symbols or TOP_DERIV_SYMS
    deriv_map = _fetch_funding_oi_map(syms, demo_data=demo_data)

    def _one(sym: str) -> dict[str, Any] | None:
        try:
            bars = feed.candles(sym, "1h", 140)
            liq = _liquidity_zones_from_bars(bars)
            dm = deriv_map.get(sym, {})
            fr = dm.get("funding_pct")
            oi_m = dm.get("oi_usd_m")
            ann = round(fr * 3 * 365, 1) if fr is not None else None
            if fr is None:
                crowd = "UNKNOWN"
            elif fr >= 0.02:
                crowd = "LONGS CROWDED"
            elif fr <= -0.01:
                crowd = "SHORTS CROWDED"
            else:
                crowd = "NEUTRAL"
            return {
                "symbol": sym,
                "funding_pct": fr,
                "funding_ann_pct": ann,
                "crowd": crowd,
                "oi_usd_m": oi_m,
                "source": dm.get("source", "structural"),
                **liq,
            }
        except Exception as exc:  # noqa: BLE001
            log.debug("derivatives row %s failed: %s", sym, exc)
            return None

    rows: list[dict[str, Any]] = []
    with ThreadPoolExecutor(max_workers=6) as pool:
        for r in pool.map(_one, syms):
            if r is not None:
                rows.append(r)

    avg_fr = round(float(np.mean([r["funding_pct"] for r in rows if r["funding_pct"] is not None])), 4) if any(r["funding_pct"] is not None for r in rows) else 0.0
    total_oi = round(sum(float(r["oi_usd_m"]) for r in rows if r["oi_usd_m"] is not None), 1)
    upper_cnt = sum(1 for r in rows if r["magnet"] == "UPPER MAGNET")
    lower_cnt = sum(1 for r in rows if r["magnet"] == "LOWER MAGNET")

    return {
        "rows": rows,
        "summary": {
            "avg_funding_pct": avg_fr,
            "total_oi_usd_m": total_oi,
            "upper_magnets": upper_cnt,
            "lower_magnets": lower_cnt,
            "pairs": len(rows),
        },
        "method": METHOD_NOTE,
        "updated_at": datetime.now(timezone.utc).isoformat(),
    }
