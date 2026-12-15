"""Kontrak eksekusi; implementasi paper dan Indodax tetap di ``broker.py``."""
from typing import Any, Protocol


class ExecutionPort(Protocol):
    """Antarmuka minimum broker yang dipanggil oleh ``runner.Bot``."""

    live: bool
    c: dict[str, float]

    def buy(self, pair: str, idr_amount: float, ref_price: float) -> Any: ...

    def sell(self, pair: str, qty: float, ref_price: float) -> Any: ...

    def base_balance(self, pair: str) -> float | None: ...

    def quote_balance(self) -> float | None: ...


class UrgentExecutionPort(ExecutionPort, Protocol):
    """Kemampuan tambahan broker live untuk keluar dengan harga lebih agresif."""

    supports_urgent_sell: bool

    def sell(self, pair: str, qty: float, ref_price: float, urgent: bool = False) -> Any: ...

