import os
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

import numpy as np

from tests import _helpers  # noqa: F401
from tests.test_tracking import CFG, H, M15, T0, StubFeed, bars, signal
from tests.test_web import ROOT, Server, WebCase
from unified import analytics as an
from unified import deeppocket as dp
from unified import journal, shadow
from unified.backtest import BacktestParams
from unified.engine import Engine
from unified.models import Signal
from unified.security import HttpError, csp
from unified.state import Store


def closed(strategy, win, n=1, tier=None):
    out = []
    for _ in range(n):
        r = {"symbol": "A", "tf": "1h", "strategy": strategy, "entry": 100, "stop": 98.5, "tp": 103, "status": "tp" if win else "sl",
             "result_r": 1.9 if win else -1.1, "created_ms": 0, "closed_ms": 1, "key": f"k{len(out)}{strategy}"}
        if tier:
            r["meta"] = {"tier": tier}
        out.append(r)
    return out


class AccuracyMath(unittest.TestCase):
    def test_wilson_and_breakeven(self):
        lo, hi = an.wilson_interval(5, 10)
        self.assertTrue(0.25 < lo < 0.30 and 0.70 < hi < 0.75)
        self.assertEqual(an.wilson_interval(0, 0), (0.0, 1.0))
        self.assertAlmostEqual(an.breakeven_win_rate(2.0, 0.0), 1 / 3)
        self.assertGreater(an.breakeven_win_rate(2.0, 0.1), 1 / 3)

    def test_verdicts_need_sample_and_clear_interval(self):
        rep = an.accuracy_report(closed("s_good", True, 30) + closed("s_good", False, 12) + closed("s_bad", True, 5) + closed("s_bad", False, 40)
                                 + closed("s_small", True, 4), [], {"strategy_summary": [{"strategy": "s_good", "win_rate": 0.55, "trades": 300}]})
        by = {r["strategy"]: r for r in rep["engine"]}
        self.assertEqual(by["s_good"]["verdict"], "above")             # 30/42 = 71 %, interval clears the ~36 % break-even
        self.assertEqual(by["s_bad"]["verdict"], "below")              # 5/45 = 11 %
        self.assertEqual(by["s_small"]["verdict"], "collecting")       # 4 trades = anecdote
        self.assertEqual(by["s_good"]["vs_backtest"], "above")
        self.assertEqual(by["s_small"]["vs_backtest"], "n/a")
        self.assertEqual(rep["engine_overall"]["n"], 4 + 30 + 12 + 5 + 40)

    def test_manual_trades_never_count_as_engine_accuracy(self):
        manual = [{**r, "key": "MANUAL|X|LONG|1", "strategy": "desk_manual"} for r in closed("x", True, 50)]
        rep = an.accuracy_report(manual + closed("s", False, 3), [], None)
        self.assertEqual(rep["engine_overall"]["n"], 3)

    def test_ideas_by_tier(self):
        rep = an.accuracy_report([], closed("idea_tier_A", True, 25, "A") + closed("idea_tier_A", False, 5, "A") + closed("idea_tier_B", True, 3, "B"))
        tiers = {t["tier"]: t for t in rep["ideas"]}
        self.assertEqual(tiers["A"]["verdict"], "above")
        self.assertEqual(tiers["B"]["verdict"], "collecting")

    def test_performance_scope(self):
        hist = closed("s", True, 3) + [{**r, "key": "MANUAL|X|LONG|9", "strategy": "desk_manual"} for r in closed("m", False, 2)]
        self.assertEqual(an.performance(hist)["total_trades"], 3)
        self.assertEqual(an.performance(hist, scope="manual")["total_trades"], 2)
        self.assertEqual(an.performance(hist, scope="all")["total_trades"], 5)


class JournalTests(unittest.TestCase):
    def setUp(self):
        self.store = Store(Path(tempfile.mkdtemp()))
        self.good = {"symbol": "btc", "side": "LONG", "entry": 100, "sl": 98, "tp2": 104, "tf": "1h"}

    def test_validation(self):
        for bad in ({**self.good, "sl": 101}, {**self.good, "tp2": 99}, {**self.good, "side": "SHORT"}, {**self.good, "symbol": "BTC/X"}, {**self.good, "entry": "abc"}):
            with self.assertRaises(HttpError):
                journal.record_manual(self.store, bad)

    def test_record_replace_and_close(self):
        a = journal.record_manual(self.store, self.good)
        self.assertEqual((a["symbol"], a["strategy"], a["meta"]["manual"]), ("BTCUSDT", "desk_manual", True))
        journal.record_manual(self.store, {**self.good, "entry": 101, "sl": 99, "tp2": 105})
        self.assertEqual(len(self.store.read("signals.json", {})["open"]), 1)               # one manual trade per coin
        key = self.store.read("signals.json", {})["open"][0]["key"]
        done = journal.close_manual(self.store, key, "tp", BacktestParams())
        self.assertGreater(done["result_r"], 1.5)
        self.assertTrue(done["meta"]["self_reported"])
        with self.assertRaises(HttpError) as cm:
            journal.close_manual(self.store, key, "tp", BacktestParams())
        self.assertEqual(cm.exception.status, 404)

    def test_engine_signals_cannot_be_closed_by_hand(self):
        eng = Signal(key="BTCUSDT|1h|ema_cross|LONG|1", symbol="BTCUSDT", tf="1h", strategy="ema_cross", origin="Northline", side="LONG", entry=100, stop=98, tp=104,
                     atr=1, bar_ts=1, grade="A", win_rate=.5, wilson=.4, profit_factor=1.5, trades=30, created_ms=1)
        self.store.write("signals.json", {"open": [eng.to_dict()], "history": [], "seen": {}})
        with self.assertRaises(HttpError) as cm:
            journal.close_manual(self.store, eng.key, "tp", BacktestParams())
        self.assertEqual(cm.exception.status, 400)

    def test_busy_journal_returns_409_not_500(self):
        started = threading.Event()

        def hold():
            with self.store.lock():
                started.set()
                time.sleep(1.5)

        t = threading.Thread(target=hold)
        t.start()
        started.wait()
        with mock.patch.object(journal, "LOCK_WAIT_S", 0.2):
            with self.assertRaises(HttpError) as cm:
                journal.record_manual(self.store, self.good)
        self.assertEqual(cm.exception.status, 409)
        t.join()

    def test_engine_live_stats_ignore_manual(self):
        eng = Engine(CFG, self.store, None, None, None)
        stats = eng._live_stats(closed("ema_cross", True, 3) + [{**r, "key": "MANUAL|X|LONG|1", "strategy": "desk_manual"} for r in closed("m", True, 5)])
        self.assertEqual(list(stats), ["A|1h|ema_cross"])


class ShadowTests(unittest.TestCase):
    def rows(self):
        return [{"symbol": "AAAUSDT", "tf": "1h", "price": 100.0, "side": "LONG", "tier": "A", "quality": 80, "bar_ts": T0 - H, "atr": 1.0, "families": ["trend", "smc"], "triggers": ["x"]},
                {"symbol": "BBBUSDT", "tf": "1h", "price": 50.0, "side": "SHORT", "tier": "B", "quality": 60, "bar_ts": T0 - H, "atr": 0.5, "families": ["trend"], "triggers": []},
                {"symbol": "CCCUSDT", "tf": "1h", "price": 10.0, "side": "LONG", "tier": "C", "quality": 30, "bar_ts": T0 - H, "atr": 0.1},
                {"symbol": "DDDUSDT", "tf": "1h", "price": 10.0, "side": "NEUTRAL", "tier": "A", "quality": 90, "bar_ts": T0 - H, "atr": 0.1}]

    def test_records_only_tradeable_tier_ab_dedupes_and_resolves(self):
        store, now = Store(Path(tempfile.mkdtemp())), T0 + 20 * 60_000
        with mock.patch.object(dp, "scan_smart_money", return_value=self.rows()):
            r1 = shadow.run(CFG, store, StubFeed(boom=True), regime_score=25.0, now_ms=now)
            r2 = shadow.run(CFG, store, StubFeed(boom=True), regime_score=25.0, now_ms=now + 60_000)
        self.assertEqual((r1["recorded"], r2["recorded"]), (2, 0))                          # C and NEUTRAL ignored; second run deduped
        book = store.read("shadow.json", {})
        a = next(o for o in book["open"] if o["symbol"] == "AAAUSDT")
        self.assertEqual((a["meta"]["tier"], a["strategy"], a["origin"]), ("A", "idea_tier_A", "Screener"))
        self.assertAlmostEqual(a["stop"], 98.5)                                              # 1.5 ATR, same plan as engine signals
        self.assertAlmostEqual(a["tp"], 103.0)                                               # 2R
        # price later reaches AAA's target on 15m candles -> the idea resolves as a win, BBB stays open
        fine = {"15m": bars("15m", T0 - 2 * H, 80, M15, h=(12, 103.4))}
        fine["15m"].symbol = "AAAUSDT"
        with mock.patch.object(dp, "scan_smart_money", return_value=[]):
            r3 = shadow.run(CFG, store, StubFeed(fine), regime_score=25.0, now_ms=T0 + 6 * H)
        self.assertEqual(r3["resolved"], 2)                                                  # StubFeed serves the same candles for every symbol: both resolve
        hist = store.read("shadow.json", {})["history"]
        self.assertTrue(all(h["status"] in ("tp", "sl", "expired") for h in hist))

    def test_regime_failure_is_not_fatal(self):
        store = Store(Path(tempfile.mkdtemp()))
        with mock.patch.object(dp, "scan_smart_money", return_value=self.rows()), mock.patch.object(dp, "compute_market_regime", side_effect=RuntimeError("down")):
            r = shadow.run(CFG, store, StubFeed(boom=True), now_ms=T0)
        self.assertFalse(r["regime_known"])
        self.assertEqual(r["recorded"], 2)


class Endpoints(WebCase):
    def test_accuracy_endpoint_and_demo_flag(self):
        s, j, _ = self.srv.json("GET", "/api/accuracy")
        self.assertEqual(s, 200)
        self.assertTrue(j["synthetic"])
        for k in ("min_sample", "breakeven_win_rate", "engine_overall", "engine", "ideas", "notes"):
            self.assertIn(k, j)
        self.assertTrue({"A", "B"} <= {t["tier"] for t in j["ideas"]})
        self.assertGreater(j["engine_overall"]["n"], 20)

    def test_track_close_and_scope(self):
        before = self.srv.json("GET", "/api/analytics")[1]["total_trades"]
        s, j, _ = self.srv.json("POST", "/api/signal/track", body={"symbol": "ETH", "side": "LONG", "entry": 100, "sl": 98, "tp2": 104, "tf": "1h"})
        self.assertEqual(s, 200)
        key = j["signal"]["key"]
        self.assertEqual(self.srv.json("POST", "/api/signal/track", body={"symbol": "ETH", "side": "LONG", "entry": 100, "sl": 102, "tp2": 104})[0], 400)
        ov = self.srv.json("GET", "/api/overview")[1]
        self.assertTrue(any(o["key"] == key and o["manual"] for o in ov["signals"]["open"]))
        s, j, _ = self.srv.json("POST", "/api/signal/close", body={"key": key, "outcome": "sl"})
        self.assertEqual(s, 200)
        self.assertLess(j["closed"]["result_r"], -1.0)
        self.assertEqual(self.srv.json("GET", "/api/analytics")[1]["total_trades"], before)            # engine scope untouched
        self.assertEqual(self.srv.json("GET", "/api/analytics?scope=manual")[1]["total_trades"], 1)
        self.assertEqual(self.srv.json("GET", "/api/analytics?scope=all")[1]["total_trades"], before + 1)
        eng_key = next(o["key"] for o in self.srv.json("GET", "/api/overview")[1]["signals"]["history"] if not o["manual"])
        self.assertIn(self.srv.json("POST", "/api/signal/close", body={"key": eng_key, "outcome": "tp"})[0], (400, 404))

    def test_auto_scan_is_opt_in(self):
        app = self.srv.app
        self.assertFalse(app.start_auto_scan(0))
        self.assertFalse(app.start_auto_scan(30))               # demo data never auto-scans
        self.assertEqual(self.srv.json("GET", "/api/status")[1]["auto_scan_minutes"], 0)


class Hardening55(unittest.TestCase):
    def test_csp_variants(self):
        self.assertNotIn("api.github.com", csp())
        self.assertIn("https://api.github.com", csp(cloud=True))
        self.assertNotIn("frame-ancestors", csp(meta=True))
        self.assertIn("frame-ancestors 'none'", csp())

    def test_cloud_index_carries_meta_csp(self):
        from tests.test_cloud import make_app
        with tempfile.TemporaryDirectory() as d:
            tmp = Path(d)
            make_app(tmp).build_cloud_site(tmp / "site")
            html = (tmp / "site" / "index.html").read_text(encoding="utf-8")
            self.assertIn('http-equiv="Content-Security-Policy"', html)
            self.assertIn("script-src 'self'", html)
            snap = __import__("json").loads((tmp / "site" / "data" / "snapshot.json").read_text())
            self.assertIsNotNone(snap["accuracy"])

    def test_kraken_funding_is_converted_from_absolute_to_fraction(self):
        def boom(*a, **k):
            raise RuntimeError("blocked")

        class R:
            ok = True

            def __init__(self, rate, mark):
                self.rate, self.mark = rate, mark

            def json(self):
                return {"tickers": [{"symbol": "PF_XBTUSD", "fundingRate": self.rate, "markPrice": self.mark}]}

        with mock.patch.object(dp.requests, "post", side_effect=boom), mock.patch.object(dp.requests, "get") as g:
            g.side_effect = lambda url, **k: R(0.6, 60000.0) if "kraken" in url else (_ for _ in ()).throw(RuntimeError("blocked"))
            score, text = dp._fetch_btc_derivatives()
            self.assertIn("Kraken", text)
            self.assertIn("+0.0080%", text)                       # 0.6 / 60000 * 8 = 8e-5 = 0.008 %
            g.side_effect = lambda url, **k: R(600.0, 60000.0) if "kraken" in url else (_ for _ in ()).throw(RuntimeError("blocked"))
            self.assertEqual(dp._fetch_btc_derivatives()[1], "Unavailable")     # a unit error must not become a trading signal


if __name__ == "__main__":
    unittest.main()
