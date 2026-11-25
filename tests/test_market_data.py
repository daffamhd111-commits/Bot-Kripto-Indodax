from botkripto import context
from botkripto.data import IndodaxMarket
from helpers import cfg


class FakeResponse:
    def __init__(self, payload):
        self.payload = payload

    def raise_for_status(self):
        return None

    def json(self):
        return self.payload


class FakeExchange:
    def fetch_tickers(self):
        return {
            "BTC/IDR": {"last": 1},
            "BTC/USDT": {"last": 2},
            "ETH/IDR": {"last": 3},
        }


def test_indodax_batch_tickers_filters_quote_currency():
    market = IndodaxMarket(cfg(), FakeExchange())

    assert set(market.tickers("IDR")) == {"BTC/IDR", "ETH/IDR"}


def test_coingecko_top_markets_parses_and_caches_public_response(monkeypatch):
    monkeypatch.setattr(context, "_cg_market_cache", {})
    calls = []

    def fake_get(url, **kwargs):
        calls.append((url, kwargs["params"]))
        return FakeResponse([{
            "id": "bitcoin", "name": "Bitcoin", "symbol": "btc", "market_cap_rank": 1,
            "current_price": 1_000_000_000, "price_change_percentage_24h": 2.5,
            "total_volume": 50_000, "market_cap": 10_000_000, "last_updated": "now",
        }])

    monkeypatch.setattr("botkripto.context.requests.get", fake_get)

    first = context.coingecko_top_markets(100)
    second = context.coingecko_top_markets(100)

    assert len(calls) == 1
    assert calls[0][1]["vs_currency"] == "idr"
    assert first["markets"][0]["symbol"] == "BTC"
    assert first["markets"][0]["price_idr"] == 1_000_000_000
    assert second["markets"][0]["change_24h_pct"] == 2.5


def test_coingecko_coin_lookup_returns_explicit_idr_quote(monkeypatch):
    monkeypatch.setattr(context, "_cg_search_cache", {})
    monkeypatch.setattr(context, "_cg_price_cache", {})

    def fake_get(url, **kwargs):
        if url.endswith("/search"):
            return FakeResponse({"coins": [
                {"id": "new-coin", "name": "New Coin", "symbol": "new", "market_cap_rank": 200},
            ]})
        return FakeResponse({
            "new-coin": {"idr": 1234, "usd": 0.08, "idr_24h_change": 3.2,
                         "idr_24h_vol": 100_000, "idr_market_cap": 1_000_000},
        })

    monkeypatch.setattr("botkripto.context.requests.get", fake_get)

    result = context.coingecko_coin_lookup("NEW")

    assert result["matches"][0]["id"] == "new-coin"
    assert result["matches"][0]["price_idr"] == 1234
    assert result["matches"][0]["change_24h_pct_idr"] == 3.2


def test_indodax_market_candles_caches_within_ttl():
    class CandleExchange:
        def __init__(self):
            self.calls = 0

        def fetch_ohlcv(self, pair, timeframe, limit=1500):
            self.calls += 1
            # 2 candle 1h yang sudah tutup di masa lalu
            return [
                [1_700_000_000_000, 100, 110, 90, 105, 10],
                [1_700_003_600_000, 105, 115, 100, 110, 12],
            ]

    c = cfg()
    c["timeframe_hours"] = 1
    c["trading_market"] = {"candle_cache_seconds": 180}
    ex = CandleExchange()
    market = IndodaxMarket(c, ex)

    first = market.candles("BTC/IDR")
    second = market.candles("BTC/IDR")

    assert ex.calls == 1
    assert len(first) == len(second) == 2
