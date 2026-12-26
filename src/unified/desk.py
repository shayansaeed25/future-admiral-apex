"""Auto Paper Desk: autonomous PAPER trading on short timeframes, long and short, with a full audit trail.

Nothing here places real orders. The desk keeps a simulated account (default 1000 USDT), opens positions by itself
from the strategy set, manages them (stop, target, time stop), and records every decision.

How a trade is chosen (the maths is deliberately small and inspectable):

  p        probability the trade works. Backtest win rate shrunk toward the pooled baseline of that timeframe, then
           updated with the desk's own live results:  p = (W + k * p_prior) / (N + k)
  E[R]     p * rr - (1 - p) - cost_R           (cost_R = round-trip fees + slippage expressed in R)
  E[PnL]   E[R] * qty * stop_distance          (dollars)
  score    E[PnL] / (margin * expected_minutes) (shown as % of margin per hour = score * 6000)

Candidates with E[PnL] <= 0 never trade. The rest are ranked by score and funded until the risk limits stop it.
Two tiers: "strict" combos passed the engine's backtest gates (holdout + pooled significance); "explore" combos
look promising but are NOT validated, so they trade at a fraction of the risk and are labelled, so forward results
can show whether they deserve trust. Past results, synthetic or real, do not promise future profit.
"""
from __future__ import annotations

import dataclasses
import json
import logging
import math
import os
import tempfile
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Callable

import numpy as np

from . import analytics as an
from . import indicators as ix
from . import ranking, tracking
from .backtest import BacktestParams, run as bt_run
from .models import Bars, Signal, TF_SECONDS
from .state import Store
from .strategies import get as get_strategies

log = logging.getLogger("unified.desk")

STATE_FILE, LOG_FILE, LOCK_NAME = "desk.json", "desk_log.jsonl", ".desk.lock"
MAX_CLOSED, MAX_CURVE, MAX_LOG_BYTES, MAX_SEEN = 2000, 3000, 1_500_000, 4000
ENTRY_TFS = ("5m", "15m", "30m", "1h", "4h")
FINE_FOR = {"5m": "1m", "15m": "1m", "30m": "5m", "1h": "5m", "4h": "15m"}      # candles used to manage an open position
DEFAULT_SYMBOLS = ("BTCUSDT", "ETHUSDT", "SOLUSDT", "XRPUSDT", "BNBUSDT", "DOGEUSDT", "ADAUSDT", "AVAXUSDT", "LINKUSDT", "DOTUSDT", "LTCUSDT", "BCHUSDT")


# --------------------------------------------------------------------------- configuration
def _num(raw: dict, key: str, default: float, lo: float, hi: float) -> float:
    try:
        v = float(raw.get(key, default))
    except (TypeError, ValueError):
        return default
    return default if not math.isfinite(v) else max(lo, min(hi, v))


@dataclasses.dataclass(frozen=True)
class DeskConfig:
    start_equity: float = 1000.0
    timeframes: tuple[str, ...] = ("5m", "15m", "30m", "1h")
    symbols: tuple[str, ...] = ()
    mode: str = "explore"                  # "strict" = validated combos only, "explore" = also small unvalidated paper trades
    risk_pct: float = 0.75                 # % of equity risked per strict trade
    explore_risk_pct: float = 0.25
    max_leverage: float = 5.0
    max_open: int = 6
    max_margin_pct: float = 60.0
    daily_loss_pct: float = 3.0
    max_drawdown_pct: float = 20.0
    fee_bps: float = 4.0
    slippage_bps: float = 2.0
    hold_bars: int = 24                    # time stop, in bars of the entry timeframe
    max_hold_minutes: int = 480            # ...but never longer than this (keeps the desk intraday)
    min_score: float = 0.0
    bt_bars: int = 1000
    rerank_hours: float = 6.0
    prior_strength: float = 20.0
    pause_min_trades: int = 8
    pause_win_rate: float = 0.30
    pause_hours: float = 24.0
    stale_atr: float = 0.5
    signal_age_frac: float = 0.5           # a signal older than this fraction of its candle is not chased
    discord: str = "digest"                # off | digest | trades
    digest_hours: float = 6.0
    tick_seconds: int = 60

    @classmethod
    def from_settings(cls, cfg: Any) -> "DeskConfig":
        raw = dict((getattr(cfg, "raw", {}) or {}).get("desk", {}) or {})
        tfs = tuple(t for t in raw.get("timeframes", cls.timeframes) if t in ENTRY_TFS) or cls.timeframes
        syms = tuple(str(s).upper() for s in raw.get("symbols", ()) if str(s).isalnum())[:30]
        mode = str(raw.get("mode", cls.mode)).lower()
        disc = str(raw.get("discord", cls.discord)).lower()
        n = lambda k, lo, hi: _num(raw, k, getattr(cls, k), lo, hi)  # noqa: E731
        return cls(
            start_equity=n("start_equity", 50, 1e7), timeframes=tfs, symbols=syms, mode=mode if mode in ("strict", "explore") else cls.mode,
            risk_pct=n("risk_pct", 0.05, 3), explore_risk_pct=n("explore_risk_pct", 0.02, 2), max_leverage=n("max_leverage", 1, 20),
            max_open=int(n("max_open", 1, 20)), max_margin_pct=n("max_margin_pct", 5, 95), daily_loss_pct=n("daily_loss_pct", 0.5, 20),
            max_drawdown_pct=n("max_drawdown_pct", 2, 60), fee_bps=n("fee_bps", 0, 30), slippage_bps=n("slippage_bps", 0, 30),
            hold_bars=int(n("hold_bars", 2, 200)), max_hold_minutes=int(n("max_hold_minutes", 10, 4320)), min_score=n("min_score", 0, 1),
            bt_bars=int(n("bt_bars", 300, 1000)), rerank_hours=n("rerank_hours", 0.5, 72), prior_strength=n("prior_strength", 1, 200),
            pause_min_trades=int(n("pause_min_trades", 3, 100)), pause_win_rate=n("pause_win_rate", 0.05, 0.6), pause_hours=n("pause_hours", 1, 240),
            stale_atr=n("stale_atr", 0.1, 2), signal_age_frac=n("signal_age_frac", 0.1, 1), discord=disc if disc in ("off", "digest", "trades") else cls.discord,
            digest_hours=n("digest_hours", 1, 72), tick_seconds=int(n("tick_seconds", 20, 900)))


# --------------------------------------------------------------------------- pure maths (unit-tested)
def shrink(wins: float, n: float, prior_p: float, k: float) -> float:
    """Beta-style shrinkage: (W + k * p0) / (N + k). With little data it returns the prior, with lots it returns W / N."""
    return (wins + k * prior_p) / (n + k) if (n + k) > 0 else prior_p


def expected_r(p: float, rr: float, cost_r: float) -> float:
    """Expected result in R when a win pays rr - cost and a loss costs 1 + cost."""
    return p * rr - (1 - p) - cost_r


def rank_score(e_usd: float, margin: float, minutes: float) -> float:
    """Dollars of expected profit per dollar of margin per minute of capital tied up."""
    return e_usd / max(1e-9, margin * max(minutes, 1.0))


def compute_seeds(b: Bars, bias: float) -> dict[str, float]:
    """Five normalised readings in [-1, 1] shown on the dashboard (momentum, trend, volume, volatility, strategy consensus)."""
    n = len(b)
    if n < 60:
        return {"momentum": 0.0, "trend": 0.0, "volume": 0.0, "volatility": 0.0, "consensus": float(bias)}
    atr = ix.atr(b.h, b.l, b.c)
    a = float(atr[-1]) if np.isfinite(atr[-1]) and atr[-1] > 0 else float(b.c[-1]) * 0.01
    e20, e50 = ix.ema(b.c, 20)[-1], ix.ema(b.c, 50)[-1]
    vavg = float(np.mean(b.v[-21:-1])) or 1.0
    atr_pct = atr[-100:] / b.c[-100:]
    atr_pct = atr_pct[np.isfinite(atr_pct)]
    vol_rel = float(atr_pct[-1] / np.median(atr_pct)) if len(atr_pct) > 5 and np.median(atr_pct) > 0 else 1.0
    t = math.tanh
    return {"momentum": round(t(float(b.c[-1] - b.c[-11]) / (a * 3)), 3), "trend": round(t(float(e20 - e50) / (a * 1.5)) if np.isfinite(e20) and np.isfinite(e50) else 0.0, 3),
            "volume": round(t(float(b.v[-1]) / vavg - 1.0), 3), "volatility": round(t(vol_rel - 1.0), 3), "consensus": round(float(bias), 3)}


def _utc_date(ms: int) -> str:
    return datetime.fromtimestamp(ms / 1000, timezone.utc).strftime("%Y-%m-%d")


def _next_midnight_ms(ms: int) -> int:
    d = datetime.fromtimestamp(ms / 1000, timezone.utc)
    return int((d.replace(hour=0, minute=0, second=0, microsecond=0) + timedelta(days=1)).timestamp() * 1000)


def _tf_minutes(tf: str) -> float:
    return TF_SECONDS[tf] / 60.0


# --------------------------------------------------------------------------- decision log
class DeskLog:
    """Append-only JSONL of every seed, rank, open, fill and exit (the 'decision log')."""

    def __init__(self, path: Path):
        self.path = Path(path)

    def add(self, kind: str, symbol: str, msg: str, data: dict | None = None, ts: int | None = None) -> None:
        rec = {"ts": int(ts or time.time() * 1000), "kind": kind, "symbol": symbol, "msg": str(msg)[:240]}
        if data:
            rec["data"] = data
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            if self.path.exists() and self.path.stat().st_size > MAX_LOG_BYTES:
                os.replace(self.path, self.path.with_suffix(".jsonl.1"))
            with open(self.path, "a", encoding="utf-8") as fh:
                fh.write(json.dumps(rec, separators=(",", ":"), default=float) + "\n")
        except OSError:
            pass

    def tail(self, n: int = 150) -> list[dict[str, Any]]:
        try:
            lines = self.path.read_text(encoding="utf-8").splitlines()[-n:]
        except OSError:
            return []
        out = []
        for ln in lines:
            try:
                out.append(json.loads(ln))
            except ValueError:
                continue
        return list(reversed(out))

    def count(self) -> int:
        try:
            with open(self.path, encoding="utf-8") as fh:
                return sum(1 for _ in fh)
        except OSError:
            return 0


# --------------------------------------------------------------------------- state
def new_state(dc: DeskConfig, now_ms: int) -> dict[str, Any]:
    return {"version": 1, "account": {"start_equity": dc.start_equity, "equity": dc.start_equity, "realized": 0.0, "peak": dc.start_equity, "created_ms": now_ms,
                                      "halted": False, "halt_reason": "", "halted_until_ms": 0, "day": {"date": _utc_date(now_ms), "start_equity": dc.start_equity}},
            "open": [], "closed": [], "seen": {}, "combos": {}, "base": {}, "board": [], "seeds": {}, "ranked_ms": 0, "curve": [[now_ms, dc.start_equity]],
            "last_tick_ms": 0, "ticks": 0, "next_id": 1, "last_digest_ms": now_ms, "paused": False, "errors": [], "tested": 0}


# --------------------------------------------------------------------------- the desk
class Desk:
    def __init__(self, cfg: Any, store: Store, feed: Any, discord: Any = None, now_fn: Callable[[], float] | None = None):
        self.cfg, self.store, self.feed, self.discord = cfg, store, feed, discord
        self.dc = DeskConfig.from_settings(cfg)
        self.now_fn = now_fn or time.time
        self.log = DeskLog(store.path(LOG_FILE))
        # partial take-profit exists only in the backtester; the desk manages whole positions, so its rules must not use it
        self.bt = dataclasses.replace(cfg.backtest, fee_bps=self.dc.fee_bps, slippage_bps=self.dc.slippage_bps, partial_tp_r=0.0)
        self.gates = dataclasses.replace(cfg.gates, top_k=40, max_per_symbol=4)
        self.symbols = list(self.dc.symbols or DEFAULT_SYMBOLS)

    def hold_for(self, tf: str) -> int:
        """Time stop in bars of `tf`: hold_bars, capped by max_hold_minutes."""
        return max(2, min(self.dc.hold_bars, int(self.dc.max_hold_minutes // _tf_minutes(tf))))

    def bt_for(self, tf: str) -> BacktestParams:
        """Backtest rules identical to live management: same costs, same time stop."""
        return dataclasses.replace(self.bt, max_hold_bars=self.hold_for(tf))

    # ---- persistence
    def load(self, now_ms: int | None = None) -> dict[str, Any]:
        st = self.store.read(STATE_FILE, None)
        if not isinstance(st, dict) or st.get("version") != 1:
            st = new_state(self.dc, now_ms or int(self.now_fn() * 1000))
        return st

    def _save(self, st: dict[str, Any]) -> None:
        st["closed"] = st["closed"][-MAX_CLOSED:]
        if len(st["curve"]) > MAX_CURVE:
            st["curve"] = st["curve"][::2][-MAX_CURVE:]
        if len(st["seen"]) > MAX_SEEN:
            st["seen"] = dict(sorted(st["seen"].items(), key=lambda kv: kv[1])[-MAX_SEEN // 2:])
        self.store.write(STATE_FILE, st)

    # ---- controls
    def reset(self) -> dict[str, Any]:
        with self.store.lock(timeout=20, name=LOCK_NAME):
            st = new_state(self.dc, int(self.now_fn() * 1000))
            self._save(st)
            self.log.add("SYS", "-", f"account reset to ${self.dc.start_equity:,.0f}")
        return st

    def control(self, action: str) -> dict[str, Any]:
        with self.store.lock(timeout=20, name=LOCK_NAME):
            st = self.load()
            if action == "pause":
                st["paused"] = True
            elif action == "resume":
                st["paused"], st["account"]["halted"], st["account"]["halt_reason"], st["account"]["halted_until_ms"] = False, False, "", 0
            else:
                raise ValueError("action must be pause or resume")
            self.log.add("SYS", "-", f"desk {action}d by user")
            self._save(st)
        return st

    # ---- accounting
    @staticmethod
    def equity(st: dict[str, Any]) -> float:
        a = st["account"]
        return a["start_equity"] + a["realized"] + sum(float(p.get("upnl", 0.0)) for p in st["open"])

    @staticmethod
    def margin_used(st: dict[str, Any]) -> float:
        return sum(float(p["margin"]) for p in st["open"])

    # ---- main entry point
    def tick(self, now_ms: int | None = None, force_rank: bool = False) -> dict[str, Any]:
        """One desk cycle. Safe to call every minute from any process: a file lock keeps the state single-writer."""
        now_ms = int(now_ms if now_ms is not None else self.now_fn() * 1000)
        rep: dict[str, Any] = {"opened": 0, "closed": 0, "skipped": {}, "errors": [], "ranked": False}
        with self.store.lock(timeout=20, name=LOCK_NAME):
            st = self.load(now_ms)
            self._roll_day(st, now_ms)
            try:
                if force_rank or self._needs_rank(st, now_ms):
                    self._rerank(st, now_ms, rep)
                data = self.feed.fetch_all(self.symbols, list(self.dc.timeframes), 300) if st["combos"] or st["open"] else {}
                prices = self._prices()
                self._manage(st, now_ms, data, prices, rep)
                self._mark(st, now_ms)
                self._enter(st, now_ms, data, prices, rep)
                self._mark(st, now_ms)
            except Exception as exc:  # noqa: BLE001 - a data hiccup must never corrupt or stop the desk
                log.exception("desk tick failed")
                rep["errors"].append(f"tick: {exc}"[:200])
                self.log.add("SYS", "-", f"tick error: {exc}", ts=now_ms)
            self._limits(st, now_ms)
            self._curve(st, now_ms)
            self._digest(st, now_ms)
            st["errors"] = (rep["errors"] + list(getattr(self.feed, "errors", [])[-3:]))[-5:]
            st["last_tick_ms"], st["ticks"] = now_ms, st["ticks"] + 1
            self._save(st)
        rep.update(equity=round(self.equity(st), 2), open=len(st["open"]), trades=len(st["closed"]))
        return rep

    # ---- ranking of combos (strategy x symbol x timeframe)
    def _needs_rank(self, st: dict[str, Any], now_ms: int) -> bool:
        if now_ms - st.get("rank_retry_ms", 0) < 600_000:        # a failed attempt (data outage) is retried at most every 10 minutes
            return False
        return st["ranked_ms"] == 0 or now_ms - st["ranked_ms"] > self.dc.rerank_hours * 3_600_000      # NOT "no combos": an empty board must not re-rank every minute

    @staticmethod
    def _explore_ok(card: ranking.Card) -> bool:
        a, h = card.all, card.hold
        return a["n"] >= 25 and a["expectancy"] > 0.03 and a["pf"] >= 1.08 and h["n"] >= 5 and h["pf"] >= 1.0

    def _rerank(self, st: dict[str, Any], now_ms: int, rep: dict[str, Any]) -> None:
        tfs = list(self.dc.timeframes)
        data = self.feed.fetch_all(self.symbols, tfs, self.dc.bt_bars)
        if not data:
            rep["errors"].append("rerank: no market data")
            st["rank_retry_ms"] = now_ms
            self.log.add("SYS", "-", "rerank skipped: no market data (retrying in 10 min)", ts=now_ms)
            return
        strategies = get_strategies(None)
        cards = [ranking.evaluate(b, s, self.bt_for(b.tf), self.gates) for b in data.values() for s in strategies]
        board = ranking.build_leaderboard(cards, self.gates, "desk")
        strict = {(c["symbol"], c["tf"], c["strategy"]) for c in board["selected"]}
        base = {}
        for tf in tfs:
            n = sum(c.all["n"] for c in cards if c.tf == tf)
            base[tf] = round(sum(c.all["wins"] for c in cards if c.tf == tf) / n, 4) if n else 0.4
        by_id = {s.id: s for s in strategies}
        combos: dict[str, Any] = {}
        for c in cards:
            mode = "strict" if (c.symbol, c.tf, c.strategy) in strict else ("explore" if self._explore_ok(c) else None)
            if mode is None or (self.dc.mode == "strict" and mode != "strict"):
                continue
            b = data[(c.symbol, c.tf)]
            trades = bt_run(b, by_id[c.strategy].fn(b), self.bt_for(c.tf))
            hold = float(np.mean([t.i_exit - t.i_entry + 1 for t in trades])) if trades else self.hold_for(c.tf) / 2
            key = f"{c.symbol}|{c.tf}|{c.strategy}"
            prev = st["combos"].get(key, {})
            combos[key] = {"mode": mode, "n": c.all["n"], "wins": c.all["wins"], "win_rate": round(c.all["win_rate"], 4), "pf": round(c.all["pf"], 3),
                           "exp": round(c.all["expectancy"], 3), "wilson": round(c.all["wilson"], 4), "hold_pf": round(c.hold["pf"], 3), "hold_n": c.hold["n"],
                           "hold_bars": round(hold, 2), "live_n": prev.get("live_n", 0), "live_wins": prev.get("live_wins", 0), "live_r": prev.get("live_r", 0.0),
                           "paused_until_ms": prev.get("paused_until_ms", 0)}
        st["combos"], st["base"], st["ranked_ms"], st["tested"] = combos, base, now_ms, len(cards)
        st["board"] = sorted(({"key": k, **v} for k, v in combos.items()), key=lambda x: (x["mode"] != "strict", -x["wilson"], -x["pf"]))[:60]
        rep["ranked"] = True
        if not combos:
            self.log.add("RANK", "-", f"re-ranked {len(cards)} combos: none qualified, the desk waits (next ranking in {self.dc.rerank_hours:g}h)", ts=now_ms)
            return
        ns = sum(1 for v in combos.values() if v["mode"] == "strict")
        self.log.add("RANK", "-", f"re-ranked {len(cards)} combos: {ns} strict, {len(combos) - ns} explore", {"strict": ns, "explore": len(combos) - ns}, ts=now_ms)

    # ---- prices / fine candles
    def _prices(self) -> dict[str, float]:
        try:
            return self.feed.prices(self.symbols) or {}
        except Exception:  # noqa: BLE001
            return {}

    def _fine(self, pos: dict[str, Any], now_ms: int, data: dict) -> Bars | None:
        fine = FINE_FOR.get(pos["tf"], "5m")
        need = int(max(0, now_ms - pos["opened_ms"]) / (TF_SECONDS[fine] * 1000)) + 3
        if need <= 1000:
            try:
                b = self.feed.candles(pos["symbol"], fine, min(1000, max(60, math.ceil(need / 50) * 50)))
                if len(b) and int(b.ts[0]) <= pos["opened_ms"]:
                    return b
            except Exception:  # noqa: BLE001
                pass
        return data.get((pos["symbol"], pos["tf"]))

    # ---- manage open positions
    def _manage(self, st: dict[str, Any], now_ms: int, data: dict, prices: dict, rep: dict[str, Any]) -> None:
        keep = []
        for pos in st["open"]:
            bars = self._fine(pos, now_ms, data)
            if bars is None or not len(bars):
                rep["errors"].append(f"{pos['symbol']}: no candles to manage position")
                keep.append(pos)
                continue
            sig = Signal(key=f"DESK|{pos['id']}", symbol=pos["symbol"], tf=pos["tf"], strategy=pos["strategy"], origin="Desk", side=pos["side"], entry=pos["entry"],
                         stop=pos["stop"], tp=pos["tp"], atr=pos["atr"], bar_ts=pos["bar_ts"], grade="-", win_rate=0.0, wilson=0.0, profit_factor=0.0, trades=0,
                         created_ms=pos["opened_ms"])
            if tracking.resolve(sig, bars, self.bt, self.hold_for(pos["tf"])):
                self._close(st, pos, sig, now_ms)
                rep["closed"] += 1
            else:
                pos["last"] = float(bars.c[-1])
                keep.append(pos)
        st["open"] = keep

    def _close(self, st: dict[str, Any], pos: dict[str, Any], sig: Signal, now_ms: int) -> None:
        side = 1 if pos["side"] == "LONG" else -1
        r = float(sig.result_r or 0.0)
        dist = abs(pos["entry"] - pos["stop"])
        cost_r = 2 * (self.dc.fee_bps + self.dc.slippage_bps) / 10_000 * pos["entry"] / dist
        exit_px = pos["entry"] + side * (r + cost_r) * dist
        pnl = r * pos["qty"] * dist
        reason = {"tp": "TP", "sl": "SL", "expired": "TIME"}.get(sig.status, sig.status.upper())
        closed_ms = int(sig.closed_ms or now_ms)
        trade = {**{k: pos[k] for k in ("id", "symbol", "tf", "strategy", "mode", "side", "entry", "stop", "tp", "qty", "notional", "margin", "leverage", "risk_usd", "p", "e_usd", "score", "opened_ms")},
                 "exit": round(exit_px, 8), "pnl": round(pnl, 4), "result_r": round(r, 4), "status": sig.status, "reason": reason, "closed_ms": closed_ms,
                 "hold_min": round(max(0, closed_ms - pos["opened_ms"]) / 60_000, 1), "fees": round(cost_r * pos["qty"] * dist, 4)}
        st["closed"].append(trade)
        st["account"]["realized"] = round(st["account"]["realized"] + pnl, 6)
        combo = st["combos"].get(f"{pos['symbol']}|{pos['tf']}|{pos['strategy']}")
        if combo is not None:
            combo["live_n"] += 1
            combo["live_wins"] += 1 if r > 0 else 0
            combo["live_r"] = round(combo.get("live_r", 0.0) + r, 4)
            if combo["live_n"] >= self.dc.pause_min_trades and combo["live_wins"] / combo["live_n"] < self.dc.pause_win_rate:
                combo["paused_until_ms"] = now_ms + int(self.dc.pause_hours * 3_600_000)
                self.log.add("SYS", pos["symbol"], f"{pos['strategy']} {pos['tf']} paused {self.dc.pause_hours:.0f}h: live win rate {combo['live_wins']}/{combo['live_n']}", ts=now_ms)
        tag = {"TP": "TAKE", "SL": "STOP", "TIME": "EXPIRE"}.get(reason, "EXIT")
        self.log.add(tag, pos["symbol"], f"{pos['side']} {pos['tf']} {reason} {pnl:+.2f} USDT ({r:+.2f}R) after {trade['hold_min']:.0f} min", {"pnl": trade["pnl"], "r": trade["result_r"]}, ts=closed_ms)
        if self.dc.discord == "trades" and self.discord is not None:
            self._post_trade(trade)

    # ---- mark to market
    def _mark(self, st: dict[str, Any], now_ms: int) -> None:
        for pos in st["open"]:
            last = float(pos.get("last") or pos["entry"])
            side = 1 if pos["side"] == "LONG" else -1
            cost_frac = (self.dc.fee_bps + self.dc.slippage_bps) / 10_000
            pos["upnl"] = round(pos["qty"] * side * (last - pos["entry"]) - cost_frac * pos["entry"] * pos["qty"], 4)    # half the round-trip cost is already owed
        st["account"]["equity"] = round(self.equity(st), 4)

    # ---- entries
    def _entries_allowed(self, st: dict[str, Any], now_ms: int) -> str:
        a = st["account"]
        if st.get("paused"):
            return "desk paused by user"
        if a["halted"]:
            return a["halt_reason"] or "halted"
        if now_ms < a["halted_until_ms"]:
            return "daily loss limit reached (resumes at 00:00 UTC)"
        return ""

    def _enter(self, st: dict[str, Any], now_ms: int, data: dict, prices: dict, rep: dict[str, Any]) -> None:
        reason = self._entries_allowed(st, now_ms)
        by_id = {s.id: s for s in get_strategies(None)}
        cands: list[dict[str, Any]] = []
        seeds: dict[str, Any] = {}
        for sym in self.symbols:
            for tf in self.dc.timeframes:
                b = data.get((sym, tf))
                if b is None or len(b) < 80:
                    continue
                sk = f"{sym}|{tf}|{int(b.ts[-1])}"
                if sk in st["seen"]:
                    continue
                st["seen"][sk] = now_ms
                age = now_ms - b.closed_at_ms(len(b) - 1)
                fresh = 0 <= age <= self.dc.signal_age_frac * b.tf_ms
                longs = shorts = 0
                for key, combo in st["combos"].items():
                    csym, ctf, sid = key.split("|")
                    if csym != sym or ctf != tf:
                        continue
                    s = int(by_id[sid].fn(b)[-1])
                    if s == 0:
                        continue
                    longs, shorts = longs + (s > 0), shorts + (s < 0)
                    if not fresh:
                        self._skip(rep, "stale signal")
                        continue
                    c = self._candidate(st, key, combo, b, s, prices.get(sym), now_ms)
                    if c is None:
                        self._skip(rep, "price ran away")
                    else:
                        cands.append(c)
                tot = longs + shorts
                seeds[f"{sym}|{tf}"] = compute_seeds(b, (longs - shorts) / tot if tot else 0.0)
        if seeds:
            st["seeds"] = {**st.get("seeds", {}), **seeds}
        if not cands:
            return
        for c in cands:
            self.log.add("SEED", c["symbol"], f"{c['strategy']} {c['tf']} {c['side']} on a fresh candle ({c['mode']})", ts=now_ms)
        by_sym: dict[str, list[dict[str, Any]]] = {}
        for c in cands:
            by_sym.setdefault(c["symbol"], []).append(c)
        ranked: list[dict[str, Any]] = []
        for sym, lst in by_sym.items():
            lst.sort(key=lambda x: x["score"], reverse=True)
            opp = [x for x in lst if x["side"] != lst[0]["side"]]
            if opp and opp[0]["score"] > 0 and lst[0]["score"] < 1.25 * opp[0]["score"]:
                self._skip(rep, "seeds cancel (long vs short)")
                self.log.add("SKIP", sym, f"{lst[0]['side']} vs {opp[0]['side']} scores too close: seeds cancel", ts=now_ms)
                continue
            ranked.append(lst[0])
        ranked.sort(key=lambda x: x["score"], reverse=True)
        for c in ranked[:12]:
            self.log.add("RANK", c["symbol"], f"{c['strategy']} {c['tf']} {c['side']} p={c['p']:.2f} E=${c['e_usd']:+.2f} yield={c['score'] * 6000:.2f}%/h",
                         {"p": round(c["p"], 3), "e": round(c["e_usd"], 3), "score": round(c["score"], 5)}, ts=now_ms)
        for c in ranked:
            why = reason or self._why_not(st, c, now_ms)
            if why:
                self._skip(rep, why)
                self.log.add("SKIP", c["symbol"], f"{c['side']} {c['tf']}: {why}", ts=now_ms)
                continue
            self._open(st, c, now_ms, rep)

    def _skip(self, rep: dict[str, Any], why: str) -> None:
        rep["skipped"][why] = rep["skipped"].get(why, 0) + 1

    def _candidate(self, st: dict[str, Any], key: str, combo: dict[str, Any], b: Bars, s: int, live_px: float | None, now_ms: int) -> dict[str, Any] | None:
        sym, tf, sid = key.split("|")
        a_arr = ix.atr(b.h, b.l, b.c)
        atr = float(a_arr[-1])
        if not np.isfinite(atr) or atr <= 0:
            return None
        side_n = 1 if s > 0 else -1
        px = float(live_px) if live_px and live_px > 0 else float(b.c[-1])
        if (px - float(b.c[-1])) * side_n > self.dc.stale_atr * atr:
            return None
        dist = self.bt.atr_mult * atr
        stop, tp = px - side_n * dist, px + side_n * self.bt.rr * dist
        cost_r = 2 * (self.dc.fee_bps + self.dc.slippage_bps) / 10_000 * px / dist
        k = self.dc.prior_strength
        prior = shrink(combo["wins"], combo["n"], st["base"].get(tf, 0.4), k)
        p = shrink(combo["live_wins"], combo["live_n"], prior, k)
        e_r = expected_r(p, self.bt.rr, cost_r)
        risk_pct = self.dc.risk_pct if combo["mode"] == "strict" else self.dc.explore_risk_pct
        eq = max(1.0, self.equity(st))
        try:
            ps = an.position_size(eq, risk_pct, px, stop, tp, leverage=self.dc.max_leverage, fee_bps=self.dc.fee_bps, slippage_bps=self.dc.slippage_bps)
        except ValueError:
            return None
        e_usd = e_r * ps["qty"] * dist
        minutes = max(1.0, combo["hold_bars"] * _tf_minutes(tf))
        return {"key": key, "symbol": sym, "tf": tf, "strategy": sid, "mode": combo["mode"], "side": "LONG" if side_n > 0 else "SHORT", "entry": px, "stop": stop, "tp": tp,
                "atr": atr, "bar_ts": int(b.ts[-1]), "p": p, "e_r": e_r, "e_usd": e_usd, "qty": ps["qty"], "notional": ps["notional"], "margin": ps["margin"],
                "risk_usd": ps["risk_amount"], "minutes": minutes, "score": rank_score(e_usd, ps["margin"], minutes), "warnings": ps["warnings"],
                "paused_until_ms": combo.get("paused_until_ms", 0)}

    def _why_not(self, st: dict[str, Any], c: dict[str, Any], now_ms: int) -> str:
        if c["e_usd"] <= 0:
            return "negative expected value"
        if c["score"] < self.dc.min_score:
            return "score below minimum"
        if now_ms < c["paused_until_ms"]:
            return "combo paused after poor live results"
        if any("BEYOND" in w for w in c["warnings"]):
            return "stop beyond liquidation"
        if len(st["open"]) >= self.dc.max_open:
            return "max open positions"
        if any(p["symbol"] == c["symbol"] for p in st["open"]):
            return "already in this coin"
        return ""

    def _open(self, st: dict[str, Any], c: dict[str, Any], now_ms: int, rep: dict[str, Any]) -> None:
        eq = max(1.0, self.equity(st))
        free = eq * self.dc.max_margin_pct / 100 - self.margin_used(st)
        qty, margin = c["qty"], c["margin"]
        if margin > free:
            if free <= 0 or free / margin < 0.5:
                self._skip(rep, "margin cap")
                self.log.add("SKIP", c["symbol"], f"{c['side']} {c['tf']}: margin cap ({self.dc.max_margin_pct:.0f}% of equity)", ts=now_ms)
                return
            scale = free / margin
            qty, margin = qty * scale, free
        pos = {"id": st["next_id"], "symbol": c["symbol"], "tf": c["tf"], "strategy": c["strategy"], "mode": c["mode"], "side": c["side"], "entry": round(c["entry"], 8),
               "stop": round(c["stop"], 8), "tp": round(c["tp"], 8), "qty": qty, "notional": qty * c["entry"], "margin": margin, "leverage": self.dc.max_leverage,
               "risk_usd": c["risk_usd"] * qty / c["qty"], "atr": c["atr"], "bar_ts": c["bar_ts"], "opened_ms": now_ms, "p": round(c["p"], 4), "e_usd": round(c["e_usd"], 4),
               "score": round(c["score"], 6), "last": c["entry"], "upnl": 0.0}
        st["next_id"] += 1
        st["open"].append(pos)
        rep["opened"] += 1
        self.log.add("OPEN", c["symbol"], f"{c['side']} {c['tf']} {c['strategy']} @ {c['entry']:.6g} size ${pos['notional']:,.0f} margin ${margin:,.0f} ({c['mode']})",
                     {"stop": pos["stop"], "tp": pos["tp"], "risk": round(pos["risk_usd"], 2)}, ts=now_ms)
        self.log.add("FILL", c["symbol"], f"paper fill at mid, costs {self.dc.fee_bps + self.dc.slippage_bps:.0f} bps per side charged on exit", ts=now_ms)

    # ---- risk limits
    def _roll_day(self, st: dict[str, Any], now_ms: int) -> None:
        d = _utc_date(now_ms)
        if st["account"]["day"]["date"] != d:
            st["account"]["day"] = {"date": d, "start_equity": round(self.equity(st), 4)}
            st["account"]["halted_until_ms"] = 0

    def _limits(self, st: dict[str, Any], now_ms: int) -> None:
        a = st["account"]
        eq = self.equity(st)
        a["peak"] = max(a["peak"], eq)
        day_start = a["day"]["start_equity"]
        if eq - day_start <= -self.dc.daily_loss_pct / 100 * day_start and now_ms >= a["halted_until_ms"]:
            a["halted_until_ms"] = _next_midnight_ms(now_ms)
            self.log.add("HALT", "-", f"daily loss limit {self.dc.daily_loss_pct:.1f}% reached: no new entries until 00:00 UTC", ts=now_ms)
        if a["peak"] > 0 and (a["peak"] - eq) / a["peak"] * 100 >= self.dc.max_drawdown_pct and not a["halted"]:
            a["halted"], a["halt_reason"] = True, f"max drawdown {self.dc.max_drawdown_pct:.0f}% reached (press Resume after reviewing)"
            self.log.add("HALT", "-", a["halt_reason"], ts=now_ms)

    def _curve(self, st: dict[str, Any], now_ms: int) -> None:
        eq = round(self.equity(st), 2)
        c = st["curve"]
        if not c or c[-1][1] != eq or now_ms - c[-1][0] >= 300_000:
            c.append([now_ms, eq])

    # ---- Discord (quiet by default: one digest every few hours)
    def _post_trade(self, t: dict[str, Any]) -> None:
        try:
            self.discord.post({"title": f"{'✅' if t['pnl'] > 0 else '🔻'} Desk {t['reason']} {t['symbol']} {t['side']} {t['pnl']:+.2f} USDT",
                               "color": 0x10B981 if t["pnl"] > 0 else 0xF43F5E, "description": f"{t['tf']} · {t['strategy']} · {t['result_r']:+.2f}R · {t['hold_min']:.0f} min · {t['mode']} (paper)"})
        except Exception:  # noqa: BLE001
            pass

    def _digest(self, st: dict[str, Any], now_ms: int) -> None:
        if self.dc.discord != "digest" or self.discord is None or now_ms - st["last_digest_ms"] < self.dc.digest_hours * 3_600_000:
            return
        st["last_digest_ms"] = now_ms
        k = build_view(st, self.dc, [], now_ms)
        a, kp = k["account"], k["kpis"]
        try:
            self.discord.post({"title": f"📊 Auto Desk digest: equity ${a['equity']:,.2f} ({a['pnl_total']:+,.2f})", "color": 0x10B981 if a["pnl_total"] >= 0 else 0xF43F5E,
                               "description": f"Trades **{kp['trades']}** · win rate **{(kp['win_rate'] or 0) * 100:.0f}%** · open **{len(st['open'])}** · today **{a['today_pnl']:+.2f}**\n"
                                              f"Longs {kp['longs']['pnl']:+.2f} · Shorts {kp['shorts']['pnl']:+.2f}\n_Paper trading, not advice._"})
        except Exception:  # noqa: BLE001
            pass


# --------------------------------------------------------------------------- dashboard view (pure: state in, JSON out)
def _split(rows: list[dict[str, Any]]) -> dict[str, Any]:
    n = len(rows)
    w = sum(1 for r in rows if r["pnl"] > 0)
    return {"n": n, "wins": w, "win_rate": round(w / n, 4) if n else None, "pnl": round(sum(r["pnl"] for r in rows), 2)}


def _group(rows: list[dict[str, Any]], key: str) -> list[dict[str, Any]]:
    acc: dict[str, list[dict[str, Any]]] = {}
    for r in rows:
        acc.setdefault(str(r.get(key)), []).append(r)
    out = [{key: k, **_split(v), "avg_r": round(float(np.mean([x["result_r"] for x in v])), 3)} for k, v in acc.items()]
    return sorted(out, key=lambda x: x["pnl"], reverse=True)


def build_view(st: dict[str, Any], dc: DeskConfig, log_tail: list[dict[str, Any]], now_ms: int, log_lines: int = 0) -> dict[str, Any]:
    a = st["account"]
    closed = st["closed"]
    unreal = round(sum(float(p.get("upnl", 0.0)) for p in st["open"]), 2)
    eq = round(a["start_equity"] + a["realized"] + unreal, 2)
    today = _utc_date(now_ms)
    today_rows = [t for t in closed if _utc_date(t["closed_ms"]) == today]
    day_start = a["day"]["start_equity"]
    peak = max(a["peak"], eq)
    wins = [t for t in closed if t["pnl"] > 0]
    losses = [t for t in closed if t["pnl"] < 0]
    gp, gl = sum(t["pnl"] for t in wins), -sum(t["pnl"] for t in losses)
    n = len(closed)
    lo, hi = an.wilson_interval(len(wins), n)
    streak = 0
    for t in reversed(closed):
        s = 1 if t["pnl"] > 0 else -1 if t["pnl"] < 0 else 0
        if s == 0 or (streak and (s > 0) != (streak > 0)):
            break
        streak += s
    cost_r = float(np.mean([t["fees"] / max(1e-9, t["risk_usd"]) for t in closed])) if closed else 0.08
    be = an.breakeven_win_rate(2.0, cost_r)
    age_s = (now_ms - st["last_tick_ms"]) / 1000 if st["last_tick_ms"] else None
    if a["halted"] or now_ms < a["halted_until_ms"]:
        state = "HALTED"
    elif st.get("paused"):
        state = "PAUSED"
    elif age_s is None or age_s > max(180, 3 * dc.tick_seconds):
        state = "STALE" if age_s is not None else "IDLE"
    else:
        state = "RUNNING"
    curve = st["curve"]
    if len(curve) > 600:
        step = math.ceil(len(curve) / 600)
        curve = curve[::step] + ([curve[-1]] if curve[-1] != curve[::step][-1] else [])
    margin = sum(float(p["margin"]) for p in st["open"])
    open_rows = []
    for p in st["open"]:
        span = abs(p["tp"] - p["stop"]) or 1.0
        pos_pct = (p["last"] - p["stop"]) / span if p["side"] == "LONG" else (p["stop"] - p["last"]) / span
        hold_min = min(dc.hold_bars, max(2, dc.max_hold_minutes // _tf_minutes(p["tf"]))) * _tf_minutes(p["tf"])
        open_rows.append({**{k: p[k] for k in ("id", "symbol", "tf", "strategy", "mode", "side", "entry", "stop", "tp", "qty", "notional", "margin", "p", "e_usd", "score", "opened_ms", "upnl", "last")},
                          "progress": round(max(0.0, min(1.0, pos_pct)), 3), "expires_ms": p["opened_ms"] + int(hold_min * 60_000)})
    verdict = an._summarise([{"result_r": t["result_r"]} for t in closed], be, "break-even")
    return {
        "version": 1, "generated_ms": now_ms, "config": {"mode": dc.mode, "timeframes": list(dc.timeframes), "max_leverage": dc.max_leverage, "max_open": dc.max_open, "risk_pct": dc.risk_pct,
                                                          "explore_risk_pct": dc.explore_risk_pct, "daily_loss_pct": dc.daily_loss_pct, "max_drawdown_pct": dc.max_drawdown_pct, "max_margin_pct": dc.max_margin_pct,
                                                          "fee_bps": dc.fee_bps, "slippage_bps": dc.slippage_bps, "tick_seconds": dc.tick_seconds, "hold_bars": dc.hold_bars, "max_hold_minutes": dc.max_hold_minutes},
        "status": {"state": state, "last_tick_ms": st["last_tick_ms"], "age_s": round(age_s, 1) if age_s is not None else None, "ticks": st["ticks"], "halt_reason": a["halt_reason"],
                   "halted_until_ms": a["halted_until_ms"], "ranked_ms": st["ranked_ms"], "combos": len(st["combos"]), "strict": sum(1 for v in st["combos"].values() if v["mode"] == "strict"),
                   "tested": st.get("tested", 0), "errors": st.get("errors", []), "log_lines": log_lines},
        "account": {"start": a["start_equity"], "equity": eq, "realized": round(a["realized"], 2), "unrealized": unreal, "pnl_total": round(eq - a["start_equity"], 2),
                    "pnl_pct": round((eq / a["start_equity"] - 1) * 100, 2), "multiple": round(eq / a["start_equity"], 3), "today_pnl": round(eq - day_start, 2),
                    "today_pct": round((eq / day_start - 1) * 100, 2) if day_start else 0.0, "peak": round(peak, 2), "drawdown_pct": round((peak - eq) / peak * 100, 2) if peak else 0.0,
                    "margin_used": round(margin, 2), "margin_pct": round(margin / eq * 100, 1) if eq else 0.0},
        "kpis": {"trades": n, "wins": len(wins), "losses": len(losses), "win_rate": round(len(wins) / n, 4) if n else None, "ci_low": round(lo, 4), "ci_high": round(hi, 4),
                 "profit_factor": round(gp / gl, 3) if gl > 0 else None, "expectancy_r": round(float(np.mean([t["result_r"] for t in closed])), 3) if n else 0.0,
                 "avg_hold_min": round(float(np.mean([t["hold_min"] for t in closed])), 1) if n else None, "avg_win": round(gp / len(wins), 2) if wins else 0.0,
                 "avg_loss": round(-gl / len(losses), 2) if losses else 0.0, "best": round(max((t["pnl"] for t in closed), default=0.0), 2), "worst": round(min((t["pnl"] for t in closed), default=0.0), 2),
                 "streak": streak, "longs": _split([t for t in closed if t["side"] == "LONG"]), "shorts": _split([t for t in closed if t["side"] == "SHORT"]),
                 "today": _split(today_rows), "today_longs": _split([t for t in today_rows if t["side"] == "LONG"]), "today_shorts": _split([t for t in today_rows if t["side"] == "SHORT"]),
                 "breakeven_win_rate": round(be, 4), "min_sample": an.MIN_SAMPLE},
        "verdict": verdict, "by_symbol": _group(closed, "symbol"), "by_tf": _group(closed, "tf"), "by_strategy": _group(closed, "strategy"), "by_mode": _group(closed, "mode"),
        "open": open_rows, "closed": list(reversed(closed[-120:])), "curve": curve, "log": log_tail, "board": st["board"][:30], "seeds": dict(st.get("seeds", {})),
        "notes": ["Paper trading on simulated fills: costs of %.0f bps per side are charged, funding and real-world slippage spikes are not." % (dc.fee_bps + dc.slippage_bps),
                  "'explore' trades use unvalidated combos at a quarter of the risk so their live results can prove or disprove them.",
                  "Fewer than %d closed trades is not evidence of an edge in either direction." % an.MIN_SAMPLE],
    }


# --------------------------------------------------------------------------- replay (tests, demo, and `unified desk replay`)
class ReplayFeed:
    """Serves candles as they would have looked at `now_ms`, so the whole desk can be replayed on history."""

    def __init__(self, series: dict[tuple[str, str], Bars]):
        self.series, self.now_ms, self.errors = series, 0, []
        self.active = type("P", (), {"name": "replay"})()

    def candles(self, symbol: str, tf: str, limit: int) -> Bars:
        b = self.series[(symbol, tf)]
        k = int(np.searchsorted(b.ts + TF_SECONDS[tf] * 1000, self.now_ms, side="right"))      # candles closed by now
        if k < 1:
            raise KeyError("no closed candles yet")
        lo = max(0, k - limit)
        return Bars(b.symbol, b.tf, b.ts[lo:k], b.o[lo:k], b.h[lo:k], b.l[lo:k], b.c[lo:k], b.v[lo:k])

    def fetch_all(self, symbols: list[str], tfs: list[str], limit: int) -> dict[tuple[str, str], Bars]:
        out = {}
        for s in symbols:
            for tf in tfs:
                try:
                    out[(s, tf)] = self.candles(s, tf, limit)
                except KeyError:
                    continue
        return out

    def prices(self, symbols: list[str]) -> dict[str, float]:
        out = {}
        for s in symbols:
            for tf in ("1m", "5m", "15m"):
                if (s, tf) in self.series:
                    try:
                        out[s] = float(self.candles(s, tf, 2).c[-1])
                        break
                    except KeyError:
                        continue
        return out


# --------------------------------------------------------------------------- demo (synthetic replay, never mixed with real state)
_DEMO_CACHE: dict[str, Any] = {}


def seed_demo(cfg: Any, store: Store) -> None:
    """Fill an (isolated) demo store with a desk that really traded two synthetic days. Memoised per process."""
    if store.read(STATE_FILE, None):
        return
    if "state" not in _DEMO_CACHE:
        from .synth import coherent_market

        syms = ["BTCUSDT", "ETHUSDT", "SOLUSDT", "XRPUSDT", "DOGEUSDT", "LINKUSDT"]
        cfg2 = dataclasses.replace(cfg, raw={**cfg.raw, "desk": {**(cfg.raw.get("desk", {}) or {}), "symbols": syms, "discord": "off", "mode": "explore", "max_open": 5}})
        series, end = coherent_market(syms, days=45, seed0=3)
        feed = ReplayFeed(series)
        with tempfile.TemporaryDirectory() as tmp:
            dsk = Desk(cfg2, Store(Path(tmp)), feed, None)
            t = end - 2 * 24 * 3_600_000
            while t <= end:
                feed.now_ms = t
                dsk.tick(now_ms=t)
                t += 10 * 60_000
            st = dsk.load()
            shift = int(time.time() * 1000) - end                    # make the replay look like "just now"
            st["synthetic"], st["last_tick_ms"] = True, int(time.time() * 1000)
            for tr in st["closed"]:
                tr["opened_ms"] += shift
                tr["closed_ms"] += shift
            for p in st["open"]:
                p["opened_ms"] += shift
            st["curve"] = [[t_ + shift, e] for t_, e in st["curve"]]
            st["account"]["day"]["date"] = _utc_date(int(time.time() * 1000))
            st["account"]["day"]["start_equity"] = st["curve"][max(0, len(st["curve"]) - 144)][1]
            log_rows = [dict(x, ts=x["ts"] + shift) for x in reversed(dsk.log.tail(400))]
        _DEMO_CACHE["state"], _DEMO_CACHE["log"] = st, log_rows
    store.write(STATE_FILE, _DEMO_CACHE["state"])
    lp = store.path(LOG_FILE)
    lp.parent.mkdir(parents=True, exist_ok=True)
    lp.write_text("".join(json.dumps(x, separators=(",", ":"), default=float) + "\n" for x in _DEMO_CACHE["log"]), encoding="utf-8")
