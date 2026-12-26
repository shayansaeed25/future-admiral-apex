"""Derivatives & Liquidity Engine (Funding, OI, L/S Ratio, Taker Flow, Fractal Swing Stop-Cluster Estimates)."""
from __future__ import annotations

import logging
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from typing import Any

import numpy as np
import requests

from . import __version__
from .data import Feed

log = logging.getLogger("unified.derivatives")
UA = {"User-Agent": f"NorthlineApex/{__version__}"}

METHOD_NOTE = (
    "Structural ESTIMATE: 3-bar fractal swing highs/lows & equal-level stop clusters over 120 x 1h bars "
    "plus 25x/50x isolated-margin liquidation distances. Funding/OI/L-S/Taker come from public exchange APIs."
)

TOP_DERIV_SYMS = [
    "BTCUSDT", "ETHUSDT", "SOLUSDT", "BNBUSDT", "XRPUSDT", "DOGEUSDT",
    "ADAUSDT", "AVAXUSDT", "LINKUSDT", "SUIUSDT", "LTCUSDT", "NEARUSDT",
]


def _fetch_funding_oi_map(symbols: list[str], demo_data: bool = False) -> dict[str, dict[str, Any]]:
    if demo_data:
        rng = np.random.default_rng(42)
        return {
            s: {
                "funding_pct": round(float(rng.uniform(-0.015, 0.028)), 4),
                "oi_usd_m": round(float(rng.uniform(45.0, 2800.0 if s == "BTCUSDT" else 650.0)), 1),
                "ls_ratio": round(float(rng.uniform(0.78, 1.85)), 2),
                "taker_ratio": round(float(rng.uniform(0.82, 1.24)), 2),
                "source": "synthetic",
            }
            for s in symbols
        }
    want = set(symbols)
    out: dict[str, dict[str, Any]] = {}
    try:
        r = requests.get("https://api.bybit.com/v5/market/tickers", params={"category": "linear"}, timeout=6.0, headers=UA)
        if r.ok:
            for x in r.json().get("result", {}).get("list", []):
                sym = x.get("symbol", "")
                if sym in want:
                    out[sym] = {"funding_pct": round(float(x.get("fundingRate") or 0.0) * 100.0, 4),
                                "oi_usd_m": round(float(x.get("openInterestValue") or 0.0) / 1e6, 2), "source": "bybit_linear"}
    except Exception:
        pass
    missing = [s for s in symbols if s not in out]
    if missing:
        try:
            r = requests.get("https://fapi.binance.com/fapi/v1/premiumIndex", timeout=4.5, headers=UA)
            if r.ok:
                for x in r.json():
                    sym = x.get("symbol", "")
                    if sym in want and sym not in out:
                        out[sym] = {"funding_pct": round(float(x.get("lastFundingRate") or 0.0) * 100.0, 4), "oi_usd_m": None, "source": "binance_fapi"}
        except Exception:
            pass
    missing = [s for s in symbols if s not in out or out[s].get("oi_usd_m") is None]
    if missing:
        try:
            r = requests.post("https://api.hyperliquid.xyz/info", json={"type": "metaAndAssetCtxs"}, timeout=6.0, headers=UA)
            if r.ok:
                data = r.json()
                hl_map = {m.get("name", "").upper(): c for m, c in zip(data[0].get("universe", []), data[1])}
                for sym in missing:
                    ctx = hl_map.get(sym.replace("USDT", ""))
                    if ctx:
                        mark, oi_coins = float(ctx.get("markPx") or 0.0), float(ctx.get("openInterest") or 0.0)
                        out[sym] = {
                            "funding_pct": round(float(ctx.get("funding") or 0.0) * 8.0 * 100.0, 4),
                            "oi_usd_m": round((oi_coins * mark) / 1e6, 2) if (mark > 0 and oi_coins > 0) else None,
                            "source": "hyperliquid",
                        }
        except Exception as exc:  # noqa: BLE001
            log.debug("hyperliquid funding/OI fetch failed: %s", exc)

    return out


def _fetch_ls_taker(sym: str) -> tuple[float | None, float | None]:
    ls = tk = None
    try:
        r = requests.get("https://fapi.binance.com/futures/data/globalLongShortAccountRatio",
                         params={"symbol": sym, "period": "1h", "limit": 1}, timeout=2.5, headers=UA)
        if r.ok and isinstance(r.json(), list) and r.json():
            ls = round(float(r.json()[-1]["longShortRatio"]), 2)
    except Exception:
        pass
    try:
        r = requests.get("https://fapi.binance.com/futures/data/takerlongshortRatio",
                         params={"symbol": sym, "period": "1h", "limit": 1}, timeout=2.5, headers=UA)
        if r.ok and isinstance(r.json(), list) and r.json():
            tk = round(float(r.json()[-1]["buySellRatio"]), 2)
    except Exception:
        pass
    return ls, tk


def _cluster_pivots(levels: list[float], tol_pct: float = 0.004) -> list[tuple[float, int]]:
    if not levels:
        return []
    levels = sorted(levels)
    clusters: list[list[float]] = [[levels[0]]]
    for lv in levels[1:]:
        if abs(lv - clusters[-1][-1]) / max(clusters[-1][-1], 1e-12) <= tol_pct:
            clusters[-1].append(lv)
        else:
            clusters.append([lv])
    return [(float(np.mean(g)), len(g)) for g in clusters]


def _liquidity_zones_from_bars(bars) -> dict[str, Any]:
    h, l, c = bars.h, bars.l, bars.c
    px = float(c[-1])
    win = min(len(c), 120)
    hh, ll = h[-win:], l[-win:]
    piv_hi, piv_lo = [], []
    for i in range(2, len(hh) - 2):
        if hh[i] >= hh[i - 1] and hh[i] >= hh[i - 2] and hh[i] >= hh[i + 1] and hh[i] >= hh[i + 2] and hh[i] > px * 1.002:
            piv_hi.append(float(hh[i]))
        if ll[i] <= ll[i - 1] and ll[i] <= ll[i - 2] and ll[i] <= ll[i + 1] and ll[i] <= ll[i + 2] and ll[i] < px * 0.998:
            piv_lo.append(float(ll[i]))
    up_clusters, dn_clusters = _cluster_pivots(piv_hi), _cluster_pivots(piv_lo)
    if up_clusters:
        near_cand = [cl for cl in up_clusters if (cl[0] - px) / px <= 0.05] or up_clusters
        near_cand.sort(key=lambda cl: (-cl[1], cl[0] - px))
        upper_near, upper_touches, upper_major = near_cand[0][0], near_cand[0][1], max(cl[0] for cl in up_clusters)
    else:
        above = [float(x) for x in hh if x > px * 1.003]
        upper_near, upper_major, upper_touches = (float(np.min(above)) if above else px * 1.022), (float(np.max(above)) if above else px * 1.048), 1
    if dn_clusters:
        near_cand = [cl for cl in dn_clusters if (px - cl[0]) / px <= 0.05] or dn_clusters
        near_cand.sort(key=lambda cl: (-cl[1], px - cl[0]))
        lower_near, lower_touches, lower_major = near_cand[0][0], near_cand[0][1], min(cl[0] for cl in dn_clusters)
    else:
        below = [float(x) for x in ll if x < px * 0.997]
        lower_near, lower_major, lower_touches = (float(np.max(below)) if below else px * 0.978), (float(np.min(below)) if below else px * 0.952), 1

    up_dist = round((upper_near - px) / px * 100.0, 2)
    dn_dist = round((px - lower_near) / px * 100.0, 2)
    if up_dist < dn_dist * 0.85:
        magnet, magnet_note = "UPPER MAGNET", f"Short stop cluster closer above (+{up_dist:.2f}% · {upper_touches}x pivot)"
    elif dn_dist < up_dist * 0.85:
        magnet, magnet_note = "LOWER MAGNET", f"Long stop cluster closer below (-{dn_dist:.2f}% · {lower_touches}x pivot)"
    else:
        magnet, magnet_note = "BALANCED POOLS", f"Upper +{up_dist:.2f}% ({upper_touches}x) vs Lower -{dn_dist:.2f}% ({lower_touches}x)"
    return {
        "price": px, "upper_near": round(upper_near, 6), "upper_major": round(upper_major, 6),
        "upper_dist_pct": up_dist, "upper_major_pct": round((upper_major - px) / px * 100.0, 2), "upper_touches": upper_touches,
        "lower_near": round(lower_near, 6), "lower_major": round(lower_major, 6),
        "lower_dist_pct": dn_dist, "lower_major_pct": round((px - lower_major) / px * 100.0, 2), "lower_touches": lower_touches,
        "short_liq_50x": round(px * 1.019, 6), "short_liq_25x": round(px * 1.038, 6),
        "long_liq_50x": round(px * 0.981, 6), "long_liq_25x": round(px * 0.962, 6),
        "magnet": magnet, "magnet_note": magnet_note,
    }


def compute_derivatives_liquidity(feed: Feed, symbols: list[str] | None = None, demo_data: bool = False) -> dict[str, Any]:
    syms = symbols or TOP_DERIV_SYMS
    deriv_map = _fetch_funding_oi_map(syms, demo_data=demo_data)

    def _one(sym: str) -> dict[str, Any] | None:
        try:
            liq = _liquidity_zones_from_bars(feed.candles(sym, "1h", 140))
            dm = deriv_map.get(sym, {})
            fr, oi_m, ls_ratio, taker_ratio = dm.get("funding_pct"), dm.get("oi_usd_m"), dm.get("ls_ratio"), dm.get("taker_ratio")
            if not demo_data and ls_ratio is None:
                ls_ratio, taker_ratio = _fetch_ls_taker(sym)
            crowd = "UNKNOWN" if fr is None else ("LONGS CROWDED" if fr >= 0.02 else ("SHORTS CROWDED" if fr <= -0.01 else "NEUTRAL"))
            if (fr is not None and fr >= 0.02) or (ls_ratio is not None and ls_ratio >= 1.8 and liq["magnet"] == "LOWER MAGNET"):
                trap_alert = "LONG TRAP RISK"
            elif (fr is not None and fr <= -0.01) or (ls_ratio is not None and ls_ratio <= 0.72 and liq["magnet"] == "UPPER MAGNET"):
                trap_alert = "SHORT SQUEEZE RISK"
            else:
                trap_alert = "CLEAN"
            return {"symbol": sym, "funding_pct": fr, "funding_ann_pct": round(fr * 3 * 365, 1) if fr is not None else None,
                    "crowd": crowd, "oi_usd_m": oi_m, "ls_ratio": ls_ratio, "taker_ratio": taker_ratio,
                    "trap_alert": trap_alert, "source": dm.get("source", "structural"), **liq}
        except Exception:
            return None

    rows = [r for r in ThreadPoolExecutor(max_workers=6).map(_one, syms) if r is not None]
    avg_fr = round(float(np.mean([r["funding_pct"] for r in rows if r["funding_pct"] is not None])), 4) if any(r["funding_pct"] is not None for r in rows) else 0.0
    total_oi = round(sum(float(r["oi_usd_m"]) for r in rows if r["oi_usd_m"] is not None), 1)
    return {
        "rows": rows,
        "summary": {"avg_funding_pct": avg_fr, "total_oi_usd_m": total_oi,
                    "upper_magnets": sum(1 for r in rows if r["magnet"] == "UPPER MAGNET"),
                    "lower_magnets": sum(1 for r in rows if r["magnet"] == "LOWER MAGNET"), "pairs": len(rows)},
        "method": METHOD_NOTE, "updated_at": datetime.now(timezone.utc).isoformat(),
    }
