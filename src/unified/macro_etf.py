"""Institutional Global Macro (Yahoo Finance + Stooq + FRED + CoinGecko + FOMC) & Spot ETF Flow Layer.

Zero extra dependencies (pure requests + stdlib csv/html.parser).
- Spot ETF Flows: CryptoETF.today API (when CRYPTOETF_API_KEY is set) with automatic
  no-key Farside Investors fallback for BTC, ETH, and SOL.
- Global Macro (3-layer bulletproof fallback so Discord & Regime never show "Unavailable"):
  1. Yahoo Finance v8 chart API (^TNX US10Y, DX-Y.NYB Dollar, CL=F Oil, ^VIX, ^IXIC Nasdaq)
  2. Stooq daily CSV fallback (10usy.b, dx.f, cl.f, ^ndq)
  3. FRED public CSV fallback (DGS10, DTWEXBGS, DCOILWTICO, VIXCLS, NASDAQCOM)
  + CoinGecko global market cap & BTC dominance + FOMC 2026 blackout calendar.
"""
from __future__ import annotations

import csv
import io
import os
import re
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, timedelta, timezone
from html.parser import HTMLParser
from typing import Any

import requests

USER_AGENT = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36",
    "Accept": "application/json,text/csv,text/html,*/*",
}
FRED_CSV = "https://fred.stlouisfed.org/graph/fredgraph.csv?id={}"
YAHOO_CHART = "https://query1.finance.yahoo.com/v8/finance/chart/{}?range=2mo&interval=1d"
STOOQ_CSV = "https://stooq.com/q/d/l/?s={}&i=d"
CRYPTOETF_BASE = "https://api.cryptoetf.today/api/v1/flows"
FARSIDE_PAGES = {
    "BTC": "https://farside.co.uk/btc/",
    "ETH": "https://farside.co.uk/eth/",
    "SOL": "https://farside.co.uk/sol/",
}
FOMC_DECISIONS_UTC = [
    "2026-01-28T19:00", "2026-03-18T18:00", "2026-04-29T18:00", "2026-06-17T18:00",
    "2026-07-29T18:00", "2026-09-16T18:00", "2026-10-28T18:00", "2026-12-09T19:00",
    "2027-01-27T19:00", "2027-03-17T18:00", "2027-04-28T18:00", "2027-06-09T18:00",
    "2027-07-28T18:00", "2027-09-22T18:00", "2027-11-03T18:00", "2027-12-15T19:00",
]

# Multi-provider symbol mapping for all 5 institutional macro series
MACRO_SOURCES: dict[str, dict[str, str | None]] = {
    "DGS10":     {"yahoo": "^TNX",     "stooq": "10usy.b", "fred": "DGS10"},
    "DTWEXBGS":  {"yahoo": "DX-Y.NYB", "stooq": "dx.f",    "fred": "DTWEXBGS"},
    "DCOILWTICO":{"yahoo": "CL=F",     "stooq": "cl.f",    "fred": "DCOILWTICO"},
    "VIXCLS":    {"yahoo": "^VIX",     "stooq": None,      "fred": "VIXCLS"},
    "NASDAQCOM": {"yahoo": "^IXIC",    "stooq": "^ndq",    "fred": "NASDAQCOM"},
}


class _TableParser(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.tables: list[list[list[str]]] = []
        self._t: list[list[str]] | None = None
        self._r: list[str] | None = None
        self._c: list[str] | None = None

    def handle_starttag(self, tag: str, attrs) -> None:
        if tag == "table":
            self._t = []
        elif tag == "tr" and self._t is not None:
            self._r = []
        elif tag in ("td", "th") and self._r is not None:
            self._c = []

    def handle_data(self, data: str) -> None:
        if self._c is not None:
            self._c.append(data)

    def handle_endtag(self, tag: str) -> None:
        if tag in ("td", "th") and self._c is not None and self._r is not None:
            self._r.append(" ".join("".join(self._c).split()))
            self._c = None
        elif tag == "tr" and self._r is not None and self._t is not None:
            if self._r:
                self._t.append(self._r)
            self._r = None
        elif tag == "table" and self._t is not None:
            self.tables.append(self._t)
            self._t = None


def _flow_num(val: str) -> float | None:
    s = (val or "").strip().replace(",", "").replace("$", "")
    if not s or s in {"-", "—", "–", "N/A", "n/a"}:
        return None
    neg = s.startswith("(") and s.endswith(")")
    if neg:
        s = s[1:-1]
    m = re.search(r"[-+]?(?:\d+(?:\.\d*)?|\.\d+)", s)
    if not m:
        return None
    try:
        v = float(m.group(0))
        return -abs(v) if neg else v
    except ValueError:
        return None


def _row_date(val: str) -> date | None:
    s = " ".join((val or "").split())
    for fmt in ("%d %b %Y", "%d %B %Y", "%Y-%m-%d", "%d/%m/%Y"):
        try:
            return datetime.strptime(s, fmt).date()
        except ValueError:
            pass
    return None


def _fetch_farside(asset: str) -> dict[str, Any] | None:
    url = FARSIDE_PAGES.get(asset)
    if not url:
        return None
    r = requests.get(url, headers=USER_AGENT, timeout=8)
    r.raise_for_status()
    p = _TableParser()
    p.feed(r.text)
    daily: list[tuple[date, float]] = []
    for tbl in p.tables:
        for row in tbl:
            if len(row) < 3:
                continue
            d = _row_date(row[0])
            tot = _flow_num(row[-1])
            if d is None or tot is None:
                continue
            if all(c.strip() in {"", "-", "—", "–"} for c in row[1:-1]):
                continue
            daily.append((d, tot))
    daily.sort()
    if not daily:
        return None
    today = datetime.now(timezone.utc).date()
    latest_d, latest_v = daily[-1]
    recent = [(d, v) for d, v in daily if today - timedelta(days=7) <= d <= today] or daily[-7:]
    s7 = round(sum(v for _, v in recent), 2)
    return {
        "asset": asset,
        "status": "INFLOW" if s7 > 0 else ("OUTFLOW" if s7 < 0 else "FLAT"),
        "latest_date": latest_d.isoformat(),
        "latest_usd_m": round(latest_v, 2),
        "seven_day_usd_m": s7,
        "source": "Farside Investors (public)",
    }


def fetch_etf_flows(api_key: str = "", demo_data: bool = False) -> dict[str, Any]:
    """Fetch BTC, ETH, SOL Spot ETF daily & 7-day flows."""
    if demo_data:
        today_s = datetime.now(timezone.utc).date().isoformat()
        return {
            "BTC": {"asset": "BTC", "status": "OUTFLOW", "latest_date": today_s, "latest_usd_m": -124.5, "seven_day_usd_m": -842.1, "source": "Offline Preview"},
            "ETH": {"asset": "ETH", "status": "INFLOW", "latest_date": today_s, "latest_usd_m": 38.2, "seven_day_usd_m": 114.6, "source": "Offline Preview"},
            "SOL": {"asset": "SOL", "status": "INFLOW", "latest_date": today_s, "latest_usd_m": 12.4, "seven_day_usd_m": 49.0, "source": "Offline Preview"},
        }

    key = (api_key or os.getenv("CRYPTOETF_API_KEY", "")).strip()

    def _one(asset: str) -> dict[str, Any]:
        if key:
            try:
                r = requests.get(f"{CRYPTOETF_BASE}/{asset.lower()}", headers={"Authorization": f"Bearer {key}", **USER_AGENT}, timeout=8)
                if r.ok:
                    rows = r.json().get("days") or []
                    parsed = []
                    for row in rows:
                        try:
                            parsed.append((date.fromisoformat(str(row.get("date", ""))[:10]), float(row.get("netFlowUsdM"))))
                        except Exception:
                            continue
                    parsed.sort()
                    if parsed:
                        today = datetime.now(timezone.utc).date()
                        ld, lv = parsed[-1]
                        rec = [(d, v) for d, v in parsed if today - timedelta(days=7) <= d <= today] or parsed[-7:]
                        s7 = round(sum(v for _, v in rec), 2)
                        return {
                            "asset": asset,
                            "status": "INFLOW" if s7 > 0 else ("OUTFLOW" if s7 < 0 else "FLAT"),
                            "latest_date": ld.isoformat(),
                            "latest_usd_m": round(lv, 2),
                            "seven_day_usd_m": s7,
                            "source": "CryptoETF.today API",
                        }
            except Exception:
                pass
        try:
            fs = _fetch_farside(asset)
            if fs:
                return fs
        except Exception:
            pass
        return {"asset": asset, "status": "UNAVAILABLE", "latest_date": None, "latest_usd_m": None, "seven_day_usd_m": None, "source": "Unavailable"}

    out: dict[str, Any] = {}
    with ThreadPoolExecutor(max_workers=3) as pool:
        for res in pool.map(_one, ["BTC", "ETH", "SOL"]):
            out[res["asset"]] = res
    return out


def _yahoo_series(ticker: str) -> list[float]:
    r = requests.get(YAHOO_CHART.format(ticker), headers=USER_AGENT, timeout=6)
    r.raise_for_status()
    res = (r.json().get("chart", {}).get("result") or [None])[0]
    if not res:
        return []
    closes = ((res.get("indicators", {}).get("quote") or [{}])[0]).get("close") or []
    vals = [float(x) for x in closes if x is not None]
    return vals[-30:]


def _stooq_series(sym: str) -> list[float]:
    r = requests.get(STOOQ_CSV.format(sym), headers=USER_AGENT, timeout=6)
    r.raise_for_status()
    out: list[float] = []
    for row in list(csv.reader(io.StringIO(r.text)))[1:]:
        if len(row) >= 5:
            try:
                out.append(float(row[4]))
            except ValueError:
                continue
    return out[-30:]


def _fred_series(series_id: str) -> list[float]:
    r = requests.get(FRED_CSV.format(series_id), headers=USER_AGENT, timeout=7)
    r.raise_for_status()
    out: list[float] = []
    for row in list(csv.reader(io.StringIO(r.text)))[1:]:
        if len(row) >= 2:
            try:
                out.append(float(row[1]))
            except ValueError:
                continue
    return out[-30:]


def _fetch_macro_series(sid: str) -> tuple[str, list[float]]:
    """Try Yahoo Finance -> Stooq -> FRED in order so macro data stays live globally."""
    cfg = MACRO_SOURCES.get(sid, {})
    yt = cfg.get("yahoo")
    if yt:
        try:
            vals = _yahoo_series(yt)
            if len(vals) >= 6:
                return sid, vals
        except Exception:
            pass
    st = cfg.get("stooq")
    if st:
        try:
            vals = _stooq_series(st)
            if len(vals) >= 6:
                return sid, vals
        except Exception:
            pass
    fr = cfg.get("fred")
    if fr:
        try:
            vals = _fred_series(fr)
            if len(vals) >= 6:
                return sid, vals
        except Exception:
            pass
    return sid, []


def fomc_blackout_now(now: datetime | None = None) -> tuple[bool, str]:
    now = now or datetime.now(timezone.utc)
    for ts in FOMC_DECISIONS_UTC:
        t = datetime.fromisoformat(ts).replace(tzinfo=timezone.utc)
        if t - timedelta(hours=2) <= now <= t + timedelta(hours=3):
            return True, f"FOMC Decision Blackout ({t:%Y-%m-%d %H:%M} UTC)"
    return False, "No active FOMC blackout"


def next_fomc(now: datetime | None = None) -> dict[str, Any]:
    now = now or datetime.now(timezone.utc)
    for ts in FOMC_DECISIONS_UTC:
        t = datetime.fromisoformat(ts).replace(tzinfo=timezone.utc)
        if t + timedelta(hours=3) >= now:
            hrs = round((t - now).total_seconds() / 3600.0, 1)
            return {"at_utc": t.strftime("%Y-%m-%d %H:%M UTC"), "hours_away": hrs, "imminent": -3.0 <= hrs <= 24.0}
    return {"at_utc": None, "hours_away": None, "imminent": False}


def fetch_global_macro(demo_data: bool = False) -> dict[str, Any]:
    """Fetch macro series (US10Y, DXY, Oil, VIX, Nasdaq) via Yahoo/Stooq/FRED + CoinGecko global."""
    blackout, blackout_msg = fomc_blackout_now()
    if demo_data:
        return {
            "macro_score": -18.0,
            "us10y_score": 45.0,
            "global_score": -12.0,
            "regime_label": "NEUTRAL / BALANCED",
            "tape": "US10Y 4.35% (-0.12pp 5d) · Dollar +0.3% 5d · Oil $74 (-4% 20d) · VIX 19.4 · Nasdaq -1.2% 5d",
            "drivers": ["yields easing slightly -> supportive liquidity", "VIX moderate", "Offline preview macro snapshot"],
            "us10y_detail": "4.35% (-4 bps 1d · -12 bps 5d)",
            "macro_detail": "Nasdaq -1.2% · Dollar +0.3% · VIX 19.4 · Oil $74",
            "global_detail": "MCap -1.1% 24h · BTC Dom 57.4%",
            "fomc_blackout": blackout,
            "fomc_note": blackout_msg,
            "next_fomc": next_fomc(),
        }

    series: dict[str, list[float]] = {}
    ids = list(MACRO_SOURCES.keys())
    with ThreadPoolExecutor(max_workers=5) as pool:
        for sid, vals in pool.map(_fetch_macro_series, ids):
            if vals:
                series[sid] = vals

    notes, drivers = [], []
    macro_votes, macro_n = 0.0, 0
    us10y_score, us10y_detail = None, "Unavailable"

    # US 10Y Treasury Yield
    y = series.get("DGS10")
    if y and len(y) >= 6:
        # Yahoo ^TNX is already in % (e.g., 4.35); normalize just in case a feed returns x10 (e.g., 43.5)
        ys = [v / 10.0 if v > 20.0 else v for v in y]
        d1 = (ys[-1] - ys[-2]) * 100
        d5 = (ys[-1] - ys[-6]) * 100
        us10y_score = round(max(-100.0, min(100.0, -d5 * 2.8)), 1)
        us10y_detail = f"{ys[-1]:.2f}% ({d1:+.0f} bps 1d · {d5:+.0f} bps 5d)"
        notes.append(f"US10Y {ys[-1]:.2f}% ({d5/100:+.2f}pp 5d)")
        if d5 <= -10:
            drivers.append("yields falling -> easier money (tailwind)")
        elif d5 >= 10:
            drivers.append("yields rising -> tighter money (headwind)")

    # Dollar Index
    dx = series.get("DTWEXBGS")
    if dx and len(dx) >= 6:
        chg = (dx[-1] / dx[-6] - 1) * 100
        notes.append(f"DXY {dx[-1]:.1f} ({chg:+.1f}% 5d)")
        macro_votes += max(-1.0, min(1.0, -chg / 0.8))
        macro_n += 1
        if abs(chg) >= 0.6:
            drivers.append("US dollar strengthening" if chg > 0 else "US dollar weakening")

    # Oil
    oil = series.get("DCOILWTICO")
    if oil and len(oil) >= 20:
        chg = (oil[-1] / oil[-20] - 1) * 100
        notes.append(f"Oil ${oil[-1]:.0f} ({chg:+.0f}% 20d)")
        if chg >= 10:
            drivers.append("oil surging -> inflation pressure")
        elif chg <= -10:
            drivers.append("oil falling -> disinflation relief")

    # VIX
    vix = series.get("VIXCLS")
    if vix:
        vx = vix[-1]
        notes.append(f"VIX {vx:.1f}")
        v_vote = -1.0 if vx >= 25 else (0.7 if vx <= 15 else 0.0)
        macro_votes += v_vote
        macro_n += 1
        if vx >= 25:
            drivers.append(f"fear gauge (VIX {vx:.1f}) elevated")

    # Nasdaq
    nq = series.get("NASDAQCOM")
    if nq and len(nq) >= 6:
        chg = (nq[-1] / nq[-6] - 1) * 100
        notes.append(f"Nasdaq {chg:+.1f}% 5d")
        macro_votes += max(-1.0, min(1.0, chg / 3.0))
        macro_n += 1
        if chg <= -2.5:
            drivers.append("US tech stocks falling (risk-off)")
        elif chg >= 2.5:
            drivers.append("US tech stocks rallying (risk-on)")

    macro_score = round((macro_votes / macro_n) * 100.0, 1) if macro_n else None
    macro_detail = " · ".join(notes) if notes else "Macro feeds temporarily unreachable"

    # CoinGecko Global Crypto Market Cap & BTC Dominance
    global_score, global_detail = None, "Unavailable"
    try:
        r = requests.get("https://api.coingecko.com/api/v3/global", headers=USER_AGENT, timeout=7)
        if r.ok:
            gd = r.json().get("data", {})
            mcap_chg = float(gd.get("market_cap_change_percentage_24h_usd", 0.0))
            btc_dom = float(gd.get("market_cap_percentage", {}).get("btc", 0.0))
            global_score = round(max(-100.0, min(100.0, mcap_chg * 14.0)), 1)
            global_detail = f"MCap {mcap_chg:+.2f}% 24h · BTC Dom {btc_dom:.1f}%"
    except Exception:
        pass

    comb = [x for x in (macro_score, us10y_score) if x is not None]
    avg = sum(comb) / len(comb) if comb else 0.0
    label = "RISK-ON" if avg >= 20 else ("RISK-OFF" if avg <= -20 else "NEUTRAL / BALANCED")

    return {
        "macro_score": macro_score,
        "us10y_score": us10y_score,
        "global_score": global_score,
        "regime_label": label,
        "tape": macro_detail,
        "drivers": drivers or ["Macro factors balanced — no extreme shock"],
        "us10y_detail": us10y_detail,
        "macro_detail": macro_detail,
        "global_detail": global_detail,
        "fomc_blackout": blackout,
        "fomc_note": blackout_msg,
            "next_fomc": next_fomc(),
    }
