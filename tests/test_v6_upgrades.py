"""Tests for v6.0 bug fixes and institutional upgrades."""
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path

import numpy as np

from tests import _helpers  # noqa: F401
from unified import backtest as bt
from unified import config as cfg_mod
from unified import deeppocket as dp
from unified import derivatives as deriv
from unified import macro_etf
from unified.engine import Engine
from unified.models import Bars, Signal
from unified.notify import Discord
from unified.state import Store
from unified.synth import FakeFeed, make_bars
from unified.web import HttpError, TerminalApp

ROOT = Path(__file__).resolve().parents[1]


class V6BugFixesAndUpgrades(unittest.TestCase):
    def test_resolve_does_not_skip_entry_bar_and_guards_zero_risk(self):
        cfg = cfg_mod.load(ROOT / "config" / "config.toml", env={})
        with tempfile.TemporaryDirectory() as td:
            eng = Engine(cfg, Store(Path(td)), FakeFeed(["BTCUSDT"]), Discord(""))
            ts = np.array([0, 3_600_000, 7_200_000], dtype=np.int64)
            bars = Bars("BTCUSDT", "1h", ts, np.array([100.0, 100.0, 105.0]), np.array([101.0, 112.0, 106.0]),
                        np.array([99.0, 99.5, 104.0]), np.array([100.0, 110.0, 105.0]), np.array([10.0, 20.0, 15.0]))
            sig = Signal(key="k1", symbol="BTCUSDT", tf="1h", strategy="ema_cross", origin="Northline", side="LONG",
                         entry=100.0, stop=95.0, tp=110.0, atr=3.3, bar_ts=0, grade="A", win_rate=0.6, wilson=0.45,
                         profit_factor=1.6, trades=25, created_ms=3_660_000)
            self.assertTrue(eng._resolve(sig, bars))
            self.assertEqual(sig.status, "tp")
            bad = Signal(key="k2", symbol="BTCUSDT", tf="1h", strategy="ema_cross", origin="Northline", side="LONG",
                         entry=100.0, stop=100.0, tp=100.0, atr=0.0, bar_ts=0, grade="B", win_rate=0.5, wilson=0.4,
                         profit_factor=1.2, trades=15, created_ms=3_660_000)
            self.assertTrue(eng._resolve(bad, bars))
            self.assertEqual(bad.status, "expired")

    def test_partial_tp_breakeven_backtest(self):
        b = make_bars("BTCUSDT", "1h", n=300, seed=7)
        sig = np.zeros(len(b), dtype=np.int8)
        sig[60::20] = 1
        self.assertGreater(len(bt.run(b, sig, bt.BacktestParams(rr=2.0, partial_tp_r=0.0))), 0)
        part = bt.run(b, sig, bt.BacktestParams(rr=2.0, partial_tp_r=1.0))
        self.assertGreater(len(part), 0)
        self.assertIn("sharpe_r", bt.stats(part))

    def test_10_factor_regime_and_playbook(self):
        reg = dp.compute_market_regime(FakeFeed(dp.WATCHLIST_20[:10]), demo_data=True)
        self.assertEqual(reg["factor_count"], 10)
        self.assertEqual(len(reg["components"]), 10)
        self.assertIn("playbook", reg)
        self.assertIn("volatility", reg)

    def test_fomc_2027_schedule_and_next_fomc(self):
        blk, _ = macro_etf.fomc_blackout_now(datetime(2027, 3, 17, 18, 30, tzinfo=timezone.utc))
        self.assertTrue(blk)
        self.assertIsNotNone(macro_etf.next_fomc(datetime(2027, 1, 1, 0, 0, tzinfo=timezone.utc))["at_utc"])

    def test_derivatives_fractal_pivots_and_trap_alert(self):
        d = deriv.compute_derivatives_liquidity(FakeFeed(["BTCUSDT", "ETHUSDT"]), ["BTCUSDT", "ETHUSDT"], demo_data=True)
        self.assertEqual(len(d["rows"]), 2)
        for k in ("trap_alert", "ls_ratio", "taker_ratio", "upper_touches"):
            self.assertIn(k, d["rows"][0])

    def test_track_signal_rejects_inverted_sl_tp(self):
        cfg = cfg_mod.load(ROOT / "config" / "config.toml", env={})
        with tempfile.TemporaryDirectory() as td:
            cfg.state_dir = Path(td)
            app = TerminalApp(cfg, demo_data=True, config_path=ROOT / "config" / "config.toml")
            with self.assertRaises(HttpError):
                app.track_signal({"symbol": "BTCUSDT", "side": "LONG", "entry": 100, "sl": 105, "tp": 110})
            with self.assertRaises(HttpError):
                app.track_signal({"symbol": "BTCUSDT", "side": "SHORT", "entry": 100, "sl": 95, "tp": 90})
            self.assertTrue(app.track_signal({"symbol": "BTCUSDT", "side": "LONG", "entry": 100, "sl": 95, "tp": 110})["ok"])


if __name__ == "__main__":
    unittest.main()
