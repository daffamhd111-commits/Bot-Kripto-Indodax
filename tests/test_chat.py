import json

import pytest

from botkripto.ai import Analyst, CHAT_SYSTEM
from botkripto.chat import TelegramChat
from helpers import cfg, synth


class FakeClaude:
    def __init__(self, text="jawaban"):
        self.text = text
        self.messages = self

    def create(self, **kwargs):
        self.kwargs = kwargs
        return type("Response", (), {"content": [type("Block", (), {"text": self.text})()]})()


class FakeMarket:
    def __init__(self, candles):
        self.frame = candles

    def last_price(self, pair):
        return 1_000_000

    def candles(self, pair):
        return self.frame


class BatchMarket(FakeMarket):
    def __init__(self, candles, tickers):
        super().__init__(candles)
        self.ticker_rows = tickers
        self.candle_requests = []

    def tickers(self, quote_currency):
        assert quote_currency == "IDR"
        return self.ticker_rows

    def candles(self, pair):
        self.candle_requests.append(pair)
        return self.frame


class FakeNotifier:
    def __init__(self):
        self.messages = []

    def send(self, text):
        self.messages.append(text)


def test_ai_chat_uses_configured_ai_key_without_indodax_key(monkeypatch):
    monkeypatch.setenv("CLAUDE_MODEL", "test-model")
    monkeypatch.setenv("ANTHROPIC_API_KEY", "test-key")
    monkeypatch.delenv("INDODAX_API_KEY", raising=False)
    monkeypatch.delenv("INDODAX_API_SECRET", raising=False)
    config = cfg()
    config["ai"]["providers"]["gemini"]["enabled"] = False
    config["ai"]["providers"]["kimi"]["chat_enabled"] = False
    client = FakeClaude("Analisis bersyarat.")
    analyst = Analyst(config, client=client)

    answer = analyst.chat("Apa kondisi BTC?", {"pairs": {"BTC/IDR": {"last_price_idr": 1_000_000}}})

    assert answer == "Analisis bersyarat."
    assert "BTC/IDR" in client.kwargs["messages"][0]["content"]
    assert "jangan membuat" in client.kwargs["system"]
    assert "jangan membuat" in CHAT_SYSTEM


def test_ai_chat_reports_missing_ai_credentials(monkeypatch):
    monkeypatch.delenv("CLAUDE_MODEL", raising=False)
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    monkeypatch.delenv("GEMINI_MODEL", raising=False)
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    monkeypatch.delenv("MOONSHOT_API_KEY", raising=False)
    monkeypatch.delenv("KIMI_MODEL", raising=False)

    with pytest.raises(RuntimeError, match="Chat AI belum tersedia"):
        Analyst(cfg()).chat("Hai", {})


def test_telegram_chat_includes_public_market_context_and_supports_reset(monkeypatch):
    monkeypatch.setenv("CLAUDE_MODEL", "test-model")
    monkeypatch.setenv("ANTHROPIC_API_KEY", "test-key")
    monkeypatch.setattr("botkripto.chat.context.coingecko_top_markets",
                        lambda limit: {"source": "CoinGecko", "markets": []})
    config = cfg()
    config["ai"]["providers"]["gemini"]["enabled"] = False
    config["ai"]["providers"]["kimi"]["chat_enabled"] = False
    client = FakeClaude()
    analyst = Analyst(config, client=client)
    notifier = FakeNotifier()
    chat = TelegramChat(config, FakeMarket(synth(250, hours=4)), analyst, notifier, lambda: {"fear_greed": 42})

    chat.handle("Bagaimana kondisi BTC hari ini?")

    prompt = client.kwargs["messages"][0]["content"]
    payload = json.loads(prompt.split("<konteks_pasar>\n", 1)[1].split("\n</konteks_pasar>", 1)[0])
    assert payload["pairs"]["BTC/IDR"]["last_price_idr"] == 1_000_000
    assert payload["external_context"]["fear_greed"] == 42
    assert notifier.messages == ["jawaban"]
    assert len(chat.history) == 2

    chat.handle("/reset-chat")
    assert chat.history == []
    assert notifier.messages[-1] == "Riwayat percakapan dihapus."


def test_non_crypto_question_calls_ai_without_fetching_market():
    class UnusedMarket:
        def tickers(self, quote_currency): raise AssertionError("greeting must not fetch tickers")
        def last_price(self, pair): raise AssertionError("greeting must not fetch prices")
    class SpyAnalyst:
        def __init__(self): self.calls = []
        def chat(self, *args):
            self.calls.append(args)
            return "Bumi berumur sekitar 4,54 miliar tahun."

    notifier = FakeNotifier()
    analyst = SpyAnalyst()
    chat = TelegramChat(cfg(), UnusedMarket(), analyst, notifier,
                        lambda: (_ for _ in ()).throw(AssertionError("greeting must not fetch context")))

    chat.handle("Berapa umur bumi?")

    assert notifier.messages == ["Bumi berumur sekitar 4,54 miliar tahun."]
    assert analyst.calls[0][1]["market_data_requested"] is False


def test_market_context_scans_all_idr_tickers_and_caps_deep_analysis(monkeypatch):
    monkeypatch.setattr("botkripto.chat.context.coingecko_top_markets",
                        lambda limit: {"source": "CoinGecko", "markets": []})
    config = cfg()
    config["chat_market"]["max_deep_analysis_pairs"] = 3
    cg_markets = [{"id": f"coin-{i}", "symbol": f"c{i}", "name": f"Coin {i}"} for i in range(35)]
    tickers = {
        f"T{i:02}/IDR": {"last": 1000 + i, "quoteVolume": 100 + i, "percentage": i / 10}
        for i in range(30)
    }
    tickers["DOGE/IDR"] = {"last": 2000, "quoteVolume": 1, "percentage": 2}
    tickers["BONK/IDR"] = {"last": 10, "quoteVolume": 0.5, "percentage": 3}
    monkeypatch.setattr("botkripto.chat.context.coingecko_top_markets",
                        lambda limit: {"source": "CoinGecko", "markets": cg_markets})
    market = BatchMarket(synth(250, hours=4), tickers)
    chat = TelegramChat(config, market, object(), FakeNotifier(), lambda: {})

    snapshot = chat._market_context("harga BONK")

    assert snapshot["indodax"]["ticker_count"] == 32
    assert len(snapshot["indodax"]["tickers"]) == 32
    assert not snapshot["indodax"]["tickers_truncated"]
    assert len(snapshot["indodax"]["deep_analysis"]) == 3
    assert market.candle_requests[0] == "BONK/IDR"
    assert len(market.candle_requests) == 3
    assert len(snapshot["coingecko"]["markets"]) == 35


def test_chat_context_ranks_only_rule_eligible_buy_candidates(monkeypatch):
    monkeypatch.setattr("botkripto.chat.context.coingecko_top_markets",
                        lambda limit: {"source": "CoinGecko", "markets": []})
    config = cfg()
    market = BatchMarket(
        synth(250, hours=4),
        {"BTC/IDR": {"last": 1_000_000, "quoteVolume": 10},
         "ETH/IDR": {"last": 50_000, "quoteVolume": 5}},
    )
    chat = TelegramChat(config, market, object(), FakeNotifier(), lambda: {})
    monkeypatch.setattr("botkripto.chat.signals.evaluate", lambda df, cfg: type(
        "Signal", (), {"action": "buy", "reason": "test", "indicators": {}, "stop_price": 90})())
    monkeypatch.setattr("botkripto.chat.signals.candidate_metrics", lambda *args: {
        "eligible": True, "score": 80, "stop_pct": 10,
    })

    snapshot = chat._market_context("koin apa yang layak dibeli?")

    assert [item["pair"] for item in snapshot["candidate_ranking"]] == ["BTC/IDR", "ETH/IDR"]
    assert snapshot["candidate_ranking"][0]["score"] == 80


def test_unlisted_coin_lookup_is_labeled_not_tradable_on_indodax(monkeypatch):
    monkeypatch.setattr("botkripto.chat.context.coingecko_top_markets",
                        lambda limit: {"source": "CoinGecko", "markets": []})
    monkeypatch.setattr(
        "botkripto.chat.context.coingecko_coin_lookup",
        lambda term: {"source": "CoinGecko", "query": term, "matches": [{
            "id": "not-listed-coin", "name": "Not Listed Coin", "symbol": "NLC",
            "market_cap_rank": 200, "price_idr": 1234,
        }]},
    )
    config = cfg()
    market = BatchMarket(
        synth(250, hours=4),
        {"BTC/IDR": {"last": 1_000_000, "quoteVolume": 10},
         "ETH/IDR": {"last": 50_000, "quoteVolume": 5}},
    )
    chat = TelegramChat(config, market, object(), FakeNotifier(), lambda: {})

    snapshot = chat._market_context("harga koin NLC")

    lookup = snapshot["coingecko"]["requested_coin_lookup"]
    assert lookup[0]["symbol"] == "NLC"
    assert not lookup[0]["symbol_pair_exists_on_indodax"]
