"""Kontrak risk engine untuk menjaga orkestrator tidak bergantung implementasi."""
from typing import Any, Protocol


class RiskPort(Protocol):
    """Pagar risiko yang wajib tersedia bagi ``runner.Bot``."""

    cost: dict[str, float]

    def hard_limit_idr(self) -> float: ...

    def unrealized(self, prices: dict[str, float]) -> float: ...

    def loss_so_far(self, unrealized: float) -> float: ...

    def check_loss_limits(self, unrealized: float, day: str) -> tuple[str | None, str]: ...

    def free_cash(self) -> float: ...

    def size_entry(self, *args: Any, **kwargs: Any) -> Any: ...

