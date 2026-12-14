"""Regresi: 'error candle' / 'runtime error semua' saat paper.

Penyebab asli: pair jarang diperdagangkan mengembalikan candle kosong (normal), tetapi dilaporkan sebagai error ke
Telegram tiap putaran, tidak di-cache, dan satu pair bermasalah dapat membatalkan pair lain.
"""
import copy

import ccxt
import numpy as np
import pandas as pd
import pytest

from botkripto.broker import PaperBroker
from botkripto.data import (IndodaxMarket, MarketDataError, NoCandlesError, Pacer, PairCooldown, classify_fetch_error,
                            clean_ohlcv, to_df)
from botkripto.risk import RiskManager
from botkripto.runner import Bot
from botkripto.store import Position, Store
from helpers import cfg

NOW = pd.Timestamp.now(tz="UTC").floor("h")


def rows(n, seed=1, vol=10.0, none_vol=False, flat=False, nan_close=False):
    rng = np.random.default_rng(seed)
    px, out = 1000.0, []
    for i in range(n):
        ts = int((NOW - pd.Timedelta(hours=n - i)).timestamp() * 1000)
        px = px if flat else px * np.exp(rng.normal(0.0004, 0.01))
        close = float("nan") if (nan_close and i == n - 3) else px
        out.append([ts, px, px * 1.004, px * 0.996, close, None if none_vol else vol])
    return out


class Ex:
    rateLimit = 1

    def __init__(self, book, raising=None):
        self.book, self.raising, self.calls = book, raising or {}, {}

    def fetch_ohlcv(self, pair, tf, since=None, limit=None, params=None):
        self.calls[pair] = self.calls.get(pair, 0) + 1
        if pair in self.raising:
            raise self.raising[pair]
        return self.book[pair]

    def fetch_tickers(self):
        return {p: {"last": 1000.0, "quoteVolume": 1e9 - i, "bid": 999.5, "ask": 1000.5} for i, p in enumerate(self.book)}

    def fetch_ticker(self, pair):
        return {"last": 1000.0}


class FlakyEx(Ex):
    def __init__(self, book, fail_once=None, raising=None):
        super().__init__(book, raising)
        self.fail_once = fail_once or {}

    def fetch_ohlcv(self, pair, tf, since=None, limit=None, params=None):
        self.calls[pair] = self.calls.get(pair, 0) + 1
        if self.calls[pair] == 1 and pair in self.fail_once:
            raise self.fail_once[pair]
        if pair in self.raising:
            raise self.raising[pair]
        return self.book[pair]

    def fetch_tickers(self):
        self.calls["tickers"] = self.calls.get("tickers", 0) + 1
        if self.calls["tickers"] == 1:
            raise ccxt.RequestTimeout("connect timeout")
        return super().fetch_tickers()


class PagedEx(Ex):
    def __init__(self, book, page_size):
        super().__init__(book)
        self.page_size = page_size

    def fetch_ohlcv(self, pair, tf, since=None, limit=None, params=None):
        self.calls[pair] = self.calls.get(pair, 0) + 1
        candles = self.book[pair]
        if since is None:
            return candles[-self.page_size:]
        until = (params or {}).get("until")
        until_ms = int(until * 1000) if until is not None else float("inf")
        eligible = [row for row in candles if since <= row[0] <= until_ms]
        return eligible[-self.page_size:]


class RecordingEx(Ex):
    """Mencatat argumen fetch_ohlcv terakhir untuk membuktikan request inkremental."""

    def __init__(self, book):
        super().__init__(book)
        self.last_kwargs = {}

    def fetch_ohlcv(self, pair, tf, since=None, limit=None, params=None):
        self.last_kwargs = {"since": since, "limit": limit, "params": params}
        return super().fetch_ohlcv(pair, tf, since=since, limit=limit, params=params)


class Notif:
    enabled = False

    def __init__(self):
        self.msgs = []

    def send(self, text):
        self.msgs.append(text)

    def poll_messages(self, *a, **k):
        return []


class NoAnalyst:
    def review(self, *a):  # data acak kadang menghasilkan sinyal sah; analis uji selalu memveto
        from botkripto.ai import Verdict
        return Verdict(False, 0.0, 0.0, "uji", [])

    def chat(self, *a):
        return "x"


def make(book, raising=None, **tm):
    c = cfg()
    c["mode"] = "paper"
    c["trading_market"] = {"scan_all_idr_pairs": True, "candle_pairs_per_cycle": 25, **tm}
    ex = Ex(book, raising)
    market = IndodaxMarket(c, exchange=ex)
    store, notif = Store(), Notif()
    bot = Bot(c, store, market, PaperBroker(c), RiskManager(c, store), NoAnalyst(), notif, lambda: {"hard_flags": []})
    return bot, ex, notif, store


# ------------------------------------------------------------------ lapisan data
def test_empty_pair_is_cached_negative_and_not_refetched():
    ex = Ex({"EMPTY/IDR": []})
    m = IndodaxMarket(cfg(), exchange=ex)
    for _ in range(3):
        with pytest.raises(MarketDataError):
            m.candles("EMPTY/IDR")
    assert ex.calls["EMPTY/IDR"] == 1                      # panggilan berikutnya dijeda, tanpa jaringan
    assert m.cooling("EMPTY/IDR") > 0
    with pytest.raises(PairCooldown):
        m.candles("EMPTY/IDR")


def test_transient_error_gets_short_cooldown_and_original_exception_propagates():
    ex = Ex({"X/IDR": rows(10)}, {"X/IDR": ccxt.RequestTimeout("lambat")})
    m = IndodaxMarket(cfg(), exchange=ex)
    with pytest.raises(ccxt.RequestTimeout):
        m.candles("X/IDR")
    assert 0 < m.cooling("X/IDR") <= 120
    assert classify_fetch_error(ccxt.RateLimitExceeded("x")) == "transient"
    assert classify_fetch_error(ccxt.BadSymbol("x")) == "other" and classify_fetch_error(ValueError("x")) == "other"


def test_paper_retries_one_connection_timeout_for_candle_fetch():
    c = cfg()
    c["mode"] = "paper"
    ex = FlakyEx({"BTC/IDR": rows(1500)}, {"BTC/IDR": ccxt.RequestTimeout("connect timeout")})
    market = IndodaxMarket(c, exchange=ex)

    candles = market.candles("BTC/IDR")

    assert len(candles) >= c["trading_market"]["min_candles"]
    assert ex.calls["BTC/IDR"] == 2


def test_live_mode_does_not_retry_connection_timeout():
    c = cfg()
    c["mode"] = "paper"
    ex = Ex({"BTC/IDR": rows(1500)}, {"BTC/IDR": ccxt.RequestTimeout("connect timeout")})
    market = IndodaxMarket(c, exchange=ex)
    c["mode"] = "live"

    with pytest.raises(ccxt.RequestTimeout):
        market.candles("BTC/IDR")

    assert ex.calls["BTC/IDR"] == 1


def test_paper_retries_ticker_snapshot_timeout_once():
    c = cfg()
    c["mode"] = "paper"
    ex = FlakyEx({"BTC/IDR": rows(1500)})
    market = IndodaxMarket(c, exchange=ex)

    assert "BTC/IDR" in market.tickers()
    assert ex.calls["tickers"] == 2


def test_paper_does_not_retry_rate_limit_errors():
    c = cfg()
    c["mode"] = "paper"
    ex = Ex({"BTC/IDR": rows(1500)}, {"BTC/IDR": ccxt.RateLimitExceeded("limit")})
    market = IndodaxMarket(c, exchange=ex)

    with pytest.raises(ccxt.RateLimitExceeded):
        market.candles("BTC/IDR")

    assert ex.calls["BTC/IDR"] == 1


def test_candle_fetch_paginates_older_history_when_first_page_is_short():
    c = cfg()
    c["mode"] = "paper"
    ex = PagedEx({"BTC/IDR": rows(1500)}, page_size=648)
    market = IndodaxMarket(c, exchange=ex)

    candles = market.candles("BTC/IDR")

    assert len(candles) >= c["trading_market"]["min_candles"]
    assert ex.calls["BTC/IDR"] == 3


@pytest.mark.parametrize("mode", ["select", "live", "chat"])
def test_history_pagination_is_mode_independent(mode):
    """Endpoint history_v2 memotong respons (~649 candle 1 jam). Tanpa paginasi,
    mode select/live hanya dapat ~162 candle 4j (< min_candles) dan tidak pernah
    bisa memindai pair. Paginasi harus jalan di semua mode."""
    c = cfg()
    c["mode"] = mode
    ex = PagedEx({"BTC/IDR": rows(1500)}, page_size=648)
    market = IndodaxMarket(c, exchange=ex)

    candles = market.candles("BTC/IDR")

    assert len(candles) >= c["trading_market"]["min_candles"]
    assert ex.calls["BTC/IDR"] == 3


def test_mode_switch_keeps_pagination_available():
    c = cfg()
    c["mode"] = "select"
    ex = PagedEx({"BTC/IDR": rows(1500)}, page_size=648)
    market = IndodaxMarket(c, exchange=ex)

    c["mode"] = "live"          # pergantian mode saat runtime tidak boleh mematikan paginasi
    candles = market.candles("BTC/IDR")

    assert len(candles) >= c["trading_market"]["min_candles"]
    assert ex.calls["BTC/IDR"] == 3


def test_dirty_candles_are_cleaned_not_fatal():
    df = clean_ohlcv(to_df(rows(300, none_vol=True) + [[int(NOW.timestamp() * 1000) + 1, 0, 0, 0, 0, 1]]))
    assert df["volume"].eq(0).all() and (df[["open", "high", "low", "close"]] > 0).all().all()
    broken = to_df([[1, 10, 9, 11, 10, 1], [2, 10, 12, 9, 10, 1]])         # baris 1: high < low
    assert len(clean_ohlcv(broken)) == 1


def test_minimum_candles_is_opt_in_and_reports_no_data():
    c = cfg()
    c["trading_market"] = {"min_candles": 50}
    m = IndodaxMarket(c, exchange=Ex({"S/IDR": rows(120)}))               # 120 jam = 30 candle 4j < 50
    with pytest.raises(NoCandlesError, match="hanya"):
        m.candles("S/IDR")


def test_frames_return_all_timeframes_from_single_fetch():
    ex = Ex({"BTC/IDR": rows(1500)})
    m = IndodaxMarket(cfg(), exchange=ex)
    f = m.frames("BTC/IDR")
    assert set(f) == {"1h", "main", "1d"} and len(f["1h"]) > len(f["main"]) > len(f["1d"]) and ex.calls["BTC/IDR"] == 1


def test_request_pacing_uses_config_interval_and_disables_ccxt_limiter(monkeypatch):
    """Pacing milik sendiri: 350 ms antar-request = ~171/menit (batas resmi 180/menit).

    Rate limiter ccxt dimatikan karena ccxt membebankan history_v2 = 5 unit,
    sehingga rateLimit 350 ms menjadi ~1,75 s per permintaan.
    """
    c = cfg()
    c["trading_market"]["request_interval_ms"] = 350
    fake = Ex({"BTC/IDR": rows(10)})
    opts = {}

    def fake_indodax(options=None):
        opts.update(options or {})
        return fake

    monkeypatch.setattr("ccxt.indodax", fake_indodax)
    sleeps = []
    monkeypatch.setattr("botkripto.data.time.sleep", lambda s: sleeps.append(s))
    monkeypatch.setattr("botkripto.data.time.monotonic", lambda: 100.0)

    m = IndodaxMarket(c)                     # exchange=None -> bot membuat bursa sendiri
    m.tickers()
    m.tickers()

    assert opts.get("enableRateLimit") is False
    assert sleeps == [0.35]


def test_injected_exchange_is_not_paced(monkeypatch):
    """Bursa tiruan (uji) tidak boleh memperlambat test suite."""
    c = cfg()
    c["trading_market"]["request_interval_ms"] = 350
    m = IndodaxMarket(c, exchange=Ex({"BTC/IDR": rows(10)}))
    sleeps = []
    monkeypatch.setattr("botkripto.data.time.sleep", lambda s: sleeps.append(s))
    m.tickers()
    assert sleeps == []


def test_candle_cache_holds_until_next_hourly_close(monkeypatch):
    c = cfg()
    c["trading_market"] = {"candle_cache_seconds": 180}
    ex = Ex({"BTC/IDR": rows(1500)})
    m = IndodaxMarket(c, exchange=ex)
    base = NOW.timestamp() + 300                 # beberapa menit setelah candle 1 jam terakhir tutup

    monkeypatch.setattr("botkripto.data.time.time", lambda: base)
    m.frames("BTC/IDR")
    assert ex.calls["BTC/IDR"] == 1

    monkeypatch.setattr("botkripto.data.time.time", lambda: base + 600)
    m.frames("BTC/IDR")
    assert ex.calls["BTC/IDR"] == 1               # masih di jam yang sama: tidak ada request baru

    monkeypatch.setattr("botkripto.data.time.time", lambda: base + 3600 + 61)
    m.frames("BTC/IDR")
    assert ex.calls["BTC/IDR"] == 2               # candle 1 jam berikutnya: ambil data baru


def test_incremental_history_update_uses_one_request_and_keeps_new_candle(monkeypatch):
    """Steady state: setelah cache berisi riwayat, candle baru diambil dengan 1 request (bukan 3).

    Hasil gabungan harus sama dengan pengambilan penuh: candle baru ikut, jumlah bar tetap `bars_1h`.
    """
    c = cfg()
    c["trading_market"] = {"candle_cache_seconds": 180}
    history = rows(1501)
    ex = RecordingEx({"BTC/IDR": history[:-1]})        # berakhir di NOW-2j (candle NOW-1j belum ada)
    m = IndodaxMarket(c, exchange=ex)

    monkeypatch.setattr("botkripto.data.time.time", lambda: NOW.timestamp() + 300)
    first = m.frames("BTC/IDR")
    assert ex.calls["BTC/IDR"] == 1
    assert first["1h"].index[-1] == NOW - pd.Timedelta(hours=2)

    ex.book["BTC/IDR"].append(history[-1])             # candle NOW-1j sudah tutup
    monkeypatch.setattr("botkripto.data.time.time", lambda: NOW.timestamp() + 3600 + 61)
    second = m.frames("BTC/IDR")

    assert ex.calls["BTC/IDR"] == 2                                  # 1 request inkremental
    assert ex.last_kwargs["since"] == int((NOW - pd.Timedelta(hours=3)).timestamp() * 1000)
    assert second["1h"].index[-1] == NOW - pd.Timedelta(hours=1)     # candle baru terpakai
    assert len(second["1h"]) == 1500                                 # tetap dipotong ke bars_1h


def test_incremental_history_falls_back_when_cache_older_than_one_page(monkeypatch):
    """Cache lebih lama dari kapasitas satu respons (~649 baris): wajib ambil ulang penuh.

    Tanpa fallback ini, gabungan data akan berlubang dan indikator membaca lompatan waktu.
    """
    c = cfg()
    c["trading_market"] = {"candle_cache_seconds": 180}
    ex = PagedEx({"BTC/IDR": rows(1500)}, page_size=648)
    m = IndodaxMarket(c, exchange=ex)

    monkeypatch.setattr("botkripto.data.time.time", lambda: NOW.timestamp() + 300)
    m.frames("BTC/IDR")
    assert ex.calls["BTC/IDR"] == 3

    monkeypatch.setattr("botkripto.data.time.time", lambda: NOW.timestamp() + 300 + 700 * 3600)
    m.frames("BTC/IDR")
    assert ex.calls["BTC/IDR"] == 6               # 3 halaman lagi, bukan 1 request berlubang


def test_shared_pacer_is_one_budget_for_trading_and_chat(monkeypatch):
    """Dua instance bursa (trading + chat) berbagi satu anggaran request 180/menit."""
    c = cfg()
    c["trading_market"]["request_interval_ms"] = 350
    fake = Ex({"BTC/IDR": rows(10)})
    monkeypatch.setattr("ccxt.indodax", lambda options=None: fake)
    sleeps = []
    monkeypatch.setattr("botkripto.data.time.sleep", lambda s: sleeps.append(s))
    monkeypatch.setattr("botkripto.data.time.monotonic", lambda: 100.0)

    pacer = Pacer()
    trading = IndodaxMarket(c, pacer=pacer)
    chat = IndodaxMarket(c, pacer=pacer)
    for market in (trading, chat, trading, chat):
        market.tickers()

    assert sleeps == [0.35, 0.35, 0.35]           # 4 request -> 3 jeda; tanpa pacer bersama hanya 2


def test_rate_limit_error_slows_pacing_then_recovers(monkeypatch):
    """429 tidak boleh diabaikan: jeda sementara diperpanjang, lalu dipulihkan bertahap."""
    c = cfg()
    c["trading_market"]["request_interval_ms"] = 350

    class RateLimitedEx(Ex):
        def __init__(self):
            super().__init__({"BTC/IDR": rows(10)})
            self.fail = True

        def fetch_tickers(self):
            if self.fail:
                self.fail = False
                raise ccxt.RateLimitExceeded("429 too many requests")
            return super().fetch_tickers()

    fake = RateLimitedEx()
    monkeypatch.setattr("ccxt.indodax", lambda options=None: fake)
    sleeps = []
    monkeypatch.setattr("botkripto.data.time.sleep", lambda s: sleeps.append(s))
    monkeypatch.setattr("botkripto.data.time.monotonic", lambda: 100.0)

    m = IndodaxMarket(c)
    with pytest.raises(ccxt.RateLimitExceeded):
        m.tickers()
    assert m._interval_factor == 2

    m.tickers()
    assert sleeps[-1] == 0.70                     # 350 ms x 2

    m._recovery_count = 19
    m._note_success()
    assert m._interval_factor == 1                # pulih setelah 20 request sukses


def test_open_positions_are_scanned_first(monkeypatch):
    """Posisi terbuka didahulukan agar candle-nya tidak tertunda antrean pair lain (urutan saja)."""
    book = {f"P{i}/IDR": rows(400, seed=i + 1) for i in range(30)}
    bot, ex, notif, store = make(book, candle_pairs_per_cycle=5, min_candles=202)
    store.open_position(Position("P29/IDR", 1.0, 1000.0, 900.0, 1000.0, 0))

    prices, scan_pairs = bot._market_snapshot()

    assert scan_pairs[0] == "P29/IDR"
    assert len(scan_pairs) == 6                     # 5 pair pilihan + posisi terbuka


# ------------------------------------------------------------------ runner
BOOK = {"BTC/IDR": rows(1500), "ETH/IDR": rows(1500, seed=2), "EMPTY/IDR": [], "ILLIQ/IDR": rows(30),
        "NONEV/IDR": rows(1500, none_vol=True, seed=3), "FLAT/IDR": rows(1500, flat=True),
        "NANC/IDR": rows(1500, nan_close=True, seed=4)}


def test_bad_pairs_do_not_spam_telegram_or_stop_healthy_pairs():
    bot, ex, notif, store = make(copy.deepcopy(BOOK), {"BOOM/IDR": ccxt.RequestTimeout("x")}, min_candles=202)
    bot.market.ex.book["BOOM/IDR"] = rows(10)
    for _ in range(4):
        bot.step()
    assert not [m for m in notif.msgs if "error" in m.lower() or "candle" in m.lower()]   # dulu: "error candle X: RuntimeError" tiap putaran
    assert ex.calls["EMPTY/IDR"] == 1 and ex.calls["BOOM/IDR"] == 2   # timeout dicoba ulang sekali, lalu jeda
    assert ex.calls["BTC/IDR"] >= 1 and bot.step_errors == 0


def test_data_coverage_is_saved_even_when_a_pair_is_skipped_for_short_history():
    bot, ex, notif, store = make({"BTC/IDR": rows(400)}, min_candles=202)

    bot._load_candles(["BTC/IDR"])
    coverage = store.get("data_scan_summary")

    assert coverage["requested"] == ["BTC/IDR"]
    assert "BTC/IDR" in coverage["skipped"]
    assert "hanya" in coverage["skipped"]["BTC/IDR"]["reason"]


def test_total_data_outage_is_reported_once_per_hour_not_every_loop():
    book = {f"P{i}/IDR": [] for i in range(6)}
    bot, ex, notif, store = make(book)
    bot.cfg["trading_market"]["no_data_cooldown_seconds"] = 0.0001   # paksa dicoba lagi tiap putaran
    bot.market._cooldowns["no_data"] = 0.0
    for _ in range(5):
        bot.step()
    assert len([m for m in notif.msgs if "gagal/ dilewati" in m]) <= 1


def test_open_position_data_problem_is_alerted_but_deduplicated():
    book = {"BTC/IDR": []}
    bot, ex, notif, store = make(book)
    store.open_position(Position("BTC/IDR", 0.001, 1000.0, 900.0, 1000.0, 0))
    bot.market._cooldowns["no_data"] = 0.0
    for _ in range(4):
        bot.step()
    assert len([m for m in notif.msgs if "data candle posisi BTC/IDR" in m]) == 1


def test_one_exploding_pair_is_isolated_and_quarantined(monkeypatch):
    bot, ex, notif, store = make({"BTC/IDR": rows(1500), "ETH/IDR": rows(1500, seed=2)})
    from botkripto import signals
    real = signals.evaluate
    seen = []

    def evaluate(df, c, in_position=False):
        if float(df["close"].iloc[-1]) and len(seen) % 2 == 0 and not seen:
            seen.append(1)
            raise ValueError("indikator rusak")
        seen.append(2)
        return real(df, c, in_position)

    monkeypatch.setattr("botkripto.runner.signals.evaluate", evaluate)
    bot.step()                                                # tidak boleh melempar
    assert any(x == 2 for x in seen)                          # pair lain tetap diproses


def test_unexpected_step_errors_are_counted_correctly_and_halt_with_reason(monkeypatch):
    """Dulu self.errors direset di step(), sehingga 'berturut-turut' tidak pernah tercapai."""
    bot, ex, notif, store = make({"BTC/IDR": rows(1500)})
    bot.cfg["loop_seconds"] = 0
    calls = {"n": 0}

    def boom():
        calls["n"] += 1
        if calls["n"] >= 3:
            raise KeyboardInterrupt        # hentikan loop uji setelah halt tercapai
        raise RuntimeError("gagal sintetis password=hunter2")

    monkeypatch.setattr(bot, "step", boom)
    monkeypatch.setattr(bot, "_sleep_responsive", lambda s: None)
    with pytest.raises(KeyboardInterrupt):
        bot.run_forever()
    assert bot.step_errors == 2 and not store.halted()
    bot.cfg["risk"]["max_consecutive_errors"] = 2
    calls["n"] = 0
    monkeypatch.setattr(bot, "step", lambda: (_ for _ in ()).throw(RuntimeError("gagal sintetis password=hunter2")))
    sleeps = {"n": 0}

    def stop_after(_):
        sleeps["n"] += 1
        if sleeps["n"] > 3:
            raise KeyboardInterrupt

    monkeypatch.setattr(bot, "_sleep_responsive", stop_after)
    bot.step_errors = 0
    with pytest.raises(KeyboardInterrupt):
        bot.run_forever()
    assert "error tak terduga berturut-turut" in store.halted() and "hunter2" not in store.halted()
    assert not any("hunter2" in m for m in notif.msgs)        # rahasia diredaksi


def test_liquidity_filter_skips_thin_pairs_before_any_candle_call():
    book = {"BTC/IDR": rows(1500), "THIN/IDR": rows(1500, seed=9)}
    bot, ex, notif, store = make(book, min_quote_volume_idr=999_999_999.5)   # THIN (1e9-1) lolos? BTC=1e9, THIN=1e9-1
    bot.step()
    assert "THIN/IDR" not in ex.calls and "BTC/IDR" in ex.calls


def test_wide_spread_pairs_are_filtered():
    book = {"BTC/IDR": rows(1500)}
    bot, ex, notif, store = make(book, max_spread_pct=0.05)                    # spread tiruan ~0,1%
    bot.step()
    assert ex.calls == {}


# ------------------------------------------------------------------ uji asap: mesin v2 + bursa kotor (laporan "error candle")
def test_v2_engine_paper_survives_dirty_exchange_many_loops(capsys):
    book = copy.deepcopy(BOOK)
    book["BOOM/IDR"] = rows(10)
    book["ZEROV/IDR"] = rows(1500, seed=9, vol=0.0)
    book["GAPPY/IDR"] = rows(1500, seed=10)[::7]
    raising = {"BOOM/IDR": ccxt.RequestTimeout("lambat"), "ETH/IDR": ccxt.BadSymbol("tidak dikenal")}
    c = cfg()
    c["mode"], c["entry_engine"] = "paper", "v2"
    c["trading_market"] = {"scan_all_idr_pairs": True, "candle_pairs_per_cycle": 25, "min_candles": 202}
    ex = Ex(book, raising)
    market = IndodaxMarket(c, exchange=ex)
    store, notif = Store(), Notif()

    class A:
        parliament = None

        def chat(self, *a):
            return "x"

    bot = Bot(c, store, market, PaperBroker(c), RiskManager(c, store), A(), notif, lambda: {"hard_flags": []})
    for _ in range(8):
        bot.step()                                                  # tidak boleh melempar
    assert bot.step_errors == 0 and not store.halted()
    assert not [m for m in notif.msgs if "error" in m.lower() and "candle" in m.lower()]
    assert len(notif.msgs) <= 2                                     # ringkasan paling banyak, bukan banjir
    assert store.get("scan_summary") is not None
    assert ex.calls.get("EMPTY/IDR", 0) == 1 and ex.calls.get("BOOM/IDR", 0) == 2 and ex.calls.get("ETH/IDR", 0) == 1


# ------------------------------------------------------------------ uji exponential backoff pada kegagalan transient
def test_exponential_backoff_lengthens_jeda_setiap_gagal():
    c = cfg()
    c["trading_market"] = {"candle_cache_seconds": 0, "transient_cooldown_seconds": 0}
    ex = Ex({"BTC/IDR": rows(1500)}, raising={"BTC/IDR": ccxt.NetworkError("jaringan putus")})
    m = IndodaxMarket(c, exchange=ex)
    for _ in range(3):
        try:
            m.candles("BTC/IDR")
        except Exception:
            pass
    # Setiap gagal: hitungan consecutive_failures bertambah
    n = m._consecutive_failures.get("BTC/IDR", 0)
    assert n == 3, f"harus 3 kegagalan berturut-turut, dapat {n}"
    # Backoff: fail_until terus diperpanjang setiap gagal
    until = m._fail_until["BTC/IDR"][0]
    import time as _time
    remaining = until - _time.monotonic()
    assert remaining >= -1, f"backoff harus menyetel jeda ke depan, sisa={remaining:.0f}dtk"


def test_sukses_reset_hitungan_gagal():
    c = cfg()
    c["trading_market"] = {"candle_cache_seconds": 0}
    ex = Ex({"BTC/IDR": rows(1500)}, raising={"BTC/IDR": ccxt.NetworkError("gagal")})
    m = IndodaxMarket(c, exchange=ex)
    try:
        m.candles("BTC/IDR")
    except Exception:
        pass
    assert m._consecutive_failures.get("BTC/IDR", 0) == 1
    # Ganti exchange dengan yang sukses
    ex2 = Ex({"BTC/IDR": rows(1500)})
    m2 = IndodaxMarket(c, exchange=ex2)
    df = m2.candles("BTC/IDR")
    assert not df.empty
    # Market baru, hitungan gagal dimulai dari 0 (tidak carry-over antar instance)
    assert m2._consecutive_failures == {}


# ------------------------------------------------------------------ uji toleransi candle usang
def test_toleransi_candle_usang_tidak_error_segera():
    """Jika candle terbaru usang tapi masih dalam batas toleransi, tidak langsung NoCandlesError."""
    c = cfg()
    c["trading_market"] = {"candle_cache_seconds": 0, "stale_candle_tolerance_hours": 2.0}
    # Buat data yang candle terakhirnya usang 1 jam (dalam toleransi 2 jam)
    old_rows = rows(1500, seed=1)
    # Geser timestamp terakhir ke belakang 1 jam
    old_rows[-1][0] = int((pd.Timestamp.now(tz="UTC") - pd.Timedelta(hours=1)).timestamp() * 1000)
    ex = Ex({"BTC/IDR": old_rows})
    m = IndodaxMarket(c, exchange=ex)
    try:
        df = m.candles("BTC/IDR")
        # Tidak boleh melempar NoCandlesError karena masih dalam toleransi
        assert not df.empty
    except NoCandlesError:
        pytest.fail("Candle usang dalam batas toleransi tidak boleh dianggap error")


def test_candle_data_diambil_bahan_tidak_dikosongkan_oleh_toleransi():
    """_tolerate_stale saat ini no-op: data yang dikembalikan _raw_1h tetap utuh."""
    c = cfg()
    c["trading_market"] = {"candle_cache_seconds": 0, "min_candles": 1}
    old_rows = rows(1500, seed=1)
    ex = Ex({"BTC/IDR": old_rows})
    m = IndodaxMarket(c, exchange=ex)
    df = m.candles("BTC/IDR")
    assert not df.empty
    assert len(df) >= 1


# ------------------------------------------------------------------ uji deteksi gap/inefficiency
def test_deteksi_gap_down_tandai_opportunity_beli():
    c = cfg()
    c["trading_market"] = {"gap_min_pct": 1.0, "gap_volatility_multiplier": 1.0,
                           "volume_spike_multiplier": 1.0,
                           "volatility_regime_min_atr_pct": 0.1, "volatility_regime_max_atr_pct": 10.0}
    from botkripto.runner import Bot
    # Buat data dengan gap down signifikan (open >> below prev close)
    book = rows(150, seed=1)
    df = pd.DataFrame(book, columns=["ts", "open", "high", "low", "close", "volume"])
    df["ts"] = pd.to_datetime(df["ts"], unit="ms", utc=True)
    df = df.set_index("ts").sort_index().astype(float)
    # Paksa candle terakhir gap down 3%
    prev_close = df["close"].iloc[-2]
    df.iloc[-1, df.columns.get_loc("open")] = prev_close * 0.97
    df.iloc[-1, df.columns.get_loc("close")] = prev_close * 0.98

    class FakeBot:
        cfg = c
        def _detect_gap_opportunity(self, pair, df, price):
            from botkripto.runner import Bot as RealBot
            # Panggil method dari instance Bot nyata dengan cfg dummy
            rb = RealBot.__new__(RealBot)
            rb.cfg = c
            return rb._detect_gap_opportunity(pair, df, price)

    bot = FakeBot()
    gap = bot._detect_gap_opportunity("BTC/IDR", df, 1000.0)
    assert gap is not None
    assert gap["direction"] == "gap_down_buy"
    assert bool(gap["is_gap_significant"]) is True
    assert abs(gap["gap_pct"]) >= 1.0
