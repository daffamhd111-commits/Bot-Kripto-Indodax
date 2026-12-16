"""Uji stres (Arsitektur v2, bagian 9 #9). Memakai `RiskManager.size_entry` yang ASLI, bukan rumus terpisah.

Skenario: gap turun 10/15/20/30% MELEWATI stop (stop adalah perangkat lunak: bila bot/laptop/internet mati, rugi ditentukan
oleh UKURAN posisi), bursa mati 6 jam, spread 5x lipat, dan kuorum parlemen mati. Hasil melaporkan rugi dibanding batas
absolut (`max_total_loss_idr`) dan batas keras (`hard_stop_buffer`). Pelanggaran dicatat, tidak disembunyikan.
"""
from __future__ import annotations

import copy
from types import SimpleNamespace

from . import guard
from .config import cost_fractions
from .risk import RiskManager
from .signals import Signal
from .store import Position, Store

GAPS = (10, 15, 20, 30)


def _signal(price: float, stop_pct: float, cost: float) -> Signal:
    return Signal(action="buy", price=price, stop_price=price * (1 - stop_pct), stop_pct=stop_pct,
                  atr_pct=max(stop_pct / 2, cost * 2), reason="uji stres", indicators={})


def _fill_positions(cfg: dict, stop_pct: float, n_max: int) -> tuple[list[float], RiskManager, Store]:
    """Buka posisi sampai batas profil, tiap ukuran dari size_entry asli (menyertakan batas gap & sisa anggaran)."""
    store = Store()
    rm = RiskManager(cfg, store)
    cost = cost_fractions(cfg)["roundtrip"]
    amounts: list[float] = []
    for k in range(n_max):
        sig = _signal(100.0, stop_pct, cost)
        dec = rm.size_entry(sig, cfg["capital_idr"] - sum(amounts), len(store.positions()), 0.0, "stres", 100.0, 0.0, 1.0, [])
        if not dec.approved:
            break
        store.open_position(Position(f"P{k}/IDR", dec.idr_amount / 100.0, 100.0, 100.0 * (1 - stop_pct), dec.idr_amount, 0))
        amounts.append(dec.idr_amount)
    return amounts, rm, store


def run(cfg: dict, stop_pct: float = 0.03, dead_exchange_move_pct: float = 15.0) -> dict:
    cfg = copy.deepcopy(cfg)
    r, c = cfg["risk"], cost_fractions(cfg)
    limit_abs, hard = float(r["max_total_loss_idr"]), float(r["max_total_loss_idr"]) * float(r["hard_stop_buffer"])
    rt = c["roundtrip"]
    rows, violations = [], []

    def add(name: str, loss: float, note: str = ""):
        ok = loss <= limit_abs + 1e-6
        rows.append({"skenario": name, "rugi_idr": round(loss), "batas_absolut_idr": limit_abs, "batas_keras_idr": hard,
                     "lolos": ok, "di_atas_batas_keras": loss > hard, "catatan": note})
        if not ok:
            violations.append(f"{name}: rugi Rp{loss:,.0f} > batas Rp{limit_abs:,.0f}")

    amounts, rm, store = _fill_positions(cfg, stop_pct, int(r.get("max_open_positions", 1)))
    total = sum(amounts)
    if not amounts:
        return {"profil": cfg.get("profil_aktif"), "skenario": [], "pelanggaran": [],
                "catatan": "tidak ada entri yang disetujui pada konfigurasi ini (periksa min_order_idr dan modal)"}
    add("stop normal (semua posisi kena stop)", sum(a * (stop_pct + rt) for a in amounts), f"{len(amounts)} posisi, total Rp{total:,.0f}")
    for gap in GAPS:
        loss = total * (gap / 100.0 + rt)
        fix = ""
        if loss > limit_abs:
            fix = (f"agar lolos: gap_tolerance_pct >= {gap} (ukuran total maks ~Rp"
                   f"{guard.max_gap_amount(limit_abs, 0.0, gap, rt):,.0f}) atau terima bahwa gap sebesar ini tidak terlindungi")
        add(f"gap -{gap}% melewati stop", loss, "stop tidak sempat berjalan. " + fix)
    add(f"bursa mati 6 jam (anggap -{dead_exchange_move_pct:g}%)", total * (dead_exchange_move_pct / 100.0 + rt),
        "bot tidak dapat menjual sampai bursa/jaringan pulih")
    rt5 = 2 * c["fee_rate"] + c["tax_sell"] + 2 * c["slip"] * 5
    add("spread 5x lipat (slippage 5x) lalu kena stop", total * (stop_pct + rt5), "biaya putaran melonjak")
    rows.append({"skenario": "kuorum parlemen mati", "rugi_idr": 0, "batas_absolut_idr": limit_abs, "batas_keras_idr": hard,
                 "lolos": True, "di_atas_batas_keras": False,
                 "catatan": "tidak ada entri baru (kuorum < 3 = HOLD); posisi lama tetap dijaga stop perangkat lunak"})
    return {"profil": cfg.get("profil_aktif"), "stop_pct": stop_pct, "posisi": len(amounts), "eksposur_idr": round(total),
            "gap_tolerance_pct": r.get("gap_tolerance_pct"), "skenario": rows, "pelanggaran": violations}


def run_all_profiles(cfg: dict, stop_pct: float = 0.03) -> dict:
    """Bandingkan profil: menunjukkan bahwa profil agresif tanpa batas gap melewati batas rugi absolut."""
    out = {}
    for name in guard.PROFILE_ORDER:
        c = copy.deepcopy(cfg)
        if not (c.get("profil") or {}).get(name):
            continue
        c["profil_aktif"] = name
        guard.apply_profile(c)
        out[name] = run(c, stop_pct)
    return out


def format_text(result: dict) -> str:
    lines = [f"Profil {result.get('profil')} | posisi {result.get('posisi', 0)} | eksposur Rp{result.get('eksposur_idr', 0):,} "
             f"| gap_tolerance_pct={result.get('gap_tolerance_pct')}"]
    for row in result["skenario"]:
        mark = "LOLOS" if row["lolos"] else "PELANGGARAN"
        lines.append(f"  [{mark:<11}] {row['skenario']:<46} rugi Rp{row['rugi_idr']:>8,}  {row['catatan']}")
    if result.get("catatan"):
        lines.append("  " + result["catatan"])
    return "\n".join(lines)
