"""Chaos deterministik di batas data, AI, eksekusi, dan pagar risiko.

Tidak ada jaringan, kunci, atau order live. Tujuannya membuktikan urutan pelindung:
snapshot yang pulih setelah lambat tetap menjalankan stop, dan kegagalan data/AI
tidak dapat membuka atau melonggarkan risiko.
"""
import ccxt
import pytest

from botkripto.ai_resilient_client import ProviderNode, ResilientLLMRouter
from botkripto.broker import PaperBroker
from botkripto.data import IndodaxMarket
from botkripto.risk import RiskManager
from botkripto.runner import Bot
from botkripto.store import Position, Store
from helpers import cfg


class SlowThenStopExchange:
    """Timeout sekali, lalu harga jatuh; candle sengaja rusak."""

    rateLimit = 1

    def __init__(self):
        self.ticker_calls = 0

    def fetch_tickers(self):
        self.ticker_calls += 1
        if self.ticker_calls == 1:
            raise ccxt.RequestTimeout("jaringan lambat")
        return {"BTC/IDR": {"last": 850.0, "bid": 849.0, "ask": 851.0, "quoteVolume": 1_000_000_000.0}}

    def fetch_ticker(self, pair):
        return {"last": 850.0}

    def fetch_ohlcv(self, *args, **kwargs):
        return [[1, 0, 0, 0, 0, 1]]  # candle rusak; tidak boleh menunda stop


class HoldAnalyst:
    def review(self, *args, **kwargs):
        from botkripto.ai import Verdict
        return Verdict(False, 0.0, 0.0, "chaos", [])

    def select_candidates(self, *args, **kwargs):
        return []

    def review_positions(self, *args, **kwargs):
        return []

    def independent_propose(self, *args, **kwargs):
        return []

    def set_past_mistakes(self, *args, **kwargs):
        return None


class SilentNotifier:
    enabled = False

    def send(self, text):
        return None

    def poll_messages(self, *args, **kwargs):
        return []


def test_chaos_timeout_and_corrupt_candle_do_not_delay_stop_loss():
    c = cfg()
    c["mode"] = "paper"
    ex = SlowThenStopExchange()
    store = Store()
    store.open_position(Position("BTC/IDR", 10.0, 1_000.0, 900.0, 10_000.0, 0.0))
    market = IndodaxMarket(c, exchange=ex)
    bot = Bot(c, store, market, PaperBroker(c), RiskManager(c, store), HoldAnalyst(), SilentNotifier(), lambda: {"hard_flags": []})

    bot.step()

    assert ex.ticker_calls == 2  # timeout paper diulang sekali, bukan menunggu candle/panel
    assert store.positions() == []
    assert store.realized_total() < 0


def test_chaos_repeated_429_never_retries_request_and_caps_backoff(monkeypatch):
    c = cfg()
    c["mode"] = "paper"
    c["trading_market"]["request_interval_ms"] = 0

    class RateLimited:
        def fetch_tickers(self):
            raise ccxt.RateLimitExceeded("429")

    monkeypatch.setattr("ccxt.indodax", lambda options=None: RateLimited())
    market = IndodaxMarket(c)
    for _ in range(5):
        with pytest.raises(ccxt.RateLimitExceeded):
            market.tickers()
    assert market._interval_factor == 8  # bertambah, lalu dibatasi; tidak ada retry berlapis


def test_chaos_ai_provider_dead_fails_closed_without_risk_change():
    node = ProviderNode("mati", "https://api.example.test/v1", "k", "model")
    router = ResilientLLMRouter("chaos", [node])

    def dead(*args, **kwargs):
        raise RuntimeError("provider mati")

    router._call = dead
    with pytest.raises(RuntimeError, match="Seluruh jalur"):
        router.chat("sistem", "uji")

    c, store = cfg(), Store()
    risk = RiskManager(c, store)
    assert risk.check_loss_limits(-50_000.0, "2026-01-01")[0] == "halt"
    assert store.positions() == []
