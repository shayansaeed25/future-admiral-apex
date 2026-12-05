"""Tests for v7.0 Autonomous Quant Paper/Demo Desk & v6.0 Institutional Upgrades."""
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path

import numpy as np

from tests import _helpers  # noqa: F401
from unified import autodesk as ad
from unified import backtest as bt
from unified import config as cfg_mod
from unified import deeppocket as dp
from unified import derivatives as deriv
from unified import macro_etf
from unified.state import Store
from unified.synth import FakeFeed, make_bars
from unified.web import TerminalApp

ROOT = Path(__file__).resolve().parents[1]


class AutoDeskMathAndLifecycle(unittest.TestCase):
    def test_markov_and_bayesian_shrinkage_bounds(self):
        b = make_bars("BTCUSDT", "15m", n=220, seed=11)
        pm = ad.markov_up_probability(b.c, steps=4)
        self.assertGreaterEqual(pm, 0.28)
        self.assertLessEqual(pm, 0.72)
        ps = ad.shrink_probability(0.70, n_eff=10.0, prior_p=0.50, k=20.0)
        self.assertAlmostEqual(ps, (7.0 + 10.0) / 30.0, places=4)

    def test_six_seeds_and_candidate_ranking(self):
        b = make_bars("SOLUSDT", "15m", n=180, seed=21)
        seeds = ad.compute_six_seeds(b, {"funding_pct": -0.015, "oi_usd_m": 420.0})
        self.assertEqual(len(seeds["seeds"]), 6)
        for k in ("momentum", "order_flow", "funding", "open_interest", "liq_map", "volatility"):
            self.assertIn(k, seeds["seeds"])
            self.assertGreaterEqual(seeds["seeds"][k], -100.0)
            self.assertLessEqual(seeds["seeds"][k], 100.0)
        cfg = cfg_mod.load(ROOT / "config" / "config.toml", env={})
        cand = ad.evaluate_candidate(seeds, 1000.0, ad._default_cfg(cfg))
        self.assertIn(cand["side"], ("LONG", "SHORT"))
        self.assertIn("ev_usd", cand)
        self.assertIn("score", cand)

    def test_autodesk_tick_close_config_and_reset(self):
        cfg = cfg_mod.load(ROOT / "config" / "config.toml", env={})
        with tempfile.TemporaryDirectory() as td:
            store = Store(Path(td))
            feed = FakeFeed(ad.DESK_UNIVERSE[:8])
            desk = ad.AutoDesk(cfg, store, feed, discord=None, demo_data=True)
            st = desk.tick(force_open=True)
            self.assertEqual(st["ticks"], 1)
            self.assertGreater(len(st["candidates"]), 0)
            self.assertIn("strand_ring", st)
            self.assertIn("wallet", st)
            self.assertIn("stats", st)

            st2 = desk.update_config({"timeframe": "5m", "max_leverage": 8, "risk_per_trade_pct": 2.0})
            self.assertEqual(st2["config"]["timeframe"], "5m")
            self.assertEqual(st2["config"]["max_leverage"], 8)

            if st2["open_positions"]:
                pid = st2["open_positions"][0]["id"]
                res = desk.close_manual_position(pid)
                self.assertTrue(res["ok"])
                self.assertEqual(res["closed"]["reason"], "MANUAL")

            st3 = desk.reset_wallet(300.0)
            self.assertEqual(st3["wallet"]["initial_equity"], 300.0)
            self.assertEqual(st3["wallet"]["equity"], 300.0)
            self.assertEqual(len(st3["open_positions"]), 0)

    def test_web_autodesk_api_and_10_factor_regime_and_fomc_2027(self):
        cfg = cfg_mod.load(ROOT / "config" / "config.toml", env={})
        with tempfile.TemporaryDirectory() as td:
            cfg.state_dir = Path(td)
            app = TerminalApp(cfg, demo_data=True, config_path=ROOT / "config" / "config.toml")
            app.seed_demo()
            st = app.autodesk_state()
            self.assertIn("wallet", st)
            self.assertIn("strand_ring", st)
            reg = dp.compute_market_regime(FakeFeed(dp.WATCHLIST_20[:10]), demo_data=True)
            self.assertEqual(reg["factor_count"], 10)
            self.assertIn("playbook", reg)
            blk, _ = macro_etf.fomc_blackout_now(datetime(2027, 3, 17, 18, 30, tzinfo=timezone.utc))
            self.assertTrue(blk)
            d = deriv.compute_derivatives_liquidity(FakeFeed(["BTCUSDT", "ETHUSDT"]), ["BTCUSDT", "ETHUSDT"], demo_data=True)
            self.assertIn("trap_alert", d["rows"][0])
            b = make_bars("BTCUSDT", "1h", n=300, seed=7)
            sig = np.zeros(len(b), dtype=np.int8); sig[60::20] = 1
            self.assertIn("sharpe_r", bt.stats(bt.run(b, sig, bt.BacktestParams(rr=2.0, partial_tp_r=1.0))))


if __name__ == "__main__":
    unittest.main()
