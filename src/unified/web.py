"""Northline Apex Enterprise - web terminal server and REST API.

Layers (top to bottom): HTTP handler -> Guard (host/origin/token/read-only) -> TerminalApp (business logic,
validated inputs, TTL cache with stale-on-error) -> engine / data / analytics modules.
"""
from __future__ import annotations

import dataclasses
import gzip
import hashlib
import json
import logging
import math
import os
import platform
import tempfile
import threading
import time
import urllib.parse
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Callable

import numpy as np
import requests

from . import __version__
from . import agents as agents_mod
from . import analytics as an
from . import config as cfg_mod
from . import desk as desk_mod
from . import journal
from . import shadow as shadow_mod
from . import deeppocket as dp_mod
from . import derivatives as deriv_mod
from . import indicators as ix
from . import ranking
from .backtest import run as bt_run, stats as bt_stats
from .config import Settings
from .data import PROVIDERS, DataError, Feed, _session, fetch_orderbook, provider_health
from .engine import Engine
from .executor import BinanceDemo
from .models import is_manual
from .notify import Discord
from .security import (
    AuditLog, Guard, HttpError, LOOPBACK_HOSTS, MAX_JSON_BYTES, clean_text, redact, security_headers, tail_mask,
    to_float, to_int, update_env_file, valid_symbol, valid_tf, validate_env_updates,
)
from .state import Store
from .strategies import STRATEGIES, get as get_strategies

log = logging.getLogger("unified.web")
UI_DIR = Path(__file__).with_name("ui")
STATIC_TYPES = {
    ".html": "text/html; charset=utf-8", ".css": "text/css; charset=utf-8", ".js": "text/javascript; charset=utf-8",
    ".svg": "image/svg+xml", ".ico": "image/x-icon", ".png": "image/png", ".json": "application/json",
    ".txt": "text/plain; charset=utf-8", ".webmanifest": "application/manifest+json",
}
TIMEFRAMES = ("15m", "1h", "4h", "1d")
TAPE_COUNT = 14
SETTING_KEYS = ("DISCORD_WEBHOOK_URL", "CRYPTOETF_API_KEY", "OPENROUTER_API_KEY", "OPENROUTER_MODEL", "GOOGLE_API_KEY",
                "OPENAI_API_KEY", "BINANCE_API_KEY", "BINANCE_API_SECRET", "EXECUTE")


# --------------------------------------------------------------------------- helpers
def _clean(obj: Any) -> Any:
    """JSON-safe copy: numpy -> python, NaN/inf -> null. bool is checked BEFORE int (bool is an int subclass)."""
    if isinstance(obj, dict):
        return {str(k): _clean(v) for k, v in obj.items()}
    if isinstance(obj, (list, tuple)):
        return [_clean(v) for v in obj]
    if isinstance(obj, (bool, np.bool_)):
        return bool(obj)
    if isinstance(obj, (int, np.integer)):
        return int(obj)
    if isinstance(obj, (float, np.floating)):
        v = float(obj)
        return None if (math.isnan(v) or math.isinf(v)) else round(v, 8)
    if isinstance(obj, np.ndarray):
        return _clean(obj.tolist())
    if dataclasses.is_dataclass(obj) and not isinstance(obj, type):
        return _clean(dataclasses.asdict(obj))
    return obj


class Raw:
    """A non-JSON response (CSV download)."""

    def __init__(self, body: bytes, ctype: str, headers: dict[str, str] | None = None):
        self.body, self.ctype, self.headers = body, ctype, headers or {}


class TTLCache:
    """Thread-safe TTL cache with single-flight computation and stale-on-error.

    If a refresh fails (provider down) the last good value is served and flagged stale instead of failing the page.
    """

    MIN_FORCE_INTERVAL = 5.0

    def __init__(self) -> None:
        self._d: dict[Any, tuple[float, Any]] = {}
        self._locks: dict[Any, threading.Lock] = {}
        self._g = threading.Lock()
        self.hits = self.misses = self.stale_served = 0

    def get(self, key: Any, ttl: float, fn: Callable[[], Any], force: bool = False) -> tuple[Any, float, bool]:
        """Return (value, age_seconds, stale)."""
        now = time.time()
        with self._g:
            ent = self._d.get(key)
            lock = self._locks.setdefault(key, threading.Lock())
        limit = min(ttl, self.MIN_FORCE_INTERVAL) if force else ttl
        if ent and now - ent[0] < limit:
            self.hits += 1
            return ent[1], now - ent[0], False
        with lock:  # single flight: concurrent callers wait for the first computation
            with self._g:
                ent = self._d.get(key)
            if ent and time.time() - ent[0] < limit:
                self.hits += 1
                return ent[1], time.time() - ent[0], False
            try:
                val = fn()
            except Exception:
                if ent:
                    self.stale_served += 1
                    return ent[1], time.time() - ent[0], True
                raise
            with self._g:
                self._d[key] = (time.time(), val)
            self.misses += 1
            return val, 0.0, False

    def clear(self) -> None:
        with self._g:
            self._d.clear()

    def stats(self) -> dict[str, int]:
        with self._g:
            return {"entries": len(self._d), "hits": self.hits, "misses": self.misses, "stale_served": self.stale_served}


def _stamp(val: dict, age: float, stale: bool) -> dict:
    out = dict(val)
    out["_meta"] = {"age_s": round(age, 1), "stale": stale}
    return out


# --------------------------------------------------------------------------- application
class TerminalApp:
    def __init__(self, cfg: Settings, demo_data: bool = False, config_path: str | Path = "config/config.toml",
                 env_path: str | Path | None = None, guard: Guard | None = None):
        self.cfg = cfg
        self.config_path = str(config_path)
        self.demo_data = demo_data
        self.env_path = Path(env_path) if env_path else Path(config_path).resolve().parent.parent / ".env"
        self.guard = guard or Guard()
        # Demo data is synthetic: it must never touch the real journal / leaderboard.
        self.store = Store(Path(cfg.state_dir) / "demo" if demo_data else Path(cfg.state_dir))
        self.audit = AuditLog(self.store.path("audit.log"))
        self.cache = TTLCache()
        self.started = time.time()
        self._scan_lock = threading.Lock()
        self._scan_busy = False
        self._post_lock = threading.Lock()
        self._last_post = 0.0
        self.auto_scan_minutes = 0
        self._desk_thread: threading.Thread | None = None
        self._desk_stop = threading.Event()
        self._shared_feed: Feed | None = None
        self._demo_feed = None
        if demo_data:
            from .synth import FakeFeed
            self._demo_feed = FakeFeed(dp_mod.WATCHLIST_20[:12])

    # ---- plumbing
    @property
    def mode(self) -> str:
        return "DEMO_DATA" if self.demo_data else ("BINANCE_DEMO_EXEC" if self.cfg.execute else "SIGNAL_ONLY")

    def _secrets(self) -> list[str]:
        c = self.cfg
        return [c.discord_webhook, c.api_key, c.api_secret, c.cryptoetf_api_key, c.openrouter_key, c.google_api_key,
                c.openai_api_key, self.guard.token]

    def safe(self, text: Any) -> str:
        return redact(text, self._secrets())

    def _feed(self) -> Feed:
        if self.demo_data and self._demo_feed is not None:
            return self._demo_feed
        if self._shared_feed is None:
            sess = _session()
            provs = [PROVIDERS[n](sess, self.cfg.universe.get("exclude", [])) for n in self.cfg.universe["data_providers"] if n in PROVIDERS]
            self._shared_feed = Feed(provs, list(self.cfg.universe["fallback"]))
        return self._shared_feed

    def _engine(self, feed: Feed | None = None, discord: Discord | None = None) -> Engine:
        f = feed or self._feed()
        d = discord if discord is not None else Discord(self.cfg.discord_webhook)
        ex = None if self.demo_data else (BinanceDemo(self.cfg.api_key, self.cfg.api_secret) if self.cfg.execute else None)
        return Engine(self.cfg, self.store, f, d, ex)

    def _symbols(self) -> list[str]:
        return dp_mod.WATCHLIST_20[:12] if self.demo_data else list(dp_mod.WATCHLIST_20)

    def _tape(self) -> list[str]:
        return self._symbols()[:TAPE_COUNT]

    def _cached(self, key: Any, ttl: float, fn: Callable[[], dict], force: bool = False) -> dict:
        val, age, stale = self.cache.get(key, ttl, fn, force)
        return _stamp(val, age, stale)

    # ---- meta / health / status
    def health(self) -> dict:
        return {"ok": True, "version": __version__, "mode": "demo_data" if self.demo_data else "live",
                "auth_required": self.guard.auth_required, "readonly": self.guard.readonly}

    def meta(self) -> dict:
        return {"version": __version__, "mode": self.mode, "tape": self._tape(), "symbols": self._symbols(),
                "timeframes": list(TIMEFRAMES), "readonly": self.guard.readonly, "auth_required": self.guard.auth_required,
                "max_leverage": self.cfg.execution.get("max_leverage", 5),
                "fee_bps": self.cfg.backtest.fee_bps, "slippage_bps": self.cfg.backtest.slippage_bps,
                "risk_per_trade_pct": float(self.cfg.execution.get("risk_per_trade", 0.005)) * 100}

    def status(self) -> dict:
        files = {}
        for p in sorted(self.store.root.glob("*.json")) + [self.store.path("audit.log")]:
            if p.exists():
                st = p.stat()
                files[p.name] = {"size": st.st_size, "age_s": int(time.time() - st.st_mtime)}
        runs = self.store.read("runs.json", [])
        c = self.cfg
        return {
            "version": __version__, "mode": self.mode, "python": platform.python_version(), "platform": platform.system(),
            "uptime_s": int(time.time() - self.started), "scan_busy": self._scan_busy, "auto_scan_minutes": self.auto_scan_minutes,
            "desk_worker": bool(self._desk_thread and self._desk_thread.is_alive()),
            "readonly": self.guard.readonly, "auth_required": self.guard.auth_required,
            "provider_health": provider_health(), "cache": self.cache.stats(), "state_files": files,
            "last_scan": runs[-1] if runs else None, "env_file_present": self.env_path.is_file(),
            "integrations": {
                "discord": bool(c.discord_webhook), "binance_demo_keys": bool(c.api_key and c.api_secret),
                "execution_enabled": bool(c.execute), "llm": bool(c.openrouter_key or c.google_api_key or c.openai_api_key),
                "cryptoetf": bool(c.cryptoetf_api_key),
            },
        }

    # ---- market data
    def tickers(self, force: bool = False) -> dict:
        return self._cached(("tickers",), 15.0, self._fetch_tickers, force)

    def _fetch_tickers(self) -> dict:
        syms = self._tape()
        if self.demo_data:
            feed = self._feed()
            out = []
            for s in syms:
                b = feed.candles(s, "1h", 60)
                c, p = float(b.c[-1]), float(b.c[-25])
                out.append({"symbol": s, "price": c, "change_pct": round((c - p) / p * 100, 2) if p else 0.0})
            return {"tickers": out, "provider": "synthetic"}
        want = set(syms)
        ua = {"User-Agent": f"NorthlineApex/{__version__}"}
        for pname, url in (("binance_spot", "https://data-api.binance.vision/api/v3/ticker/24hr"),
                           ("binance_futures", "https://fapi.binance.com/fapi/v1/ticker/24hr")):
            try:
                r = requests.get(url, timeout=4.5, headers=ua)
                if r.ok:
                    by = {x["symbol"]: x for x in r.json() if x.get("symbol") in want}
                    if by:
                        return {"tickers": [{"symbol": s, "price": float(by[s]["lastPrice"]),
                                             "change_pct": round(float(by[s]["priceChangePercent"]), 2)} for s in syms if s in by],
                                "provider": pname}
            except (requests.RequestException, ValueError, KeyError):
                continue
        try:
            r = requests.get("https://api.bybit.com/v5/market/tickers", params={"category": "linear"}, timeout=5.5, headers=ua)
            if r.ok:
                by = {x["symbol"]: x for x in r.json().get("result", {}).get("list", []) if x.get("symbol") in want}
                if by:
                    return {"tickers": [{"symbol": s, "price": float(by[s]["lastPrice"]),
                                         "change_pct": round(float(by[s].get("price24hPcnt") or 0.0) * 100, 2)} for s in syms if s in by],
                            "provider": "bybit_perps"}
        except (requests.RequestException, ValueError, KeyError):
            pass
        raise DataError("no ticker provider reachable")

    def candles(self, symbol: str, tf: str, limit: int = 240) -> dict:
        sym, tf = valid_symbol(symbol), valid_tf(tf)
        limit = max(60, min(limit, 500))

        def build() -> dict:
            feed = self._feed()
            bars = feed.candles(sym, tf, max(limit, 220))
            e20, e50, e200 = ix.ema(bars.c, 20), ix.ema(bars.c, 50), ix.ema(bars.c, 200)
            r14 = ix.rsi(bars.c, 14)
            a14 = ix.atr(bars.h, bars.l, bars.c, 14)
            m_line, m_sig = ix.macd(bars.c, 12, 26, 9)
            _, bb_up, bb_lo = ix.bollinger(bars.c, 20, 2.0)
            start = max(0, len(bars) - limit)

            def f(a, i):
                return float(a[i]) if np.isfinite(a[i]) else None

            rows = [{"ts": int(bars.ts[i]), "o": float(bars.o[i]), "h": float(bars.h[i]), "l": float(bars.l[i]),
                     "c": float(bars.c[i]), "v": float(bars.v[i]), "ema20": f(e20, i), "ema50": f(e50, i),
                     "ema200": f(e200, i), "bb_up": f(bb_up, i), "bb_lo": f(bb_lo, i), "rsi": f(r14, i),
                     "macd": f(m_line, i), "macd_sig": f(m_sig, i),
                     "macd_hist": float(m_line[i] - m_sig[i]) if np.isfinite(m_line[i]) and np.isfinite(m_sig[i]) else None}
                    for i in range(start, len(bars))]
            last, first = float(bars.c[-1]), float(bars.c[start])
            atr = float(a14[-1]) if np.isfinite(a14[-1]) else last * 0.01
            return {"symbol": sym, "tf": tf, "provider": getattr(feed.active, "name", "synthetic"), "count": len(rows),
                    "last_price": last, "atr": atr, "change_pct": round((last - first) / first * 100, 2) if first else 0.0, "bars": rows}

        return self._cached(("candles", sym, tf, limit), 20.0, build)

    def orderbook(self, symbol: str) -> dict:
        sym = valid_symbol(symbol)
        ref = None
        if self.demo_data:
            try:
                ref = float(self._feed().candles(sym, "1h", 60).c[-1])
            except Exception:  # noqa: BLE001
                ref = 62500.0
        return fetch_orderbook(sym, limit=12, demo_data=self.demo_data, ref_price=ref)

    def deeppocket_radar(self, tf: str = "1h", force: bool = False) -> dict:
        tf = valid_tf(tf, ("15m", "1h", "4h"))

        def build() -> dict:
            feed = self._feed()
            regime = dp_mod.compute_market_regime(feed, demo_data=self.demo_data, etf_api_key=self.cfg.cryptoetf_api_key)
            screener = dp_mod.scan_smart_money(feed, dp_mod.WATCHLIST_20[:12], tf=tf, regime_score=float(regime["score"]))
            return {"regime": regime, "screener": screener, "tf": tf}

        return self._cached(("deeppocket", tf, self.cfg.cryptoetf_api_key[-4:]), 180.0, build, force)

    def watchlist_desk(self, force: bool = False) -> dict:
        return self._cached(("watchlist",), 90.0, lambda: dp_mod.scan_watchlist_desk(self._feed(), self._symbols()), force)

    def derivatives_liquidity(self, force: bool = False) -> dict:
        syms = deriv_mod.TOP_DERIV_SYMS[:8] if self.demo_data else deriv_mod.TOP_DERIV_SYMS
        return self._cached(("deriv",), 90.0, lambda: deriv_mod.compute_derivatives_liquidity(self._feed(), syms, demo_data=self.demo_data), force)

    def correlation(self, tf: str = "1h", force: bool = False) -> dict:
        tf = valid_tf(tf, ("1h", "4h", "1d"))

        def build() -> dict:
            data = self._feed().fetch_all(self._symbols(), [tf], 220)
            res = an.correlation_matrix({s: b for (s, _t), b in data.items()})
            res["tf"] = tf
            res["open_risk"] = an.correlated_open_risk(self._book().get("open", []), res)
            return res

        return self._cached(("corr", tf), 300.0, build, force)

    # ---- journal / overview / analytics
    def _book(self) -> dict:
        return self.store.read("signals.json", {"open": [], "history": [], "seen": {}})

    def overview(self) -> dict:
        board = self.store.read("leaderboard.json", {})
        book = self._book()
        live = self.store.read("live_stats.json", {})
        runs = self.store.read("runs.json", [])
        history = [{**h, "outcome": an.outcome_of(h), "manual": is_manual(h)} for h in book.get("history", [])]
        done = [h for h in history if h.get("result_r") is not None and not h["manual"]]      # accuracy counts engine signals only
        wins = sum(1 for h in done if h["result_r"] > 0)
        total_r = round(sum(float(h["result_r"]) for h in done), 2)
        strat_sum = board.get("strategy_summary", [])
        active = [s for s in strat_sum if s.get("passed", 0) > 0 or (s.get("avg_r", 0) > 0 and s.get("win_rate", 0) >= 0.45)]
        kicked = [s for s in strat_sum if s not in active]
        c = self.cfg
        ai = "OpenRouter" if c.openrouter_key else ("Google Gemini" if c.google_api_key else ("OpenAI" if c.openai_api_key else "Quantitative Engine (No Key Needed)"))
        active_prov = getattr(self._feed().active, "name", "synthetic")
        return {
            "version": __version__, "mode": self.mode, "ai_provider": ai, "active_provider": active_prov,
            "provider_health": provider_health(), "scan_busy": self._scan_busy, "session": dp_mod.active_session(),
            "readonly": self.guard.readonly, "auth_required": self.guard.auth_required,
            "summary": {
                "tested": board.get("tested", 0), "passed": board.get("passed", 0),
                "selected_count": len(board.get("selected", [])), "open_signals": len(book.get("open", [])),
                "closed_signals": len(done), "forward_wins": wins,
                "forward_win_rate": round(wins / len(done), 4) if done else None, "forward_total_r": total_r,
                "last_scan": runs[-1].get("at") if runs else None,
                "last_provider": runs[-1].get("provider") if runs else active_prov,
                "board_generated_at": board.get("generated_at"),
            },
            "leaderboard": {
                "selected": board.get("selected", []), "near_misses": board.get("near_misses", []),
                "strategy_summary": strat_sum, "active_strategies": active, "kicked_strategies": kicked,
            },
            "signals": {"open": [{**o, "manual": is_manual(o)} for o in reversed(book.get("open", []))], "history": list(reversed(history[-80:]))},
            "live_stats": live, "runs": list(reversed(runs[-20:])),
            "strategies": [{"id": s.id, "origin": s.origin, "description": s.description, "warmup": s.warmup} for s in STRATEGIES.values()],
            "config": {
                "universe": {"top_n": c.universe.get("top_n"), "timeframes": c.timeframes, "history_bars": c.universe.get("history_bars"),
                             "data_providers": c.universe.get("data_providers"), "symbols": dp_mod.WATCHLIST_20},
                "backtest": dataclasses.asdict(c.backtest), "gates": dataclasses.asdict(c.gates), "live": c.live, "execution": c.execution,
            },
            "env_status": {
                "DISCORD_WEBHOOK_URL": "set" if c.discord_webhook else "missing", "CRYPTOETF_API_KEY": "set" if c.cryptoetf_api_key else "missing",
                "BINANCE_API_KEY": "set" if c.api_key else "missing", "BINANCE_API_SECRET": "set" if c.api_secret else "missing",
                "EXECUTE": "enabled" if c.execute else "disabled", "OPENROUTER_API_KEY": "set" if c.openrouter_key else "missing",
                "OPENROUTER_MODEL": c.openrouter_model or "default", "GOOGLE_API_KEY": "set" if c.google_api_key else "missing",
                "OPENAI_API_KEY": "set" if c.openai_api_key else "missing",
            },
            "env_hints": {"DISCORD_WEBHOOK_URL": tail_mask(c.discord_webhook), "CRYPTOETF_API_KEY": tail_mask(c.cryptoetf_api_key),
                          "OPENROUTER_API_KEY": tail_mask(c.openrouter_key), "GOOGLE_API_KEY": tail_mask(c.google_api_key),
                          "OPENAI_API_KEY": tail_mask(c.openai_api_key), "BINANCE_API_KEY": tail_mask(c.api_key),
                          "BINANCE_API_SECRET": tail_mask(c.api_secret)},
            "execute_requested": bool(c.execution.get("enabled")),
            "meta": self.meta(),
        }

    def analytics(self, scope: str = "engine") -> dict:
        book = self._book()
        return an.performance(book.get("history", []), book.get("open", []), scope)

    def accuracy(self) -> dict:
        """Measured accuracy: engine live results vs backtest/break-even, and shadow-tracked screener ideas per tier."""
        book, sh = self._book(), self.store.read("shadow.json", {"open": [], "history": []})
        b = self.cfg.backtest
        rep = an.accuracy_report(book.get("history", []), sh.get("history", []), self.store.read("leaderboard.json", {}), rr=b.rr, fee_bps=b.fee_bps, slippage_bps=b.slippage_bps)
        rep["ideas_open"] = len(sh.get("open", []))
        rep["engine_open"] = sum(1 for o in book.get("open", []) if not is_manual(o))
        rep["synthetic"] = bool(self.demo_data)
        return rep

    def export_csv(self) -> Raw:
        book = self._book()
        body = an.signals_csv(book.get("open", []), book.get("history", [])).encode("utf-8-sig")  # BOM: Excel reads UTF-8 correctly
        return Raw(body, "text/csv; charset=utf-8", {"Content-Disposition": 'attachment; filename="northline-apex-signals.csv"'})

    # ---- compute-heavy tools
    def run_backtest(self, symbol: str, tf: str) -> dict:
        sym, tf = valid_symbol(symbol), valid_tf(tf)

        def build() -> dict:
            feed = self._feed()
            bars = feed.candles(sym, tf, int(self.cfg.universe.get("history_bars", 1000)))
            results = []
            partial_params = dataclasses.replace(self.cfg.backtest, partial_tp_r=min(1.2, self.cfg.backtest.rr * 0.6))
            for s in get_strategies(None):
                sig_arr = s.fn(bars)
                card = ranking.evaluate(bars, s, self.cfg.backtest, self.cfg.gates)
                trades = bt_run(bars, sig_arr, self.cfg.backtest)
                trades_p = bt_run(bars, sig_arr, partial_params)
                st, stp = bt_stats(trades), bt_stats(trades_p)
                curve, dd_curve, acc, pk = [0.0], [0.0], 0.0, 0.0
                for t in trades:
                    acc += float(t.r)
                    pk = max(pk, acc)
                    curve.append(round(acc, 3))
                    dd_curve.append(round(acc - pk, 3))
                sample_trades = [
                    {"side": "LONG" if t.side == 1 else "SHORT", "entry": round(t.entry, 6), "exit": round(t.exit, 6),
                     "stop": round(t.stop, 6), "tp": round(t.tp, 6), "r": round(t.r, 2), "reason": t.reason,
                     "ts_entry": t.ts_entry, "ts_exit": t.ts_exit}
                    for t in trades[-15:]
                ]
                results.append({"strategy": s.id, "origin": s.origin, "description": s.description, "passed": card.passed,
                                "reasons": card.reasons, "n": st["n"], "wins": st["wins"], "win_rate": st["win_rate"],
                                "wilson": st["wilson"], "pf": st["pf"], "expectancy": st["expectancy"], "total_r": st["total_r"],
                                "max_dd_r": st["max_dd_r"], "sharpe_r": st.get("sharpe_r", 0.0),
                                "partial_tp_total_r": round(stp["total_r"], 2), "partial_tp_dd_r": round(stp["max_dd_r"], 2),
                                "ins_pf": card.ins.get("pf", 0.0), "ins_n": card.ins.get("n", 0),
                                "holdout_pf": card.hold.get("pf", 0.0), "holdout_n": card.hold.get("n", 0),
                                "equity_curve": curve, "drawdown_curve": dd_curve, "sample_trades": list(reversed(sample_trades))})
            results.sort(key=lambda x: (x["passed"], x["wilson"], x["pf"]), reverse=True)
            return {"symbol": sym, "tf": tf, "provider": getattr(feed.active, "name", "synthetic"), "bars_tested": len(bars), "results": results}

        return self._cached(("backtest", sym, tf), 120.0, build)

    def war_room(self, symbol: str, tf: str) -> dict:
        cached_regime = None
        try:
            cached_regime = self.deeppocket_radar(tf="1h").get("regime")
        except Exception:  # noqa: BLE001
            cached_regime = None
        return agents_mod.run_war_room(self.cfg, self._feed(), valid_symbol(symbol), tf=valid_tf(tf),
                                       demo_data=self.demo_data, regime=cached_regime)

    def risk(self, body: dict) -> dict:
        ex = self.cfg.execution
        tp = to_float(body.get("tp"), "tp", lo=1e-12) if body.get("tp") not in (None, "") else None
        cap = float(ex.get("max_notional_usdt", 0) or 0) if body.get("apply_exec_caps") else 0.0
        try:
            return an.position_size(
                equity=to_float(body.get("equity"), "equity", lo=1, hi=1e10),
                risk_pct=to_float(body.get("risk_pct"), "risk_pct", float(ex.get("risk_per_trade", 0.005)) * 100, lo=0.01, hi=10),
                entry=to_float(body.get("entry"), "entry", lo=1e-12), stop=to_float(body.get("stop"), "stop", lo=1e-12), tp=tp,
                leverage=to_float(body.get("leverage"), "leverage", float(ex.get("max_leverage", 5)), lo=1, hi=125),
                max_notional=cap or None, fee_bps=self.cfg.backtest.fee_bps, slippage_bps=self.cfg.backtest.slippage_bps)
        except ValueError as exc:
            raise HttpError(400, str(exc)) from None

    def run_scan(self, force_rank: bool = False, dry_run: bool = False) -> dict:
        if not self._scan_lock.acquire(blocking=False):
            return {"status": "busy", "error": "A scan is already running. Please wait."}
        self._scan_busy = True
        try:
            res = self._engine().run(force_rank=force_rank, dry_run=dry_run)
            if not dry_run and not self.demo_data and res.get("status") == "ok":
                try:
                    score = float(self.deeppocket_radar("1h")["regime"]["score"])
                except Exception:  # noqa: BLE001
                    score = None
                try:
                    res["shadow"] = shadow_mod.run(self.cfg, self.store, self._feed(), regime_score=score)
                except Exception as exc:  # noqa: BLE001 - the shadow lab must never break a scan
                    log.warning("shadow cycle failed: %s", exc)
                    res["shadow"] = {"error": self.safe(exc)[:160]}
            return res
        except RuntimeError as exc:  # another process holds the run lock
            return {"status": "busy", "error": self.safe(exc)}
        finally:
            self._scan_busy = False
            self._scan_lock.release()

    @staticmethod
    def _quiet_discord() -> Discord:
        class Quiet(Discord):
            def post(self, embed, content=""):
                return True

        return Quiet("")

    def seed_demo(self) -> None:
        """Populate the (isolated) demo store so the preview UI has content. Idempotent."""
        if not self.store.read("leaderboard.json", None):
            from .synth import FakeFeed
            Engine(self.cfg, self.store, FakeFeed(dp_mod.WATCHLIST_20[:8]), self._quiet_discord(), None).run(force_rank=True)
        book = self.store.read("signals.json", {"history": []})
        if not any((h.get("meta") or {}).get("synthetic") for h in book.get("history", [])):
            self._seed_demo_history()
        desk_mod.seed_demo(self.cfg, self.store)

    # ---- Auto Paper Desk
    def _desk(self) -> "desk_mod.Desk":
        return desk_mod.Desk(self.cfg, self.store, self._feed(), Discord(self.cfg.discord_webhook) if self.cfg.discord_webhook else None)

    def desk_view(self) -> dict:
        d = desk_mod.Desk(self.cfg, self.store, None)
        now = int(time.time() * 1000)
        st = d.load(now)
        v = desk_mod.build_view(st, d.dc, d.log.tail(160), now, d.log.count())
        v["synthetic"] = bool(self.demo_data or st.get("synthetic"))
        v["worker"] = {"in_process": bool(self._desk_thread and self._desk_thread.is_alive()), "readonly": self.guard.readonly}
        return v

    def desk_tick(self, force_rank: bool = False) -> dict:
        if self.demo_data:
            raise HttpError(400, "The demo desk is a recorded synthetic replay; start the real terminal to trade live (paper).")
        try:
            return self._desk().tick(force_rank=force_rank)
        except RuntimeError as exc:
            raise HttpError(409, self.safe(exc)) from None

    def desk_control(self, body: dict) -> dict:
        action = str(body.get("action") or "")
        if self.demo_data:
            raise HttpError(400, "Demo desk is read-only.")
        d = desk_mod.Desk(self.cfg, self.store, None)
        if action == "reset":
            if body.get("confirm") is not True:
                raise HttpError(400, "Reset erases the paper account and its history. Send confirm=true.")
            d.reset()
        elif action in ("pause", "resume"):
            d.control(action)
        else:
            raise HttpError(400, "action must be pause, resume or reset")
        return {"ok": True, "detail": f"Desk {action} done."}

    def start_desk_worker(self, seconds: int | None = None) -> bool:
        """Run the desk inside this process (every tick_seconds). For a PC that stays on; the cloud uses desk.yml instead."""
        if self.demo_data or self.guard.readonly or (self._desk_thread and self._desk_thread.is_alive()):
            return False
        every = int(seconds or desk_mod.DeskConfig.from_settings(self.cfg).tick_seconds)
        self._desk_stop.clear()

        def loop() -> None:
            while not self._desk_stop.is_set():
                try:
                    self._desk().tick()
                except Exception as exc:  # noqa: BLE001
                    log.warning("desk worker tick failed: %s", exc)
                self._desk_stop.wait(every)

        self._desk_thread = threading.Thread(target=loop, daemon=True, name="apex-desk")
        self._desk_thread.start()
        return True

    def stop_desk_worker(self) -> None:
        self._desk_stop.set()

    def _seed_demo_history(self) -> None:
        """SYNTHETIC closed trades (demo mode only) so Portfolio / Accuracy Lab have something to draw. Flagged in meta."""
        import numpy as _np
        rng = _np.random.default_rng(11)
        now_ms, syms, b = int(time.time() * 1000), dp_mod.WATCHLIST_20[:8], self.cfg.backtest
        strategies = list(STRATEGIES)[:4]

        def rec(kind: str, i: int, p_win: float, strategy: str, grade: str, meta: dict) -> dict:
            win = bool(rng.random() < p_win)
            entry = float(rng.uniform(20, 900)); risk = entry * 0.012
            created = now_ms - int((i + 1) * 5.5 * 3_600_000)
            cost = 2 * (b.fee_bps + b.slippage_bps) / 10_000 * entry / risk
            return {"key": f"{kind}|{syms[i % len(syms)]}|1h|{i}", "symbol": syms[i % len(syms)], "tf": "1h", "strategy": strategy, "origin": "Synthetic",
                    "side": "LONG" if i % 2 == 0 else "SHORT", "entry": entry, "stop": entry - risk if i % 2 == 0 else entry + risk,
                    "tp": entry + 2 * risk if i % 2 == 0 else entry - 2 * risk, "atr": risk / 1.5, "bar_ts": created, "grade": grade, "win_rate": 0.0,
                    "wilson": 0.0, "profit_factor": 0.0, "trades": 0, "created_ms": created, "executed": False, "order_info": {},
                    "status": "tp" if win else "sl", "result_r": round(b.rr - cost if win else -1 - cost, 3), "closed_ms": created + 3 * 3_600_000, "meta": {**meta, "synthetic": True}}

        book = self.store.read("signals.json", {"open": [], "history": [], "seen": {}})
        book["history"] = [rec("SYN", i, 0.47, strategies[i % len(strategies)], "B", {}) for i in range(36)] + book.get("history", [])
        self.store.write("signals.json", book)
        ideas = [rec("IDEA", i, 0.44 if i % 3 else 0.52, f"idea_tier_{'A' if i % 3 == 0 else 'B'}", "A" if i % 3 == 0 else "B", {"idea": True, "tier": "A" if i % 3 == 0 else "B", "quality": 80 if i % 3 == 0 else 62}) for i in range(45)]
        self.store.write("shadow.json", {"open": [], "history": ideas, "seen": {}})

    def run_selftest(self) -> dict:
        """Diagnostic: full pipeline on synthetic data in a THROWAWAY store (never touches real state)."""
        if not self._scan_lock.acquire(blocking=False):
            return {"status": "busy", "error": "A scan is already running."}
        self._scan_busy = True
        try:
            from .synth import FakeFeed
            with tempfile.TemporaryDirectory() as tmp:
                run = Engine(self.cfg, Store(Path(tmp)), FakeFeed(dp_mod.WATCHLIST_20[:8]), self._quiet_discord(), None).run(force_rank=True)
            return {"status": run.get("status", "ok"), "run": run, "error": "; ".join(map(str, run.get("errors", [])))[:300] or None}
        finally:
            self._scan_busy = False
            self._scan_lock.release()

    def check_connections(self, test_discord: bool = False) -> dict:
        res: dict[str, Any] = {}
        try:
            feed = self._feed()
            syms = feed.universe(3)
            b = feed.candles(syms[0], self.cfg.timeframes[0], 120)
            res["market_data"] = {"ok": True, "detail": f"Connected via {getattr(feed.active, 'name', 'synthetic')} ({syms[0]}, {len(b)} bars)"}
        except Exception as exc:  # noqa: BLE001
            res["market_data"] = {"ok": False, "detail": self.safe(exc)[:300]}
        if self.cfg.discord_webhook:
            if test_discord:
                ok = Discord(self.cfg.discord_webhook).post({"title": f"✅ Northline Apex {__version__} connected", "color": 0x10B981,
                                                             "description": "Webhook verified. Signals and briefings will arrive here."})
                res["discord"] = {"ok": ok, "detail": "Test alert sent to Discord." if ok else "Webhook POST failed"}
            else:
                res["discord"] = {"ok": True, "detail": "Webhook configured (use Test Discord Ping to verify)"}
        else:
            res["discord"] = {"ok": False, "detail": "DISCORD_WEBHOOK_URL not set"}
        res["etf_flows"] = {"ok": True, "detail": "CryptoETF.today API key active" if self.cfg.cryptoetf_api_key else "Public Farside fallback active"}
        if self.cfg.api_key and self.cfg.api_secret:
            try:
                ex = BinanceDemo(self.cfg.api_key, self.cfg.api_secret)
                res["binance_demo"] = {"ok": True, "detail": f"Demo equity ${ex.equity():,.2f} USDT - {len(ex.positions())} open positions"}
            except Exception as exc:  # noqa: BLE001
                res["binance_demo"] = {"ok": False, "detail": self.safe(exc)[:300]}
        else:
            res["binance_demo"] = {"ok": False, "detail": "No Binance demo keys saved (signal-only mode)"}
        llm = "OpenRouter" if self.cfg.openrouter_key else "Google Gemini" if self.cfg.google_api_key else "OpenAI" if self.cfg.openai_api_key else None
        res["ai_war_room"] = {"ok": True, "detail": f"LLM active: {llm}" if llm else "No LLM key: deterministic quantitative engine in use"}
        return res

    # ---- discord (rate limited: one post per 4 s)
    def _discord_gate(self) -> None:
        if not self.cfg.discord_webhook:
            raise HttpError(400, "DISCORD_WEBHOOK_URL is not set. Add it in Settings & Keys.")
        with self._post_lock:
            now = time.time()
            if now - self._last_post < 4.0:
                raise HttpError(429, "Please wait a few seconds between Discord posts.")
            self._last_post = now

    def track_signal(self, body: dict) -> dict:
        rec = journal.record_manual(self.store, body, "desk")
        return {"ok": True, "signal": rec, "detail": f"{rec['symbol']} {rec['side']} added to your manual desk trades (kept out of the engine's accuracy stats)."}

    def close_signal(self, body: dict) -> dict:
        found = journal.close_manual(self.store, str(body.get("key") or ""), str(body.get("outcome") or "tp").lower(), self.cfg.backtest)
        r = found["result_r"]
        return {"ok": True, "closed": found, "detail": f"Closed {found['symbol']} ({found['status'].upper()} {r:+.2f}R, self-reported)."}

    def send_trade_ticket_discord(self, body: dict) -> dict:
        self._discord_gate()
        sym = valid_symbol(body.get("symbol"))
        side = "SHORT" if str(body.get("side", "LONG")).upper() == "SHORT" else "LONG"
        entry, sl = to_float(body.get("entry"), "entry", lo=1e-12), to_float(body.get("sl"), "sl", lo=1e-12)
        tp1, tp2 = to_float(body.get("tp1"), "tp1", 0.0, lo=0), to_float(body.get("tp2"), "tp2", 0.0, lo=0)
        self._validate_levels(side, entry, sl, tp2 or tp1 or None)
        rr = to_float(body.get("rr"), "rr", 0.0, lo=0, hi=1000)
        risk_usd, pos_usd = to_float(body.get("risk_usd"), "risk_usd", 0.0, lo=0), to_float(body.get("pos_usd"), "pos_usd", 0.0, lo=0)
        lev = to_float(body.get("leverage"), "leverage", 1.0, lo=1, hi=125)
        tracked, track_err = None, None
        if body.get("track", True) and (tp2 > 0 or tp1 > 0):
            try:
                tracked = journal.record_manual(self.store, {**body, "symbol": sym, "side": side, "entry": entry, "sl": sl, "tp1": tp1, "tp2": tp2}, "desk")
            except HttpError as exc:
                track_err = exc.message
        note = clean_text(body.get("note") or "Future Admiral × Northline Apex Desk Setup", 900)
        embed = {"title": f"🎯 {side} {sym} — Future Admiral Desk Setup", "color": 0x10B981 if side == "LONG" else 0xF43F5E, "description": note,
                 "fields": [{"name": "Entry", "value": f"`{entry:.6g}`", "inline": True}, {"name": "Stop Loss", "value": f"`{sl:.6g}`", "inline": True},
                            {"name": "R:R", "value": f"`1 : {rr:.2f}`", "inline": True}, {"name": "TP1", "value": f"`{tp1:.6g}`", "inline": True},
                            {"name": "TP2", "value": f"`{tp2:.6g}`", "inline": True},
                            {"name": "Sizing", "value": f"`${pos_usd:,.0f}` @ `{lev:g}x` (risk `${risk_usd:,.2f}`)", "inline": True}]}
        ok = Discord(self.cfg.discord_webhook).post(embed)
        detail = ("Trade setup posted to Discord" if ok else "Discord webhook failed") + (
            " and tracked in your manual desk trades." if tracked else (f" (not tracked: {track_err})." if track_err else "."))
        return {"ok": ok, "tracked": bool(tracked), "detail": detail}

    def send_discord_briefing(self) -> dict:
        self._discord_gate()
        regime = self.deeppocket_radar(tf="1h")["regime"]
        wl = self.watchlist_desk()
        b = wl["breadth"]
        alerts = ", ".join(wl["high_alerts"][:6]) or "None forming right now"
        btc = regime.get("etf", {}).get("BTC", {})
        etf_txt = (f"{btc.get('status', 'N/A')} · 1d ${btc.get('latest_usd_m', 0):+.1f}M · 7d ${btc.get('seven_day_usd_m', 0):+.1f}M ({btc.get('source', '')})"
                   if btc.get("latest_usd_m") is not None else "Unavailable")
        comp = [f"**{v['label']}**: `{v['score']:+.0f}` — {v['detail']}" for v in regime["components"].values()]
        sc = regime["score"]
        embed = {"title": f"🏛️ Future Admiral × Northline Apex — Market Briefing ({regime['label']} {sc:+.0f}/100)",
                 "color": 0x10B981 if sc >= 15 else (0xF43F5E if sc <= -15 else 0xF59E0B),
                 "description": f"**High-Alert Radar:** {alerts}\n**1H Breadth ({b['total']} pairs):** 🟢 {b['bullish']} · 🔴 {b['bearish']} · ⚪ {b['mixed']}\n"
                                f"**Session:** {regime['session']['name']} ({regime['session']['quality']})",
                 "fields": [{"name": "🌍 Global Macro Tape", "value": str(regime["macro"].get("tape", "—"))[:1000], "inline": False},
                            {"name": "🏦 Spot ETF Flows (BTC)", "value": etf_txt, "inline": False},
                            {"name": "📊 10-Factor Regime", "value": "\n".join(comp)[:1000], "inline": False}]}
        ok = Discord(self.cfg.discord_webhook).post(embed)
        return {"ok": ok, "detail": "Briefing posted to Discord." if ok else "Discord webhook failed"}

    # ---- settings (API keys). Validated, atomic, audited. Never returns secret values.
    def save_settings(self, payload: dict) -> dict:
        updates = validate_env_updates(payload)
        if updates.get("EXECUTE") == "true":
            have_key = updates.get("BINANCE_API_KEY") or self.cfg.api_key
            have_sec = updates.get("BINANCE_API_SECRET") or self.cfg.api_secret
            if not (have_key and have_sec):
                raise HttpError(400, "EXECUTE cannot be enabled before Binance DEMO API key and secret are saved.")
        try:
            changed = update_env_file(self.env_path, updates)
        except OSError:
            raise HttpError(500, "Could not write the .env file (read-only deployment?). Set the keys through your host's environment variables instead.") from None
        for k, v in updates.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v
        self.cfg = cfg_mod.load(self.config_path, env=dict(os.environ))
        self._shared_feed = None
        self.cache.clear()
        return {"ok": True, "updated": changed, "env_status": self.overview()["env_status"]}

    # ---- routing
    def api_get(self, path: str, q: Callable[[str, str | None], str | None]) -> dict | Raw:
        force = (q("refresh", "0") or "0") in ("1", "true", "yes")
        routes: dict[str, Callable[[], dict | Raw]] = {
            "/api/health": self.health,
            "/api/meta": self.meta,
            "/api/status": self.status,
            "/api/tickers": lambda: self.tickers(force),
            "/api/overview": self.overview,
            "/api/candles": lambda: self.candles(q("symbol", "BTCUSDT") or "", q("tf", "1h") or "", to_int(q("limit", "240"), "limit", 240, 60, 500)),
            "/api/orderbook": lambda: self.orderbook(q("symbol", "BTCUSDT") or ""),
            "/api/deeppocket": lambda: self.deeppocket_radar(q("tf", "1h") or "1h", force),
            "/api/watchlist": lambda: self.watchlist_desk(force),
            "/api/derivatives": lambda: self.derivatives_liquidity(force),
            "/api/analytics": lambda: self.analytics(q("scope", "engine") or "engine"),
            "/api/accuracy": self.accuracy,
            "/api/desk": self.desk_view,
            "/api/correlation": lambda: self.correlation(q("tf", "1h") or "1h", force),
            "/api/export.csv": self.export_csv,
            "/api/audit": lambda: {"entries": self.audit.tail(60)},
        }
        fn = routes.get(path)
        if fn is None:
            raise HttpError(404, "Not found.")
        return fn()

    def api_post(self, path: str, body: dict, client: str = "?") -> dict:
        def audited(action: str, fn: Callable[[], dict], detail: str = "") -> dict:
            try:
                res = fn()
            except HttpError as exc:
                self.audit.write(action, False, client, f"{detail} -> {exc.message}")
                raise
            ok = res.get("ok", res.get("status") not in ("busy", "error")) if isinstance(res, dict) else True
            self.audit.write(action, bool(ok), client, detail)
            return res

        if path == "/api/scan":
            fr, dr = bool(body.get("force_rank")), bool(body.get("dry_run"))
            return audited("scan", lambda: self.run_scan(fr, dr), f"force_rank={fr} dry_run={dr}")
        if path == "/api/backtest":
            return self.run_backtest(body.get("symbol"), body.get("tf"))
        if path == "/api/agents":
            return self.war_room(body.get("symbol"), body.get("tf"))
        if path == "/api/risk":
            return self.risk(body)
        if path == "/api/check":
            return audited("check", lambda: self.check_connections(bool(body.get("discord"))), f"discord_ping={bool(body.get('discord'))}")
        if path == "/api/settings":
            keys = sorted(k for k in SETTING_KEYS if k in body and (body[k] not in ("", None) or k == "EXECUTE"))
            return audited("settings", lambda: self.save_settings(body), "fields=" + ",".join(keys))
        if path == "/api/signal/discord":
            return audited("discord_ticket", lambda: self.send_trade_ticket_discord(body), str(body.get("symbol", ""))[:20])
        if path == "/api/signal/track":
            return audited("track_signal", lambda: self.track_signal(body), str(body.get("symbol", ""))[:20])
        if path == "/api/signal/close":
            return audited("close_signal", lambda: self.close_signal(body), str(body.get("outcome", ""))[:20])
        if path == "/api/briefing/discord":
            return audited("discord_briefing", self.send_discord_briefing)
        if path == "/api/selftest":
            return audited("selftest", self.run_selftest)
        if path == "/api/desk/tick":
            return audited("desk_tick", lambda: {"ok": True, **self.desk_tick(bool(body.get("force_rank")))}, "manual tick")
        if path == "/api/desk/control":
            return audited("desk_control", lambda: self.desk_control(body), str(body.get("action", ""))[:12])
        if path == "/api/auth/verify":
            return {"ok": True}
        raise HttpError(404, "Not found.")

    def start_auto_scan(self, minutes: int) -> bool:
        """Optional background scanner for a terminal that stays open. Off by default (config [live] auto_scan_minutes)."""
        if minutes < 5 or self.demo_data or self.guard.readonly:
            return False
        self.auto_scan_minutes = int(minutes)
        self._auto_stop = threading.Event()

        def loop() -> None:
            while not self._auto_stop.wait(minutes * 60):
                try:
                    self.audit.write("auto_scan", True, "scheduler", f"every {minutes} min")
                    res = self.run_scan(False, False)
                    log.info("auto-scan: %s signals=%s", res.get("status"), res.get("signals"))
                except Exception as exc:  # noqa: BLE001
                    log.warning("auto-scan failed: %s", exc)
                    self.audit.write("auto_scan", False, "scheduler", self.safe(exc)[:200])

        threading.Thread(target=loop, daemon=True, name="apex-autoscan").start()
        return True

    def stop_auto_scan(self) -> None:
        ev = getattr(self, "_auto_stop", None)
        if ev:
            ev.set()

    def build_cloud_site(self, out_dir: str | Path = "site") -> dict:
        from .cloud import build_cloud_site
        return build_cloud_site(self, out_dir)


# --------------------------------------------------------------------------- HTTP layer
def make_handler(app: TerminalApp):
    guard = app.guard

    class Handler(BaseHTTPRequestHandler):
        server_version = "NorthlineApex"
        sys_version = ""
        timeout = 30  # drop stalled / slow-loris connections

        def log_message(self, fmt: str, *args: Any) -> None:
            log.debug("%s - %s", self.address_string(), fmt % args)

        def _client(self) -> str:
            """Trust CF-Connecting-IP only when the TCP peer is the local cloudflared process."""
            peer = self.client_address[0]
            if peer in ("127.0.0.1", "::1"):
                return self.headers.get("CF-Connecting-IP") or peer
            return peer

        def _send(self, status: int, body: bytes, ctype: str, extra: dict[str, str] | None = None, cache: str = "no-store") -> None:
            headers = {**security_headers(), "Cache-Control": cache, **(extra or {})}
            if len(body) > 1024 and "gzip" in self.headers.get("Accept-Encoding", "") and ctype.split(";")[0] in (
                    "application/json", "text/html", "text/css", "text/javascript", "text/csv", "image/svg+xml"):
                body = gzip.compress(body, 5)
                headers["Content-Encoding"] = "gzip"
                headers["Vary"] = "Accept-Encoding"
            self.send_response(status)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(body)))
            for k, v in headers.items():
                self.send_header(k, v)
            self.end_headers()
            if self.command != "HEAD":
                self.wfile.write(body)

        def _json(self, payload: Any, status: int = 200) -> None:
            self._send(status, json.dumps(_clean(payload), separators=(",", ":")).encode("utf-8"), "application/json; charset=utf-8")

        def _read_json(self) -> dict:
            self._body_read = True
            try:
                length = int(self.headers.get("Content-Length", "0") or 0)
            except ValueError:
                raise HttpError(400, "Bad Content-Length.") from None
            if length > MAX_JSON_BYTES:
                if length <= 262_144:
                    try:
                        self.rfile.read(length)
                    except Exception:  # noqa: BLE001
                        pass
                raise HttpError(413, "Request body too large.")
            if length <= 0:
                return {}
            try:
                data = json.loads(self.rfile.read(length).decode("utf-8"))
            except (ValueError, UnicodeDecodeError):
                raise HttpError(400, "Body must be valid JSON.") from None
            if not isinstance(data, dict):
                raise HttpError(400, "Body must be a JSON object.")
            return data

        def _static(self, path: str) -> None:
            rel = urllib.parse.unquote(path).lstrip("/") or "index.html"
            if "\x00" in rel or "\\" in rel or any(part in ("..", "") for part in rel.split("/")):
                raise HttpError(404, "Not found.")
            target = (UI_DIR / rel).resolve()
            ext = target.suffix.lower()
            if UI_DIR.resolve() not in target.parents or not target.is_file() or ext not in STATIC_TYPES:
                raise HttpError(404, "Not found.")
            data = target.read_bytes()
            st = target.stat()
            etag = '"' + hashlib.md5(f"{st.st_mtime_ns}-{st.st_size}".encode()).hexdigest()[:16] + '"'
            if self.headers.get("If-None-Match") == etag:
                self.send_response(304)
                self.send_header("ETag", etag)
                for k, v in security_headers().items():
                    self.send_header(k, v)
                self.end_headers()
                return
            self._send(200, data, STATIC_TYPES[ext], {"ETag": etag}, cache="no-cache")

        def _handle(self, method: str) -> None:
            parsed = urllib.parse.urlparse(self.path)
            path = parsed.path
            qs = urllib.parse.parse_qs(parsed.query)
            client = self._client()
            try:
                guard.check(method, path, self.headers, client)
                if method in ("GET", "HEAD") and not path.startswith("/api/"):
                    return self._static(path)
                if method == "POST":
                    out = app.api_post(path, self._read_json(), client)
                else:
                    out = app.api_get(path, lambda k, d=None: (qs.get(k) or [d])[0])
                if isinstance(out, Raw):
                    return self._send(200, out.body, out.ctype, out.headers)
                self._json(out)
            except HttpError as exc:
                if not getattr(self, "_body_read", False):
                    try:
                        cl = int(self.headers.get("Content-Length", "0") or 0)
                        if 0 < cl <= 262_144:
                            self.rfile.read(cl)
                    except Exception:  # noqa: BLE001
                        pass
                self._json({"error": exc.message}, exc.status)
            except DataError as exc:
                self._json({"error": "Market data unavailable: " + app.safe(exc)[:200]}, 502)
            except (BrokenPipeError, ConnectionResetError):
                pass
            except Exception:  # noqa: BLE001
                log.exception("%s %s failed", method, path)
                self._json({"error": "Internal server error. See the server console for details."}, 500)

        def do_GET(self) -> None:  # noqa: N802
            self._handle("GET")

        def do_HEAD(self) -> None:  # noqa: N802
            self._handle("HEAD")

        def do_POST(self) -> None:  # noqa: N802
            self._handle("POST")

        def _deny(self) -> None:
            try:
                cl = int(self.headers.get("Content-Length", "0") or 0)
                if 0 < cl <= MAX_JSON_BYTES:
                    self.rfile.read(cl)
            except Exception:  # noqa: BLE001
                pass
            self._json({"error": "Method not allowed."}, 405)

        do_PUT = do_DELETE = do_PATCH = do_OPTIONS = _deny  # noqa: N815

    return Handler


class _Server(ThreadingHTTPServer):
    daemon_threads = True
    request_queue_size = 64
    allow_reuse_address = True


def is_loopback(host: str) -> bool:
    return host in LOOPBACK_HOSTS or host.startswith("127.")


def create_server(cfg: Settings, host: str = "127.0.0.1", port: int = 43123, demo_data: bool = False, token: str = "",
                  readonly: bool = False, extra_hosts: tuple[str, ...] = (), config_path: str | Path = "config/config.toml",
                  env_path: str | Path | None = None) -> tuple[_Server, TerminalApp]:
    if not is_loopback(host) and not token:
        raise ValueError("Refusing to listen on a non-loopback address without APEX_ACCESS_TOKEN.")
    guard = Guard(token=token, readonly=readonly, extra_hosts=extra_hosts)
    app = TerminalApp(cfg, demo_data=demo_data, config_path=config_path, env_path=env_path, guard=guard)
    if demo_data:
        app.seed_demo()
    return _Server((host, port), make_handler(app)), app


def serve(cfg: Settings, host: str = "127.0.0.1", port: int = 43123, open_browser: bool = False, demo_data: bool = False,
          token: str = "", readonly: bool = False, extra_hosts: tuple[str, ...] = (), config_path: str | Path = "config/config.toml",
          desk_worker: bool = False) -> None:
    server, app = create_server(cfg, host, port, demo_data, token, readonly, extra_hosts, config_path)
    url = f"http://{host}:{server.server_address[1]}"
    print(f"Northline Apex {__version__} running at {url}", flush=True)
    print(f"  mode: {app.mode}{' · READ-ONLY' if readonly else ''} · access token: {'REQUIRED' if token else 'not set (loopback only)'}", flush=True)
    if token and len(token) < 16:
        print("  WARNING: APEX_ACCESS_TOKEN is short - use at least 16 random characters (python -m unified token).", flush=True)
    print("Press Ctrl+C to stop.", flush=True)
    if open_browser:
        target = url + (f"/#token={urllib.parse.quote(token)}" if token and is_loopback(host) else "")
        threading.Timer(0.8, lambda: webbrowser.open(target)).start()
    try:
        if desk_worker or bool((cfg.raw.get("desk", {}) or {}).get("auto_run", False)):
            if app.start_desk_worker():
                print(f"  Auto Paper Desk running inside this terminal (tick every {desk_mod.DeskConfig.from_settings(cfg).tick_seconds}s, paper money only)", flush=True)
        mins = int(cfg.live.get("auto_scan_minutes", 0) or 0)
        if app.start_auto_scan(mins):
            print(f"  background auto-scan every {mins} min (config [live] auto_scan_minutes; 0 = off)", flush=True)
        server.serve_forever()
    except KeyboardInterrupt:
        print(f"\nShutting down Northline Apex {__version__}...", flush=True)
    finally:
        app.stop_auto_scan()
        app.stop_desk_worker()
        server.server_close()
