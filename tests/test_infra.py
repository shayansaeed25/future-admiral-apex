import json
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import numpy as np

from tests import _helpers  # noqa: F401
from unified import data as data_mod
from unified.config import load
from unified.models import Signal
from unified.notify import Discord
from unified.state import Store


class R:
    def __init__(self, status=200, body=None):
        self.status_code, self._b = status, body or {}

    def json(self):
        return self._b


class Sess:
    def __init__(self, responses):
        self.responses, self.posts = list(responses), []

    def post(self, url, json=None, timeout=0):
        self.posts.append(json)
        return self.responses.pop(0)


def signal():
    return Signal(key="k", symbol="BTCUSDT", tf="1h", strategy="ema_cross", origin="Northline", side="LONG", entry=100.0,
                  stop=97.0, tp=106.0, atr=2.0, bar_ts=0, grade="A", win_rate=.6, wilson=.5, profit_factor=1.6, trades=30, created_ms=0)


class Notify(unittest.TestCase):
    def test_retries_on_429_then_succeeds(self):
        s = Sess([R(429, {"retry_after": 0.01}), R(204)])
        with mock.patch("time.sleep"):
            self.assertTrue(Discord("https://x/hook", s).signal(signal()))
        self.assertEqual(len(s.posts), 2)

    def test_hard_failure_returns_false_without_raising(self):
        s = Sess([R(404)])
        d = Discord("https://x/hook", s)
        self.assertFalse(d.signal(signal()))
        self.assertEqual(d.failed, 1)

    def test_disabled_without_webhook(self):
        self.assertFalse(Discord("").signal(signal()))

    def test_signal_embed_content(self):
        s = Sess([R(204)])
        Discord("https://x/hook", s).signal(signal(), "✅ filled")
        emb = s.posts[0]["embeds"][0]
        text = json.dumps(emb)
        for needle in ("LONG", "BTCUSDT", "97.00", "106.00", "ema_cross", "Not financial advice", "filled"):
            self.assertIn(needle, text)

    def test_heartbeat_handles_empty_run(self):
        s = Sess([R(204)])
        self.assertTrue(Discord("https://x/hook", s).heartbeat({"signals": 0, "timeframes": ["1h"]}))


class StateStore(unittest.TestCase):
    def test_roundtrip_and_corrupt_recovery(self):
        with tempfile.TemporaryDirectory() as d:
            st = Store(Path(d))
            st.write("a.json", {"x": 1})
            self.assertEqual(st.read("a.json", None), {"x": 1})
            st.path("a.json").write_text("{broken")
            self.assertEqual(st.read("a.json", "fallback"), "fallback")
            self.assertTrue(st.path("a.json.corrupt").exists())

    def test_second_run_cannot_take_the_lock(self):
        with tempfile.TemporaryDirectory() as d:
            a, b = Store(Path(d)), Store(Path(d))
            with a.lock():
                with self.assertRaises(RuntimeError):
                    with b.lock():
                        pass
            with b.lock():
                pass


class Config(unittest.TestCase):
    def test_execute_needs_flag_and_keys(self):
        c = load("config/config.toml", env={})
        self.assertFalse(c.execute)
        c = load("config/config.toml", env={"EXECUTE": "true"})
        self.assertFalse(c.execute, "no keys -> still signal-only")
        c = load("config/config.toml", env={"EXECUTE": "true", "BINANCE_API_KEY": "a", "BINANCE_API_SECRET": "b"})
        self.assertTrue(c.execute)

    def test_secrets_never_in_config_file(self):
        lines = [l.split("#")[0].lower() for l in Path("config/config.toml").read_text().splitlines()]
        code = "\n".join(lines)
        for bad in ("discord.com/api/webhooks", "api_secret", "api_key", "webhook"):
            self.assertNotIn(bad, code)


class DotEnv(unittest.TestCase):
    def test_reads_values_bom_quotes_and_keeps_real_env(self):
        import os
        from unified.config import load_dotenv
        with tempfile.TemporaryDirectory() as d:
            f = Path(d) / ".env"
            f.write_bytes("\ufeff# comment\nNL_T1=abc\nNL_T2 = \"quoted\"\nNL_T3=\nNL_T4=fromfile\n".encode("utf-8"))
            os.environ["NL_T4"] = "real"
            try:
                load_dotenv(f)
                self.assertEqual(os.environ["NL_T1"], "abc")
                self.assertEqual(os.environ["NL_T2"], "quoted")
                self.assertNotIn("NL_T3", os.environ)
                self.assertEqual(os.environ["NL_T4"], "real")
            finally:
                for k in ("NL_T1", "NL_T2", "NL_T3", "NL_T4"):
                    os.environ.pop(k, None)


class Data(unittest.TestCase):
    def test_unclosed_candle_is_dropped(self):
        import time
        now = int(time.time() * 1000)
        rows = [[now - (80 - i) * 3_600_000, 1, 2, 0.5, 1, 10, now - (80 - i) * 3_600_000 + 3_599_999] for i in range(60)]
        rows.append([now - 1000, 1, 2, 0.5, 1, 10, now + 3_000_000])     # still forming
        bars = data_mod._to_bars("X", "1h", rows)
        self.assertEqual(len(bars), 60)

    def test_provider_fallback_on_geo_block(self):
        class Blocked:
            name = "blocked"
            def universe(self, n): raise data_mod.DataError("HTTP 451")
            def candles(self, *a): raise data_mod.DataError("HTTP 451")
            def prices(self, s): raise data_mod.DataError("HTTP 451")

        from unified.synth import make_bars

        class Good:
            name = "good"
            def universe(self, n): return ["AAAUSDT"]
            def candles(self, s, tf, limit): return make_bars(s, tf, 200)
            def prices(self, s): return {"AAAUSDT": 1.0}

        feed = data_mod.Feed([Blocked(), Good()], ["FALL"])
        self.assertEqual(feed.universe(5), ["AAAUSDT"])
        self.assertEqual(feed.active.name, "good")
        out = feed.fetch_all(["AAAUSDT"], ["1h"], 200)
        self.assertIn(("AAAUSDT", "1h"), out)

    def test_total_failure_uses_static_universe(self):
        class Dead:
            name = "dead"
            def universe(self, n): raise data_mod.DataError("down")
        feed = data_mod.Feed([Dead()], ["BTCUSDT", "ETHUSDT"])
        self.assertEqual(feed.universe(2), ["BTCUSDT", "ETHUSDT"])
        self.assertTrue(feed.errors)


if __name__ == "__main__":
    unittest.main()
