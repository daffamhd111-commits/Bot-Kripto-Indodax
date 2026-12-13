import numpy as np
import pandas as pd
from botkripto import signals, backtest
from helpers import cfg, synth


def test_hold_with_short_data():
    assert signals.evaluate(synth(50), cfg()).action == "hold"


def test_buy_in_strong_uptrend_has_valid_stop():
    c = cfg()
    found = None
    df = synth(700, seed=3, drift=0.003, vol=0.006)
    for i in range(210, len(df)):
        s = signals.evaluate(df.iloc[: i + 1], c)
        if s.action == "buy":
            found = s
            break
    assert found is not None
    assert 0 < found.stop_price < found.price
    assert c["strategy"]["min_stop_pct"] / 100 <= found.stop_pct <= c["strategy"]["max_stop_pct"] / 100


def test_no_buy_in_downtrend():
    c = cfg()
    df = synth(700, seed=4, drift=-0.003, vol=0.006)
    assert all(signals.evaluate(df.iloc[: i + 1], c).action != "buy" for i in range(210, len(df), 7))


def test_sell_when_close_below_fast_sma():
    c = cfg()
    df = synth(400, seed=5, drift=0.002, vol=0.004).copy()
    df.iloc[-1, df.columns.get_loc("close")] = df["close"].iloc[-1] * 0.8
    assert signals.evaluate(df, c, in_position=True).action == "sell"


def test_backtest_runs_and_respects_cap_across_seeds():
    c = cfg()
    c["capital_idr"] = 1_000_000
    for seed in range(8):
        for drift in (0.001, -0.0005, 0.0):
            res = backtest.run(synth(900, seed=seed, drift=drift), c)
            # rugi tidak boleh melewati batas total (dengan data candle 4 jam tanpa gap ekstrem)
            assert res["pnl_idr"] >= -c["risk"]["max_total_loss_idr"], (seed, drift, res)


def test_backtest_v2_uses_v2_simulator_and_labels_assumptions():
    c = cfg()
    c["entry_engine"] = "v2"
    result = backtest.run(synth(900, seed=21, drift=0.001), c)
    assert result["simulasi"].startswith("v2;") and result["bars"] > 0


def test_backtest_crash_halts():
    c = cfg()
    df = synth(900, seed=2, drift=0.004, vol=0.004).copy()
    # crash 30% mendadak di tengah tren naik
    df.loc[df.index[500]:, ["open", "high", "low", "close"]] *= 0.7
    res = backtest.run(df, c)
    assert res["pnl_idr"] >= -c["risk"]["max_total_loss_idr"] * 1.0


def test_backtest_trades_happen_when_edge_rule_relaxed_and_cap_holds():
    c = cfg()
    c["risk"]["min_edge_multiple"] = 1.0
    c["fees"]["fee_per_side_pct"] = 0.1
    total_trades = 0
    for seed in range(10):
        res = backtest.run(synth(1200, seed=seed, drift=0.0008, vol=0.014), c)
        total_trades += res["trades"]
        assert res["pnl_idr"] >= -c["risk"]["max_total_loss_idr"], (seed, res)
    assert total_trades > 5
