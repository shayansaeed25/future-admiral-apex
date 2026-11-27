import unittest
from urllib.parse import urlparse, parse_qs

from tests import _helpers  # noqa: F401
from unified.executor import BinanceDemo, BinanceError, ExecutionError, floor_step, fmt_num
from unified.models import Signal


class Resp:
    def __init__(self, data, status=200):
        self._d, self.status_code, self.text = data, status, str(data)

    def json(self):
        return self._d


class FakeSession:
    """Routes by path; records every call."""
    def __init__(self, fail_algo=0, fail_stop_always=False, positions=None, mark=100.0):
        self.calls = []
        self.fail_algo = fail_algo
        self.fail_stop_always = fail_stop_always
        self.positions = positions or []
        self.mark = mark

    def get(self, url, timeout=0):
        return Resp({"serverTime": 0})

    def request(self, method, url, headers=None, timeout=0):
        u = urlparse(url)
        q = {k: v[0] for k, v in parse_qs(u.query).items()}
        self.calls.append((method, u.path, q, headers or {}))
        path = u.path
        if path == "/fapi/v2/balance":
            return Resp([{"asset": "USDT", "balance": "10000", "crossUnPnl": "0"}])
        if path == "/fapi/v2/positionRisk":
            return Resp(self.positions)
        if path == "/fapi/v1/positionSide/dual":
            return Resp({"dualSidePosition": False})
        if path == "/fapi/v1/exchangeInfo":
            return Resp({"symbols": [{"symbol": "TESTUSDT", "filters": [
                {"filterType": "PRICE_FILTER", "tickSize": "0.01"},
                {"filterType": "LOT_SIZE", "stepSize": "0.001", "minQty": "0.001", "maxQty": "1000"},
                {"filterType": "MIN_NOTIONAL", "notional": "5"}]}]})
        if path == "/fapi/v1/premiumIndex":
            return Resp({"markPrice": str(self.mark)})
        if path == "/fapi/v1/marginType":
            return Resp({"code": -4046, "msg": "No need to change margin type."}, 400)
        if path == "/fapi/v1/leverage":
            return Resp({"leverage": int(q["leverage"])})
        if path == "/fapi/v1/order":
            return Resp({"orderId": 1, "executedQty": q.get("quantity", "0"), "avgPrice": "100.0"})
        if path == "/fapi/v1/algoOrder":
            is_stop = q["type"] == "STOP_MARKET"
            if (is_stop and self.fail_stop_always) or (is_stop and self.fail_algo > 0):
                self.fail_algo -= 1
                return Resp({"code": -2021, "msg": "Order would immediately trigger."}, 400)
            return Resp({"algoId": 9, "clientAlgoId": q["clientAlgoId"]})
        if path == "/fapi/v1/openAlgoOrders":
            kinds = [c[2]["type"] for c in self.calls if c[1] == "/fapi/v1/algoOrder"]
            return Resp([{"orderType": k} for k in kinds])
        return Resp({"code": -1, "msg": "unknown " + path}, 404)


def sig(side="LONG", entry=100.0, stop=97.0, tp=106.0):
    return Signal(key="k1", symbol="TESTUSDT", tf="1h", strategy="x", origin="t", side=side, entry=entry, stop=stop, tp=tp,
                  atr=2.0, bar_ts=0, grade="A", win_rate=.6, wilson=.5, profit_factor=1.5, trades=30, created_ms=0)


KW = dict(equity=10_000, risk_pct=0.005, max_lev=5, max_notional=25_000)


class Executor(unittest.TestCase):
    def make(self, **kw):
        s = FakeSession(**kw)
        return BinanceDemo("KEY", "SECRET", session=s), s

    def test_refuses_live_host(self):
        with self.assertRaises(ValueError):
            BinanceDemo("k", "s", base="https://fapi.binance.com")

    def test_rounding_helpers(self):
        self.assertEqual(floor_step(1.23456, 0.001), 1.234)
        self.assertEqual(fmt_num(0.00001234, 0.00000001), "0.00001234")
        self.assertEqual(fmt_num(97.0, 0.01), "97.00")
        self.assertNotIn("e", fmt_num(1e-7, 1e-8))

    def test_bracket_long_happy_path(self):
        ex, fs = self.make()
        info = ex.place_bracket(sig(), **KW)
        self.assertEqual(info["qty"], 16.666)                 # 50 USDT risk / 3 per unit, floored to 0.001
        self.assertTrue(info["has_tp"])
        paths = [c[1] for c in fs.calls]
        self.assertLess(paths.index("/fapi/v1/order"), paths.index("/fapi/v1/algoOrder"))
        order = next(c for c in fs.calls if c[1] == "/fapi/v1/order")[2]
        self.assertEqual((order["side"], order["type"]), ("BUY", "MARKET"))
        self.assertIn("signature", order)
        algos = [c[2] for c in fs.calls if c[1] == "/fapi/v1/algoOrder"]
        self.assertEqual({a["type"] for a in algos}, {"STOP_MARKET", "TAKE_PROFIT_MARKET"})
        for a in algos:
            self.assertEqual((a["algoType"], a["closePosition"], a["workingType"], a["side"]), ("CONDITIONAL", "true", "MARK_PRICE", "SELL"))
        stop = next(a for a in algos if a["type"] == "STOP_MARKET")
        self.assertEqual(stop["triggerPrice"], "97.00")
        self.assertTrue(all(c[3].get("X-MBX-APIKEY") == "KEY" for c in fs.calls))
        self.assertTrue(info["stop_verified"])

    def test_short_uses_buy_exits(self):
        ex, fs = self.make()
        ex.place_bracket(sig("SHORT", 100, 103, 94), **KW)
        algos = [c[2] for c in fs.calls if c[1] == "/fapi/v1/algoOrder"]
        self.assertTrue(all(a["side"] == "BUY" for a in algos))

    def test_stop_retry_then_success(self):
        ex, fs = self.make(fail_algo=1)
        info = ex.place_bracket(sig(), **KW)
        self.assertTrue(info["has_tp"])

    def test_stop_failure_closes_position(self):
        ex, fs = self.make(fail_stop_always=True)
        with self.assertRaises(ExecutionError):
            ex.place_bracket(sig(), **KW)
        orders = [c[2] for c in fs.calls if c[1] == "/fapi/v1/order"]
        self.assertEqual(len(orders), 2)
        self.assertEqual((orders[1]["side"], orders[1]["reduceOnly"]), ("SELL", "true"))

    def test_existing_position_blocks_entry(self):
        ex, fs = self.make(positions=[{"symbol": "TESTUSDT", "positionAmt": "1.0"}])
        with self.assertRaises(ExecutionError):
            ex.place_bracket(sig(), **KW)
        self.assertFalse([c for c in fs.calls if c[1] == "/fapi/v1/order"])

    def test_stale_signal_outside_range_is_rejected(self):
        ex, fs = self.make(mark=110.0)
        with self.assertRaises(ExecutionError):
            ex.place_bracket(sig(), **KW)

    def test_min_notional_rejected(self):
        ex, _ = self.make()
        with self.assertRaises(ExecutionError):
            ex.place_bracket(sig(), equity=10, risk_pct=0.0001, max_lev=5, max_notional=25_000)

    def test_leverage_and_notional_cap(self):
        ex, _ = self.make()
        qty, lev = ex.size(sig(stop=99.9, tp=100.2), 10_000, 0.005, 5, 25_000)
        self.assertLessEqual(qty * 100, 10_000 * 5 * 0.9 + 1)
        self.assertLessEqual(lev, 5)

    def test_binance_error_surface(self):
        class Bad(FakeSession):
            def request(self, *a, **k):
                return Resp({"code": -2015, "msg": "Invalid API-key"}, 401)
        ex = BinanceDemo("k", "s", session=Bad())
        with self.assertRaises(BinanceError) as cm:
            ex.equity()
        self.assertEqual(cm.exception.code, -2015)


if __name__ == "__main__":
    unittest.main()
