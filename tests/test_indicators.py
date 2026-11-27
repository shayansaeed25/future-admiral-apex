import unittest

import numpy as np

from tests import _helpers  # noqa: F401
from unified import indicators as ix


class Indicators(unittest.TestCase):
    def test_ema_of_constant_is_constant(self):
        out = ix.ema(np.full(50, 7.0), 10)
        self.assertTrue(np.all(np.isnan(out[:9])))
        np.testing.assert_allclose(out[9:], 7.0)

    def test_sma_hand_value(self):
        np.testing.assert_allclose(ix.sma(np.array([1., 2, 3, 4, 5]), 3)[2:], [2, 3, 4])

    def test_rsi_extremes(self):
        up = ix.rsi(np.arange(1, 60, dtype=float))
        self.assertAlmostEqual(up[-1], 100.0)
        down = ix.rsi(np.arange(60, 1, -1, dtype=float))
        self.assertAlmostEqual(down[-1], 0.0, places=6)

    def test_rsi_bounds_on_noise(self):
        r = ix.rsi(100 + np.cumsum(np.random.default_rng(1).normal(size=500)))
        v = r[~np.isnan(r)]
        self.assertTrue((v >= 0).all() and (v <= 100).all())

    def test_atr_constant_range(self):
        n = 40
        h, l, c = np.full(n, 101.0), np.full(n, 99.0), np.full(n, 100.0)
        np.testing.assert_allclose(ix.atr(h, l, c)[14:], 2.0)

    def test_rolling_max_min(self):
        a = np.array([1., 5, 3, 2, 8, 1])
        np.testing.assert_allclose(ix.rolling_max(a, 3)[2:], [5, 5, 8, 8])
        np.testing.assert_allclose(ix.rolling_min(a, 3)[2:], [1, 2, 2, 1])

    def test_shift(self):
        out = ix.shift(np.array([1., 2, 3]), 1)
        self.assertTrue(np.isnan(out[0]))
        np.testing.assert_allclose(out[1:], [1, 2])

    def test_adx_in_range_and_trend_higher_than_chop(self):
        n = 300
        trend = np.linspace(100, 200, n)
        chop = 100 + np.sin(np.arange(n))
        a_t = ix.adx(trend + 1, trend - 1, trend)[-1]
        a_c = ix.adx(chop + 1, chop - 1, chop)[-1]
        self.assertTrue(0 <= a_c <= 100 and 0 <= a_t <= 100)
        self.assertGreater(a_t, a_c)

    def test_supertrend_follows_trend(self):
        c = np.linspace(100, 160, 120)
        d = ix.supertrend(c + 1, c - 1, c)
        self.assertEqual(d[-1], 1)


if __name__ == "__main__":
    unittest.main()
