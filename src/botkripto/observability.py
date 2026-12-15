"""Observability tanpa rahasia: log JSON terstruktur, correlation ID, dan metrik proses.

Modul ini tidak mengubah keputusan trading. Ia hanya mencatat angka yang sudah dihitung
Python (health, risiko, AI, dan data) supaya operator dapat memantau bot tanpa membaca
log bebas yang mungkin memuat data sensitif.
"""
from __future__ import annotations

import contextvars
import json
import os
import sys
import threading
import time
from contextlib import contextmanager
from typing import Any, Generator, Iterator

from . import security

_LEVELS = {"debug": 10, "info": 20, "warning": 30, "error": 40}
_correlation: contextvars.ContextVar[str] = contextvars.ContextVar("botkripto_correlation", default="")


def new_correlation_id(prefix: str = "loop") -> str:
    """Buat ID pendek yang unik per putaran tanpa memuat data pasar atau kredensial."""
    return f"{prefix}-{time.time_ns()}-{threading.get_ident()}"


def current_correlation_id() -> str:
    return _correlation.get()


def set_correlation_id(correlation_id: str | None = None) -> str:
    """Pasang ID pada konteks thread saat ini dan kembalikan nilainya."""
    value = correlation_id or new_correlation_id()
    _correlation.set(value)
    return value


@contextmanager
def correlation_scope(correlation_id: str | None = None) -> Generator[str, None, None]:
    token = _correlation.set(correlation_id or new_correlation_id())
    try:
        yield _correlation.get()
    finally:
        _correlation.reset(token)


def _level_enabled(level: str) -> bool:
    configured = os.environ.get("BOT_LOG_LEVEL", "info").strip().lower()
    return _LEVELS.get(level, 20) >= _LEVELS.get(configured, 20)


def _is_sensitive(key: str) -> bool:
    name = key.lower()
    return (name in {"secret", "token", "password", "authorization", "apikey", "api_key"}
            or name.endswith("_secret") or name.endswith("_token") or name.endswith("_password")
            or name.endswith("api_key") or name.endswith("apikey"))


def _clean(value: Any, key: str = "") -> Any:
    """Rekursif: buang field sensitif dan redaksi teks sebelum keluar ke log."""
    if key and _is_sensitive(key):
        return "[redacted]"
    if isinstance(value, str):
        return security.redact(value, limit=500)
    if isinstance(value, dict):
        return {str(k): _clean(v, str(k)) for k, v in list(value.items())[:200]}
    if isinstance(value, (list, tuple)):
        return [_clean(item, key) for item in list(value)[:200]]
    return value


def structured_log(event: str, level: str = "info", **fields: Any) -> None:
    """Tulis satu baris JSON ke stderr. Tidak pernah melempar error ke pemanggil."""
    if not _level_enabled(level):
        return
    record: dict[str, Any] = {
        "ts": round(time.time(), 3),
        "level": level,
        "event": event,
        "correlation_id": current_correlation_id() or None,
    }
    record.update({k: _clean(v, k) for k, v in fields.items()})
    try:
        sys.stderr.write(json.dumps(record, ensure_ascii=False, default=str) + "\n")
        sys.stderr.flush()
    except Exception:
        return


class Metrics:
    """Metrik proses sederhana: penghitung, nilai terakhir, dan durasi."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._counters: dict[str, float] = {}
        self._gauges: dict[str, Any] = {}
        self._timings: dict[str, dict[str, float]] = {}

    def incr(self, name: str, value: float = 1.0) -> None:
        with self._lock:
            self._counters[name] = self._counters.get(name, 0.0) + float(value)

    def set(self, name: str, value: Any) -> None:
        with self._lock:
            self._gauges[name] = value

    def observe(self, name: str, seconds: float) -> None:
        with self._lock:
            item = self._timings.setdefault(name, {"count": 0.0, "total": 0.0, "last": 0.0, "max": 0.0})
            item["count"] += 1.0
            item["total"] += float(seconds)
            item["last"] = float(seconds)
            item["max"] = max(item["max"], float(seconds))

    def snapshot(self) -> dict[str, Any]:
        with self._lock:
            return {
                "counters": dict(sorted(self._counters.items())),
                "gauges": dict(sorted(self._gauges.items())),
                "timings": {k: dict(v) for k, v in sorted(self._timings.items())},
            }

    def reset(self) -> None:
        with self._lock:
            self._counters.clear()
            self._gauges.clear()
            self._timings.clear()


METRICS = Metrics()


def record_data_success(now: float, pairs: int, duration_seconds: float | None = None) -> None:
    METRICS.incr("data.snapshots_ok")
    METRICS.set("data.last_success_ts", now)
    METRICS.set("data.pairs", pairs)
    if duration_seconds is not None:
        METRICS.observe("data.snapshot_seconds", duration_seconds)


def record_data_error(now: float, error: BaseException) -> None:
    METRICS.incr("data.snapshot_errors")
    METRICS.set("data.last_error_ts", now)
    METRICS.set("data.last_error", security.redact(f"{type(error).__name__}: {error}", limit=200))


def record_risk(unrealized_idr: float, hard_limit_idr: float, open_positions: int,
                free_cash_idr: float | None = None) -> None:
    METRICS.set("risk.unrealized_idr", round(float(unrealized_idr), 2))
    METRICS.set("risk.hard_limit_idr", round(float(hard_limit_idr), 2))
    METRICS.set("risk.open_positions", open_positions)
    if hard_limit_idr > 0:
        METRICS.set("risk.used_pct", round(abs(float(unrealized_idr)) / float(hard_limit_idr) * 100, 3))
    if free_cash_idr is not None:
        METRICS.set("risk.free_cash_idr", round(float(free_cash_idr), 2))


def record_ai(proposals: int = 0, selected: int = 0, veto: int = 0, hold: int = 0) -> None:
    if proposals:
        METRICS.incr("ai.proposals", proposals)
    if selected:
        METRICS.incr("ai.selected", selected)
    if veto:
        METRICS.incr("ai.veto", veto)
    if hold:
        METRICS.incr("ai.hold", hold)
