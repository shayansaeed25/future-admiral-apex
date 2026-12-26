from __future__ import annotations

import argparse
import json
import logging
import os
import sys
import tempfile
import time
from pathlib import Path

from . import __version__
from . import ranking, report as report_mod, web as web_mod
from .backtest import stats as bt_stats, run as bt_run
from .config import Settings, load
from .data import PROVIDERS, Feed, _session
from .engine import Engine
from .executor import BinanceDemo, BinanceError
from .notify import Discord
from .security import ensure_env_token, make_token
from .state import Store
from .strategies import STRATEGIES, get as get_strategies


def _build_feed(cfg: Settings) -> Feed:
    sess = _session()
    provs = [PROVIDERS[n](sess, cfg.universe.get("exclude", [])) for n in cfg.universe["data_providers"]]
    return Feed(provs, list(cfg.universe["fallback"]))


def _build(cfg: Settings, feed=None, discord=None):
    store = Store(cfg.state_dir)
    feed = feed or _build_feed(cfg)
    discord = discord or Discord(cfg.discord_webhook)
    executor = BinanceDemo(cfg.api_key, cfg.api_secret) if cfg.execute else None
    return Engine(cfg, store, feed, discord, executor), store


def _table(cards) -> str:
    lines = [f"{'symbol':<10}{'tf':<4}{'strategy':<20}{'WR':>5}{'WRlb':>6}{'PF':>6}{'exp R':>7}{'n':>4}  {'holdout':<12}"]
    for c in cards:
        a, h = c["all"], c["hold"]
        lines.append(f"{c['symbol']:<10}{c['tf']:<4}{c['strategy']:<20}{a['win_rate']:>5.0%}{a['wilson']:>6.0%}{a['pf']:>6.2f}"
                     f"{a['expectancy']:>7.2f}{a['n']:>4}  PF{h['pf']:.2f}/{h['n']}")
    return "\n".join(lines)


def cmd_serve(a, cfg):
    token = (a.token or os.environ.get("APEX_ACCESS_TOKEN", "")).strip()
    readonly = a.readonly or os.environ.get("APEX_READONLY", "").strip().lower() in ("1", "true", "yes", "on")
    extra = tuple(a.allow_host or ()) + tuple(h for h in os.environ.get("APEX_ALLOWED_HOSTS", "").split(",") if h.strip())
    if not web_mod.is_loopback(a.host) and not token:
        print("Refusing to listen on a non-loopback address without an access token.\n"
              "Run `python -m unified token --save` (or set APEX_ACCESS_TOKEN) first.", file=sys.stderr)
        return 2
    web_mod.serve(cfg, host=a.host, port=a.port, open_browser=a.open, demo_data=a.demo_data, token=token,
                  readonly=readonly, extra_hosts=extra, config_path=a.config, desk_worker=a.desk)
    return 0


def cmd_token(a, cfg):
    """Create (or show) the access token used when the terminal is exposed through a tunnel / VPS."""
    env_path = Path(a.config).resolve().parent.parent / ".env"
    tok = ensure_env_token(env_path) if a.save else make_token()
    print(tok)
    return 0


def cmd_doctor(a, cfg):
    """Local health check: python, dependencies, config, secrets hygiene, state directory."""
    import importlib
    import os as _os
    rows = []
    rows.append(("python >= 3.11", sys.version_info >= (3, 11), sys.version.split()[0]))
    for mod in ("numpy", "requests"):
        try:
            m = importlib.import_module(mod)
            rows.append((f"dependency {mod}", True, getattr(m, "__version__", "")))
        except ImportError:
            rows.append((f"dependency {mod}", False, "pip install -r requirements.txt"))
    env_path = Path(a.config).resolve().parent.parent / ".env"
    rows.append((".env present", env_path.is_file(), str(env_path.name)))
    if env_path.is_file() and _os.name == "posix":
        mode = env_path.stat().st_mode & 0o077
        rows.append((".env permissions private", mode == 0, "chmod 600 .env" if mode else "ok"))
    rows.append(("state dir writable", _os.access(cfg.state_dir if cfg.state_dir.exists() else ".", _os.W_OK), str(cfg.state_dir)))
    rows.append(("access token set", bool(_os.environ.get("APEX_ACCESS_TOKEN")), "required for tunnel / VPS exposure"))
    rows.append(("Discord webhook", bool(cfg.discord_webhook), "optional"))
    rows.append(("Binance demo keys", bool(cfg.api_key and cfg.api_secret), "optional (signal-only without)"))
    rows.append(("execution enabled", not cfg.execute, "disabled = safe" if not cfg.execute else "ENABLED (demo orders)"))
    width = max(len(r[0]) for r in rows)
    bad = 0
    for name, ok, note in rows:
        optional = note.startswith("optional") or name in ("access token set", "execution enabled", ".env present")
        mark = "OK  " if ok else ("info" if optional else "FAIL")
        bad += 0 if (ok or optional) else 1
        print(f"{mark} {name:<{width}}  {note}")
    return 1 if bad else 0
    return 0


def cmd_scan(a, cfg):
    eng, store = _build(cfg)
    try:
        run = eng.run(force_rank=a.force_rank, dry_run=a.dry_run)
    except RuntimeError as exc:   # lock held
        print(f"skipped: {exc}")
        return 0
    if not a.dry_run and not getattr(a, "no_shadow", False) and run.get("status") == "ok":
        try:                                                  # paper-track screener ideas so their accuracy can be measured
            from . import shadow
            run["shadow"] = shadow.run(cfg, store, eng.feed)
        except Exception as exc:  # noqa: BLE001
            run["shadow"] = {"error": str(exc)[:160]}
    print(json.dumps({k: v for k, v in run.items() if k != "new"}, indent=1))
    for s in run.get("new", []):
        print(f"  {s['side']:<5} {s['symbol']:<10} {s['tf']:<3} {s['strategy']:<18} entry {s['entry']:.6g} sl {s['stop']:.6g} tp {s['tp']:.6g}")
    return 1 if run.get("status") == "error" else 0


def _desk_obj(cfg, real_feed=True):
    from . import desk as desk_mod
    from .data import PROVIDERS, Feed, _session
    store = Store(cfg.state_dir)
    feed = None
    if real_feed:
        sess = _session()
        provs = [PROVIDERS[n](sess, cfg.universe.get("exclude", [])) for n in cfg.universe["data_providers"] if n in PROVIDERS]
        feed = Feed(provs, list(cfg.universe["fallback"]))
    hook = Discord(cfg.discord_webhook) if cfg.discord_webhook else None
    return desk_mod.Desk(cfg, store, feed, hook), desk_mod


def _export_desk(dsk, desk_mod, path):
    now = int(time.time() * 1000)
    view = desk_mod.build_view(dsk.load(), dsk.dc, dsk.log.tail(160), now, dsk.log.count())
    view["synthetic"] = False
    view["worker"] = {"in_process": False, "readonly": True}
    out = Path(path)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(web_mod._clean(view), separators=(",", ":")), encoding="utf-8")


def cmd_desk(a, cfg):
    """Auto Paper Desk: tick | run | status | export | pause | resume | reset | replay. Paper money only."""
    act = a.action
    if act == "status":
        dsk, mod = _desk_obj(cfg, real_feed=False)
        v = mod.build_view(dsk.load(), dsk.dc, [], int(time.time() * 1000), dsk.log.count())
        acc, k, s = v["account"], v["kpis"], v["status"]
        print(f"state {s['state']} · equity ${acc['equity']:,.2f} ({acc['pnl_total']:+,.2f}, {acc['pnl_pct']:+.2f}%) · today {acc['today_pnl']:+,.2f}")
        print(f"trades {k['trades']} · win rate {('%.0f%%' % (k['win_rate'] * 100)) if k['win_rate'] is not None else 'n/a'} · open {len(v['open'])} · combos {s['combos']} ({s['strict']} strict)")
        return 0
    if act in ("pause", "resume", "reset"):
        dsk, _ = _desk_obj(cfg, real_feed=False)
        if act == "reset":
            if not a.yes:
                print("Reset erases the paper account and its history. Re-run with --yes.", file=sys.stderr)
                return 2
            dsk.reset()
        else:
            dsk.control(act)
        print(f"desk {act} done")
        return 0
    if act == "export":
        dsk, mod = _desk_obj(cfg, real_feed=False)
        _export_desk(dsk, mod, a.out)
        print(f"exported -> {a.out}")
        return 0
    if act == "replay":
        return _desk_replay(cfg, a)
    dsk, mod = _desk_obj(cfg)
    if act == "tick":
        try:
            rep = dsk.tick(force_rank=a.force_rank)
        except RuntimeError as exc:
            print(f"desk busy: {exc}", file=sys.stderr)
            return 0
        print(json.dumps(rep))
        if a.export:
            _export_desk(dsk, mod, a.export)
        return 0
    if act == "run":
        every = a.every or dsk.dc.tick_seconds
        print(f"Auto Paper Desk running every {every}s (paper money). Ctrl+C to stop.", flush=True)
        try:
            while True:
                try:
                    rep = dsk.tick()
                    print(f"{time.strftime('%H:%M:%S')} equity ${rep['equity']:,.2f} open {rep['open']} trades {rep['trades']} opened {rep['opened']} closed {rep['closed']}", flush=True)
                    if a.export:
                        _export_desk(dsk, mod, a.export)
                except RuntimeError as exc:
                    print(f"busy: {exc}", flush=True)
                time.sleep(every)
        except KeyboardInterrupt:
            print("\nstopped")
        return 0
    return 2


def _desk_replay(cfg, a):
    """Replay the desk on recent REAL history in a throw-away store. Indicative only: needs internet and ranks on the same history."""
    from . import desk as desk_mod
    from .data import PROVIDERS, Feed, _session
    sess = _session()
    provs = [PROVIDERS[n](sess, cfg.universe.get("exclude", [])) for n in cfg.universe["data_providers"] if n in PROVIDERS]
    live = Feed(provs, list(cfg.universe["fallback"]))
    base = desk_mod.Desk(cfg, Store(Path(tempfile.mkdtemp())), None)
    series = {}
    for sym in base.symbols:
        for tf in dict.fromkeys(list(base.dc.timeframes) + ["1m", "5m"]):
            try:
                series[(sym, tf)] = live.candles(sym, tf, 1000)
            except Exception as exc:  # noqa: BLE001
                print(f"skip {sym} {tf}: {exc}", file=sys.stderr)
    if not series:
        print("no market data reachable", file=sys.stderr)
        return 1
    feed = desk_mod.ReplayFeed(series)
    with tempfile.TemporaryDirectory() as tmp:
        dsk = desk_mod.Desk(cfg, Store(Path(tmp)), feed, None)
        end = max(int(b.ts[-1]) + 60_000 for b in series.values())
        t = end - int(a.days * 86_400_000)
        while t <= end:
            feed.now_ms = t
            dsk.tick(now_ms=t)
            t += 5 * 60_000
        v = desk_mod.build_view(dsk.load(), dsk.dc, [], end, 0)
    acc, k = v["account"], v["kpis"]
    print(f"REPLAY (indicative, paper): {a.days:g} days · trades {k['trades']} · win rate {('%.0f%%' % (k['win_rate'] * 100)) if k['win_rate'] is not None else 'n/a'}"
          f" · pnl {acc['pnl_total']:+,.2f} ({acc['pnl_pct']:+.2f}%) · longs {k['longs']['pnl']:+.2f} / shorts {k['shorts']['pnl']:+.2f}")
    print("Not a forecast: costs are modelled, selection used the same history, and few trades prove nothing.")
    return 0


def cmd_track_manual(a, cfg):
    """Record a hand-picked trade. Used by the 'Run workflow' button (manual_signal input); validated like the web API."""
    from . import journal
    from .security import HttpError
    raw = a.json or os.environ.get(a.env or "", "")
    if not raw.strip():
        print("nothing to track")
        return 0
    try:
        body = json.loads(raw)
        if not isinstance(body, dict):
            raise ValueError("JSON object expected")
        rec = journal.record_manual(Store(cfg.state_dir), body, "cloud")
    except (ValueError, HttpError) as exc:
        print(f"rejected: {getattr(exc, 'message', exc)}", file=sys.stderr)
        return 1
    print(f"tracked {rec['symbol']} {rec['side']} entry {rec['entry']:.6g} sl {rec['stop']:.6g} tp {rec['tp']:.6g}")
    return 0


def cmd_rank(a, cfg):
    feed = _build_feed(cfg)
    syms = feed.universe(int(cfg.universe["top_n"]))
    data = feed.fetch_all(syms, cfg.timeframes, int(cfg.universe["history_bars"]))
    eng = Engine(cfg, Store(cfg.state_dir), feed, Discord(""))
    board = eng._rank(data, eng.now_fn())
    Store(cfg.state_dir).write("leaderboard.json", board)
    print(f"tested {board['tested']} combos, passed {board['passed']}\n")
    print(_table(board["selected"]) if board["selected"] else "Nothing passed every gate.")
    if board["near_misses"] and a.near:
        print("\nnear misses:")
        for c in board["near_misses"]:
            print(f"  {c['symbol']} {c['tf']} {c['strategy']}: {'; '.join(c['reasons'])}")
    return 0


def cmd_backtest(a, cfg):
    feed = _build_feed(cfg)
    bars = feed.candles(a.symbol.upper(), a.tf, int(cfg.universe["history_bars"]))
    for s in get_strategies([a.strategy] if a.strategy else None):
        card = ranking.evaluate(bars, s, cfg.backtest, cfg.gates)
        t = bt_stats(bt_run(bars, s.fn(bars), cfg.backtest))
        verdict = "PASS" if card.passed else "fail: " + "; ".join(card.reasons[:2])
        print(f"{s.id:<20} n={t['n']:<3} WR={t['win_rate']:.0%} PF={t['pf']:.2f} exp={t['expectancy']:+.2f}R dd={t['max_dd_r']:.1f}R  {verdict}")
    return 0


def cmd_check(a, cfg):
    ok = True
    feed = _build_feed(cfg)
    try:
        syms = feed.universe(3)
        b = feed.candles(syms[0], cfg.timeframes[0], 200)
        print(f"data      OK  provider={feed.active.name} {syms[0]} {len(b)} bars")
    except Exception as exc:  # noqa: BLE001
        ok = False
        print(f"data      FAIL {exc}")
    if cfg.discord_webhook:
        if a.discord:
            sent = Discord(cfg.discord_webhook).post({"title": "✅ Northline Binance Terminal connected", "color": 0x10B981,
                                                      "description": "Webhook works. Signals will appear here."})
            print(f"discord   {'OK (test message sent)' if sent else 'FAIL'}")
            ok &= sent
        else:
            print("discord   webhook set (use --discord to send a test message)")
    else:
        print("discord   not set (signals only in logs)")
    if cfg.api_key and cfg.api_secret:
        try:
            ex = BinanceDemo(cfg.api_key, cfg.api_secret)
            eq = ex.equity()
            print(f"binance   OK demo equity {eq:,.2f} USDT, hedge mode={ex.dual_side()}, open positions={len(ex.positions())}")
        except (BinanceError, ValueError) as exc:
            ok = False
            print(f"binance   FAIL {exc}")
    else:
        print("binance   no keys: signal-only mode")
    print(f"execution {'ENABLED (demo)' if cfg.execute else 'disabled (set EXECUTE=true to trade the demo account)'}")
    return 0 if ok else 1


def cmd_cloud_build(a, cfg):
    app = web_mod.TerminalApp(cfg, demo_data=a.demo_data, config_path=a.config)
    if a.demo_data:
        app.seed_demo()
    res = app.build_cloud_site(a.out)
    print(f"built cloud site -> {res['out_dir']} ({len(res['files'])} files)")
    if res["errors"]:
        print("partial snapshot, failed sections: " + ", ".join(f"{k} ({v})" for k, v in res["errors"].items()))
    if res["journal_public"]:
        print("NOTE: signals journal is included in the public snapshot. Set [cloud] publish_journal = false to hide it.")
    return 0


def cmd_report(a, cfg):
    out = Path(a.out)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(report_mod.build(Store(cfg.state_dir)))
    print(f"wrote {out}")
    return 0


def cmd_loop(a, cfg):
    eng, _ = _build(cfg)
    while True:
        started = time.time()
        try:
            run = eng.run()
            print(f"[{run['at']}] signals={run['signals']} orders={run['orders']} status={run['status']}", flush=True)
        except Exception:  # noqa: BLE001 - the loop must survive any single failure
            logging.getLogger("unified").exception("scan failed")
        time.sleep(max(5.0, a.every * 60 - (time.time() - started)))


def cmd_strategies(a, cfg):
    for s in STRATEGIES.values():
        print(f"{s.id:<20} {s.origin:<14} {s.description}")
    return 0


def cmd_selftest(a, cfg):
    """Full pipeline on synthetic data. Proves the install works; the numbers mean nothing."""
    from .synth import FakeFeed
    sent: list[str] = []

    class Capture(Discord):
        def post(self, embed, content=""):
            sent.append(embed.get("title", ""))
            return True

    with tempfile.TemporaryDirectory() as tmp:
        cfg.state_dir = Path(tmp)
        cfg.execution["enabled"] = False
        cfg.universe["top_n"] = 6
        syms = ["AAAUSDT", "BBBUSDT", "CCCUSDT", "DDDUSDT", "EEEUSDT", "FFFUSDT"]
        eng, store = _build(cfg, FakeFeed(syms), Capture("https://example.invalid/hook"))
        run = eng.run(force_rank=True)
        board = store.read("leaderboard.json", {})
        print(f"tested {board['tested']} combos, passed {board['passed']}, signals {run['signals']}, discord messages {len(sent)}")
        print("selftest OK" if board["tested"] > 0 and sent else "selftest FAILED")
        return 0 if board["tested"] > 0 and sent else 1


def main(argv=None) -> int:
    p = argparse.ArgumentParser(prog="unified", description="Northline Binance Terminal & Unified Engine")
    p.add_argument("--config", default="config/config.toml")
    p.add_argument("-v", "--verbose", action="store_true")
    p.add_argument("--version", action="version", version=__version__)
    sub = p.add_subparsers(dest="cmd", required=True)

    s = sub.add_parser("serve", help="launch the Institutional Web Terminal on http://127.0.0.1:43123")
    s.add_argument("--host", default="127.0.0.1")
    s.add_argument("--port", type=int, default=43123)
    s.add_argument("--open", action="store_true", help="open browser automatically")
    s.add_argument("--demo-data", action="store_true", help="use offline synthetic market data for UI preview (isolated state)")
    s.add_argument("--token", default="", help="access token (or env APEX_ACCESS_TOKEN); required for non-loopback hosts")
    s.add_argument("--readonly", action="store_true", help="disable scan / settings / Discord actions (viewer deployments)")
    s.add_argument("--desk", action="store_true", help="also run the Auto Paper Desk inside this terminal (paper money, every tick_seconds)")
    s.add_argument("--allow-host", action="append", help="extra Host header to accept when no token is set (repeatable)")
    s.set_defaults(fn=cmd_serve)

    s = sub.add_parser("desk", help="Auto Paper Desk (autonomous paper trading, never real orders)")
    s.add_argument("action", choices=["tick", "run", "status", "export", "pause", "resume", "reset", "replay"])
    s.add_argument("--every", type=int, default=0, help="run: seconds between ticks (default: config tick_seconds)")
    s.add_argument("--export", default="", help="tick/run: write the dashboard JSON here after each tick (e.g. docs/data/desk.json)")
    s.add_argument("--out", default="docs/data/desk.json", help="export: output file")
    s.add_argument("--force-rank", action="store_true")
    s.add_argument("--yes", action="store_true", help="reset: confirm")
    s.add_argument("--days", type=float, default=2.0, help="replay: how many recent days to replay")
    s.set_defaults(fn=cmd_desk)

    s = sub.add_parser("track-manual", help="record a hand-picked trade (JSON) in the manual desk journal")
    s.add_argument("--json", default="", help="trade as JSON: {symbol, side, entry, sl, tp, tf}")
    s.add_argument("--env", default="", help="name of an environment variable holding that JSON (safer in CI)")
    s.set_defaults(fn=cmd_track_manual)

    s = sub.add_parser("token", help="generate an access token for remote exposure")
    s.add_argument("--save", action="store_true", help="store it as APEX_ACCESS_TOKEN in .env (reuses an existing one)")
    s.set_defaults(fn=cmd_token)

    sub.add_parser("doctor", help="check the local installation").set_defaults(fn=cmd_doctor)

    s = sub.add_parser("scan", help="rank if needed, find signals, notify, trade demo")
    s.add_argument("--dry-run", action="store_true", help="no Discord, no orders, no state writes")
    s.add_argument("--force-rank", action="store_true")
    s.add_argument("--no-shadow", action="store_true", help="skip paper-tracking of screener ideas")
    s.set_defaults(fn=cmd_scan)

    s = sub.add_parser("rank", help="rebuild the leaderboard and print it")
    s.add_argument("--near", action="store_true", help="also show combos that almost passed")
    s.set_defaults(fn=cmd_rank)

    s = sub.add_parser("backtest", help="backtest all (or one) strategies on one symbol")
    s.add_argument("symbol")
    s.add_argument("tf")
    s.add_argument("--strategy")
    s.set_defaults(fn=cmd_backtest)

    s = sub.add_parser("check", help="verify data, Discord and Binance demo connectivity")
    s.add_argument("--discord", action="store_true", help="send a test message")
    s.set_defaults(fn=cmd_check)

    s = sub.add_parser("cloud-build", help="build full interactive Cloudflare Pages site (site/index.html + snapshot.json)")
    s.add_argument("--out", default="site")
    s.add_argument("--demo-data", action="store_true")
    s.set_defaults(fn=cmd_cloud_build)

    s = sub.add_parser("report", help="write the static HTML report")
    s.add_argument("--out", default="site/report.html")
    s.set_defaults(fn=cmd_report)

    s = sub.add_parser("loop", help="run scan every N minutes (VPS / Docker)")
    s.add_argument("--every", type=float, default=30.0)
    s.set_defaults(fn=cmd_loop)

    sub.add_parser("strategies", help="list strategies").set_defaults(fn=cmd_strategies)
    sub.add_parser("selftest", help="offline end-to-end test on synthetic data").set_defaults(fn=cmd_selftest)

    a = p.parse_args(argv)
    logging.basicConfig(level=logging.DEBUG if a.verbose else logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    try:
        cfg = load(a.config)
    except FileNotFoundError:
        print(f"config not found: {a.config}", file=sys.stderr)
        return 2
    return a.fn(a, cfg)


if __name__ == "__main__":
    sys.exit(main())
