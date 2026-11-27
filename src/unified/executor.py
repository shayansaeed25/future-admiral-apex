"""Binance USDⓈ-M Futures DEMO executor (signed REST, no third-party SDK).

Safety design:
  * refuses to run against anything but the demo host: live trading is intentionally not implemented
  * every entry gets an exchange-side stop and target (closePosition, mark-price trigger)
  * conditional orders use the Algo Order endpoint (/fapi/v1/algoOrder). Binance moved
    STOP_MARKET / TAKE_PROFIT_MARKET there in Dec 2025
  * if the stop cannot be placed, the position is closed again immediately
  * deterministic client ids make a retried signal idempotent
"""
from __future__ import annotations

import hashlib
import hmac
import logging
import math
import time
from decimal import Decimal, ROUND_DOWN
from typing import Any
from urllib.parse import urlencode, urlparse

import requests

from .models import Signal

log = logging.getLogger("unified.executor")
DEMO_BASE = "https://demo-fapi.binance.com"


class BinanceError(RuntimeError):
    def __init__(self, code: int, msg: str, status: int = 0):
        super().__init__(f"Binance {code}: {msg}")
        self.code, self.msg, self.status = code, msg, status


class ExecutionError(RuntimeError):
    pass


def floor_step(x: float, step: float) -> float:
    if step <= 0:
        return x
    d = Decimal(str(step))
    return float((Decimal(str(x)) / d).to_integral_value(rounding=ROUND_DOWN) * d)


def fmt_num(x: float, step: float = 0.0) -> str:
    """Plain decimal string, no scientific notation, aligned to the step's precision."""
    if step > 0:
        places = max(0, -Decimal(str(step)).normalize().as_tuple().exponent)
        return f"{Decimal(str(x)).quantize(Decimal(1).scaleb(-places), rounding=ROUND_DOWN):f}"
    return f"{Decimal(str(x)):f}"


def client_id(sig_key: str, tag: str) -> str:
    return f"nl{tag}{hashlib.sha1(sig_key.encode()).hexdigest()[:20]}"


class BinanceDemo:
    def __init__(self, key: str, secret: str, base: str = DEMO_BASE, session: requests.Session | None = None,
                 recv_window: int = 5000):
        host = urlparse(base).hostname or ""
        if not host.startswith("demo-") and host != "testnet.binancefuture.com":
            raise ValueError("Refusing to use a non-demo Binance host. Live trading is not implemented.")
        self.key, self.secret, self.base = key, secret, base.rstrip("/")
        self.s = session or requests.Session()
        self.recv = recv_window
        self._offset = 0
        self._filters: dict[str, dict] = {}
        self._dual: bool | None = None

    # ---- transport ------------------------------------------------------------------------
    def _sync_time(self) -> None:
        r = self.s.get(f"{self.base}/fapi/v1/time", timeout=10)
        self._offset = int(r.json()["serverTime"]) - int(time.time() * 1000)

    def request(self, method: str, path: str, params: dict[str, Any] | None = None, signed: bool = True, _retry: bool = True):
        p = {k: v for k, v in (params or {}).items() if v is not None}
        headers = {"X-MBX-APIKEY": self.key}
        if signed:
            p["timestamp"] = int(time.time() * 1000) + self._offset
            p["recvWindow"] = self.recv
            q = urlencode(p)
            p = q + "&signature=" + hmac.new(self.secret.encode(), q.encode(), hashlib.sha256).hexdigest()
            url = f"{self.base}{path}?{p}"
        else:
            url = f"{self.base}{path}" + (f"?{urlencode(p)}" if p else "")
        try:
            r = self.s.request(method, url, headers=headers, timeout=10)
        except requests.RequestException as exc:
            raise BinanceError(-1, f"network error: {type(exc).__name__}") from exc
        try:
            data = r.json()
        except ValueError:
            data = {"code": -1, "msg": r.text[:200]}
        if r.status_code >= 400 or (isinstance(data, dict) and isinstance(data.get("code"), int) and data["code"] < 0):
            code = int(data.get("code", -1)) if isinstance(data, dict) else -1
            if code == -1021 and _retry:
                self._sync_time()
                return self.request(method, path, params, signed, _retry=False)
            raise BinanceError(code, str(data.get("msg", data))[:200] if isinstance(data, dict) else str(data)[:200], r.status_code)
        return data

    # ---- account / market ---------------------------------------------------------------
    def equity(self) -> float:
        for row in self.request("GET", "/fapi/v2/balance"):
            if row.get("asset") == "USDT":
                return float(row["balance"]) + float(row.get("crossUnPnl", 0))
        raise ExecutionError("No USDT balance found on the demo account.")

    def positions(self) -> dict[str, float]:
        out = {}
        for p in self.request("GET", "/fapi/v2/positionRisk"):
            amt = float(p.get("positionAmt", 0))
            if amt != 0:
                out[p["symbol"]] = amt
        return out

    def dual_side(self) -> bool:
        if self._dual is None:
            self._dual = bool(self.request("GET", "/fapi/v1/positionSide/dual").get("dualSidePosition"))
        return self._dual

    def filters(self, symbol: str) -> dict:
        if not self._filters:
            for s in self.request("GET", "/fapi/v1/exchangeInfo", signed=False)["symbols"]:
                f = {x["filterType"]: x for x in s["filters"]}
                lot = f.get("MARKET_LOT_SIZE") or f.get("LOT_SIZE", {})
                self._filters[s["symbol"]] = {
                    "tick": float(f.get("PRICE_FILTER", {}).get("tickSize", 0) or 0),
                    "step": float(lot.get("stepSize", 0) or 0),
                    "min_qty": float(lot.get("minQty", 0) or 0),
                    "max_qty": float(lot.get("maxQty", 0) or 0),
                    "min_notional": float((f.get("MIN_NOTIONAL") or {}).get("notional", 5) or 5),
                }
        if symbol not in self._filters:
            raise ExecutionError(f"{symbol} is not available on the demo exchange.")
        return self._filters[symbol]

    def mark_price(self, symbol: str) -> float:
        return float(self.request("GET", "/fapi/v1/premiumIndex", {"symbol": symbol}, signed=False)["markPrice"])

    # ---- sizing ---------------------------------------------------------------------------
    def size(self, sig: Signal, equity: float, risk_pct: float, max_lev: int, max_notional: float) -> tuple[float, int]:
        f = self.filters(sig.symbol)
        risk_amt = equity * risk_pct
        qty = risk_amt / sig.risk
        cap = min(max_notional, equity * max_lev * 0.9)
        if qty * sig.entry > cap:
            qty = cap / sig.entry
        qty = floor_step(qty, f["step"])
        if f["max_qty"] and qty > f["max_qty"]:
            qty = floor_step(f["max_qty"], f["step"])
        notional = qty * sig.entry
        if qty < f["min_qty"] or qty <= 0:
            raise ExecutionError(f"size {qty} below min lot {f['min_qty']}")
        if notional < f["min_notional"]:
            raise ExecutionError(f"notional {notional:.2f} below minimum {f['min_notional']}")
        lev = max(1, min(max_lev, math.ceil(notional / equity * 1.15)))
        return qty, lev

    # ---- order flow ---------------------------------------------------------------------
    def _algo(self, sig: Signal, kind: str, trigger: float, f: dict, exit_side: str) -> dict:
        params = {
            "algoType": "CONDITIONAL", "symbol": sig.symbol, "side": exit_side, "type": kind,
            "triggerPrice": fmt_num(trigger, f["tick"]), "closePosition": "true", "workingType": "MARK_PRICE",
            "clientAlgoId": client_id(sig.key, "s" if kind == "STOP_MARKET" else "t"),
        }
        if self.dual_side():
            params["positionSide"] = "LONG" if sig.side == "LONG" else "SHORT"
        return self.request("POST", "/fapi/v1/algoOrder", params)

    def emergency_close(self, sig: Signal, qty: float, f: dict) -> None:
        side = "SELL" if sig.side == "LONG" else "BUY"
        params = {"symbol": sig.symbol, "side": side, "type": "MARKET", "quantity": fmt_num(qty, f["step"])}
        if self.dual_side():
            params["positionSide"] = "LONG" if sig.side == "LONG" else "SHORT"
        else:
            params["reduceOnly"] = "true"
        try:
            self.request("POST", "/fapi/v1/order", params)
        except BinanceError as exc:
            log.error("EMERGENCY CLOSE FAILED for %s: %s", sig.symbol, exc)

    def place_bracket(self, sig: Signal, *, equity: float, risk_pct: float, max_lev: int, max_notional: float,
                      margin_type: str = "ISOLATED") -> dict[str, Any]:
        f = self.filters(sig.symbol)
        if sig.symbol in self.positions():
            raise ExecutionError(f"{sig.symbol} already has an open position")
        qty, lev = self.size(sig, equity, risk_pct, max_lev, max_notional)
        mark = self.mark_price(sig.symbol)
        long = sig.side == "LONG"
        if (long and not (sig.stop < mark < sig.tp)) or (not long and not (sig.tp < mark < sig.stop)):
            raise ExecutionError(f"mark {mark} is outside stop/target range, signal is stale")
        try:
            self.request("POST", "/fapi/v1/marginType", {"symbol": sig.symbol, "marginType": margin_type})
        except BinanceError as exc:
            if exc.code != -4046:   # "No need to change margin type"
                raise
        self.request("POST", "/fapi/v1/leverage", {"symbol": sig.symbol, "leverage": lev})

        entry_side, exit_side = ("BUY", "SELL") if long else ("SELL", "BUY")
        order = {"symbol": sig.symbol, "side": entry_side, "type": "MARKET", "quantity": fmt_num(qty, f["step"]),
                 "newClientOrderId": client_id(sig.key, "e"), "newOrderRespType": "RESULT"}
        if self.dual_side():
            order["positionSide"] = "LONG" if long else "SHORT"
        placed = self.request("POST", "/fapi/v1/order", order)
        filled = float(placed.get("executedQty", qty) or qty)
        fill_px = float(placed.get("avgPrice", 0) or 0) or mark

        placed_algo: dict[str, dict] = {}
        try:
            for kind, trig in (("STOP_MARKET", sig.stop), ("TAKE_PROFIT_MARKET", sig.tp)):
                try:
                    placed_algo[kind] = self._algo(sig, kind, trig, f, exit_side)
                except BinanceError:
                    if kind == "STOP_MARKET":
                        time.sleep(0.5)
                        placed_algo[kind] = self._algo(sig, kind, trig, f, exit_side)   # one retry for the stop
                    else:
                        log.warning("take-profit could not be placed for %s; stop is in place", sig.symbol)
        except BinanceError as exc:
            self.emergency_close(sig, filled, f)
            raise ExecutionError(f"stop-loss could not be placed, position closed again ({exc})") from exc

        verified = None
        try:
            open_algo = self.request("GET", "/fapi/v1/openAlgoOrders", {"symbol": sig.symbol})
            rows = open_algo if isinstance(open_algo, list) else open_algo.get("orders", [])
            kinds = {str(r.get("orderType") or r.get("type") or "") for r in rows}
            verified = "STOP_MARKET" in kinds
        except BinanceError as exc:
            log.warning("could not verify algo orders for %s: %s", sig.symbol, exc)
        return {"order_id": placed.get("orderId"), "qty": filled, "fill": fill_px, "leverage": lev,
                "stop": sig.stop, "tp": sig.tp, "has_tp": "TAKE_PROFIT_MARKET" in placed_algo,
                "stop_verified": verified, "risk_usdt": round(filled * sig.risk, 2)}
