import io
import json
import os
import tempfile
import time
import unittest
from contextlib import redirect_stdout
from pathlib import Path

from tests import _helpers  # noqa: F401
from tests._desk_helpers import H, market
from tests.test_cloud import make_app
from tests.test_web import ROOT, Server, WebCase
from unified import cli, config as C, desk
from unified.engine import Engine
from unified.security import HttpError
from unified.state import Store
from unified.web import TerminalApp

SYMS = ["AAAUSDT", "BBBUSDT", "CCCUSDT"]


class DemoDesk(WebCase):
    def test_demo_desk_is_a_real_replay_on_synthetic_data(self):
        s, v, _ = self.srv.json("GET", "/api/desk")
        self.assertEqual(s, 200)
        self.assertTrue(v["synthetic"])
        self.assertGreater(v["kpis"]["trades"], 5)
        self.assertGreater(v["kpis"]["longs"]["n"], 0)
        self.assertGreater(v["kpis"]["shorts"]["n"], 0)
        self.assertEqual(v["status"]["state"], "RUNNING")
        self.assertTrue(v["log"] and v["seeds"] and v["curve"])
        ident = v["account"]["start"] + v["account"]["realized"] + v["account"]["unrealized"]
        self.assertAlmostEqual(ident, v["account"]["equity"], delta=0.05)

    def test_demo_desk_cannot_be_driven(self):
        self.assertEqual(self.srv.json("POST", "/api/desk/tick", body={})[0], 400)
        self.assertEqual(self.srv.json("POST", "/api/desk/control", body={"action": "reset", "confirm": True})[0], 400)

    def test_desk_state_never_leaks_into_real_state_dir(self):
        self.assertFalse((Path(self.srv.tmp) / "state" / "desk.json").exists())
        self.assertTrue((Path(self.srv.tmp) / "state" / "demo" / "desk.json").exists())


class LiveDesk(unittest.TestCase):
    """A real (non-demo) app whose market data is a replayed synthetic market."""

    def setUp(self):
        self._env = dict(os.environ)
        self.tmp = Path(tempfile.mkdtemp())
        os.environ["STATE_DIR"] = str(self.tmp / "state")
        cfg = C.load(ROOT / "config" / "config.toml", env={"STATE_DIR": str(self.tmp / "state")})
        cfg.raw["desk"] = {**cfg.raw.get("desk", {}), "symbols": SYMS, "discord": "off"}
        self.app = TerminalApp(cfg, demo_data=False, config_path=ROOT / "config" / "config.toml", env_path=self.tmp / ".env")
        series, self.end = market(SYMS, days=45, seed0=3)
        self.feed = desk.ReplayFeed(series)
        self.feed.now_ms = self.end - 2 * 24 * H
        self.app._shared_feed = self.feed

    def tearDown(self):
        self.app.stop_desk_worker()
        os.environ.clear()
        os.environ.update(self._env)

    def test_tick_control_and_view(self):
        r = self.app.desk_tick(force_rank=True)
        self.assertIn("equity", r)
        self.assertGreater(self.app.desk_view()["status"]["combos"], 0)
        self.app.desk_control({"action": "pause"})
        self.assertEqual(self.app.desk_view()["status"]["state"], "PAUSED")
        self.app.desk_control({"action": "resume"})
        with self.assertRaises(HttpError):
            self.app.desk_control({"action": "reset"})                                   # needs confirm=true
        self.app.desk_control({"action": "reset", "confirm": True})
        self.assertEqual(self.app.desk_view()["kpis"]["trades"], 0)

    def test_worker_runs_ticks_in_process(self):
        self.assertTrue(self.app.start_desk_worker(seconds=1))
        self.assertFalse(self.app.start_desk_worker(seconds=1))                          # already running
        deadline = time.time() + 20
        while time.time() < deadline and self.app.desk_view()["status"]["ticks"] < 1:
            time.sleep(0.3)
        self.assertGreaterEqual(self.app.desk_view()["status"]["ticks"], 1)
        self.assertTrue(self.app.status()["desk_worker"])


class Plumbing(unittest.TestCase):
    def test_readonly_blocks_desk_actions(self):
        with tempfile.TemporaryDirectory() as d:
            env = dict(os.environ)
            srv = Server(Path(d), readonly=True)
            try:
                self.assertEqual(srv.req("POST", "/api/desk/tick", body={})[0], 403)
                self.assertEqual(srv.req("POST", "/api/desk/control", body={"action": "pause"})[0], 403)
                self.assertEqual(srv.req("GET", "/api/desk")[0], 200)
            finally:
                srv.close()
                os.environ.clear()
                os.environ.update(env)

    def test_cloud_build_ships_desk_and_keeps_the_workers_file(self):
        with tempfile.TemporaryDirectory() as d:
            tmp = Path(d)
            (tmp / "site" / "data").mkdir(parents=True)
            (tmp / "site" / "data" / "desk.json").write_text('{"keep": "me"}')
            make_app(tmp).build_cloud_site(tmp / "site")
            snap = json.loads((tmp / "site" / "data" / "snapshot.json").read_text())
            self.assertGreater(snap["desk"]["kpis"]["trades"], 0)
            self.assertEqual((tmp / "site" / "data" / "desk.json").read_text(), '{"keep": "me"}')

    def test_cli_status_export_reset(self):
        with tempfile.TemporaryDirectory() as d:
            env = dict(os.environ)
            os.environ["STATE_DIR"] = d
            try:
                cfg = C.load(ROOT / "config" / "config.toml", env={"STATE_DIR": d})

                class A:                                    # minimal argparse namespace
                    action, yes, out, export, force_rank, every, days = "status", False, str(Path(d) / "out" / "desk.json"), "", False, 0, 2.0

                buf = io.StringIO()
                with redirect_stdout(buf):
                    self.assertEqual(cli.cmd_desk(A, cfg), 0)
                self.assertIn("state IDLE", buf.getvalue())
                A.action = "export"
                with redirect_stdout(io.StringIO()):
                    cli.cmd_desk(A, cfg)
                self.assertEqual(json.loads(Path(A.out).read_text())["status"]["state"], "IDLE")
                A.action = "reset"
                self.assertEqual(cli.cmd_desk(A, cfg), 2)    # refuses without --yes
            finally:
                os.environ.clear()
                os.environ.update(env)


class Heartbeat(unittest.TestCase):
    class Spy:
        def __init__(self):
            self.n = 0

        def heartbeat(self, run):
            self.n += 1

        def result(self, s):
            pass

    def beat(self, mode, runs):
        cfg = C.load(ROOT / "config" / "config.toml", env={"STATE_DIR": tempfile.mkdtemp()})
        cfg.live["heartbeat"] = mode
        spy = self.Spy()
        eng = Engine(cfg, Store(Path(tempfile.mkdtemp())), None, spy, None)
        for r in runs:
            eng._finish(dict(r), False)
        return spy.n

    def test_modes(self):
        quiet, hit, err = {"signals": 0, "status": "ok"}, {"signals": 2, "status": "ok"}, {"signals": 0, "status": "error"}
        self.assertEqual(self.beat("signals", [quiet, quiet]), 0)          # the new default: silence unless something happened
        self.assertEqual(self.beat("signals", [quiet, hit]), 1)
        self.assertEqual(self.beat("always", [quiet, quiet]), 2)           # the old, noisy default
        self.assertEqual(self.beat("daily", [quiet, quiet, quiet]), 1)     # one summary per day
        self.assertEqual(self.beat("never", [quiet, hit]), 0)
        for mode in ("signals", "daily"):
            self.assertGreaterEqual(self.beat(mode, [err]), 1)


if __name__ == "__main__":
    unittest.main()
