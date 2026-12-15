"""Health check baca-saja untuk service, container, dan operator.

Tidak membuat order, tidak mengubah database, dan tidak pernah membuka koneksi live.
Status `degraded` berarti bot hidup tetapi ada yang perlu ditinjau; `unhealthy` berarti
konfigurasi/database rusak sehingga operator harus bertindak.
"""
from __future__ import annotations

import json
import sqlite3
import time
from pathlib import Path
from typing import Any

from . import observability, operations, watchdog
from .config_validation import resolve_env, validate_config


def _read_halted(db_path: str) -> dict[str, Any]:
    path = Path(db_path)
    if not path.is_file():
        return {"ok": False, "detail": "database belum ada"}
    try:
        uri = path.resolve().as_uri() + "?mode=ro"
        conn = sqlite3.connect(uri, uri=True)
        try:
            row = conn.execute("SELECT value FROM kv WHERE key='halted'").fetchone()
            soft = conn.execute("SELECT value FROM kv WHERE key='soft_halt'").fetchone()
            version = int(conn.execute("PRAGMA user_version").fetchone()[0])
        finally:
            conn.close()
        return {
            "ok": True,
            "halted": bool(json.loads(row[0])) if row and row[0] else False,
            "halted_reason": json.loads(row[0]) if row and row[0] else None,
            "soft_halt": json.loads(soft[0]) if soft and soft[0] else None,
            "schema_version": version,
        }
    except (sqlite3.Error, ValueError, TypeError) as exc:
        return {"ok": False, "detail": f"{type(exc).__name__}: {exc}"}


def health_check(cfg: dict, now: float | None = None, *, require_heartbeat: bool = False,
                 env: str | None = None) -> dict[str, Any]:
    now = time.time() if now is None else float(now)
    env = resolve_env() if env is None else env
    config = validate_config(cfg, env)
    db_path = str((cfg.get("paths") or {}).get("db") or "")
    checks: dict[str, Any] = {}

    if db_path and Path(db_path).is_file():
        try:
            checks["database"] = operations.verify_database(db_path)
        except (OSError, sqlite3.Error, RuntimeError) as exc:
            checks["database"] = {"ok": False, "detail": f"{type(exc).__name__}: {exc}"}
    else:
        checks["database"] = {"ok": False, "detail": "database belum ada (bot belum pernah berjalan)"}
    checks["state"] = _read_halted(db_path) if db_path else {"ok": False, "detail": "paths.db kosong"}

    heartbeat_path = cfg.get("heartbeat_path")
    if heartbeat_path:
        checks["heartbeat"] = watchdog.check_heartbeat(str(heartbeat_path), now)
    else:
        checks["heartbeat"] = {"state": "disabled", "detail": "heartbeat_path tidak diatur"}

    heartbeat_state = checks["heartbeat"].get("state")
    state = checks["state"]
    unhealthy = not config["ok"] or (checks["database"].get("ok") is False
                                     and "belum ada" not in str(checks["database"].get("detail")))
    degraded = (
        not checks["database"].get("ok")
        or state.get("halted") is True
        or bool((state.get("soft_halt") or {}).get("active"))
        or heartbeat_state in {"missing", "stale", "unreadable"}
    )
    if require_heartbeat and heartbeat_state in {"missing", "stale", "unreadable", "disabled"}:
        unhealthy = True
    status = "unhealthy" if unhealthy else ("degraded" if degraded else "ok")

    return {
        "ts": now,
        "status": status,
        "ok": status == "ok",
        "env": env,
        "checks": checks,
        "config": config,
        "metrics": observability.METRICS.snapshot(),
    }
