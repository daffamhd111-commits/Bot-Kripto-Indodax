"""Kontrak untuk adapter data pasar.

Implementasi produksi tetap berada di :mod:`botkripto.data`. Paket ini sengaja
tidak membuat adapter baru agar perilaku request, cache, dan pacing tidak berubah.
"""
from typing import Protocol

import pandas as pd


class MarketPort(Protocol):
    """Batas minimal data pasar yang boleh dipakai orkestrator."""

    def last_price(self, pair: str) -> float: ...

    def tickers(self, quote_currency: str = "IDR") -> dict[str, dict]: ...

    def depth(self, pair: str, levels: int = 10) -> dict: ...

    def candles(self, pair: str, bars_1h: int = 1500) -> pd.DataFrame: ...

    def frames(self, pair: str, bars_1h: int = 1500) -> dict[str, pd.DataFrame]: ...

