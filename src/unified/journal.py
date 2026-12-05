"""Manual desk trades: tracked by the user, kept strictly separate from the engine's own accuracy numbers."""
from __future__ import annotations

import time
from typing import Any

from .backtest import BacktestParams
from .models import Signal, is_manual
from .security import HttpError, clean_text, to_float, valid_symbol, valid_tf
from .state import Store

LOCK_WAIT_S = 20.0


def _locked(store: Store):
    return store.lock(timeout=LOCK_WAIT_S)


def record_manual(store: Store, body: dict[str, Any], source: str = "desk") -> dict[str, Any]:
    """Validate and store one hand-tracked trade. Raises HttpError on bad input."""
    sym = valid_symbol(body.get("symbol"))
    side = "SHORT" if str(body.get("side", "LONG")).upper() == "SHORT" else "LONG"
    entry = to_float(body.get("entry"), "entry", lo=1e-12)
    sl = to_float(body.get("sl", body.get("stop")), "sl", lo=1e-12)
    tp_raw = body.get("tp2") or body.get("tp1") or body.get("tp")
    tp = to_float(tp_raw, "tp", lo=1e-12)
    tf = valid_tf(body.get("tf") or "1h")
    if (side == "LONG" and not sl < entry < tp) or (side == "SHORT" and not tp < entry < sl):
        raise HttpError(400, f"For a {side}, stop and take-profit must be on opposite sides of entry"
                             f" ({'stop < entry < target' if side == 'LONG' else 'target < entry < stop'}).")
    now_ms = int(time.time() * 1000)
    risk = abs(entry - sl)
    sig = Signal(key=f"MANUAL|{sym}|{side}|{now_ms}", symbol=sym, tf=tf, strategy="desk_manual", origin="FutureAdmiral", side=side,
                 entry=round(entry, 8), stop=round(sl, 8), tp=round(tp, 8), atr=round(risk / 1.5, 8), bar_ts=now_ms, grade="-",
                 win_rate=0.0, wilson=0.0, profit_factor=0.0, trades=0, created_ms=now_ms, executed=False, status="open",
                 meta={"manual": True, "source": source})
    try:
        with _locked(store):
            book = store.read("signals.json", {"open": [], "history": [], "seen": {}})
            book["open"] = [r for r in book.get("open", []) if not (r.get("symbol") == sym and is_manual(r))]   # one manual trade per coin
            book["open"].append(sig.to_dict())
            store.write("signals.json", book)
    except RuntimeError:
        raise HttpError(409, "A scan is writing the journal right now. Try again in a few seconds.") from None
    return sig.to_dict()


def close_manual(store: Store, key: str, outcome: str, p: BacktestParams) -> dict[str, Any]:
    """Close a hand-tracked trade with a self-reported outcome. Engine signals can never be closed by hand."""
    key = clean_text(key, 120)
    outcome = outcome if outcome in ("tp", "sl", "expired") else "expired"
    try:
        with _locked(store):
            book = store.read("signals.json", {"open": [], "history": [], "seen": {}})
            found, remain = None, []
            for r in book.get("open", []):
                if found is None and r.get("key") == key:
                    found = dict(r)
                else:
                    remain.append(r)
            if found is None:
                raise HttpError(404, "Open signal not found.")
            if not is_manual(found):
                raise HttpError(400, "Engine signals close automatically from market data; only manual desk trades can be closed by hand.")
            risk = abs(float(found["entry"]) - float(found["stop"])) or 1.0
            cost = 2.0 * (p.fee_bps + p.slippage_bps) / 10_000.0 * float(found["entry"]) / risk
            rr = abs(float(found["tp"]) - float(found["entry"])) / risk
            found["status"] = outcome
            found["result_r"] = round(rr - cost if outcome == "tp" else (-1.0 - cost if outcome == "sl" else -cost), 3)
            found["closed_ms"] = int(time.time() * 1000)
            found.setdefault("meta", {})["self_reported"] = True
            book["open"] = remain
            book.setdefault("history", []).append(found)
            book["history"] = book["history"][-400:]
            store.write("signals.json", book)
    except RuntimeError:
        raise HttpError(409, "A scan is writing the journal right now. Try again in a few seconds.") from None
    return found
