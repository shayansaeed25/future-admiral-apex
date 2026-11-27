import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

import numpy as np

from unified.models import Bars


def flat_bars(n=60, price=100.0, half_range=1.0, tf="1h", symbol="TESTUSDT") -> Bars:
    c = np.full(n, price)
    return Bars(symbol, tf, (np.arange(n, dtype=np.int64) * 3_600_000), c.copy(), c + half_range, c - half_range, c.copy(), np.full(n, 1000.0))
