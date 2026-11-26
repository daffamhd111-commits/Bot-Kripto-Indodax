"""Broker: PaperBroker (simulasi) dan IndodaxBroker (ccxt). Live butuh konfirmasi eksplisit."""
import os
import time
from dataclasses import dataclass
from .config import cost_fractions


@dataclass
class Fill:
    pair: str
    side: str
    price: float
    qty: float
    fee_idr: float
    net_idr: float    # beli: total uang keluar; jual: uang bersih diterima setelah fee dan pajak
    ts: float


class OrderStatusUnknown(RuntimeError):
    def __init__(self, pair, side, order_id=None):
        self.pair = pair
        self.side = side
        self.order_id = order_id
        identifier = order_id or "tidak diketahui"
        super().__init__(f"status order {side} {pair} tidak pasti (ID {identifier})")


class BaseBroker:
    def __init__(self, cfg):
        self.c = cost_fractions(cfg)

    def _buy_fill(self, pair, price, qty):
        gross = price * qty
        fee = gross * self.c["fee_rate"]
        return Fill(pair, "buy", price, qty, fee, gross + fee, time.time())

    def _sell_fill(self, pair, price, qty):
        gross = price * qty
        fee = gross * self.c["fee_rate"]
        tax = gross * self.c["tax_sell"]
        return Fill(pair, "sell", price, qty, fee + tax, gross - fee - tax, time.time())


class PaperBroker(BaseBroker):
    live = False

    def __init__(self, cfg):
        super().__init__(cfg)

    def buy(self, pair, idr_amount, ref_price):
        price = ref_price * (1 + self.c["slip"])
        qty = idr_amount / (price * (1 + self.c["fee_rate"]))
        return self._buy_fill(pair, price, qty)

    def sell(self, pair, qty, ref_price):
        return self._sell_fill(pair, ref_price * (1 - self.c["slip"]), qty)

    def base_balance(self, pair):
        return None

    def quote_balance(self):
        return None


class IndodaxBroker(BaseBroker):
    live = True
    supports_urgent_sell = True
    ORDER_WAIT_SEC = 30

    def __init__(self, cfg, exchange=None):
        super().__init__(cfg)
        if exchange is None:
            import ccxt
            key, sec = os.environ.get("INDODAX_API_KEY"), os.environ.get("INDODAX_API_SECRET")
            if not key or not sec:
                raise RuntimeError("INDODAX_API_KEY / INDODAX_API_SECRET belum diisi")
            exchange = ccxt.indodax({"apiKey": key, "secret": sec, "enableRateLimit": True})
        self.ex = exchange
        self._markets_loaded = False

    def min_order_idr(self, pair: str) -> float | None:
        """Ambil batas minimum order (cost IDR) resmi dari bursa via load_markets()."""
        load = getattr(self.ex, "load_markets", None)
        if load is None:
            return None
        try:
            if not self._markets_loaded:
                load()
                self._markets_loaded = True
            market = (getattr(self.ex, "markets", None) or {}).get(pair) or {}
            cost_min = (market.get("limits") or {}).get("cost", {}).get("min")
            val = float(cost_min) if cost_min is not None else 0.0
            return val if val > 0 else None
        except Exception:
            return None

    def _wait(self, order, pair, side):
        oid = order.get("id")
        if not oid:
            raise OrderStatusUnknown(pair, side)
        deadline = time.monotonic() + self.ORDER_WAIT_SEC
        while time.monotonic() < deadline:
            try:
                result = self.ex.fetch_order(oid, pair)
            except Exception as exc:
                raise OrderStatusUnknown(pair, side, oid) from exc
            if result.get("status") in ("closed", "canceled", "rejected", "expired"):
                return result
            time.sleep(min(2, max(0, deadline - time.monotonic())))
        try:
            self.ex.cancel_order(oid, pair)
        except Exception:
            pass
        try:
            result = self.ex.fetch_order(oid, pair)
        except Exception as exc:
            raise OrderStatusUnknown(pair, side, oid) from exc
        if result.get("status") not in ("closed", "canceled", "rejected", "expired"):
            raise OrderStatusUnknown(pair, side, oid)
        return result

    def _create_order(self, pair, side, qty, price):
        try:
            return self.ex.create_order(pair, "limit", side, qty, price)
        except Exception as exc:
            raise OrderStatusUnknown(pair, side) from exc

    def buy(self, pair, idr_amount, ref_price):
        ask = self.ex.fetch_ticker(pair).get("ask") or ref_price
        price = float(self.ex.price_to_precision(pair, ask * 1.002))
        qty = float(self.ex.amount_to_precision(pair, idr_amount / (price * (1 + self.c["fee_rate"]))))
        o = self._wait(self._create_order(pair, "buy", qty, price), pair, "buy")
        filled = float(o.get("filled") or 0)
        if filled <= 0:
            return None
        return self._buy_fill(pair, float(o.get("average") or price), filled)

    def sell(self, pair, qty, ref_price, urgent: bool = False):
        amount = float(self.ex.amount_to_precision(pair, qty))
        factors = (0.998, 0.990) if urgent else (0.998,)
        for factor in factors:
            bid = self.ex.fetch_ticker(pair).get("bid") or ref_price
            price = float(self.ex.price_to_precision(pair, bid * factor))
            o = self._wait(self._create_order(pair, "sell", amount, price), pair, "sell")
            filled = float(o.get("filled") or 0)
            if filled > 0:
                return self._sell_fill(pair, float(o.get("average") or price), filled)
        return None

    def base_balance(self, pair):
        base = pair.split("/")[0]
        return float(self.ex.fetch_balance().get("total", {}).get(base, 0) or 0)

    def quote_balance(self):
        balance = self.ex.fetch_balance()
        free = balance.get("free", {}).get("IDR")
        if free is None:
            raise RuntimeError("saldo IDR bebas tidak tersedia dari bursa")
        return float(free or 0)
