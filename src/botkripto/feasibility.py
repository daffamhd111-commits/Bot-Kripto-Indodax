"""Kelayakan modal (Arsitektur v2, bagian 9 #5): apakah ukuran order cukup di atas minimum order dan apakah biaya
tidak menggerus rasio untung-rugi? Menjawab "modal kecil, order sering di bawah minimum / RR tergerus biaya".
Semua angka dari config; tidak ada jaringan."""
from __future__ import annotations

import copy

from . import guard
from .config import cost_fractions


def check_modal(cfg: dict, stops_pct=(1.5, 2.0, 3.0, 4.0, 6.0)) -> dict:
    r = cfg["risk"]
    c = cost_fractions(cfg)
    rt = c["roundtrip"]
    capital, min_order = float(cfg["capital_idr"]), float(r["min_order_idr"])
    hard = float(r["max_total_loss_idr"]) * float(r["hard_stop_buffer"])
    gap = float(r.get("gap_tolerance_pct", 0) or 0)
    exposure_cap = float(r["max_exposure_pct"]) * capital
    gap_cap = guard.max_gap_amount(hard, 0.0, gap, rt) if gap > 0 else float("inf")
    rows = []
    for stop in stops_pct:
        sp = stop / 100.0
        full = guard.position_amount(float(r["risk_per_trade_idr"]), sp, rt)
        minimum = guard.position_amount(float(r.get("min_sample_risk_idr", 3000)), sp, rt)
        size_full, size_min = min(full, exposure_cap, gap_cap), min(minimum, exposure_cap, gap_cap)
        need_target = float(r.get("min_rr_entry", 1.8)) * (sp + rt) + rt          # target minimum (bagian dari harga) agar RR bersih lolos
        rows.append({"stop_pct": stop, "ukuran_penuh_idr": round(size_full), "ukuran_minimum_idr": round(size_min),
                     "penuh_di_atas_min_order": size_full >= min_order, "minimum_di_atas_min_order": size_min >= min_order,
                     "target_minimum_pct": round(need_target * 100, 2),
                     "atr_pct_minimum_untuk_target_4atr": round(need_target * 100 / 4, 2)})
    notes = []
    if rt * 100 >= 0.8:
        notes.append(f"Biaya putaran {rt * 100:.2f}% (fee+pajak+slippage, nilai config) memakan banyak edge: target harus >= "
                     f"{rows[1]['target_minimum_pct']}% untuk stop 2%. Setup kecil hampir selalu gugur di pagar RR.")
    if not any(row["minimum_di_atas_min_order"] for row in rows):
        notes.append("Ukuran minimum (sampel < min_sample_trades) selalu di bawah minimum order: bot tidak akan pernah entri. "
                     "Naikkan min_sample_risk_idr atau turunkan min_order_idr SESUAI aturan Indodax (verifikasi di akun).")
    if gap_cap < min_order:
        notes.append("Batas gap membuat ukuran di bawah minimum order: modal/anggaran rugi terlalu kecil untuk gap_tolerance_pct ini.")
    if hard / max(capital, 1) > 0.1:
        notes.append(f"Batas keras Rp{hard:,.0f} = {hard / capital:.0%} dari modal: rugi sebesar itu sudah dianggap batas.")
    return {"modal_idr": capital, "min_order_idr": min_order, "biaya_putaran_pct": round(rt * 100, 3),
            "batas_ukuran_eksposur_idr": round(exposure_cap), "batas_ukuran_gap_idr": None if gap_cap == float("inf") else round(gap_cap),
            "baris": rows, "catatan": notes,
            "peringatan": ("fee taker resmi 0,20% (Indodax, 2026-12-13) tetapi config memakai 0,30% konservatif; "
                           "minimum order resmi Rp10.000 tetapi bot memakai Rp50.000; tarif pajak penjualan BELUM "
                           "diverifikasi ulang — cocokkan dengan Profil akun Indodax sebelum percaya angka ini")}


def format_text(result: dict) -> str:
    lines = [f"Modal Rp{result['modal_idr']:,.0f} | min order Rp{result['min_order_idr']:,.0f} | biaya putaran {result['biaya_putaran_pct']}%",
             f"Batas ukuran: eksposur Rp{result['batas_ukuran_eksposur_idr']:,} | gap Rp{result['batas_ukuran_gap_idr']:,}"
             if result["batas_ukuran_gap_idr"] is not None else f"Batas ukuran eksposur Rp{result['batas_ukuran_eksposur_idr']:,}",
             "stop%  ukuran-penuh  ukuran-min  >=min-order(penuh/min)  target-min%  ATR%-min(target 4xATR)"]
    for row in result["baris"]:
        lines.append(f"{row['stop_pct']:>4}   {row['ukuran_penuh_idr']:>12,}  {row['ukuran_minimum_idr']:>9,}  "
                     f"{'ya' if row['penuh_di_atas_min_order'] else 'TIDAK':>8}/{'ya' if row['minimum_di_atas_min_order'] else 'TIDAK':<6}"
                     f"  {row['target_minimum_pct']:>10}  {row['atr_pct_minimum_untuk_target_4atr']:>12}")
    lines += ["- " + n for n in result["catatan"]] + [result["peringatan"]]
    return "\n".join(lines)
