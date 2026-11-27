import unittest

import numpy as np

from tests import _helpers  # noqa: F401
from unified.strategies import STRATEGIES
from unified.synth import make_bars


class StrategyContract(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.bars = make_bars("AAAUSDT", "1h", 700, seed=11)

    def test_output_shape_and_values(self):
        for s in STRATEGIES.values():
            with self.subTest(s.id):
                out = s.fn(self.bars)
                self.assertEqual(out.shape, (len(self.bars),))
                self.assertTrue(set(np.unique(out)).issubset({-1, 0, 1}))
                self.assertTrue((out[:s.warmup] == 0).all(), "no signals inside the warm-up window")

    def test_no_lookahead(self):
        """The signal at bar i must be identical when every later bar is removed."""
        for s in STRATEGIES.values():
            full = s.fn(self.bars)
            for i in (150, 300, 450, 600):
                with self.subTest(strategy=s.id, i=i):
                    part = s.fn(self.bars.head(i + 1))
                    np.testing.assert_array_equal(part, full[:i + 1])

    def test_lookahead_detector_catches_a_cheater(self):
        """Negative control: a strategy that peeks at the next close must be flagged by the same check."""
        def cheater(b):
            out = np.zeros(len(b), dtype=np.int8)
            out[:-1] = np.where(b.c[1:] > b.c[:-1], 1, 0)
            return out
        full = cheater(self.bars)
        part = cheater(self.bars.head(301))
        self.assertFalse(np.array_equal(part, full[:301]))

    def test_strategies_actually_fire(self):
        fired = {s.id: int((s.fn(make_bars("BBBUSDT", "1h", 1500, seed=5)) != 0).sum()) for s in STRATEGIES.values()}
        silent = [k for k, v in fired.items() if v == 0]
        self.assertLessEqual(len(silent), 1, f"too many silent strategies: {fired}")

    def test_every_origin_present(self):
        self.assertEqual({s.origin for s in STRATEGIES.values()}, {"Northline", "FutureAdmiral", "DeepPocket"})


if __name__ == "__main__":
    unittest.main()
