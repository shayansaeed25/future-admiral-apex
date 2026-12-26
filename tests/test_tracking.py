import tempfile
import unittest
from pathlib import Path

import numpy as np

from tests import _helpers  # noqa: F401
from unified import config as C
from unified import tracking
from unified.engine import Engine
from unified.models import Bars, Signal, is_manual
from unified.state import Store

ROOT = Path(__file__).resolve().parents[1]
CFG = C.load(ROOT / "config" / "config.toml", env={"STATE_DIR": tempfile.mkdtemp()})
H, M15 = 3_600_000, 900_000
T0 = 1_700_000_000_000 - (1_700_000_000_000 % H)          # an hour boundary


def bars(tf, start, n, step, o=100.0, **ov):
    ts = start + np.arange(n, dtype=np.int64) * step
    b = dict(o=np.full(n, o), h=np.full(n, o + .2), l=np.full(n, o - .2), c=np.full(n, o), v=np.ones(n))
    for k, (i, val) in ov.items():
        b[k][i] = val
    return Bars("TESTUSDT", tf, ts, b["o"], b["h"], b["l"], b["c"], b["v"])


def signal(created, side="LONG", stop=98.5, tp=103.0, tf="1h", **kw):
    return Signal(key="k", symbol="TESTUSDT", tf=tf, strategy="s", origin="t", side=side, entry=100.0, stop=stop, tp=tp, atr=1.0,
                  bar_ts=created - H, grade="A", win_rate=.5, wilson=.4, profit_factor=1.5, trades=30, created_ms=created, **kw)


class StubFeed:
    def __init__(self, by_tf=None, boom=False):
        self.by_tf, self.boom, self.calls = by_tf or {}, boom, []

    def candles(self, symbol, tf, limit):
        self.calls.append((tf, limit))
        if self.boom or tf not in self.by_tf:
            raise RuntimeError("provider has no such interval")
        return self.by_tf[tf]


class StopHitInsideFirstCandle(unittest.TestCase):
    """Signal created 20 minutes into the candle after its signal bar; stop is hit 10 minutes later, price then recovers to TP."""

    def setUp(self):
        self.created = T0 + 20 * 60_000
        # 15m candles: index 2 = 00:30 candle breaks the stop and closes back at 100, index 6 = 01:30 candle reaches the TP
        self.fine = bars("15m", T0 - 2 * H, 40, M15, l_=None) if False else bars("15m", T0 - 2 * H, 40, M15, l=(10, 96.0), h=(14, 104.0))
        # equivalent 1h candles (what the old tracker used)
        self.hourly = bars("1h", T0 - 2 * H, 10, H, l=(2, 96.0), h=(3, 104.0))

    def test_same_timeframe_fallback_keeps_the_creation_candle(self):
        s = signal(self.created)
        self.assertTrue(tracking.resolve(s, self.hourly, CFG.backtest, 48))
        self.assertEqual(s.status, "sl")             # the old rule skipped this candle and reported a +1.9R win

    def test_strictly_later_candles_alone_would_have_misreported(self):
        later_only = bars("1h", T0 + H, 8, H, h=(1, 104.0))          # what the pre-5.5 tracker effectively looked at
        s = signal(self.created)
        tracking.resolve(s, later_only, CFG.backtest, 48)
        self.assertEqual(s.status, "tp")

    def test_fine_resolution_records_the_stop(self):
        s = signal(self.created)
        feed = StubFeed({"15m": self.fine})
        b = tracking.tracking_bars(feed, s, T0 + 6 * H, fallback=self.hourly)
        self.assertEqual(b.tf, "15m")
        self.assertTrue(tracking.resolve(s, b, CFG.backtest, 48))
        self.assertEqual(s.status, "sl")
        self.assertLess(s.result_r, -1.0)             # includes costs

    def test_engine_track_uses_fine_candles(self):
        eng = Engine(CFG, Store(Path(tempfile.mkdtemp())), StubFeed({"15m": self.fine}), None, None)
        book = {"open": [signal(self.created).to_dict()], "history": []}
        closed = eng._track(book, {("TESTUSDT", "1h"): self.hourly}, [], T0 + 6 * H)
        self.assertEqual([c.status for c in closed], ["sl"])
        self.assertEqual(book["open"], [])


class Details(unittest.TestCase):
    def test_gap_through_stop_fills_at_the_open(self):
        fine = bars("15m", T0, 10, M15, o=97.0, l=(1, 96.5))          # every candle opens at 97, below the 98.5 stop
        s = signal(T0 - 1)
        tracking.resolve(s, fine, CFG.backtest, 48)
        self.assertEqual(s.status, "sl")
        self.assertLess(s.result_r, -2.0)                              # (97-100)/1.5 = -2R before costs

    def test_short_side(self):
        fine = bars("15m", T0, 10, M15, h=(2, 101.8))
        s = signal(T0 - 1, side="SHORT", stop=101.5, tp=97.0)
        tracking.resolve(s, fine, CFG.backtest, 48)
        self.assertEqual(s.status, "sl")

    def test_expiry_is_time_based_across_resolutions(self):
        s = signal(T0 - 1)                                             # 1h signal expires after 48 hours = 192 x 15m
        flat = bars("15m", T0, 300, M15)
        self.assertTrue(tracking.resolve(s, flat, CFG.backtest, 48))
        self.assertEqual(s.status, "expired")
        self.assertEqual(s.closed_ms, int(flat.closed_at_ms(191)))
        s2 = signal(T0 - 1)
        self.assertFalse(tracking.resolve(s2, bars("15m", T0, 100, M15), CFG.backtest, 48))   # only 25 h elapsed

    def test_fallbacks(self):
        s = signal(T0 + 20 * 60_000)
        hourly = bars("1h", T0 - 2 * H, 10, H)
        self.assertIs(tracking.tracking_bars(StubFeed(boom=True), s, T0 + 3 * H, fallback=hourly), hourly)
        late = bars("15m", T0 + 3 * H, 20, M15)                         # starts after the signal: does not cover its life
        self.assertIs(tracking.tracking_bars(StubFeed({"15m": late}), s, T0 + 6 * H, fallback=hourly), hourly)
        self.assertIsNone(tracking.tracking_bars(StubFeed(boom=True), s, T0 + 3 * H, fallback=None))

    def test_very_old_signal_skips_fine_fetch(self):
        s = signal(T0)
        feed = StubFeed({"15m": bars("15m", T0 - H, 50, M15)})
        tracking.tracking_bars(feed, s, T0 + 400 * H, fallback=bars("1h", T0, 5, H))   # 400h = 1600 x 15m > limit
        self.assertEqual(feed.calls, [])


class ManualSeparation(unittest.TestCase):
    def test_is_manual(self):
        self.assertTrue(is_manual({"key": "MANUAL|BTCUSDT|LONG|1"}))
        self.assertTrue(is_manual({"key": "CLOUD|X"}))
        self.assertTrue(is_manual({"strategy": "desk_manual"}))
        self.assertTrue(is_manual({"meta": {"manual": True}}))
        self.assertFalse(is_manual({"key": "BTCUSDT|1h|ema_cross|LONG|1", "strategy": "ema_cross"}))

    def test_signal_roundtrips_with_meta_and_old_records(self):
        s = signal(T0, meta={"tier": "A"})
        self.assertEqual(Signal(**s.to_dict()).meta, {"tier": "A"})
        d = s.to_dict()
        d.pop("meta")
        self.assertEqual(Signal(**d).meta, {})                           # records written before 5.5 still load


class LockWait(unittest.TestCase):
    def test_lock_waits_then_times_out(self):
        import threading
        import time
        st = Store(Path(tempfile.mkdtemp()))
        got = []

        def holder():
            with st.lock():
                time.sleep(0.6)

        t = threading.Thread(target=holder)
        t.start()
        time.sleep(0.15)
        with self.assertRaises(RuntimeError):
            with st.lock():                                              # fail fast, as scheduled runs expect
                pass
        with st.lock(timeout=3):                                         # UI actions wait for the scan to finish
            got.append(1)
        t.join()
        self.assertEqual(got, [1])


if __name__ == "__main__":
    unittest.main()
