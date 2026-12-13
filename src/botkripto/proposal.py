"""Skema usulan dari fraksi parlemen, validasi ketat, dan penggabungan oleh Python (bukan oleh AI).

Kontrak (Arsitektur v2, 10.3): JSON di luar skema = error, error = HOLD. Scratchpad tak tertutup = error.
Penggabungan: harga_limit = terendah (tidak mengejar); pengali_ukuran, target_1, ttl_menit = terkecil.
Hasil gabungan WAJIB melewati guard.py sebelum order.
"""
from __future__ import annotations

import math
from dataclasses import dataclass

from . import guard, security
from .parliament_engine import InvalidResponse, extract_json, strip_scratchpad

STRATEGIES = ("tren", "pullback", "mean_reversion", "rotasi", "ekspansi_volatilitas")
ACTIONS = ("BUY", "HOLD")
POSITION_ACTIONS = ("TAHAN", "KETATKAN_STOP", "JUAL_DINI")
PROPOSAL_KEYS = {"aksi", "strategi", "pair", "harga_limit", "ttl_menit", "pengali_ukuran", "target_1",
                 "keyakinan", "alasan", "keberatan_terkuat"}
REVIEW_KEYS = {"aksi_posisi", "stop_baru", "alasan"}


class ProposalError(ValueError):
    """Usulan tidak memenuhi skema: diperlakukan sebagai HOLD."""


@dataclass(frozen=True)
class Proposal:
    aksi: str
    strategi: str = ""
    pair: str = ""
    harga_limit: float = 0.0
    ttl_menit: float = 0.0
    pengali_ukuran: float = 0.0
    target_1: float = 0.0
    keyakinan: float = 0.0
    alasan: str = ""
    keberatan_terkuat: str = ""


@dataclass(frozen=True)
class Review:
    aksi_posisi: str
    stop_baru: float | None = None
    alasan: str = ""


def _num(value, name: str, allow_zero: bool = False) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
        raise ProposalError(f"{name} harus berupa angka")
    if value < 0 or (value == 0 and not allow_zero):
        raise ProposalError(f"{name} harus positif")
    return float(value)


def _load(text, required_key: str) -> dict:
    if isinstance(text, dict):
        return text
    try:
        return extract_json(strip_scratchpad(str(text)), required_key)
    except InvalidResponse as exc:
        raise ProposalError(str(exc)) from exc


def parse_proposal(text) -> Proposal:
    data = _load(text, "aksi")
    extra, missing = set(data) - PROPOSAL_KEYS, PROPOSAL_KEYS - set(data)
    if extra or missing:
        raise ProposalError(f"skema tidak sesuai (kurang: {sorted(missing)}, lebih: {sorted(extra)})")
    aksi = str(data["aksi"]).strip().upper()
    if aksi not in ACTIONS:
        raise ProposalError("aksi harus BUY atau HOLD")
    base = {"alasan": security.sanitize_text(data["alasan"], 300),
            "keberatan_terkuat": security.sanitize_text(data["keberatan_terkuat"], 300)}
    keyakinan = _num(data["keyakinan"], "keyakinan", allow_zero=True)
    if keyakinan > 1:
        raise ProposalError("keyakinan di luar 0..1")
    if aksi == "HOLD":
        return Proposal("HOLD", str(data.get("strategi") or ""), str(data.get("pair") or ""), keyakinan=keyakinan, **base)
    if data["strategi"] not in STRATEGIES:
        raise ProposalError(f"strategi harus salah satu dari {STRATEGIES}")
    pair = str(data["pair"]).strip().upper()
    if not pair.endswith("/IDR") or len(pair) < 5:
        raise ProposalError("pair harus pasangan IDR, mis. BTC/IDR")
    multiplier = _num(data["pengali_ukuran"], "pengali_ukuran")
    if multiplier > 1:
        raise ProposalError("pengali_ukuran maksimal 1 (AI hanya boleh memperkecil)")
    return Proposal("BUY", data["strategi"], pair, _num(data["harga_limit"], "harga_limit"),
                    _num(data["ttl_menit"], "ttl_menit"), multiplier, _num(data["target_1"], "target_1"),
                    keyakinan, **base)


def merge(proposals: list) -> tuple[Proposal, str]:
    """Gabungkan usulan seluruh fraksi. Segala ketidaksepakatan -> HOLD. Mengembalikan (usulan, alasan)."""
    if not proposals:
        return Proposal("HOLD"), "tidak ada usulan"
    if any(p.aksi != "BUY" for p in proposals):
        return Proposal("HOLD"), "tidak semua fraksi mengusulkan BUY"
    if len({p.pair for p in proposals}) != 1:
        return Proposal("HOLD"), "fraksi mengusulkan pasangan berbeda"
    if len({p.strategi for p in proposals}) != 1:
        return Proposal("HOLD"), "fraksi mengusulkan strategi berbeda"
    first = proposals[0]
    return Proposal(
        "BUY", first.strategi, first.pair,
        harga_limit=min(p.harga_limit for p in proposals),
        ttl_menit=min(p.ttl_menit for p in proposals),
        pengali_ukuran=min(p.pengali_ukuran for p in proposals),
        target_1=min(p.target_1 for p in proposals),
        keyakinan=min(p.keyakinan for p in proposals),
        alasan=first.alasan,
        keberatan_terkuat=" | ".join(p.keberatan_terkuat for p in proposals if p.keberatan_terkuat)[:400],
    ), "digabung: harga terendah, pengali/target/ttl terkecil"


def merge_fields(seats: list[dict]) -> dict:
    """Gabungkan usulan numerik dari kursi yang menyetujui BUY: harga_limit = terendah; ttl_menit, target_1 = terkecil.
    Kursi yang tidak mengisi sebuah field diabaikan untuk field itu (None bila tidak ada yang mengisi)."""
    def lowest(key):
        values = [float(s[key]) for s in seats if s.get(key)]
        return min(values) if values else None
    return {"harga_limit": lowest("harga_limit"), "ttl_menit": lowest("ttl_menit"), "target_1": lowest("target_1")}


# ----------------------------------------------------------------------------- tinjauan posisi terbuka
def parse_review(text) -> Review:
    data = _load(text, "aksi_posisi")
    extra, missing = set(data) - REVIEW_KEYS, REVIEW_KEYS - set(data)
    if extra or missing:
        raise ProposalError(f"skema tinjauan tidak sesuai (kurang: {sorted(missing)}, lebih: {sorted(extra)})")
    action = str(data["aksi_posisi"]).strip().upper()
    if action not in POSITION_ACTIONS:
        raise ProposalError(f"aksi_posisi harus salah satu dari {POSITION_ACTIONS}")
    stop = data["stop_baru"]
    if action == "KETATKAN_STOP":
        stop = _num(stop, "stop_baru")
    elif stop is not None:
        raise ProposalError("stop_baru hanya boleh diisi untuk KETATKAN_STOP")
    return Review(action, stop, security.sanitize_text(data["alasan"], 300))


def tally_review(reviews: list, stop_now: float, price: float, votes_required: dict | None = None) -> dict:
    """Hitung suara tinjauan posisi. Keduanya hanya MENGURANGI risiko:

    - JUAL_DINI butuh `jual_dini` suara (default 2 dari 3).
    - KETATKAN_STOP cukup `ketatkan_stop` suara (default 1) dan stop_baru WAJIB lebih tinggi dari stop sekarang;
      usulan yang menurunkan stop ditolak (dicatat di `ditolak`), bukan dipotong. Stop terketat yang valid dipakai.
    AI tidak pernah dapat menurunkan stop atau menunda penjualan akibat stop.
    """
    need = {"ketatkan_stop": 1, "jual_dini": 2, **(votes_required or {})}
    rejected, valid_stops = [], []
    sells = sum(1 for r in reviews if r.aksi_posisi == "JUAL_DINI")
    for r in reviews:
        if r.aksi_posisi != "KETATKAN_STOP":
            continue
        check = guard.check_stop_tighten(r.stop_baru, stop_now, price)
        (valid_stops.append(r.stop_baru) if check.ok else rejected.append("; ".join(check.reasons)))
    if sells >= need["jual_dini"]:
        return {"aksi": "JUAL_DINI", "stop_baru": None, "ditolak": rejected, "suara_jual": sells}
    if len(valid_stops) >= need["ketatkan_stop"]:
        return {"aksi": "KETATKAN_STOP", "stop_baru": max(valid_stops), "ditolak": rejected, "suara_jual": sells}
    return {"aksi": "TAHAN", "stop_baru": None, "ditolak": rejected, "suara_jual": sells}
