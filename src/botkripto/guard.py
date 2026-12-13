"""Pagar keras ("kepala risiko"): memeriksa usulan sebelum order.

Aturan utama (Arsitektur v2, bagian 2, 4, 9):
- Semua angka (rasio untung-rugi, jarak stop, ukuran, panas portofolio) dihitung DI SINI, bukan oleh AI.
- Usulan di luar batas DITOLAK dengan alasan, tidak pernah dipotong diam-diam.
- Pagar hanya dapat memperketat. Tidak ada fungsi di sini yang melonggarkan batas rugi.
Modul ini murni (tanpa jaringan, tanpa database) sehingga mudah diuji.
"""
from __future__ import annotations

import datetime as dt
import math
from dataclasses import dataclass, field

PROFILE_ORDER = ["konservatif", "agresif", "sangat_agresif"]


@dataclass
class Check:
    ok: bool = True
    reasons: list = field(default_factory=list)

    def fail(self, reason: str) -> "Check":
        self.ok = False
        self.reasons.append(reason)
        return self

    def extend(self, other: "Check") -> "Check":
        if not other.ok:
            self.ok = False
            self.reasons.extend(other.reasons)
        return self


def _ok_number(x) -> bool:
    return isinstance(x, (int, float)) and math.isfinite(x)


# ----------------------------------------------------------------------------- harga, waktu, stop
def check_price_band(price: float, reference: float, r: dict) -> Check:
    """Harga harus berada antara `entry_band_below_pct` di bawah dan `entry_band_above_pct` di atas acuan.

    Dipakai untuk harga limit usulan (acuan = harga pasar saat itu) dan untuk pengecekan ulang harga
    setelah debat (acuan = harga sebelum debat): selisih besar membatalkan entri.
    """
    c = Check()
    if not (_ok_number(price) and _ok_number(reference)) or price <= 0 or reference <= 0:
        return c.fail("harga tidak valid")
    below, above = float(r.get("entry_band_below_pct", 2.0)), float(r.get("entry_band_above_pct", 0.3))
    low, high = reference * (1 - below / 100), reference * (1 + above / 100)
    eps = reference * 1e-9  # batas inklusif; abaikan selisih floating-point (jauh di bawah satu tick harga)
    if price < low - eps:
        c.fail(f"harga {price:,.2f} di bawah band ({low:,.2f}; -{below}% dari acuan)")
    if price > high + eps:
        c.fail(f"harga {price:,.2f} di atas band ({high:,.2f}; +{above}% dari acuan): tidak mengejar harga")
    return c


def check_ttl(ttl_minutes, r: dict) -> Check:
    c = Check()
    limit = float(r.get("order_ttl_max_min", 60))
    if not _ok_number(ttl_minutes) or ttl_minutes <= 0:
        return c.fail("ttl_menit tidak valid")
    if ttl_minutes > limit:
        c.fail(f"ttl {ttl_minutes:g} menit melebihi batas {limit:g}")
    return c


def check_stop_new(entry: float, stop: float) -> Check:
    """Stop wajib ada dan berada di bawah harga masuk."""
    c = Check()
    if not (_ok_number(entry) and _ok_number(stop)) or stop <= 0:
        return c.fail("stop wajib ada dan valid")
    if stop >= entry:
        c.fail("stop harus di bawah harga masuk")
    return c


def check_stop_tighten(new_stop, current_stop: float, price: float) -> Check:
    """AI hanya boleh MENAIKKAN stop (mengetatkan). Menurunkan/menyamakan ditolak. Harus di bawah harga."""
    c = Check()
    if not (_ok_number(new_stop) and _ok_number(current_stop) and _ok_number(price)):
        return c.fail("stop baru tidak valid")
    if new_stop <= current_stop:
        c.fail("stop baru tidak lebih tinggi dari stop sekarang (AI tidak boleh menurunkan stop)")
    if new_stop >= price:
        c.fail("stop baru harus di bawah harga pasar")
    return c


# ----------------------------------------------------------------------------- asimetri
def reward_risk(entry: float, stop: float, target: float, roundtrip: float) -> float | None:
    """Rasio untung-rugi BERSIH (biaya putaran dihitung di kedua sisi). None bila input tidak valid."""
    if not all(_ok_number(x) for x in (entry, stop, target, roundtrip)):
        return None
    if entry <= 0 or stop <= 0 or stop >= entry or target <= entry:
        return None
    risk = (entry - stop) / entry + roundtrip
    reward = target / entry - 1 - roundtrip
    return max(0.0, reward / risk)


def check_rr(rr: float | None, kind: str, r: dict) -> Check:
    c = Check()
    need = float(r.get("min_rr_add" if kind == "add" else "min_rr_entry", 3.0 if kind == "add" else 1.8))
    if rr is None:
        return c.fail("rasio untung-rugi tidak dapat dihitung")
    if rr < need:
        c.fail(f"rasio untung-rugi bersih {rr:.2f} < minimum {need:g}")
    return c


# ----------------------------------------------------------------------------- ukuran posisi
def expectancy(win_rate: float, avg_win: float, avg_loss: float) -> float:
    """Ekspektasi laba per trade (satuan sama dengan avg_win/avg_loss)."""
    return win_rate * avg_win - (1 - win_rate) * avg_loss


def kelly_fraction(win_rate: float, avg_win: float, avg_loss: float) -> float:
    if not (_ok_number(win_rate) and 0 < win_rate < 1) or not _ok_number(avg_win) or not _ok_number(avg_loss):
        return 0.0
    if avg_win <= 0 or avg_loss <= 0:
        return 0.0
    return max(0.0, win_rate - (1 - win_rate) / (avg_win / avg_loss))


def risk_per_trade(profile_risk: float, stats: dict | None, capital: float, remaining_budget: float, r: dict) -> float:
    """Risiko per trade (IDR) = min(profil, pecahan Kelly dari statistik setup, sisa anggaran).

    Sampel di bawah `min_sample_trades` -> hanya ukuran minimum (`min_sample_risk_idr`).
    Ekspektasi tidak positif -> 0 (tidak masuk).
    """
    remaining = max(0.0, remaining_budget)
    if not stats or stats.get("n", 0) < int(r.get("min_sample_trades", 30)):
        return min(profile_risk, float(r.get("min_sample_risk_idr", 3000)), remaining)
    if expectancy(stats["win_rate"], stats["avg_win"], stats["avg_loss"]) <= 0:
        return 0.0
    kelly = kelly_fraction(stats["win_rate"], stats["avg_win"], stats["avg_loss"]) * float(r.get("kelly_fraction", 0.25)) * capital
    return max(0.0, min(profile_risk, kelly, remaining))


def position_amount(risk_idr: float, stop_pct: float, roundtrip: float) -> float:
    """jumlah (IDR) = risiko / (jarak stop + biaya putaran). Pengali AI hanya boleh 0..1 dan memperkecil."""
    if risk_idr <= 0 or stop_pct <= 0:
        return 0.0
    return risk_idr / (stop_pct + roundtrip)


def apply_ai_multiplier(amount: float, multiplier) -> float:
    """AI hanya boleh memperkecil. Pengali di luar (0, 1] ditolak (0 = tidak masuk), bukan dipotong ke 1."""
    if not _ok_number(multiplier) or not 0 < multiplier <= 1:
        return 0.0
    return amount * multiplier


def open_risk(positions) -> float:
    """Total rugi bila SEMUA posisi terbuka kena stop (tanpa biaya)."""
    return sum(max(0.0, p.qty * (p.entry_price - p.stop_price)) for p in positions)


def check_open_risk(new_risk: float, committed: float, remaining_budget: float) -> Check:
    """Total risiko semua posisi terbuka + usulan baru tidak boleh melebihi sisa anggaran."""
    c = Check()
    if new_risk + committed > max(0.0, remaining_budget) + 1e-9:
        c.fail(f"total risiko {new_risk + committed:,.0f} IDR melebihi sisa anggaran {max(0.0, remaining_budget):,.0f} IDR")
    return c


def pair_correlation(returns_a, returns_b, n: int = 100) -> float:
    """Korelasi return (Pearson) pada n titik terakhir. Pasangan tanpa data cukup dianggap berkorelasi penuh (konservatif)."""
    a, b = list(returns_a)[-n:], list(returns_b)[-n:]
    m = min(len(a), len(b))
    if m < 20:
        return 1.0
    a, b = a[-m:], b[-m:]
    ma, mb = sum(a) / m, sum(b) / m
    va, vb = sum((x - ma) ** 2 for x in a), sum((y - mb) ** 2 for y in b)
    if va <= 0 or vb <= 0:
        return 1.0
    return sum((x - ma) * (y - mb) for x, y in zip(a, b)) / math.sqrt(va * vb)


def check_portfolio_heat(new_pair: str, new_risk: float, open_risks: dict, correlations: dict,
                         single_risk_limit: float, r: dict) -> Check:
    """Posisi pada pasangan berkorelasi >= corr_threshold dihitung SATU risiko: total risiko kelompok
    (termasuk usulan baru) tidak boleh melebihi batas satu posisi."""
    c = Check()
    threshold = float(r.get("corr_threshold", 0.8))
    group = new_risk
    for pair, risk in open_risks.items():
        corr = correlations.get((pair, new_pair), correlations.get((new_pair, pair), 1.0))
        if corr >= threshold:
            group += risk
    if group > single_risk_limit + 1e-9:
        c.fail(f"panas portofolio: risiko kelompok berkorelasi {group:,.0f} IDR > batas satu posisi {single_risk_limit:,.0f} IDR")
    return c


# ----------------------------------------------------------------------------- kalender, kuorum
def check_event_blackout(now_ts: float, events: list | None, hours: float) -> Check:
    """Tidak ada entri baru dalam `hours` jam sebelum peristiwa di daftar manual `events`."""
    c = Check()
    for event in events or []:
        try:
            when = dt.datetime.fromisoformat(str(event["waktu_utc"]).replace("Z", "+00:00")).timestamp()
        except (KeyError, ValueError):
            c.fail(f"peristiwa tidak valid di config: {event!r} (entri ditahan sampai diperbaiki)")
            continue
        if 0 <= when - now_ts <= hours * 3600:
            c.fail(f"jendela peristiwa '{event.get('nama', '?')}' (<= {hours:g} jam)")
    return c


def check_depth(depth: dict | None, amount_idr: float, r: dict) -> Check:
    """Kedalaman order book (10 level) harus >= depth_multiple x ukuran order di KEDUA sisi (masuk dan keluar).
    Data tidak tersedia = ditolak (gagal tertutup): tanpa kedalaman, slippage tidak dapat diperkirakan."""
    c = Check()
    if not depth or "unavailable" in depth:
        return c.fail("data kedalaman order book tidak tersedia")
    need = float(r.get("depth_multiple", 10)) * amount_idr
    ask, bid = float(depth.get("ask_depth_idr", 0)), float(depth.get("bid_depth_idr", 0))
    if ask < need:
        c.fail(f"kedalaman ask {ask:,.0f} IDR < {need:,.0f} (depth_multiple x order)")
    if bid < need:
        c.fail(f"kedalaman bid {bid:,.0f} IDR < {need:,.0f}: sulit keluar tanpa slippage besar")
    return c


def max_gap_amount(remaining_budget: float, open_exposure: float, gap_pct: float, roundtrip: float) -> float:
    """Ukuran maksimum agar gap turun `gap_pct`% MELEWATI stop pada semua posisi tetap di dalam sisa anggaran.

    Stop adalah perangkat lunak: bila bot/laptop/internet mati, rugi dibatasi oleh UKURAN posisi, bukan stop.
    (open_exposure + jumlah) * gap + biaya * jumlah <= sisa anggaran.
    """
    gap = gap_pct / 100.0
    if gap <= 0:
        return float("inf")
    return max(0.0, (remaining_budget - open_exposure * gap) / (gap + roundtrip))


def check_quorum(real_seats: int, minimum: int) -> Check:
    c = Check()
    if real_seats < minimum:
        c.fail(f"kuorum nyata {real_seats} < minimum {minimum}")
    return c


def check_vendor_diversity(vendors, live: bool, required: bool = True) -> Check:
    c = Check()
    if live and required and len(set(v for v in vendors if v)) < 2:
        c.fail("keragaman vendor kurang: seluruh anggota lewat vendor yang sama (mode live)")
    return c


# ----------------------------------------------------------------------------- profil & pelambat
def profile(cfg: dict, name: str | None = None) -> dict | None:
    profiles = cfg.get("profil") or {}
    return profiles.get(name or cfg.get("profil_aktif"))


def apply_profile(cfg: dict) -> str | None:
    """Terapkan profil aktif ke risk.* (dipanggil sekali saat config dimuat)."""
    name = cfg.get("profil_aktif")
    chosen = profile(cfg, name)
    if not chosen:
        return None
    cfg["risk"]["risk_per_trade_idr"] = chosen["risiko_per_trade_idr"]
    cfg["risk"]["max_open_positions"] = chosen["maks_posisi"]
    return name


def losing_streak(pnls) -> int:
    """Jumlah rugi beruntun terbaru dari daftar pnl berurutan lama->baru."""
    streak = 0
    for pnl in reversed(list(pnls)):
        if pnl < 0:
            streak += 1
        else:
            break
    return streak


def throttle(cfg: dict, loss_so_far: float, sells: list, now_ts: float) -> dict:
    """Pelambat otomatis. `sells` = [(ts, pnl_idr)] lama->baru.

    - Anggaran terpakai > separuh batas keras -> profil turun SATU tingkat.
    - Setelah `pause_after_losses` rugi beruntun -> jeda `pause_hours` jam sejak rugi terakhir.
    - Naik profil hanya lewat keputusan manual (config); fungsi ini tidak pernah menaikkan.
    """
    r = cfg["risk"]
    base = cfg.get("profil_aktif")
    hard = r["max_total_loss_idr"] * r["hard_stop_buffer"]
    effective, reason = base, ""
    if base in PROFILE_ORDER and loss_so_far > 0.5 * hard:
        index = PROFILE_ORDER.index(base)
        if index > 0:
            effective = PROFILE_ORDER[index - 1]
            reason = f"anggaran terpakai {loss_so_far / hard:.0%}: profil turun ke {effective}"
    paused = False
    after = int(cfg.get("pause_after_losses", 2))
    streak = losing_streak(p for _, p in sells)
    if sells and streak >= after:
        pause_for = float(cfg.get("pause_hours", 8)) * 3600
        if now_ts - sells[-1][0] < pause_for:
            paused = True
            reason = (reason + "; " if reason else "") + f"{streak} rugi beruntun: entri dijeda"
    return {"profile": effective, "paused": paused, "reason": reason, "streak": streak}
