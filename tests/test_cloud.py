import json
import os
import tempfile
import unittest
from pathlib import Path

from tests import _helpers  # noqa: F401
from unified import config as cfg_mod
from unified.web import TerminalApp

ROOT = Path(__file__).resolve().parents[1]


def make_app(tmp: Path, journal=True):
    cfg = cfg_mod.load(ROOT / "config" / "config.toml", env={"STATE_DIR": str(tmp / "state"), "OPENAI_API_KEY": "sk-SECRETVALUE123456"})
    cfg.raw.setdefault("cloud", {})["publish_journal"] = journal
    app = TerminalApp(cfg, demo_data=True, config_path=ROOT / "config" / "config.toml", env_path=tmp / ".env")
    app.seed_demo()
    return app


class CloudBuild(unittest.TestCase):
    def test_site_contents_and_no_secrets(self):
        with tempfile.TemporaryDirectory() as d:
            tmp = Path(d)
            res = make_app(tmp).build_cloud_site(tmp / "site")
            site = tmp / "site"
            for f in ("index.html", "css/app.css", "js/app.js", "js/core.js", "data/snapshot.json", "data/signals.csv", "_headers", "robots.txt", "favicon.svg"):
                self.assertTrue((site / f).is_file(), f)
            self.assertEqual(res["errors"], {})
            raw = (site / "data" / "snapshot.json").read_text()
            snap = json.loads(raw)
            self.assertNotIn("SECRETVALUE", raw)
            self.assertNotIn("env_status", snap["overview"])
            self.assertNotIn("env_hints", snap["overview"])
            self.assertNotIn("execution", snap["overview"]["config"])
            self.assertEqual(snap["meta"]["mode"], "CLOUD_PAGES")
            self.assertTrue(snap["meta"]["readonly"])
            self.assertTrue(snap["built_at"].endswith("Z"))
            for section in ("tickers", "deeppocket", "watchlist", "derivatives", "correlation", "analytics"):
                self.assertIsNotNone(snap[section], section)
            hdr = (site / "_headers").read_text()
            self.assertIn("Content-Security-Policy", hdr)
            self.assertIn("/data/*", hdr)
            self.assertIn("Disallow: /", (site / "robots.txt").read_text())

    def test_journal_can_be_hidden(self):
        with tempfile.TemporaryDirectory() as d:
            tmp = Path(d)
            app = make_app(tmp, journal=False)
            app.build_cloud_site(tmp / "site")
            snap = json.loads((tmp / "site" / "data" / "snapshot.json").read_text())
            self.assertFalse(snap["journal_public"])
            self.assertEqual(snap["overview"]["signals"], {"open": [], "history": []})
            self.assertEqual(len((tmp / "site" / "data" / "signals.csv").read_text(encoding="utf-8-sig").strip().splitlines()), 1)

    def test_partial_failure_still_builds(self):
        with tempfile.TemporaryDirectory() as d:
            tmp = Path(d)
            app = make_app(tmp)
            app.watchlist_desk = lambda force=False: (_ for _ in ()).throw(RuntimeError("provider down"))
            res = app.build_cloud_site(tmp / "site")
            self.assertIn("watchlist", res["errors"])
            snap = json.loads((tmp / "site" / "data" / "snapshot.json").read_text())
            self.assertIsNone(snap["watchlist"])
            self.assertIsNotNone(snap["overview"])


if __name__ == "__main__":
    unittest.main()
