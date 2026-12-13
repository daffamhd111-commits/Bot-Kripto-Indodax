"""Arsitektur v2: guard.py (pagar keras), proposal.py (skema & penggabungan), dan pemasangannya di runner/risk."""
import json
import random
import threading
import time
from concurrent.futures import Future

import pandas as pd
import pytest

from botkripto import guard, proposal
from botkripto.ai import Verdict
from botkripto.broker import PaperBroker
from botkripto.proposal import ProposalError, Review
from botkripto.risk import RiskManager
from botkripto.runner import Bot
from botkripto.signals import Signal
from botkripto.store import Position, Store
from helpers import cfg

R = {"entry_band_below_pct": 2.0, "entry_band_above_pct": 0.3, "order_ttl_max_min": 60, "min_rr_entry": 1.8,
     "min_rr_add": 3.0, "min_sample_trades": 30, "min_sample_risk_idr": 3000, "kelly_fraction": 0.25, "corr_threshold": 0.8}


# ------------------------------------------------------------------ guard: band, ttl, stop
def test_price_outside_band_is_rejected_not_clipped():
    assert guard.check_price_band(100.0, 100.0, R).ok
    assert guard.check_price_band(100.3, 100.0, R).ok and guard.check_price_band(98.0, 100.0, R).ok
    high = guard.check_price_band(100.31, 100.0, R)
    low = guard.check_price_band(97.9, 100.0, R)
    assert not high.ok and "tidak mengejar" in high.reasons[0] and not low.ok
    assert not guard.check_price_band(float("nan"), 100.0, R).ok and not guard.check_price_band(-1, 100.0, R).ok


def test_ttl_limit():
    assert guard.check_ttl(60, R).ok and not guard.check_ttl(61, R).ok and not guard.check_ttl(0, R).ok


def test_new_stop_is_mandatory_and_below_entry():
    assert guard.check_stop_new(100.0, 97.0).ok
    assert not guard.check_stop_new(100.0, 0).ok and not guard.check_stop_new(100.0, 100.0).ok


def test_ai_may_only_raise_the_stop():
    assert guard.check_stop_tighten(98.0, 97.0, 105.0).ok
    assert not guard.check_stop_tighten(96.0, 97.0, 105.0).ok       # menurunkan stop: ditolak
    assert not guard.check_stop_tighten(97.0, 97.0, 105.0).ok       # sama: bukan mengetatkan
    assert not guard.check_stop_tighten(106.0, 97.0, 105.0).ok      # di atas harga: tidak valid


# ------------------------------------------------------------------ guard: asimetri & ukuran
def test_reward_risk_is_net_of_costs_and_computed_in_python():
    rr = guard.reward_risk(100.0, 97.0, 106.0, 0.01)
    assert rr == pytest.approx((0.06 - 0.01) / (0.03 + 0.01))
    assert guard.reward_risk(100.0, 101.0, 106.0, 0.01) is None and guard.reward_risk(100.0, 97.0, 99.0, 0.01) is None
    assert guard.reward_risk(100.0, 97.0, 100.5, 0.01) == 0.0       # untung habis dimakan biaya
    assert not guard.check_rr(1.79, "entry", R).ok and guard.check_rr(1.8, "entry", R).ok
    assert not guard.check_rr(2.9, "add", R).ok and guard.check_rr(3.0, "add", R).ok and not guard.check_rr(None, "entry", R).ok


def test_kelly_and_expectancy():
    assert guard.kelly_fraction(0.5, 2.0, 1.0) == pytest.approx(0.25)
    assert guard.kelly_fraction(0.3, 1.0, 1.0) == 0.0 and guard.kelly_fraction(0, 1, 1) == 0.0
    assert guard.expectancy(0.5, 2.0, 1.0) == pytest.approx(0.5)


def test_risk_per_trade_is_min_of_profile_kelly_and_remaining_budget():
    good = {"n": 100, "win_rate": 0.5, "avg_win": 2.0, "avg_loss": 1.0}
    assert guard.risk_per_trade(15000, good, 1_000_000, 40000, R) == 15000                 # profil membatasi
    assert guard.risk_per_trade(15000, good, 1_000_000, 9000, R) == 9000                   # sisa anggaran membatasi
    assert guard.risk_per_trade(15000, good, 20_000, 40000, R) == pytest.approx(0.25 * 0.25 * 20_000)  # 25% Kelly
    assert guard.risk_per_trade(15000, {**good, "win_rate": 0.3, "avg_win": 1.0}, 1e6, 40000, R) == 0.0  # ekspektasi <= 0
    assert guard.risk_per_trade(15000, {**good, "n": 5}, 1e6, 40000, R) == 3000            # sampel kurang: ukuran minimum
    assert guard.risk_per_trade(15000, None, 1e6, 40000, R) == 3000 and guard.risk_per_trade(15000, good, 1e6, -5, R) == 0


def test_position_amount_and_ai_multiplier_can_only_shrink():
    assert guard.position_amount(10000, 0.03, 0.01) == pytest.approx(250_000)
    assert guard.position_amount(10000, 0, 0.01) == 0
    assert guard.apply_ai_multiplier(250_000, 0.5) == 125_000
    assert guard.apply_ai_multiplier(250_000, 1.5) == 0 and guard.apply_ai_multiplier(250_000, 0) == 0   # ditolak, bukan dipotong ke 1
    assert guard.apply_ai_multiplier(250_000, float("nan")) == 0


def test_total_open_risk_must_fit_remaining_budget():
    positions = [Position("BTC/IDR", 1.0, 100.0, 90.0, 100.0, 0), Position("ETH/IDR", 2.0, 50.0, 45.0, 100.0, 0)]
    assert guard.open_risk(positions) == 20.0
    assert guard.check_open_risk(10.0, 20.0, 30.0).ok and not guard.check_open_risk(10.1, 20.0, 30.0).ok
    assert not guard.check_open_risk(1.0, 0.0, -5.0).ok


def test_portfolio_heat_counts_correlated_positions_as_one_risk():
    corr = {("BTC/IDR", "ETH/IDR"): 0.92, ("BTC/IDR", "XYZ/IDR"): 0.1}
    assert not guard.check_portfolio_heat("ETH/IDR", 9000, {"BTC/IDR": 9000}, corr, 15000, R).ok
    assert guard.check_portfolio_heat("XYZ/IDR", 9000, {"BTC/IDR": 9000}, corr, 15000, R).ok
    assert not guard.check_portfolio_heat("DOGE/IDR", 9000, {"BTC/IDR": 9000}, {}, 15000, R).ok   # korelasi tak diketahui = konservatif


def test_pair_correlation():
    rng = random.Random(1)
    a = [rng.gauss(0, 1) for _ in range(100)]
    assert guard.pair_correlation([1.0] * 50, [2.0] * 50) == 1.0           # varians nol -> konservatif
    assert guard.pair_correlation(a, a) == pytest.approx(1.0) and guard.pair_correlation(a, [-x for x in a]) == pytest.approx(-1.0)
    assert guard.pair_correlation(a[:5], a[:5]) == 1.0                    # data kurang -> konservatif


def test_event_blackout_window_and_bad_config():
    now = 1_000_000.0
    iso = lambda ts: pd.Timestamp(ts, unit="s", tz="UTC").isoformat().replace("+00:00", "Z")
    events = [{"nama": "FOMC", "waktu_utc": iso(now + 3 * 3600)}]
    assert not guard.check_event_blackout(now, events, 6).ok and guard.check_event_blackout(now, events, 2).ok
    assert guard.check_event_blackout(now + 4 * 3600, events, 6).ok     # peristiwa sudah lewat
    assert not guard.check_event_blackout(now, [{"nama": "rusak", "waktu_utc": "bukan tanggal"}], 6).ok
    assert guard.check_event_blackout(now, [], 6).ok and guard.check_event_blackout(now, None, 6).ok


def test_quorum_and_vendor_diversity():
    assert not guard.check_quorum(2, 3).ok and guard.check_quorum(3, 3).ok
    assert not guard.check_vendor_diversity(["google", "google"], live=True).ok
    assert guard.check_vendor_diversity(["google", "google"], live=False).ok
    assert guard.check_vendor_diversity(["google", "openai"], live=True).ok


# ------------------------------------------------------------------ profil & pelambat
def test_profiles_default_to_conservative_and_apply_to_risk():
    c = cfg()
    assert c["profil_aktif"] == "konservatif" and c["profil"]["agresif"]["risiko_per_trade_idr"] == 15000
    c["profil_aktif"] = "sangat_agresif"
    guard.apply_profile(c)
    assert (c["risk"]["risk_per_trade_idr"], c["risk"]["max_open_positions"]) == (20000, 3)


def test_throttle_steps_down_one_level_after_half_the_budget_and_never_up():
    c = cfg()
    c["profil_aktif"] = "sangat_agresif"
    hard = c["risk"]["max_total_loss_idr"] * c["risk"]["hard_stop_buffer"]
    assert guard.throttle(c, 0.4 * hard, [], 0)["profile"] == "sangat_agresif"
    assert guard.throttle(c, 0.6 * hard, [], 0)["profile"] == "agresif"
    c["profil_aktif"] = "konservatif"
    assert guard.throttle(c, 0.9 * hard, [], 0)["profile"] == "konservatif"


def test_throttle_pauses_after_two_consecutive_losses_then_resumes():
    c = cfg()
    sells = [(100.0, 5000.0), (200.0, -3000.0), (300.0, -2000.0)]
    assert guard.losing_streak(p for _, p in sells) == 2
    assert guard.throttle(c, 0, sells, 300 + 3600)["paused"]
    assert not guard.throttle(c, 0, sells, 300 + 9 * 3600)["paused"]      # jeda 8 jam lewat
    assert not guard.throttle(c, 0, [(1.0, -1.0), (2.0, 5.0)], 3)["paused"]  # untung memutus rangkaian


# ------------------------------------------------------------------ proposal: skema
def prop(**over):
    base = {"aksi": "BUY", "strategi": "tren", "pair": "BTC/IDR", "harga_limit": 100.0, "ttl_menit": 60,
            "pengali_ukuran": 0.8, "target_1": 110.0, "keyakinan": 0.7, "alasan": "tren naik", "keberatan_terkuat": "spread"}
    return {**base, **over}


def test_valid_proposal_parses_with_scratchpad():
    text = "<critical_scratchpad>mikir</critical_scratchpad>" + json.dumps(prop())
    p = proposal.parse_proposal(text)
    assert (p.aksi, p.pair, p.pengali_ukuran) == ("BUY", "BTC/IDR", 0.8)


@pytest.mark.parametrize("bad", [
    {"strategi": "martingale"}, {"pair": "BTC/USDT"}, {"pengali_ukuran": 1.2}, {"pengali_ukuran": 0}, {"harga_limit": -1},
    {"harga_limit": "100"}, {"keyakinan": 1.5}, {"aksi": "SELL"}, {"ttl_menit": float("nan")}])
def test_out_of_schema_proposal_is_error(bad):
    with pytest.raises(ProposalError):
        proposal.parse_proposal(prop(**bad))


def test_extra_or_missing_keys_and_truncated_output_are_errors():
    with pytest.raises(ProposalError, match="skema"):
        proposal.parse_proposal({**prop(), "leverage": 5})
    broken = prop()
    del broken["target_1"]
    with pytest.raises(ProposalError, match="skema"):
        proposal.parse_proposal(broken)
    with pytest.raises(ProposalError, match="tidak tertutup"):
        proposal.parse_proposal("<critical_scratchpad>terpotong " + json.dumps(prop()))
    with pytest.raises(ProposalError):
        proposal.parse_proposal(json.dumps(prop())[:-20])


def test_hold_proposal_is_valid_without_numbers():
    hold = proposal.parse_proposal(prop(aksi="HOLD", strategi="", pair="", harga_limit=0, ttl_menit=0, pengali_ukuran=0, target_1=0))
    assert hold.aksi == "HOLD"


def test_merge_uses_lowest_price_and_smallest_everything_else():
    a = proposal.parse_proposal(prop(harga_limit=100, pengali_ukuran=0.8, target_1=110, ttl_menit=60))
    b = proposal.parse_proposal(prop(harga_limit=99.5, pengali_ukuran=0.5, target_1=108, ttl_menit=30))
    c = proposal.parse_proposal(prop(harga_limit=100.2, pengali_ukuran=0.9, target_1=112, ttl_menit=45))
    merged, _ = proposal.merge([a, b, c])
    assert (merged.harga_limit, merged.pengali_ukuran, merged.target_1, merged.ttl_menit) == (99.5, 0.5, 108, 30)


def test_merge_any_disagreement_is_hold():
    buy = proposal.parse_proposal(prop())
    hold = proposal.parse_proposal(prop(aksi="HOLD", strategi="", pair="", harga_limit=0, ttl_menit=0, pengali_ukuran=0, target_1=0))
    other_pair = proposal.parse_proposal(prop(pair="ETH/IDR"))
    other_strategy = proposal.parse_proposal(prop(strategi="pullback"))
    for group in ([buy, hold, buy], [buy, other_pair, buy], [buy, other_strategy, buy], []):
        assert proposal.merge(group)[0].aksi == "HOLD"


# ------------------------------------------------------------------ proposal: tinjauan posisi
def rev(action, stop=None):
    return Review(action, stop, "x")


def test_tighten_stop_needs_one_vote_and_only_raises():
    out = proposal.tally_review([rev("TAHAN"), rev("KETATKAN_STOP", 98.0), rev("TAHAN")], 97.0, 105.0)
    assert out["aksi"] == "KETATKAN_STOP" and out["stop_baru"] == 98.0
    out = proposal.tally_review([rev("KETATKAN_STOP", 98.0), rev("KETATKAN_STOP", 100.0), rev("TAHAN")], 97.0, 105.0)
    assert out["stop_baru"] == 100.0                                       # stop paling ketat yang valid


def test_review_that_lowers_stop_is_rejected_not_applied():
    out = proposal.tally_review([rev("KETATKAN_STOP", 95.0), rev("TAHAN"), rev("TAHAN")], 97.0, 105.0)
    assert out["aksi"] == "TAHAN" and out["stop_baru"] is None and out["ditolak"]


def test_early_sell_needs_two_of_three_votes():
    assert proposal.tally_review([rev("JUAL_DINI"), rev("TAHAN"), rev("TAHAN")], 97.0, 105.0)["aksi"] == "TAHAN"
    assert proposal.tally_review([rev("JUAL_DINI"), rev("JUAL_DINI"), rev("TAHAN")], 97.0, 105.0)["aksi"] == "JUAL_DINI"
    assert proposal.tally_review([rev("JUAL_DINI"), rev("JUAL_DINI"), rev("KETATKAN_STOP", 99.0)], 97.0, 105.0)["aksi"] == "JUAL_DINI"


def test_review_parsing_is_strict():
    ok = proposal.parse_review('{"aksi_posisi":"KETATKAN_STOP","stop_baru":99.5,"alasan":"momentum melemah"}')
    assert ok.stop_baru == 99.5
    for bad in ('{"aksi_posisi":"KETATKAN_STOP","stop_baru":null,"alasan":"x"}', '{"aksi_posisi":"TAHAN","stop_baru":95,"alasan":"x"}',
                '{"aksi_posisi":"TURUNKAN_STOP","stop_baru":null,"alasan":"x"}', '{"aksi_posisi":"TAHAN","alasan":"x"}'):
        with pytest.raises(ProposalError):
            proposal.parse_review(bad)


# ------------------------------------------------------------------ RiskManager: risiko terbuka dikurangi dari sisa anggaran
def test_total_open_risk_never_exceeds_remaining_budget_random_seeds():
    c = cfg()
    c["profil_aktif"] = "sangat_agresif"
    guard.apply_profile(c)
    c["risk"]["min_edge_multiple"] = 0.0
    c["risk"]["min_order_idr"] = 1.0
    c["risk"]["max_exposure_pct"] = 1.0
    for seed in range(300):
        rng = random.Random(seed)
        store = Store()
        rm = RiskManager(c, store)
        for i in range(rng.randint(0, 3)):
            entry = rng.uniform(1_000, 1_000_000)
            stop = entry * rng.uniform(0.9, 0.99)
            store.open_position(Position(f"P{i}/IDR", rng.uniform(0.0001, 0.2), entry, stop, rng.uniform(5_000, 200_000), 0))
        store.add_trade(1, "d", "X/IDR", "sell", 1, 1, 0, -rng.uniform(0, 30_000), "t")
        sig = Signal("buy", 100.0, 100.0 * (1 - 0.03), 0.03, 0.03, "t", {})
        dec = rm.size_entry(sig, 1e9, len(store.positions()), 0.0, "d", 100.0, 1.0, 1.0, [])
        if dec.approved:
            committed = guard.open_risk(store.positions())
            new_risk = dec.idr_amount * sig.stop_pct
            assert committed + new_risk <= rm.hard_limit_idr() - rm.loss_so_far(0.0) + 1e-6, f"seed {seed}"
            exposure = sum(p.cost_idr for p in store.positions()) + dec.idr_amount
            gap_loss = exposure * (c["risk"]["gap_tolerance_pct"] / 100 + rm.cost["roundtrip"])
            assert gap_loss <= rm.hard_limit_idr() - rm.loss_so_far(0.0) + 1e-6, f"gap seed {seed}"


# ------------------------------------------------------------------ runner
from test_bot import Market, Notif, uptrend_df   # noqa: E402


def build(panel, **kw):
    c = cfg()
    c["risk"]["min_edge_multiple"] = 1.0
    c.update(kw.pop("config", {}))
    df = uptrend_df()
    store, n = Store(), Notif()
    price = float(df["close"].iloc[-1])
    market = Market(df, price)
    t = (df.index[-1] + pd.Timedelta(hours=4)).timestamp() + 60
    bot = Bot(c, store, market, PaperBroker(c), RiskManager(c, store), panel, n, lambda: {"hard_flags": [], "headlines": []},
              clock=lambda: t, **kw)
    return bot, store, n, market, price, t


class Allow:
    def __init__(self, gate=None, move=0.0, market=None, price=0.0):
        self.gate, self.move, self.market, self.price, self.calls = gate, move, market, price, 0

    def select_candidates(self, ranked, ctx):
        self.calls += 1
        if self.gate is not None:
            self.gate.wait(5)
        if self.market is not None:
            self.market.price = self.price * (1 + self.move)
        return {r["pair"]: Verdict(True, 1.0, 0.5, "ok", []) for r in ranked}

    def chat(self, *a):
        return "x"


def test_price_moved_up_beyond_band_during_debate_cancels_entry():
    panel = Allow()
    bot, store, n, market, price, _ = build(panel)
    panel.market, panel.price, panel.move = market, price, 0.01          # +1% > band +0,3%
    bot.step()
    assert not store.positions() and any("harga berubah setelah panel AI" in m and "tidak mengejar" in m for m in n.msgs)


def test_small_price_move_within_band_still_enters():
    panel = Allow()
    bot, store, n, market, price, _ = build(panel)
    panel.market, panel.price, panel.move = market, price, 0.001
    bot.step()
    assert store.positions()


def test_event_blackout_blocks_entries_before_any_ai_call():
    panel = Allow()
    bot, store, n, market, price, t = build(panel)
    bot.cfg["events"] = [{"nama": "FOMC", "waktu_utc": pd.Timestamp(t + 2 * 3600, unit="s", tz="UTC").isoformat()}]
    bot.step()
    assert panel.calls == 0 and not store.positions() and any("Entri baru ditahan" in m and "FOMC" in m for m in n.msgs)


def test_two_consecutive_losses_pause_new_entries():
    panel = Allow()
    bot, store, n, market, price, t = build(panel)
    store.add_trade(t - 7200, "d", "BTC/IDR", "sell", 1, 1, 0, -4000.0, "stop")
    store.add_trade(t - 3600, "d", "ETH/IDR", "sell", 1, 1, 0, -3000.0, "stop")
    bot.step()
    assert panel.calls == 0 and not store.positions() and any("2 rugi beruntun" in m for m in n.msgs)


def test_throttle_steps_risk_down_from_aggressive_profile_but_never_above_base():
    panel = Allow()
    c = cfg()
    c["profil_aktif"] = "sangat_agresif"
    guard.apply_profile(c)
    bot, store, n, market, price, t = build(panel, config={"profil_aktif": "sangat_agresif", "risk": {**c["risk"], "min_edge_multiple": 1.0}})
    store.add_trade(t - 99999, "d", "X/IDR", "sell", 1, 1, 0, -25_000.0, "rugi besar")   # > 50% dari batas keras Rp40.000
    bot.step()
    assert bot.cfg["risk"]["risk_per_trade_idr"] == 15000 and bot.cfg["risk"]["max_open_positions"] == 2


def test_async_panel_does_not_block_step_and_result_is_applied_later():
    gate = threading.Event()
    panel = Allow(gate=gate)
    bot, store, n, market, price, _ = build(panel, panel_async=True)
    start = time.monotonic()
    bot.step()
    assert time.monotonic() - start < 1.0 and bot._panel_job is not None and not store.positions()
    gate.set()
    bot._panel_job["future"].result(timeout=5)
    bot._collect_panel()
    assert store.positions() and bot._panel_job is None


def test_stop_loss_keeps_running_while_panel_call_hangs():
    """Butir penerimaan: stop tetap berjalan saat panggilan parlemen menggantung."""
    bot, store, n, market, price, t = build(Allow(), panel_async=True)
    stop = price * 0.97
    store.open_position(Position("BTC/IDR", 0.001, price, stop, price * 0.001, t - 100))
    bot._panel_job = {"future": Future(), "ranked": [], "ctx": {}, "started": time.monotonic()}   # tidak pernah selesai
    market.price = stop * 0.999
    start = time.monotonic()
    bot.step()
    assert time.monotonic() - start < 1.0 and store.positions() == []     # stop kena tanpa menunggu panel
    assert bot._panel_job is not None


def test_hung_panel_is_abandoned_after_timeout_and_entries_cancelled():
    bot, store, n, market, price, t = build(Allow(), panel_async=True)
    bot.cfg["ai"]["stage_timeout_seconds"] = 0
    bot._panel_job = {"future": Future(), "ranked": [], "ctx": {}, "started": time.monotonic() - 5}
    bot._collect_panel()
    assert bot._panel_job is None and any("melewati batas waktu" in m for m in n.msgs)


# ------------------------------------------------------------------ parlemen: konstitusi & informasi per fraksi
def test_constitution_and_faction_views_in_trade_prompts():
    from test_parliament import analyst_with, candidate, voter
    a = analyst_with({"claude": ("anthropic", voter("BUY")), "kimi": ("moonshot", voter("BUY")),
                      "deepseek": ("deepseek", voter("BUY"))})
    a.select_candidates([candidate()], {"headlines": [{"title": "berita"}], "risk_budget": {"remaining_to_hard_stop_idr": 1}})
    prompts = {n: a.parliament.providers[n].calls[0] for n in ("claude", "kimi", "deepseek")}
    makro, kuant, oposisi = prompts["claude"]["prompt"], prompts["kimi"]["prompt"], prompts["deepseek"]["prompt"]
    assert "harga_sekarang" not in makro and "rasio_untung_rugi" not in makro and "kandidat_tanpa_harga" in makro   # tanpa angka harga
    assert "berita" in makro and "berita" not in kuant                                                               # kuantitatif tanpa narasi
    assert "harga_sekarang" in kuant and "harga_sekarang" in oposisi and "berita" in oposisi
    for call in prompts.values():
        assert "KONSTITUSI PARLEMEN KEPUTUSAN KRIPTO" in call["system"] and "Tidak ada jaminan untung" in call["system"]
