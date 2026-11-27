import tempfile
import unittest
from pathlib import Path

from tests import _helpers  # noqa: F401
from unified.security import (
    AuditLog, Guard, HttpError, clean_text, ensure_env_token, host_only, redact, tail_mask, to_float, to_int,
    update_env_file, valid_symbol, valid_tf, validate_env_updates,
)

WEBHOOK = "https://discord.com/api/webhooks/123456789012345678/abcDEF_ghiJKL-mnopQRSTuvwx"


class Validators(unittest.TestCase):
    def test_symbol(self):
        self.assertEqual(valid_symbol("btc"), "BTCUSDT")
        self.assertEqual(valid_symbol("ethusdt"), "ETHUSDT")
        for bad in ("BTC/USDT", "BTC&x=1", "../etc", "X" * 30, "BTC USDT"):
            with self.assertRaises(HttpError):
                valid_symbol(bad)

    def test_tf_and_numbers(self):
        self.assertEqual(valid_tf("4H"), "4h")
        with self.assertRaises(HttpError):
            valid_tf("5m")
        self.assertEqual(to_int("abc" if False else "999", "limit", 240, 60, 500), 500)
        with self.assertRaises(HttpError):
            to_int("abc", "limit", 240, 60, 500)
        with self.assertRaises(HttpError):
            to_float("nan", "x")
        with self.assertRaises(HttpError):
            to_float("1e99", "x")
        self.assertEqual(to_float("1,234.5", "x"), 1234.5)

    def test_clean_text_defuses_mentions(self):
        out = clean_text("hi @everyone\x00 now")
        self.assertNotIn("@everyone", out)
        self.assertNotIn("\x00", out)


class GuardTests(unittest.TestCase):
    def h(self, host="127.0.0.1:43123", **kw):
        return {"Host": host, **kw}

    def test_host_only(self):
        self.assertEqual(host_only("127.0.0.1:43123"), "127.0.0.1")
        self.assertEqual(host_only("[::1]:43123"), "[::1]")
        self.assertEqual(host_only("LocalHost"), "localhost")

    def test_foreign_host_blocked_without_token(self):
        g = Guard()
        with self.assertRaises(HttpError) as cm:
            g.check("GET", "/api/overview", self.h("evil.trycloudflare.com"))
        self.assertEqual(cm.exception.status, 403)
        g.check("GET", "/api/overview", self.h("localhost:1"))

    def test_cross_origin_and_content_type(self):
        g = Guard()
        with self.assertRaises(HttpError) as cm:
            g.check("POST", "/api/settings", self.h(Origin="http://evil.example", **{"Content-Type": "application/json"}))
        self.assertEqual(cm.exception.status, 403)
        with self.assertRaises(HttpError) as cm:
            g.check("POST", "/api/settings", self.h(**{"Content-Type": "text/plain"}))
        self.assertEqual(cm.exception.status, 415)
        g.check("POST", "/api/risk", self.h(Origin="http://127.0.0.1:43123", **{"Content-Type": "application/json; charset=utf-8"}))

    def test_token_required_and_constant_time(self):
        g = Guard(token="s" * 24)
        h = self.h("my.pages.example")
        with self.assertRaises(HttpError) as cm:
            g.check("GET", "/api/overview", h)
        self.assertEqual(cm.exception.status, 401)
        g.check("GET", "/api/health", h)                       # public
        g.check("GET", "/api/overview", {**h, "X-Apex-Token": "s" * 24})
        g.check("GET", "/api/overview", {**h, "Authorization": "Bearer " + "s" * 24})
        g.check("GET", "/index.html", h)                       # static UI never needs a token

    def test_brute_force_lockout(self):
        g = Guard(token="t" * 24)
        for _ in range(8):
            with self.assertRaises(HttpError):
                g.check("GET", "/api/overview", self.h("x.example", **{"X-Apex-Token": "wrong"}), "1.2.3.4")
        with self.assertRaises(HttpError) as cm:
            g.check("GET", "/api/overview", self.h("x.example", **{"X-Apex-Token": "t" * 24}), "1.2.3.4")
        self.assertEqual(cm.exception.status, 429)
        g.check("GET", "/api/overview", self.h("x.example", **{"X-Apex-Token": "t" * 24}), "9.9.9.9")  # other client fine

    def test_readonly_blocks_mutations(self):
        g = Guard(readonly=True)
        for p in ("/api/scan", "/api/settings", "/api/signal/discord"):
            with self.assertRaises(HttpError) as cm:
                g.check("POST", p, self.h(**{"Content-Type": "application/json"}))
            self.assertEqual(cm.exception.status, 403)
        g.check("POST", "/api/risk", self.h(**{"Content-Type": "application/json"}))


class EnvWriter(unittest.TestCase):
    def test_validation_rejects_injection(self):
        with self.assertRaises(HttpError):
            validate_env_updates({"DISCORD_WEBHOOK_URL": WEBHOOK + "\nEXECUTE=true"})
        with self.assertRaises(HttpError):
            validate_env_updates({"DISCORD_WEBHOOK_URL": "https://attacker.example/hook"})
        with self.assertRaises(HttpError):
            validate_env_updates({"OPENAI_API_KEY": 'abc"; rm -rf /'})
        ok = validate_env_updates({"DISCORD_WEBHOOK_URL": WEBHOOK, "UNKNOWN_KEY": "x", "EXECUTE": True, "OPENAI_API_KEY": ""})
        self.assertEqual(set(ok), {"DISCORD_WEBHOOK_URL", "EXECUTE"})
        self.assertEqual(ok["EXECUTE"], "true")

    def test_error_never_echoes_value(self):
        try:
            validate_env_updates({"OPENAI_API_KEY": "bad value with spaces"})
        except HttpError as e:
            self.assertNotIn("bad value", e.message)

    def test_update_preserves_comments_and_is_atomic(self):
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / ".env"
            p.write_text("# my notes\nOPENAI_API_KEY=old\nOTHER=keep\n", encoding="utf-8")
            changed = update_env_file(p, {"OPENAI_API_KEY": "newkey12345", "GOOGLE_API_KEY": "gkey123456"})
            txt = p.read_text()
            self.assertEqual(sorted(changed), ["GOOGLE_API_KEY", "OPENAI_API_KEY"])
            self.assertIn("# my notes", txt)
            self.assertIn("OTHER=keep", txt)
            self.assertIn('OPENAI_API_KEY="newkey12345"', txt)
            self.assertEqual(txt.count("OPENAI_API_KEY"), 1)
            update_env_file(p, {"GOOGLE_API_KEY": None})
            self.assertNotIn("GOOGLE_API_KEY", p.read_text())
            self.assertEqual([x.name for x in Path(d).iterdir()], [".env"])  # no temp files left

    def test_token_is_created_once(self):
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / ".env"
            t1 = ensure_env_token(p)
            self.assertGreaterEqual(len(t1), 24)
            self.assertEqual(ensure_env_token(p), t1)


class Misc(unittest.TestCase):
    def test_redact_and_mask(self):
        self.assertEqual(redact("key=abcdef123456 fail", ["abcdef123456"]), "key=*** fail")
        self.assertEqual(tail_mask("abcdefghijklmnop"), "••••mnop")
        self.assertNotIn("abcd", tail_mask("abcdefghijklmnop"))

    def test_audit_log(self):
        with tempfile.TemporaryDirectory() as d:
            a = AuditLog(Path(d) / "audit.log", max_bytes=400)
            for i in range(20):
                a.write("scan", True, "127.0.0.1", f"n={i}")
            tail = a.tail(5)
            self.assertEqual(tail[0]["detail"], "n=19")
            self.assertTrue((Path(d) / "audit.log.1").exists())  # rotated


if __name__ == "__main__":
    unittest.main()
