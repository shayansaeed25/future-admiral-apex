"""Shadow tracking of screener ideas ("Idea Lab").

The DeepPocket screener gives every pair a 0-100 quality score and a Tier A/B/C. Nothing ever tested whether Tier A
is actually better than Tier B or than a coin flip. This module records every Tier A/B idea as a *paper* signal
(same stop/target/cost rules as engine signals), resolves them with tracking.py, and analytics.accuracy_report()
reports the realised hit rate with confidence intervals. Nothing here places orders or sends alerts.
"""
from __future__ import annotations

import logging
import time
from typing import Any

from . import deeppocket as dp
from . import tracking
from .config import Settings
from .models import Signal, TF_SECONDS
from .state import Store

log = logging.getLogger("unified.shadow")
MAX_OPEN, MAX_HISTORY, TIERS = 40, 600, ("A", "B")


def idea_signal(row: dict[str, Any], cfg: Settings, now_ms: int, regime: float, regime_known: bool) -> Signal | None:
    side = row.get("side")
    if side not in ("LONG", "SHORT") or row.get("tier") not in TIERS or not row.get("price") or not row.get("atr"):
        return None
    side_n = 1 if side == "LONG" else -1
    px, atr = float(row["price"]), float(row["atr"])
    risk = cfg.backtest.atr_mult * atr
    if risk <= 0 or px <= 0:
        return None
    tier, tf = row["tier"], row.get("tf", "1h")
    bar_ts = int(row.get("bar_ts") or now_ms)
    return Signal(key=f"IDEA|{row['symbol']}|{tf}|{side}|{bar_ts}|{tier}", symbol=row["symbol"], tf=tf, strategy=f"idea_tier_{tier}",
                  origin="Screener", side=side, entry=px, stop=px - side_n * risk, tp=px + side_n * cfg.backtest.rr * risk, atr=atr,
                  bar_ts=bar_ts, grade=tier, win_rate=0.0, wilson=0.0, profit_factor=0.0, trades=0, created_ms=now_ms,
                  meta={"idea": True, "tier": tier, "quality": row.get("quality"), "families": row.get("families", []),
                        "triggers": row.get("triggers", []), "regime": round(regime, 1), "regime_known": regime_known})


def run(cfg: Settings, store: Store, feed: Any, regime_score: float | None = None, now_ms: int | None = None,
        symbols: list[str] | None = None, tf: str = "1h") -> dict[str, Any]:
    """One shadow cycle: resolve open ideas, then record new Tier A/B ideas. Safe to call after every scan."""
    now_ms = now_ms or int(time.time() * 1000)
    known = regime_score is not None
    if regime_score is None:
        try:
            regime_score = float(dp.compute_market_regime(feed, etf_api_key=cfg.cryptoetf_api_key)["score"])
            known = True
        except Exception as exc:  # noqa: BLE001
            log.warning("shadow: regime unavailable (%s); ideas recorded with neutral regime", exc)
            regime_score = 0.0
    rows = dp.scan_smart_money(feed, symbols or dp.WATCHLIST_20[:12], tf=tf, regime_score=regime_score)

    with store.lock(timeout=20):
        book = store.read("shadow.json", {"open": [], "history": [], "seen": {}})
        book["seen"] = {k: v for k, v in book.get("seen", {}).items() if now_ms - v < 3 * 86_400_000}
        resolved = 0
        still = []
        for raw in book["open"]:
            s = Signal(**raw)
            bars = tracking.tracking_bars(feed, s, now_ms)
            if bars is not None and tracking.resolve(s, bars, cfg.backtest, int(cfg.live.get("signal_expiry_bars", 48))):
                book["history"].append(s.to_dict())
                resolved += 1
            else:
                still.append(raw)
        book["open"] = still
        book["history"] = book["history"][-MAX_HISTORY:]
        open_pairs = {(r["symbol"], r["side"]) for r in book["open"]}
        recorded = 0
        for row in rows:
            s = idea_signal(row, cfg, now_ms, regime_score, known)
            if s is None or s.key in book["seen"] or (s.symbol, s.side) in open_pairs or len(book["open"]) >= MAX_OPEN:
                continue
            book["open"].append(s.to_dict())
            book["seen"][s.key] = now_ms
            open_pairs.add((s.symbol, s.side))
            recorded += 1
        store.write("shadow.json", book)
    return {"recorded": recorded, "resolved": resolved, "open": len(book["open"]), "closed_total": len(book["history"]), "regime_known": known}
