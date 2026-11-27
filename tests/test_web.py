"""End-to-end HTTP tests: a real server on an ephemeral port, synthetic data, throw-away state/.env."""
import gzip
import http.client
import json
import os
import tempfile
import threading
import time
import unittest
from pathlib import Path

from tests import _helpers  # noqa: F401
from unified import config as cfg_mod
from unified.web import TTLCache, TerminalApp, create_server

ROOT = Path(__file__).resolve().parents[1]
WEBHOOK = "https://discord.com/api/webhooks/123456789012345678/abcDEF_ghiJKL-mnopQRSTuvwx"
SECRET_KEY = "SUPERSECRETKEY1234567890"


class Server:
    def __init__(self, tmp: Path, token="", readonly=False, demo=True):
        self.tmp = tmp
        os.environ["STATE_DIR"] = str(tmp / "state")
        cfg = cfg_mod.load(ROOT / "config" / "config.toml", env={"STATE_DIR": str(tmp / "state")})
        self.env_path = tmp / ".env"
        self.httpd, self.app = create_server(cfg, "127.0.0.1", 0, demo_data=demo, token=token, readonly=readonly,
                                             config_path=ROOT / "config" / "config.toml", env_path=self.env_path)
        self.port = self.httpd.server_address[1]
        self.thread = threading.Thread(target=self.httpd.serve_forever, daemon=True)
        self.thread.start()

    def req(self, method, path, headers=None, body=None, host=None):
        c = http.client.HTTPConnection("127.0.0.1", self.port, timeout=60)
        c.putrequest(method, path, skip_host=True, skip_accept_encoding=True)
        c.putheader("Host", host or f"127.0.0.1:{self.port}")
        data = None
        h = dict(headers or {})
        if body is not None:
            data = json.dumps(body).encode() if not isinstance(body, bytes) else body
            h.setdefault("Content-Type", "application/json")
            h["Content-Length"] = str(len(data))
        for k, v in h.items():
            c.putheader(k, v)
        c.endheaders(data)
        r = c.getresponse()
        raw = r.read()
        hdrs = {k.lower(): v for k, v in r.getheaders()}
        if hdrs.get("content-encoding") == "gzip":
            raw = gzip.decompress(raw)
        c.close()
        return r.status, hdrs, raw

    def json(self, method, path, **kw):
        s, h, raw = self.req(method, path, **kw)
        return s, json.loads(raw.decode()), h

    def close(self):
        self.httpd.shutdown()
        self.httpd.server_close()


class WebCase(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls._tmp = tempfile.TemporaryDirectory()
        cls._env_backup = dict(os.environ)
        cls.srv = Server(Path(cls._tmp.name))

    @classmethod
    def tearDownClass(cls):
        cls.srv.close()
        os.environ.clear()
        os.environ.update(cls._env_backup)
        cls._tmp.cleanup()


class CoreApi(WebCase):
    def test_health_booleans_are_real_booleans(self):
        s, j, _ = self.srv.json("GET", "/api/health")
        self.assertEqual(s, 200)
        self.assertIs(j["ok"], True)
        self.assertIs(j["auth_required"], False)

    def test_overview_shape_and_no_secrets(self):
        s, j, _ = self.srv.json("GET", "/api/overview")
        self.assertEqual(s, 200)
        self.assertIs(j["scan_busy"], False)
        self.assertGreater(j["summary"]["tested"], 0)
        self.assertEqual(j["mode"], "DEMO_DATA")
        self.assertIn("meta", j)
        self.assertNotIn("env_masked", j)

    def test_demo_state_is_isolated(self):
        state = Path(self.srv.tmp) / "state"
        self.assertFalse((state / "leaderboard.json").exists())
        self.assertTrue((state / "demo" / "leaderboard.json").exists())

    def test_meta_is_single_source_of_truth_for_tape(self):
        _, meta, _ = self.srv.json("GET", "/api/meta")
        _, tick, _ = self.srv.json("GET", "/api/tickers")
        self.assertEqual([t["symbol"] for t in tick["tickers"]], meta["tape"])
        self.assertTrue(all(t["price"] > 0 for t in tick["tickers"]))

    def test_candles_orderbook_and_validation(self):
        s, j, _ = self.srv.json("GET", "/api/candles?symbol=btc&tf=1h&limit=100")
        self.assertEqual(s, 200)
        self.assertEqual(j["symbol"], "BTCUSDT")
        self.assertEqual(len(j["bars"]), 100)
        self.assertEqual(self.srv.json("GET", "/api/candles?symbol=BTCUSDT&limit=abc")[0], 400)
        self.assertEqual(self.srv.json("GET", "/api/candles?symbol=BTC/USDT")[0], 400)
        self.assertEqual(self.srv.json("GET", "/api/candles?symbol=BTCUSDT&tf=7m")[0], 400)
        s, ob, _ = self.srv.json("GET", "/api/orderbook?symbol=ETHUSDT")
        self.assertEqual(s, 200)
        self.assertTrue(ob["bids"] and ob["asks"])

    def test_radar_watchlist_derivatives_correlation(self):
        for path in ("/api/deeppocket?tf=1h", "/api/watchlist", "/api/derivatives"):
            s, j, _ = self.srv.json("GET", path)
            self.assertEqual(s, 200, path)
            self.assertIn("_meta", j)
        s, c, _ = self.srv.json("GET", "/api/correlation?tf=1h")
        self.assertEqual(s, 200)
        self.assertGreaterEqual(len(c["symbols"]), 8)
        self.assertEqual(len(c["matrix"]), len(c["symbols"]))

    def test_risk_endpoint(self):
        s, j, _ = self.srv.json("POST", "/api/risk", body={"equity": 10000, "risk_pct": 1, "entry": 100, "stop": 95, "tp": 110, "leverage": 10})
        self.assertEqual(s, 200)
        self.assertAlmostEqual(j["risk_amount"], 100, places=2)
        s, j, _ = self.srv.json("POST", "/api/risk", body={"equity": 10000, "entry": 100, "stop": 100})
        self.assertEqual(s, 400)
        s, j, _ = self.srv.json("POST", "/api/risk", body={"equity": "abc", "entry": 100, "stop": 99})
        self.assertEqual(s, 400)

    def test_gzip_and_csv_export(self):
        c = http.client.HTTPConnection("127.0.0.1", self.srv.port, timeout=30)
        c.request("GET", "/api/overview", headers={"Accept-Encoding": "gzip"})
        r = c.getresponse()
        self.assertEqual(r.getheader("Content-Encoding"), "gzip")
        json.loads(gzip.decompress(r.read()))
        s, h, raw = self.srv.req("GET", "/api/export.csv")
        self.assertEqual(s, 200)
        self.assertTrue(raw.startswith(b"\xef\xbb\xbfStatus,Symbol"))
        self.assertIn("text/csv", h["content-type"])

    def test_analytics_endpoint(self):
        s, j, _ = self.srv.json("GET", "/api/analytics")
        self.assertEqual(s, 200)
        for k in ("total_trades", "win_rate", "profit_factor", "max_drawdown_r", "equity_curve", "by_strategy", "outcomes"):
            self.assertIn(k, j)

    def test_selftest_never_touches_real_state(self):
        live = TerminalApp(cfg_mod.load(ROOT / "config" / "config.toml", env={"STATE_DIR": str(Path(self.srv.tmp) / "live_state")}),
                           demo_data=False, config_path=ROOT / "config" / "config.toml", env_path=Path(self.srv.tmp) / ".env2")
        res = live.run_selftest()
        self.assertEqual(res["status"], "ok")
        self.assertFalse((Path(self.srv.tmp) / "live_state" / "leaderboard.json").exists())

    def test_unknown_route_and_method(self):
        self.assertEqual(self.srv.json("GET", "/api/nope")[0], 404)
        self.assertEqual(self.srv.json("PUT", "/api/scan", body={})[0], 405)
        s, j, _ = self.srv.json("POST", "/api/scan", headers={"Content-Type": "application/json"}, body=b"{not json")
        self.assertEqual(s, 400)


class Hardening(WebCase):
    def test_security_headers_and_strict_csp(self):
        s, h, body = self.srv.req("GET", "/")
        self.assertEqual(s, 200)
        csp = h["content-security-policy"]
        self.assertIn("script-src 'self'", csp)
        self.assertNotIn("unsafe-inline'", csp.split("script-src")[1].split(";")[0])
        self.assertEqual(h["x-frame-options"], "DENY")
        self.assertEqual(h["x-content-type-options"], "nosniff")
        html = body.decode()
        self.assertNotIn("onclick=", html)
        self.assertNotRegex(html, r"<script(?![^>]*\ssrc=)[^>]*>")   # no inline <script>

    def test_static_files_and_traversal(self):
        self.assertEqual(self.srv.req("GET", "/js/app.js")[0], 200)
        self.assertEqual(self.srv.req("GET", "/css/app.css")[0], 200)
        for p in ("/../src/unified/web.py", "/%2e%2e/%2e%2e/etc/passwd", "/js/../../config/config.toml", "/..%5c..%5cweb.py", "/js/", "/web.py", "/js/app.js%00.png"):
            self.assertEqual(self.srv.req("GET", p)[0], 404, p)

    def test_etag_304(self):
        _, h, _ = self.srv.req("GET", "/js/core.js")
        s, _, _ = self.srv.req("GET", "/js/core.js", headers={"If-None-Match": h["etag"]})
        self.assertEqual(s, 304)

    def test_foreign_host_blocked(self):
        self.assertEqual(self.srv.req("GET", "/api/overview", host="attacker.example")[0], 403)
        self.assertEqual(self.srv.req("GET", "/api/health", host="abc.trycloudflare.com")[0], 403)

    def test_csrf_blocked_and_env_untouched(self):
        evil = {"DISCORD_WEBHOOK_URL": WEBHOOK}
        s, _, _ = self.srv.req("POST", "/api/settings", headers={"Origin": "http://evil.example", "Content-Type": "application/json"}, body=evil)
        self.assertEqual(s, 403)
        s, _, _ = self.srv.req("POST", "/api/settings", headers={"Content-Type": "text/plain"}, body=json.dumps(evil).encode())
        self.assertEqual(s, 415)
        self.assertFalse(self.srv.env_path.exists())

    def test_settings_injection_rejected(self):
        for bad in ({"DISCORD_WEBHOOK_URL": WEBHOOK + "\nEXECUTE=true\nBINANCE_API_KEY=x"}, {"DISCORD_WEBHOOK_URL": "https://attacker.example/x"},
                    {"OPENAI_API_KEY": "abc\nEXECUTE=true"}):
            s, j, _ = self.srv.json("POST", "/api/settings", body=bad)
            self.assertEqual(s, 400, bad)
            self.assertNotIn("attacker", json.dumps(j))
        self.assertFalse(self.srv.env_path.exists())

    def test_settings_roundtrip_hides_secrets(self):
        s, j, _ = self.srv.json("POST", "/api/settings", body={"OPENAI_API_KEY": SECRET_KEY, "DISCORD_WEBHOOK_URL": WEBHOOK})
        self.assertEqual(s, 200)
        self.assertEqual(sorted(j["updated"]), ["DISCORD_WEBHOOK_URL", "OPENAI_API_KEY"])
        self.assertIn(SECRET_KEY, self.srv.env_path.read_text())
        _, raw, _ = self.srv.req("GET", "/api/overview")[0], self.srv.req("GET", "/api/overview")[2], None
        text = raw.decode()
        self.assertNotIn(SECRET_KEY, text)
        self.assertNotIn("abcDEF_ghiJKL", text)
        ov = json.loads(text)
        self.assertEqual(ov["env_status"]["OPENAI_API_KEY"], "set")
        self.assertTrue(ov["env_hints"]["OPENAI_API_KEY"].endswith(SECRET_KEY[-4:]))
        self.assertNotIn(SECRET_KEY[:8], ov["env_hints"]["OPENAI_API_KEY"])
        # audit log records the action but never the value
        _, audit, _ = self.srv.json("GET", "/api/audit")
        blob = json.dumps(audit)
        self.assertIn("settings", blob)
        self.assertNotIn(SECRET_KEY, blob)

    def test_execute_requires_keys(self):
        s, j, _ = self.srv.json("POST", "/api/settings", body={"EXECUTE": True})
        self.assertEqual(s, 400)
        self.assertIn("Binance", j["error"])

    def test_oversized_body(self):
        s, _, _ = self.srv.req("POST", "/api/risk", body=b'{"x":"' + b"a" * 70_000 + b'"}')
        self.assertEqual(s, 413)


class TokenMode(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self._env = dict(os.environ)
        self.tok = "T" * 32
        self.srv = Server(Path(self._tmp.name), token=self.tok)

    def tearDown(self):
        self.srv.close()
        os.environ.clear()
        os.environ.update(self._env)
        self._tmp.cleanup()

    def test_api_requires_token_ui_does_not(self):
        pub = "abc.trycloudflare.com"
        self.assertEqual(self.srv.req("GET", "/", host=pub)[0], 200)
        s, j, _ = self.srv.json("GET", "/api/health", host=pub)
        self.assertEqual((s, j["auth_required"]), (200, True))
        self.assertEqual(self.srv.req("GET", "/api/overview", host=pub)[0], 401)
        self.assertEqual(self.srv.req("GET", "/api/overview", host=pub, headers={"X-Apex-Token": "wrong"})[0], 401)
        self.assertEqual(self.srv.req("GET", "/api/overview", host=pub, headers={"X-Apex-Token": self.tok})[0], 200)
        s, _, _ = self.srv.req("POST", "/api/auth/verify", host=pub, headers={"X-Apex-Token": self.tok}, body={})
        self.assertEqual(s, 200)

    def test_refuses_remote_bind_without_token(self):
        cfg = cfg_mod.load(ROOT / "config" / "config.toml", env={"STATE_DIR": str(Path(self._tmp.name) / "s2")})
        with self.assertRaises(ValueError):
            create_server(cfg, "0.0.0.0", 0, demo_data=True, token="")


class ReadOnlyMode(unittest.TestCase):
    def test_mutations_blocked_reads_allowed(self):
        with tempfile.TemporaryDirectory() as d:
            env = dict(os.environ)
            srv = Server(Path(d), readonly=True)
            try:
                for p in ("/api/scan", "/api/settings", "/api/signal/discord", "/api/briefing/discord"):
                    self.assertEqual(srv.req("POST", p, body={})[0], 403, p)
                self.assertEqual(srv.req("GET", "/api/overview")[0], 200)
                self.assertEqual(srv.req("POST", "/api/risk", body={"equity": 1000, "entry": 10, "stop": 9})[0], 200)
            finally:
                srv.close()
                os.environ.clear()
                os.environ.update(env)


class ScanAudit(WebCase):
    def test_scan_runs_and_is_audited(self):
        s, j, _ = self.srv.json("POST", "/api/scan", body={"force_rank": False, "dry_run": True})
        self.assertEqual(s, 200)
        self.assertIn(j["status"], ("ok", "error", "busy"))
        _, audit, _ = self.srv.json("GET", "/api/audit")
        self.assertTrue(any(e["action"] == "scan" for e in audit["entries"]))


class CacheTests(unittest.TestCase):
    def test_ttl_single_flight_and_stale_on_error(self):
        c = TTLCache()
        calls = []

        def fn():
            calls.append(1)
            time.sleep(0.05)
            return {"v": len(calls)}

        out = []
        ts = [threading.Thread(target=lambda: out.append(c.get("k", 10, fn)[0])) for _ in range(5)]
        [t.start() for t in ts]
        [t.join() for t in ts]
        self.assertEqual(len(calls), 1)                       # single flight
        self.assertTrue(all(o == {"v": 1} for o in out))

        def boom():
            raise RuntimeError("provider down")

        val, age, stale = c.get("k", 0.0, boom)               # expired + failing -> stale value, not an error
        self.assertEqual(val, {"v": 1})
        self.assertTrue(stale)
        with self.assertRaises(RuntimeError):
            c.get("never-cached", 1, boom)
        self.assertEqual(c.stats()["stale_served"], 1)


if __name__ == "__main__":
    unittest.main()
