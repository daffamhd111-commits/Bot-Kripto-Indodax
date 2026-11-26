"""Server tiruan Indodax Trade API 2.0 berbasis httpx.MockTransport (tanpa jaringan nyata)."""
from __future__ import annotations

import hashlib
import hmac
import json
from email.utils import formatdate
from urllib.parse import parse_qsl, urlsplit

import httpx


class FakeIndodaxV2Server(httpx.BaseTransport):
    """Simulasi endpoint TAPI v2 dengan verifikasi HMAC-SHA256, recvWindow, dan skenario galat."""

    def __init__(
        self,
        api_key: str = "FAKE-V2-KEY",
        secret_key: str = "FAKE-V2-SECRET",
        server_time_ms: int = 1_700_000_000_000,
        recv_window_ms: int = 5000,
    ):
        self.api_key = api_key
        self.secret_key = secret_key
        self.server_time_ms = server_time_ms
        self.recv_window_ms = recv_window_ms
        self.balances: dict[str, dict[str, str]] = {
            "IDR": {"asset": "IDR", "free": "1000000", "locked": "0"},
            "BTC": {"asset": "BTC", "free": "0.10000000", "locked": "0"},
        }
        self.can_trade = True
        self.orders: dict[int, dict] = {}
        self._next_oid = 1000
        self.requests: list[tuple[str, str]] = []
        self.fail_next_get_500 = False
        self.fail_next_post_timeout = False
        self.post_creates_order_on_timeout = False
        self.forbid_post_order = False
        self.rate_limit_next = False
        self.permission_denied = False
        self.next_fill_ratio = 1.0  # 1.0 = FILLED, 0.5 = PARTIALLY_FILLED, 0.0 = NEW
        self.server_date_header: str | None = None

    def _resp(self, status: int, body, headers: dict | None = None) -> httpx.Response:
        hdrs = {"Content-Type": "application/json"}
        if self.server_date_header:
            hdrs["Date"] = self.server_date_header
        else:
            hdrs["Date"] = formatdate(self.server_time_ms / 1000.0, usegmt=True)
        if headers:
            hdrs.update(headers)
        return httpx.Response(status_code=status, content=json.dumps(body).encode("utf-8"), headers=hdrs)

    def _verify(self, request: httpx.Request, total_params: str, params: dict[str, str]) -> httpx.Response | None:
        if request.headers.get("X-APIKEY") != self.api_key:
            return self._resp(401, {"code": -1002, "msg": "Invalid credentials."})
        if self.permission_denied:
            return self._resp(403, {"code": -2015, "msg": "No permission or invalid TAPI version key."})
        expected = hmac.new(
            self.secret_key.encode("utf-8"),
            total_params.encode("utf-8"),
            hashlib.sha256,
        ).hexdigest()
        got = (request.headers.get("Sign") or "").lower()
        if not hmac.compare_digest(expected, got):
            return self._resp(400, {"code": -1022, "msg": "Invalid signature."})
        try:
            ts = int(params["timestamp"])
            rw = int(params.get("recvWindow", self.recv_window_ms))
        except (KeyError, ValueError):
            return self._resp(400, {"code": -1102, "msg": "Missing timestamp."})
        if ts >= self.server_time_ms + 1000 or self.server_time_ms - ts > rw:
            return self._resp(400, {"code": -1021, "msg": "Invalid timestamp."})
        return None

    def _find_order(self, params: dict[str, str]) -> dict | None:
        oid = params.get("orderId")
        cid = params.get("origClientOrderId")
        if oid is not None:
            return self.orders.get(int(oid))
        if cid is not None:
            for o in self.orders.values():
                if o["clientOrderId"] == cid:
                    return o
        return None

    def handle_request(self, request: httpx.Request) -> httpx.Response:
        parsed = urlsplit(str(request.url))
        path = parsed.path
        self.requests.append((request.method, path))

        if self.rate_limit_next:
            self.rate_limit_next = False
            return self._resp(429, {"code": -1003, "msg": "Too many requests."}, headers={"Retry-After": "0.01"})

        if request.method in ("GET", "DELETE"):
            total_params = parsed.query
            if self.fail_next_get_500 and request.method == "GET":
                self.fail_next_get_500 = False
                return self._resp(500, {"code": -1001, "msg": "Internal error."})
        else:
            total_params = request.content.decode("utf-8")

        params = dict(parse_qsl(total_params, keep_blank_values=True))
        err = self._verify(request, total_params, params)
        if err is not None:
            return err

        if request.method == "GET" and path == "/api/v2/account":
            return self._resp(200, {
                "canTrade": self.can_trade,
                "canWithdraw": False,
                "canWithdrawFiat": False,
                "accountType": "individual",
                "balances": list(self.balances.values()),
                "uid": 123456,
            })

        if request.method == "GET" and path == "/api/v2/openOrders":
            sym = params.get("symbol")
            open_list = [
                o for o in self.orders.values()
                if o["status"] in ("NEW", "PARTIALLY_FILLED") and (not sym or o["symbol"] == sym)
            ]
            return self._resp(200, open_list)

        if request.method == "GET" and path == "/api/v2/order":
            o = self._find_order(params)
            if o is None:
                return self._resp(404, {"code": -2013, "msg": "Order not found or not yet available."})
            return self._resp(200, o)

        if request.method == "GET" and path == "/api/v2/order/histories":
            sym = params["symbol"]
            return self._resp(200, {"data": [o for o in self.orders.values() if o["symbol"] == sym]})

        if request.method == "GET" and path == "/api/v2/myTrades":
            sym = params["symbol"]
            return self._resp(200, {"data": [
                {
                    "tradeId": "1", "orderId": o["fullOrderId"], "clientOrderId": o["clientOrderId"],
                    "symbol": sym, "price": o["price"], "qty": o["executedQty"],
                    "quoteQty": str(float(o["price"]) * float(o["executedQty"])),
                    "commission": "0", "commissionAsset": "idr",
                    "isBuyer": o["side"] == "BUY", "isMaker": False, "time": o["time"],
                }
                for o in self.orders.values()
                if o["symbol"] == sym and float(o["executedQty"]) > 0
            ]})

        if request.method == "POST" and path == "/api/v2/order":
            if self.forbid_post_order:
                raise AssertionError("POST /api/v2/order dilarang dipanggil pada pengujian ini")
            qty = float(params["quantity"])
            price = float(params["price"])
            if params["side"] == "BUY" and qty * price > float(self.balances["IDR"]["free"]):
                return self._resp(400, {"code": -2010, "msg": "Insufficient balance."})

            def _create():
                self._next_oid += 1
                oid = self._next_oid
                exec_qty = qty * self.next_fill_ratio
                status = "FILLED" if self.next_fill_ratio >= 1.0 else ("PARTIALLY_FILLED" if exec_qty > 0 else "NEW")
                o = {
                    "symbol": params["symbol"],
                    "orderId": oid,
                    "clientOrderId": params["newClientOrderId"],
                    "side": params["side"],
                    "type": params["type"],
                    "price": params["price"],
                    "origQty": params["quantity"],
                    "executedQty": f"{exec_qty:.8f}".rstrip("0").rstrip(".") or "0",
                    "status": status,
                    "time": self.server_time_ms,
                    "fullOrderId": f"{params['symbol']}-limit-{oid}",
                }
                self.orders[oid] = o
                return o

            if self.fail_next_post_timeout:
                self.fail_next_post_timeout = False
                if self.post_creates_order_on_timeout:
                    _create()
                raise httpx.ReadTimeout("simulasi timeout POST")

            return self._resp(200, _create())

        if request.method == "DELETE" and path == "/api/v2/order":
            o = self._find_order(params)
            if o is None:
                return self._resp(404, {"code": -2013, "msg": "order is not exists"})
            o["status"] = "CANCELLED"
            return self._resp(200, {
                "symbol": o["symbol"], "orderId": o["orderId"], "origClientOrderId": o["clientOrderId"],
                "side": o["side"], "type": o["type"], "price": o["price"],
                "origQty": o["origQty"], "executedQty": o["executedQty"], "fullOrderId": o["fullOrderId"],
            })

        return self._resp(404, {"code": -1099, "msg": "Not found"})
