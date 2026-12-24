"""Audit Parlemen AI: apakah veto parlemen benar, dan apa pelajaran dari kesalahan masa lalu.

Tanpa evaluasi ini tidak diketahui apakah parlemen menambah nilai atau hanya mengurangi jumlah trade.
Hanya membaca/menulis log audit (tabel `decisions`); tidak menyentuh posisi, risiko, atau order.
"""
import math
import time
from typing import Any, cast

import pandas as pd

from .config import cost_fractions


def _finite(value) -> float | None:
    if isinstance(value, bool):
        return None
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return number if math.isfinite(number) else None


def _pick_value(data: dict, *keys):
    for key in keys:
        value = data.get(key)
        if value is not None:
            return value
    return None


def evaluate_forecast(forecast: dict | None, entry: float, exit_price: float,
                      r_multiple: float | None = None, elapsed_hours: float | None = None) -> dict:
    """Nilai rencana/forecast terhadap hasil nyata: arah benar/salah + imbalan R aktual.

    Alasan/level forecast tidak pernah mengubah order; fungsi ini hanya untuk pembelajaran.
    `elapsed_hours` (bila ada) dipakai untuk memeriksa apakah hasil terjadi dalam horizon forecast.
    """
    if not isinstance(forecast, dict):
        return {}
    arah = str(_pick_value(forecast, "arah", "forecast_arah") or "").strip().upper()
    if arah not in ("NAIK", "TURUN", "SAMPING"):
        return {}
    entry_f, exit_f = _finite(entry), _finite(exit_price)
    if entry_f is None or exit_f is None or entry_f <= 0 or exit_f <= 0:
        return {}
    target = _finite(_pick_value(forecast, "target_harga", "forecast_target_harga"))
    invalid = _finite(_pick_value(forecast, "invalidasi_harga", "forecast_invalidasi_harga"))
    if target is not None and target <= 0:
        target = None
    if invalid is not None and invalid <= 0:
        invalid = None
    horizon = _finite(_pick_value(forecast, "horizon_jam", "forecast_horizon_jam"))
    keyakinan = _finite(_pick_value(forecast, "keyakinan", "confidence", "forecast_keyakinan"))
    if keyakinan is not None and not 0.0 <= keyakinan <= 1.0:
        keyakinan = None
    source = _pick_value(forecast, "sumber", "forecast_sumber") or "tidak_diketahui"
    source_text = str(source).strip()[:40] or "tidak_diketahui"
    ret_pct = (exit_f / entry_f - 1.0) * 100.0
    if arah == "NAIK":
        correct = exit_f > entry_f
        target_hit = target is not None and exit_f >= target
        invalid_hit = invalid is not None and exit_f <= invalid
    elif arah == "TURUN":
        correct = exit_f < entry_f
        target_hit = target is not None and exit_f <= target
        invalid_hit = invalid is not None and exit_f >= invalid
    else:  # SAMPING: benar bila keluar di dalam rentang invalidasi..target, atau perubahan <= 2%
        if target is not None and invalid is not None and invalid < target:
            correct = invalid <= exit_f <= target
            target_hit = exit_f >= target
            invalid_hit = exit_f <= invalid
        else:
            correct = abs(ret_pct) <= 2.0
            target_hit = False
            invalid_hit = not correct
    r_value = _finite(r_multiple)
    elapsed = _finite(elapsed_hours)
    horizon_met = None
    if elapsed is not None and horizon is not None and horizon > 0:
        horizon_met = elapsed <= horizon + 1e-9
    return {
        "forecast_arah": arah,
        "forecast_sumber": source_text,
        "forecast_horizon_jam": horizon,
        "forecast_keyakinan": round(keyakinan, 4) if keyakinan is not None else None,
        "forecast_target_harga": target,
        "forecast_invalidasi_harga": invalid,
        "forecast_arah_benar": correct,
        "forecast_target_tercapai": target_hit,
        "forecast_invalidasi_tercapai": invalid_hit,
        "forecast_horizon_terpenuhi": horizon_met,
        "forecast_elapsed_hours": round(elapsed, 3) if elapsed is not None else None,
        "forecast_correct": correct,
        "actual_return_pct": round(ret_pct, 3),
        "r_multiple": round(r_value, 3) if r_value is not None else None,
    }


def record_veto(store, pair: str, sig, price: float, reason: str, session: dict | None = None) -> None:
    """Catat sinyal BUY yang diveto agar hasil hipotetisnya dapat dinilai kemudian."""
    reward = 2 * sig.atr_pct
    reason_text = reason if isinstance(reason, str) else str(reason)
    forecast = (session or {}).get("forecast")
    if not isinstance(forecast, dict):
        forecast = {}
    store.log(pair, "veto_audit", {
        "price": price, "signal_price": sig.price, "stop": sig.stop_price,
        "target": price * (1 + reward), "reason": reason_text[:300],
        "decision": (session or {}).get("decision"), "rounds": (session or {}).get("rounds"),
        "majelis_ganda": (session or {}).get("majelis_ganda"), "vendors": (session or {}).get("vendors"),
        "forecast": forecast,
    })


def simulate(df: pd.DataFrame, after_ts: float, stop: float, target: float, entry: float,
             roundtrip: float, horizon_hours: float) -> dict | None:
    """Andaikan BUY dilakukan saat veto. Stop dan target pada candle yang sama = stop lebih dulu (konservatif)."""
    start = pd.Timestamp(after_ts, unit="s", tz="UTC")
    window = df[(df.index >= start) & (df.index <= start + pd.Timedelta(hours=horizon_hours))]
    if window.empty:
        return None
    for stamp, row in window.iterrows():
        exit_ts = float(pd.Timestamp(cast(Any, stamp)).timestamp())
        if float(row["low"]) <= stop:
            return {"result": "stop_first", "hyp_pnl_pct": round((stop / entry - 1 - roundtrip) * 100, 3),
                    "veto_correct": True, "exit_price": float(stop), "exit_ts": exit_ts}
        if float(row["high"]) >= target:
            return {"result": "target_first", "hyp_pnl_pct": round((target / entry - 1 - roundtrip) * 100, 3),
                    "veto_correct": False, "exit_price": float(target), "exit_ts": exit_ts}
    last_close = float(window["close"].iloc[-1])
    ret = last_close / entry - 1 - roundtrip
    return {"result": "horizon", "hyp_pnl_pct": round(ret * 100, 3), "veto_correct": ret <= 0,
            "exit_price": last_close,
            "exit_ts": float(pd.Timestamp(cast(Any, window.index[-1])).timestamp())}


def evaluate_pending(store, market, cfg: dict, now: float | None = None, max_per_call: int = 2,
                     parliament=None) -> int:
    """Nilai veto yang horizon-nya sudah lewat. Dibatasi agar tidak membebani API; aman dari kegagalan.
    Jika parliament diberikan, bobot fraksi diperbarui berdasarkan hasil evaluasi (skor Brier)."""
    now = now or time.time()
    acfg = cfg.get("parliament", {})
    horizon = float(acfg.get("audit_horizon_hours", 48))
    roundtrip = cost_fractions(cfg)["roundtrip"]
    done = {p["ref"] for _, _, _, p in store.decisions("veto_outcome", 1000)}
    pending = [a for a in reversed(store.decisions("veto_audit", 200))
               if a[0] not in done and now - a[1] >= horizon * 3600][:max_per_call]
    count = 0
    for audit_id, ts, pair, payload in pending:
        try:
            df = market.candles(pair)
            outcome = simulate(df, ts, payload["stop"], payload["target"], payload["price"], roundtrip, horizon)
        except Exception as exc:
            print(f"[audit] evaluasi veto {pair} gagal: {type(exc).__name__}")
            continue
        if outcome is None:
            continue
        forecast = payload.get("forecast") if isinstance(payload, dict) else None
        if isinstance(forecast, dict) and forecast.get("arah"):
            entry_f, stop_f = _finite(payload.get("price")), _finite(payload.get("stop"))
            r_mult = None
            if entry_f is not None and stop_f is not None and entry_f > 0 and stop_f < entry_f:
                risk_frac = (entry_f - stop_f) / entry_f
                r_mult = (float(outcome["hyp_pnl_pct"]) / 100.0) / risk_frac
            exit_ts = _finite(outcome.get("exit_ts"))
            elapsed_hours = (exit_ts - ts) / 3600.0 if exit_ts is not None and exit_ts >= ts else None
            outcome.update(evaluate_forecast(forecast, payload.get("price", 0.0),
                                             outcome.get("exit_price", payload.get("price", 0.0)),
                                             r_mult, elapsed_hours=elapsed_hours))
        store.log(pair, "veto_outcome", {"ref": audit_id, "pair": pair, **outcome})
        # Perbarui bobot fraksi berdasarkan hasil nyata (skor Brier): True bila target tercapai sebelum stop.
        if parliament is not None and hasattr(parliament, "update_faction_weights_from_outcome"):
            if outcome.get("result") in ("target_first", "stop_first"):
                parliament.update_faction_weights_from_outcome(pair, outcome["result"] == "target_first")
        count += 1
    return count


def veto_report(store) -> dict:
    outcomes = [p for _, _, _, p in store.decisions("veto_outcome", 1000)]
    correct = [o for o in outcomes if o.get("veto_correct")]
    wrong = [o for o in outcomes if not o.get("veto_correct")]
    return {
        "veto_dinilai": len(outcomes), "veto_benar": len(correct), "veto_salah": len(wrong),
        "presisi_veto_pct": round(100 * len(correct) / len(outcomes), 1) if outcomes else None,
        "rata2_rugi_dihindari_pct": round(sum(o["hyp_pnl_pct"] for o in correct) / len(correct), 3) if correct else None,
        "rata2_peluang_terlewat_pct": round(sum(o["hyp_pnl_pct"] for o in wrong) / len(wrong), 3) if wrong else None,
        "veto_menunggu_evaluasi": len(store.decisions("veto_audit", 1000)) - len(outcomes),
    }


def _avg(values: list[float]) -> float | None:
    return round(sum(values) / len(values), 3) if values else None


def _bucket_metrics(rows: list[dict]) -> dict:
    correct = [r for r in rows if r.get("forecast_correct")]
    wrong = [r for r in rows if not r.get("forecast_correct")]
    r_all = [v for v in (_finite(r.get("r_multiple")) for r in rows) if v is not None]
    r_ok = [v for v in (_finite(r.get("r_multiple")) for r in correct) if v is not None]
    r_bad = [v for v in (_finite(r.get("r_multiple")) for r in wrong) if v is not None]
    return {
        "dinilai": len(rows), "benar": len(correct), "salah": len(wrong),
        "akurasi_pct": round(100 * len(correct) / len(rows), 1) if rows else None,
        "rata2_r": _avg(r_all),
        "rata2_r_saat_benar": _avg(r_ok),
        "rata2_r_saat_salah": _avg(r_bad),
    }


def forecast_report(store, min_sample: int = 30) -> dict:
    """Akurasi forecast dan imbalan R dari trade nyata (trade_review) + veto hipotetis (veto_outcome)."""
    sources = {
        "veto_outcome": [p for _, _, _, p in store.decisions("veto_outcome", 1000)
                         if isinstance(p, dict) and p.get("forecast_correct") is not None],
        "trade_review": [p for _, _, _, p in store.decisions("trade_review", 1000)
                         if isinstance(p, dict) and p.get("forecast_correct") is not None],
    }
    rows: list[dict] = [row for items in sources.values() for row in items]
    overall = _bucket_metrics(rows)
    per_arah: dict[str, list[dict]] = {}
    per_sumber: dict[str, list[dict]] = {}
    for row in rows:
        arah = str(row.get("forecast_arah") or "?")
        per_arah.setdefault(arah, []).append(row)
        source = row.get("forecast_sumber")
        if not source:
            nested = row.get("forecast")
            source = nested.get("sumber") if isinstance(nested, dict) else None
        sumber = str(source or "tidak_diketahui").strip()[:40] or "tidak_diketahui"
        per_sumber.setdefault(sumber, []).append(row)
    target_rows = [r for r in rows if _finite(r.get("forecast_target_harga")) is not None]
    target_hits = [r for r in target_rows if r.get("forecast_target_tercapai")]
    invalid_rows = [r for r in rows if _finite(r.get("forecast_invalidasi_harga")) is not None]
    invalid_hits = [r for r in invalid_rows if r.get("forecast_invalidasi_tercapai")]
    horizon_rows = [r for r in rows if r.get("forecast_horizon_terpenuhi") is not None]
    horizon_ok = [r for r in horizon_rows if r.get("forecast_horizon_terpenuhi")]
    brier_pairs: list[tuple[float, float]] = []
    for row in rows:
        prob = _finite(_pick_value(row, "forecast_keyakinan", "keyakinan", "confidence"))
        if prob is None and isinstance(row.get("forecast"), dict):
            prob = _finite(_pick_value(row["forecast"], "keyakinan", "confidence", "forecast_keyakinan"))
        if prob is not None and 0.0 <= prob <= 1.0:
            brier_pairs.append((prob, 1.0 if row.get("forecast_correct") else 0.0))
    brier_score = (round(sum((p - y) ** 2 for p, y in brier_pairs) / len(brier_pairs), 4)
                   if brier_pairs else None)
    brier_skill = round(1.0 - brier_score / 0.25, 4) if brier_score is not None else None
    avg_confidence = (round(sum(p for p, _ in brier_pairs) / len(brier_pairs), 4)
                      if brier_pairs else None)
    overconfidence_gap = (round(avg_confidence - (sum(y for _, y in brier_pairs) / len(brier_pairs)), 4)
                          if avg_confidence is not None and brier_pairs else None)
    try:
        limit = max(1, int(cast(Any, min_sample)))
    except (TypeError, ValueError):
        limit = 30
    return {
        "forecast_dinilai": overall["dinilai"],
        "forecast_benar": overall["benar"],
        "forecast_salah": overall["salah"],
        "akurasi_forecast_pct": overall["akurasi_pct"],
        "rata2_r": overall["rata2_r"],
        "rata2_r_saat_benar": overall["rata2_r_saat_benar"],
        "rata2_r_saat_salah": overall["rata2_r_saat_salah"],
        "target_dinilai": len(target_rows),
        "target_tercapai_pct": round(100 * len(target_hits) / len(target_rows), 1) if target_rows else None,
        "invalidasi_dinilai": len(invalid_rows),
        "invalidasi_tercapai_pct": (round(100 * len(invalid_hits) / len(invalid_rows), 1)
                                    if invalid_rows else None),
        "horizon_dinilai": len(horizon_rows),
        "horizon_dipatuhi_pct": round(100 * len(horizon_ok) / len(horizon_rows), 1) if horizon_rows else None,
        "brier_dinilai": len(brier_pairs),
        "brier_score": brier_score,
        "brier_skill": brier_skill,
        "avg_confidence": avg_confidence,
        "overconfidence_gap": overconfidence_gap,
        "per_arah": {name: _bucket_metrics(items) for name, items in per_arah.items()},
        "per_sumber": {name: _bucket_metrics(items) for name, items in per_sumber.items()},
        "sumber": {name: len(items) for name, items in sources.items()},
        "min_sampel": limit,
        "sampel_cukup": len(rows) >= limit,
        "catatan": ("" if len(rows) >= limit else
                    f"Sampel {len(rows)} < {limit}; angka belum cukup untuk menyimpulkan kualitas forecast."),
    }


def build_lessons(store, limit: int = 5) -> list[str]:
    """past_mistakes dari data nyata: trade rugi, veto keliru, forecast meleset (R), dan ulasan thesis."""
    lessons = []
    losing = [t for t in reversed(store.trades()) if t[3] == "sell" and t[7] < 0][:3]
    for _, _, pair, _, price, _, _, pnl, reason in losing:
        lessons.append(f"{pair} ditutup rugi {pnl:,.0f} IDR pada harga {price:,.0f} ({reason})")
    for _, _, pair, p in store.decisions("veto_outcome", 50):
        if len(lessons) >= limit:
            break
        if not p.get("veto_correct"):
            note = ""
            if p.get("forecast_correct") is False:
                r_val = _finite(p.get("r_multiple"))
                note = (f"; forecast {p.get('forecast_arah', '?')} meleset"
                        + (f" (R {r_val:+.2f})" if r_val is not None else ""))
            lessons.append(f"{pair} diveto namun hasil hipotetis {p['hyp_pnl_pct']:+.2f}% "
                           f"({p['result']}){note}: jangan defensif tanpa alasan konkret")
        elif p.get("forecast_correct") is False and len(lessons) < limit:
            r_val = _finite(p.get("r_multiple"))
            r_text = f" (R {r_val:+.2f})" if r_val is not None else ""
            lessons.append(f"Forecast {pair} {p.get('forecast_arah', '?')} meleset{r_text} "
                           f"({p.get('actual_return_pct', '?')}%): periksa ulang dasar rencana")
    for _, _, pair, p in store.decisions("trade_review", 30):
        if len(lessons) >= limit:
            break
        if isinstance(p, dict) and float(p.get("pnl_idr") or 0.0) < 0:
            thesis = str(p.get("thesis") or "")[:100]
            lessons.append(f"Ulasan {pair} rugi {float(p['pnl_idr']):,.0f} IDR ({p.get('exit_reason', '?')}); thesis: {thesis}")
        if isinstance(p, dict) and p.get("forecast_correct") is False and len(lessons) < limit:
            r_val = _finite(p.get("r_multiple"))
            r_text = f" (R {r_val:+.2f})" if r_val is not None else ""
            lessons.append(f"Forecast {pair} {p.get('forecast_arah', '?')} meleset{r_text} "
                           f"({p.get('actual_return_pct', '?')}%): rencana awal tidak terpenuhi")
    return lessons[:limit]
