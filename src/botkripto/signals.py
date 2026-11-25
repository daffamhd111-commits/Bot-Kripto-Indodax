"""Sinyal deterministik (tanpa LLM): trend-following lambat dengan filter rezim."""
from dataclasses import dataclass, field
import pandas as pd
from .indicators import sma, atr, rsi


@dataclass
class Signal:
    action: str            # buy | sell | hold
    price: float = 0.0
    stop_price: float = 0.0
    stop_pct: float = 0.0  # pecahan (0.03 = 3%)
    atr_pct: float = 0.0   # pecahan
    reason: str = ""
    indicators: dict = field(default_factory=dict)


def evaluate(df: pd.DataFrame, cfg: dict, in_position: bool = False) -> Signal:
    s = cfg["strategy"]
    need = s["regime"] + 2
    if len(df) < need:
        return Signal("hold", reason=f"data kurang ({len(df)}<{need} candle)")
    close = df["close"]
    f, sl, rg = sma(close, s["fast"]), sma(close, s["slow"]), sma(close, s["regime"])
    a, r = atr(df, s["atr_n"]), rsi(close, 14)
    price = float(close.iloc[-1])
    ind = {
        "close": price, "sma_fast": float(f.iloc[-1]), "sma_slow": float(sl.iloc[-1]),
        "sma_regime": float(rg.iloc[-1]), "atr": float(a.iloc[-1]), "rsi": float(r.iloc[-1]),
    }
    if in_position:
        if price < ind["sma_fast"]:
            return Signal("sell", price=price, reason="close di bawah SMA cepat", indicators=ind)
        return Signal("hold", price=price, reason="posisi dipertahankan", indicators=ind)

    hi = float(df["high"].iloc[-(s["breakout"] + 1):-1].max())
    ind["breakout_high"] = hi
    checks = {
        "di atas SMA rezim": price > ind["sma_regime"],
        "SMA cepat > SMA lambat": ind["sma_fast"] > ind["sma_slow"],
        "breakout": price >= hi,
        "RSI tidak ekstrem": ind["rsi"] < s["rsi_max"],
    }
    failed = [k for k, v in checks.items() if not v]
    if failed:
        return Signal("hold", price=price, reason="syarat gagal: " + ", ".join(failed), indicators=ind)
    atr_pct = ind["atr"] / price
    stop_pct = max(s["atr_mult"] * atr_pct, s["min_stop_pct"] / 100)
    if stop_pct > s["max_stop_pct"] / 100:
        return Signal("hold", price=price, reason=f"terlalu volatil (stop {stop_pct:.1%})", indicators=ind)
    return Signal("buy", price=price, stop_price=price * (1 - stop_pct), stop_pct=stop_pct,
                  atr_pct=atr_pct, reason="trend + breakout", indicators=ind)


def candidate_metrics(df: pd.DataFrame, cfg: dict, sig: Signal | None = None) -> dict:
    """Ringkasan kandidat yang deterministik dan dapat diaudit.

    Ini bukan prediksi harga. Skor hanya dipakai untuk mengurutkan sinyal yang
    sudah lolos aturan entry; model AI tidak boleh mengubah nilai pasar atau
    mengarang metrik baru.
    """
    sig = sig or evaluate(df, cfg, False)
    if sig.action != "buy" or not sig.indicators:
        return {"score": 0.0, "eligible": False, "reason": sig.reason}
    ind = sig.indicators
    price = max(float(ind["close"]), 1e-12)
    closes = df["close"]
    lookback = min(20, len(closes) - 1)
    momentum = (price / float(closes.iloc[-1 - lookback]) - 1) * 100 if lookback else 0.0
    volume_ma = float(df["volume"].iloc[-21:-1].mean()) if len(df) > 21 else float(df["volume"].mean())
    volume_ratio = float(df["volume"].iloc[-1]) / max(volume_ma, 1e-12)
    fast_slow = (float(ind["sma_fast"]) / max(float(ind["sma_slow"]), 1e-12) - 1) * 100
    regime_gap = (price / max(float(ind["sma_regime"]), 1e-12) - 1) * 100
    # Skor 0--100: trend dan risiko lebih berbobot daripada volume. Semua
    # komponen dibatasi agar sebuah lonjakan tunggal tidak mendominasi ranking.
    score = (
        min(max(fast_slow, 0.0) / 3.0, 1.0) * 25
        + min(max(regime_gap, 0.0) / 8.0, 1.0) * 25
        + min(max(momentum, 0.0) / 10.0, 1.0) * 20
        + min(max(volume_ratio - 1.0, 0.0) / 2.0, 1.0) * 15
        + min(max((6.0 - sig.stop_pct * 100) / 5.0, 0.0), 1.0) * 15
    )
    return {
        "score": round(float(score), 2), "eligible": True,
        "trend_fast_slow_pct": round(fast_slow, 3),
        "trend_regime_pct": round(regime_gap, 3),
        "momentum_20_pct": round(momentum, 3),
        "volume_ratio_20": round(volume_ratio, 3),
        "atr_pct": round(sig.atr_pct * 100, 3),
        "stop_pct": round(sig.stop_pct * 100, 3),
        "rsi": round(float(ind["rsi"]), 2),
    }
