"""Static HTML report (no JS, no external assets) built from the state files."""
from __future__ import annotations

import html
from datetime import datetime, timezone

from .state import Store


def _e(x) -> str:
    return html.escape(str(x))


def build(store: Store) -> str:
    board = store.read("leaderboard.json", {})
    book = store.read("signals.json", {"open": [], "history": []})
    live = store.read("live_stats.json", {})
    runs = store.read("runs.json", [])

    def rows_sel() -> str:
        out = []
        for c in board.get("selected", []):
            a = {"win_rate": 0, "wilson": 0, "pf": 0, "expectancy": 0, "n": 0, **c.get("all", {})}
            h = {"pf": 0, "n": 0, **c.get("hold", {})}
            lv = live.get(f"{c['symbol']}|{c['tf']}|{c['strategy']}", {})
            out.append(f"<tr><td>{_e(c['symbol'])}</td><td>{_e(c['tf'])}</td><td>{_e(c['strategy'])}<small> {_e(c['origin'])}</small></td>"
                       f"<td>{a['win_rate']:.0%}</td><td>{a['wilson']:.0%}</td><td>{a['pf']:.2f}</td><td>{a['expectancy']:+.2f}R</td>"
                       f"<td>{a['n']}</td><td>{h['pf']:.2f} / {h['n']}</td><td>{lv.get('wins', 0)}/{lv.get('n', 0)}</td></tr>")
        return "".join(out) or "<tr><td colspan=10>No combination passed every gate. The engine stays quiet.</td></tr>"

    def rows_strat() -> str:
        return "".join(f"<tr><td>{_e(s['strategy'])}</td><td>{_e(s['origin'])}</td><td>{_e(s['tf'])}</td><td>{s['passed']}/{s['combos']}</td>"
                       f"<td>{s['win_rate']:.0%}</td><td>{s['avg_r']:+.2f}R</td><td>{s['trades']}</td></tr>"
                       for s in board.get("strategy_summary", []))

    def rows_hist() -> str:
        out = []
        for h in reversed((book.get("open", []) + book.get("history", []))[-40:]):
            r = h.get("result_r")
            out.append(f"<tr><td>{datetime.fromtimestamp(h['created_ms'] / 1000, timezone.utc):%m-%d %H:%M}</td><td>{_e(h['symbol'])}</td>"
                       f"<td>{_e(h['side'])}</td><td>{_e(h['strategy'])}</td><td>{h['entry']:.6g}</td><td>{h['stop']:.6g}</td><td>{h['tp']:.6g}</td>"
                       f"<td>{_e(h['status'])}</td><td>{'' if r is None else f'{r:+.2f}R'}</td><td>{'demo' if h.get('executed') else ''}</td></tr>")
        return "".join(out) or "<tr><td colspan=10>No signals yet.</td></tr>"

    last = runs[-1] if runs else {}
    done = [h for h in book.get("history", []) if h.get("result_r") is not None]
    wins = sum(h["result_r"] > 0 for h in done)
    return f"""<!doctype html><html lang="en"><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>Northline Unified – Report</title><style>
:root{{--bg:#fff;--fg:#0f172a;--mut:#64748b;--line:#e2e8f0;--card:#f8fafc}}
@media(prefers-color-scheme:dark){{:root{{--bg:#0b1020;--fg:#e5e7eb;--mut:#94a3b8;--line:#1f2937;--card:#111827}}}}
body{{margin:0;padding:24px;background:var(--bg);color:var(--fg);font:14px/1.5 system-ui,sans-serif}}
h1{{margin:0 0 4px}}h2{{margin:28px 0 8px}}.mut{{color:var(--mut)}}small{{color:var(--mut)}}
.kpi{{display:flex;gap:12px;flex-wrap:wrap;margin:16px 0}}.kpi div{{background:var(--card);border:1px solid var(--line);border-radius:10px;padding:10px 14px}}
.kpi b{{display:block;font-size:20px}}.wrap{{overflow-x:auto}}table{{border-collapse:collapse;width:100%;min-width:640px}}
th,td{{padding:6px 10px;border-bottom:1px solid var(--line);text-align:left;white-space:nowrap}}th{{color:var(--mut);font-weight:600}}
</style><h1>Northline Unified</h1><div class="mut">Generated {datetime.now(timezone.utc):%Y-%m-%d %H:%M} UTC · demo / educational · not financial advice</div>
<div class="kpi"><div>Tested combos<b>{board.get('tested', 0)}</b></div><div>Passed all gates<b>{board.get('passed', 0)}</b></div>
<div>Open signals<b>{len(book.get('open', []))}</b></div><div>Forward results<b>{wins}/{len(done)} wins</b></div>
<div>Last scan<b>{_e(last.get('at', '-'))[:16]}</b></div></div>
<h2>Active (selected) combinations</h2><div class="wrap"><table><tr><th>Symbol</th><th>TF</th><th>Strategy</th><th>Win rate</th><th>WR lower bound</th><th>PF</th><th>Expectancy</th><th>Trades</th><th>Holdout PF / n</th><th>Live W/N</th></tr>{rows_sel()}</table></div>
<h2>Strategies overall</h2><div class="wrap"><table><tr><th>Strategy</th><th>Origin</th><th>TF</th><th>Passed</th><th>Win rate</th><th>Avg R</th><th>Trades</th></tr>{rows_strat()}</table></div>
<h2>Recent signals</h2><div class="wrap"><table><tr><th>Time (UTC)</th><th>Symbol</th><th>Side</th><th>Strategy</th><th>Entry</th><th>Stop</th><th>Target</th><th>Status</th><th>Result</th><th></th></tr>{rows_hist()}</table></div></html>"""
