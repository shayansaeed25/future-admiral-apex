"""Scan pipeline: data -> (re)rank -> track open signals -> confluence scoring -> Discord -> demo orders."""
from __future__ import annotations

import logging
import time
from collections import Counter
from datetime import datetime, timezone
from typing import Callable

import numpy as np

from . import indicators as ix
from . import ranking
from .backtest import BacktestParams
from .config import Settings
from .data import Feed
from .executor import BinanceDemo, ExecutionError, BinanceError
from .models import Bars, Signal
from .notify import Discord
from .state import Store
from .strategies import STRATEGIES, get as get_strategies

log = logging.getLogger("unified.engine")


class Engine:
    def __init__(self, cfg: Settings, store: Store, feed: Feed, discord: Discord,
                 executor: BinanceDemo | None = None, now_fn: Callable[[], datetime] | None = None):
        self.cfg, self.store, self.feed, self.discord, self.executor = cfg, store, feed, discord, executor
        self.now_fn = now_fn or (lambda: datetime.now(timezone.utc))

    def _rank(self, data: dict[tuple[str, str], Bars], now: datetime) -> dict:
        strategies = get_strategies(self.cfg.universe.get("strategies") or None)
        cards = [ranking.evaluate(b, s, self.cfg.backtest, self.cfg.gates)
                 for b in data.values() for s in strategies if len(b) >= s.warmup + 100]
        key = ranking.params_hash(self.cfg.backtest, self.cfg.gates, [s.id for s in strategies], self.cfg.timeframes)
        return ranking.build_leaderboard(cards, self.cfg.gates, key, now)

    def _board(self, data, now, force: bool) -> tuple[dict, bool]:
        board = self.store.read("leaderboard.json", None)
        strategies = get_strategies(self.cfg.universe.get("strategies") or None)
        key = ranking.params_hash(self.cfg.backtest, self.cfg.gates, [s.id for s in strategies], self.cfg.timeframes)
        stale = True
        if board and board.get("params_hash") == key:
            age_h = (now - datetime.fromisoformat(board["generated_at"])).total_seconds() / 3600
            stale = age_h >= float(self.cfg.live.get("rank_ttl_hours", 12))
        if force or stale or board is None:
            board = self._rank(data, now)
            self.store.write("leaderboard.json", board)
            return board, True
        return board, False

    def _resolve(self, s: Signal, bars: Bars) -> bool:
        if s.risk <= 0 or not np.isfinite(s.risk):
            s.status, s.result_r = "expired", 0.0
            s.closed_ms = int(bars.closed_at_ms(len(bars) - 1)) if len(bars) else s.created_ms
            return True
        p: BacktestParams = self.cfg.backtest
        cost = 2.0 * (p.fee_bps + p.slippage_bps) / 10_000.0 * s.entry / s.risk
        side = 1 if s.side == "LONG" else -1
        if s.bar_ts and s.bar_ts > 0:
            idx = np.nonzero((bars.ts > s.bar_ts) & ((bars.ts + bars.tf_ms) > s.created_ms))[0]
        else:
            idx = np.nonzero((bars.ts + bars.tf_ms) > s.created_ms)[0]
        expiry = int(self.cfg.live.get("signal_expiry_bars", 48))
        for count, j in enumerate(idx, start=1):
            lo, hi = bars.l[j], bars.h[j]
            hit_sl = lo <= s.stop if side == 1 else hi >= s.stop
            hit_tp = hi >= s.tp if side == 1 else lo <= s.tp
            if hit_sl:
                s.status, s.result_r = "sl", -1.0 - cost
            elif hit_tp:
                s.status, s.result_r = "tp", abs(s.tp - s.entry) / s.risk - cost
            elif count >= expiry:
                s.status, s.result_r = "expired", side * (bars.c[j] - s.entry) / s.risk - cost
            else:
                continue
            s.closed_ms = int(bars.closed_at_ms(j))
            return True
        return False

    def _track(self, book: dict, data: dict, errors: list[str]) -> list[Signal]:
        closed: list[Signal] = []
        still = []
        known = {f for f in Signal.__dataclass_fields__}
        for raw in book["open"]:
            s = Signal(**{k: v for k, v in raw.items() if k in known})
            bars = data.get((s.symbol, s.tf))
            if bars is None:
                try:
                    bars = self.feed.candles(s.symbol, s.tf, 200)
                except Exception as exc:  # noqa: BLE001
                    errors.append(f"tracker {s.symbol}: {exc}")
                    still.append(raw)
                    continue
            if self._resolve(s, bars):
                closed.append(s)
                book["history"].append(s.to_dict())
            else:
                still.append(raw)
        book["open"] = still
        book["history"] = book["history"][-400:]
        return closed

    def _live_stats(self, history: list[dict]) -> dict:
        stats: dict[str, dict] = {}
        for h in history:
            if h.get("status") not in ("tp", "sl", "expired") or h.get("result_r") is None:
                continue
            k = f"{h['symbol']}|{h['tf']}|{h['strategy']}"
            a = stats.setdefault(k, {"n": 0, "wins": 0, "r": 0.0})
            a["n"] += 1
            a["wins"] += int(h["result_r"] > 0)
            a["r"] += h["result_r"]
        return stats

    def _paused(self, live: dict, key: str) -> bool:
        a = live.get(key)
        live_cfg = self.cfg.live
        return bool(a and a["n"] >= int(live_cfg.get("live_gate_min_trades", 8))
                    and a["wins"] / a["n"] < float(live_cfg.get("live_gate_min_win_rate", 0.30)))

    def _confluence_score(self, bars: Bars, side_n: int, allp: dict, data: dict[tuple[str, str], Bars], btc_bias: int) -> int:
        i = len(bars) - 1
        pts = 35
        if allp.get("wilson", 0) >= 0.45:
            pts += 10
        elif allp.get("wilson", 0) >= 0.38:
            pts += 6
        if allp.get("pf", 0) >= 1.5:
            pts += 10
        elif allp.get("pf", 0) >= 1.25:
            pts += 5
        e20, e50 = ix.ema(bars.c, 20)[i], ix.ema(bars.c, 50)[i]
        if np.isfinite(e20) and np.isfinite(e50):
            if (side_n == 1 and bars.c[i] > e20 > e50) or (side_n == -1 and bars.c[i] < e20 < e50):
                pts += 12
            elif (side_n == 1 and bars.c[i] < e50) or (side_n == -1 and bars.c[i] > e50):
                pts -= 6
        htf = data.get((bars.symbol, "4h"))
        if htf is not None and len(htf) >= 55:
            he20, he50 = ix.ema(htf.c, 20)[-1], ix.ema(htf.c, 50)[-1]
            if np.isfinite(he20) and np.isfinite(he50):
                if (side_n == 1 and htf.c[-1] > he20 > he50) or (side_n == -1 and htf.c[-1] < he20 < he50):
                    pts += 12
                elif (side_n == 1 and htf.c[-1] < he50) or (side_n == -1 and htf.c[-1] > he50):
                    pts -= 8
        if len(bars) > 22:
            vavg = float(np.mean(bars.v[-21:-1]))
            if vavg > 0:
                vr = float(bars.v[i] / vavg)
                if 1.15 <= vr <= 4.2:
                    pts += 10
                elif vr > 4.5:
                    pts -= 8
        r = ix.rsi(bars.c, 14)[i]
        if np.isfinite(r):
            if (side_n == 1 and 40 <= r <= 68) or (side_n == -1 and 32 <= r <= 60):
                pts += 6
            elif (side_n == 1 and r >= 76) or (side_n == -1 and r <= 24):
                pts -= 8
        if btc_bias != 0:
            pts += 5 if btc_bias == side_n else -5
        return int(max(0, min(100, pts)))

    def run(self, force_rank: bool = False, dry_run: bool = False) -> dict:
        t0 = time.time()
        now = self.now_fn()
        now_ms = int(now.timestamp() * 1000)
        errors: list[str] = []
        skipped: Counter = Counter()
        live_cfg = self.cfg.live
        with self.store.lock():
            symbols = self.feed.universe(int(self.cfg.universe["top_n"]))
            data = self.feed.fetch_all(symbols, self.cfg.timeframes, int(self.cfg.universe["history_bars"]))
            errors.extend(self.feed.errors[:5])
            run = {"at": now.isoformat(), "symbols": len(symbols), "timeframes": self.cfg.timeframes,
                   "provider": self.feed.active.name, "signals": 0, "orders": 0, "status": "ok"}
            if not data:
                run.update(status="error", errors=errors or ["no market data"], open_signals=0, active_combos=0, tested=0)
                self._finish(run, dry_run)
                return run

            board, reranked = self._board(data, now, force_rank)
            book = self.store.read("signals.json", {"open": [], "history": [], "seen": {}})
            book["seen"] = {k: v for k, v in book.get("seen", {}).items() if now_ms - v < 3 * 86_400_000}

            closed = self._track(book, data, errors)
            live = self._live_stats(book["history"])
            self.store.write("live_stats.json", live)
            if not dry_run:
                for s in closed:
                    self.discord.result(s)
            if reranked and not dry_run:
                self.discord.leaderboard(board, live)

            btc_bias = 0
            btc_b = data.get(("BTCUSDT", "4h")) or data.get(("BTCUSDT", "1h"))
            if btc_b is not None and len(btc_b) >= 55:
                be20, be50 = ix.ema(btc_b.c, 20)[-1], ix.ema(btc_b.c, 50)[-1]
                if np.isfinite(be20) and np.isfinite(be50):
                    btc_bias = 1 if (btc_b.c[-1] > be20 > be50) else (-1 if (btc_b.c[-1] < be20 < be50) else 0)

            prices = self.feed.prices(sorted({c["symbol"] for c in board["selected"]}))
            new: list[Signal] = []
            open_syms = {r["symbol"] for r in book["open"]}
            sides = Counter(r["side"] for r in book["open"])
            history_recent: dict[str, int] = {}
            for h in book["history"]:
                sym_h = h.get("symbol")
                ts_h = int(h.get("created_ms") or 0)
                if sym_h and ts_h > history_recent.get(sym_h, 0):
                    history_recent[sym_h] = ts_h

            for c in board["selected"]:
                if len(new) >= int(live_cfg.get("max_signals_per_run", 3)):
                    skipped["run cap"] += 1
                    break
                bars = data.get((c["symbol"], c["tf"]))
                if bars is None:
                    skipped["no data"] += 1
                    continue
                strat = STRATEGIES[c["strategy"]]
                sig_arr = strat.fn(bars)
                i = len(bars) - 1
                side_n = int(sig_arr[i])
                if side_n == 0:
                    continue
                if (now_ms - bars.closed_at_ms(i)) / 60_000 > float(live_cfg.get("signal_max_age_minutes", 90)):
                    skipped["stale bar"] += 1
                    continue
                side = "LONG" if side_n == 1 else "SHORT"
                key = f"{c['symbol']}|{c['tf']}|{c['strategy']}|{side}|{int(bars.ts[i])}"
                if key in book["seen"]:
                    continue
                if self._paused(live, f"{c['symbol']}|{c['tf']}|{c['strategy']}"):
                    skipped["paused (live results)"] += 1
                    continue
                if c["symbol"] in open_syms or any(n.symbol == c["symbol"] for n in new):
                    skipped["symbol already open"] += 1
                    continue
                cool = float(live_cfg.get("symbol_cooldown_hours", 6)) * 3_600_000
                if now_ms - history_recent.get(c["symbol"], 0) < cool:
                    skipped["cooldown"] += 1
                    continue
                if len(book["open"]) + len(new) >= int(live_cfg.get("max_open_signals", 6)):
                    skipped["max open"] += 1
                    continue
                if sides[side] + sum(n.side == side for n in new) >= int(live_cfg.get("max_same_side", 4)):
                    skipped["same-side cap"] += 1
                    continue
                a = float(ix.atr(bars.h, bars.l, bars.c)[i])
                if not np.isfinite(a) or a <= 0:
                    skipped["invalid atr"] += 1
                    continue
                price = float(prices.get(c["symbol"], bars.c[i]))
                if not np.isfinite(price) or price <= 0:
                    skipped["invalid price"] += 1
                    continue
                if (price - bars.c[i]) * side_n > float(live_cfg.get("stale_atr", 0.5)) * a:
                    skipped["price ran away"] += 1
                    continue
                risk = self.cfg.backtest.atr_mult * a
                stop = price - side_n * risk
                tp = price + side_n * self.cfg.backtest.rr * risk
                tp1 = price + side_n * min(1.2, self.cfg.backtest.rr * 0.6) * risk
                if stop <= 0 or tp <= 0 or (side_n == 1 and not (stop < price < tp)) or (side_n == -1 and not (tp < price < stop)):
                    skipped["invalid levels"] += 1
                    continue
                allp = c["all"]
                conf = self._confluence_score(bars, side_n, allp, data, btc_bias)
                grade = "A+" if (conf >= 78 and allp["wilson"] >= 0.45 and allp["pf"] >= 1.5) else (
                    "A" if (allp["wilson"] >= 0.45 and allp["pf"] >= 1.5) else "B"
                )
                new.append(Signal(
                    key=key, symbol=c["symbol"], tf=c["tf"], strategy=c["strategy"], origin=c["origin"], side=side,
                    entry=price, stop=stop, tp=tp, tp1=tp1, confluence=conf,
                    atr=a, bar_ts=int(bars.ts[i]), grade=grade, win_rate=allp["win_rate"], wilson=allp["wilson"],
                    profit_factor=allp["pf"], trades=allp["n"], created_ms=now_ms))

            orders = 0
            equity_ok, equity, held = self._account_guard(now, errors) if (self.executor and self.cfg.execute) else (False, 0.0, 0)
            for s in new:
                note = ""
                if self.executor and self.cfg.execute and not dry_run:
                    ex = self.cfg.execution
                    if not equity_ok:
                        note = "Not executed: daily loss limit reached or account unreadable."
                    elif held + orders >= int(ex.get("max_open_positions", 4)):
                        note = "Not executed: max open demo positions reached."
                    else:
                        try:
                            info = self.executor.place_bracket(
                                s, equity=equity, risk_pct=float(ex["risk_per_trade"]), max_lev=int(ex["max_leverage"]),
                                max_notional=float(ex["max_notional_usdt"]), margin_type=str(ex.get("margin_type", "ISOLATED")))
                            s.executed, s.order_info = True, info
                            orders += 1
                            note = (f"✅ {info['qty']} @ {info['fill']} · {info['leverage']}x · risk ${info['risk_usdt']}"
                                    + ("" if info["stop_verified"] is not False else " · ⚠️ stop not confirmed"))
                        except (ExecutionError, BinanceError) as exc:
                            note = f"Not executed: {exc}"
                            errors.append(f"{s.symbol}: {exc}")
                book["open"].append(s.to_dict())
                book["seen"][s.key] = now_ms
                if not dry_run:
                    self.discord.signal(s, note)

            run.update(signals=len(new), orders=orders, open_signals=len(book["open"]), active_combos=len(board["selected"]),
                       tested=board["tested"], skipped=dict(skipped), errors=errors[:5], reranked=reranked,
                       seconds=round(time.time() - t0, 1), new=[s.to_dict() for s in new])
            if not dry_run:
                self.store.write("signals.json", book)
            self._finish(run, dry_run)
        return run

    def _account_guard(self, now: datetime, errors: list[str]) -> tuple[bool, float, int]:
        try:
            equity = self.executor.equity()
            held = len(self.executor.positions())
        except (BinanceError, ExecutionError) as exc:
            errors.append(f"account: {exc}")
            return False, 0.0, 0
        acct = self.store.read("account.json", {})
        day = now.strftime("%Y-%m-%d")
        if acct.get("day") != day:
            acct = {"day": day, "start_equity": equity}
            self.store.write("account.json", acct)
        limit = float(self.cfg.execution.get("daily_loss_pct", 0.03))
        ok = equity >= acct["start_equity"] * (1 - limit)
        return ok, equity, held

    def _finish(self, run: dict, dry_run: bool) -> None:
        lite = {k: v for k, v in run.items() if k != "new"}
        if not dry_run:
            runs = self.store.read("runs.json", [])
            runs.append(lite)
            self.store.write("runs.json", runs[-200:])
            mode = str(self.cfg.live.get("heartbeat", "always"))
            if mode == "always" or (mode == "signals" and run.get("signals")) or run.get("status") == "error":
                self.discord.heartbeat(run)
