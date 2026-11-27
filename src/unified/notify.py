"""Discord notifications. Retries on 429, never raises into the trading loop."""
from __future__ import annotations

import logging
import time
from datetime import datetime, timezone
from typing import Any

import requests

from .models import Signal

log = logging.getLogger("unified.notify")
GREEN, RED, AMBER, BLUE, GREY = 0x10B981, 0xEF4444, 0xF59E0B, 0x3B82F6, 0x6B7280
FOOTER = "Northline Unified • Demo / educational signals • Not financial advice"


def _fmt(x: float) -> str:
    if x == 0:
        return "0"
    digits = 2 if abs(x) >= 100 else 4 if abs(x) >= 1 else 6
    return f"{x:,.{digits}f}"


class Discord:
    def __init__(self, webhook: str, session: requests.Session | None = None, username: str = "Northline Unified"):
        self.webhook = webhook
        self.s = session or requests.Session()
        self.username = username
        self.sent = 0
        self.failed = 0

    @property
    def enabled(self) -> bool:
        return bool(self.webhook)

    def post(self, embed: dict[str, Any], content: str = "") -> bool:
        if not self.enabled:
            return False
        embed = {**embed, "footer": {"text": FOOTER}, "timestamp": datetime.now(timezone.utc).isoformat()}
        body = {"username": self.username, "embeds": [embed], "allowed_mentions": {"parse": []}}
        if content:
            body["content"] = content[:1900]
        for attempt in range(4):
            try:
                r = self.s.post(self.webhook, json=body, timeout=10)
                if r.status_code == 429:
                    try:
                        wait = float(r.json().get("retry_after", 1.5))
                    except ValueError:
                        wait = 1.5
                    time.sleep(min(wait, 10.0))
                    continue
                if r.status_code >= 500:
                    time.sleep(1 + attempt)
                    continue
                if r.status_code >= 400:
                    log.error("Discord rejected the message: HTTP %s", r.status_code)
                    self.failed += 1
                    return False
                self.sent += 1
                return True
            except requests.RequestException as exc:
                log.warning("Discord post failed (%s), attempt %s", type(exc).__name__, attempt + 1)
                time.sleep(1 + attempt)
        self.failed += 1
        return False

    # ---- embeds ---------------------------------------------------------------------------
    def signal(self, s: Signal, executed_note: str = "") -> bool:
        long = s.side == "LONG"
        rr = abs(s.tp - s.entry) / s.risk if s.risk else 0
        fields = [
            {"name": "Pair", "value": f"`{s.symbol}` · {s.tf}", "inline": True},
            {"name": "Side", "value": "🟢 **LONG**" if long else "🔴 **SHORT**", "inline": True},
            {"name": "Grade", "value": f"**{s.grade}**", "inline": True},
            {"name": "Entry (market)", "value": f"`{_fmt(s.entry)}`", "inline": True},
            {"name": "Stop loss", "value": f"`{_fmt(s.stop)}` ({s.risk / s.entry:.2%})", "inline": True},
            {"name": "Take profit", "value": f"`{_fmt(s.tp)}` ({rr:.1f}R)", "inline": True},
            {"name": "Strategy", "value": f"`{s.strategy}` · {s.origin}", "inline": False},
            {"name": "Backtest proof", "value": (f"Win rate **{s.win_rate:.0%}** (lower bound {s.wilson:.0%}) · "
                                                 f"PF **{s.profit_factor:.2f}** · {s.trades} trades"), "inline": False},
        ]
        if executed_note:
            fields.append({"name": "Demo execution", "value": executed_note[:900], "inline": False})
        return self.post({"title": f"{'🟢' if long else '🔴'} {s.side} {s.symbol}", "color": GREEN if long else RED, "fields": fields})

    def result(self, s: Signal) -> bool:
        win = (s.result_r or 0) > 0
        title = {"tp": "🎯 Take profit hit", "sl": "🛑 Stop loss hit", "expired": "⌛ Signal expired"}.get(s.status, "Signal closed")
        return self.post({"title": f"{title}: {s.side} {s.symbol}", "color": GREEN if win else RED if s.status == "sl" else GREY,
                          "description": f"`{s.strategy}` · {s.tf}\nResult **{(s.result_r or 0):+.2f}R**"})

    def heartbeat(self, run: dict[str, Any]) -> bool:
        n = run.get("signals", 0)
        failed = run.get("status") == "error"
        title = ("🚨 Scan failed: no market data" if failed
                 else f"✅ Scan complete: {n} signal(s)" if n else "🟡 Scan complete: no setup")
        lines = [
            f"Symbols **{run.get('symbols', 0)}** · timeframes `{', '.join(run.get('timeframes', []))}` · data `{run.get('provider', '?')}`",
            f"Active combos **{run.get('active_combos', 0)}** (of {run.get('tested', 0)} tested)",
            f"Open signals **{run.get('open_signals', 0)}** · demo orders **{run.get('orders', 0)}**",
        ]
        if run.get("skipped"):
            lines.append("Skipped: " + "; ".join(f"{k} ×{v}" for k, v in run["skipped"].items()))
        if run.get("errors"):
            lines.append("⚠️ " + "; ".join(run["errors"][:3]))
        return self.post({"title": title, "color": RED if failed else AMBER if run.get("errors") else (GREEN if n else BLUE),
                          "description": "\n".join(lines)[:1900]})

    def leaderboard(self, board: dict[str, Any], live: dict[str, Any]) -> bool:
        rows = []
        for c in board.get("selected", [])[:8]:
            a = c["all"]
            lv = live.get(f"{c['symbol']}|{c['tf']}|{c['strategy']}")
            tail = f" · live {lv['wins']}/{lv['n']}" if lv and lv.get("n") else ""
            rows.append(f"`{c['symbol']}` {c['tf']} **{c['strategy']}** — WR {a['win_rate']:.0%} · PF {a['pf']:.2f} · {a['n']}t{tail}")
        body = "\n".join(rows) if rows else "No combination passed all gates right now. The engine stays quiet instead of guessing."
        return self.post({"title": "📊 Leaderboard refreshed", "color": BLUE,
                          "description": f"Tested **{board.get('tested', 0)}**, passed **{board.get('passed', 0)}**\n\n{body}"[:3900]})
