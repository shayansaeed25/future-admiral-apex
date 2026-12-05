"""Apex Autonomous Quant Paper/Demo Desk (v7.0).

Combines authentic, zero-look-ahead quantitative building blocks on live Binance/Bybit candles:
  1. 6-Seed Strand Ring (Momentum · Order Flow CVD · Funding · Open Interest · Liquidity Magnet · Volatility)
  2. 5-State Markov Band Transition Model (P_ij empirical transitions -> P^n forward probability)
  3. Bayesian Probability Shrinkage: p = (W + k * p0) / (N + k)
  4. Expected Value Gate: E[PnL] = p * TP$ - (1 - p) * SL$ - fee$
  5. Capital Turnover Ranker: Score = E[PnL] / (Margin$ * tau_min)
  6. Dynamic Settlement Floor / Edge-Fade Exit + TP1 (50% scale + Breakeven) + Daily Drawdown Circuit Breaker

100% paper / virtual USDT demo wallet stored atomically in `state/autodesk.json` (isolated under `state/demo/`
in offline preview mode). Live real-money orders are never placed.
"""
from __future__ import annotations

import logging
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from typing import Any

import numpy as np

from . import derivatives as deriv_mod
from . import indicators as ix
from .config import Settings
from .data import Feed
from .models import Bars, TF_SECONDS
from .notify import Discord
from .state import Store

log = logging.getLogger("unified.autodesk")

DESK_UNIVERSE = [
    "BTCUSDT", "ETHUSDT", "SOLUSDT", "BNBUSDT", "XRPUSDT", "DOGEUSDT",
    "LTCUSDT", "NEARUSDT", "UNIUSDT", "AVAXUSDT", "LINKUSDT", "SUIUSDT",
]
VALID_TFS = ("5m", "15m", "30m", "1h")
STATE_FILE = "autodesk.json"
MAX_CLOSED = 400
MAX_LOG = 200


def _clamp(v: float, lo: float = -100.0, hi: float = 100.0) -> float:
    return max(lo, min(hi, float(v)))


def _hhmmss(ms: int) -> str:
    return datetime.fromtimestamp(ms / 1000.0, tz=timezone.utc).strftime("%H:%M:%S")


def _default_cfg(cfg: Settings) -> dict[str, Any]:
    raw = dict(cfg.autodesk or {})
    tf = str(raw.get("timeframe", "15m"))
    if tf not in VALID_TFS:
        tf = "15m"
    return {
        "enabled": bool(raw.get("enabled", True)),
        "timeframe": tf,
        "initial_equity": float(raw.get("initial_equity", 1000.0)),
        "risk_per_trade_pct": float(raw.get("risk_per_trade_pct", 1.5)),
        "max_leverage": int(raw.get("max_leverage", 5)),
        "max_open_positions": int(raw.get("max_open_positions", 5)),
        "max_same_side": int(raw.get("max_same_side", 3)),
        "partial_tp_r": float(raw.get("partial_tp_r", 1.2)),
        "rr": float(raw.get("rr", 2.2)),
        "max_hold_bars": int(raw.get("max_hold_bars", 32)),
        "daily_loss_pct": float(raw.get("daily_loss_pct", 0.06)),
        "min_edge_score": float(raw.get("min_edge_score", 0.015)),
        "notify_discord": bool(raw.get("notify_discord", True)),
    }


def _empty_state(dcfg: dict[str, Any], now_ms: int) -> dict[str, Any]:
    eq = round(float(dcfg["initial_equity"]), 2)
    day = datetime.fromtimestamp(now_ms / 1000.0, tz=timezone.utc).strftime("%Y-%m-%d")
    return {
        "schema": 1,
        "config": dcfg,
        "wallet": {
            "initial_equity": eq,
            "cash_balance": eq,
            "equity": eq,
            "realized_pnl": 0.0,
            "unrealized_pnl": 0.0,
            "margin_used": 0.0,
            "day": day,
            "day_start_equity": eq,
            "today_pnl": 0.0,
            "peak_equity": eq,
            "max_dd_pct": 0.0,
            "halted_today": False,
        },
        "open_positions": [],
        "closed_trades": [],
        "decision_log": [
            {"ts": now_ms, "time": _hhmmss(now_ms), "kind": "INIT", "symbol": "DESK",
             "msg": f"Apex Quant Paper Desk initialized · ${eq:,.2f} USDT · TF {dcfg['timeframe']} · {dcfg['max_leverage']}x max"}
        ],
        "equity_curve": [{"ts": now_ms, "equity": eq, "pnl": 0.0}],
        "cooldowns": {},
        "strand_ring": {
            "symbol": "BTCUSDT", "consensus": 0.0, "verdict": "SCANNING", "side": "NEUTRAL",
            "seeds": {k: 0.0 for k in ("momentum", "order_flow", "funding", "open_interest", "liq_map", "volatility")},
            "seed_details": {},
        },
        "candidates": [],
        "last_tick_ms": None,
        "ticks": 0,
    }


# --------------------------------------------------------------------------- Quantitative Models
def markov_up_probability(c: np.ndarray, steps: int = 4) -> float:
    """5-state Markov Transition Model over rolling EMA20 z-score bands (zero look-ahead)."""
    if len(c) < 60:
        return 0.50
    e20 = ix.ema(c, 20)
    sd = ix.rolling_std(c, 20)
    valid = np.isfinite(e20) & np.isfinite(sd) & (sd > 1e-12)
    if valid.sum() < 40:
        return 0.50
    z = (c[valid] - e20[valid]) / sd[valid]
    z = z[-160:]
    bands = np.digitize(z, [-1.2, -0.35, 0.35, 1.2])
    mat = np.ones((5, 5), dtype=float) * 0.5
    for a, b in zip(bands[:-1], bands[1:]):
        mat[int(a), int(b)] += 1.0
    P = mat / mat.sum(axis=1, keepdims=True)
    Pn = np.linalg.matrix_power(P, max(1, steps))
    cur = int(bands[-1])
    p_up = float(Pn[cur, 3] + Pn[cur, 4] + 0.5 * Pn[cur, 2])
    return max(0.28, min(0.72, p_up))


def shrink_probability(raw_p: float, n_eff: float = 14.0, prior_p: float = 0.50, k: float = 18.0) -> float:
    """Bayesian Probability Shrinkage: p = (W + k * p0) / (N + k)."""
    w = max(0.0, min(n_eff, raw_p * n_eff))
    p = (w + k * prior_p) / (n_eff + k)
    return max(0.35, min(0.75, float(p)))


def compute_six_seeds(bars: Bars, deriv_row: dict[str, Any] | None = None) -> dict[str, Any]:
    """Compute the 6-Seed Strand Ring (-100..+100 each) + Markov probability on closed bars."""
    c, h, l, o, v = bars.c, bars.h, bars.l, bars.o, bars.v
    i = len(bars) - 1
    px = float(c[i])

    # 1. Momentum seed (EMA9/21 cross & slope + VWAP-20 deviation + RSI impulse)
    e9, e21 = ix.ema(c, 9), ix.ema(c, 21)
    r14 = ix.rsi(c, 14)[i]
    vwap_num = np.sum(((h[-20:] + l[-20:] + c[-20:]) / 3.0) * v[-20:])
    vwap_den = float(np.sum(v[-20:]))
    vwap20 = float(vwap_num / vwap_den) if vwap_den > 0 else px
    e9_i = float(e9[i]) if np.isfinite(e9[i]) else px
    e21_i = float(e21[i]) if np.isfinite(e21[i]) else px
    e21_prev = float(e21[max(0, i - 3)]) if np.isfinite(e21[max(0, i - 3)]) else e21_i
    r_val = float(r14) if np.isfinite(r14) else 50.0
    mom = (
        (30.0 if e9_i > e21_i else -30.0)
        + (25.0 if px > vwap20 else -25.0)
        + (15.0 if e21_i >= e21_prev else -15.0)
        + _clamp((r_val - 50.0) * 1.5, -30.0, 30.0)
    )
    mom = round(_clamp(mom), 1)

    # 2. Order Flow seed (Causal 12-bar Candle CVD + Volume Surge direction)
    win = min(12, len(bars))
    rng = np.where((h[-win:] - l[-win:]) > 0, h[-win:] - l[-win:], 1e-12)
    buy_f = np.clip((c[-win:] - l[-win:]) / rng, 0.0, 1.0)
    v_win = v[-win:]
    tot_v = float(np.sum(v_win))
    cvd_imbal = float(np.sum((2.0 * buy_f - 1.0) * v_win) / tot_v) if tot_v > 0 else 0.0
    vavg = float(np.mean(v[-21:-1])) if len(v) > 21 else float(np.mean(v[-win:]))
    vrat = float(v[i] / vavg) if vavg > 0 else 1.0
    bar_dir = 1.0 if c[i] > o[i] else (-1.0 if c[i] < o[i] else 0.0)
    surge = bar_dir * min(35.0, max(0.0, (vrat - 1.0) * 28.0))
    order_flow = round(_clamp(cvd_imbal * 145.0 + surge), 1)

    # 3. Funding seed (Contrarian crowding from live derivatives map)
    fr = deriv_row.get("funding_pct") if deriv_row else None
    if fr is not None:
        bps = float(fr) * 100.0
        if bps >= 2.2:
            funding = round(_clamp(-bps * 22.0, -90.0, -25.0), 1)
        elif bps <= -1.0:
            funding = round(_clamp(-bps * 28.0, 25.0, 90.0), 1)
        else:
            funding = round(_clamp(bps * 18.0, -25.0, 25.0), 1)
        fund_det = f"{float(fr):+.4f}% 8h"
    else:
        funding, fund_det = 0.0, "neutral"

    # 4. Open Interest & Participation seed
    oi_m = deriv_row.get("oi_usd_m") if deriv_row else None
    hi12 = float(np.max(h[-13:-1])) if len(h) > 13 else float(np.max(h))
    lo12 = float(np.min(l[-13:-1])) if len(l) > 13 else float(np.min(l))
    brk = 45.0 if px > hi12 else (-45.0 if px < lo12 else 0.0)
    part = bar_dir * min(40.0, max(0.0, (vrat - 0.9) * 32.0))
    open_interest = round(_clamp(brk + part), 1)
    oi_det = f"OI ${oi_m:,.0f}M · vol {vrat:.2f}x" if oi_m else f"vol {vrat:.2f}x"

    # 5. Liquidity Magnet seed (closer fractal swing stop cluster)
    liq = deriv_mod._liquidity_zones_from_bars(bars)
    up_d, dn_d = float(liq["upper_dist_pct"]), float(liq["lower_dist_pct"])
    if up_d < dn_d * 0.9:
        liq_map = round(_clamp((dn_d - up_d) / max(dn_d, 0.1) * 95.0, 15.0, 95.0), 1)
    elif dn_d < up_d * 0.9:
        liq_map = round(_clamp(-((up_d - dn_d) / max(up_d, 0.1) * 95.0), -95.0, -15.0), 1)
    else:
        liq_map = 0.0

    # 6. Volatility / Squeeze Readiness seed (signed by breakout direction)
    mid, up, lo = ix.bollinger(c, 20, 2.0)
    a14 = ix.atr(h, l, c, 14)[i]
    atr_val = float(a14) if np.isfinite(a14) and a14 > 0 else px * 0.008
    bbw = float((up[i] - lo[i]) / mid[i] * 100.0) if np.isfinite(mid[i]) and mid[i] > 0 else 2.0
    dir_sign = 1.0 if (mom + order_flow) >= 0 else -1.0
    if vrat >= 4.5 and ((dir_sign > 0 and r_val >= 68) or (dir_sign < 0 and r_val <= 32)):
        volatility = round(-dir_sign * 45.0, 1)
    else:
        vol_mag = 55.0 if 0.8 <= bbw <= 5.5 else (35.0 if bbw < 0.8 else 25.0)
        volatility = round(dir_sign * vol_mag, 1)

    seeds = {
        "momentum": mom,
        "order_flow": order_flow,
        "funding": funding,
        "open_interest": open_interest,
        "liq_map": liq_map,
        "volatility": volatility,
    }
    weights = {"momentum": 0.26, "order_flow": 0.24, "funding": 0.14, "open_interest": 0.14, "liq_map": 0.12, "volatility": 0.10}
    consensus = round(sum(seeds[k] * weights[k] for k in seeds), 1)
    p_markov_up = markov_up_probability(c, steps=4)

    return {
        "symbol": bars.symbol,
        "price": px,
        "atr": atr_val,
        "bar_ts": int(bars.ts[i]),
        "rsi": round(r_val, 1),
        "vol_ratio": round(vrat, 2),
        "seeds": seeds,
        "seed_details": {
            "momentum": f"RSI {r_val:.0f} · {'above' if px > vwap20 else 'below'} VWAP",
            "order_flow": f"CVD {cvd_imbal*100:+.1f}% · {vrat:.2f}x vol",
            "funding": fund_det,
            "open_interest": oi_det,
            "liq_map": f"Up +{up_d:.2f}% / Dn -{dn_d:.2f}%",
            "volatility": f"BBW {bbw:.2f}% · ATR {atr_val/px*100:.2f}%",
        },
        "consensus": consensus,
        "p_markov_up": round(p_markov_up, 4),
    }


def evaluate_candidate(seed_info: dict[str, Any], wallet_equity: float, dcfg: dict[str, Any],
                       fee_bps: float = 4.0, slippage_bps: float = 2.0) -> dict[str, Any]:
    """Rank BOTH LONG and SHORT for one symbol via Bayesian Shrinkage + E[PnL] + Capital Turnover."""
    px = seed_info["price"]
    atr = max(seed_info["atr"], px * 0.0035)
    consensus = seed_info["consensus"]
    p_m_up = seed_info["p_markov_up"]
    tf_min = TF_SECONDS.get(dcfg["timeframe"], 900) / 60.0
    risk_usd = max(2.0, wallet_equity * (dcfg["risk_per_trade_pct"] / 100.0))
    lev = max(1, min(15, int(dcfg["max_leverage"])))
    rr = float(dcfg["rr"])
    stop_dist = 1.35 * atr
    qty = risk_usd / stop_dist
    max_notional = wallet_equity * lev * 0.35
    if qty * px > max_notional:
        qty = max_notional / px
    notional = qty * px
    margin = notional / lev
    fee_usd = notional * 2.0 * (fee_bps + slippage_bps) / 10_000.0
    sl_usd = qty * stop_dist
    tp_usd = qty * stop_dist * rr
    tau_min = max(5.0, tf_min * (4.5 if seed_info["vol_ratio"] >= 1.3 else 7.0))

    best: dict[str, Any] | None = None
    for side in ("LONG", "SHORT"):
        sgn = 1 if side == "LONG" else -1
        agree_cnt = sum(1 for v in seed_info["seeds"].values() if v * sgn >= 12.0)
        oppose_cnt = sum(1 for v in seed_info["seeds"].values() if v * sgn <= -15.0)
        p_markov_side = p_m_up if side == "LONG" else (1.0 - p_m_up)
        seed_boost = (consensus * sgn) / 420.0
        raw_p = max(0.20, min(0.84, 0.45 * p_markov_side + 0.55 * (0.50 + seed_boost)))
        n_eff = 10.0 + agree_cnt * 2.5
        p_shrunk = shrink_probability(raw_p, n_eff=n_eff, prior_p=0.50, k=16.0)
        ev_usd = p_shrunk * tp_usd - (1.0 - p_shrunk) * sl_usd - fee_usd
        turnover_score = (ev_usd / max(margin * (tau_min / 60.0), 1e-6)) if margin > 0 else 0.0

        sl = round(px - sgn * stop_dist, 6)
        tp1 = round(px + sgn * stop_dist * float(dcfg["partial_tp_r"]), 6)
        tp2 = round(px + sgn * stop_dist * rr, 6)

        skip_reason = ""
        if agree_cnt < 3:
            skip_reason = f"weak seed consensus ({agree_cnt}/6)"
        elif oppose_cnt >= 3:
            skip_reason = f"conflicting seeds ({oppose_cnt} opposing)"
        elif ev_usd <= 0:
            skip_reason = f"negative E[PnL] (${ev_usd:+.2f})"
        elif turnover_score < float(dcfg["min_edge_score"]):
            skip_reason = f"low turnover ({turnover_score:.3f})"

        cand = {
            "symbol": seed_info["symbol"],
            "side": side,
            "price": px,
            "entry": px,
            "sl": sl,
            "tp1": tp1,
            "tp2": tp2,
            "atr": round(atr, 8),
            "qty": round(qty, 6),
            "notional": round(notional, 2),
            "margin": round(margin, 2),
            "leverage": lev,
            "risk_usd": round(sl_usd, 2),
            "fee_usd": round(fee_usd, 2),
            "tau_min": round(tau_min, 1),
            "p_markov": round(p_markov_side, 3),
            "p_shrunk": round(p_shrunk, 3),
            "ev_usd": round(ev_usd, 2),
            "score": round(turnover_score, 4),
            "agree_seeds": agree_cnt,
            "consensus": consensus,
            "seeds": seed_info["seeds"],
            "seed_details": seed_info["seed_details"],
            "bar_ts": seed_info["bar_ts"],
            "qualified": not skip_reason,
            "skip_reason": skip_reason or "READY",
        }
        if best is None or (cand["qualified"], cand["score"]) > (best["qualified"], best["score"]):
            best = cand
    assert best is not None
    return best


# --------------------------------------------------------------------------- Autonomous Desk State Machine
class AutoDesk:
    """Autonomous Paper/Demo Quant Desk: scans, ranks, opens, monitors, scales, and closes trades."""

    def __init__(self, cfg: Settings, store: Store, feed: Feed, discord: Discord | None = None, demo_data: bool = False):
        self.cfg = cfg
        self.store = store
        self.feed = feed
        self.discord = discord
        self.demo_data = demo_data

    def _load(self, now_ms: int) -> dict[str, Any]:
        dcfg = _default_cfg(self.cfg)
        st = self.store.read(STATE_FILE, None)
        if not isinstance(st, dict) or "wallet" not in st:
            st = _empty_state(dcfg, now_ms)
            self.store.write(STATE_FILE, st)
        else:
            st["config"] = {**dcfg, **(st.get("config") or {})}
        return st

    def _append_log(self, st: dict[str, Any], ts_ms: int, kind: str, symbol: str, msg: str, pnl: float | None = None) -> None:
        entry: dict[str, Any] = {"ts": ts_ms, "time": _hhmmss(ts_ms), "kind": kind, "symbol": symbol, "msg": msg}
        if pnl is not None:
            entry["pnl"] = round(pnl, 2)
        st.setdefault("decision_log", []).append(entry)
        st["decision_log"] = st["decision_log"][-MAX_LOG:]

    def _recompute_summary(self, st: dict[str, Any], now_ms: int) -> dict[str, Any]:
        w = st["wallet"]
        opens = st.get("open_positions", [])
        closed = st.get("closed_trades", [])
        unreal = sum(float(p.get("unrealized_pnl", 0.0)) for p in opens)
        margin = sum(float(p.get("margin", 0.0)) for p in opens)
        realized = sum(float(t.get("pnl_usd", 0.0)) for t in closed)
        eq = round(float(w["cash_balance"]) + margin + unreal, 2)
        day = datetime.fromtimestamp(now_ms / 1000.0, tz=timezone.utc).strftime("%Y-%m-%d")
        if w.get("day") != day:
            w["day"] = day
            w["day_start_equity"] = eq
            w["halted_today"] = False
        peak = max(float(w.get("peak_equity", eq)), eq)
        dd_pct = round((peak - eq) / peak * 100.0, 2) if peak > 0 else 0.0
        w.update({
            "equity": eq,
            "realized_pnl": round(realized, 2),
            "unrealized_pnl": round(unreal, 2),
            "margin_used": round(margin, 2),
            "today_pnl": round(eq - float(w.get("day_start_equity", eq)), 2),
            "peak_equity": round(peak, 2),
            "max_dd_pct": round(max(float(w.get("max_dd_pct", 0.0)), dd_pct), 2),
            "total_return_pct": round((eq - float(w["initial_equity"])) / max(float(w["initial_equity"]), 1.0) * 100.0, 2),
        })
        daily_lim = float(st["config"].get("daily_loss_pct", 0.06))
        if w["day_start_equity"] > 0 and eq <= w["day_start_equity"] * (1.0 - daily_lim):
            w["halted_today"] = True

        n = len(closed)
        wins = [t for t in closed if float(t.get("pnl_usd", 0.0)) > 0]
        losses = [t for t in closed if float(t.get("pnl_usd", 0.0)) < 0]
        gp = sum(float(t["pnl_usd"]) for t in wins)
        gl = abs(sum(float(t["pnl_usd"]) for t in losses))
        longs = [t for t in closed if t.get("side") == "LONG"]
        shorts = [t for t in closed if t.get("side") == "SHORT"]

        by_coin: dict[str, dict[str, Any]] = {}
        for t in closed:
            sym = t["symbol"]
            c = by_coin.setdefault(sym, {"symbol": sym, "trades": 0, "wins": 0, "pnl_usd": 0.0})
            c["trades"] += 1
            c["wins"] += int(float(t["pnl_usd"]) > 0)
            c["pnl_usd"] = round(c["pnl_usd"] + float(t["pnl_usd"]), 2)
        for p in opens:
            sym = p["symbol"]
            c = by_coin.setdefault(sym, {"symbol": sym, "trades": 0, "wins": 0, "pnl_usd": 0.0})
            c["pnl_usd"] = round(c["pnl_usd"] + float(p.get("unrealized_pnl", 0.0)), 2)

        st["stats"] = {
            "total_trades": n,
            "wins": len(wins),
            "losses": len(losses),
            "win_rate": round(len(wins) / n * 100.0, 1) if n else 0.0,
            "profit_factor": round(gp / gl, 2) if gl > 0 else (99.0 if gp > 0 else 0.0),
            "avg_pnl_usd": round(realized / n, 2) if n else 0.0,
            "long_trades": len(longs),
            "long_wins": sum(1 for t in longs if float(t["pnl_usd"]) > 0),
            "long_pnl": round(sum(float(t["pnl_usd"]) for t in longs), 2),
            "short_trades": len(shorts),
            "short_wins": sum(1 for t in shorts if float(t["pnl_usd"]) > 0),
            "short_pnl": round(sum(float(t["pnl_usd"]) for t in shorts), 2),
            "by_coin": sorted(by_coin.values(), key=lambda x: x["pnl_usd"], reverse=True),
        }
        return st

    def _close_position(self, st: dict[str, Any], pos: dict[str, Any], exit_px: float, reason: str, now_ms: int) -> dict[str, Any]:
        sgn = 1 if pos["side"] == "LONG" else -1
        rem_qty = float(pos["remaining_qty"])
        entry = float(pos["entry"])
        fee_bps = float(self.cfg.backtest.fee_bps) + float(self.cfg.backtest.slippage_bps)
        exit_fee = rem_qty * exit_px * (fee_bps / 10_000.0)
        rem_pnl = sgn * (exit_px - entry) * rem_qty - exit_fee
        total_pnl = round(float(pos.get("partial_realized_pnl", 0.0)) + rem_pnl, 2)
        risk_usd = max(float(pos.get("risk_usd", 1.0)), 0.01)
        res_r = round(total_pnl / risk_usd, 2)
        st["wallet"]["cash_balance"] = round(float(st["wallet"]["cash_balance"]) + float(pos["margin"]) + rem_pnl, 2)
        hold_min = round(max(0.0, (now_ms - int(pos["opened_ms"])) / 60_000.0), 1)
        rec = {
            "id": pos["id"], "symbol": pos["symbol"], "side": pos["side"], "tf": pos["tf"],
            "leverage": pos["leverage"], "entry": entry, "exit": round(exit_px, 6),
            "sl": pos["initial_sl"], "tp1": pos["tp1"], "tp2": pos["tp2"],
            "qty": pos["qty"], "margin": pos["initial_margin"],
            "pnl_usd": total_pnl, "pnl_pct": round(total_pnl / max(float(pos["initial_margin"]), 1.0) * 100.0, 2),
            "result_r": res_r, "reason": reason, "opened_ms": pos["opened_ms"],
            "closed_ms": now_ms, "hold_min": hold_min, "score": pos.get("score", 0.0), "p_shrunk": pos.get("p_shrunk", 0.5),
        }
        st.setdefault("closed_trades", []).append(rec)
        st["closed_trades"] = st["closed_trades"][-MAX_CLOSED:]
        st.setdefault("cooldowns", {})[pos["symbol"]] = now_ms
        self._append_log(st, now_ms, "CLOSE", pos["symbol"],
                         f"{pos['side']} closed ({reason}) @ {exit_px:.6g} · {total_pnl:+.2f}$ ({res_r:+.2f}R · {hold_min:.0f}m)", total_pnl)
        if self.discord and self.discord.enabled and st["config"].get("notify_discord") and not self.demo_data:
            col = 0x0ECB81 if total_pnl > 0 else 0xF6465D
            desc = (f"Entry `{entry:.6g}` → Exit `{exit_px:.6g}` · **{total_pnl:+.2f} USDT** (`{res_r:+.2f}R`)\n"
                    f"Hold `{hold_min:.0f}m` · Demo Wallet `${st['wallet']['equity']:,.2f}`")
            self.discord.post({
                "title": f"{'✅' if total_pnl > 0 else '🛑'} Auto-Desk CLOSE: {pos['side']} {pos['symbol']} ({reason})",
                "color": col,
                "description": desc,
            })
        return rec

    def _notify_open(self, st: dict[str, Any], pos: dict[str, Any]) -> None:
        if not (self.discord and self.discord.enabled and st["config"].get("notify_discord") and not self.demo_data):
            return
        col = 0x0ECB81 if pos["side"] == "LONG" else 0xF6465D
        self.discord.post({
            "title": f"⚡ Auto-Desk OPEN: {pos['side']} {pos['symbol']} ({pos['leverage']}x)",
            "color": col,
            "fields": [
                {"name": "Entry", "value": f"`{pos['entry']:.6g}`", "inline": True},
                {"name": "SL / TP1 / TP2", "value": f"`{pos['sl']:.6g}` / `{pos['tp1']:.6g}` / `{pos['tp2']:.6g}`", "inline": True},
                {"name": "Edge & Score", "value": f"p=`{pos['p_shrunk']:.2f}` · E[PnL]=`+${pos['ev_usd']:.2f}` · Score=`{pos['score']:.2f}`", "inline": False},
                {"name": "Margin & Risk", "value": f"Margin `${pos['margin']:,.2f}` · Risk `${pos['risk_usd']:,.2f}`", "inline": False},
            ],
        })

    def get_state(self, live_mtm: bool = True) -> dict[str, Any]:
        now_ms = int(time.time() * 1000)
        st = self._load(now_ms)
        opens = st.get("open_positions", [])
        if live_mtm and opens:
            prices = self.feed.prices([p["symbol"] for p in opens])
            for p in opens:
                px = float(prices.get(p["symbol"], p.get("live_price", p["entry"])))
                sgn = 1 if p["side"] == "LONG" else -1
                unreal = sgn * (px - float(p["entry"])) * float(p["remaining_qty"])
                p["live_price"] = round(px, 6)
                p["unrealized_pnl"] = round(unreal, 2)
                p["unrealized_pct"] = round(unreal / max(float(p["margin"]), 1.0) * 100.0, 2)
        return self._recompute_summary(st, now_ms)

    def update_config(self, updates: dict[str, Any]) -> dict[str, Any]:
        now_ms = int(time.time() * 1000)
        with self.store.lock(timeout=15.0):
            st = self._load(now_ms)
            c = st["config"]
            if "enabled" in updates:
                c["enabled"] = bool(updates["enabled"])
            if "timeframe" in updates and str(updates["timeframe"]) in VALID_TFS:
                c["timeframe"] = str(updates["timeframe"])
            if "max_leverage" in updates:
                c["max_leverage"] = max(1, min(15, int(updates["max_leverage"])))
            if "risk_per_trade_pct" in updates:
                c["risk_per_trade_pct"] = max(0.25, min(5.0, float(updates["risk_per_trade_pct"])))
            if "max_open_positions" in updates:
                c["max_open_positions"] = max(1, min(10, int(updates["max_open_positions"])))
            if "notify_discord" in updates:
                c["notify_discord"] = bool(updates["notify_discord"])
            self._append_log(st, now_ms, "CFG", "DESK",
                             f"Config updated · enabled={c['enabled']} · TF={c['timeframe']} · lev={c['max_leverage']}x · risk={c['risk_per_trade_pct']}%")
            self._recompute_summary(st, now_ms)
            self.store.write(STATE_FILE, st)
            return st

    def reset_wallet(self, initial_equity: float = 1000.0) -> dict[str, Any]:
        now_ms = int(time.time() * 1000)
        eq = max(50.0, min(1_000_000.0, float(initial_equity)))
        with self.store.lock(timeout=15.0):
            old = self._load(now_ms)
            dcfg = dict(old["config"])
            dcfg["initial_equity"] = eq
            st = _empty_state(dcfg, now_ms)
            self._recompute_summary(st, now_ms)
            self.store.write(STATE_FILE, st)
            return st

    def close_manual_position(self, pos_id: str) -> dict[str, Any]:
        now_ms = int(time.time() * 1000)
        with self.store.lock(timeout=15.0):
            st = self._load(now_ms)
            found, remain = None, []
            for p in st.get("open_positions", []):
                if p.get("id") == pos_id and found is None:
                    found = p
                else:
                    remain.append(p)
            if not found:
                raise KeyError("Open position not found.")
            prices = self.feed.prices([found["symbol"]])
            px = float(prices.get(found["symbol"], found.get("live_price", found["entry"])))
            st["open_positions"] = remain
            rec = self._close_position(st, found, px, "MANUAL", now_ms)
            self._recompute_summary(st, now_ms)
            st.setdefault("equity_curve", []).append({"ts": now_ms, "equity": st["wallet"]["equity"], "pnl": st["wallet"]["realized_pnl"]})
            st["equity_curve"] = st["equity_curve"][-300:]
            self.store.write(STATE_FILE, st)
            return {"ok": True, "closed": rec, "state": st}

    def tick(self, force_open: bool = False) -> dict[str, Any]:
        """Run ONE full autonomous desk cycle: scan 12 coins -> manage open trades -> rank & open new trades."""
        now_ms = int(time.time() * 1000)
        with self.store.lock(timeout=15.0):
            st = self._load(now_ms)
            dcfg = st["config"]
            tf = dcfg["timeframe"] if dcfg.get("timeframe") in VALID_TFS else "15m"
            tf_ms = TF_SECONDS[tf] * 1000
            syms = DESK_UNIVERSE[:8] if self.demo_data else DESK_UNIVERSE

            deriv_map = deriv_mod._fetch_funding_oi_map(syms, demo_data=self.demo_data)
            bars_map: dict[str, Bars] = {}

            def _fetch(sym: str) -> tuple[str, Bars | None]:
                try:
                    return sym, self.feed.candles(sym, tf, 180)
                except Exception:  # noqa: BLE001
                    return sym, None

            with ThreadPoolExecutor(max_workers=6) as pool:
                for sym, b in pool.map(_fetch, syms):
                    if b is not None and len(b) >= 60:
                        bars_map[sym] = b

            if not bars_map:
                self._append_log(st, now_ms, "WARN", "DESK", "Market feed unreachable during cycle; retrying next tick.")
                self.store.write(STATE_FILE, st)
                return self._recompute_summary(st, now_ms)

            live_prices = self.feed.prices(list(bars_map.keys()))
            seed_map: dict[str, dict[str, Any]] = {}
            for sym, b in bars_map.items():
                info = compute_six_seeds(b, deriv_map.get(sym))
                if sym in live_prices and live_prices[sym] > 0:
                    info["price"] = float(live_prices[sym])
                seed_map[sym] = info

            remain_open: list[dict[str, Any]] = []
            closed_this_tick = 0
            for pos in st.get("open_positions", []):
                sym = pos["symbol"]
                b = bars_map.get(sym)
                si = seed_map.get(sym)
                px = float(live_prices.get(sym, si["price"] if si else pos["entry"]))
                sgn = 1 if pos["side"] == "LONG" else -1
                sl = float(pos["sl"])
                tp1 = float(pos["tp1"])
                tp2 = float(pos["tp2"])

                closed_reason = None
                exit_px = px
                if b is not None:
                    post_idx = np.nonzero((b.ts + b.tf_ms) > int(pos["opened_ms"]))[0]
                    for j in post_idx:
                        lo, hi, op = float(b.l[j]), float(b.h[j]), float(b.o[j])
                        if sgn == 1:
                            if lo <= sl:
                                exit_px, closed_reason = (op if op < sl else sl), ("BE" if pos.get("tp1_hit") else "SL")
                                break
                            if not pos.get("tp1_hit") and hi >= tp1:
                                self._scale_tp1(st, pos, tp1, now_ms)
                                sl = float(pos["sl"])
                            if hi >= tp2:
                                exit_px, closed_reason = tp2, "TP"
                                break
                        else:
                            if hi >= sl:
                                exit_px, closed_reason = (op if op > sl else sl), ("BE" if pos.get("tp1_hit") else "SL")
                                break
                            if not pos.get("tp1_hit") and lo <= tp1:
                                self._scale_tp1(st, pos, tp1, now_ms)
                                sl = float(pos["sl"])
                            if lo <= tp2:
                                exit_px, closed_reason = tp2, "TP"
                                break

                if closed_reason is None:
                    if (sgn == 1 and px <= sl) or (sgn == -1 and px >= sl):
                        exit_px, closed_reason = sl, ("BE" if pos.get("tp1_hit") else "SL")
                    elif not pos.get("tp1_hit") and ((sgn == 1 and px >= tp1) or (sgn == -1 and px <= tp1)):
                        self._scale_tp1(st, pos, tp1, now_ms)
                    elif (sgn == 1 and px >= tp2) or (sgn == -1 and px <= tp2):
                        exit_px, closed_reason = tp2, "TP"

                if closed_reason is None and si is not None:
                    bars_held = (now_ms - int(pos["opened_ms"])) / max(tf_ms, 60_000)
                    if bars_held >= 1.5 and (si["consensus"] * sgn) <= -38.0:
                        exit_px, closed_reason = px, "EDGE-FLIP"
                    elif bars_held >= float(dcfg.get("max_hold_bars", 32)):
                        exit_px, closed_reason = px, "TIME"

                if closed_reason is not None:
                    self._close_position(st, pos, exit_px, closed_reason, now_ms)
                    closed_this_tick += 1
                else:
                    unreal = sgn * (px - float(pos["entry"])) * float(pos["remaining_qty"])
                    pos["live_price"] = round(px, 6)
                    pos["unrealized_pnl"] = round(unreal, 2)
                    pos["unrealized_pct"] = round(unreal / max(float(pos["margin"]), 1.0) * 100.0, 2)
                    remain_open.append(pos)

            st["open_positions"] = remain_open
            self._recompute_summary(st, now_ms)

            eq = float(st["wallet"]["equity"])
            candidates = [
                evaluate_candidate(si, eq, dcfg, self.cfg.backtest.fee_bps, self.cfg.backtest.slippage_bps)
                for si in seed_map.values()
            ]
            candidates.sort(key=lambda x: (x["qualified"], x["score"]), reverse=True)
            st["candidates"] = candidates

            top = candidates[0] if candidates else None
            if top:
                st["strand_ring"] = {
                    "symbol": top["symbol"],
                    "side": top["side"] if top["qualified"] else "NEUTRAL",
                    "consensus": top["consensus"],
                    "score": top["score"],
                    "ev_usd": top["ev_usd"],
                    "p_shrunk": top["p_shrunk"],
                    "verdict": f"{top['side']} {top['symbol'].replace('USDT','')} · {top['score']:.2f}" if top["qualified"] else f"WATCH {top['symbol'].replace('USDT','')}",
                    "seeds": top["seeds"],
                    "seed_details": top["seed_details"],
                }

            opened_this_tick = 0
            if (dcfg.get("enabled") or force_open) and not st["wallet"].get("halted_today"):
                open_syms = {p["symbol"] for p in st["open_positions"]}
                long_cnt = sum(1 for p in st["open_positions"] if p["side"] == "LONG")
                short_cnt = sum(1 for p in st["open_positions"] if p["side"] == "SHORT")
                cool_ms = max(tf_ms * 2, 10 * 60_000)

                for cand in candidates:
                    if len(st["open_positions"]) >= int(dcfg["max_open_positions"]):
                        break
                    if not cand["qualified"]:
                        if opened_this_tick == 0 and cand is candidates[0]:
                            self._append_log(st, now_ms, "SKIP", cand["symbol"],
                                             f"{cand['side']} skipped — {cand['skip_reason']} (p={cand['p_shrunk']:.2f})")
                        continue
                    sym = cand["symbol"]
                    if sym in open_syms:
                        continue
                    if now_ms - int(st.get("cooldowns", {}).get(sym, 0)) < cool_ms:
                        continue
                    if cand["side"] == "LONG" and long_cnt >= int(dcfg["max_same_side"]):
                        continue
                    if cand["side"] == "SHORT" and short_cnt >= int(dcfg["max_same_side"]):
                        continue
                    entry_fee = cand["notional"] * (float(self.cfg.backtest.fee_bps) + float(self.cfg.backtest.slippage_bps)) / 10_000.0
                    needed = cand["margin"] + entry_fee
                    if float(st["wallet"]["cash_balance"]) < needed:
                        self._append_log(st, now_ms, "SKIP", sym, f"insufficient free cash (${st['wallet']['cash_balance']:.2f} < ${needed:.2f})")
                        continue

                    st["wallet"]["cash_balance"] = round(float(st["wallet"]["cash_balance"]) - needed, 2)
                    pos = {
                        "id": f"AD-{sym}-{now_ms}",
                        "symbol": sym,
                        "side": cand["side"],
                        "tf": tf,
                        "leverage": cand["leverage"],
                        "entry": cand["entry"],
                        "live_price": cand["entry"],
                        "sl": cand["sl"],
                        "initial_sl": cand["sl"],
                        "tp1": cand["tp1"],
                        "tp2": cand["tp2"],
                        "qty": cand["qty"],
                        "remaining_qty": cand["qty"],
                        "margin": cand["margin"],
                        "initial_margin": cand["margin"],
                        "notional": cand["notional"],
                        "risk_usd": cand["risk_usd"],
                        "ev_usd": cand["ev_usd"],
                        "score": cand["score"],
                        "p_shrunk": cand["p_shrunk"],
                        "tp1_hit": False,
                        "partial_realized_pnl": round(-entry_fee, 4),
                        "unrealized_pnl": 0.0,
                        "unrealized_pct": 0.0,
                        "opened_ms": now_ms,
                    }
                    st["open_positions"].append(pos)
                    open_syms.add(sym)
                    if cand["side"] == "LONG":
                        long_cnt += 1
                    else:
                        short_cnt += 1
                    opened_this_tick += 1
                    self._append_log(
                        st, now_ms, "OPEN", sym,
                        f"{cand['side']} {cand['leverage']}x @ {cand['entry']:.6g} · p={cand['p_shrunk']:.2f} · E[PnL]=+${cand['ev_usd']:.2f} · score={cand['score']:.2f}"
                    )
                    self._notify_open(st, pos)
            elif st["wallet"].get("halted_today"):
                self._append_log(st, now_ms, "HALT", "DESK", "Daily drawdown circuit breaker active — no new positions today.")

            st["ticks"] = int(st.get("ticks", 0)) + 1
            st["last_tick_ms"] = now_ms
            self._recompute_summary(st, now_ms)
            if opened_this_tick or closed_this_tick or len(st.get("equity_curve", [])) < 2:
                st.setdefault("equity_curve", []).append({
                    "ts": now_ms, "equity": st["wallet"]["equity"], "pnl": st["wallet"]["realized_pnl"]
                })
                st["equity_curve"] = st["equity_curve"][-300:]
            self.store.write(STATE_FILE, st)
            return st

    def _scale_tp1(self, st: dict[str, Any], pos: dict[str, Any], tp1_px: float, now_ms: int) -> None:
        sgn = 1 if pos["side"] == "LONG" else -1
        half_qty = float(pos["remaining_qty"]) * 0.5
        half_margin = float(pos["margin"]) * 0.5
        fee_bps = float(self.cfg.backtest.fee_bps) + float(self.cfg.backtest.slippage_bps)
        fee = half_qty * tp1_px * (fee_bps / 10_000.0)
        pnl_half = sgn * (tp1_px - float(pos["entry"])) * half_qty - fee
        pos["remaining_qty"] = round(float(pos["remaining_qty"]) - half_qty, 6)
        pos["margin"] = round(float(pos["margin"]) - half_margin, 2)
        pos["partial_realized_pnl"] = round(float(pos.get("partial_realized_pnl", 0.0)) + pnl_half, 4)
        pos["tp1_hit"] = True
        pos["sl"] = float(pos["entry"])
        st["wallet"]["cash_balance"] = round(float(st["wallet"]["cash_balance"]) + half_margin + pnl_half, 2)
        self._append_log(st, now_ms, "TP1", pos["symbol"],
                         f"50% scaled @ {tp1_px:.6g} ({pnl_half:+.2f}$) · SL moved to Breakeven", pnl_half)
