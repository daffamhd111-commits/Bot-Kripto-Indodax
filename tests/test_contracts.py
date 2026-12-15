"""Kontrak read-only untuk Indodax dan provider AI.

Uji ini tidak memakai jaringan, kunci nyata, atau order live. Tujuannya memastikan
adaptor hanya memanggil endpoint baca dan bentuk respons yang dipakai bot tetap stabil.
"""
import json

import httpx
import pandas as pd
import pytest

from botkripto.ai_resilient_client import ProviderNode, ResilientLLMRouter
from botkripto.data import IndodaxMarket
from helpers import cfg

NOW = pd.Timestamp.now(tz="UTC").floor("h")


def ohlcv(n=900):
    rows, price = [], 1_000.0
    for i in range(n):
        ts = int((NOW - pd.Timedelta(hours=n - i)).timestamp() * 1000)
        rows.append([ts, price, price * 1.004, price * 0.996, price * 1.001, 10.0])
        price *= 1.0005
    return rows


class ReadOnlyExchange:
    """Meniru ccxt Indodax; setiap metode order sengaja gagal bila tersentuh."""

    rateLimit = 1

    def __init__(self):
        self.calls = []

    def fetch_tickers(self):
        self.calls.append("fetch_tickers")
        return {
            "BTC/IDR": {"last": 1000.0, "bid": 999.0, "ask": 1001.0, "quoteVolume": 2_000_000_000.0},
            "ETH/IDR": {"last": 100.0, "bid": 99.5, "ask": 100.5, "quoteVolume": 1_000_000_000.0},
            "BTC/USDT": {"last": 1000.0, "bid": 999.0, "ask": 1001.0, "quoteVolume": 1.0},
        }

    def fetch_ticker(self, pair):
        self.calls.append("fetch_ticker")
        return {"last": 1000.0, "close": 1000.0}

    def fetch_order_book(self, pair, limit=10):
        self.calls.append("fetch_order_book")
        return {"bids": [[999.0, 10.0], [998.0, 20.0]], "asks": [[1001.0, 10.0], [1002.0, 20.0]]}

    def fetch_ohlcv(self, pair, timeframe, since=None, limit=None, params=None):
        self.calls.append("fetch_ohlcv")
        return ohlcv()

    def create_order(self, *args, **kwargs):
        raise AssertionError("adaptor data tidak boleh membuat order")

    def withdraw(self, *args, **kwargs):
        raise AssertionError("tidak ada fungsi penarikan")


def test_indodax_market_contract_is_read_only_and_shapes_are_stable():
    c = cfg()
    c["trading_market"]["min_candles"] = 0
    ex = ReadOnlyExchange()
    market = IndodaxMarket(c, exchange=ex)

    tickers = market.tickers("IDR")
    assert set(tickers) == {"BTC/IDR", "ETH/IDR"}           # quote lain tidak bocor
    assert tickers["BTC/IDR"]["quoteVolume"] > 0

    assert market.last_price("BTC/IDR") == 1000.0
    book = market.depth("BTC/IDR", levels=2)
    assert book["bid"] == 999.0 and book["ask"] == 1001.0
    assert book["bid_depth_idr"] > 0 and book["ask_depth_idr"] > 0
    assert 0 < book["spread_pct"] < 1

    frame = market.candles("BTC/IDR", bars_1h=400)
    assert list(frame.columns) == ["open", "high", "low", "close", "volume"]
    assert len(frame) > 0 and frame.index.tz is not None
    frames = market.frames("BTC/IDR", bars_1h=400)
    assert set(frames) == {"1h", "main", "1d"}

    assert "create_order" not in ex.calls and "withdraw" not in ex.calls
    for forbidden in ("create_order", "buy", "sell", "withdraw"):
        assert not hasattr(market, forbidden)


def test_ai_provider_contract_uses_json_chat_without_order_fields():
    seen = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen["path"] = request.url.path
        seen["auth"] = request.headers.get("authorization")
        seen["body"] = json.loads(request.content.decode("utf-8"))
        return httpx.Response(200, json={
            "id": "chatcmpl-uji", "object": "chat.completion", "created": 0, "model": "uji",
            "choices": [{"index": 0, "finish_reason": "stop",
                         "message": {"role": "assistant", "content": "{\"pilihan\": [\"BTC/IDR\"]}"}}],
            "usage": {"prompt_tokens": 1, "completion_tokens": 1, "total_tokens": 2},
        })

    node = ProviderNode("uji", "https://api.example.test/v1", "sk-uji", "uji")
    router = ResilientLLMRouter("uji", [node])
    router._http_client = lambda _node: httpx.Client(transport=httpx.MockTransport(handler))

    result = router.chat("sistem", "user", max_tokens=32, json_mode=True)
    assert result["content"] == "{\"pilihan\": [\"BTC/IDR\"]}"
    assert seen["path"].endswith("/chat/completions")
    assert seen["auth"] == "Bearer sk-uji"
    assert seen["body"]["response_format"] == {"type": "json_object"}
    assert [m["role"] for m in seen["body"]["messages"]] == ["system", "user"]
    for forbidden in ("amount", "price", "side", "order", "withdraw"):
        assert forbidden not in seen["body"]


def test_ai_router_rejects_non_https_route_except_loopback():
    assert ResilientLLMRouter("uji", [ProviderNode("x", "http://example.test/v1", "k", "m")]).chain == []
    assert len(ResilientLLMRouter("uji", [ProviderNode("x", "http://127.0.0.1:8000/v1", "k", "m")]).chain) == 1
