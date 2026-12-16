"""Pustaka strategi (Arsitektur v2, bagian 5 dan 9 #8): tren, pullback, mean_reversion, rotasi, ekspansi_volatilitas.

Setiap strategi murni (dict fitur -> sinyal) dengan stop DAN target_1 berbasis struktur/ATR, bukan target yang
direkayasa agar lolos pagar RR. Pagar guard.py yang menilai rasio untung-rugi bersih setelah biaya, jadi setup yang
tidak layak setelah biaya memang ditolak. Python memilih strategi per rezim; parlemen hanya mengonfirmasi.
Bot spot long-only: rezim 'turun' berarti tidak ada strategi (diam di Rupiah).
"""
from __future__ import annotations

from dataclasses import dataclass, field

from ..features import finite


@dataclass(frozen=True)
class StrategySignal:
    strategy: str
    action: str                      # buy | hold
    price: float = 0.0
    stop_price: float = 0.0
    stop_pct: float = 0.0
    atr_pct: float = 0.0
    target_1: float | None = None
    reason: str = ""
    indicators: dict = field(default_factory=dict)
    regime: str = ""


REGIME_STRATEGIES = {
    "tren_naik": ("tren", "pullback", "rotasi", "ekspansi_volatilitas"),
    "sideways": ("mean_reversion", "ekspansi_volatilitas"),
    "turun": (),
}


def _hold(name: str, reason: str, regime: str = "") -> StrategySignal:
    return StrategySignal(name, "hold", reason=reason, regime=regime)


def _params(cfg: dict, name: str) -> dict:
    return (cfg.get("strategies") or {}).get(name, {}) or {}


def _build(name: str, feat: dict, stop_dist: float, target: float, reason: str, cfg: dict, regime: str) -> StrategySignal:
    s = cfg["strategy"]
    price = feat["close"]
    stop_pct = max(stop_dist / price, s["min_stop_pct"] / 100)
    if stop_pct > s["max_stop_pct"] / 100:
        return _hold(name, f"terlalu volatil (stop {stop_pct:.1%})", regime)
    if not target > price * (1 + stop_pct * 0.5):
        return _hold(name, "target tidak lebih jauh dari setengah jarak stop", regime)
    keep = {k: round(feat[k], 6) for k in ("sma_fast", "sma_slow", "sma_regime", "atr", "rsi", "breakout_high",
                                           "volume_ratio_20", "pullback_to_fast_pct", "momentum_20_pct",
                                           "atr_pct_rank") if finite(feat, k)}
    return StrategySignal(name, "buy", price, price * (1 - stop_pct), stop_pct, feat["atr_pct"], float(target),
                          reason, {"close": price, **keep}, regime)


def _need(name: str, feat: dict, regime: str, *keys: str) -> StrategySignal | None:
    if not finite(feat, "close", "atr", "atr_pct", "rsi", *keys):
        return _hold(name, "fitur belum lengkap", regime)
    return None


def tren(feat: dict, ctx: dict, cfg: dict) -> StrategySignal:
    name, regime = "tren", ctx.get("regime", "")
    p = {"min_volume_ratio": 1.2, "target_atr": 3.0, "min_mtf": 2, **_params(cfg, name)}
    if (bad := _need(name, feat, regime, "breakout_high", "volume_ratio_20")) is not None:
        return bad
    mtf = ctx.get("mtf")
    checks = {
        "rezim tren naik": regime == "tren_naik",
        "breakout": feat["close"] >= feat["breakout_high"],
        "RSI tidak ekstrem": feat["rsi"] < cfg["strategy"]["rsi_max"],
        "volume mengonfirmasi breakout": feat["volume_ratio_20"] >= p["min_volume_ratio"],
        "keselarasan multi-timeframe": mtf is None or mtf.get("aligned", 0) >= min(p["min_mtf"], mtf.get("of", 0) or 0),
    }
    failed = [k for k, ok in checks.items() if not ok]
    if failed:
        return _hold(name, "syarat gagal: " + ", ".join(failed), regime)
    stop_dist = cfg["strategy"]["atr_mult"] * feat["atr"]
    target = feat["close"] + max(p["target_atr"] * feat["atr"], 2.0 * stop_dist)   # measured move
    return _build(name, feat, stop_dist, target, "tren + breakout berkonfirmasi volume", cfg, regime)


def pullback(feat: dict, ctx: dict, cfg: dict) -> StrategySignal:
    name, regime = "pullback", ctx.get("regime", "")
    p = {"max_below_pct": 1.5, "max_above_pct": 1.0, "rsi_min": 38, "rsi_max": 62, "target_atr": 2.5, **_params(cfg, name)}
    if (bad := _need(name, feat, regime, "pullback_to_fast_pct", "low5", "breakout_high")) is not None:
        return bad
    checks = {
        "rezim tren naik": regime == "tren_naik",
        "uji ulang SMA cepat": -p["max_below_pct"] <= feat["pullback_to_fast_pct"] <= p["max_above_pct"],
        "RSI sudah mendingin": p["rsi_min"] <= feat["rsi"] <= p["rsi_max"],
    }
    failed = [k for k, ok in checks.items() if not ok]
    if failed:
        return _hold(name, "syarat gagal: " + ", ".join(failed), regime)
    raw = feat["close"] - (feat["low5"] - 0.25 * feat["atr"])             # stop di bawah swing low terdekat
    stop_dist = min(max(raw, 1.0 * feat["atr"]), 1.25 * cfg["strategy"]["atr_mult"] * feat["atr"])
    target = max(feat["breakout_high"], feat["close"] + p["target_atr"] * feat["atr"])
    return _build(name, feat, stop_dist, target, "pullback ke SMA cepat dalam tren naik", cfg, regime)


def mean_reversion(feat: dict, ctx: dict, cfg: dict) -> StrategySignal:
    name, regime = "mean_reversion", ctx.get("regime", "")
    p = {"max_fast_slow_pct": 1.0, "rsi_max": 32, "near_low_pct": 1.0, "min_regime_gap_pct": -3.0, **_params(cfg, name)}
    if (bad := _need(name, feat, regime, "range_low", "sma_fast", "fast_slow_pct", "regime_gap_pct")) is not None:
        return bad
    checks = {
        "pasar sideways": regime == "sideways" and abs(feat["fast_slow_pct"]) <= p["max_fast_slow_pct"],
        "tidak runtuh dari rezim": feat["regime_gap_pct"] >= p["min_regime_gap_pct"],
        "RSI jenuh jual": feat["rsi"] <= p["rsi_max"],
        "dekat dasar rentang": feat["close"] <= feat["range_low"] * (1 + p["near_low_pct"] / 100),
    }
    failed = [k for k, ok in checks.items() if not ok]
    if failed:
        return _hold(name, "syarat gagal: " + ", ".join(failed), regime)
    stop_dist = max(feat["close"] - (feat["range_low"] - 0.5 * feat["atr"]), 1.0 * feat["atr"])
    return _build(name, feat, stop_dist, feat["sma_fast"], "mean-reversion di dasar rentang sideways", cfg, regime)


def rotasi(feat: dict, ctx: dict, cfg: dict) -> StrategySignal:
    name, regime = "rotasi", ctx.get("regime", "")
    p = {"rs_rank_min": 75.0, "rs_min_pct": 3.0, "pullback_max_pct": 3.5, "stop_atr": 1.8, "target_atr": 3.2, **_params(cfg, name)}
    if (bad := _need(name, feat, regime, "pullback_to_fast_pct")) is not None:
        return bad
    rank, rs = ctx.get("rs_rank"), ctx.get("rs_pct")
    rs_ready = isinstance(rank, (int, float)) and isinstance(rs, (int, float))
    checks = {
        "rezim tren naik": regime == "tren_naik",
        "kekuatan relatif vs BTC tersedia": rs_ready,
    }
    if all(checks.values()) and isinstance(rank, (int, float)) and isinstance(rs, (int, float)):
        checks.update({
            "peringkat kekuatan relatif teratas": rank >= p["rs_rank_min"],
            "lebih kuat dari BTC": rs >= p["rs_min_pct"],
            "dekat SMA cepat (bukan mengejar)": 0 <= feat["pullback_to_fast_pct"] <= p["pullback_max_pct"],
            "RSI sehat": 48 <= feat["rsi"] <= 70,
        })
    failed = [k for k, ok in checks.items() if not ok]
    if failed:
        return _hold(name, "syarat gagal: " + ", ".join(failed), regime)
    return _build(name, feat, p["stop_atr"] * feat["atr"], feat["close"] + p["target_atr"] * feat["atr"],
                  f"rotasi ke pasangan terkuat (RS {rs:+.1f} poin vs BTC)", cfg, regime)


def ekspansi_volatilitas(feat: dict, ctx: dict, cfg: dict) -> StrategySignal:
    name, regime = "ekspansi_volatilitas", ctx.get("regime", "")
    p = {"min_squeeze": 4, "min_volume_ratio": 1.5, "stop_atr": 1.5, "target_atr": 3.5, **_params(cfg, name)}
    if (bad := _need(name, feat, regime, "squeeze_prev", "breakout_high", "volume_ratio_20")) is not None:
        return bad
    checks = {
        "bukan rezim turun": regime in ("tren_naik", "sideways"),
        "kompresi volatilitas sebelumnya": feat["squeeze_prev"] >= p["min_squeeze"],
        "breakout rentang": feat["close"] >= feat["breakout_high"],
        "volume ekspansi": feat["volume_ratio_20"] >= p["min_volume_ratio"],
        "RSI tidak ekstrem": feat["rsi"] < cfg["strategy"]["rsi_max"],
    }
    failed = [k for k, ok in checks.items() if not ok]
    if failed:
        return _hold(name, "syarat gagal: " + ", ".join(failed), regime)
    return _build(name, feat, p["stop_atr"] * feat["atr"], feat["close"] + p["target_atr"] * feat["atr"],
                  "ekspansi volatilitas setelah kompresi", cfg, regime)


STRATEGIES = {"tren": tren, "pullback": pullback, "mean_reversion": mean_reversion, "rotasi": rotasi,
              "ekspansi_volatilitas": ekspansi_volatilitas}


def evaluate(name: str, feat: dict, ctx: dict, cfg: dict) -> StrategySignal:
    return STRATEGIES[name](feat, ctx, cfg)


def candidates_for_regime(feat: dict, ctx: dict, cfg: dict, enabled=None, disabled=()) -> list[StrategySignal]:
    """Sinyal BUY dari strategi yang berlaku pada rezim ini (dipilih Python, bukan AI)."""
    names = REGIME_STRATEGIES.get(ctx.get("regime", ""), ())
    allowed = set(enabled) if enabled is not None else set(STRATEGIES)
    out = []
    for name in names:
        if name in allowed and name not in disabled:
            sig = evaluate(name, feat, ctx, cfg)
            if sig.action == "buy":
                out.append(sig)
    return out
