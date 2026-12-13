import json
from typing import Any
import pandas as pd
import pytest
from botkripto.ai import Verdict
from botkripto.broker import OrderStatusUnknown, PaperBroker, IndodaxBroker
from botkripto.risk import RiskManager
from botkripto.runner import Bot
from botkripto.store import Store
from helpers import cfg, synth


class Notif:
    def __init__(self):
        self.msgs: list[str] = []
        self.cmds: list[str] = []
        self.messages: list[str] = []
    def send(self, t): self.msgs.append(t)
    def poll_messages(self):
        commands, self.cmds = self.cmds, []
        messages, self.messages = self.messages, []
        return commands + messages
    def poll_commands(self):
        c, self.cmds = self.cmds, []
        return c


class Market:
    def __init__(self, df, price): self.df, self.price, self.fail = df, price, False
    def last_price(self, pair):
        if self.fail: raise RuntimeError("down")
        return self.price
    def candles(self, pair): return self.df


class FakeAI:
    def __init__(self, allow=True, mult=1.0):
        self.v = Verdict(allow, mult if allow else 0, 0.5, "tes", [])
        self.chat_calls: list[tuple[Any, ...]] = []
    def review(self, pair, sig, ctx): return self.v
    def chat(self, question, market_context, history):
        self.chat_calls.append((question, market_context, history))
        return "jawaban chat"


def uptrend_df():
    c = cfg()
    from botkripto import signals
    df = synth(700, seed=3, drift=0.003, vol=0.006)
    for i in range(210, len(df)):
        if signals.evaluate(df.iloc[: i + 1], c).action == "buy":
            return df.iloc[: i + 1]
    raise AssertionError


def mk(allow=True, flags=None, mult=1.0):
    c = cfg()
    c["risk"]["min_edge_multiple"] = 1.0   # uji alur; aturan edge diuji terpisah di test_risk
    c["risk"]["max_open_positions"] = 1    # tes ini memeriksa alur satu posisi; multi-posisi diuji terpisah
    df = uptrend_df()
    store = Store()
    n = Notif()
    price = float(df["close"].iloc[-1])
    t = (df.index[-1] + pd.Timedelta(hours=4)).timestamp() + 60
    bot = Bot(c, store, Market(df, price), PaperBroker(c), RiskManager(c, store), FakeAI(allow, mult), n,
              lambda: {"hard_flags": flags or [], "headlines": []}, clock=lambda: t)
    return bot, store, n, price


def test_entry_then_stop_loss_bounded_loss():
    bot, store, n, price = mk()
    bot.step()
    pos = store.positions()
    assert len(pos) == 1
    assert pos[0].stop_price < price
    bot.market.price = pos[0].stop_price * 0.999
    bot.step()
    assert store.positions() == []
    loss = store.realized_total()
    assert -cfg()["risk"]["risk_per_trade_idr"] * 1.2 <= loss < 0   # rugi kecil, dekat anggaran per-trade


def test_ai_veto_blocks_entry():
    bot, store, n, _ = mk(allow=False)
    bot.step()
    assert store.positions() == [] and any("VETO" in m for m in n.msgs)


def test_news_hard_flag_blocks_entry():
    bot, store, n, _ = mk(flags=["hack"])
    bot.step()
    assert store.positions() == []


def test_ai_size_reduction_applies():
    full, s1, _, _ = mk(mult=1.0); full.step()
    half, s2, _, _ = mk(mult=0.5); half.step()
    assert s2.positions()[0].cost_idr < s1.positions()[0].cost_idr * 0.6


def test_data_errors_soft_halt_not_permanent():
    """3 error berturut-turut → soft halt (bukan HALT permanen langsung)."""
    bot, store, n, _ = mk()
    bot.market.fail = True
    for _ in range(3):
        bot.step()
    assert not store.halted(), "Soft halt seharusnya tidak langsung HALT permanen"
    sh = store.get("soft_halt")
    assert sh and sh.get("active"), "Bot harus berada dalam soft halt"
    assert "last_market_error" in str(store.get("last_market_error") or {}) or store.get("last_market_error") is not None


def test_data_errors_soft_halt_stores_detail():
    """Soft halt menyimpan detail error terakhir (diredaksi) di kv."""
    bot, store, n, _ = mk()
    bot.market.fail = True
    bot.cfg["risk"]["max_consecutive_errors"] = 2
    for _ in range(2):
        bot.step()
    saved = store.get("last_market_error")
    assert saved is not None
    assert saved["kind"] == "RuntimeError"
    assert "down" in saved["detail"]
    sh = store.get("soft_halt")
    assert sh and sh.get("active")


def test_snapshot_halt_reason_redacts_secrets(monkeypatch):
    bot, store, n, _ = mk()

    def boom(pair):
        raise RuntimeError("password=hunter2")

    monkeypatch.setattr(bot.market, "last_price", boom)
    bot.cfg["risk"]["max_consecutive_errors"] = 1
    bot.step()
    assert "hunter2" not in str(store.get("last_market_error"))
    sh = store.get("soft_halt")
    assert sh and sh.get("active"), "max_consecutive_errors=1 harus trigger soft halt"


def test_soft_halt_retries_exhausted_becomes_permanent_halt():
    """Soft halt retries habis → HALT permanen."""
    bot, store, n, _ = mk()
    bot.market.fail = True
    bot.cfg["risk"]["max_consecutive_errors"] = 1
    bot.cfg["risk"]["soft_halt_max_retries"] = 2   # first retry = soft halt, second = exhausted
    bot.cfg["risk"]["soft_halt_retry_minutes"] = 0
    # Trigger soft halt (retries=1 < max=2)
    bot.step()
    sh = store.get("soft_halt")
    assert sh and sh.get("active"), "Pertama-tama harus soft halt"
    assert not store.halted()
    # Trigger lagi: retries=2 >= max=2 → HALT permanen
    bot.step()
    assert store.halted(), "Setelah retries habis, harus HALT permanen"


def test_soft_halt_auto_recovery_when_data_recovers():
    """Setelah data pulih, soft halt keluar otomatis (entries masih butuh /start)."""
    bot, store, n, _ = mk()

    # Pertama-tama gagal → soft halt
    bot.market.fail = True
    bot.cfg["risk"]["max_consecutive_errors"] = 1
    bot.cfg["risk"]["soft_halt_retry_minutes"] = 0
    bot.step()
    sh = store.get("soft_halt")
    assert sh and sh.get("active")

    # Data pulih → soft halt keluar, entries tetap OFF (butuh /start)
    bot.market.fail = False
    bot.step()
    sh = store.get("soft_halt")
    assert sh is not None and not sh.get("active"), "Soft halt harus nonaktif setelah data pulih"
    assert store.get("entries_disabled") is True, "Entries harus tetap OFF setelah soft halt (butuh /start)"


def test_telegram_reset_halt_requires_confirmation():
    bot, store, n, _ = mk()
    store.halt("3 error data berturut-turut: RuntimeError: down")
    n.cmds = ["/reset-halt"]
    bot.step()
    assert store.halted()
    assert any("/reset-halt YES" in m and "3 error data" in m for m in n.msgs)

    n.cmds = ["/reset-halt YES"]
    bot.step()
    assert not store.halted()
    assert store.get("entries_disabled") is True


def test_telegram_reset_halt_confirmation_expires():
    bot, store, n, _ = mk()
    now = [bot.clock()]
    bot.clock = lambda: now[0]
    store.halt("perintah /flat")
    n.cmds = ["/reset-halt"]
    bot.step()
    now[0] += 61
    n.cmds = ["/reset-halt YES"]
    bot.step()
    assert store.halted()
    assert any("kedaluwarsa" in m for m in n.msgs)


def test_telegram_reset_halt_yes_without_prompt_is_rejected():
    bot, store, n, _ = mk()
    store.halt("perintah /flat")
    n.cmds = ["/reset-halt YES"]
    bot.step()
    assert store.halted() and any("kedaluwarsa" in m for m in n.msgs)


def test_total_cap_halts_and_flattens():
    bot, store, n, price = mk()
    bot.step()
    assert store.positions()
    bot.market.price = price * 0.5     # crash besar
    bot.step()
    assert store.halted() and store.positions() == []


def test_flat_and_stop_commands():
    bot, store, n, price = mk()
    n.cmds = ["/stop"]
    bot.step()
    assert store.positions() == [] and store.get("entries_disabled")
    n.cmds = ["/start"]
    bot.step()
    assert not store.get("entries_disabled")
    store.set("last_candle:BTC/IDR", None)
    store.set("last_candle:ETH/IDR", None)
    bot.step()
    assert store.positions()
    n.cmds = ["/flat"]
    bot.step()
    assert store.halted() and store.positions() == []
    n.cmds = ["/start"]
    bot.step()
    assert store.halted() and any("masih HALT" in m for m in n.msgs)


def test_telegram_text_reaches_chat_without_exchange_auth():
    bot, store, n, _ = mk()
    n.messages = ["Apa kondisi BTC sekarang?"]

    bot.step()

    assert bot.analyst.chat_calls[0][0] == "Apa kondisi BTC sekarang?"
    assert bot.analyst.chat_calls[0][1]["pairs"]["BTC/IDR"]["last_price_idr"] > 0
    assert "jawaban chat" in n.msgs


def test_no_duplicate_evaluation_same_candle():
    bot, store, n, price = mk()
    bot.step()
    first = len(store.trades())
    bot.market.price = price
    store.close_position("BTC/IDR") if store.positions() else None
    bot.step()
    assert len(store.trades()) == first   # candle sama tidak dievaluasi ulang


def test_auto_scan_rotates_through_all_idr_pairs_outside_configured_pairs(monkeypatch):
    from botkripto.signals import Signal
    c = cfg()
    c["pairs"] = ["BTC/IDR", "ETH/IDR"]
    c["trading_market"] = {"scan_all_idr_pairs": True, "candle_pairs_per_cycle": 2}
    frame = synth(250, hours=4)

    class FullMarket:
        def __init__(self): self.candle_calls = []
        def tickers(self, quote_currency):
            assert quote_currency == "IDR"
            return {
                "BTC/IDR": {"last": 100, "quoteVolume": 500},
                "ETH/IDR": {"last": 90, "quoteVolume": 400},
                "DOGE/IDR": {"last": 10, "quoteVolume": 300},
                "BONK/IDR": {"last": 1, "quoteVolume": 200},
                "FLOKI/IDR": {"last": 2, "quoteVolume": 100},
            }
        def candles(self, pair):
            self.candle_calls.append(pair)
            return frame
        def last_price(self, pair): raise AssertionError("prices must use the batched ticker snapshot")

    market = FullMarket()
    store = Store()
    notifier = Notif()
    monkeypatch.setattr("botkripto.runner.signals.evaluate", lambda df, cfg, in_position=False:
                       Signal("hold", float(df["close"].iloc[-1]), reason="test"))
    bot = Bot(c, store, market, PaperBroker(c), RiskManager(c, store), FakeAI(), notifier,
              lambda: {}, clock=lambda: (frame.index[-1] + pd.Timedelta(hours=4)).timestamp() + 60)

    bot.step()
    bot.step()
    bot.step()

    assert market.candle_calls == [
        "BTC/IDR", "ETH/IDR", "DOGE/IDR", "BONK/IDR", "FLOKI/IDR", "BTC/IDR",
    ]

    from botkripto.store import Position
    store.open_position(Position("FLOKI/IDR", 1.0, 2.0, 1.0, 2.0, 1.0))
    prices, scan_pairs = bot._market_snapshot()
    assert prices["FLOKI/IDR"] == 2
    assert "FLOKI/IDR" in scan_pairs


def test_telegram_live_requires_opt_in_and_explicit_confirmation():
    bot, store, _, _ = mk()
    class LiveBroker:
        live = True
        def quote_balance(self): return 500_000
    bot.cfg["telegram"] = {"allow_live_switch": True}
    bot.allow_telegram_live = True
    bot.live_broker_factory = LiveBroker

    bot._command("/live")
    assert not bot.broker.live
    bot._command("/confirm-live YES")
    assert bot.broker.live and bot.cfg["mode"] == "live"
    assert store.get("entries_disabled") is True


def test_telegram_live_requires_runtime_opt_in():
    bot, _, notifier, _ = mk()
    bot.cfg["telegram"] = {"allow_live_switch": True}

    bot._command("/live")

    assert not bot.broker.live
    assert "tidak diizinkan" in notifier.msgs[-1]


class FakeEx:
    def __init__(self, fill=True):
        self.fill = fill
        self.canceled = False
        self.orders: list[tuple[Any, ...]] = []
    def fetch_ticker(self, p): return {"ask": 1_000_000, "bid": 999_000}
    def price_to_precision(self, p, x): return str(round(x))
    def amount_to_precision(self, p, x): return str(round(x, 8))
    def create_order(self, p, t, s, q, px): self.orders.append((s, q, px)); return {"id": "1"}
    def fetch_order(self, oid, p): return {"status": "closed" if self.fill else ("canceled" if self.canceled else "open"), "filled": self.orders[-1][1] if self.fill else 0, "average": self.orders[-1][2]}
    def cancel_order(self, oid, p): self.canceled = True


def test_indodax_broker_with_fake_exchange():
    b = IndodaxBroker(cfg(), FakeEx())
    f = b.buy("BTC/IDR", 100_000, 1_000_000)
    assert f and f.qty > 0 and f.net_idr <= 100_000 * 1.01
    s = b.sell("BTC/IDR", f.qty, 1_000_000)
    assert s and s.net_idr < s.price * s.qty    # fee dan pajak terpotong


def test_unfilled_order_cancelled_and_none(monkeypatch):
    monkeypatch.setattr(IndodaxBroker, "ORDER_WAIT_SEC", 0)
    ex = FakeEx(fill=False)
    assert IndodaxBroker(cfg(), ex).buy("BTC/IDR", 100_000, 1_000_000) is None
    assert ex.canceled


def test_unknown_live_order_status_raises(monkeypatch):
    class UncertainEx(FakeEx):
        def fetch_order(self, oid, pair): raise TimeoutError("network")
    with pytest.raises(OrderStatusUnknown, match="status order buy BTC/IDR tidak pasti"):
        IndodaxBroker(cfg(), UncertainEx()).buy("BTC/IDR", 100_000, 1_000_000)


def test_live_requires_keys(monkeypatch):
    monkeypatch.delenv("INDODAX_API_KEY", raising=False)
    monkeypatch.delenv("INDODAX_API_SECRET", raising=False)
    with pytest.raises(RuntimeError):
        IndodaxBroker(cfg())


def test_urgent_sell_retries_with_lower_price(monkeypatch):
    monkeypatch.setattr(IndodaxBroker, "ORDER_WAIT_SEC", 0)
    class RetrySellEx(FakeEx):
        def fetch_order(self, oid, p):
            filled = len(self.orders) >= 2
            return {
                "status": "closed" if filled else "canceled",
                "filled": self.orders[-1][1] if filled else 0,
                "average": self.orders[-1][2],
            }

    ex = RetrySellEx()
    fill = IndodaxBroker(cfg(), ex).sell("BTC/IDR", 0.1, 1_000_000, urgent=True)
    assert fill is not None and len(ex.orders) == 2
    assert float(ex.orders[1][2]) < float(ex.orders[0][2])


def test_telegram_mode_switch_chat_paper_live():
    bot, store, notifier, _ = mk()
    class LiveBroker:
        live = True
        def quote_balance(self): return 500_000
    bot.allow_telegram_live = True
    bot.live_broker_factory = LiveBroker
    bot.paper_broker_factory = lambda: PaperBroker(bot.cfg)

    bot._command("/mode chat")
    assert bot.cfg["mode"] == "chat"
    bot.step()
    assert store.get("last_candle:BTC/IDR") is None  # mode chat tidak memindai pasar

    bot._command("/start")
    assert "mode CHAT" in notifier.msgs[-1]

    bot._command("/mode paper")
    assert bot.cfg["mode"] == "paper"
    bot._command("/start")
    assert store.get("entries_disabled") is False

    bot._command("/mode live")
    bot._command("/confirm-live YES")
    assert bot.broker.live and bot.cfg["mode"] == "live"
    assert bot.cfg["capital_idr"] == 500_000
    assert store.get("entries_disabled") is True

    bot._command("/modal 2500000")
    assert bot.cfg["capital_idr"] == 2_500_000
    bot._command("/modal auto")
    assert bot.cfg["capital_idr"] == 500_000

    bot._command("/fee 0.25 0.20 0.02 0.05")
    assert bot.cfg["fees"]["fee_per_side_pct"] == 0.25
    assert bot.cfg["fees"]["tax_sell_pct"] == 0.20
    assert abs(bot.risk.cost["roundtrip"] - ((2 * 0.0027) + 0.0020 + 0.0010)) < 1e-9

    bot._command("/mode paper")
    assert not bot.broker.live and bot.cfg["mode"] == "paper"


def test_indodax_broker_min_order_idr():
    class MarketEx(FakeEx):
        markets = {"BTC/IDR": {"limits": {"cost": {"min": 100_000}}}}
        def load_markets(self): return self.markets

    b = IndodaxBroker(cfg(), MarketEx())
    assert b.min_order_idr("BTC/IDR") == 100_000
    assert b.min_order_idr("ETH/IDR") is None
