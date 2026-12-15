"""Operasi SQLite yang aman: integritas, backup konsisten, restore tervalidasi, retensi audit.

Modul ini tidak mengenal kredensial, broker, atau order. Restore hanya menyalin backup
yang sudah diverifikasi ke target; penggantian database live tetap dilakukan manual
menurut `docs/OPERATIONS.md` setelah bot dihentikan.
"""
from __future__ import annotations

import os
import shutil
import sqlite3
import time
from pathlib import Path


def verify_database(path: str) -> dict[str, object]:
    """Periksa keberadaan dan integritas SQLite tanpa mengubah database."""
    source = Path(path).expanduser()
    if not source.is_file():
        raise FileNotFoundError(f"database tidak ditemukan: {source}")
    conn = sqlite3.connect(source)
    try:
        rows = [str(row[0]) for row in conn.execute("PRAGMA integrity_check")]
    finally:
        conn.close()
    return {"path": str(source), "ok": rows == ["ok"], "detail": rows, "size_bytes": source.stat().st_size}


def backup_database(source_path: str, destination_path: str) -> dict[str, object]:
    """Buat salinan SQLite konsisten tanpa menimpa backup yang sudah ada."""
    source = Path(source_path).expanduser()
    destination = Path(destination_path).expanduser()
    if not source.is_file():
        raise FileNotFoundError(f"database sumber tidak ditemukan: {source}")
    if source.resolve() == destination.resolve():
        raise ValueError("tujuan backup tidak boleh sama dengan database sumber")
    if destination.exists():
        raise FileExistsError(f"backup sudah ada, pilih nama lain: {destination}")
    destination.parent.mkdir(parents=True, exist_ok=True)
    temporary = destination.with_suffix(destination.suffix + ".tmp")
    if temporary.exists():
        raise FileExistsError(f"berkas sementara backup sudah ada: {temporary}")
    try:
        source_db, backup_db = sqlite3.connect(source), sqlite3.connect(temporary)
        try:
            source_db.backup(backup_db)
        finally:
            backup_db.close()
            source_db.close()
        checked = verify_database(str(temporary))
        if not checked["ok"]:
            detail = checked.get("detail")
            raise RuntimeError("integritas backup gagal: " +
                               ("; ".join(str(x) for x in detail) if isinstance(detail, list) else str(detail)))
        os.replace(temporary, destination)
    finally:
        if temporary.exists():
            temporary.unlink()
    return verify_database(str(destination))


def restore_database(backup_path: str, target_path: str, overwrite: bool = False) -> dict[str, object]:
    """Salin backup yang sudah diverifikasi ke target baru; opsional menimpa target lama.

    Fungsi ini tidak dipanggil otomatis oleh bot. Operator wajib menghentikan bot dan
    memeriksa saldo/order sebelum mengganti database live.
    """
    backup = Path(backup_path).expanduser()
    target = Path(target_path).expanduser()
    if not backup.is_file():
        raise FileNotFoundError(f"backup tidak ditemukan: {backup}")
    if backup.resolve() == target.resolve():
        raise ValueError("backup dan target tidak boleh berkas yang sama")
    checked = verify_database(str(backup))
    if not checked["ok"]:
        detail = checked.get("detail")
        raise RuntimeError("backup sumber rusak: " +
                           ("; ".join(str(x) for x in detail) if isinstance(detail, list) else str(detail)))
    if target.exists() and not overwrite:
        raise FileExistsError(f"target sudah ada, gunakan --overwrite setelah meninjau: {target}")
    target.parent.mkdir(parents=True, exist_ok=True)
    temporary = target.with_suffix(target.suffix + ".restore.tmp")
    if temporary.exists():
        raise FileExistsError(f"berkas sementara restore sudah ada: {temporary}")
    try:
        shutil.copy2(backup, temporary)
        restored = verify_database(str(temporary))
        if not restored["ok"]:
            detail = restored.get("detail")
            raise RuntimeError("salinan restore rusak: " +
                               ("; ".join(str(x) for x in detail) if isinstance(detail, list) else str(detail)))
        os.replace(temporary, target)
    finally:
        if temporary.exists():
            temporary.unlink()
    return verify_database(str(target))


def prune_decisions(path: str, older_than_days: int, now: float | None = None,
                    dry_run: bool = False) -> dict[str, object]:
    """Hapus baris audit `decisions` yang lebih tua dari batas; data trade TIDAK dihapus."""
    days = int(older_than_days)
    if days < 1:
        raise ValueError("older_than_days minimal 1")
    source = Path(path).expanduser()
    if not source.is_file():
        raise FileNotFoundError(f"database tidak ditemukan: {source}")
    cutoff = float(time.time() if now is None else now) - days * 86400
    conn = sqlite3.connect(source)
    try:
        row = conn.execute("SELECT COUNT(*) FROM decisions WHERE ts < ?", (cutoff,)).fetchone()
        candidates = int(row[0]) if row else 0
        if not dry_run:
            conn.execute("DELETE FROM decisions WHERE ts < ?", (cutoff,))
            conn.commit()
    finally:
        conn.close()
    return {"path": str(source), "cutoff": cutoff, "older_than_days": days,
            "deleted": candidates, "dry_run": bool(dry_run)}
