"""Laporan mingguan A/B bayangan, nilai tambah fraksi, dan presisi veto (Tahap 6)."""
from __future__ import annotations

from . import parliament_audit


def weekly_report(shadow, store=None, min_trades: int = 30) -> dict:
    """Susun laporan mingguan komprehensif untuk keputusan operasional."""
    sa = shadow.a.summary()
    sb = shadow.b.summary()
    decision = shadow.parliament_approved_for_live(min_trades=min_trades)
    veto = parliament_audit.veto_report(store) if store is not None else {}
    forecast = parliament_audit.forecast_report(store, min_sample=min_trades) if store is not None else {}
    return {
        "bot_a_aturan_tetap": sa,
        "bot_b_parlemen": sb,
        "selisih_pnl_b_minus_a_idr": round(sb["net_pnl_idr"] - sa["net_pnl_idr"], 2),
        "penolakan_pagar_keras": sb["guard_rejections"],
        "penolakan_kuorum": sb["quorum_rejections"],
        "nilai_tambah_fraksi_idr": sb["faction_value_idr"],
        "presisi_veto": veto,
        "akurasi_forecast": forecast,
        "keputusan_live": decision,
    }
