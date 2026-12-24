"""Penilai kegunaan forecast pada data historis (BUKAN strategi, BUKAN sinyal).

Forecast produksi berasal dari parlemen/scanner AI. Tanpa kunci AI, alat ini
menjawab pertanyaan: "apakah struktur forecast (arah, target, invalidasi,
horizon) punya nilai setelah biaya?" dengan aturan deterministik dari data masa
lalu, sehingga hasilnya dapat diulang.

Batasan jujur:
- Ini BUKAN model AI dan BUKAN strategi trading.
- Tidak dipakai `runner`, tidak menyentuh order, dan tidak mengubah pagar risiko.
- Hasil historis bukan bukti performa masa depan; aturan yang punya edge
  historis tetap wajib diuji forward dengan sampel cukup.
"""
from __future__ import annotations

from typing import Any, Iterable

import numpy as np
import pandas as pd

LOOKBACK = 24
ATR_N = 14
HORIZON = 24
TARGET_PCT = 5.0
STOP_PCT = 2.0
BAND = 1.0
MIN_SAMPLE = 30
TARGET_COST_MULTIPLE = 3.0


def _finite(value: Any) -> float | None:
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return number if np.isfinite(number) else None


def _atr(high: np.ndarray, low: np.ndarray, close: np.ndarray, n: int = ATR_N) -> np.ndarray:
    """ATR sederhana (rata-rata true range) tanpa mengubah data masukan."""
    out = np.full(len(close), np.nan)
    if len(close) < n + 1:
        return out
    prev = close[:-1]
    tr = np.maximum(high[1:] - low[1:],
                    np.maximum(np.abs(high[1:] - prev), np.abs(low[1:] - prev)))
    out[1:] = pd.Series(tr).rolling(n).mean().to_numpy()
    return out


def median_atr_pct(df: pd.DataFrame, atr_n: int = ATR_N) -> float | None:
    """Median ATR relatif terhadap harga; dipakai untuk membandingkan biaya."""
    close, high, low = _arrays(df)
    if len(close) < atr_n + 2:
        return None
    atr = _atr(high, low, close, atr_n)
    rel = atr / close
    rel = rel[np.isfinite(rel)]
    return float(np.median(rel)) if len(rel) else None


def _arrays(df: pd.DataFrame) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    missing = [name for name in ("high", "low", "close") if name not in df.columns]
    if missing:
        raise ValueError(f"kolom wajib tidak ada: {', '.join(missing)}")
    close = pd.to_numeric(df["close"], errors="coerce").to_numpy(dtype=float)
    high = pd.to_numeric(df["high"], errors="coerce").to_numpy(dtype=float)
    low = pd.to_numeric(df["low"], errors="coerce").to_numpy(dtype=float)
    return close, high, low


def base_rate(close: np.ndarray, horizon: int, arah: str, lookback: int = LOOKBACK) -> float | None:
    """Peluang arah terjadi tanpa forecast, pada semua bar yang tersedia."""
    if arah not in ("NAIK", "TURUN") or horizon <= 0:
        return None
    start, stop = lookback, len(close) - horizon
    if stop <= start:
        return None
    ret = close[start + horizon:] / close[start:stop] - 1.0
    if not np.all(np.isfinite(ret)):
        return None
    return float(np.mean(ret > 0)) if arah == "NAIK" else float(np.mean(ret < 0))


def _forecast_at(close: np.ndarray, atr: np.ndarray, i: int, mode: str,
                 target_pct: float, stop_pct: float, band: float,
                 lookback: int) -> dict | None:
    if i < lookback or i >= len(close) or close[i] <= 0 or not np.isfinite(atr[i]):
        return None
    ret = close[i] / close[i - lookback] - 1.0
    atr_frac = atr[i] / close[i]
    if not np.isfinite(ret) or not np.isfinite(atr_frac) or atr_frac <= 0:
        return None
    if mode == "momentum":
        arah = "NAIK" if ret > band * atr_frac else ("TURUN" if ret < -band * atr_frac else "SAMPING")
    elif mode == "meanrev":
        arah = "TURUN" if ret > band * atr_frac else ("NAIK" if ret < -band * atr_frac else "SAMPING")
    else:
        raise ValueError("mode harus 'momentum' atau 'meanrev'")
    entry = float(close[i])
    target_frac, stop_frac = target_pct / 100.0, stop_pct / 100.0
    if arah == "NAIK":
        target, invalid = entry * (1 + target_frac), entry * (1 - stop_frac)
    elif arah == "TURUN":
        target, invalid = entry * (1 - target_frac), entry * (1 + stop_frac)
    else:
        target, invalid = entry * (1 + target_frac), entry * (1 - stop_frac)
    return {"arah": arah, "entry": entry, "target": target, "invalid": invalid}


def _simulate(high: np.ndarray, low: np.ndarray, close: np.ndarray, i: int,
              forecast: dict, horizon: int) -> tuple[float, int, str] | None:
    """Jalankan target/invalidasi pada candle berikutnya; stop didahulukan (konservatif)."""
    arah = forecast["arah"]
    entry, target, invalid = forecast["entry"], forecast["target"], forecast["invalid"]
    end = min(i + horizon, len(close) - 1)
    if end <= i:
        return None
    for j in range(i + 1, end + 1):
        if arah == "NAIK":
            if low[j] <= invalid:
                return float(invalid), j - i, "invalid"
            if high[j] >= target:
                return float(target), j - i, "target"
        elif arah == "TURUN":
            if high[j] >= invalid:
                return float(invalid), j - i, "invalid"
            if low[j] <= target:
                return float(target), j - i, "target"
        else:  # SAMPING: dievaluasi sebagai rentang, bukan trade arah
            if high[j] >= target:
                return float(target), j - i, "target"
            if low[j] <= invalid:
                return float(invalid), j - i, "invalid"
    return float(close[end]), end - i, "horizon"


def _r_multiple(forecast: dict, exit_price: float, roundtrip: float) -> float | None:
    entry, invalid = forecast["entry"], forecast["invalid"]
    risk = abs(entry - invalid)
    if risk <= 0 or not np.isfinite(risk):
        return None
    gross = (exit_price - entry) if forecast["arah"] == "NAIK" else (entry - exit_price)
    return float((gross - entry * roundtrip) / risk)


def _empty(mode: str, horizon: int, target_pct: float, stop_pct: float,
           roundtrip: float, n_samping: int = 0) -> dict:
    return {
        "mode": mode, "n_dir": 0, "n_samping": n_samping, "n_naik": 0, "n_turun": 0,
        "acc": None, "base": None, "edge": None, "avg_r": None, "win_rate": None,
        "target_hit": None, "invalid_hit": None, "horizon_exit": None,
        "target_cukup": _target_cukup(target_pct, roundtrip),
        "cost_to_target": _cost_to_target(target_pct, roundtrip),
        "horizon": horizon, "target_pct": target_pct, "stop_pct": stop_pct,
        "roundtrip": roundtrip, "alasan": None,
    }


def _target_cukup(target_pct: float, roundtrip: float) -> bool:
    if roundtrip <= 0:
        return True
    return target_pct / 100.0 >= TARGET_COST_MULTIPLE * roundtrip


def _cost_to_target(target_pct: float, roundtrip: float) -> float | None:
    target_frac = target_pct / 100.0
    return roundtrip / target_frac if target_frac > 0 else None


def run_rule(df: pd.DataFrame, mode: str = "meanrev", horizon: int = HORIZON,
             target_pct: float = TARGET_PCT, stop_pct: float = STOP_PCT,
             band: float = BAND, roundtrip: float = 0.0105,
             lookback: int = LOOKBACK, atr_n: int = ATR_N) -> dict:
    """Jalankan satu aturan forecast pada satu DataFrame dan kembalikan metrik.

    `target_pct`/`stop_pct` dalam persen; `roundtrip` dalam fraksi (0,0105 = 1,05%).
    """
    if mode not in ("momentum", "meanrev"):
        raise ValueError("mode harus 'momentum' atau 'meanrev'")
    if horizon <= 0:
        raise ValueError("horizon harus > 0")
    if target_pct <= 0 or stop_pct <= 0:
        raise ValueError("target_pct dan stop_pct harus > 0")
    if roundtrip < 0:
        raise ValueError("roundtrip tidak boleh negatif")
    close, high, low = _arrays(df)
    result = _empty(mode, horizon, target_pct, stop_pct, roundtrip)
    if len(close) < lookback + horizon + 2 or not (
            np.all(np.isfinite(close)) and np.all(np.isfinite(high)) and np.all(np.isfinite(low))):
        result["alasan"] = f"data tidak cukup/valid ({len(close)} bar)"
        return result
    atr = _atr(high, low, close, atr_n)
    base = {arah: base_rate(close, horizon, arah, lookback) for arah in ("NAIK", "TURUN")}
    rows: list[dict] = []
    n_samping = 0
    # Hindari bias right-censoring: hanya evaluasi bar yang masih memiliki `horizon` candle penuh ke depan
    # sehingga konsisten dengan jendela `base_rate()`.
    for i in range(lookback, len(close) - horizon):
        forecast = _forecast_at(close, atr, i, mode, target_pct, stop_pct, band, lookback)
        if forecast is None:
            continue
        if forecast["arah"] == "SAMPING":
            n_samping += 1
            continue
        simulated = _simulate(high, low, close, i, forecast, horizon)
        if simulated is None:
            continue
        exit_price, _, barrier = simulated
        end = min(i + horizon, len(close) - 1)
        ret_h = close[end] / close[i] - 1.0
        correct = ret_h > 0 if forecast["arah"] == "NAIK" else ret_h < 0
        rows.append({"arah": forecast["arah"], "benar": bool(correct), "barrier": barrier,
                     "r": _r_multiple(forecast, exit_price, roundtrip)})
    n_dir = len(rows)
    if n_dir == 0:
        result["n_samping"] = n_samping
        result["alasan"] = "tidak ada forecast arah pada data ini"
        return result
    n_naik = sum(1 for row in rows if row["arah"] == "NAIK")
    n_turun = n_dir - n_naik
    acc = sum(1 for row in rows if row["benar"]) / n_dir
    base_values = [base["NAIK"]] * n_naik + [base["TURUN"]] * n_turun
    base_valid = [value for value in base_values if value is not None]
    base_weighted = float(np.mean(base_valid)) if base_valid else None
    r_values = [row["r"] for row in rows if row["r"] is not None]
    result.update({
        "n_dir": n_dir, "n_samping": n_samping, "n_naik": n_naik, "n_turun": n_turun,
        "acc": round(float(acc), 4),
        "base": round(base_weighted, 4) if base_weighted is not None else None,
        "edge": round(float(acc - base_weighted), 4) if base_weighted is not None else None,
        "avg_r": round(float(np.mean(r_values)), 4) if r_values else None,
        "win_rate": round(float(np.mean([value > 0 for value in r_values])), 4) if r_values else None,
        "target_hit": round(sum(1 for row in rows if row["barrier"] == "target") / n_dir, 4),
        "invalid_hit": round(sum(1 for row in rows if row["barrier"] == "invalid") / n_dir, 4),
        "horizon_exit": round(sum(1 for row in rows if row["barrier"] == "horizon") / n_dir, 4),
    })
    return result


def aggregate(results: Iterable[dict], min_sample: int = MIN_SAMPLE) -> dict:
    """Gabungkan hasil per pair (weighted by n_dir) dan beri verdict konservatif."""
    items = [row for row in results if isinstance(row, dict) and int(row.get("n_dir") or 0) > 0]
    pairs_total = len(items)
    n_dir = sum(int(row["n_dir"]) for row in items)
    if n_dir == 0:
        return {"n_dir": 0, "pairs": pairs_total, "pairs_r_pos": 0, "pairs_edge_pos": 0,
                "acc": None, "base": None, "edge": None, "avg_r": None, "win_rate": None,
                "target_hit": None, "invalid_hit": None, "horizon_exit": None,
                "verdict": "belum_cukup_sampel", "min_sampel": min_sample}

    def weighted(key: str) -> float | None:
        values = [(row[key], int(row["n_dir"])) for row in items if row.get(key) is not None]
        total = sum(weight for _, weight in values)
        return float(sum(value * weight for value, weight in values) / total) if total else None

    acc = weighted("acc")
    base = weighted("base")
    edge = weighted("edge")
    avg_r = weighted("avg_r")
    pairs_r_pos = sum(1 for row in items if (_finite(row.get("avg_r")) or 0) > 0)
    pairs_edge_pos = sum(1 for row in items if (_finite(row.get("edge")) or 0) > 0)
    if n_dir < max(1, min_sample):
        verdict = "belum_cukup_sampel"
    elif ((edge or 0) > 0 and (avg_r or 0) > 0
          and pairs_r_pos >= max(1, (pairs_total + 1) // 2)):
        verdict = "layak_diuji_lanjut"
    else:
        verdict = "tidak_terbukti"
    win_rate = weighted("win_rate")
    target_hit = weighted("target_hit")
    invalid_hit = weighted("invalid_hit")
    horizon_exit = weighted("horizon_exit")
    return {
        "n_dir": n_dir, "pairs": pairs_total, "pairs_r_pos": pairs_r_pos,
        "pairs_edge_pos": pairs_edge_pos,
        "acc": round(acc, 4) if acc is not None else None,
        "base": round(base, 4) if base is not None else None,
        "edge": round(edge, 4) if edge is not None else None,
        "avg_r": round(avg_r, 4) if avg_r is not None else None,
        "win_rate": round(win_rate, 4) if win_rate is not None else None,
        "target_hit": round(target_hit, 4) if target_hit is not None else None,
        "invalid_hit": round(invalid_hit, 4) if invalid_hit is not None else None,
        "horizon_exit": round(horizon_exit, 4) if horizon_exit is not None else None,
        "verdict": verdict, "min_sampel": min_sample,
    }


def verdict_text(verdict: str) -> str:
    """Penjelasan verdict; sengaja tidak pernah menyebut 'terbukti untung'."""
    return {
        "belum_cukup_sampel": "Sampel belum cukup; jangan menyimpulkan kegunaan forecast.",
        "tidak_terbukti": ("Forecast belum terbukti berguna: edge arah dan/atau R bersih tidak positif "
                           "setelah biaya. Jangan jadikan dasar entry."),
        "layak_diuji_lanjut": ("Aturan ini menunjukkan edge historis, tetapi bukan bukti AI dan wajib diuji "
                               "forward dengan sampel >= 30 sebelum dipercaya."),
    }.get(verdict, "Status tidak dikenal.")
