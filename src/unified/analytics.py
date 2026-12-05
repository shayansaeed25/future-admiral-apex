"""Pure analytics used by the terminal: forward-test performance, correlation risk and position sizing.

No network, no global state - everything here is deterministic and unit-tested.
Signal records follow models.Signal: status in {open, tp, sl, expired}, created_ms / closed_ms, result_r.
"""
from __future__ import annotations

import csv
import io
import math
from typing import Any, Iterable

import numpy as np

from .backtest import wilson_lower
from .models import Bars, is_manual

OUTCOME_LABEL = {"tp": "TP", "sl": "SL", "expired": "EXPIRED", "expiry": "EXPIRED"}


def outcome_of(rec: dict[str, Any]) -> str:
    """TP / SL / EXPIRED / OTHER for a closed signal (falls back to the sign of R when status is missing)."""
    st = str(rec.get("status") or rec.get("outcome") or "").lower()
    if st in OUTCOME_LABEL:
        return OUTCOME_LABEL[st]
    r = rec.get("result_r")
    if r is None:
        return "OTHER"
    return "TP" if float(r) > 0 else ("SL" if float(r) < 0 else "OTHER")


def _num(v: Any) -> float | None:
    try:
        f = float(v)
    except (TypeError, ValueError):
        return None
    return f if math.isfinite(f) else None


def _group(rows: list[dict[str, Any]], key: str) -> list[dict[str, Any]]:
    acc: dict[str, dict[str, Any]] = {}
    for r in rows:
        k = str(r.get(key) or "unknown")
        g = acc.setdefault(k, {key: k, "trades": 0, "wins": 0, "total_r": 0.0})
        g["trades"] += 1
        g["wins"] += 1 if r["_r"] > 0 else 0
        g["total_r"] += r["_r"]
    out = []
    for g in acc.values():
        g["total_r"] = round(g["total_r"], 3)
        g["win_rate"] = round(g["wins"] / g["trades"], 4)
        g["avg_r"] = round(g["total_r"] / g["trades"], 3)
        out.append(g)
    return sorted(out, key=lambda x: x["total_r"], reverse=True)


def _in_scope(rec: dict[str, Any], scope: str) -> bool:
    return scope == "all" or (is_manual(rec) == (scope == "manual"))


def performance(history: Iterable[dict[str, Any]], open_signals: Iterable[dict[str, Any]] = (), scope: str = "engine") -> dict[str, Any]:
    """Forward-test statistics from the closed-signal journal.

    scope="engine" (default) counts only signals the engine generated: the number you quote as accuracy.
    "manual" = trades the user tracked by hand (self-reported outcomes), "all" = both.
    """
    if scope not in ("engine", "manual", "all"):
        scope = "engine"
    open_signals = [o for o in open_signals if _in_scope(o, scope)]
    closed = []
    for i, h in enumerate(h for h in history if _in_scope(h, scope)):
        r = _num(h.get("result_r"))
        if r is None:
            continue
        closed.append({**h, "_r": r, "_i": i})
    closed.sort(key=lambda h: (h.get("closed_ms") or h.get("created_ms") or 0, h["_i"]))
    open_list = list(open_signals)

    n = len(closed)
    base: dict[str, Any] = {
        "scope": scope, "total_trades": n, "open_trades": len(open_list), "wins": 0, "losses": 0, "flat": 0, "win_rate": None,
        "win_rate_wilson": None, "total_r": 0.0, "avg_r": 0.0, "expectancy_r": 0.0, "avg_win_r": 0.0,
        "avg_loss_r": 0.0, "profit_factor": None, "pf_infinite": False, "best_r": 0.0, "worst_r": 0.0,
        "max_drawdown_r": 0.0, "current_drawdown_r": 0.0, "max_win_streak": 0, "max_loss_streak": 0,
        "current_streak": 0, "r_sharpe": None, "avg_hold_h": None, "executed": 0,
        "outcomes": {"TP": 0, "SL": 0, "EXPIRED": 0, "OTHER": 0},
        "equity_curve": [{"idx": 0, "ts": None, "label": "Start", "r": 0.0, "cum_r": 0.0}],
        "by_symbol": [], "by_strategy": [], "by_side": [], "by_tf": [],
    }
    if n == 0:
        return base

    rs = np.array([c["_r"] for c in closed])
    wins = int((rs > 0).sum())
    losses = int((rs < 0).sum())
    gp = float(rs[rs > 0].sum())
    gl = float(-rs[rs < 0].sum())
    cum = np.cumsum(rs)
    peak = np.maximum.accumulate(np.concatenate([[0.0], cum]))[1:]
    dd = peak - cum

    streak = best_w = best_l = 0
    for r in rs:
        if r > 0:
            streak = streak + 1 if streak > 0 else 1
        elif r < 0:
            streak = streak - 1 if streak < 0 else -1
        else:
            streak = 0
        best_w, best_l = max(best_w, streak), max(best_l, -streak)

    holds = [(c["closed_ms"] - c["created_ms"]) / 3_600_000 for c in closed
             if c.get("closed_ms") and c.get("created_ms") and c["closed_ms"] >= c["created_ms"]]
    outcomes = {"TP": 0, "SL": 0, "EXPIRED": 0, "OTHER": 0}
    curve = list(base["equity_curve"])
    for idx, c in enumerate(closed, 1):
        lab = outcome_of(c)
        outcomes[lab] += 1
        sym = str(c.get("symbol", "?")).replace("USDT", "")
        curve.append({"idx": idx, "ts": c.get("closed_ms") or c.get("created_ms"), "label": f"{sym} ({lab})",
                      "r": round(c["_r"], 3), "cum_r": round(float(cum[idx - 1]), 3)})
    for c in closed:
        c["side"] = str(c.get("side") or "?").upper()

    base.update({
        "wins": wins, "losses": losses, "flat": n - wins - losses,
        "win_rate": round(wins / n, 4), "win_rate_wilson": round(wilson_lower(wins, n), 4),
        "total_r": round(float(cum[-1]), 3), "avg_r": round(float(rs.mean()), 3),
        "expectancy_r": round(float(rs.mean()), 3),
        "avg_win_r": round(float(rs[rs > 0].mean()), 3) if wins else 0.0,
        "avg_loss_r": round(float(rs[rs < 0].mean()), 3) if losses else 0.0,
        "profit_factor": round(gp / gl, 3) if gl > 0 else None, "pf_infinite": bool(gl == 0 and gp > 0),
        "best_r": round(float(rs.max()), 3), "worst_r": round(float(rs.min()), 3),
        "max_drawdown_r": round(float(dd.max()), 3), "current_drawdown_r": round(float(dd[-1]), 3),
        "max_win_streak": best_w, "max_loss_streak": best_l, "current_streak": streak,
        "r_sharpe": round(float(rs.mean() / rs.std(ddof=1)), 3) if n >= 2 and rs.std(ddof=1) > 0 else None,
        "avg_hold_h": round(float(np.mean(holds)), 2) if holds else None,
        "executed": sum(1 for c in closed if c.get("executed")),
        "outcomes": outcomes, "equity_curve": curve,
        "by_symbol": _group(closed, "symbol"), "by_strategy": _group(closed, "strategy"),
        "by_side": _group(closed, "side"), "by_tf": _group(closed, "tf"),
    })
    return base


# --------------------------------------------------------------------------- CSV export
_FORMULA_PREFIX = ("=", "+", "-", "@", "\t", "\r")


def _csv_safe(v: Any) -> Any:
    """Neutralise spreadsheet formula injection (a cell starting with = + - @ would execute in Excel)."""
    if isinstance(v, str) and v.startswith(_FORMULA_PREFIX):
        return "'" + v
    return v


def _iso(ms: Any) -> str:
    try:
        import time
        return time.strftime("%Y-%m-%d %H:%M:%S", time.gmtime(int(ms) / 1000))
    except (TypeError, ValueError, OverflowError, OSError):
        return ""


def signals_csv(open_signals: Iterable[dict[str, Any]], history: Iterable[dict[str, Any]]) -> str:
    buf = io.StringIO()
    w = csv.writer(buf, lineterminator="\n")
    w.writerow(["Status", "Symbol", "Timeframe", "Side", "Strategy", "Grade", "Entry", "Stop", "TP", "Outcome",
                "Result_R", "Opened_UTC", "Closed_UTC", "Demo_Executed"])
    for s in open_signals:
        w.writerow([_csv_safe(x) for x in ["OPEN", s.get("symbol", ""), s.get("tf", ""), s.get("side", ""),
                                           s.get("strategy", ""), s.get("grade", ""), s.get("entry", ""),
                                           s.get("stop", ""), s.get("tp", ""), "ACTIVE", "",
                                           _iso(s.get("created_ms")), "", "yes" if s.get("executed") else "no"]])
    for h in history:
        w.writerow([_csv_safe(x) for x in ["CLOSED", h.get("symbol", ""), h.get("tf", ""), h.get("side", ""),
                                           h.get("strategy", ""), h.get("grade", ""), h.get("entry", ""),
                                           h.get("stop", ""), h.get("tp", ""), outcome_of(h),
                                           h.get("result_r", ""), _iso(h.get("created_ms")),
                                           _iso(h.get("closed_ms")), "yes" if h.get("executed") else "no"]])
    return buf.getvalue()


# --------------------------------------------------------------------------- correlation risk
def correlation_matrix(bars_by_symbol: dict[str, Bars], lookback: int = 200, min_overlap: int = 30) -> dict[str, Any]:
    """Pearson correlation of log returns, aligned on candle timestamps."""
    series: dict[str, dict[int, float]] = {}
    for sym, b in bars_by_symbol.items():
        if len(b) >= min_overlap + 2:
            series[sym] = {int(t): float(c) for t, c in zip(b.ts[-(lookback + 1):], b.c[-(lookback + 1):])}
    while len(series) >= 2:
        common = sorted(set.intersection(*[set(s) for s in series.values()]))
        if len(common) >= min_overlap + 1:
            break
        worst = min(series, key=lambda k: len(series[k]))  # drop the symbol with the least history and retry
        del series[worst]
    else:
        return {"symbols": [], "matrix": [], "pairs": [], "lookback": 0, "avg_correlation": None, "warning": None}

    syms = sorted(series)
    px = np.array([[series[s][t] for t in common] for s in syms])
    ret = np.diff(np.log(px), axis=1)
    with np.errstate(invalid="ignore", divide="ignore"):
        m = np.corrcoef(ret)
    m = np.nan_to_num(m, nan=0.0)
    np.fill_diagonal(m, 1.0)
    k = len(syms)
    pairs = [{"a": syms[i], "b": syms[j], "corr": round(float(m[i, j]), 3)}
             for i in range(k) for j in range(i + 1, k) if abs(m[i, j]) >= 0.8]
    pairs.sort(key=lambda p: abs(p["corr"]), reverse=True)
    off = m[~np.eye(k, dtype=bool)]
    avg = float(off.mean()) if off.size else None
    warn = None
    if avg is not None and avg >= 0.75:
        warn = "Average correlation is very high: the market is moving as one block, so several positions behave like a single bet."
    return {"symbols": syms, "matrix": np.round(m, 2).tolist(), "pairs": pairs[:12], "lookback": int(ret.shape[1]),
            "avg_correlation": round(avg, 3) if avg is not None else None, "warning": warn}


def correlated_open_risk(open_signals: Iterable[dict[str, Any]], corr: dict[str, Any], threshold: float = 0.8) -> list[dict[str, Any]]:
    """Pairs of open signals on the same side whose symbols are highly correlated (stacked risk)."""
    idx = {s: i for i, s in enumerate(corr.get("symbols", []))}
    opens = [s for s in open_signals if s.get("symbol") in idx]
    out = []
    for i in range(len(opens)):
        for j in range(i + 1, len(opens)):
            a, b = opens[i], opens[j]
            if a.get("side") != b.get("side") or a["symbol"] == b["symbol"]:
                continue
            c = corr["matrix"][idx[a["symbol"]]][idx[b["symbol"]]]
            if c >= threshold:
                out.append({"a": a["symbol"], "b": b["symbol"], "side": a.get("side"), "corr": c})
    return out


# --------------------------------------------------------------------------- position sizing
def position_size(equity: float, risk_pct: float, entry: float, stop: float, tp: float | None = None,
                  leverage: float = 5.0, max_notional: float | None = None, fee_bps: float = 4.0,
                  slippage_bps: float = 2.0, maint_margin_rate: float = 0.005) -> dict[str, Any]:
    """Risk-based sizing for a USDT-margined perpetual.

    Risk is measured *including* round-trip fees and slippage, so the loss at the stop equals the budget.
    Position is capped by leverage x equity and by an optional notional cap. Liquidation is an isolated-margin
    estimate (ignores funding and exchange-specific tiers) and is only used to warn.
    """
    for name, v in (("equity", equity), ("entry", entry), ("stop", stop)):
        if not math.isfinite(v) or v <= 0:
            raise ValueError(f"{name} must be a positive number")
    if not (0 < risk_pct <= 10):
        raise ValueError("risk_pct must be between 0 and 10")
    if not (1 <= leverage <= 125):
        raise ValueError("leverage must be between 1 and 125")
    if stop == entry:
        raise ValueError("stop must differ from entry")

    side = "LONG" if stop < entry else "SHORT"
    if tp is not None:
        if not math.isfinite(tp) or tp <= 0:
            raise ValueError("tp must be a positive number")
        if (side == "LONG" and tp <= entry) or (side == "SHORT" and tp >= entry):
            raise ValueError(f"take-profit must be {'above' if side == 'LONG' else 'below'} entry for a {side}")

    stop_dist = abs(entry - stop)
    cost_unit = entry * 2 * (fee_bps + slippage_bps) / 10_000
    loss_unit = stop_dist + cost_unit
    risk_amt = equity * risk_pct / 100
    qty = risk_amt / loss_unit

    capped_by: list[str] = []
    lev_cap_qty = equity * leverage / entry
    if qty > lev_cap_qty:
        qty, capped_by = lev_cap_qty, capped_by + ["leverage"]
    if max_notional and qty * entry > max_notional:
        qty, capped_by = max_notional / entry, capped_by + ["max_notional"]

    notional = qty * entry
    actual_risk = qty * loss_unit
    liq = entry * (1 - 1 / leverage + maint_margin_rate) if side == "LONG" else entry * (1 + 1 / leverage - maint_margin_rate)
    liq_dist = abs(entry - liq)
    warnings: list[str] = []
    if capped_by:
        warnings.append(f"Size reduced by {' & '.join(capped_by)} cap: actual risk is {actual_risk / equity * 100:.2f}% of equity, below the {risk_pct:.2f}% budget.")
    ratio = stop_dist / liq_dist if liq_dist else 9.9
    if ratio >= 1:
        warnings.append("STOP IS BEYOND THE ESTIMATED LIQUIDATION PRICE: the position would be liquidated before the stop. Lower leverage.")
    elif ratio >= 0.6:
        warnings.append(f"Stop is {ratio * 100:.0f}% of the way to estimated liquidation: a gap or slippage could liquidate you first.")
    if notional / equity > 10:
        warnings.append("Notional is more than 10x equity.")

    out: dict[str, Any] = {
        "side": side, "qty": qty, "notional": notional, "margin": notional / leverage,
        "margin_pct_equity": notional / leverage / equity * 100, "risk_budget": risk_amt, "risk_amount": actual_risk,
        "risk_pct_actual": actual_risk / equity * 100, "stop_distance": stop_dist,
        "stop_distance_pct": stop_dist / entry * 100, "round_trip_cost": cost_unit * qty, "liq_price_est": liq,
        "liq_distance_pct": liq_dist / entry * 100, "effective_leverage": notional / equity,
        "capped_by": capped_by, "warnings": warnings, "rr": None, "rr_net": None, "reward_amount": None,
        "breakeven_win_rate": None,
    }
    if tp is not None:
        gross = abs(tp - entry)
        rr_gross = gross / stop_dist
        rr_net = (gross - cost_unit) / loss_unit
        out.update({"rr": rr_gross, "rr_net": rr_net, "reward_amount": qty * (gross - cost_unit),
                    "breakeven_win_rate": 100 / (1 + rr_net) if rr_net > 0 else None})
        if rr_net < 1:
            out["warnings"].append(f"Net reward:risk is only {rr_net:.2f} after costs.")
    return {k: (round(v, 6) if isinstance(v, float) else v) for k, v in out.items()}


# --------------------------------------------------------------------------- accuracy audit
MIN_SAMPLE = 20            # below this many closed trades a win rate is anecdote, not evidence


def wilson_interval(wins: int, n: int, z: float = 1.645) -> tuple[float, float]:
    """Wilson score interval for a win rate (z=1.645 -> 90 %)."""
    if n <= 0:
        return 0.0, 1.0
    p = wins / n
    d = 1 + z * z / n
    centre = (p + z * z / (2 * n)) / d
    half = z * math.sqrt(p * (1 - p) / n + z * z / (4 * n * n)) / d
    return max(0.0, centre - half), min(1.0, centre + half)


def breakeven_win_rate(rr: float, cost_r: float) -> float:
    """Win rate at which expectancy is zero: p(rr - c) - (1 - p)(1 + c) = 0  ->  p = (1 + c) / (rr + 1)."""
    return (1 + cost_r) / (rr + 1)


def _mean_cost_r(rows: list[dict[str, Any]], fee_bps: float, slip_bps: float) -> float:
    vals = []
    for r in rows:
        try:
            risk = abs(float(r["entry"]) - float(r["stop"]))
            if risk > 0:
                vals.append(2 * (fee_bps + slip_bps) / 10_000 * float(r["entry"]) / risk)
        except (KeyError, TypeError, ValueError):
            continue
    return float(np.mean(vals)) if vals else 0.0


def _summarise(rows: list[dict[str, Any]], ref: float | None, ref_label: str) -> dict[str, Any]:
    done = [r for r in rows if r.get("result_r") is not None]
    n = len(done)
    wins = sum(1 for r in done if float(r["result_r"]) > 0)
    lo, hi = wilson_interval(wins, n)
    avg_r = float(np.mean([float(r["result_r"]) for r in done])) if n else 0.0
    if n < MIN_SAMPLE:
        verdict = "collecting"
    elif ref is None:
        verdict = "inconclusive"
    elif lo > ref:
        verdict = "above"
    elif hi < ref:
        verdict = "below"
    else:
        verdict = "inconclusive"
    return {"n": n, "wins": wins, "win_rate": round(wins / n, 4) if n else None, "ci_low": round(lo, 4), "ci_high": round(hi, 4),
            "avg_r": round(avg_r, 3), "total_r": round(sum(float(r["result_r"]) for r in done), 3), "reference": round(ref, 4) if ref is not None else None,
            "reference_label": ref_label, "verdict": verdict}


def accuracy_report(engine_history: Iterable[dict[str, Any]], idea_history: Iterable[dict[str, Any]], board: dict[str, Any] | None = None,
                    rr: float = 2.0, fee_bps: float = 4.0, slippage_bps: float = 2.0) -> dict[str, Any]:
    """Measured (not promised) accuracy.

    * engine - closed live signals per strategy vs (a) break-even and (b) that strategy's pooled backtest win rate
    * ideas  - screener Tier A/B ideas that were shadow-tracked, per tier vs break-even
    A verdict of "above"/"below" needs MIN_SAMPLE closed trades AND a 90 % interval that clears the reference.
    """
    eng = [h for h in engine_history if not is_manual(h) and h.get("status") in ("tp", "sl", "expired") and h.get("result_r") is not None]
    ideas = [h for h in idea_history if h.get("result_r") is not None]
    cost = _mean_cost_r(eng or ideas, fee_bps, slippage_bps) or 0.08
    be = breakeven_win_rate(rr, cost)
    bt = {x["strategy"]: x for x in (board or {}).get("strategy_summary", [])}

    rows = []
    for sid in sorted({h.get("strategy", "?") for h in eng}):
        part = [h for h in eng if h.get("strategy") == sid]
        b = bt.get(sid, {})
        s = _summarise(part, be, "break-even")
        bwr = b.get("win_rate")
        s.update({"strategy": sid, "backtest_win_rate": round(float(bwr), 4) if bwr is not None else None, "backtest_trades": b.get("trades"),
                  "vs_backtest": "n/a" if bwr is None or s["n"] < MIN_SAMPLE else ("below" if s["ci_high"] < float(bwr) else "above" if s["ci_low"] > float(bwr) else "consistent")})
        rows.append(s)
    rows.sort(key=lambda r: r["n"], reverse=True)

    tiers = []
    for tier in ("A", "B"):
        part = [h for h in ideas if str((h.get("meta") or {}).get("tier") or h.get("grade")) == tier]
        s = _summarise(part, be, "break-even")
        s["tier"] = tier
        tiers.append(s)
    return {
        "min_sample": MIN_SAMPLE, "breakeven_win_rate": round(be, 4), "cost_r": round(cost, 3), "rr": rr,
        "engine_overall": _summarise(eng, be, "break-even"), "engine": rows, "ideas": tiers,
        "ideas_open": 0, "notes": [
            f"A 2R trade needs about {be * 100:.0f}% wins just to break even after costs.",
            f"Fewer than {MIN_SAMPLE} closed trades is not evidence either way; intervals are 90% Wilson.",
            "Ideas are shadow-tracked with the same stop/target rules and costs as engine signals; none of them were backtest-validated.",
        ],
    }
