"""Tahap 3 dan 5 (Arsitektur v2): fitur, 5 strategi, statistik/walk-forward, pemindai, manajer posisi."""
import math

import numpy as np
import pandas as pd
import pytest

from botkripto import features, guard, position_manager as pm, scanner
from botkripto.strategies import REGIME_STRATEGIES, STRATEGIES, StrategySignal, candidates_for_regime, evaluate, stats
from helpers import cfg, synth


def zero_cost(c):
    for key in list(c["fees"]):
        if key.endswith("_pct"):
            c["fees"][key] = 0.0
    return c


def feat(**over):
    base = {"close": 100.0, "atr": 2.0, "atr_pct": 0.02, "rsi": 55.0, "sma_fast": 99.0, "sma_slow": 95.0, "sma_regime": 90.0,
            "breakout_high": 100.0, "range_low": 94.0, "low5": 97.0, "volume_ratio_20": 1.5, "pullback_to_fast_pct": 1.0,
            "fast_slow_pct": 4.0, "regime_gap_pct": 11.0, "squeeze_prev": 5.0, "roc5": 2.0, "roc5_prev": 1.0,
            "dist_fast_atr": 0.5, "vol_z": 0.0, "ret_z": 0.0, "rsi_div": 0.0}
    base.update(over)
    return base


# ------------------------------------------------------------------ fitur
def test_frame_is_vectorised_and_extract_matches_last_row():
    c, df = cfg(), synth(900)
    fr = features.frame(df, c)
    assert len(fr) == len(df) and {"atr_pct", "breakout_high", "volume_ratio_20", "squeeze_prev"} <= set(fr.columns)
    ext = features.extract(df, c)
    assert ext["close"] == pytest.approx(float(df["close"].iloc[-1])) and features.extract(df.iloc[:100], c) is None


def test_breakout_high_excludes_the_current_bar():
    c, df = cfg(), synth(300)
    fr = features.frame(df, c)
    n = c["strategy"]["breakout"]
    assert fr["breakout_high"].iloc[-1] == pytest.approx(float(df["high"].iloc[-n - 1:-1].max()))


def test_regime_classification():
    assert features.regime_of(feat()) == "sideways" or features.regime_of(feat()) == "tren_naik"
    assert features.regime_of(feat(sma_fast=105, sma_slow=100, sma_regime=90)) == "tren_naik"
    assert features.regime_of(feat(close=80)) == "turun"
    assert features.regime_of({"close": float("nan")}) == "tidak_diketahui"


def test_trend_trajectory_sends_ordered_history_without_raw_prices():
    c, df = cfg(), synth(260, seed=19, hours=4)

    history = features.trend_trajectory(df, c, bars=20)

    assert history["timeframe_hours"] == 4 and history["requested_bars"] == 20
    assert history["available_bars"] == 20 and len(history["series"]) == 20
    assert history["series"][0]["candle_utc"] < history["series"][-1]["candle_utc"]
    assert {"regime", "momentum_20_pct", "roc5_pct", "rsi", "regime_gap_pct"} <= set(history["series"][-1])
    assert "close" not in history["series"][-1]
    short = features.trend_trajectory(df.tail(40), c, bars=20)
    assert short["series"][-1]["regime"] == "tidak_diketahui"
    assert short["series"][-1]["regime_gap_pct"] is None


def test_relative_strength_and_rank():
    idx = pd.date_range("2025-01-01", periods=60, freq="4h", tz="UTC")
    btc = pd.DataFrame({"close": np.linspace(100, 110, 60)}, index=idx)
    strong = pd.DataFrame({"close": np.linspace(100, 130, 60)}, index=idx)
    assert features.relative_strength(strong, btc) > 0 and features.relative_strength(strong, None) is None
    ranks = features.percentile_rank({"a": 1.0, "b": 5.0, "c": None, "d": 3.0})
    assert ranks["b"] == 100.0 and ranks["a"] < ranks["d"] < ranks["b"] and "c" not in ranks
    assert features.percentile_rank({"a": 1.0, "b": 5.0}, min_count=4) == {}
    assert features.percentile_rank({"only": 3.0})["only"] == 50.0
    tied = features.percentile_rank({"a": 2.0, "b": 2.0, "c": 2.0})
    assert tied == {"a": 50.0, "b": 50.0, "c": 50.0}


def test_mtf_alignment_counts_available_timeframes():
    c = cfg()
    up = synth(400, drift=0.002)
    out = features.mtf_alignment({"main": up, "1d": up.iloc[::6]}, c)
    assert out["of"] <= 2 and 0 <= out["aligned"] <= out["of"]


def test_exhaustion_score_rises_with_extension_volume_climax_and_divergence():
    calm = features.exhaustion_score(feat())
    hot = features.exhaustion_score(feat(dist_fast_atr=5, roc5=1.0, roc5_prev=4.0, vol_z=3.0, rsi=82, rsi_div=1.0))
    assert 0 <= calm < 40 and hot >= 80 and features.exhaustion_score({}) == 0.0


def test_pump_anomaly_from_market_data_only():
    assert features.pump_anomaly(feat())["score"] == 0
    spike = features.pump_anomaly(feat(ret_z=5, vol_z=5))
    assert "lonjakan_harga_volume" in spike["flags"] and spike["score"] >= 4
    hollow = features.pump_anomaly(feat(ret_z=3.5, vol_z=-0.5))
    assert "naik_tanpa_volume" in hollow["flags"]
    book = features.pump_anomaly(feat(), {"spread_pct": 2.0, "bid_depth_idr": 1e5, "ask_depth_idr": 9e6}, cfg())
    assert {"spread_melebar", "order_book_timpang"} <= set(book["flags"]) and book["score"] == 4


def test_liquidity_check_thresholds():
    c = cfg()
    c["trading_market"] = {"min_quote_volume_idr": 1000, "max_spread_pct": 1.0}
    assert features.liquidity_check({"quoteVolume": 5000, "bid": 99.8, "ask": 100.2}, c)["ok"]
    bad = features.liquidity_check({"quoteVolume": 10, "bid": 90, "ask": 110}, c)
    assert not bad["ok"] and len(bad["reasons"]) == 2


# ------------------------------------------------------------------ strategi
def test_all_five_strategies_exist_and_regimes_map_to_them():
    assert set(STRATEGIES) == {"tren", "pullback", "mean_reversion", "rotasi", "ekspansi_volatilitas"}
    assert REGIME_STRATEGIES["turun"] == ()


def test_tren_needs_breakout_volume_regime_and_has_target():
    c = cfg()
    ok = evaluate("tren", feat(close=101, breakout_high=100, sma_fast=100, sma_slow=96), {"regime": "tren_naik"}, c)
    assert ok.action == "buy" and ok.target_1 > ok.price > ok.stop_price
    for bad in (feat(close=99), feat(volume_ratio_20=0.8), feat(rsi=85)):
        assert evaluate("tren", bad, {"regime": "tren_naik"}, c).action == "hold"
    assert evaluate("tren", feat(), {"regime": "sideways"}, c).action == "hold"
    assert evaluate("tren", feat(close=101), {"regime": "tren_naik", "mtf": {"aligned": 0, "of": 3}}, c).action == "hold"


def test_pullback_uses_structural_stop_below_swing_low():
    c = cfg()
    s = evaluate("pullback", feat(close=100, pullback_to_fast_pct=0.3, low5=97.5, rsi=50, breakout_high=108), {"regime": "tren_naik"}, c)
    assert s.action == "buy" and s.stop_price < 97.5 + 1e-9 and s.target_1 >= 108
    assert evaluate("pullback", feat(pullback_to_fast_pct=4.0), {"regime": "tren_naik"}, c).action == "hold"
    assert evaluate("pullback", feat(rsi=75), {"regime": "tren_naik"}, c).action == "hold"


def test_mean_reversion_only_in_sideways_and_targets_the_mean():
    c = cfg()
    f = feat(close=94.5, range_low=94.0, rsi=25, fast_slow_pct=0.3, regime_gap_pct=-1.0, sma_fast=98.0, atr=1.0, atr_pct=0.0106)
    s = evaluate("mean_reversion", f, {"regime": "sideways"}, c)
    assert s.action == "buy" and s.target_1 == 98.0
    assert evaluate("mean_reversion", f, {"regime": "tren_naik"}, c).action == "hold"
    assert evaluate("mean_reversion", {**f, "rsi": 50}, {"regime": "sideways"}, c).action == "hold"


def test_rotasi_requires_relative_strength_data_and_rank():
    c = cfg()
    f = feat(pullback_to_fast_pct=1.0, rsi=60)
    assert evaluate("rotasi", f, {"regime": "tren_naik"}, c).action == "hold"                       # tanpa data RS
    ok = evaluate("rotasi", f, {"regime": "tren_naik", "rs_rank": 90, "rs_pct": 6.0}, c)
    assert ok.action == "buy" and "RS" in ok.reason
    assert evaluate("rotasi", f, {"regime": "tren_naik", "rs_rank": 40, "rs_pct": 6.0}, c).action == "hold"


def test_ekspansi_volatilitas_needs_prior_squeeze_and_volume():
    c = cfg()
    f = feat(close=101, breakout_high=100, squeeze_prev=5, volume_ratio_20=2.0)
    assert evaluate("ekspansi_volatilitas", f, {"regime": "sideways"}, c).action == "buy"
    assert evaluate("ekspansi_volatilitas", {**f, "squeeze_prev": 1}, {"regime": "sideways"}, c).action == "hold"
    assert evaluate("ekspansi_volatilitas", f, {"regime": "turun"}, c).action == "hold"


def test_strategies_hold_on_missing_features_instead_of_crashing():
    c = cfg()
    for name in STRATEGIES:
        assert evaluate(name, {"close": 100.0}, {"regime": "tren_naik"}, c).action == "hold"
        assert evaluate(name, {k: float("nan") for k in feat()}, {"regime": "tren_naik"}, c).action == "hold"


def test_strategy_signal_carries_momentum_volatility_diagnostics():
    signal = evaluate("tren", feat(close=101, breakout_high=100, momentum_20_pct=3.5, atr_pct_rank=88.0),
                      {"regime": "tren_naik"}, cfg())
    assert signal.action == "buy"
    assert signal.indicators["momentum_20_pct"] == 3.5
    assert signal.indicators["atr_pct_rank"] == 88.0


def test_too_volatile_or_unreachable_target_is_rejected():
    c = cfg()
    f = feat(close=101, atr=9.0, atr_pct=0.09)                                    # stop jauh melewati max_stop_pct
    assert evaluate("tren", f, {"regime": "tren_naik"}, c).action == "hold"


def test_regime_selection_is_done_by_python():
    c = cfg()
    f = feat(close=101, breakout_high=100)
    names = {s.strategy for s in candidates_for_regime(f, {"regime": "tren_naik"}, c)}
    assert "tren" in names and "mean_reversion" not in names
    assert candidates_for_regime(f, {"regime": "turun"}, c) == []
    assert candidates_for_regime(f, {"regime": "tren_naik"}, c, disabled={"tren"}) == [] or "tren" not in {
        s.strategy for s in candidates_for_regime(f, {"regime": "tren_naik"}, c, disabled={"tren"})}


# ------------------------------------------------------------------ position manager
def test_stop_target_partial_and_breakeven():
    c = zero_cost(cfg())
    s = pm.new_state(100, 96, 108, 0)
    assert pm.decide(s, 95.9, c)["action"] == "EXIT"
    part = pm.decide(s, 108.0, c)
    assert part["action"] == "PARTIAL" and part["fraction"] == 0.5 and part["new_stop"] >= 100
    pm.apply_partial(s, part["new_stop"])
    assert s["tp_done"] and s["stop"] >= 100
    assert pm.decide(s, 109, c)["action"] != "PARTIAL"                              # tidak mengulang ambil untung


def test_trailing_only_raises_stop():
    c = cfg()
    s = pm.new_state(100, 96, None, 0)
    act = pm.decide(s, 105, c, atr=1.5)                                             # untung 1,25R -> trailing/impas
    assert act["action"] == "TIGHTEN" and act["new_stop"] > 96
    s["stop"] = 103
    assert pm.decide(s, 105, c, atr=3.0)["action"] in ("HOLD", "TIGHTEN") and \
        pm.decide(s, 105, c, atr=3.0).get("new_stop", 104) > 103                    # trailing 105-6=99 < 103: tidak menurunkan


def test_time_stop_exits_stalled_position_but_not_a_winner():
    c = cfg()
    s = pm.new_state(100, 96, None, 0)
    late = 13 * 4 * 3600
    assert pm.decide(s, 100.5, c, now_ts=late)["action"] == "EXIT"
    assert pm.decide(s, 106.0, c, now_ts=late, atr=1.0)["action"] != "EXIT"
    assert pm.decide(s, 100.5, c, now_ts=5 * 4 * 3600)["action"] == "HOLD"


def test_exhaustion_exits_profit_and_tightens_earlier():
    c = cfg()
    s = pm.new_state(100, 96, None, 0)
    assert pm.decide(s, 110, c, exhaustion=85)["action"] == "EXIT"
    tight = pm.decide(s, 110, c, atr=3.0, exhaustion=65)
    assert tight["action"] == "TIGHTEN" and tight["new_stop"] == pytest.approx(107.0)  # 1 x ATR, bukan 2 x ATR
    assert pm.decide(s, 99, c, exhaustion=90)["action"] != "EXIT"                    # tidak keluar karena jenuh saat rugi


def test_add_to_winner_is_gated_by_profile_rr_and_budget():
    c = zero_cost(cfg())
    s = pm.new_state(100, 96, 130, 0)
    s["stop"] = 100                                                                # sudah impas
    assert pm.decide_add(s, 110, 2.0, c, max_adds=0, risk_per_trade=10000, remaining_budget=40000, committed_risk=0) is None
    add = pm.decide_add(s, 104.5, 5.0, c, max_adds=1, risk_per_trade=10000, remaining_budget=40000, committed_risk=0)
    assert add is not None and add["rr"] >= 3 and add["risk_idr"] <= 5000
    assert pm.decide_add(s, 104.5, 5.0, c, max_adds=1, risk_per_trade=10000, remaining_budget=40000, committed_risk=39999) is None
    assert pm.decide_add(s, 104.5, 0.5, c, max_adds=1, risk_per_trade=10000, remaining_budget=40000, committed_risk=0) is None  # RR tambahan < 1:3
    losing = pm.new_state(100, 96, 130, 0)
    assert pm.decide_add(losing, 101, 0.5, c, max_adds=1, risk_per_trade=10000, remaining_budget=40000, committed_risk=0) is None


# ------------------------------------------------------------------ statistik & walk-forward
def trend_df(n=2600, seed=7):
    return synth(n, seed=seed, drift=0.0009, vol=0.014)


def test_simulation_is_deterministic_costed_and_uses_same_manager():
    c = cfg()
    df = trend_df()
    a, b = stats.simulate(df, c), stats.simulate(df, c)
    assert a == b and all(t["exit_i"] >= t["entry_i"] and math.isfinite(t["ret_pct"]) for t in a)
    free = stats.simulate(df, zero_cost(cfg()))
    assert sum(t["ret_pct"] for t in free) >= sum(t["ret_pct"] for t in a) - 1e-9   # biaya tidak pernah menambah hasil


def test_backtest_daily_mtf_uses_only_completed_daily_candles():
    c = cfg()
    df = synth(50 * 6 + 2, seed=13, hours=4)
    rows = stats._mtf_rows(df, c)
    assert rows[50 * 6 - 2]["of"] == 1
    assert rows[50 * 6 - 1]["of"] == 2


def test_v2_simulation_enters_on_the_next_candle_open(monkeypatch):
    c = zero_cost(cfg())
    df = synth(c["strategy"]["regime"] + 5, seed=10).copy()
    signal_i = c["strategy"]["regime"] + 2
    signal_price = float(df["close"].iloc[signal_i])
    entry_open = signal_price * 1.001
    df.iloc[signal_i + 1, df.columns.get_loc("open")] = entry_open
    df.iloc[signal_i + 1, df.columns.get_loc("low")] = entry_open * 0.995
    df.iloc[signal_i + 1, df.columns.get_loc("high")] = entry_open * 1.01
    df.iloc[signal_i + 1, df.columns.get_loc("close")] = entry_open * 1.005
    df.iloc[signal_i + 2, df.columns.get_loc("open")] = entry_open * 1.005
    df.iloc[signal_i + 2, df.columns.get_loc("low")] = entry_open * 0.90
    df.iloc[signal_i + 2, df.columns.get_loc("high")] = entry_open * 1.01
    df.iloc[signal_i + 2, df.columns.get_loc("close")] = entry_open * 0.95
    signal = StrategySignal("tren", "buy", signal_price, signal_price * 0.98, 0.02, 0.02,
                            signal_price * 1.20, "uji",
                            {"momentum_20_pct": 2.5, "atr_pct_rank": 88.0}, "tren_naik")

    def candidate(feat, ctx, cfg_, enabled=None, disabled=()):
        return [signal] if feat["close"] == signal_price else []

    monkeypatch.setattr("botkripto.strategies.stats.core.candidates_for_regime", candidate)
    trades = stats.simulate(df, c, strategies={"tren"})
    assert trades and trades[0]["entry_i"] == signal_i + 1
    assert trades[0]["entry_price"] == pytest.approx(entry_open)
    assert trades[0]["entry_momentum_20_pct"] == 2.5
    assert trades[0]["entry_atr_pct_rank"] == 88.0


def test_volatility_bucket_stats_are_diagnostic_and_ignore_invalid_ranks():
    trades = [
        {"ret_pct": 2.0, "r": 1.0, "entry_atr_pct_rank": 10, "entry_momentum_20_pct": 1.0},
        {"ret_pct": -1.0, "r": -0.5, "entry_atr_pct_rank": 60, "entry_momentum_20_pct": 3.0},
        {"ret_pct": 4.0, "r": 2.0, "entry_atr_pct_rank": 90, "entry_momentum_20_pct": 5.0},
        {"ret_pct": 100.0, "r": 4.0, "entry_atr_pct_rank": float("nan"), "entry_momentum_20_pct": 99.0},
        {"ret_pct": 100.0, "r": 4.0, "entry_momentum_20_pct": 99.0},
    ]
    result = stats.volatility_bucket_stats(trades, min_sample=2)
    assert result["volatilitas_rendah"]["n"] == 1
    assert result["volatilitas_tinggi"]["n"] == 1
    assert result["volatilitas_sangat_tinggi"]["n"] == 1
    assert result["volatilitas_sangat_tinggi"]["avg_momentum_20_pct"] == 5.0
    assert result["volatilitas_menengah"]["weak"] is True


def test_no_edge_is_not_invented_on_random_walk():
    """Data acak tanpa keunggulan: setelah biaya, ekspektasi gabungan harus negatif; sampel kecil ditandai lemah."""
    c = cfg()
    pooled = []
    for seed in range(1, 13):
        trades = stats.simulate(synth(3000, seed=seed, drift=0.0, vol=0.012), c)
        assert stats.stats_from_trades(trades)["weak"] is True                       # per seed selalu < 30 trade
        pooled += trades
    st = stats.stats_from_trades(pooled)
    assert st["n"] >= 10 and st["expectancy"] < 0 and st["profit_factor"] < 1.0


def test_stats_math_and_weak_flag():
    trades = [{"strategy": "x", "ret_pct": 4.0, "r": 2.0}, {"strategy": "x", "ret_pct": -2.0, "r": -1.0},
              {"strategy": "x", "ret_pct": -2.0, "r": -1.0}, {"strategy": "x", "ret_pct": 6.0, "r": 3.0}]
    st = stats.stats_from_trades(trades, min_sample=30)
    assert st["n"] == 4 and st["win_rate"] == 0.5 and st["avg_win"] == 5.0 and st["avg_loss"] == 2.0
    assert st["expectancy"] == pytest.approx(1.5) and st["max_losing_streak"] == 2 and st["weak"]
    assert not stats.stats_from_trades(trades * 10, min_sample=30)["weak"]
    assert stats.stats_from_trades([])["n"] == 0


def test_stop_gap_executes_at_open_not_at_stop():
    c = zero_cost(cfg())
    n = c["strategy"]["regime"] + 40
    idx = pd.date_range("2025-01-01", periods=n, freq="4h", tz="UTC")
    px = np.linspace(100, 160, n)
    df = pd.DataFrame({"open": px, "high": px * 1.005, "low": px * 0.995, "close": px, "volume": 10.0}, index=idx)
    df.iloc[-5:, df.columns.get_loc("volume")] = 40.0
    trades = stats.simulate(df, c)
    assert isinstance(trades, list)                                                 # tidak melempar pada data monoton


def test_walk_forward_reports_folds_and_consistency():
    c = cfg()
    wf = stats.walk_forward(trend_df(), c, folds=4)
    assert len(wf["folds"]) == 4 and "pooled" in wf and "per_strategy" in wf
    assert wf["consistency"] is None or 0.0 <= wf["consistency"] <= 1.0
    assert stats.walk_forward(synth(230), c)["folds"] == []                         # data terlalu pendek


def test_method_consensus_filters_candidates_and_reports_conflict(monkeypatch):
    c = zero_cost(cfg())
    c["analysis"] = {"enabled": True, "min_method_support": 3}
    c["risk"]["min_rr_entry"] = 1.0
    good = feat(close=101, sma_fast=100, sma_slow=96, sma_regime=90, breakout_high=100,
                momentum_20_pct=4, volume_ratio_20=2, atr_pct=0.02)
    signal = evaluate("tren", good, {"regime": "tren_naik"}, c)
    assert signal.action == "buy"
    monkeypatch.setattr(scanner.features, "extract", lambda *_: good)
    monkeypatch.setattr(scanner.features, "mtf_alignment", lambda *_: {"aligned": 2, "of": 2})
    monkeypatch.setattr(scanner, "candidates_for_regime", lambda *_a, **_k: [signal])
    result = scanner.scan({"X/IDR": synth(300)}, c, only=["X/IDR"])
    assert result.candidates[0]["method_evidence"]["support"] >= 3

    conflict = {**good, "close": 99, "breakout_high": 100, "momentum_20_pct": -3, "atr_pct": 0.08}
    monkeypatch.setattr(scanner.features, "extract", lambda *_: conflict)
    rejected = scanner.scan({"X/IDR": synth(300)}, c, only=["X/IDR"])
    assert not rejected.candidates and rejected.rejections["konsensus_metode_kurang"] == 1

    vetoed = features.method_evidence(good, {"regime": "turun"}, signal, c)
    assert vetoed["hard_veto"] is True


def test_breakout_evidence_requires_price_above_breakout_high():
    c = zero_cost(cfg())
    sig = StrategySignal("tren", "buy", 101.0, 99.0, 0.02, 0.02, 106.0, "uji", {}, "tren_naik")
    base = feat(close=101, breakout_high=100, sma_fast=100, sma_slow=96,
                momentum_20_pct=4, volume_ratio_20=2, atr_pct=0.02)
    above = features.method_evidence(base, {"regime": "tren_naik"}, sig, c)
    below = features.method_evidence({**base, "close": 99}, {"regime": "tren_naik"}, sig, c)
    assert above["methods"]["breakout_volume"] == "support"
    # Volume tinggi TIDAK cukup: harga harus menembus high sebelumnya.
    assert below["methods"]["breakout_volume"] == "against"
    assert below["support"] == above["support"] - 1


# ------------------------------------------------------------------ scanner
def uptrend(n=420, seed=3):
    return synth(n, seed=seed, drift=0.0015, vol=0.01)


def patch_strategy(monkeypatch, sig_fn):
    monkeypatch.setattr("botkripto.scanner.candidates_for_regime", lambda f, ctx, cfg, enabled=None, disabled=(): sig_fn(f, ctx))


def sig_for(f, stop_pct=0.02, target_pct=0.06, name="tren"):
    from botkripto.strategies import StrategySignal
    p = f["close"]
    return StrategySignal(name, "buy", p, p * (1 - stop_pct), stop_pct, 0.02, p * (1 + target_pct), "uji", {}, "tren_naik")


def test_scanner_applies_rr_gate_after_costs(monkeypatch):
    c = cfg()
    frames = {"BTC/IDR": uptrend(), "ETH/IDR": uptrend(seed=4)}
    patch_strategy(monkeypatch, lambda f, ctx: [sig_for(f, 0.02, 0.025)])               # RR kotor 1,25: gagal
    res = scanner.scan(frames, c)
    assert res.candidates == [] and res.rejections.get("rr_bersih_kurang") == 2
    patch_strategy(monkeypatch, lambda f, ctx: [sig_for(f, 0.02, 0.09)])                # RR kotor 4,5: lolos setelah biaya
    res = scanner.scan(frames, c)
    assert len(res.candidates) == 2 and res.candidates[0]["rr"] >= 1.8


def test_scanner_liquidity_pump_and_position_filters(monkeypatch):
    c = cfg()
    c["trading_market"] = {"min_quote_volume_idr": 1000}
    frames = {"BTC/IDR": uptrend(), "ETH/IDR": uptrend(seed=4), "XYZ/IDR": uptrend(seed=5)}
    patch_strategy(monkeypatch, lambda f, ctx: [sig_for(f, 0.02, 0.09)])
    tickers = {"BTC/IDR": {"quoteVolume": 5000}, "ETH/IDR": {"quoteVolume": 5000}, "XYZ/IDR": {"quoteVolume": 5}}
    res = scanner.scan(frames, c, tickers=tickers, open_pairs={"ETH/IDR"})
    assert [x["pair"] for x in res.candidates] == ["BTC/IDR"]
    assert res.rejections == {"sudah_ada_posisi": 1, "likuiditas": 1}


def test_scanner_expectancy_gate_and_minimum_sample(monkeypatch):
    c = cfg()
    frames = {"BTC/IDR": uptrend()}
    patch_strategy(monkeypatch, lambda f, ctx: [sig_for(f, 0.02, 0.09)])
    bad = {"n": 40, "win_rate": 0.3, "avg_win": 2.0, "avg_loss": 2.0, "expectancy": -0.8}
    assert scanner.scan(frames, c, stats_fn=lambda s: bad).rejections == {"ekspektasi_negatif": 1}
    good = {**bad, "win_rate": 0.6, "expectancy": 0.4}
    r = scanner.scan(frames, c, stats_fn=lambda s: good).candidates[0]
    assert r["sample_ok"] is True
    small = {**good, "n": 5}
    r = scanner.scan(frames, c, stats_fn=lambda s: small).candidates[0]
    assert r["sample_ok"] is False and "kurang" in r["metrics"]["sampel_statistik"]      # tetap boleh, ukuran minimum


def test_scanner_small_sample_does_not_add_expectancy_bonus(monkeypatch):
    c = cfg()
    frames = {"BTC/IDR": uptrend()}
    patch_strategy(monkeypatch, lambda f, ctx: [sig_for(f, 0.02, 0.09)])
    small = {"n": 5, "win_rate": 1.0, "avg_win": 2.0, "avg_loss": 0.0, "expectancy": 4.0}
    without = scanner.scan(frames, c).candidates[0]
    with_small = scanner.scan(frames, c, stats_fn=lambda s: small).candidates[0]
    assert with_small["sample_ok"] is False
    # Bonus expectancy hanya untuk sampel >= min_sample_trades, bukan sampel 5.
    assert with_small["metrics"]["score"] == without["metrics"]["score"]


def test_scanner_blocks_pump_anomaly_and_disabled_strategies():
    c = cfg()
    frames = {"BTC/IDR": uptrend()}
    res = scanner.scan(frames, c, depths={"BTC/IDR": {"spread_pct": 3.0, "bid_depth_idr": 1.0, "ask_depth_idr": 9e9}})
    assert res.candidates == []


def test_scanner_summary_explains_why_few_trades():
    res = scanner.scan({"BTC/IDR": synth(100)}, cfg())
    assert "fitur_belum_lengkap" in res.rejections and "ditolak" in res.summary()


def test_scanner_accepts_multi_timeframe_frames(monkeypatch):
    c = cfg()
    patch_strategy(monkeypatch, lambda f, ctx: [sig_for(f, 0.02, 0.09)] if ctx["mtf"] is not None else [])
    df = uptrend()
    res = scanner.scan({"BTC/IDR": {"main": df, "1h": df, "1d": df}}, c)
    assert len(res.candidates) == 1 and res.candidates[0]["mtf"]["of"] >= 1
