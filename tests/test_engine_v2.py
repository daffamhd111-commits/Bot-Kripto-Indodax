"""Integrasi mesin entri v2 di runner: pemindai -> pagar -> eksekusi, manajer posisi, bayangan A/B, parlemen."""
import json
import time

import pandas as pd
import pytest

from botkripto.ai import Verdict
from botkripto.broker import PaperBroker
from botkripto.risk import RiskManager
from botkripto.runner import Bot
from botkripto.store import Position, Store
from botkripto.strategies import StrategySignal
from helpers import cfg, synth


class FM:
    """Pasar tiruan. Candle selalu `df`; harga dapat digerakkan oleh tes."""

    def __init__(self, df, price):
        self.df, self.price = df, price
        self.depth_data = {"bid": price * 0.999, "ask": price * 1.001, "spread_pct": 0.2, "bid_depth_idr": 5e7,
                           "ask_depth_idr": 5e7, "levels": 10}

    def last_price(self, pair):
        return self.price

    def candles(self, pair):
        return self.df

    def depth(self, pair, levels=10):
        return self.depth_data


class Notif:
    enabled = False

    def __init__(self):
        self.msgs = []

    def send(self, text):
        self.msgs.append(text)

    def poll_messages(self, *a, **k):
        return []


class Panel:
    """Analis tiruan dengan parlemen: mengembalikan verdict yang ditentukan tes."""
    parliament = object()

    def __init__(self, allow=True, size=0.5, proposal=None, review=None):
        self.allow, self.size, self.proposal, self.review, self.calls = allow, size, proposal, review, 0

    def select_candidates(self, ranked, ctx):
        self.calls += 1
        out = {}
        for c in ranked:
            opinions = {"parliament": {
                "decision": "BUY" if self.allow else "HOLD",
                "forecast": {"arah": "NAIK", "layak_buy": bool(self.allow), "sumber": "parlemen"},
            }}
            if self.allow and self.proposal is not None:
                opinions["proposal"] = self.proposal(c)
            out[c["pair"]] = Verdict(self.allow, self.size if self.allow else 0.0, 0.7,
                                     "parlemen uji" if self.allow else "parlemen veto", [], opinions)
        return out

    def review_positions(self, infos, ctx=None):
        return self.review(infos) if self.review else {}

    def chat(self, *a):
        return "x"


def zero_cost(c):
    for key in list(c["fees"]):
        if key.endswith("_pct"):
            c["fees"][key] = 0.0
    return c


def sig_for(price, stop_pct=0.02, target_pct=0.06, name="tren"):
    return StrategySignal(name, "buy", price, price * (1 - stop_pct), stop_pct, 0.02, price * (1 + target_pct), "uji", {}, "tren_naik")


def make(monkeypatch, role="off", analyst=None, stop_pct=0.02, target_pct=0.06, tmp=None,
         max_open_positions=1, pairs=None, **kw):
    c = zero_cost(cfg())
    c["entry_engine"], c["pairs"] = "v2", pairs or ["BTC/IDR"]
    c["risk"]["max_open_positions"] = max_open_positions
    c["risk"]["min_edge_multiple"] = 0.0
    c["parliament"]["role"] = role
    if tmp is not None:
        c["heartbeat_path"] = str(tmp / "hb.json")
    df = synth(420, seed=3, drift=0.0015, vol=0.01, hours=4)
    price = float(df["close"].iloc[-1])
    market, store, notif = FM(df, price), Store(), Notif()
    t = (df.index[-1] + pd.Timedelta(hours=4)).timestamp() + 60
    clock = {"t": t}
    state = {"blocked": False}

    def candidates(f, ctx, cfg_, enabled=None, disabled=()):
        if "tren" in disabled or state["blocked"]:
            return []
        return [sig_for(market.price, stop_pct, target_pct)]

    monkeypatch.setattr("botkripto.scanner.candidates_for_regime", candidates)
    bot = Bot(c, store, market, PaperBroker(c), RiskManager(c, store), analyst or Panel(), notif,
              lambda: {"hard_flags": [], "headlines": []}, clock=lambda: clock["t"], **kw)
    return bot, store, market, notif, clock, price


def pos(store):
    rows = store.positions()
    return rows[0] if rows else None


def test_v2_runtime_loads_all_timeframes_for_scan(monkeypatch):
    bot, store, market, notif, clock, price = make(monkeypatch)
    one_hour = synth(100, seed=10, drift=0.001, vol=0.01, hours=1)
    daily = synth(60, seed=11, drift=0.001, vol=0.01, hours=24)
    market.frames = lambda pair: {"1h": one_hour, "main": market.df, "1d": daily}
    captured = {}

    def scan(frames, cfg, **kwargs):
        captured.update(frames)
        from botkripto.scanner import ScanResult
        return ScanResult()

    monkeypatch.setattr("botkripto.runner.scanner_mod.scan", scan)
    bot._entries_allowed = lambda *args: True
    now = clock["t"]
    bot._step_v2({"BTC/IDR": price}, ["BTC/IDR"], now, pd.Timestamp.fromtimestamp(now, tz="UTC").strftime("%Y-%m-%d"))

    assert set(captured["BTC/IDR"]) == {"1h", "main", "1d"}
    assert store.get("data_scan_summary")["ready"]["BTC/IDR"] == 420
    assert store.get("data_scan_summary")["timeframes"]["BTC/IDR"] == {"1h": 100, "main": 420, "1d": 60}


def test_v2_reports_no_candidate_without_starting_parliament(monkeypatch):
    panel = Panel()
    bot, store, market, notif, clock, price = make(monkeypatch, role="lead", analyst=panel)
    from botkripto.scanner import ScanResult

    monkeypatch.setattr("botkripto.runner.scanner_mod.scan",
                        lambda *args, **kwargs: ScanResult(rejections={"tidak_ada_setup_turun": 1}))
    bot.step()

    assert panel.calls == 0 and pos(store) is None
    assert any("Tidak ada kandidat yang dikirim ke Parlemen" in message for message in notif.msgs)


def test_v2_reports_parliament_hold_for_candidate(monkeypatch):
    bot, store, market, notif, clock, price = make(monkeypatch, role="lead", analyst=Panel(allow=False))
    candidate = {"pair": "BTC/IDR", "price": price, "df": market.df, "signal": sig_for(price),
                 "strategy": "tren", "metrics": {"score": 70}}

    bot._apply_verdicts([candidate], {"BTC/IDR": Verdict(False, 0, 0.7, "kuorum kurang", [])},
                        {}, mode="lead")

    assert pos(store) is None
    assert any("PARLEMEN HOLD BTC/IDR" in message and "kuorum kurang" in message for message in notif.msgs)


# ------------------------------------------------------------------ jalur entri aturan tetap
def test_rule_engine_enters_with_strategy_target_meta_and_minimum_sample_size(monkeypatch):
    bot, store, market, notif, clock, price = make(monkeypatch)
    bot.step()
    p = pos(store)
    assert p is not None and p.entry_price == pytest.approx(price)
    meta = store.get(f"posmeta:BTC/IDR")
    assert meta["strategy"] == "tren" and meta["target_1"] == pytest.approx(price * 1.06) and meta["tp_done"] is False
    # tanpa statistik: ukuran minimum -> risiko Rp3.000 / stop 2% = Rp150.000, bukan risiko penuh Rp10.000
    assert p.cost_idr == pytest.approx(150_000, rel=0.02)
    assert any("BELI BTC/IDR" in m and "[tren]" in m and "target" in m for m in notif.msgs)
    assert "ditolak" in store.get("scan_summary")["text"]
    assert "BTC/IDR" in bot.shadow.book_a.positions and store.get("shadow_ab") is not None


def test_rule_engine_can_open_multiple_pair_positions(monkeypatch):
    bot, store, market, notif, clock, price = make(
        monkeypatch, max_open_positions=3, pairs=["BTC/IDR", "ETH/IDR"])
    bot.step()

    positions = store.positions()
    assert {position.pair for position in positions} == {"BTC/IDR", "ETH/IDR"}
    total_exposure = sum(position.cost_idr for position in positions)
    assert total_exposure * (bot.cfg["risk"]["gap_tolerance_pct"] / 100 + bot.risk.cost["roundtrip"]) \
        <= bot.risk.hard_limit_idr() + 1e-6


def test_entry_rr_guard_binds_in_maybe_enter(monkeypatch):
    bot, store, market, notif, clock, price = make(monkeypatch)
    cand = {"pair": "BTC/IDR", "df": market.df, "price": price, "signal": sig_for(price, 0.02, 0.015), "strategy": "tren",
            "stats": None, "sample_ok": False}
    bot.maybe_enter("BTC/IDR", market.df, price, clock["t"], "d", sig=cand["signal"],
                    verdict=Verdict(True, 1.0, 1.0, "uji", []), cand=cand)
    assert pos(store) is None and any("rasio untung-rugi" in m for m in notif.msgs)


def test_entry_blocked_by_thin_order_book_and_by_pump_anomaly(monkeypatch):
    bot, store, market, notif, clock, price = make(monkeypatch)
    market.depth_data = {"spread_pct": 0.2, "bid_depth_idr": 1e5, "ask_depth_idr": 1e5, "levels": 10}   # < 10 x order
    bot.step()
    assert pos(store) is None and any("kedalaman" in m for m in notif.msgs)
    bot2, store2, market2, notif2, clock2, price2 = make(monkeypatch)
    market2.depth_data = {"spread_pct": 2.5, "bid_depth_idr": 1e3, "ask_depth_idr": 9e9, "levels": 10}
    bot2.cfg["risk"]["pump_block_score"] = 4          # spread melebar (+2) + order book timpang (+2)
    bot2.step()
    assert pos(store2) is None and any("anomali pompa" in m for m in notif2.msgs)


def test_gap_cap_limits_position_size_for_gap_tolerance(monkeypatch):
    bot, store, market, notif, clock, price = make(monkeypatch)
    bot.cfg["risk"]["gap_tolerance_pct"] = 5.0                      # gap 5% => ukuran maks ~ Rp40.000/0,05 = Rp800.000
    bot.cfg["risk"]["gap_tolerance_pct"] = 50.0                     # gap 50% => ukuran maks ~ Rp80.000 (> min order)
    bot.step()
    assert pos(store).cost_idr <= 40_000 / 0.5 + 1


# ------------------------------------------------------------------ manajemen posisi
def test_partial_take_profit_moves_stop_to_breakeven_and_journal_sums_parts(monkeypatch):
    bot, store, market, notif, clock, price = make(monkeypatch)
    bot.step()
    first = pos(store)
    market.price = price * 1.061                                    # menembus target_1
    bot.step()
    left = pos(store)
    assert left.qty == pytest.approx(first.qty * 0.5, rel=0.01) and left.cost_idr == pytest.approx(first.cost_idr * 0.5, rel=0.01)
    assert left.stop_price >= left.entry_price - 1e-6                 # stop impas
    assert store.get("posmeta:BTC/IDR")["tp_done"] is True
    sells = [t for t in store.trades() if t[3] == "sell"]
    assert len(sells) == 1 and sells[0][7] > 0                         # pnl parsial positif (biaya proporsional, bukan penuh)
    market.price = left.stop_price * 0.99                              # lalu jatuh melewati stop impas
    bot.step()
    assert pos(store) is None and store.get("posmeta:BTC/IDR") is None
    journal = store.decisions("journal")
    assert len(journal) == 1 and journal[0][3]["strategy"] == "tren"
    total = sum(t[7] for t in store.trades() if t[3] == "sell")
    assert journal[0][3]["pnl_idr"] == pytest.approx(total, abs=1.0) and total > 0


def test_trailing_stop_only_ever_rises(monkeypatch):
    bot, store, market, notif, clock, price = make(monkeypatch)
    bot.step()
    initial = pos(store).stop_price
    market.price = price * 1.03                                      # untung 1,5R
    bot.step()
    raised = pos(store).stop_price
    assert raised > initial and raised >= price - 1e-6
    market.price = price * 1.012                                     # turun tetapi masih di atas stop
    bot.step()
    assert pos(store).stop_price == pytest.approx(raised)           # stop tidak pernah turun


def test_time_stop_closes_stalled_position(monkeypatch):
    bot, store, market, notif, clock, price = make(monkeypatch)
    bot.step()
    clock["t"] += 13 * 4 * 3600
    market.price = price * 1.002
    bot.step()
    assert pos(store) is None
    assert any("time stop" in t[8] for t in store.trades() if t[3] == "sell")


def test_stop_loss_exit_records_strategy_in_journal(monkeypatch):
    bot, store, market, notif, clock, price = make(monkeypatch)
    bot.step()
    market.price = price * 0.97
    bot.step()
    assert pos(store) is None
    row = store.decisions("journal")[0][3]
    assert row["strategy"] == "tren" and row["pnl_idr"] < 0 and row["reason"] == "stop loss" and row["ret_pct"] < 0


def test_strategy_decay_disables_strategy_and_blocks_entries(monkeypatch):
    bot, store, market, notif, clock, price = make(monkeypatch)
    for i in range(12):
        store.log("BTC/IDR", "journal", {"ts": i, "strategy": "tren", "pnl_idr": -1000.0, "fee_idr": 0, "reason": "x", "ret_pct": -1.0, "r": -1})
    bot.step()
    assert pos(store) is None and any("dinonaktifkan otomatis" in m for m in notif.msgs)


def test_live_journal_statistics_feed_kelly_when_sample_is_sufficient(monkeypatch):
    bot, store, market, notif, clock, price = make(monkeypatch)
    for i in range(40):                                              # 40 trade: 60% menang +3%, 40% kalah -2% => ekspektasi positif
        win = i % 5 < 3
        store.log("BTC/IDR", "journal", {"ts": i, "strategy": "tren", "pnl_idr": 3000.0 if win else -2000.0, "fee_idr": 0,
                                         "reason": "x", "ret_pct": 3.0 if win else -2.0, "r": 1.5 if win else -1})
    stats = bot._stats_fn("tren")
    assert stats["n"] == 40 and stats["expectancy"] > 0 and not stats["weak"]
    bot.step()
    p = pos(store)
    assert p is not None and 150_000 < p.cost_idr <= 200_000 + 1    # bukan ukuran minimum lagi; batas gap 20% (Rp200.000) mengikat


# ------------------------------------------------------------------ bayangan A/B dan parlemen
def test_shadow_role_executes_rules_and_records_parliament_in_book_b(monkeypatch):
    panel = Panel(allow=True, size=0.5)
    bot, store, market, notif, clock, price = make(monkeypatch, role="shadow", analyst=panel)
    bot.step()
    assert panel.calls == 1 and pos(store) is not None                # aturan tetap yang mengeksekusi
    assert "BTC/IDR" in bot.shadow.book_a.positions and "BTC/IDR" in bot.shadow.book_b.positions
    assert bot.shadow.book_b.positions["BTC/IDR"]["cost"] < bot.shadow.book_a.positions["BTC/IDR"]["cost"]   # B memakai pengali 0,5


def test_shadow_role_veto_is_audited_and_book_b_stays_flat(monkeypatch):
    bot, store, market, notif, clock, price = make(monkeypatch, role="shadow", analyst=Panel(allow=False))
    bot.step()
    assert pos(store) is not None and not bot.shadow.book_b.positions
    assert store.decisions("veto_audit") and bot.shadow.b.guard_rejections == 1


def test_shadow_daily_session_cap(monkeypatch):
    panel = Panel()
    bot, store, market, notif, clock, price = make(monkeypatch, role="shadow", analyst=panel)
    bot.cfg["parliament"]["shadow_daily_sessions"] = 0
    bot.step()
    assert panel.calls == 0 and pos(store) is not None


def test_lead_daily_session_cap_fails_closed(monkeypatch):
    panel = Panel()
    bot, store, market, notif, clock, price = make(monkeypatch, role="lead", analyst=panel)
    bot.cfg["parliament"]["shadow_daily_sessions"] = 0
    bot.step()
    assert panel.calls == 0 and pos(store) is None
    assert any("batas" in message for message in notif.msgs)


def test_off_role_never_calls_the_parliament(monkeypatch):
    panel = Panel()
    bot, store, market, notif, clock, price = make(monkeypatch, role="off", analyst=panel)
    bot.step()
    assert panel.calls == 0 and pos(store) is not None


def test_live_v2_blocks_entries_without_approved_shadow_evidence(monkeypatch):
    panel = Panel()
    bot, store, market, notif, clock, price = make(monkeypatch, role="lead", analyst=panel)
    bot.cfg["mode"] = "live"                                         # hanya simulasi gate; broker tetap tiruan
    bot.step()
    assert pos(store) is None and panel.calls == 0
    assert any("bukti bayangan A/B" in message for message in notif.msgs)


def test_lead_role_waits_for_limit_then_executes_with_ttl(monkeypatch):
    prop = lambda c: {"harga_limit": c["price"] * 0.999, "ttl_menit": 30, "target_1": None}
    bot, store, market, notif, clock, price = make(monkeypatch, role="lead", analyst=Panel(size=0.5, proposal=prop))
    bot.step()
    assert pos(store) is None and "BTC/IDR" in bot._intents           # harga masih di atas limit: menunggu
    market.price = price * 0.998                                       # turun ke limit
    clock["t"] += 120
    bot.step()
    p = pos(store)
    assert p is not None and "BTC/IDR" not in bot._intents
    assert p.cost_idr == pytest.approx(75_000, rel=0.03)               # pengali 0,5 dari ukuran minimum Rp150.000 (batas dulu, lalu pengali)
    assert any("PARLEMEN BUY BTC/IDR" in message and "belum berarti order" in message
               for message in notif.msgs)
    assert any("BELI BTC/IDR" in message for message in notif.msgs)


def test_lead_role_rejects_limit_outside_band_instead_of_clipping(monkeypatch):
    prop = lambda c: {"harga_limit": c["price"] * 0.90, "ttl_menit": 30, "target_1": None}
    bot, store, market, notif, clock, price = make(monkeypatch, role="lead", analyst=Panel(proposal=prop))
    bot.step()
    assert not bot._intents and pos(store) is None and any("TOLAK usulan parlemen" in m for m in notif.msgs)


def test_lead_role_ttl_expiry_and_price_drift_cancel_the_intent(monkeypatch):
    prop = lambda c: {"harga_limit": c["price"] * 0.999, "ttl_menit": 30, "target_1": None}
    bot, store, market, notif, clock, price = make(monkeypatch, role="lead", analyst=Panel(proposal=prop))
    bot.step()
    clock["t"] += 31 * 60
    bot.step()
    assert not bot._intents and any("kedaluwarsa" in m for m in notif.msgs)
    bot2, store2, market2, notif2, clock2, price2 = make(monkeypatch, role="lead", analyst=Panel(proposal=prop))
    bot2.step()
    market2.price = price2 * 0.95                                      # jatuh > 2%: batalkan, jangan tangkap pisau jatuh
    clock2["t"] += 60
    bot2.step()
    assert not bot2._intents and pos(store2) is None and any("dibatalkan" in m for m in notif2.msgs)


def test_lead_role_uses_smallest_target(monkeypatch):
    prop = lambda c: {"harga_limit": None, "ttl_menit": 30, "target_1": c["price"] * 1.04}
    bot, store, market, notif, clock, price = make(monkeypatch, role="lead", analyst=Panel(proposal=prop))
    bot.step()
    assert store.get("posmeta:BTC/IDR")["target_1"] == pytest.approx(price * 1.04)


def test_lead_parliament_review_tightens_stop_and_sells_early(monkeypatch):
    def review(kind):
        return lambda infos: {i["pair"]: kind(i) for i in infos}

    bot, store, market, notif, clock, price = make(monkeypatch, role="lead", analyst=Panel(allow=False))
    store.open_position(Position("BTC/IDR", 0.0001, price, price * 0.97, price * 0.0001, clock["t"] - 100))
    market.price = price * 1.02
    bot.analyst.review = review(lambda i: {"aksi": "KETATKAN_STOP", "stop_baru": i["entry"] * 1.005, "ditolak": [], "suara_jual": 0})
    bot.step()
    assert pos(store).stop_price == pytest.approx(price * 1.005)
    store.set("last_candle:BTC/IDR", None)
    bot.analyst.review = review(lambda i: {"aksi": "KETATKAN_STOP", "stop_baru": i["entry"] * 0.90, "ditolak": [], "suara_jual": 0})
    bot.step()
    assert pos(store).stop_price == pytest.approx(price * 1.005)         # usulan menurunkan stop DITOLAK
    store.set("last_candle:BTC/IDR", None)
    bot.analyst.review = review(lambda i: {"aksi": "JUAL_DINI", "stop_baru": None, "ditolak": [], "suara_jual": 2})
    bot.step()
    assert pos(store) is None and any("jual dini" in t[8] for t in store.trades() if t[3] == "sell")


def test_async_panel_result_is_applied_with_its_mode(monkeypatch):
    panel = Panel()
    bot, store, market, notif, clock, price = make(monkeypatch, role="shadow", analyst=panel, panel_async=True)
    bot.step()
    assert pos(store) is not None                                      # aturan tetap tidak menunggu parlemen
    assert bot._panel_job is not None and not bot.shadow.book_b.positions
    bot._panel_job["future"].result(timeout=5)
    bot._collect_panel()
    assert "BTC/IDR" in bot.shadow.book_b.positions


# ------------------------------------------------------------------ persistensi & operasi
def test_shadow_state_and_position_meta_survive_restart(monkeypatch):
    bot, store, market, notif, clock, price = make(monkeypatch)
    bot.step()
    bot2 = Bot(bot.cfg, store, market, PaperBroker(bot.cfg), RiskManager(bot.cfg, store), Panel(), Notif(),
               lambda: {"hard_flags": []}, clock=lambda: clock["t"])
    assert "BTC/IDR" in bot2.shadow.book_a.positions and bot2._meta("BTC/IDR")["strategy"] == "tren"


def test_heartbeat_file_is_written_each_step(monkeypatch, tmp_path):
    bot, store, market, notif, clock, price = make(monkeypatch, tmp=tmp_path)
    bot.step()
    data = json.loads((tmp_path / "hb.json").read_text())
    assert data["loops"] == 1 and data["halted"] is False and data["mode"] == bot.cfg["mode"]


def test_entry_blackout_and_throttle_still_gate_the_v2_engine(monkeypatch):
    bot, store, market, notif, clock, price = make(monkeypatch)
    bot.cfg["events"] = [{"nama": "FOMC", "waktu_utc": pd.Timestamp(clock["t"] + 3600, unit="s", tz="UTC").isoformat()}]
    bot.step()
    assert pos(store) is None and any("Entri baru ditahan" in m for m in notif.msgs)


def test_one_candle_is_scanned_once(monkeypatch):
    panel = Panel()
    bot, store, market, notif, clock, price = make(monkeypatch, role="shadow", analyst=panel)
    bot.step()
    bot.step()
    assert panel.calls == 1                                            # candle yang sama tidak dipindai/disidangkan ulang
