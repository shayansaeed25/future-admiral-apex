"""Re-measure the false-discovery rate of the ranking pipeline on pure noise (no edge).

Usage:  PYTHONPATH=src python tools/calibrate_fdr.py [runs] [symbols_per_run]
A "false pick" = a noise run whose leaderboard selected at least one setup. Expect ~0 with the shipped gates.
"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import numpy as np  # noqa: E402

from tests.test_ranking import G, P, noise  # noqa: E402
from unified import ranking, strategies  # noqa: E402

runs = int(sys.argv[1]) if len(sys.argv) > 1 else 30
syms = int(sys.argv[2]) if len(sys.argv) > 2 else 18
S = strategies.get()
picks, passed, total = [], 0, 0
for r in range(runs):
    cards = [ranking.evaluate(noise(f"N{r}_{k}", 1000, r * 100 + k), s, P, G) for k in range(syms) for s in S]
    passed += sum(c.passed for c in cards)
    total += len(cards)
    picks.append(len(ranking.build_leaderboard(cards, G, "k")["selected"]))
print(f"strategies={len(S)} runs={runs} symbols/run={syms} combos/run={total // runs}")
print(f"runs with any false pick: {sum(p > 0 for p in picks)}/{runs}   avg false picks/run: {np.mean(picks):.2f}   per-combo gate pass: {passed / total * 100:.1f}%")
