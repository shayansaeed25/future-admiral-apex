import unittest

import numpy as np

from tests import _helpers  # noqa: F401
from unified import analytics as an
from unified.models import Bars


def closed(sym, r, status=None, side="LONG", strat="s1", t0=0, hours=2):
    return {"symbol": sym, "tf": "1h", "side": side, "strategy": strat, "result_r": r, "status": status or ("tp" if r > 0 else "sl"),
            "created_ms": t0, "closed_ms": t0 + hours * 3_600_000, "executed": False}


class Performance(unittest.TestCase):
    def test_empty(self):
        p = an.performance([], [])
        self.assertEqual(p["total_trades"], 0)
        self.assertIsNone(p["win_rate"])
        self.assertEqual(p["equity_curve"][0]["cum_r"], 0.0)

    def test_stats(self):
        hist = [closed("A", 2.0, t0=1), closed("B", -1.0, t0=2), closed("C", -1.0, t0=3), closed("D", 3.0, t0=4), closed("E", 1.0, "expired", t0=5)]
        p = an.performance(hist, [{"symbol": "Z"}])
        self.assertEqual(p["total_trades"], 5)
        self.assertEqual((p["wins"], p["losses"]), (3, 2))
        self.assertAlmostEqual(p["total_r"], 4.0)
        self.assertAlmostEqual(p["profit_factor"], 6 / 2)
        self.assertAlmostEqual(p["max_drawdown_r"], 2.0)           # +2, then -1,-1
        self.assertEqual(p["max_loss_streak"], 2)
        self.assertEqual(p["max_win_streak"], 2)
        self.assertEqual(p["outcomes"], {"TP": 2, "SL": 2, "EXPIRED": 1, "OTHER": 0})
        self.assertEqual(p["open_trades"], 1)
        self.assertAlmostEqual(p["avg_hold_h"], 2.0)
        self.assertEqual(p["equity_curve"][-1]["cum_r"], 4.0)
        self.assertLess(p["win_rate_wilson"], p["win_rate"])

    def test_all_wins_profit_factor_infinite_flag(self):
        p = an.performance([closed("A", 1.0), closed("B", 2.0)])
        self.assertTrue(p["pf_infinite"])
        self.assertIsNone(p["profit_factor"])

    def test_outcome_label_uses_status_not_missing_fields(self):
        self.assertEqual(an.outcome_of({"status": "tp", "result_r": 1}), "TP")
        self.assertEqual(an.outcome_of({"status": "expired", "result_r": 0.2}), "EXPIRED")
        self.assertEqual(an.outcome_of({"result_r": -0.5}), "SL")


class Csv(unittest.TestCase):
    def test_columns_filled_and_formula_neutralised(self):
        h = closed("=HYPERLINK(1)", 1.5, t0=1_700_000_000_000)
        out = an.signals_csv([], [h]).splitlines()
        row = out[1].split(",")
        self.assertEqual(row[9], "TP")                       # Outcome
        self.assertTrue(row[11].startswith("2023-"))         # Opened_UTC filled
        self.assertTrue(row[1].startswith("'="))             # formula injection defused


class Correlation(unittest.TestCase):
    def _bars(self, closes, sym):
        n = len(closes)
        c = np.array(closes, dtype=float)
        return Bars(sym, "1h", np.arange(n, dtype=np.int64) * 3_600_000, c, c, c, c, np.ones(n))

    def test_matrix(self):
        rng = np.random.default_rng(1)
        base = np.cumsum(rng.normal(0, 1, 120)) + 100
        a = self._bars(base, "AAAUSDT")
        b = self._bars(base * 2 + rng.normal(0, 0.01, 120), "BBBUSDT")          # ~perfectly correlated
        c = self._bars(np.cumsum(rng.normal(0, 1, 120)) + 100, "CCCUSDT")       # independent
        res = an.correlation_matrix({"AAAUSDT": a, "BBBUSDT": b, "CCCUSDT": c})
        i = {s: k for k, s in enumerate(res["symbols"])}
        self.assertGreater(res["matrix"][i["AAAUSDT"]][i["BBBUSDT"]], 0.95)
        self.assertLess(abs(res["matrix"][i["AAAUSDT"]][i["CCCUSDT"]]), 0.6)
        self.assertEqual(res["matrix"][0][0], 1.0)
        self.assertTrue(any({p["a"], p["b"]} == {"AAAUSDT", "BBBUSDT"} for p in res["pairs"]))
        risk = an.correlated_open_risk([{"symbol": "AAAUSDT", "side": "LONG"}, {"symbol": "BBBUSDT", "side": "LONG"}], res)
        self.assertEqual(len(risk), 1)
        self.assertEqual(an.correlated_open_risk([{"symbol": "AAAUSDT", "side": "LONG"}, {"symbol": "BBBUSDT", "side": "SHORT"}], res), [])

    def test_too_little_history(self):
        res = an.correlation_matrix({"A": self._bars([1, 2, 3], "A")})
        self.assertEqual(res["symbols"], [])


class PositionSize(unittest.TestCase):
    def test_long_risk_includes_costs(self):
        r = an.position_size(10_000, 1, 100, 95, tp=110, leverage=10, fee_bps=4, slippage_bps=2)
        self.assertEqual(r["side"], "LONG")
        self.assertAlmostEqual(r["risk_amount"], 100.0, places=3)         # loss at stop == budget, costs included
        self.assertAlmostEqual(r["rr"], 2.0)
        self.assertLess(r["rr_net"], 2.0)
        self.assertEqual(r["capped_by"], [])

    def test_leverage_cap_reduces_size(self):
        r = an.position_size(1_000, 5, 100, 99.9, leverage=2)
        self.assertEqual(r["capped_by"], ["leverage"])
        self.assertAlmostEqual(r["notional"], 2_000, places=2)
        self.assertLess(r["risk_pct_actual"], 5)
        self.assertTrue(any("reduced" in w for w in r["warnings"]))

    def test_short_and_liquidation_warning(self):
        r = an.position_size(1_000, 1, 100, 108, leverage=10)             # stop 8% away, liq ~9.5% away
        self.assertEqual(r["side"], "SHORT")
        self.assertGreater(r["liq_price_est"], 100)
        self.assertTrue(any("liquidation" in w.lower() for w in r["warnings"]))
        r2 = an.position_size(1_000, 1, 100, 120, leverage=10)
        self.assertTrue(any("BEYOND" in w for w in r2["warnings"]))

    def test_max_notional_cap(self):
        r = an.position_size(100_000, 2, 100, 99, leverage=20, max_notional=25_000)
        self.assertEqual(r["notional"], 25_000)
        self.assertIn("max_notional", r["capped_by"])

    def test_validation(self):
        bad = [dict(equity=0, risk_pct=1, entry=1, stop=0.9), dict(equity=1, risk_pct=0, entry=1, stop=0.9), dict(equity=1, risk_pct=1, entry=1, stop=1),
               dict(equity=1, risk_pct=1, entry=100, stop=95, tp=90), dict(equity=1, risk_pct=1, entry=100, stop=95, leverage=500)]
        for kw in bad:
            with self.assertRaises(ValueError):
                an.position_size(**kw)


if __name__ == "__main__":
    unittest.main()
