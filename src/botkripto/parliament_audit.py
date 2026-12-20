"""Audit Parlemen AI: apakah veto parlemen benar, dan apa pelajaran dari kesalahan masa lalu.

Tanpa evaluasi ini tidak diketahui apakah parlemen menambah nilai atau hanya mengurangi jumlah trade.
Hanya membaca/menulis log audit (tabel `decisions`); tidak menyentuh posisi, risiko, atau order.
"""
import time

import pandas as pd

from .config import cost_fractions


def record_veto(store, pair: str, sig, price: float, reason: str, session: dict | None = None) -> None:
    """Catat sinyal BUY yang diveto agar hasil hipotetisnya dapat dinilai kemudian."""
    reward = 2 * sig.atr_pct
    reason_text = reason if isinstance(reason, str) else str(reason)
    store.log(pair, "veto_audit", {
        "price": price, "signal_price": sig.price, "stop": sig.stop_price,
        "target": price * (1 + reward), "reason": reason_text[:300],
        "decision": (session or {}).get("decision"), "rounds": (session or {}).get("rounds"),
        "majelis_ganda": (session or {}).get("majelis_ganda"), "vendors": (session or {}).get("vendors"),
    })


def simulate(df: pd.DataFrame, after_ts: float, stop: float, target: float, entry: float,
             roundtrip: float, horizon_hours: float) -> dict | None:
    """Andaikan BUY dilakukan saat veto. Stop dan target pada candle yang sama = stop lebih dulu (konservatif)."""
    start = pd.Timestamp(after_ts, unit="s", tz="UTC")
    window = df[(df.index >= start) & (df.index <= start + pd.Timedelta(hours=horizon_hours))]
    if window.empty:
        return None
    for _, row in window.iterrows():
        if float(row["low"]) <= stop:
            return {"result": "stop_first", "hyp_pnl_pct": round((stop / entry - 1 - roundtrip) * 100, 3), "veto_correct": True}
        if float(row["high"]) >= target:
            return {"result": "target_first", "hyp_pnl_pct": round((target / entry - 1 - roundtrip) * 100, 3), "veto_correct": False}
    ret = float(window["close"].iloc[-1]) / entry - 1 - roundtrip
    return {"result": "horizon", "hyp_pnl_pct": round(ret * 100, 3), "veto_correct": ret <= 0}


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


def build_lessons(store, limit: int = 5) -> list[str]:
    """past_mistakes dari data nyata: trade rugi, veto yang ternyata salah, dan ulasan thesis rugi."""
    lessons = []
    losing = [t for t in reversed(store.trades()) if t[3] == "sell" and t[7] < 0][:3]
    for _, _, pair, _, price, _, _, pnl, reason in losing:
        lessons.append(f"{pair} ditutup rugi {pnl:,.0f} IDR pada harga {price:,.0f} ({reason})")
    for _, _, pair, p in store.decisions("veto_outcome", 50):
        if not p.get("veto_correct") and len(lessons) < limit:
            lessons.append(f"{pair} diveto namun hasil hipotetis {p['hyp_pnl_pct']:+.2f}% ({p['result']}): "
                           "jangan defensif tanpa alasan konkret")
    for _, _, pair, p in store.decisions("trade_review", 30):
        if len(lessons) >= limit:
            break
        if isinstance(p, dict) and float(p.get("pnl_idr") or 0.0) < 0:
            thesis = str(p.get("thesis") or "")[:100]
            lessons.append(f"Ulasan {pair} rugi {float(p['pnl_idr']):,.0f} IDR ({p.get('exit_reason', '?')}); thesis: {thesis}")
    return lessons[:limit]
