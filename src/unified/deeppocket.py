"""DeepPocket + Future Admiral Institutional Intelligence Layer.

- Full 7-Factor Market Regime (-100..+100):
  BTC Momentum (30%) · News (20%) · Global Macro (10%) · US10Y Yield (10%)
  Sentiment/F&G (10%) · Global Crypto Market (10%) · Derivatives/Funding (10%)
- Future Admiral 20-Pair Multi-Timeframe Watchlist Desk (1D / 4H / 1H + ADX + Breadth + High-Alert Radar)
- DeepPocket Smart Money Quality Screener (0-100 Score + Tier A/B/C)
"""
from __future__ import annotations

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

USER_AGENT = {"User-Agent": "Mozilla/5.0 (NorthlineApexPro/2.0)"}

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
    score = sum(1.0 for w in BULL_WORDS if w in low) - sum(1.0 for w in BEAR_WORDS if w in low)
    sentiment = "BULLISH" if score > 0 else ("BEARISH" if score < 0 else "NEUTRAL")
    return cat, coins[:4], score, sentiment


def fetch_crypto_news(demo_data: bool = False, limit: int = 24) -> list[dict[str, Any]]:
    if demo_data:
        now_s = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC")
        return [
            {"source": "CoinDesk", "title": "Spot Bitcoin ETF flows show institutional repositioning ahead of macro data", "category": "ETF / Institutional", "coins": ["BTC"], "sentiment": "BULLISH", "score": 1.0, "published": now_s, "link": ""},
            {"source": "CoinTelegraph", "title": "US 10Y Treasury yields ease 12bps as CPI expectations cool", "category": "Macro / Fed", "coins": ["BTC", "ETH"], "sentiment": "BULLISH", "score": 1.0, "published": now_s, "link": ""},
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


def _fetch_btc_derivatives() -> tuple[float | None, str]:
    """Fetch BTC 8h funding rate with US-friendly fallbacks (Binance -> Hyperliquid -> Bybit -> Kraken)."""
    def _score_rate(rate_8h: float, src_lbl: str) -> tuple[float, str]:
        bps = rate_8h * 10_000
        sc = -35.0 if bps > 6.0 else (25.0 if bps < -4.0 else _clamp(bps * 10.0, -40.0, 40.0))
        return round(sc, 1), f"funding {rate_8h * 100:+.4f}% ({bps:+.2f} bps · {src_lbl})"

    # 1. Binance Futures
    try:
        r = requests.get("https://fapi.binance.com/fapi/v1/premiumIndex", params={"symbol": "BTCUSDT"}, headers=USER_AGENT, timeout=4.5)
        if r.ok and "lastFundingRate" in r.json():
            return _score_rate(float(r.json()["lastFundingRate"]), "Binance")
    except Exception:
        pass

    # 2. Hyperliquid (100% US-accessible on GitHub Actions, hourly funding -> x8 for 8h equivalent)
    try:
        r = requests.post("https://api.hyperliquid.xyz/info", json={"type": "metaAndAssetCtxs"}, headers=USER_AGENT, timeout=5.5)
        if r.ok:
            data = r.json()
            uni = data[0].get("universe", [])
            ctxs = data[1]
            for meta, ctx in zip(uni, ctxs):
                if meta.get("name") == "BTC":
                    rate_8h = float(ctx.get("funding", 0.0)) * 8.0
                    return _score_rate(rate_8h, "Hyperliquid")
    except Exception:
        pass

    # 3. Bybit Linear
    try:
        r = requests.get("https://api.bybit.com/v5/market/tickers", params={"category": "linear", "symbol": "BTCUSDT"}, headers=USER_AGENT, timeout=5.0)
        if r.ok:
            lst = r.json().get("result", {}).get("list", [])
            if lst and lst[0].get("fundingRate"):
                return _score_rate(float(lst[0]["fundingRate"]), "Bybit")
    except Exception:
        pass

    # 4. Kraken Futures (100% US-accessible)
    try:
        r = requests.get("https://futures.kraken.com/derivatives/api/v3/tickers", headers=USER_AGENT, timeout=5.5)
        if r.ok:
            for t in r.json().get("tickers", []):
                if t.get("symbol") == "PF_XBTUSD" and t.get("fundingRate") is not None:
                    return _score_rate(float(t["fundingRate"]) * 8.0, "Kraken")
    except Exception:
        pass

    return None, "Unavailable"


def compute_market_regime(feed: Feed, demo_data: bool = False, etf_api_key: str = "") -> dict[str, Any]:
    """Compute FULL 7-Factor DeepPocket Market Regime (-100..+100) + Global Macro + Spot ETF Flows."""
    parts: dict[str, dict[str, Any]] = {}

    with ThreadPoolExecutor(max_workers=4) as pool:
        f_news = pool.submit(fetch_crypto_news, demo_data)
        f_macro = pool.submit(macro_etf.fetch_global_macro, demo_data)
        f_etf = pool.submit(macro_etf.fetch_etf_flows, etf_api_key, demo_data)
        f_fg = pool.submit(_fetch_fear_greed) if not demo_data else None
        f_der = pool.submit(_fetch_btc_derivatives) if not demo_data else None

        news = f_news.result()
        macro = f_macro.result()
        etf = f_etf.result()
        fg_sc, fg_txt = (28.0, "Fear & Greed 64/100 (Preview)") if demo_data else f_fg.result()
        der_sc, der_txt = (12.0, "funding +0.0100% (Preview)") if demo_data else f_der.result()

    # 1. BTC Momentum (30%) — 1h / 4h / 1d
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
        parts["btc_momentum"] = {
            "label": "BTC Momentum (30%)", "score": round(_clamp(mom), 1), "weight": 0.30,
            "detail": f"BTC ${c1[-1]:,.0f} · 1h {d1_arrow} RSI {r1:.0f} · 4h {d4_arrow} RSI {r4:.0f} · 7d {ret7d:+.1f}%",
        }
    except Exception as exc:
        parts["btc_momentum"] = {"label": "BTC Momentum (30%)", "score": 0.0, "weight": 0.0, "detail": f"Unavailable ({exc})"}

    # 2. News / World Sentiment (20%)
    if news:
        avg_sc = sum(n["score"] for n in news) / max(1, len(news))
        bulls = sum(1 for n in news if n["sentiment"] == "BULLISH")
        bears = sum(1 for n in news if n["sentiment"] == "BEARISH")
        parts["news"] = {"label": "News / World (20%)", "score": round(math.tanh(avg_sc * 1.6) * 100.0, 1), "weight": 0.20, "detail": f"{len(news)} headlines · {bulls} bullish / {bears} bearish"}
    else:
        parts["news"] = {"label": "News / World (20%)", "score": 0.0, "weight": 0.0, "detail": "No headlines fetched"}

    # 3. Macro — S&P/Nasdaq, DXY, VIX, Oil (10%)
    ms = macro.get("macro_score")
    parts["macro"] = {"label": "Macro · DXY · VIX (10%)", "score": ms if ms is not None else 0.0, "weight": 0.10 if ms is not None else 0.0, "detail": macro.get("macro_detail", "Unavailable")}

    # 4. US 10Y Yield (10%)
    ys = macro.get("us10y_score")
    parts["us10y"] = {"label": "US 10Y Yield (10%)", "score": ys if ys is not None else 0.0, "weight": 0.10 if ys is not None else 0.0, "detail": macro.get("us10y_detail", "Unavailable")}

    # 5. Sentiment / Fear & Greed (10%)
    parts["sentiment"] = {"label": "Sentiment / F&G (10%)", "score": fg_sc if fg_sc is not None else 0.0, "weight": 0.10 if fg_sc is not None else 0.0, "detail": fg_txt}

    # 6. Global Crypto Market (10%)
    gs = macro.get("global_score")
    parts["global"] = {"label": "Global Crypto MCap (10%)", "score": gs if gs is not None else 0.0, "weight": 0.10 if gs is not None else 0.0, "detail": macro.get("global_detail", "Unavailable")}

    # 7. Derivatives / Funding (10%)
    parts["derivatives"] = {"label": "Derivatives / Flow (10%)", "score": der_sc if der_sc is not None else 0.0, "weight": 0.10 if der_sc is not None else 0.0, "detail": der_txt}

    tot_w = sum(p["weight"] for p in parts.values())
    score = round(sum(p["score"] * p["weight"] for p in parts.values()) / tot_w, 1) if tot_w > 0 else 0.0
    label = "STRONG BULLISH" if score >= 40 else ("BULLISH" if score >= 15 else ("STRONG BEARISH" if score <= -40 else ("BEARISH" if score <= -15 else "NEUTRAL")))

    return {
        "score": score,
        "label": label,
        "coverage": round(tot_w * 100),
        "session": active_session(),
        "components": parts,
        "macro": macro,
        "etf": etf,
        "news": news,
        "updated_at": datetime.now(timezone.utc).isoformat(),
    }


def scan_watchlist_desk(feed: Feed, symbols: list[str] | None = None) -> dict[str, Any]:
    """Future Admiral 20-Pair Institutional Watchlist Desk (1D / 4H / 1H + ADX + High-Alert Radar)."""
    syms = symbols or WATCHLIST_20

    def _bias(bars: Bars) -> str:
        c = bars.c
        e20, e50 = ix.ema(c, 20)[-1], ix.ema(c, 50)[-1]
        if c[-1] > e20 and e20 > e50:
            return "BULLISH"
        if c[-1] < e20 and e20 < e50:
            return "BEARISH"
        return "MIXED"

    def _eval(sym: str) -> dict[str, Any] | None:
        try:
            b1 = feed.candles(sym, "1h", 120)
            c, h, l, v = b1.c, b1.h, b1.l, b1.v
            px = float(c[-1])
            e20 = float(ix.ema(c, 20)[-1])
            r1 = float(ix.rsi(c, 14)[-1])
            vavg = float(ix.sma(v, 20)[-2]) if len(v) > 21 else float(np.mean(v[-20:]))
            vrat = round(float(v[-1] / vavg), 2) if vavg > 0 else 1.0
            dist_pct = round((px - e20) / e20 * 100, 2) if e20 > 0 else 0.0
            b1_dir = _bias(b1)

            try:
                b4 = feed.candles(sym, "4h", 90)
                b4_dir = _bias(b4)
                adx4 = round(float(ix.adx(b4.h, b4.l, b4.c)[-1]), 1)
            except Exception:
                b4_dir, adx4 = b1_dir, round(float(ix.adx(h, l, c)[-1]), 1)

            try:
                bd = feed.candles(sym, "1d", 70)
                bd_dir = _bias(bd)
            except Exception:
                bd_dir = b4_dir

            # Desk note & High-Alert classification (matching Future Admiral Institutional Desk)
            high_alert = False
            if bd_dir == "BEARISH" and b4_dir == "BEARISH":
                if abs(dist_pct) <= 0.35:
                    note = f"Bearish 1H setup forming at EMA20 ({dist_pct:+.1f}%, RSI {r1:.0f}, vol {vrat}x) — awaiting breakdown/reclaim"
                    high_alert = True
                elif dist_pct > 0.35:
                    note = f"Bearish HTF bias · counter-bounce above 1H EMA20 ({dist_pct:+.1f}%, RSI {r1:.0f}) — watching for rejection"
                else:
                    note = f"Bearish bias (RSI {r1:.0f}, EMA20 {dist_pct:+.1f}%, vol {vrat}x) — trend continuation"
            elif bd_dir == "BULLISH" and b4_dir == "BULLISH":
                if abs(dist_pct) <= 0.35:
                    note = f"Bullish 1H setup forming at EMA20 ({dist_pct:+.1f}%, RSI {r1:.0f}, vol {vrat}x) — awaiting breakout/reclaim"
                    high_alert = True
                elif dist_pct < -0.35:
                    note = f"Bullish HTF bias · pullback below 1H EMA20 ({dist_pct:+.1f}%, RSI {r1:.0f}) — watching for reclaim"
                else:
                    note = f"Bullish bias (RSI {r1:.0f}, EMA20 {dist_pct:+.1f}%, vol {vrat}x) — uptrend active"
            else:
                note = f"Mixed/Range structure (1H RSI {r1:.0f}, EMA20 {dist_pct:+.1f}%, vol {vrat}x) — awaiting HTF alignment"

            return {
                "symbol": sym, "price": px, "d1": bd_dir, "h4": b4_dir, "h1": b1_dir,
                "adx4": adx4, "rsi1": round(r1, 1), "ema20_dist": dist_pct, "vol_ratio": vrat,
                "high_alert": high_alert, "note": note,
            }
        except Exception:
            return None

    rows: list[dict[str, Any]] = []
    with ThreadPoolExecutor(max_workers=6) as pool:
        for r in pool.map(_eval, syms):
            if r is not None:
                rows.append(r)

    rows.sort(key=lambda x: (not x["high_alert"], abs(x["ema20_dist"])))
    bull = sum(1 for r in rows if r["h1"] == "BULLISH")
    bear = sum(1 for r in rows if r["h1"] == "BEARISH")
    mixed = len(rows) - bull - bear
    alerts = [r["symbol"].replace("USDT", "") for r in rows if r["high_alert"]]
    return {
        "rows": rows,
        "breadth": {"total": len(rows), "bullish": bull, "bearish": bear, "mixed": mixed},
        "high_alerts": alerts,
        "updated_at": datetime.now(timezone.utc).isoformat(),
    }


def scan_smart_money(feed: Feed, symbols: list[str], tf: str = "1h", regime_score: float = 0.0) -> list[dict[str, Any]]:
    """DeepPocket Smart Money Quality Screener (0-100 Score + Tier A/B/C)."""
    sess = active_session()
    target_syms = symbols[:12]
    rows: list[dict[str, Any]] = []
    family_map = {
        "ema_cross": "trend", "supertrend_flip": "trend", "admiral_pullback": "trend", "smc_ema20_pullback": "trend",
        "macd_cross": "momentum", "rsi_reversion": "oscillator", "bollinger_reversion": "oscillator",
        "bollinger_breakout": "breakout", "donchian_breakout": "breakout", "admiral_breakout": "breakout",
        "deeppocket_whale": "whale", "smc_liquidity_sweep": "smc", "smc_cvd_breakdown": "smc",
    }

    def _eval_one(sym: str) -> dict[str, Any] | None:
        try:
            bars: Bars = feed.candles(sym, tf, 160)
            c, h, l, o, v = bars.c, bars.h, bars.l, bars.o, bars.v
            i = len(bars) - 1
            e20, e50 = ix.ema(c, 20), ix.ema(c, 50)
            r14 = ix.rsi(c, 14)[i]
            atr_val = ix.atr(h, l, c)[i]
            vavg = ix.sma(v, 20)[i - 1] if i > 20 else float(np.mean(v[-20:]))
            vol_ratio = float(v[i] / vavg) if vavg and vavg > 0 else 1.0

            long_strats, short_strats, long_fams, short_fams = [], [], set(), set()
            for sid, strat in STRATEGIES.items():
                if len(bars) < strat.warmup + 5:
                    continue
                sig = strat.fn(bars)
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
                "vol_ratio": round(vol_ratio, 2), "rsi": round(float(r14), 1) if np.isfinite(r14) else 50.0,
                "families": sorted(fams), "triggers": active_strats[:4],
                "sl": round(px - sgn * risk, 6) if side != "NEUTRAL" else None,
                "tp1": round(px + sgn * risk * 1.2, 6) if side != "NEUTRAL" else None,
                "tp2": round(px + sgn * risk * 2.4, 6) if side != "NEUTRAL" else None,
            }
        except Exception:
            return None

    with ThreadPoolExecutor(max_workers=6) as pool:
        for r in pool.map(_eval_one, target_syms):
            if r is not None:
                rows.append(r)

    rows.sort(key=lambda x: ({"A": 3, "B": 2, "C": 1}[x["tier"]], x["quality"], x["vol_ratio"]), reverse=True)
    return rows
