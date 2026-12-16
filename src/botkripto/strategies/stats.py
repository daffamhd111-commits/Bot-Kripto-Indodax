"""Statistik per strategi dari simulasi bar-demi-bar (Arsitektur v2, bagian 9 #1).

Simulasi memanggil `position_manager.decide()` yang SAMA dengan runner, memakai biaya penuh (fee, pajak jual, slippage),
mengeksekusi stop pada harga gap bila candle dibuka di bawah stop, dan menolak setup dengan pagar RR yang sama dengan
pemindai. Strategi tidak memiliki parameter yang disesuaikan ke data, jadi walk-forward di sini mengukur KEKONSISTENAN
hasil lintas periode waktu, bukan hasil optimasi. Keterbatasan jujur: tanpa AI/berita; timeframe harian dibentuk dari
candle utama dan candle 1 jam live tidak tersedia di CSV standar. Backtest ini bukan bukti performa bot penuh.
"""
from __future__ import annotations

import math
from typing import cast

import pandas as pd

from .. import features, guard
from .. import position_manager as pm
from ..config import cost_fractions
from . import core


def _rs_series(df: pd.DataFrame, btc_df: pd.DataFrame | None, n: int = 20) -> pd.Series | None:
    if btc_df is None:
        return None
    pair = df["close"].pct_change(n) * 100
    btc = btc_df["close"].reindex(df.index, method="ffill").pct_change(n) * 100
    return cast(pd.Series, pair - btc)


def _mtf_rows(df: pd.DataFrame, cfg: dict) -> list[dict]:
    """Keselarasan timeframe utama + candle harian yang sudah selesai; tidak memakai candle harian parsial."""
    main = features.frame(df, cfg)
    main_up = (main["close"] > main["sma_fast"]) & (main["sma_fast"] > main["sma_slow"])
    try:
        daily = df.resample("1D", label="left", closed="left").agg(
            {"open": "first", "high": "max", "low": "min", "close": "last", "volume": "sum"}).dropna()
        daily_features = features.frame(daily, cfg)
        daily_up = ((daily_features["close"] > daily_features["sma_fast"])
                    & (daily_features["sma_fast"] > daily_features["sma_slow"]))
        daily_valid = daily_features["sma_slow"].notna()
        daily_closed = pd.DatetimeIndex(daily.index) + pd.Timedelta(days=1)
    except (TypeError, ValueError):
        daily, daily_up, daily_valid, daily_closed = None, None, None, None

    hours = float(cfg.get("timeframe_hours", 4))
    out = []
    for i, index in enumerate(df.index):
        aligned = int(main_up.iloc[i]) if pd.notna(main_up.iloc[i]) else 0
        available = 1
        if daily is not None and daily_closed is not None and daily_valid is not None and daily_up is not None:
            try:
                bar_end = index + pd.Timedelta(hours=hours)
                j = daily_closed.searchsorted(bar_end, side="right") - 1
                if j >= 0 and bool(daily_valid.iloc[j]):
                    available += 1
                    aligned += int(bool(daily_up.iloc[j]))
            except (TypeError, ValueError):
                pass
        out.append({"aligned": aligned, "of": available})
    return out


def _sell_net(px: float, costs: dict) -> float:
    return px * (1 - costs["slip"]) * (1 - costs["fee_rate"] - costs["tax_sell"])


def simulate(df: pd.DataFrame, cfg: dict, strategies=None, btc_df: pd.DataFrame | None = None,
             start: int | None = None, end: int | None = None,
             rs_rank_series: pd.Series | None = None) -> list[dict]:
    """Daftar trade bersih (setelah semua biaya). Satu posisi sekaligus per simulasi."""
    s, r = cfg["strategy"], cfg["risk"]
    costs = cost_fractions(cfg)
    rt = costs["roundtrip"]
    bar_sec = float(cfg.get("timeframe_hours", 4)) * 3600.0
    warm = s["regime"] + 2
    fr = features.frame(df, cfg)
    rs = _rs_series(df, btc_df)
    mtf = _mtf_rows(df, cfg)
    n = len(df) if end is None else min(end, len(df))
    i = max(warm, start or warm)
    trades: list[dict] = []
    pos: dict | None = None
    pending: tuple | None = None
    rank_values = rs_rank_series.reindex(df.index) if rs_rank_series is not None else None
    ts_of = lambda k: pd.Timestamp(df.index[k]).timestamp()

    while i < n:
        feat = features.row(fr, i)
        if pos is None and pending is not None:
            chosen, signal_i = pending
            pending = None
            if i == signal_i + 1:
                entry_px = float(df["open"].to_numpy(dtype=float)[i]) * (1 + costs["slip"])
                stop = entry_px * (1 - chosen.stop_pct)
                rr = guard.reward_risk(entry_px, stop, chosen.target_1, rt)
                if (guard.check_price_band(entry_px, chosen.price, r).ok
                        and guard.check_rr(rr, "entry", r).ok):
                    state = pm.new_state(entry_px, stop, chosen.target_1, ts_of(i), chosen.strategy)
                    pos = {"state": state, "entry_i": i, "basis": entry_px * (1 + costs["fee_rate"]),
                           "weight": 1.0, "ret": 0.0, "tp_hit": False,
                           "risk_frac": (entry_px - stop) / entry_px + rt,
                           "entry_momentum_20_pct": chosen.indicators.get("momentum_20_pct"),
                           "entry_atr_pct_rank": chosen.indicators.get("atr_pct_rank")}

        if pos is None:
            rs_i = float(rs.iloc[i]) if rs is not None and math.isfinite(rs.iloc[i]) else None
            rs_rank = None
            if rank_values is not None:
                rank_value = rank_values.iloc[i]
                rs_rank = float(rank_value) if pd.notna(rank_value) else None
            ctx = {"regime": features.regime_of(feat), "rs_pct": rs_i, "rs_rank": rs_rank,
                   "mtf": mtf[i]}
            if pos is None and pending is None and i + 1 < n:
                for sig in core.candidates_for_regime(feat, ctx, cfg, enabled=strategies):
                    evidence = features.method_evidence(feat, ctx, sig, cfg)
                    if ((cfg.get("analysis") or {}).get("enabled", False)
                            and (evidence["hard_veto"]
                                 or evidence["support"] < int((cfg.get("analysis") or {}).get("min_method_support", 3)))):
                        continue
                    if sig.target_1 is None:
                        continue
                    rr = guard.reward_risk(sig.price, sig.stop_price, sig.target_1, rt)
                    if guard.check_rr(rr, "entry", r).ok:
                        pending = (sig, i)
                        break

        if pos is not None:
            state = pos["state"]
            o, h, l, c = (float(df[k].to_numpy(dtype=float)[i]) for k in ("open", "high", "low", "close"))
            exit_px, reason = None, ""
            if o <= state["stop"]:
                exit_px, reason = o, "stop loss (gap)"
            elif l <= state["stop"]:
                exit_px, reason = state["stop"], "stop loss"
            if exit_px is None and state["target_1"] and not state["tp_done"] and h >= state["target_1"]:
                act = pm.decide(state, state["target_1"], cfg)
                if act["action"] == "PARTIAL":
                    frac = act["fraction"] * pos["weight"]
                    pos["ret"] += frac * (_sell_net(state["target_1"], costs) / pos["basis"] - 1)
                    pos["weight"] -= frac
                    pos["tp_hit"] = True
                    pm.apply_partial(state, act["new_stop"])
            if exit_px is None:
                act = pm.decide(state, c, cfg, atr=feat["atr"] if math.isfinite(feat["atr"]) else None,
                                exhaustion=features.exhaustion_score(feat), now_ts=ts_of(i), bar_seconds=bar_sec)
                if act["action"] == "EXIT":
                    exit_px, reason = c, act["reason"]
                elif act["action"] == "TIGHTEN":
                    state["stop"] = max(state["stop"], act["new_stop"])
            last_bar = i == n - 1
            if exit_px is None and last_bar:
                exit_px, reason = c, "akhir data"
            if exit_px is not None:
                pos["ret"] += pos["weight"] * (_sell_net(exit_px, costs) / pos["basis"] - 1)
                ret = pos["ret"]
                trades.append({"strategy": state["strategy"], "entry_i": pos["entry_i"], "exit_i": i,
                               "entry_ts": pd.Timestamp(df.index[pos["entry_i"]]).isoformat(), "exit_ts": pd.Timestamp(df.index[i]).isoformat(),
                               "entry_price": state["entry"],
                               "bars": i - pos["entry_i"], "ret_pct": ret * 100.0,
                               "r": ret / pos["risk_frac"] if pos["risk_frac"] > 0 else 0.0,
                               "risk_frac": pos["risk_frac"],
                               "entry_momentum_20_pct": pos["entry_momentum_20_pct"],
                               "entry_atr_pct_rank": pos["entry_atr_pct_rank"],
                               "reason": reason, "tp_hit": pos["tp_hit"]})
                pos = None
        i += 1
    return trades


def stats_from_trades(trades: list[dict], min_sample: int = 30) -> dict:
    n = len(trades)
    if n == 0:
        return {"n": 0, "win_rate": 0.0, "avg_win": 0.0, "avg_loss": 0.0, "expectancy": 0.0, "profit_factor": 0.0,
                "max_losing_streak": 0, "avg_r": 0.0, "weak": True}
    wins = [t["ret_pct"] for t in trades if t["ret_pct"] > 0]
    losses = [-t["ret_pct"] for t in trades if t["ret_pct"] <= 0]
    win_rate = len(wins) / n
    avg_win = sum(wins) / len(wins) if wins else 0.0
    avg_loss = sum(losses) / len(losses) if losses else 0.0
    streak = best = 0
    for t in trades:
        streak = streak + 1 if t["ret_pct"] <= 0 else 0
        best = max(best, streak)
    gross_loss = sum(losses)
    return {"n": n, "win_rate": round(win_rate, 4), "avg_win": round(avg_win, 4), "avg_loss": round(avg_loss, 4),
            "expectancy": round(guard.expectancy(win_rate, avg_win, avg_loss), 4),
            "profit_factor": round(sum(wins) / gross_loss, 3) if gross_loss > 0 else (float("inf") if wins else 0.0),
            "max_losing_streak": best, "avg_r": round(sum(t["r"] for t in trades) / n, 3), "weak": n < min_sample}


def per_strategy(trades: list[dict], min_sample: int = 30) -> dict:
    names = sorted({t["strategy"] for t in trades})
    return {name: stats_from_trades([t for t in trades if t["strategy"] == name], min_sample) for name in names}


def volatility_bucket_stats(trades: list[dict], min_sample: int = 30) -> dict:
    """Statistik des trade menurut rank ATR pada candle sinyal; hanya diagnostik, bukan filter entry."""
    bands = (
        ("volatilitas_rendah", 0.0, 25.0),
        ("volatilitas_menengah", 25.0, 50.0),
        ("volatilitas_tinggi", 50.0, 75.0),
        ("volatilitas_sangat_tinggi", 75.0, 100.000001),
    )
    grouped = {name: [] for name, _, _ in bands}
    for trade in trades:
        rank_raw = trade.get("entry_atr_pct_rank")
        if rank_raw is None:
            continue
        try:
            rank = float(rank_raw)
        except (TypeError, ValueError):
            continue
        if not math.isfinite(rank) or not 0.0 <= rank <= 100.0:
            continue
        for name, lower, upper in bands:
            if lower <= rank < upper:
                grouped[name].append(trade)
                break

    result = {}
    for name, _, _ in bands:
        subset = grouped[name]
        momentum = []
        for trade in subset:
            value_raw = trade.get("entry_momentum_20_pct")
            if value_raw is None:
                continue
            try:
                value = float(value_raw)
            except (TypeError, ValueError):
                continue
            if math.isfinite(value):
                momentum.append(value)
        result[name] = {
            **stats_from_trades(subset, min_sample),
            "avg_momentum_20_pct": round(sum(momentum) / len(momentum), 3) if momentum else None,
        }
    return result


def walk_forward(df: pd.DataFrame, cfg: dict, strategies=None, btc_df: pd.DataFrame | None = None, folds: int = 4,
                 rs_rank_series: pd.Series | None = None) -> dict:
    """Evaluasi per periode waktu berurutan. `consistency` = porsi lipatan ber-trade dengan ekspektasi positif."""
    min_sample = int(cfg["risk"].get("min_sample_trades", 30))
    warm = cfg["strategy"]["regime"] + 2
    usable = len(df) - warm
    if usable < folds * 10:
        return {"folds": [], "pooled": stats_from_trades([], min_sample), "per_strategy": {}, "consistency": None,
                "note": "data terlalu pendek untuk walk-forward"}
    size = usable // folds
    out_folds, pooled = [], []
    for k in range(folds):
        a = warm + k * size
        b = len(df) if k == folds - 1 else a + size
        trades = [t for t in simulate(df, cfg, strategies, btc_df, start=a, end=b, rs_rank_series=rs_rank_series)
                  if a <= t["entry_i"] < b]
        out_folds.append({"fold": k + 1, "from": pd.Timestamp(df.index[a]).isoformat(), "to": pd.Timestamp(df.index[b - 1]).isoformat(),
                          **stats_from_trades(trades, min_sample)})
        pooled += trades
    active = [f for f in out_folds if f["n"] > 0]
    return {"folds": out_folds, "pooled": stats_from_trades(pooled, min_sample),
            "per_strategy": per_strategy(pooled, min_sample),
            "consistency": round(sum(f["expectancy"] > 0 for f in active) / len(active), 2) if active else None}
