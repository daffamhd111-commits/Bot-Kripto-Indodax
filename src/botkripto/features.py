"""Fitur deterministik (Arsitektur v2, tahap 3). Tanpa jaringan, tanpa AI.

`frame()` menghitung semua indikator SEKALI secara vektor sehingga backtest dan pemindai memakai angka yang sama.
`row()`/`extract()` mengambil satu baris sebagai dict. Nilai tidak valid berupa NaN; strategi menulis syaratnya dalam
bentuk positif (`if kondisi: beli`) sehingga NaN otomatis berarti tidak beli.
"""
from __future__ import annotations

import math
from typing import Any, cast

import numpy as np
import pandas as pd

from .indicators import atr, rsi, sma


def finite(feat: dict | None, *keys: str) -> bool:
    return bool(feat) and all(isinstance(feat.get(k), (int, float)) and math.isfinite(feat[k]) for k in keys)


def frame(df: pd.DataFrame, cfg: dict) -> pd.DataFrame:
    """Seluruh fitur per candle, sejajar dengan indeks `df`."""
    s = cfg["strategy"]
    close, high, low, vol = df["close"], df["high"], df["low"], df["volume"]
    out = pd.DataFrame(index=df.index)
    out["close"], out["high"], out["low"] = close, high, low
    fast, slow, regime = sma(close, s["fast"]), sma(close, s["slow"]), sma(close, s["regime"])
    a, r = atr(df, s["atr_n"]), rsi(close, 14)
    out["sma_fast"], out["sma_slow"], out["sma_regime"] = fast, slow, regime
    out["atr"], out["rsi"] = a, r
    out["atr_pct"] = a / close
    out["breakout_high"] = high.rolling(s["breakout"]).max().shift(1)
    out["range_low"] = low.rolling(s["breakout"]).min().shift(1)
    out["low5"] = low.rolling(5).min()
    out["momentum_20_pct"] = (close / close.shift(20) - 1) * 100
    vol_ma = vol.rolling(20).mean().shift(1)
    out["volume_ratio_20"] = vol / vol_ma.replace(0, np.nan)
    out["pullback_to_fast_pct"] = (close / fast - 1) * 100
    out["dist_fast_atr"] = (close - fast) / a.replace(0, np.nan)
    out["fast_slow_pct"] = (fast / slow - 1) * 100
    out["regime_gap_pct"] = (close / regime - 1) * 100
    roc5 = close.pct_change(5) * 100
    out["roc5"], out["roc5_prev"] = roc5, roc5.shift(5)
    ret = close.pct_change()
    out["ret_z"] = (ret - ret.rolling(50).mean()) / ret.rolling(50).std().replace(0, np.nan)
    out["vol_z"] = (vol - vol.rolling(50).mean()) / vol.rolling(50).std().replace(0, np.nan)
    out["rsi_div"] = ((close >= close.rolling(20).max()) & (r < r.rolling(20).max() - 5)).astype(float)
    # kompresi volatilitas: persentil ATR% dalam 100 candle terakhir (0 = paling sempit)
    out["atr_pct_rank"] = out["atr_pct"].rolling(100).apply(
        lambda w: float((w[:-1] < w[-1]).mean() * 100) if len(w) > 1 else np.nan, raw=True)
    out["squeeze_bars"] = (out["atr_pct_rank"] <= 20).astype(float).rolling(5).sum()
    out["squeeze_prev"] = out["squeeze_bars"].shift(1)   # kompresi SEBELUM candle ekspansi
    return out


def row(fr: pd.DataFrame, i: int = -1) -> dict:
    return {k: float(cast(Any, v)) for k, v in fr.iloc[i].items()}


def extract(df: pd.DataFrame, cfg: dict) -> dict | None:
    """Baris fitur candle terakhir, atau None bila data kurang/harga tidak valid."""
    s = cfg["strategy"]
    if len(df) < s["regime"] + 2:
        return None
    feat = row(frame(df, cfg))
    if not finite(feat, "close", "atr", "atr_pct", "sma_fast", "sma_slow", "sma_regime", "rsi") or feat["close"] <= 0:
        return None
    return feat


def trend_trajectory(df: pd.DataFrame, cfg: dict, bars: int = 20) -> dict:
    """Ringkasan fitur candle berurutan; mengasumsikan input hanya berisi candle tertutup."""
    requested = bars
    if requested <= 0:
        raise ValueError("bars harus lebih besar dari 0")
    calculated = frame(df, cfg).tail(requested)
    series = []
    for timestamp, values in calculated.iterrows():
        feat = {key: float(value) for key, value in values.items()}

        def metric(key: str, digits: int = 4):
            return round(feat[key], digits) if finite(feat, key) else None

        series.append({
            "candle_utc": timestamp.isoformat() if hasattr(timestamp, "isoformat") else str(timestamp),
            "regime": regime_of(feat),
            "fast_slow_pct": metric("fast_slow_pct"),
            "regime_gap_pct": metric("regime_gap_pct"),
            "momentum_20_pct": metric("momentum_20_pct"),
            "roc5_pct": metric("roc5"),
            "rsi": metric("rsi", 2),
            "volume_ratio_20": metric("volume_ratio_20"),
            "atr_pct": metric("atr_pct"),
        })
    return {
        "timeframe_hours": int(cfg.get("timeframe_hours", 4)),
        "requested_bars": requested,
        "available_bars": len(series),
        "series": series,
    }


# ----------------------------------------------------------------------------- rezim, MTF, kekuatan relatif
def regime_of(feat: dict) -> str:
    """tren_naik | sideways | turun. Bot spot long-only: 'turun' berarti diam di Rupiah."""
    if not finite(feat, "close", "sma_fast", "sma_slow", "sma_regime"):
        return "tidak_diketahui"
    if feat["close"] < feat["sma_regime"]:
        return "turun"
    if feat["sma_fast"] > feat["sma_slow"] > feat["sma_regime"]:
        return "tren_naik"
    return "sideways"


def mtf_alignment(frames: dict, cfg: dict) -> dict:
    """Keselarasan tren di 1 jam, timeframe utama, dan 1 hari (close > SMA cepat > SMA lambat)."""
    s = cfg["strategy"]
    detail = {}
    for name in ("1h", "main", "1d"):
        df = frames.get(name)
        if df is None or len(df) < s["slow"] + 2:
            continue
        close = df["close"]
        fast, slow = float(sma(close, s["fast"]).iloc[-1]), float(sma(close, s["slow"]).iloc[-1])
        detail[name] = float(close.iloc[-1]) > fast > slow
    return {"aligned": sum(detail.values()), "of": len(detail), "detail": detail}


def relative_strength(df: pd.DataFrame, btc_df: pd.DataFrame | None, n: int = 20) -> float | None:
    """Selisih return n candle terhadap BTC (poin persen). None bila data tidak cukup."""
    if btc_df is None or len(df) <= n or len(btc_df) <= n:
        return None
    pair_ret = float(cast(Any, df["close"].iloc[-1]) / cast(Any, df["close"].iloc[-1 - n]) - 1) * 100
    btc_ret = float(cast(Any, btc_df["close"].iloc[-1]) / cast(Any, btc_df["close"].iloc[-1 - n]) - 1) * 100
    return pair_ret - btc_ret


def percentile_rank(values: dict, min_count: int = 1) -> dict:
    """{pair: nilai} -> {pair: persentil 0..100}; nilai None diabaikan."""
    valid = {k: v for k, v in values.items() if isinstance(v, (int, float)) and math.isfinite(v)}
    ordered = sorted(valid.values())
    if len(ordered) < max(1, min_count):
        return {}
    if len(ordered) == 1:
        return {k: 50.0 for k in valid}
    return {k: 100.0 * (sum(1 for x in ordered if x < v) + (sum(1 for x in ordered if x == v) - 1) / 2)
            / (len(ordered) - 1) for k, v in valid.items()}


def method_evidence(feat: dict, ctx: dict, sig, cfg: dict) -> dict:
    """Lima kelompok aturan deterministik; dukungan ini heuristik, bukan suara statistik independen."""
    strategy, regime = sig.strategy, ctx.get("regime")
    mtf = ctx.get("mtf") or {}
    aligned, available = int(mtf.get("aligned", 0)), int(mtf.get("of", 0))
    rsi_value = feat.get("rsi")
    momentum = feat.get("momentum_20_pct")
    volume = feat.get("volume_ratio_20")
    rs_pct, rs_rank = ctx.get("rs_pct"), ctx.get("rs_rank")
    max_stop = float(cfg["strategy"].get("max_stop_pct", 6.0)) / 100.0
    strat_cfg = (cfg.get("strategies") or {}).get(strategy, {})
    breakout = finite(feat, "close", "breakout_high", "volume_ratio_20")

    if regime == "turun":
        trend = "against"
    elif regime == "sideways" and strategy in ("mean_reversion", "ekspansi_volatilitas"):
        trend = "support"
    elif regime == "tren_naik" and (available == 0 or aligned >= max(1, available // 2)):
        trend = "support"
    elif available and aligned == 0:
        trend = "against"
    else:
        trend = "neutral"

    if strategy == "mean_reversion":
        momentum_vote = "support" if regime == "sideways" and isinstance(rsi_value, (int, float)) \
            and rsi_value <= float(strat_cfg.get("rsi_max", 32)) else "neutral"
    elif isinstance(momentum, (int, float)) and math.isfinite(momentum):
        momentum_vote = "support" if momentum > 0 and isinstance(rsi_value, (int, float)) and rsi_value < 80 \
            else ("against" if momentum < 0 else "neutral")
    else:
        momentum_vote = "neutral"

    if strategy in ("tren", "ekspansi_volatilitas") and breakout:
        min_volume = float(strat_cfg.get("min_volume_ratio", 1.0))
        breakout_vote = ("support" if feat["close"] >= feat["breakout_high"]
                         and isinstance(volume, (int, float)) and volume >= min_volume else "against")
    else:
        breakout_vote = "neutral"

    if isinstance(rs_pct, (int, float)) and isinstance(rs_rank, (int, float)):
        rs_vote = "support" if rs_pct >= float((cfg.get("strategies") or {}).get("rotasi", {}).get("rs_min_pct", 3.0)) \
            and rs_rank >= float((cfg.get("strategies") or {}).get("rotasi", {}).get("rs_rank_min", 75)) \
            else ("against" if rs_pct < 0 else "neutral")
    else:
        rs_vote = "neutral"

    if strategy == "mean_reversion":
        range_vote = "support" if regime == "sideways" and finite(feat, "close", "range_low", "rsi") \
            and feat["close"] <= feat["range_low"] * 1.01 and feat["rsi"] <= float(strat_cfg.get("rsi_max", 32)) \
            else "against"
    elif strategy == "ekspansi_volatilitas":
        range_vote = "support" if finite(feat, "squeeze_prev", "atr_pct") \
            and feat["squeeze_prev"] >= float(strat_cfg.get("min_squeeze", 4)) and feat["atr_pct"] <= max_stop \
            else "against"
    else:
        range_vote = "support" if sig.stop_pct <= max_stop and feat.get("atr_pct", float("inf")) <= max_stop \
            else "against"

    methods = {
        "trend_mtf": trend,
        "momentum_rsi": momentum_vote,
        "breakout_volume": breakout_vote,
        "relative_strength": rs_vote,
        "volatility_range": range_vote,
    }
    support = sum(v == "support" for v in methods.values())
    return {"methods": methods, "support": support, "against": sum(v == "against" for v in methods.values()),
            "required": int((cfg.get("analysis") or {}).get("min_method_support", 3)),
            "hard_veto": trend == "against" and regime == "turun",
            "source": "fitur dan aturan Python; dukungan heuristik, tidak independen secara statistik"}


# ----------------------------------------------------------------------------- kejenuhan & anomali
def exhaustion_score(feat: dict) -> float:
    """Skor kejenuhan 0..100 (Python, bukan AI): harga jauh di atas rata-rata dalam satuan ATR, momentum melambat,
    lonjakan volume klimaks, RSI tinggi, divergensi RSI."""
    if not finite(feat, "dist_fast_atr", "rsi"):
        return 0.0
    score = min(max(feat["dist_fast_atr"], 0.0) / 5.0, 1.0) * 35
    if finite(feat, "roc5", "roc5_prev") and feat["roc5_prev"] > 0 and feat["roc5"] < feat["roc5_prev"]:
        score += 20 * min((feat["roc5_prev"] - feat["roc5"]) / max(feat["roc5_prev"], 1e-9), 1.0)
    if finite(feat, "vol_z") and feat["vol_z"] >= 2.5:
        score += 20
    score += min(max(feat["rsi"] - 65.0, 0.0) / 15.0, 1.0) * 15
    if feat.get("rsi_div") == 1.0:
        score += 10
    return round(min(score, 100.0), 1)


def pump_anomaly(feat: dict, depth: dict | None = None, cfg: dict | None = None) -> dict:
    """Skor anomali pompa/hancuran dari DATA PASAR (bukan gosip): lonjakan harga+volume, naik tanpa volume, spread
    melebar, order book timpang. Skor >= `risk.pump_block_score` memblokir entri baru."""
    flags, score = [], 0.0
    ret_z, vol_z = feat.get("ret_z", float("nan")), feat.get("vol_z", float("nan"))
    if finite(feat, "ret_z", "vol_z"):
        if ret_z >= 4 and vol_z >= 4:
            score += 4
            flags.append("lonjakan_harga_volume")
        if ret_z >= 3 and vol_z < 0:
            score += 3
            flags.append("naik_tanpa_volume")
    if depth and "unavailable" not in depth:
        if float(depth.get("spread_pct", 0)) >= float((cfg or {}).get("risk", {}).get("pump_spread_pct", 1.0)):
            score += 2
            flags.append("spread_melebar")
        bid, ask = float(depth.get("bid_depth_idr", 0)), float(depth.get("ask_depth_idr", 0))
        if bid + ask > 0 and abs(bid - ask) / (bid + ask) >= 0.7:
            score += 2
            flags.append("order_book_timpang")
    return {"score": score, "flags": flags}


# ----------------------------------------------------------------------------- likuiditas
def liquidity_check(ticker: dict | None, cfg: dict) -> dict:
    """Volume 24 jam dan spread dari ticker (kedalaman order book diperiksa saat ukuran order sudah diketahui)."""
    tm = cfg.get("trading_market", {})
    reasons = []
    ticker = ticker or {}
    qv = float(ticker.get("quoteVolume") or 0)
    min_volume = float(tm.get("min_quote_volume_idr", 0) or 0)
    if min_volume and ticker and qv < min_volume:
        reasons.append(f"volume 24j {qv:,.0f} < {min_volume:,.0f}")
    try:
        bid, ask = float(ticker.get("bid") or 0), float(ticker.get("ask") or 0)
    except (TypeError, ValueError):
        bid = ask = 0.0
    spread = (ask - bid) / ((ask + bid) / 2) * 100 if bid > 0 and ask > 0 else None
    max_spread = float(tm.get("max_spread_pct", 0) or 0)
    if max_spread and spread is not None and spread > max_spread:
        reasons.append(f"spread {spread:.2f}% > {max_spread:g}%")
    return {"ok": not reasons, "reasons": reasons, "quote_volume_idr": qv, "spread_pct": spread}
