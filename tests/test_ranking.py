import dataclasses
import unittest

import numpy as np

from tests import _helpers  # noqa: F401
from unified import ranking, strategies
from unified.backtest import BacktestParams
from unified.models import Bars
from unified.synth import make_bars

G = ranking.Gates()
P = BacktestParams()


def noise(sym, n, seed):
    rng = np.random.default_rng(seed)
    r = rng.normal(0, 0.006, n)
    c = 100 * np.exp(np.cumsum(r))
    o = np.concatenate([[100], c[:-1]])
    w = np.abs(rng.normal(0, 0.003, n)) * c
    v = rng.uniform(800, 1200, n) * np.where(rng.random(n) < 0.04, 4, 1)
    return Bars(sym, "1h", np.arange(n, dtype=np.int64) * 3_600_000, o, np.maximum(o, c) + w, np.minimum(o, c) - w, c, v)


class Ranking(unittest.TestCase):
    def test_impossible_gates_reject_with_reasons(self):
        strict = dataclasses.replace(G, min_trades=10_000)
        card = ranking.evaluate(make_bars("AAAUSDT", "1h", 800, seed=3), strategies.STRATEGIES["ema_cross"], P, strict)
        self.assertFalse(card.passed)
        self.assertTrue(any("trades" in r for r in card.reasons))

    def test_select_respects_per_symbol_cap_and_top_k(self):
        S = strategies.get()
        cards = [ranking.evaluate(make_bars(f"R{k}", "1h", 1000, seed=k + 7), s, P, G) for k in range(10) for s in S]
        chosen = ranking.select(cards, dataclasses.replace(G, top_k=5, max_per_symbol=1))
        self.assertLessEqual(len(chosen), 5)
        self.assertEqual(len({c.symbol for c in chosen}), len(chosen))
        keys = [c.sort_key for c in chosen]
        self.assertEqual(keys, sorted(keys, reverse=True), "best win-rate lower bound must come first")

    def test_leaderboard_is_json_serialisable_and_stamped(self):
        import json
        cards = [ranking.evaluate(make_bars("AAAUSDT", "1h", 800, seed=3), s, P, G) for s in strategies.get()]
        board = ranking.build_leaderboard(cards, G, "abc")
        json.dumps(board)
        self.assertEqual(board["params_hash"], "abc")
        self.assertEqual(board["tested"], len(cards))

    def test_params_hash_changes_with_gates(self):
        a = ranking.params_hash(P, G, ["x"], ["1h"])
        b = ranking.params_hash(P, dataclasses.replace(G, min_win_rate=0.6), ["x"], ["1h"])
        self.assertNotEqual(a, b)

    def test_false_discovery_rate_on_pure_noise(self):
        """Calibration: on random walks (no edge) the engine should almost never select anything."""
        S = strategies.get()
        runs_with_pick = 0
        trials = 8
        for t in range(trials):
            cards = [ranking.evaluate(noise(f"N{t}_{k}", 1000, t * 100 + k), s, P, G) for k in range(16) for s in S]
            runs_with_pick += bool(ranking.build_leaderboard(cards, G, "k")["selected"])
        self.assertLessEqual(runs_with_pick, 2, f"{runs_with_pick}/{trials} noise runs produced a false pick")

    def test_detects_structure_when_present(self):
        S = strategies.get()
        cards = [ranking.evaluate(make_bars(f"R{k}", "1h", 1000, seed=k + 7), s, P, G) for k in range(16) for s in S]
        self.assertGreater(len(ranking.build_leaderboard(cards, G, "k")["selected"]), 0)


class PooledSignificance(unittest.TestCase):
    def test_tstat_is_reported_and_gates_selection(self):
        S = strategies.get()
        cards = [ranking.evaluate(make_bars(f"R{k}", "1h", 1000, seed=k + 7), s, P, G) for k in range(16) for s in S]
        summ = ranking.strategy_summary(cards, G)
        self.assertTrue(all("tstat" in a for a in summ))
        strong = [a for a in summ if a["ok"]]
        self.assertTrue(strong)
        self.assertTrue(all(a["tstat"] >= G.min_pooled_tstat for a in strong))
        strict = dataclasses.replace(G, min_pooled_tstat=99.0)
        self.assertEqual(ranking.build_leaderboard(cards, strict, "k")["selected"], [])

    def test_noise_stays_clean_with_all_strategies(self):
        S = strategies.get()
        false_runs = 0
        for t in range(10):
            cards = [ranking.evaluate(noise(f"Z{t}_{k}", 1000, 5000 + t * 100 + k), s, P, G) for k in range(18) for s in S]
            false_runs += bool(ranking.build_leaderboard(cards, G, "k")["selected"])
        self.assertLessEqual(false_runs, 1)


if __name__ == "__main__":
    unittest.main()
