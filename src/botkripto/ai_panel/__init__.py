"""Kontrak panel AI; panel tidak menerima akses broker atau penyimpanan."""
from typing import Any, Protocol


class AnalystPort(Protocol):
    """Permukaan yang dipakai orkestrator untuk analisis dan panel."""

    def review(self, *args: Any, **kwargs: Any) -> Any: ...

    def select_candidates(self, *args: Any, **kwargs: Any) -> Any: ...

    def review_positions(self, *args: Any, **kwargs: Any) -> Any: ...

    def independent_propose(self, *args: Any, **kwargs: Any) -> Any: ...

    def set_past_mistakes(self, *args: Any, **kwargs: Any) -> None: ...

