import tempfile
import unittest
from pathlib import Path
from unittest import mock

import numpy as np

from tests import _helpers  # noqa: F401
from tests._desk_helpers import H, market
from unified import config as C
from unified import desk
from unified.models import Bars
from unified.state import Store
from unified.strategies import Strategy
from unified.synth import make_bars

ROOT = Path(__file__).resolve().parents[1]
SYMS = ["AAAUSDT", "BBBUSDT", "CCCUSDT"]


def make_cfg(**over):
    cfg = C.load(ROOT / "config" / "config.toml", env={"STATE_DIR": tempfile.mkdtemp()})
    cfg.raw["desk"] = {**cfg.raw.get("desk", {}), "symbols": SYMS, "discord": "off", **over}
    return cfg


def make_desk(feed=None, **over):
    return desk.Desk(make_cfg(**over), Store(Path(tempfile.mkdtemp())), feed, None)


def pos(sym="AAAUSDT", side="LONG", entry=100.0, stop=98.5, tp=103.0, qty=10.0, opened=1_000_000, tf="15m", mode="strict"):
    d = abs(entry - stop)
    return {"id": 1, "symbol": sym, "tf": tf, "strategy": "ema_cross", "mode": mode, "side": side, "entry": entry, "stop": stop, "tp": tp, "qty": qty, "notional": qty * entry,
            "margin": qty * entry / 5, "leverage": 5, "risk_usd": qty * d * 1.1, "atr": d / 1.5, "bar_ts": opened - 900_000, "opened_ms": opened, "p": .5, "e_usd": 1.0, "score": .0001,
            "last": entry, "upnl": 0.0}


class FixedFeed:
    def __init__(self, bars=None):
        self.bars, self.errors = bars or {}, []

    def candles(self, s, tf, limit):
        if (s, tf) not in self.bars:
            raise KeyError("none")
        return self.bars[(s, tf)]

    def fetch_all(self, symbols, tfs, limit):
        return {(s, t): self.bars[(s, t)] for s in symbols for t in tfs if (s, t) in self.bars}

    def prices(self, symbols):
        return {}


def one_min(ts0, n, path):
    ts = ts0 + 60_000 * np.arange(n, dtype=np.int64)
    c = np.array([p[2] for p in path], dtype=float)
    o = np.r_[c[0], c[:-1]]
    return Bars("AAAUSDT", "1m", ts, o, np.array([p[0] for p in path], dtype=float), np.array([p[1] for p in path], dtype=float), c, np.ones(n))


class Maths(unittest.TestCase):
    def test_shrink(self):
        self.assertAlmostEqual(desk.shrink(0, 0, 0.4, 20), 0.4)
        self.assertAlmostEqual(desk.shrink(7, 10, 0.5, 20), (7 + 10) / 30)         # 70 % observed, k=20, 50 % prior -> 56.7 %
        self.assertAlmostEqual(desk.shrink(700, 1000, 0.5, 20), 0.6961, places=3)
        self.assertAlmostEqual(desk.shrink(10, 10, 0.5, 0), 1.0)

    def test_expected_r_and_score(self):
        self.assertAlmostEqual(desk.expected_r(0.5, 2.0, 0.1), 0.4)
        self.assertLess(desk.expected_r(0.34, 2.0, 0.1), 0)
        self.assertGreater(desk.rank_score(2.0, 50, 10), desk.rank_score(2.0, 50, 100))       # capital freed sooner ranks higher
        self.assertGreater(desk.rank_score(2.0, 25, 30), desk.rank_score(2.0, 50, 30))

    def test_seeds_bounded_and_safe_on_short_data(self):
        b = make_bars("AAAUSDT", "15m", 300, seed=3)
        s = desk.compute_seeds(b, 0.5)
        self.assertTrue(all(-1.0 <= v <= 1.0 for v in s.values()))
        self.assertEqual(desk.compute_seeds(b.head(20), 0.0)["momentum"], 0.0)

    def test_config_is_clamped(self):
        dc = desk.DeskConfig.from_settings(make_cfg(risk_pct=99, max_leverage=-4, timeframes=["1d", "7m"], mode="yolo", discord="spam", start_equity="x"))
        self.assertEqual((dc.risk_pct, dc.max_leverage, dc.mode, dc.discord, dc.start_equity), (3.0, 1.0, "explore", "digest", 1000.0))
        self.assertEqual(dc.timeframes, ("5m", "15m", "30m", "1h"))

    def test_desk_never_uses_the_backtesters_partial_take_profit(self):
        cfg = make_cfg()
        cfg = __import__("dataclasses").replace(cfg, backtest=__import__("dataclasses").replace(cfg.backtest, partial_tp_r=1.0))
        self.assertEqual(desk.Desk(cfg, Store(Path(tempfile.mkdtemp())), None).bt_for("15m").partial_tp_r, 0.0)

    def test_intraday_hold_cap(self):
        d = make_desk(None)
        self.assertEqual((d.hold_for("5m"), d.hold_for("15m"), d.hold_for("30m"), d.hold_for("1h")), (24, 24, 16, 8))
        self.assertEqual(d.bt_for("1h").max_hold_bars, 8)                              # the backtest uses the very same time stop


class Accounting(unittest.TestCase):
    def run_manage(self, p, path):
        d = make_desk(FixedFeed({("AAAUSDT", "1m"): one_min(p["opened_ms"], len(path), path)}))
        st = d.load(p["opened_ms"])
        st["open"] = [p]
        rep = {"opened": 0, "closed": 0, "skipped": {}, "errors": []}
        d._manage(st, p["opened_ms"] + 60_000 * len(path), {}, {}, rep)
        d._mark(st, 0)
        return d, st, rep

    def test_take_profit_long_pays_rr_minus_costs(self):
        p = pos()
        d, st, rep = self.run_manage(p, [(100.2, 99.8, 100.0)] * 3 + [(103.4, 100.0, 103.0)] + [(103, 102, 102.5)] * 3)
        self.assertEqual(rep["closed"], 1)
        t = st["closed"][0]
        cost_r = 2 * 6 / 10_000 * 100 / 1.5
        self.assertEqual((t["reason"], t["status"]), ("TP", "tp"))
        self.assertAlmostEqual(t["pnl"], (2.0 - cost_r) * 10 * 1.5, places=3)
        self.assertAlmostEqual(st["account"]["realized"], t["pnl"], places=3)
        self.assertAlmostEqual(d.equity(st), 1000 + t["pnl"], places=3)
        self.assertEqual(st["open"], [])

    def test_stop_loss_costs_about_the_risk_budget(self):
        p = pos()
        _, st, _ = self.run_manage(p, [(100.2, 99.8, 100.0), (100.0, 98.0, 98.2)] + [(99, 98, 98.5)] * 3)
        t = st["closed"][0]
        self.assertEqual(t["reason"], "SL")
        self.assertAlmostEqual(t["pnl"], -p["risk_usd"] / 1.1 * (1 + 2 * 6 / 10_000 * 100 / 1.5), places=2)
        self.assertAlmostEqual(t["exit"], 98.5, places=1)

    def test_short_side_and_time_stop(self):
        p = pos(side="SHORT", entry=100.0, stop=101.5, tp=97.0)
        _, st, _ = self.run_manage(p, [(100.3, 99.6, 99.9), (99.9, 96.5, 97.2)] + [(98, 97, 97.5)] * 3)
        self.assertEqual(st["closed"][0]["reason"], "TP")
        self.assertGreater(st["closed"][0]["pnl"], 0)
        _, st2, _ = self.run_manage(pos(), [(100.1, 99.9, 100.0)] * (15 * 24 + 40))
        self.assertEqual(st2["closed"][0]["reason"], "TIME")
        self.assertAlmostEqual(st2["closed"][0]["pnl"], -0.08 * 10 * 1.5, places=2)       # a flat exit loses only the round-trip cost

    def test_open_position_marks_to_market(self):
        d, st, rep = self.run_manage(pos(), [(101.0, 100.0, 101.0)] * 3)
        self.assertEqual(rep["closed"], 0)
        self.assertGreater(st["open"][0]["upnl"], 0)
        self.assertAlmostEqual(d.equity(st), 1000 + st["open"][0]["upnl"], places=3)

    def test_poor_live_results_pause_a_combo(self):
        d = make_desk(None)
        st = d.load(0)
        st["combos"]["AAAUSDT|15m|ema_cross"] = {"mode": "explore", "n": 30, "wins": 15, "win_rate": .5, "pf": 1.2, "exp": .1, "wilson": .4, "hold_pf": 1, "hold_n": 9, "hold_bars": 6,
                                                  "live_n": 7, "live_wins": 1, "live_r": 0.0, "paused_until_ms": 0}
        d._close(st, pos(opened=0), mock.Mock(status="sl", result_r=-1.1, closed_ms=500_000), 600_000)
        self.assertGreater(st["combos"]["AAAUSDT|15m|ema_cross"]["paused_until_ms"], 600_000)


class Entries(unittest.TestCase):
    def setUp(self):
        self.b = make_bars("AAAUSDT", "15m", 400, seed=5)
        self.now = self.b.closed_at_ms(len(self.b) - 1) + 20_000
        self.d = make_desk(FixedFeed())
        self.st = self.d.load(self.now)
        self.combo = {"mode": "strict", "n": 120, "wins": 70, "win_rate": .58, "pf": 1.6, "exp": .3, "wilson": .5, "hold_pf": 1.3, "hold_n": 20, "hold_bars": 8,
                      "live_n": 0, "live_wins": 0, "live_r": 0.0, "paused_until_ms": 0}
        self.st["base"]["15m"] = .40

    def cand(self, combo=None, side=1):
        return self.d._candidate(self.st, "AAAUSDT|15m|ema_cross", combo or self.combo, self.b, side, None, self.now)

    def test_candidate_levels_and_ev(self):
        c = self.cand()
        self.assertGreater(c["e_usd"], 0)
        self.assertAlmostEqual(c["tp"] - c["entry"], 2.0 * (c["entry"] - c["stop"]), places=6)
        self.assertGreater(c["score"], 0)
        short = self.cand(side=-1)
        self.assertGreater(short["stop"], short["entry"])

    def test_explore_risks_a_quarter_of_strict_and_losing_combos_have_negative_ev(self):
        strict, explore = self.cand(), self.cand({**self.combo, "mode": "explore"})
        self.assertAlmostEqual(explore["risk_usd"] / strict["risk_usd"], self.d.dc.explore_risk_pct / self.d.dc.risk_pct, places=2)
        bad = self.cand({**self.combo, "wins": 20, "n": 120})
        self.assertLess(bad["e_usd"], 0)
        self.assertEqual(self.d._why_not(self.st, bad, self.now), "negative expected value")

    def test_live_results_move_the_probability_toward_reality(self):
        self.assertLess(self.cand({**self.combo, "live_n": 40, "live_wins": 8})["p"], self.cand()["p"])

    def test_gates_in_order(self):
        c = self.cand()
        self.assertEqual(self.d._why_not(self.st, c, self.now), "")
        self.st["open"] = [pos(sym="AAAUSDT")]
        self.assertEqual(self.d._why_not(self.st, c, self.now), "already in this coin")
        self.st["open"] = [pos(sym=f"S{i}USDT") for i in range(6)]
        self.assertEqual(self.d._why_not(self.st, c, self.now), "max open positions")
        self.st["open"] = []
        self.assertEqual(self.d._why_not(self.st, {**c, "paused_until_ms": self.now + 1}, self.now), "combo paused after poor live results")

    def test_margin_cap_skips_when_nothing_is_left(self):
        c = self.cand()
        free = self.d.equity(self.st) * self.d.dc.max_margin_pct / 100
        self.st["open"] = [{**pos(sym="XUSDT"), "margin": free * 0.99}]
        rep = {"opened": 0, "closed": 0, "skipped": {}, "errors": []}
        self.d._open(self.st, c, self.now, rep)
        self.assertEqual(rep["skipped"].get("margin cap"), 1)
        self.st["open"] = [{**pos(sym="XUSDT"), "margin": free * 0.8}]
        rep2 = {"opened": 0, "closed": 0, "skipped": {}, "errors": []}
        self.d._open(self.st, c, self.now, rep2)
        if rep2["opened"]:
            self.assertLessEqual(self.d.margin_used(self.st), free + 1e-6)

    def _fake_strategies(self, up_p, down_p):
        up = Strategy("up", "t", "d", lambda b: np.r_[np.zeros(len(b) - 1), 1].astype(np.int8), 10)
        dn = Strategy("down", "t", "d", lambda b: np.r_[np.zeros(len(b) - 1), -1].astype(np.int8), 10)
        self.st["combos"] = {f"AAAUSDT|15m|{sid}": {**self.combo, "wins": int(p * 120)} for sid, p in (("up", up_p), ("down", down_p))}
        return [up, dn]

    def test_opposite_signals_cancel_when_scores_are_close_else_best_wins(self):
        data = {("AAAUSDT", "15m"): self.b}
        with mock.patch.object(desk, "get_strategies", return_value=self._fake_strategies(0.60, 0.60)):
            rep = {"opened": 0, "closed": 0, "skipped": {}, "errors": []}
            self.d._enter(self.st, self.now, data, {}, rep)
        self.assertEqual(rep["opened"], 0)
        self.assertIn("seeds cancel (long vs short)", rep["skipped"])
        self.st["seen"].clear()
        with mock.patch.object(desk, "get_strategies", return_value=self._fake_strategies(0.75, 0.55)):
            rep = {"opened": 0, "closed": 0, "skipped": {}, "errors": []}
            self.d._enter(self.st, self.now, data, {}, rep)
        self.assertEqual((rep["opened"], self.st["open"][0]["side"]), (1, "LONG"))

    def test_a_candle_is_only_evaluated_once_and_stale_signals_are_ignored(self):
        data = {("AAAUSDT", "15m"): self.b}
        with mock.patch.object(desk, "get_strategies", return_value=self._fake_strategies(0.75, 0.40)):
            r1 = {"opened": 0, "closed": 0, "skipped": {}, "errors": []}
            self.d._enter(self.st, self.now, data, {}, r1)
            self.st["open"] = []
            r2 = {"opened": 0, "closed": 0, "skipped": {}, "errors": []}
            self.d._enter(self.st, self.now + 5_000, data, {}, r2)
            self.assertEqual((r1["opened"], r2["opened"]), (1, 0))
            self.st["seen"].clear()
            r3 = {"opened": 0, "closed": 0, "skipped": {}, "errors": []}
            self.d._enter(self.st, self.now + 3 * 3_600_000, data, {}, r3)               # desk was down for hours: do not chase
            self.assertEqual(r3["opened"], 0)
            self.assertIn("stale signal", r3["skipped"])

    def test_price_that_ran_away_is_not_chased(self):
        far = float(self.b.c[-1]) + 3 * float(np.mean(self.b.h[-14:] - self.b.l[-14:]))
        self.assertIsNone(self.d._candidate(self.st, "AAAUSDT|15m|ema_cross", self.combo, self.b, 1, far, self.now))


class Limits(unittest.TestCase):
    def test_daily_loss_halts_entries_until_next_day(self):
        d = make_desk(None)
        now = 1_700_000_000_000
        st = d.load(now)
        st["account"]["realized"] = -35.0
        d._limits(st, now)
        self.assertGreater(st["account"]["halted_until_ms"], now)
        self.assertIn("daily loss", d._entries_allowed(st, now))
        d._roll_day(st, now + 24 * 3_600_000)
        self.assertEqual(d._entries_allowed(st, now + 24 * 3_600_000), "")
        self.assertIn("HALT", [x["kind"] for x in d.log.tail(5)])

    def test_drawdown_halts_until_user_resumes(self):
        d = make_desk(None)
        now = 1_700_000_000_000
        st = d.load(now)
        st["account"]["peak"] = 1500.0
        d._limits(st, now)
        self.assertTrue(st["account"]["halted"])
        self.assertIn("max drawdown", d._entries_allowed(st, now + 10 * 24 * 3_600_000))
        d._save(st)
        self.assertFalse(d.control("resume")["account"]["halted"])

    def test_pause_and_reset(self):
        d = make_desk(None)
        d._save(d.load(0))
        self.assertEqual(d._entries_allowed(d.control("pause"), 0), "desk paused by user")
        with self.assertRaises(ValueError):
            d.control("explode")
        st = d.reset()
        self.assertEqual((st["ticks"], st["closed"], st["account"]["equity"]), (0, [], 1000.0))


class Log(unittest.TestCase):
    def test_tail_order_and_rotation(self):
        d = make_desk(None)
        d.log.path = Path(tempfile.mkdtemp()) / "x.jsonl"
        for i in range(5):
            d.log.add("SYS", "-", f"m{i}", ts=i)
        self.assertEqual([x["msg"] for x in d.log.tail(3)], ["m4", "m3", "m2"])
        with mock.patch.object(desk, "MAX_LOG_BYTES", 100):
            for i in range(20):
                d.log.add("SYS", "-", "x" * 30)
        self.assertTrue(d.log.path.with_suffix(".jsonl.1").exists())


class TickRobustness(unittest.TestCase):
    def test_provider_failure_does_not_crash_or_corrupt(self):
        class Boom(FixedFeed):
            def fetch_all(self, *a, **k):
                raise RuntimeError("provider down")

        d = make_desk(Boom())
        r = d.tick(now_ms=1_700_000_000_000)
        self.assertTrue(r["errors"])
        st = d.load()
        self.assertEqual((st["ticks"], st["account"]["equity"]), (1, 1000.0))

    def test_an_empty_board_does_not_rerank_every_tick(self):
        """Regression: 'no combos qualified' used to trigger a full re-rank on every single tick."""
        calls = []

        class Counting(FixedFeed):
            def fetch_all(self, symbols, tfs, limit):
                calls.append(limit)
                return {}

        d = make_desk(Counting())
        for i in range(5):
            d.tick(now_ms=1_700_000_000_000 + i * 60_000)
        self.assertEqual(sum(1 for c in calls if c == d.dc.bt_bars), 1)


class ReplayEndToEnd(unittest.TestCase):
    """The whole desk on 45 days of coherent synthetic data (last 2 days traded). Checks invariants, not profits."""

    @classmethod
    def setUpClass(cls):
        cls.series, cls.end = market(SYMS, days=45, seed0=3)
        cls.feed = desk.ReplayFeed(cls.series)
        cls.d = desk.Desk(make_cfg(), Store(Path(tempfile.mkdtemp())), cls.feed, None)
        cls.checks = []
        t, i = cls.end - 2 * 24 * H, 0
        while t <= cls.end:
            cls.feed.now_ms = t
            cls.d.tick(now_ms=t)
            if i % 12 == 0:
                cls.checks.append((t, cls.d.load()))
            i += 1
            t += 5 * 60_000
        cls.st = cls.d.load()
        cls.view = desk.build_view(cls.st, cls.d.dc, cls.d.log.tail(150), cls.end, cls.d.log.count())

    def test_it_trades_both_directions_by_itself(self):
        k = self.view["kpis"]
        self.assertGreater(k["trades"], 5)
        self.assertGreater(k["longs"]["n"], 0)
        self.assertGreater(k["shorts"]["n"], 0)
        self.assertEqual(self.view["by_mode"][0]["mode"], "explore")

    def test_accounting_identity_at_every_checkpoint(self):
        for t, st in self.checks + [(self.end, self.st)]:
            ident = st["account"]["start_equity"] + sum(x["pnl"] for x in st["closed"]) + sum(p["upnl"] for p in st["open"])
            self.assertAlmostEqual(ident, desk.Desk.equity(st), delta=0.05, msg=f"t={t}")

    def test_risk_limits_are_never_exceeded(self):
        dc = self.d.dc
        for t, st in self.checks + [(self.end, self.st)]:
            eq = desk.Desk.equity(st)
            self.assertLessEqual(len(st["open"]), dc.max_open)
            self.assertEqual(len({p["symbol"] for p in st["open"]}), len(st["open"]))
            self.assertLessEqual(desk.Desk.margin_used(st), eq * dc.max_margin_pct / 100 + 1e-6)
            for p in st["open"]:
                self.assertLessEqual(p["risk_usd"], eq * dc.risk_pct / 100 * 1.02)

    def test_closed_trades_are_internally_consistent(self):
        for t in self.st["closed"]:
            self.assertIn(t["reason"], ("TP", "SL", "TIME"))
            self.assertLessEqual(t["opened_ms"], t["closed_ms"])
            if t["reason"] == "TP":
                self.assertGreater(t["pnl"], 0)
            if t["reason"] == "SL":
                self.assertLess(t["pnl"], 0)
            side = 1 if t["side"] == "LONG" else -1
            self.assertGreater(side * (t["tp"] - t["entry"]), 0)
            self.assertGreater(side * (t["entry"] - t["stop"]), 0)
            self.assertLessEqual(t["hold_min"], self.d.dc.max_hold_minutes + 20)
        keys = [(t["symbol"], t["tf"], t["strategy"], t["opened_ms"]) for t in self.st["closed"]]
        self.assertEqual(len(keys), len(set(keys)))

    def test_decision_log_tells_the_story(self):
        kinds = {x["kind"] for x in self.d.log.tail(2000)}
        self.assertTrue({"RANK", "SEED", "OPEN", "FILL"} <= kinds)
        self.assertTrue(kinds & {"TAKE", "STOP", "EXPIRE"})

    def test_a_repeat_tick_does_nothing_new(self):
        before = len(self.st["closed"]) + len(self.st["open"])
        self.feed.now_ms = self.end
        r = self.d.tick(now_ms=self.end)
        st = self.d.load()
        self.assertEqual((len(st["closed"]) + len(st["open"]), r["opened"]), (before, 0))

    def test_view_is_json_ready_and_complete(self):
        import json
        v = self.view
        json.dumps(v)
        for k in ("status", "account", "kpis", "verdict", "by_symbol", "by_tf", "by_strategy", "open", "closed", "curve", "log", "board", "seeds", "notes"):
            self.assertIn(k, v)
        self.assertEqual(v["status"]["state"], "RUNNING")
        self.assertLessEqual(len(v["curve"]), 700)
        self.assertAlmostEqual(v["account"]["equity"], desk.Desk.equity(self.st), places=1)
        self.assertGreater(len(v["seeds"]), 0)

    def test_status_states(self):
        st, dc = self.st, self.d.dc
        self.assertEqual(desk.build_view(st, dc, [], self.end + 3_600_000)["status"]["state"], "STALE")
        self.assertEqual(desk.build_view({**st, "paused": True}, dc, [], self.end)["status"]["state"], "PAUSED")
        self.assertEqual(desk.build_view({**st, "account": {**st["account"], "halted": True}}, dc, [], self.end)["status"]["state"], "HALTED")
        self.assertEqual(desk.build_view(desk.new_state(dc, 0), dc, [], 0)["status"]["state"], "IDLE")


if __name__ == "__main__":
    unittest.main()
