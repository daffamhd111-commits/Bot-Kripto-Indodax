"""Broker: PaperBroker (simulasi), IndodaxBroker (ccxt v1), dan IndodaxV2Broker (TAPI v2)."""
from decimal import Decimal
import os
import time
from typing import Any, cast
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
        ask = float(self.ex.fetch_ticker(pair).get("ask") or ref_price)
        price = float(cast(Any, self.ex.price_to_precision(pair, ask * 1.002)))
        qty = float(cast(Any, self.ex.amount_to_precision(pair, idr_amount / (price * (1 + self.c["fee_rate"])))))
        o = self._wait(self._create_order(pair, "buy", qty, price), pair, "buy")
        filled = float(o.get("filled") or 0)
        if filled <= 0:
            return None
        return self._buy_fill(pair, float(o.get("average") or price), filled)

    def sell(self, pair, qty, ref_price, urgent: bool = False):
        amount = float(cast(Any, self.ex.amount_to_precision(pair, qty)))
        factors = (0.998, 0.990) if urgent else (0.998,)
        for factor in factors:
            bid = float(self.ex.fetch_ticker(pair).get("bid") or ref_price)
            price = float(cast(Any, self.ex.price_to_precision(pair, bid * factor)))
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
        return float(cast(Any, free))


class IndodaxV2Broker(BaseBroker):
    """Adaptor Indodax Trade API 2.0 (TAPI v2) dengan antarmuka identik IndodaxBroker."""

    live = True
    supports_urgent_sell = True

    def __init__(self, cfg, client=None, exchange=None, sleep_fn=time.sleep):
        super().__init__(cfg)
        from . import indodax_v2 as v2

        self._v2 = v2
        self.sleep_fn = sleep_fn
        icfg = cfg.get("indodax") or {}
        self.fill_poll_seconds = float(icfg.get("fill_poll_seconds", 15))
        if client is None:
            base_url = (os.environ.get("INDODAX_V2_BASE_URL") or icfg.get("v2_base_url") or "").strip()
            sig_alg = (icfg.get("v2_signature") or "").strip()
            if not base_url or not sig_alg:
                raise RuntimeError(
                    "Konfigurasi Indodax V2 belum lengkap (v2_base_url / v2_signature kosong). "
                    "Lihat docs/indodax_v2_spec.md."
                )
            key = os.environ.get("INDODAX_API_KEY") or ""
            sec = os.environ.get("INDODAX_API_SECRET") or ""
            if not key or not sec:
                raise RuntimeError("INDODAX_API_KEY / INDODAX_API_SECRET belum diisi")
            client = v2.IndodaxV2Client(
                base_url=base_url,
                api_key=key,
                secret_key=sec,
                signature_alg=sig_alg,
                recv_window_ms=int(icfg.get("recv_window_ms", 5000)),
                max_clock_skew_ms=int(icfg.get("max_clock_skew_ms", 2000)),
                timeout_seconds=float(icfg.get("timeout_seconds", 10)),
            )
        self.client = client
        if exchange is None:
            import ccxt
            exchange = ccxt.indodax({"enableRateLimit": True})
        self.ex = exchange
        self._markets_loaded = False

    def _market_steps(self, pair: str) -> tuple[Decimal, Decimal, float | None]:
        load = getattr(self.ex, "load_markets", None)
        if load is not None and not self._markets_loaded:
            try:
                load()
                self._markets_loaded = True
            except Exception:
                pass
        market = (getattr(self.ex, "markets", None) or {}).get(pair) or {}
        prec = market.get("precision") or {}
        p_step = self._v2.step_from_precision(prec["price"]) if prec.get("price") is not None else Decimal("1")
        a_step = self._v2.step_from_precision(prec["amount"]) if prec.get("amount") is not None else Decimal("1e-8")
        cost_min = (market.get("limits") or {}).get("cost", {}).get("min")
        min_idr = float(cost_min) if cost_min is not None and float(cost_min) > 0 else None
        return p_step, a_step, min_idr

    def min_order_idr(self, pair: str) -> float | None:
        _, _, min_idr = self._market_steps(pair)
        return min_idr

    def _wait_and_confirm(self, pair: str, side: str, order: dict) -> dict:
        oid = order.get("orderId")
        cid = order.get("clientOrderId")
        terminal = ("FILLED", "CANCELLED", "REJECTED")
        if order.get("status") in terminal:
            return order
        deadline = time.monotonic() + self.fill_poll_seconds
        latest = order
        while time.monotonic() < deadline:
            try:
                latest = self.client.get_order(pair, order_id=oid, client_order_id=cid)
            except Exception as exc:
                raise OrderStatusUnknown(pair, side, cid or oid) from exc
            if latest.get("status") in terminal:
                return latest
            self.sleep_fn(min(1.0, max(0.0, deadline - time.monotonic())))
        try:
            self.client.cancel_order(pair, order_id=oid, client_order_id=cid)
        except Exception:
            pass
        try:
            latest = self.client.get_order(pair, order_id=oid, client_order_id=cid)
        except Exception as exc:
            raise OrderStatusUnknown(pair, side, cid or oid) from exc
        if latest.get("status") not in terminal:
            raise OrderStatusUnknown(pair, side, cid or oid)
        return latest

    def buy(self, pair, idr_amount, ref_price):
        p_step, a_step, min_idr = self._market_steps(pair)
        ask = self.ex.fetch_ticker(pair).get("ask") or ref_price
        limit_price = self._v2.quantize_down(Decimal(str(ask)) * Decimal("1.002"), p_step)
        fee_mult = Decimal("1") + Decimal(str(self.c["fee_rate"]))
        qty = self._v2.quantize_down(Decimal(str(idr_amount)) / (limit_price * fee_mult), a_step)
        if qty <= 0 or limit_price <= 0:
            raise self._v2.OrderRejectedError("jumlah atau harga order terkuantisasi menjadi nol")
        if min_idr is not None and float(limit_price * qty) < min_idr:
            raise self._v2.OrderRejectedError(f"nilai order di bawah minimum bursa {min_idr:,.0f} IDR")
        created = self.client.create_order_idempotent(pair, "BUY", limit_price, qty)
        final = self._wait_and_confirm(pair, "buy", created)
        filled = float(final.get("executedQty") or 0)
        if filled <= 0:
            return None
        return self._buy_fill(pair, float(final.get("price") or limit_price), filled)

    def sell(self, pair, qty, ref_price, urgent: bool = False):
        p_step, a_step, _ = self._market_steps(pair)
        q_dec = self._v2.quantize_down(Decimal(str(qty)), a_step)
        if q_dec <= 0:
            raise self._v2.OrderRejectedError("jumlah jual terkuantisasi menjadi nol")
        factors = (Decimal("0.998"), Decimal("0.990")) if urgent else (Decimal("0.998"),)
        for factor in factors:
            bid = self.ex.fetch_ticker(pair).get("bid") or ref_price
            limit_price = self._v2.quantize_down(Decimal(str(bid)) * factor, p_step)
            if limit_price <= 0:
                raise self._v2.OrderRejectedError("harga jual terkuantisasi menjadi nol")
            created = self.client.create_order_idempotent(pair, "SELL", limit_price, q_dec)
            final = self._wait_and_confirm(pair, "sell", created)
            filled = float(final.get("executedQty") or 0)
            if filled > 0:
                return self._sell_fill(pair, float(final.get("price") or limit_price), filled)
        return None

    def base_balance(self, pair):
        base = pair.split("/")[0].upper()
        acc = self.client.get_balances()
        for item in acc.get("balances") or []:
            if str(item.get("asset", "")).upper() == base:
                return float(item.get("free") or 0)
        return 0.0

    def quote_balance(self):
        acc = self.client.get_balances()
        for item in acc.get("balances") or []:
            if str(item.get("asset", "")).upper() == "IDR":
                return float(item.get("free") or 0)
        raise RuntimeError("saldo IDR bebas tidak tersedia dari Indodax V2")
