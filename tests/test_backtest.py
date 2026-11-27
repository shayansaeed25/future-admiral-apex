import unittest

import numpy as np

from tests._helpers import flat_bars
from unified import backtest as bt

P = bt.BacktestParams(atr_mult=1.5, rr=2.0, fee_bps=4, slippage_bps=2, max_hold_bars=10)
COST_R = 2 * 6 / 10_000 * 100 / 3.0     # entry 100, risk 3.0 -> 0.04R


def sig(n, i, side):
    s = np.zeros(n, dtype=np.int8)
    s[i] = side
    return s


class Backtest(unittest.TestCase):
    def setUp(self):
        self.b = flat_bars(60)          # ATR = 2 -> risk 3 -> stop 97 / target 106 on a 100 entry

    def test_take_profit_long(self):
        self.b.h[22] = 107
        t = bt.run(self.b, sig(60, 20, 1), P)
        self.assertEqual(len(t), 1)
        self.assertEqual(t[0].reason, "TP")
        self.assertEqual(t[0].i_entry, 21)
        self.assertAlmostEqual(t[0].r, 2.0 - COST_R, places=6)

    def test_stop_long(self):
        self.b.l[22] = 96
        t = bt.run(self.b, sig(60, 20, 1), P)
        self.assertEqual(t[0].reason, "SL")
        self.assertAlmostEqual(t[0].r, -1.0 - COST_R, places=6)

    def test_same_bar_touch_counts_as_stop(self):
        self.b.h[22], self.b.l[22] = 107, 96
        t = bt.run(self.b, sig(60, 20, 1), P)
        self.assertEqual(t[0].reason, "SL")

    def test_gap_through_stop_fills_at_open(self):
        self.b.o[22], self.b.l[22] = 95, 94
        t = bt.run(self.b, sig(60, 20, 1), P)
        self.assertEqual(t[0].exit, 95)
        self.assertAlmostEqual(t[0].r, (95 - 100) / 3 - COST_R, places=6)

    def test_short_take_profit(self):
        self.b.l[22] = 93
        t = bt.run(self.b, sig(60, 20, -1), P)
        self.assertEqual(t[0].reason, "TP")
        self.assertAlmostEqual(t[0].r, 2.0 - COST_R, places=6)

    def test_entry_uses_next_open_not_signal_close(self):
        self.b.o[21] = 101
        self.b.h[21] = 102
        self.b.h[23] = 110
        t = bt.run(self.b, sig(60, 20, 1), P)
        self.assertEqual(t[0].entry, 101)

    def test_open_trade_at_end_of_data_not_counted(self):
        self.assertEqual(bt.run(self.b, sig(60, 55, 1), P), [])

    def test_time_exit(self):
        t = bt.run(self.b, sig(60, 20, 1), bt.BacktestParams(max_hold_bars=3))
        self.assertEqual(t[0].reason, "TIME")

    def test_no_overlapping_trades(self):
        s = np.zeros(60, dtype=np.int8)
        s[20] = s[21] = s[22] = 1
        self.b.h[24] = 107
        t = bt.run(self.b, s, P)
        self.assertEqual(len(t), 1)

    def test_stats_and_wilson(self):
        self.assertEqual(bt.wilson_lower(0, 0), 0.0)
        self.assertLess(bt.wilson_lower(6, 10), 0.6)
        self.assertGreater(bt.wilson_lower(60, 100), bt.wilson_lower(6, 10))   # same rate, more data, tighter bound
        self.b.h[22] = 107
        self.b.l[30] = 96
        s = sig(60, 20, 1)
        s[28] = 1
        st = bt.stats(bt.run(self.b, s, P))
        self.assertEqual(st["n"], 2)
        self.assertEqual(st["wins"], 1)
        self.assertAlmostEqual(st["win_rate"], 0.5)
        self.assertGreater(st["pf"], 1.0)


if __name__ == "__main__":
    unittest.main()
