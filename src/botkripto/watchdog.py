"""Pengawas terpisah (Arsitektur v2, bagian 9 #13): memantau berkas detak bot dan memberi peringatan Telegram bila bot
berhenti. BUKAN penjaga stop: bila bot/laptop mati, stop perangkat lunak tidak berjalan; pengawas hanya memberi tahu
agar pemilik dapat bertindak manual (dan skrip PowerShell dapat menyalakan ulang bot)."""
from __future__ import annotations

import json
import time
from pathlib import Path


def check_heartbeat(path: str, now: float, max_age_seconds: float = 300.0) -> dict:
    """-> {"state": ok|stale|missing|halted|unreadable, "age_seconds", "detail"}."""
    target = Path(path)
    if not target.exists():
        return {"state": "missing", "age_seconds": None, "detail": "berkas detak tidak ada (bot belum/tidak berjalan)"}
    try:
        data = json.loads(target.read_text(encoding="utf-8"))
        age = now - float(data["ts"])
    except (OSError, ValueError, KeyError, TypeError):
        return {"state": "unreadable", "age_seconds": None, "detail": "berkas detak tidak terbaca"}
    if age > max_age_seconds:
        return {"state": "stale", "age_seconds": round(age), "detail": f"tidak ada detak {age / 60:.1f} menit (> {max_age_seconds / 60:g})",
                "data": data}
    if data.get("halted"):
        return {"state": "halted", "age_seconds": round(age), "detail": "bot HALT (stop permanen, perlu tinjauan manual)", "data": data}
    return {"state": "ok", "age_seconds": round(age), "detail": "sehat", "data": data}


def run(path: str, notify, max_age_seconds: float = 300.0, interval: float = 30.0, once: bool = False,
        clock=time.time, sleep=time.sleep) -> list[str]:
    """Ulangi pemeriksaan; kirim pesan hanya saat status BERUBAH (tidak membanjiri)."""
    sent, last = [], None
    while True:
        status = check_heartbeat(path, clock(), max_age_seconds)
        if status["state"] != last:
            if status["state"] != "ok" or last is not None:
                text = ("PENGAWAS: bot pulih, detak normal kembali" if status["state"] == "ok"
                        else f"PENGAWAS: {status['detail']}. Periksa komputer/internet; stop perangkat lunak tidak berjalan saat bot mati.")
                notify.send(text)
                sent.append(text)
            last = status["state"]
        if once:
            return sent
        sleep(interval)
