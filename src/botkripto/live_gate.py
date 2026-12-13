"""Gerbang kesiapan live (PENASIHAT, lokal, tanpa jaringan). Tidak membuat order dan tidak memblokir `run`.

Memeriksa bukti yang ada di database + konfigurasi: profil konservatif, batas keras tidak diubah, sampel trade cukup,
ekspektasi bersih positif, tidak ada pelanggaran stres pada gap <= 20%. Hasil LULUS bukan jaminan untung; GAGAL berarti
belum ada bukti. Pemeriksaan koneksi/izin Indodax ada di `check-indodax`."""
from __future__ import annotations

from . import stress
from .journal import TradeJournal
from .shadow import ShadowAB
from .strategies import stats as strat_stats

LOCKED = {"max_total_loss_idr": 50000, "hard_stop_buffer": 0.8}


def evaluate(cfg: dict, store) -> list[dict]:
    r = cfg["risk"]
    min_sample = int(r.get("min_sample_trades", 30))
    entries = TradeJournal.from_store(store).entries
    stats = strat_stats.stats_from_trades([{"strategy": "x", "ret_pct": e.ret_pct, "r": e.r} for e in entries], min_sample)
    net = sum(e.pnl_idr for e in entries)
    shadow = ShadowAB.from_dict(store.get("shadow_ab"), cfg["capital_idr"])
    gate = shadow.parliament_approved_for_live(min_sample)
    stress_bad = [v for v in stress.run(cfg).get("pelanggaran", []) if "gap -30%" not in v]
    checks = [
        ("profil konservatif untuk live pertama", cfg.get("profil_aktif") == "konservatif"),
        ("batas rugi absolut dan hard stop tidak diubah dari nilai terkunci",
         all(r.get(k) == v for k, v in LOCKED.items())),
        (f"jumlah trade tercatat >= {min_sample} (n={stats['n']})", stats["n"] >= min_sample),
        (f"ekspektasi bersih per trade > 0 ({stats['expectancy']:+.2f}%)", stats["n"] > 0 and stats["expectancy"] > 0),
        (f"hasil bersih jurnal > 0 (Rp{net:,.0f})", net > 0),
        ("uji stres: tidak ada pelanggaran pada gap <= 20%", not stress_bad),
        ("mode config masih paper (live diaktifkan manual lewat --i-understand)", cfg.get("mode") == "paper"),
        (f"[info] parlemen layak memimpin: {gate['mode_recommended']} ({gate['reason']})", True),
    ]
    return [{"syarat": name, "lulus": bool(ok)} for name, ok in checks]
