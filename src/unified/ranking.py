"""Walk-forward style ranking. Only combos that pass every gate may send signals.

Primary sort: Wilson lower bound of the win rate (a sample-size-aware win rate), then profit factor.
A high raw win rate alone is not enough: profit factor, expectancy, drawdown and a held-out
last 30% of the data must all agree, otherwise the combo is rejected.
"""
from __future__ import annotations

import hashlib
import math
import json
from dataclasses import dataclass, asdict
from datetime import datetime, timezone

from . import backtest as bt
from .models import Bars
from .strategies import Strategy


@dataclass(frozen=True)
class Gates:
    min_trades: int = 12
    min_win_rate: float = 0.45
    min_wilson: float = 0.33
    min_profit_factor: float = 1.2
    min_expectancy_r: float = 0.05
    max_drawdown_r: float = 8.0
    holdout_fraction: float = 0.30
    min_holdout_trades: int = 3
    min_holdout_pf: float = 1.0
    min_ins_pf: float = 1.0
    min_pooled_trades: int = 60       # strategy must work across symbols, not just on one lucky chart
    min_pooled_pf: float = 1.15
    min_pooled_expectancy: float = 0.05
    min_pooled_tstat: float = 2.5     # significance of the pooled mean R (t-statistic); screens out multiple-testing luck
    top_k: int = 8
    max_per_symbol: int = 2


@dataclass
class Card:
    symbol: str
    tf: str
    strategy: str
    origin: str
    all: dict
    ins: dict
    hold: dict
    passed: bool
    reasons: list[str]

    @property
    def sort_key(self):
        return (self.all["wilson"], self.all["pf"], self.all["n"])


def evaluate(bars: Bars, strat: Strategy, params: bt.BacktestParams, gates: Gates) -> Card:
    sig = strat.fn(bars)
    trades = bt.run(bars, sig, params)
    split = int(len(bars) * (1 - gates.holdout_fraction))
    ins = [t for t in trades if t.i_entry < split]
    hold = [t for t in trades if t.i_entry >= split]
    s_all, s_in, s_hold = bt.stats(trades), bt.stats(ins), bt.stats(hold)
    why: list[str] = []
    if s_all["n"] < gates.min_trades:
        why.append(f"only {s_all['n']} trades (<{gates.min_trades})")
    if s_all["win_rate"] < gates.min_win_rate:
        why.append(f"win rate {s_all['win_rate']:.0%} < {gates.min_win_rate:.0%}")
    if s_all["wilson"] < gates.min_wilson:
        why.append(f"win-rate lower bound {s_all['wilson']:.0%} < {gates.min_wilson:.0%}")
    if s_all["pf"] < gates.min_profit_factor:
        why.append(f"profit factor {s_all['pf']:.2f} < {gates.min_profit_factor}")
    if s_all["expectancy"] < gates.min_expectancy_r:
        why.append(f"expectancy {s_all['expectancy']:.2f}R < {gates.min_expectancy_r}R")
    if s_all["max_dd_r"] > gates.max_drawdown_r:
        why.append(f"drawdown {s_all['max_dd_r']:.1f}R > {gates.max_drawdown_r}R")
    if s_hold["n"] < gates.min_holdout_trades:
        why.append(f"holdout has {s_hold['n']} trades (<{gates.min_holdout_trades})")
    elif s_hold["pf"] < gates.min_holdout_pf or s_hold["expectancy"] <= 0:
        why.append(f"holdout not profitable (PF {s_hold['pf']:.2f})")
    if s_in["n"] and s_in["pf"] < gates.min_ins_pf:
        why.append(f"in-sample PF {s_in['pf']:.2f} < {gates.min_ins_pf}")
    return Card(bars.symbol, bars.tf, strat.id, strat.origin, s_all, s_in, s_hold, not why, why)


def params_hash(params: bt.BacktestParams, gates: Gates, strategies: list[str], tfs: list[str]) -> str:
    blob = json.dumps([asdict(params), asdict(gates), sorted(strategies), sorted(tfs)], sort_keys=True)
    return hashlib.sha1(blob.encode()).hexdigest()[:12]


def select(cards: list[Card], gates: Gates, strategy_ok: set[tuple[str, str]] | None = None) -> list[Card]:
    chosen: list[Card] = []
    per_symbol: dict[str, int] = {}
    for c in sorted((c for c in cards if c.passed), key=lambda c: c.sort_key, reverse=True):
        if strategy_ok is not None and (c.strategy, c.tf) not in strategy_ok:
            continue
        if per_symbol.get(c.symbol, 0) >= gates.max_per_symbol:
            continue
        chosen.append(c)
        per_symbol[c.symbol] = per_symbol.get(c.symbol, 0) + 1
        if len(chosen) >= gates.top_k:
            break
    return chosen


def strategy_summary(cards: list[Card], gates: Gates | None = None) -> list[dict]:
    """Per strategy+timeframe roll-up over ALL symbols (pooled trades).

    This is the multiple-testing guard: testing hundreds of combos always finds a few lucky ones.
    A real edge shows up across many symbols, so only strategies whose pooled result is profitable
    may send signals at all.
    """
    agg: dict[tuple[str, str], dict] = {}
    for c in cards:
        a = agg.setdefault((c.strategy, c.tf), {"strategy": c.strategy, "origin": c.origin, "tf": c.tf,
                                                "combos": 0, "passed": 0, "trades": 0, "wins": 0, "total_r": 0.0,
                                                "gp": 0.0, "gl": 0.0, "r2": 0.0})
        a["combos"] += 1
        a["passed"] += int(c.passed)
        a["trades"] += c.all["n"]
        a["wins"] += c.all["wins"]
        a["total_r"] += c.all["total_r"]
        a["gp"] += c.all.get("gp", 0.0)
        a["gl"] += c.all.get("gl", 0.0)
        a["r2"] += c.all.get("r2", 0.0)
    out = []
    for a in agg.values():
        a["win_rate"] = a["wins"] / a["trades"] if a["trades"] else 0.0
        a["avg_r"] = a["total_r"] / a["trades"] if a["trades"] else 0.0
        a["pf"] = min(a["gp"] / a["gl"], 99.0) if a["gl"] > 0 else (99.0 if a["gp"] > 0 else 0.0)
        g = gates or Gates()
        n = a["trades"]
        var = (a["r2"] - n * a["avg_r"] ** 2) / (n - 1) if n > 2 else 0.0
        a["tstat"] = round(a["avg_r"] / math.sqrt(var / n), 2) if var > 1e-12 else 0.0
        a["ok"] = bool(n >= g.min_pooled_trades and a["pf"] >= g.min_pooled_pf and a["avg_r"] >= g.min_pooled_expectancy
                       and a["tstat"] >= g.min_pooled_tstat)
        out.append(a)
    return sorted(out, key=lambda a: (a["ok"], a["passed"], a["win_rate"]), reverse=True)


def build_leaderboard(cards: list[Card], gates: Gates, key: str, now: datetime | None = None) -> dict:
    now = now or datetime.now(timezone.utc)
    summary = strategy_summary(cards, gates)
    ok = {(a["strategy"], a["tf"]) for a in summary if a["ok"]}
    selected = select(cards, gates, ok)
    return {
        "schema": 1,
        "generated_at": now.isoformat(),
        "params_hash": key,
        "tested": len(cards),
        "passed": sum(c.passed for c in cards),
        "selected": [asdict(c) for c in selected],
        "strategy_summary": summary,
        "near_misses": [asdict(c) for c in sorted((c for c in cards if not c.passed and c.all["n"] >= gates.min_trades),
                                                   key=lambda c: (len(c.reasons), -c.all["wilson"]))[:10]],
    }
