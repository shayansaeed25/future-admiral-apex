"""DeepPocket + Future Admiral Institutional Intelligence Layer (v6.0)."""
from __future__ import annotations

import logging

import math
import re
import xml.etree.ElementTree as ET
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from typing import Any

import numpy as np
import requests

from . import indicators as ix
from . import macro_etf
from .data import Feed
from .models import Bars
from .strategies import STRATEGIES

USER_AGENT = {"User-Agent": "Mozilla/5.0 (NorthlineApexPro/6.0)"}
log = logging.getLogger("unified.deeppocket")

WATCHLIST_20 = [
    "BTCUSDT", "ETHUSDT", "SOLUSDT", "XRPUSDT", "BNBUSDT",
    "DOGEUSDT", "ADAUSDT", "AVAXUSDT", "LINKUSDT", "DOTUSDT",
    "LTCUSDT", "BCHUSDT", "TRXUSDT", "NEARUSDT", "APTUSDT",
    "ARBUSDT", "OPUSDT", "ATOMUSDT", "UNIUSDT", "SUIUSDT",
]

RSS_FEEDS = [
    ("CoinDesk", "https://www.coindesk.com/arc/outboundfeeds/rss/"),
    ("CoinTelegraph", "https://cointelegraph.com/rss"),
    ("Decrypt", "https://decrypt.co/feed"),
    ("TheBlock", "https://www.theblock.co/rss.xml"),
    ("GoogleNews", "https://news.google.com/rss/search?q=bitcoin+OR+federal+reserve+OR+crypto+etf+when:1d&hl=en-US&gl=US&ceid=US:en"),
]

COIN_MAP = {
    "bitcoin": "BTC", "btc": "BTC", "ethereum": "ETH", "eth": "ETH",
    "solana": "SOL", "sol": "SOL", "binance": "BNB", "bnb": "BNB",
    "ripple": "XRP", "xrp": "XRP", "dogecoin": "DOGE", "doge": "DOGE",
    "cardano": "ADA", "avalanche": "AVAX", "chainlink": "LINK", "sui": "SUI",
    "litecoin": "LTC", "polkadot": "DOT", "near": "NEAR", "tron": "TRX",
    "aptos": "APT", "arbitrum": "ARB", "optimism": "OP", "uniswap": "UNI",
}

NEWS_CATEGORIES = {
    "ETF / Institutional": ("etf", "blackrock", "fidelity", "inflow", "outflow", "institutional", "treasury", "saylor"),
    "Macro / Fed": ("fed", "fomc", "powell", "cpi", "ppi", "inflation", "rate cut", "rate hike", "tariff", "recession", "goldman"),
    "Hack / Exploit": ("hack", "exploit", "drained", "breach", "rug pull", "stolen", "vulnerability"),
    "Listing / Delisting": ("lists", "listing", "delist", "perpetual futures"),
    "Regulation / SEC": ("sec ", "lawsuit", "regulation", "ban", "approval", "approve"),
}

CATEGORY_WEIGHT = {"ETF / Institutional": 1.6, "Macro / Fed": 1.5, "Hack / Exploit": 1.8, "Regulation / SEC": 1.4, "Listing / Delisting": 1.0, "Market": 1.0}
BULL_WORDS = ("inflow", "rate cut", "approve", "approval", "all-time high", "surge", "rally", "accumulat", "bullish", "breakout", "recovery", "soar", "adoption", "diplomacy", "ceasefire")
BEAR_WORDS = ("outflow", "rate hike", "hawkish", "hack", "exploit", "ban", "crackdown", "lawsuit", "liquidat", "crash", "plunge", "sell-off", "selloff", "bearish", "recession", "bankruptcy", "tariff")


def _clamp(v: float, lo: float = -100.0, hi: float = 100.0) -> float:
    return max(lo, min(hi, v))


def active_session(now: datetime | None = None) -> dict[str, Any]:
    now = now or datetime.now(timezone.utc)
    h = now.hour
    if 13 <= h < 17:
        return {"name": "London-NY Overlap", "quality": "PRIME", "bonus": 8}
    if 7 <= h < 13:
        return {"name": "London Session", "quality": "HIGH", "bonus": 5}
    if 17 <= h < 22:
        return {"name": "US Session", "quality": "HIGH", "bonus": 4}
    return {"name": "Asia Session", "quality": "QUIET", "bonus": -4}


def _classify_headline(title: str) -> tuple[str, list[str], float, str]:
    low = title.lower()
    cat = "Market"
    for name, kws in NEWS_CATEGORIES.items():
        if any(k in low for k in kws):
            cat = name
            break
    coins = sorted({sym for kw, sym in COIN_MAP.items() if re.search(rf"\b{re.escape(kw)}\b", low)})
    raw = sum(1.0 for w in BULL_WORDS if w in low) - sum(1.0 for w in BEAR_WORDS if w in low)
    score = round(raw * CATEGORY_WEIGHT.get(cat, 1.0), 2)
    sentiment = "BULLISH" if score > 0 else ("BEARISH" if score < 0 else "NEUTRAL")
    return cat, coins[:4], score, sentiment


def fetch_crypto_news(demo_data: bool = False, limit: int = 24) -> list[dict[str, Any]]:
    if demo_data:
        now_s = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC")
        return [
            {"source": "CoinDesk", "title": "Spot Bitcoin ETF flows show institutional repositioning ahead of macro data", "category": "ETF / Institutional", "coins": ["BTC"], "sentiment": "BULLISH", "score": 1.6, "published": now_s, "link": ""},
            {"source": "CoinTelegraph", "title": "US 10Y Treasury yields ease 12bps as CPI expectations cool", "category": "Macro / Fed", "coins": ["BTC", "ETH"], "sentiment": "BULLISH", "score": 1.5, "published": now_s, "link": ""},
            {"source": "Decrypt", "title": "Over $210M in leveraged crypto positions liquidated during volatility spike", "category": "Market", "coins": ["BTC", "SOL"], "sentiment": "BEARISH", "score": -1.0, "published": now_s, "link": ""},
            {"source": "TheBlock", "title": "Solana and Ethereum perpetual open interest rises in US session", "category": "Market", "coins": ["ETH", "SOL"], "sentiment": "NEUTRAL", "score": 0.0, "published": now_s, "link": ""},
        ]

    items: list[dict[str, Any]] = []
    seen: set[str] = set()

    def _one(src_url: tuple[str, str]) -> list[dict[str, Any]]:
        src, url = src_url
        out = []
        try:
            r = requests.get(url, headers=USER_AGENT, timeout=8)
            r.raise_for_status()
            root = ET.fromstring(r.content)
            for node in root.findall(".//item")[:8]:
                title = (node.findtext("title") or "").strip()
                link = (node.findtext("link") or "").strip()
                pub = (node.findtext("pubDate") or "").strip()[:25]
                if not title:
                    continue
                cat, coins, sc, sent = _classify_headline(title)
                out.append({"source": src, "title": title, "category": cat, "coins": coins, "sentiment": sent, "score": sc, "published": pub, "link": link})
        except Exception:
            pass
        return out

    with ThreadPoolExecutor(max_workers=5) as pool:
        for batch in pool.map(_one, RSS_FEEDS):
            for it in batch:
                key = it["title"].lower()[:70]
                if key not in seen:
                    seen.add(key)
                    items.append(it)
    return items[:limit]


def _fetch_fear_greed() -> tuple[float | None, str]:
    try:
        r = requests.get("https://api.alternative.me/fng/?limit=1", headers=USER_AGENT, timeout=6)
        r.raise_for_status()
        d = r.json()["data"][0]
        val = int(d["value"])
        label = d.get("value_classification", "")
        return round((val - 50) * 2.0, 1), f"Fear & Greed {val}/100 ({label})"
    except Exception:
        return None, "Unavailable"


def _fetch_btc_derivatives() -> tuple[float | None, str, str]:
    def _score_rate(rate_8h: float, src_lbl: str) -> tuple[float, str, str]:
        bps = rate_8h * 10_000
        if bps >= 6.0:
            sc, trap = -40.0, "LONGS CROWDED"
        elif bps <= -4.0:
            sc, trap = 35.0, "SHORTS CROWDED"
        else:
            sc, trap = _clamp(bps * 10.0, -35.0, 35.0), "BALANCED"
        return round(sc, 1), f"funding {rate_8h * 100:+.4f}% ({bps:+.2f} bps · {src_lbl})", trap

    try:
        r = requests.get("https://fapi.binance.com/fapi/v1/premiumIndex", params={"symbol": "BTCUSDT"}, headers=USER_AGENT, timeout=4.5)
        if r.ok and "lastFundingRate" in r.json():
            return _score_rate(float(r.json()["lastFundingRate"]), "Binance")
    except Exception:
        pass
    try:
        r = requests.post("https://api.hyperliquid.xyz/info", json={"type": "metaAndAssetCtxs"}, headers=USER_AGENT, timeout=5.5)
        if r.ok:
            data = r.json()
            for meta, ctx in zip(data[0].get("universe", []), data[1]):
                if meta.get("name") == "BTC":
                    return _score_rate(float(ctx.get("funding", 0.0)) * 8.0, "Hyperliquid")
    except Exception:
        pass
    try:
        r = requests.get("https://api.bybit.com/v5/market/tickers", params={"category": "linear", "symbol": "BTCUSDT"}, headers=USER_AGENT, timeout=5.0)
        if r.ok:
            lst = r.json().get("result", {}).get("list", [])
            if lst and lst[0].get("fundingRate"):
                return _score_rate(float(lst[0]["fundingRate"]), "Bybit")
    except Exception:
        pass
    try:
        r = requests.get("https://futures.kraken.com/derivatives/api/v3/tickers", headers=USER_AGENT, timeout=5.5)
        if r.ok:
            for t in r.json().get("tickers", []):
                if t.get("symbol") == "PF_XBTUSD" and t.get("fundingRate") is not None and float(t.get("markPrice") or 0) > 0:
                    # Kraken reports funding as an absolute quote amount per hour: convert to a fraction, then to an 8h equivalent
                    rate_8h = float(t["fundingRate"]) / float(t["markPrice"]) * 8.0
                    if abs(rate_8h) <= 0.01:          # > 1 % per 8h is a unit error, not a market
                        return _score_rate(rate_8h, "Kraken")
    except Exception:
        pass
    return None, "Unavailable", "UNKNOWN"


def _fetch_taker_cvd(b1: Bars | None, demo_data: bool = False) -> tuple[float | None, str]:
    if not demo_data:
        try:
            r = requests.get("https://fapi.binance.com/futures/data/takerlongshortRatio",
                             params={"symbol": "BTCUSDT", "period": "1h", "limit": 12}, headers=USER_AGENT, timeout=4.5)
            if r.ok:
                rows = r.json()
                if isinstance(rows, list) and rows:
                    ratios = [float(x["buySellRatio"]) for x in rows if x.get("buySellRatio")]
                    if ratios:
                        avg_r = float(np.mean(ratios[-6:]))
                        return round(_clamp((avg_r - 1.0) * 260.0), 1), f"Taker B/S 6h {avg_r:.2f}x (1h {ratios[-1]:.2f}x · Binance Perp)"
        except Exception:
            pass
    if b1 is not None and len(b1) >= 24:
        h, l, c, v = b1.h[-24:], b1.l[-24:], b1.c[-24:], b1.v[-24:]
        rng = np.where((h - l) > 0, h - l, 1.0)
        buy_frac = np.clip((c - l) / rng, 0.0, 1.0)
        delta = np.sum((2.0 * buy_frac - 1.0) * v)
        tot_v = float(np.sum(v))
        if tot_v > 0:
            imbal = float(delta / tot_v)
            lbl = "Buy pressure" if imbal > 0.05 else ("Sell pressure" if imbal < -0.05 else "Balanced flow")
            return round(_clamp(imbal * 160.0), 1), f"24h Candle CVD {imbal * 100:+.1f}% ({lbl})"
    return None, "Unavailable"


def _compute_breadth(feed: Feed, demo_data: bool = False) -> tuple[float | None, str, dict[str, int]]:
    sample = WATCHLIST_20[:10]

    def _one(sym: str) -> int | None:
        try:
            b = feed.candles(sym, "1h", 80)
            c = b.c
            e20, e50 = ix.ema(c, 20)[-1], ix.ema(c, 50)[-1]
            if not (np.isfinite(e20) and np.isfinite(e50)):
                return 0
            if c[-1] > e20 and e20 > e50:
                return 1
            if c[-1] < e20 and e20 < e50:
                return -1
            return 0
        except Exception:
            return None

    vals: list[int] = []
    with ThreadPoolExecutor(max_workers=5) as pool:
        for res in pool.map(_one, sample):
            if res is not None:
                vals.append(res)
    if not vals:
        return None, "Unavailable", {"bull": 0, "bear": 0, "mixed": 0, "total": 0}
    bull = sum(1 for x in vals if x == 1)
    bear = sum(1 for x in vals if x == -1)
    mixed = len(vals) - bull - bear
    return round(_clamp(((bull - bear) / len(vals)) * 100.0), 1), f"{bull}/{len(vals)} bullish · {bear}/{len(vals)} bearish · {mixed} mixed", {
        "bull": bull, "bear": bear, "mixed": mixed, "total": len(vals)
    }


def _score_etf_flows(etf: dict[str, Any]) -> tuple[float | None, str]:
    btc, eth, sol = etf.get("BTC") or {}, etf.get("ETH") or {}, etf.get("SOL") or {}
    b1, b7 = btc.get("latest_usd_m"), btc.get("seven_day_usd_m")
    e7, s7 = eth.get("seven_day_usd_m"), sol.get("seven_day_usd_m")
    if b1 is None and b7 is None:
        return None, "ETF flow feeds unavailable"
    comp = 0.0
    if b1 is not None:
        comp += _clamp((float(b1) / 350.0) * 55.0, -55.0, 55.0)
    if b7 is not None:
        comp += _clamp((float(b7) / 1400.0) * 35.0, -35.0, 35.0)
    comp += _clamp(((float(e7 or 0.0) + float(s7 or 0.0)) / 400.0) * 10.0, -10.0, 10.0)
    det = f"BTC 1D ${float(b1 or 0):+.1f}M · 7D ${float(b7 or 0):+.1f}M"
    if e7 is not None:
        det += f" · ETH 7D ${float(e7):+.1f}M"
    return round(_clamp(comp), 1), det


def _volatility_state(b1: Bars | None) -> dict[str, Any]:
    if b1 is None or len(b1) < 60:
        return {"state": "UNKNOWN", "bbw_pct": None, "atr_pct": None, "note": "Insufficient bars"}
    mid, up, lo = ix.bollinger(b1.c, 20, 2.0)
    bbw = np.where((mid > 0) & np.isfinite(mid), (up - lo) / mid * 100.0, np.nan)
    valid = bbw[np.isfinite(bbw)]
    a14 = ix.atr(b1.h, b1.l, b1.c, 14)[-1]
    atr_pct = round(float(a14 / b1.c[-1] * 100.0), 2) if np.isfinite(a14) and b1.c[-1] > 0 else None
    if len(valid) < 20:
        return {"state": "NORMAL", "bbw_pct": None, "atr_pct": atr_pct, "note": "Normal volatility"}
    cur = float(valid[-1])
    pct_rank = float(np.mean(valid[-120:] <= cur) * 100.0)
    if pct_rank <= 20.0:
        return {"state": "SQUEEZE", "bbw_pct": round(cur, 2), "atr_pct": atr_pct, "pct_rank": round(pct_rank, 0),
                "note": f"Compression squeeze (BBW {cur:.2f}%, {pct_rank:.0f}th pct) — breakout move loading"}
    if pct_rank >= 82.0:
        return {"state": "EXPANSION", "bbw_pct": round(cur, 2), "atr_pct": atr_pct, "pct_rank": round(pct_rank, 0),
                "note": f"High volatility expansion (BBW {cur:.2f}%, {pct_rank:.0f}th pct) — widen stops / cut leverage"}
    return {"state": "NORMAL", "bbw_pct": round(cur, 2), "atr_pct": atr_pct, "pct_rank": round(pct_rank, 0),
            "note": f"Balanced volatility (BBW {cur:.2f}%, ATR {atr_pct or 0:.2f}%)"}


def _build_playbook(score: float, trap: str, vol_state: dict[str, Any], macro: dict[str, Any], breadth: dict[str, int]) -> dict[str, Any]:
    fomc_blk = bool(macro.get("fomc_blackout"))
    warnings: list[str] = []
    if fomc_blk:
        warnings.append("FOMC Decision Blackout active — avoid new leverage entries")
    if trap == "LONGS CROWDED":
        warnings.append("Funding elevated: Longs crowded — watch for long-squeeze flush before chasing")
    elif trap == "SHORTS CROWDED":
        warnings.append("Negative funding: Shorts crowded — high short-squeeze bounce potential")
    if vol_state.get("state") == "SQUEEZE":
        warnings.append("Volatility Squeeze active — expect sharp directional expansion")
    elif vol_state.get("state") == "EXPANSION":
        warnings.append("Volatility Expansion — keep position size conservative and respect ATR stops")
    if breadth.get("total", 0) >= 6 and score >= 15 and breadth.get("bull", 0) <= 2:
        warnings.append("Divergence: BTC strong while altcoin breadth is weak (selective rotation)")

    if fomc_blk:
        return {"headline": "FOMC BLACKOUT · CAPITAL PROTECTION", "risk_mode": "DEFENSIVE (0.25x-0.5x)",
                "action": "Stand aside or cut risk 50% until post-FOMC volatility settles.", "warnings": warnings}
    if score >= 38:
        return {"headline": "STRONG RISK-ON · TREND PULLBACKS FAVORED", "risk_mode": "STANDARD (1.0x)",
                "action": "Prioritize LONG pullbacks to EMA20 and confirmed breakouts; avoid counter-trend shorts.", "warnings": warnings}
    if score >= 15:
        return {"headline": "BULLISH BIAS · SELECTIVE LONGS", "risk_mode": "STANDARD (0.75x-1.0x)",
                "action": "Favor Tier-A LONG setups aligned with 4H structure; take partial profits at TP1 (1.2R).", "warnings": warnings}
    if score <= -38:
        return {"headline": "STRONG RISK-OFF · SHORT RALLIES / PRESERVE CASH", "risk_mode": "DEFENSIVE (0.5x-0.75x)",
                "action": "Prioritize SHORT rejections at EMA20/resistance; avoid catching falling knives.", "warnings": warnings}
    if score <= -15:
        return {"headline": "BEARISH BIAS · SELECTIVE SHORTS", "risk_mode": "CAUTIOUS (0.5x-0.75x)",
                "action": "Favor Tier-A SHORT setups and strict ATR stops; keep long exposure minimal.", "warnings": warnings}
    return {"headline": "RANGE / CHOP REGIME · MEAN REVERSION ONLY", "risk_mode": "REDUCED (0.5x)",
            "action": "Mixed institutional flow — trade Liquidity Sweeps at range extremes or wait for breakout.", "warnings": warnings}


def compute_market_regime(feed: Feed, demo_data: bool = False, etf_api_key: str = "") -> dict[str, Any]:
    parts: dict[str, dict[str, Any]] = {}
    with ThreadPoolExecutor(max_workers=6) as pool:
        f_news = pool.submit(fetch_crypto_news, demo_data)
        f_macro = pool.submit(macro_etf.fetch_global_macro, demo_data)
        f_etf = pool.submit(macro_etf.fetch_etf_flows, etf_api_key, demo_data)
        f_breadth = pool.submit(_compute_breadth, feed, demo_data)
        f_fg = pool.submit(_fetch_fear_greed) if not demo_data else None
        f_der = pool.submit(_fetch_btc_derivatives) if not demo_data else None

        news, macro, etf = f_news.result(), f_macro.result(), f_etf.result()
        br_sc, br_txt, br_counts = f_breadth.result()
        fg_sc, fg_txt = (28.0, "Fear & Greed 64/100 (Preview)") if demo_data else f_fg.result()
        der_sc, der_txt, trap = (12.0, "funding +0.0100% (Preview)", "BALANCED") if demo_data else f_der.result()

    b1: Bars | None = None
    try:
        b1 = feed.candles("BTCUSDT", "1h", 180)
        c1 = b1.c
        e20_1, e50_1 = ix.ema(c1, 20)[-1], ix.ema(c1, 50)[-1]
        r1 = ix.rsi(c1, 14)[-1]
        ret7d = (c1[-1] - c1[-169]) / c1[-169] * 100 if len(c1) > 169 else ((c1[-1] - c1[0]) / c1[0] * 100)
        d1_arrow = "↑" if c1[-1] > e20_1 else "↓"
        try:
            b4 = feed.candles("BTCUSDT", "4h", 90)
            r4 = ix.rsi(b4.c, 14)[-1]
            d4_arrow = "↑" if b4.c[-1] > ix.ema(b4.c, 20)[-1] else "↓"
        except Exception:
            r4, d4_arrow = r1, d1_arrow
        mom = (25.0 if c1[-1] > e20_1 else -25.0) + (25.0 if e20_1 > e50_1 else -25.0) + _clamp((r1 - 50) * 1.4, -25, 25) + _clamp(ret7d * 3.0, -25, 25)
        parts["btc_momentum"] = {"label": "BTC Momentum (20%)", "score": round(_clamp(mom), 1), "weight": 0.20,
                                 "detail": f"BTC ${c1[-1]:,.0f} · 1h {d1_arrow} RSI {r1:.0f} · 4h {d4_arrow} RSI {r4:.0f} · 7d {ret7d:+.1f}%"}
    except Exception as exc:
        parts["btc_momentum"] = {"label": "BTC Momentum (20%)", "score": 0.0, "weight": 0.0, "detail": f"Unavailable ({exc})"}

    etf_sc, etf_det = _score_etf_flows(etf)
    parts["etf_flows"] = {"label": "Spot ETF Flows (12%)", "score": etf_sc if etf_sc is not None else 0.0, "weight": 0.12 if etf_sc is not None else 0.0, "detail": etf_det}
    parts["breadth"] = {"label": "Market Breadth (10%)", "score": br_sc if br_sc is not None else 0.0, "weight": 0.10 if br_sc is not None else 0.0, "detail": br_txt}
    cvd_sc, cvd_det = _fetch_taker_cvd(b1, demo_data=demo_data)
    parts["taker_cvd"] = {"label": "Taker CVD Flow (10%)", "score": cvd_sc if cvd_sc is not None else 0.0, "weight": 0.10 if cvd_sc is not None else 0.0, "detail": cvd_det}
    parts["derivatives"] = {"label": "Derivatives / Funding (10%)", "score": der_sc if der_sc is not None else 0.0, "weight": 0.10 if der_sc is not None else 0.0, "detail": f"{der_txt} · {trap}" if der_sc is not None else der_txt}

    if news:
        avg_sc = sum(n["score"] for n in news) / max(1, len(news))
        bulls = sum(1 for n in news if n["sentiment"] == "BULLISH")
        bears = sum(1 for n in news if n["sentiment"] == "BEARISH")
        parts["news"] = {"label": "News / Catalysts (10%)", "score": round(math.tanh(avg_sc * 1.4) * 100.0, 1), "weight": 0.10, "detail": f"{len(news)} headlines · {bulls} bullish / {bears} bearish"}
    else:
        parts["news"] = {"label": "News / Catalysts (10%)", "score": 0.0, "weight": 0.0, "detail": "No headlines fetched"}

    ms = macro.get("macro_score")
    parts["macro"] = {"label": "Macro · DXY · VIX (8%)", "score": ms if ms is not None else 0.0, "weight": 0.08 if ms is not None else 0.0, "detail": macro.get("macro_detail", "Unavailable")}
    ys = macro.get("us10y_score")
    parts["us10y"] = {"label": "US 10Y Yield (6%)", "score": ys if ys is not None else 0.0, "weight": 0.06 if ys is not None else 0.0, "detail": macro.get("us10y_detail", "Unavailable")}
    parts["sentiment"] = {"label": "Fear & Greed (7%)", "score": fg_sc if fg_sc is not None else 0.0, "weight": 0.07 if fg_sc is not None else 0.0, "detail": fg_txt}
    gs = macro.get("global_score")
    parts["global"] = {"label": "Global MCap & Dom (7%)", "score": gs if gs is not None else 0.0, "weight": 0.07 if gs is not None else 0.0, "detail": macro.get("global_detail", "Unavailable")}

    tot_w = sum(p["weight"] for p in parts.values())
    score = round(sum(p["score"] * p["weight"] for p in parts.values()) / tot_w, 1) if tot_w > 0 else 0.0
    label = "STRONG BULLISH" if score >= 40 else ("BULLISH" if score >= 15 else ("STRONG BEARISH" if score <= -40 else ("BEARISH" if score <= -15 else "NEUTRAL")))
    vol_state = _volatility_state(b1)
    playbook = _build_playbook(score, trap, vol_state, macro, br_counts)
    return {
        "score": score, "label": label, "factor_count": len(parts), "coverage": round(tot_w * 100),
        "session": active_session(), "volatility": vol_state, "playbook": playbook,
        "components": parts, "macro": macro, "etf": etf, "news": news,
        "updated_at": datetime.now(timezone.utc).isoformat(),
    }


def scan_watchlist_desk(feed: Feed, symbols: list[str] | None = None) -> dict[str, Any]:
    syms = symbols or WATCHLIST_20

    def _bias(bars: Bars) -> str:
        c = bars.c
        e20, e50 = ix.ema(c, 20)[-1], ix.ema(c, 50)[-1]
        return "BULLISH" if (c[-1] > e20 and e20 > e50) else ("BEARISH" if (c[-1] < e20 and e20 < e50) else "MIXED")

    def _eval(sym: str) -> dict[str, Any] | None:
        try:
            b1 = feed.candles(sym, "1h", 120)
            c, h, l, v = b1.c, b1.h, b1.l, b1.v
            px, e20, r1 = float(c[-1]), float(ix.ema(c, 20)[-1]), float(ix.rsi(c, 14)[-1])
            vavg = float(ix.sma(v, 20)[-2]) if len(v) > 21 else float(np.mean(v[-20:]))
            vrat = round(float(v[-1] / vavg), 2) if vavg > 0 else 1.0
            dist_pct = round((px - e20) / e20 * 100, 2) if e20 > 0 else 0.0
            b1_dir = _bias(b1)
            try:
                b4 = feed.candles(sym, "4h", 90)
                b4_dir, adx4 = _bias(b4), round(float(ix.adx(b4.h, b4.l, b4.c)[-1]), 1)
            except Exception:
                b4_dir, adx4 = b1_dir, round(float(ix.adx(h, l, c)[-1]), 1)
            try:
                bd_dir = _bias(feed.candles(sym, "1d", 70))
            except Exception:
                bd_dir = b4_dir

            high_alert = False
            if bd_dir == "BEARISH" and b4_dir == "BEARISH":
                if abs(dist_pct) <= 0.35:
                    note, high_alert = f"Bearish 1H setup forming at EMA20 ({dist_pct:+.1f}%, RSI {r1:.0f}, vol {vrat}x) — awaiting breakdown/reclaim", True
                elif dist_pct > 0.35:
                    note = f"Bearish HTF bias · counter-bounce above 1H EMA20 ({dist_pct:+.1f}%, RSI {r1:.0f}) — watching for rejection"
                else:
                    note = f"Bearish bias (RSI {r1:.0f}, EMA20 {dist_pct:+.1f}%, vol {vrat}x) — trend continuation"
            elif bd_dir == "BULLISH" and b4_dir == "BULLISH":
                if abs(dist_pct) <= 0.35:
                    note, high_alert = f"Bullish 1H setup forming at EMA20 ({dist_pct:+.1f}%, RSI {r1:.0f}, vol {vrat}x) — awaiting breakout/reclaim", True
                elif dist_pct < -0.35:
                    note = f"Bullish HTF bias · pullback below 1H EMA20 ({dist_pct:+.1f}%, RSI {r1:.0f}) — watching for reclaim"
                else:
                    note = f"Bullish bias (RSI {r1:.0f}, EMA20 {dist_pct:+.1f}%, vol {vrat}x) — uptrend active"
            else:
                note = f"Mixed/Range structure (1H RSI {r1:.0f}, EMA20 {dist_pct:+.1f}%, vol {vrat}x) — awaiting HTF alignment"
            return {"symbol": sym, "price": px, "d1": bd_dir, "h4": b4_dir, "h1": b1_dir,
                    "adx4": adx4, "rsi1": round(r1, 1), "ema20_dist": dist_pct, "vol_ratio": vrat,
                    "high_alert": high_alert, "note": note}
        except Exception:
            return None

    rows = [r for r in ThreadPoolExecutor(max_workers=6).map(_eval, syms) if r is not None]
    rows.sort(key=lambda x: (not x["high_alert"], abs(x["ema20_dist"])))
    bull = sum(1 for r in rows if r["h1"] == "BULLISH")
    bear = sum(1 for r in rows if r["h1"] == "BEARISH")
    return {"rows": rows, "breadth": {"total": len(rows), "bullish": bull, "bearish": bear, "mixed": len(rows) - bull - bear},
            "high_alerts": [r["symbol"].replace("USDT", "") for r in rows if r["high_alert"]],
            "updated_at": datetime.now(timezone.utc).isoformat()}


def scan_smart_money(feed: Feed, symbols: list[str], tf: str = "1h", regime_score: float = 0.0) -> list[dict[str, Any]]:
    sess = active_session()
    target_syms = symbols[:12]
    family_map = {
        "ema_cross": "trend", "supertrend_flip": "trend", "admiral_pullback": "trend", "smc_ema20_pullback": "trend",
        "macd_cross": "momentum", "rsi_reversion": "oscillator", "bollinger_reversion": "oscillator",
        "bollinger_breakout": "breakout", "donchian_breakout": "breakout", "admiral_breakout": "breakout",
        "deeppocket_whale": "whale", "smc_liquidity_sweep": "smc", "smc_cvd_breakdown": "smc",
    }

    def _eval_one(sym: str) -> dict[str, Any] | None:
        try:
            bars = feed.candles(sym, tf, 160)
            c, h, l, v = bars.c, bars.h, bars.l, bars.v
            i = len(bars) - 1
            e20, e50 = ix.ema(c, 20), ix.ema(c, 50)
            r14, atr_val = ix.rsi(c, 14)[i], ix.atr(h, l, c)[i]
            vavg = ix.sma(v, 20)[i - 1] if i > 20 else float(np.mean(v[-20:]))
            vol_ratio = float(v[i] / vavg) if vavg and np.isfinite(vavg) and vavg > 0 else 1.0
            long_strats, short_strats, long_fams, short_fams = [], [], set(), set()
            sig_now_any = False
            for sid, strat in STRATEGIES.items():
                if len(bars) < strat.warmup + 5:
                    continue
                sig = strat.fn(bars)
                sig_now_any = sig_now_any or bool(int(sig[i]))
                s_val = int(sig[i]) or int(sig[i - 1])
                if s_val == 1:
                    long_strats.append(sid); long_fams.add(family_map.get(sid, "other"))
                elif s_val == -1:
                    short_strats.append(sid); short_fams.add(family_map.get(sid, "other"))
            if len(long_fams) >= len(short_fams) and long_strats:
                side, active_strats, fams = "LONG", long_strats, long_fams
            elif short_strats:
                side, active_strats, fams = "SHORT", short_strats, short_fams
            else:
                side = "LONG" if (c[i] > e20[i] and e20[i] > e50[i]) else ("SHORT" if (c[i] < e20[i] and e20[i] < e50[i]) else "NEUTRAL")
                active_strats, fams = [], set()
            trend_pts = 28 if ((side == "LONG" and c[i] > e20[i] > e50[i]) or (side == "SHORT" and c[i] < e20[i] < e50[i])) else 12
            vol_pts = min(25, int(vol_ratio * 10))
            conf_pts = min(25, len(fams) * 9 + (4 if len(active_strats) >= 2 else 0))
            aligned_regime = (side == "LONG" and regime_score >= 10) or (side == "SHORT" and regime_score <= -10)
            against_regime = (side == "LONG" and regime_score <= -30) or (side == "SHORT" and regime_score >= 30)
            regime_pts = 20 if aligned_regime else (4 if against_regime else 12)
            quality = int(max(0, min(100, trend_pts + vol_pts + conf_pts + regime_pts + sess["bonus"])))
            tier = "A" if (quality >= 74 and len(fams) >= 2 and not against_regime) else ("B" if quality >= 56 and active_strats else "C")
            px = float(c[i])
            risk = float(1.5 * atr_val) if np.isfinite(atr_val) and atr_val > 0 else px * 0.015
            sgn = 1 if side == "LONG" else -1
            return {
                "symbol": sym, "tf": tf, "price": px, "side": side, "quality": quality, "tier": tier,
                "bar_ts": int(bars.ts[i]), "atr": float(atr_val) if np.isfinite(atr_val) else None, "validated": False,
                "fresh": bool(int(sig_now_any)),
                "vol_ratio": round(vol_ratio, 2), "rsi": round(float(r14), 1) if np.isfinite(r14) else 50.0,
                "families": sorted(fams), "triggers": active_strats[:4],
                "sl": round(px - sgn * risk, 6) if side != "NEUTRAL" else None,
                "tp1": round(px + sgn * risk * 1.0, 6) if side != "NEUTRAL" else None,
                "tp2": round(px + sgn * risk * 2.0, 6) if side != "NEUTRAL" else None,
            }
        except Exception as exc:  # noqa: BLE001
            log.warning("screener: %s skipped (%s)", sym, exc)
            return None

    rows = [r for r in ThreadPoolExecutor(max_workers=6).map(_eval_one, target_syms) if r is not None]
    rows.sort(key=lambda x: ({"A": 3, "B": 2, "C": 1}[x["tier"]], x["quality"], x["vol_ratio"]), reverse=True)
    return rows
