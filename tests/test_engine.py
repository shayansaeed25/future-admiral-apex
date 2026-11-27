import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path
from unittest import mock

import numpy as np

from tests import _helpers  # noqa: F401
from unified import ranking
from unified.config import load
from unified.engine import Engine
from unified.executor import ExecutionError
from unified.models import Signal
from unified.notify import Discord
from unified.state import Store
from unified.strategies import STRATEGIES, Strategy
from unified.synth import FakeFeed, make_bars

END_MS = 1_800_000_000_000 // 3_600_000 * 3_600_000


class Capture(Discord):
    def __init__(self):
        super().__init__("https://x/hook")
        self.titles = []

    def post(self, embed, content=""):
        self.titles.append(embed.get("title", ""))
        return True


class FakeExec:
    def __init__(self, fail=False, equity=10_000.0, held=0):
        self.fail, self._eq, self.held, self.placed = fail, equity, held, []

    def equity(self): return self._eq
    def positions(self): return {f"P{i}": 1 for i in range(self.held)}

    def place_bracket(self, s, **kw):
        if self.fail:
            raise ExecutionError("min notional")
        self.placed.append(s.symbol)
        return {"qty": 1.0, "fill": s.entry, "leverage": 3, "risk_usdt": 50.0, "stop_verified": True}


def always_long(b):
    out = np.zeros(len(b), dtype=np.int8)
    out[-1] = 1
    return out


class EngineE2E(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.cfg = load("config/config.toml", env={})
        self.cfg.state_dir = Path(self.tmp.name)
        self.cfg.universe["top_n"] = 3
        self.cfg.universe["timeframes"] = ["1h"]
        self.cfg.live["symbol_cooldown_hours"] = 0
        self.symbols = ["AAAUSDT", "BBBUSDT", "CCCUSDT"]
        self.feed = FakeFeed(self.symbols, end_ms=END_MS)
        self.store = Store(self.cfg.state_dir)
        self.now = datetime.fromtimestamp((END_MS + 300_000) / 1000, timezone.utc)   # 5 min after the last bar closed
        self.patch = mock.patch.dict(STRATEGIES, {"always_long": Strategy("always_long", "test", "", always_long, 0)})
        self.patch.start()

    def tearDown(self):
        self.patch.stop()
        self.tmp.cleanup()

    def seed_board(self, symbol="AAAUSDT"):
        key = ranking.params_hash(self.cfg.backtest, self.cfg.gates, [s.id for s in STRATEGIES.values()], ["1h"])
        card = {"symbol": symbol, "tf": "1h", "strategy": "always_long", "origin": "test", "passed": True, "reasons": [],
                "all": {"n": 30, "wins": 18, "win_rate": .6, "wilson": .47, "pf": 1.7, "expectancy": .3, "max_dd_r": 3, "total_r": 9},
                "ins": {}, "hold": {}}
        self.store.write("leaderboard.json", {"schema": 1, "generated_at": self.now.isoformat(), "params_hash": key,
                                              "tested": 30, "passed": 1, "selected": [card], "strategy_summary": [], "near_misses": []})
        self.cfg.universe["strategies"] = [s for s in STRATEGIES]

    def engine(self, executor=None, discord=None):
        return Engine(self.cfg, self.store, self.feed, discord or Capture(), executor, now_fn=lambda: self.now)

    def test_first_run_ranks_and_reports(self):
        d = Capture()
        run = self.engine(discord=d).run()
        self.assertEqual(run["status"], "ok")
        self.assertTrue(run["reranked"])
        self.assertTrue(self.store.path("leaderboard.json").exists())
        self.assertTrue(any("Leaderboard" in t for t in d.titles))
        self.assertTrue(any("Scan complete" in t for t in d.titles))

    def test_signal_is_sent_once_then_deduplicated(self):
        self.seed_board()
        d = Capture()
        e = self.engine(discord=d)
        r1 = e.run()
        self.assertEqual(r1["signals"], 1)
        self.assertTrue(any("LONG AAAUSDT" in t for t in d.titles))
        sig = r1["new"][0]
        self.assertLess(sig["stop"], sig["entry"] < sig["tp"] and sig["entry"] or 0) if False else None
        self.assertLess(sig["stop"], sig["entry"])
        self.assertGreater(sig["tp"], sig["entry"])
        r2 = e.run()
        self.assertEqual(r2["signals"], 0, "same bar must not alert twice")

    def test_report_renders_from_state(self):
        from unified import report
        self.seed_board()
        self.engine().run()
        html_out = report.build(self.store)
        self.assertIn("Northline Unified", html_out)
        self.assertIn("always_long", html_out)

    def test_dry_run_writes_and_sends_nothing(self):
        self.seed_board()
        d = Capture()
        run = self.engine(discord=d).run(dry_run=True)
        self.assertEqual(run["signals"], 1)
        self.assertEqual(d.titles, [])
        self.assertFalse(self.store.path("signals.json").exists())

    def test_stale_bar_is_ignored(self):
        self.seed_board()
        self.now = datetime.fromtimestamp((END_MS + 5 * 3_600_000) / 1000, timezone.utc)
        self.assertEqual(self.engine().run()["signals"], 0)

    def test_demo_execution_success_and_failure(self):
        self.seed_board()
        self.cfg.api_key, self.cfg.api_secret = "a", "b"
        self.cfg.execution["enabled"] = True
        ex, d = FakeExec(), Capture()
        run = self.engine(ex, d).run()
        self.assertEqual((run["signals"], run["orders"], ex.placed), (1, 1, ["AAAUSDT"]))
        book = self.store.read("signals.json", {})
        self.assertTrue(book["open"][0]["executed"])

        self.store.path("signals.json").unlink()
        run = self.engine(FakeExec(fail=True), Capture()).run()
        self.assertEqual((run["signals"], run["orders"]), (1, 0))
        self.assertTrue(run["errors"])

    def test_daily_loss_limit_blocks_orders_but_not_signals(self):
        self.seed_board()
        self.cfg.api_key, self.cfg.api_secret = "a", "b"
        self.cfg.execution["enabled"] = True
        self.store.write("account.json", {"day": self.now.strftime("%Y-%m-%d"), "start_equity": 10_000.0})
        ex = FakeExec(equity=9_000.0)
        run = self.engine(ex).run()
        self.assertEqual((run["signals"], run["orders"]), (1, 0))

    def test_no_data_is_reported_as_error(self):
        class Empty(FakeFeed):
            def fetch_all(self, *a): return {}
        d = Capture()
        e = Engine(self.cfg, self.store, Empty(self.symbols), d, None, now_fn=lambda: self.now)
        run = e.run()
        self.assertEqual(run["status"], "error")
        self.assertTrue(any("failed" in t.lower() for t in d.titles))

    def test_live_gate_pauses_a_failing_combo(self):
        self.seed_board()
        self.store.write("signals.json", {"open": [], "seen": {}, "history": [
            {"symbol": "AAAUSDT", "tf": "1h", "strategy": "always_long", "status": "sl", "result_r": -1.0, "created_ms": 0} for _ in range(9)]})
        run = self.engine().run()
        self.assertEqual(run["signals"], 0)
        self.assertIn("paused (live results)", run["skipped"])

    def _sig(self, side="LONG", created=1000):
        return Signal(key="k", symbol="AAAUSDT", tf="1h", strategy="s", origin="t", side=side, entry=100.0,
                      stop=97.0 if side == "LONG" else 103.0, tp=106.0 if side == "LONG" else 94.0, atr=2.0,
                      bar_ts=0, grade="B", win_rate=.5, wilson=.4, profit_factor=1.4, trades=20, created_ms=created)

    def _bars(self, n, **over):
        from tests._helpers import flat_bars
        b = flat_bars(n)
        for k, v in over.items():
            arr, idx = k.split("_")
            getattr(b, arr)[int(idx)] = v
        return b

    def test_tracker_take_profit_stop_same_bar_and_expiry(self):
        e = self.engine()
        s = self._sig(created=3_600_000 * 5)
        b = self._bars(40, h_8=107)
        self.assertTrue(e._resolve(s, b))
        self.assertEqual(s.status, "tp")
        self.assertGreater(s.result_r, 1.9)
        s = self._sig(created=3_600_000 * 5)
        self.assertTrue(e._resolve(s, self._bars(40, h_8=107, l_8=96)))
        self.assertEqual(s.status, "sl")
        s = self._sig(created=3_600_000 * 5)
        self.assertTrue(e._resolve(s, self._bars(80)))
        self.assertEqual(s.status, "expired")
        s = self._sig(created=3_600_000 * 5)
        self.assertFalse(e._resolve(s, self._bars(10)))
        s = self._sig("SHORT", created=3_600_000 * 5)
        self.assertTrue(e._resolve(s, self._bars(40, l_8=93)))
        self.assertEqual(s.status, "tp")

    def test_bars_before_the_signal_are_not_used_by_tracker(self):
        e = self.engine()
        s = self._sig(created=3_600_000 * 10)
        self.assertFalse(e._resolve(s, self._bars(40, h_8=107)))   # spike happened before creation


if __name__ == "__main__":
    unittest.main()
