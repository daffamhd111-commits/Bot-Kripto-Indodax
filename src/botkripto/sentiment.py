"""Modul sentimen pasar (Tahap 7) — NONAKTIF secara default sesuai Arsitektur v2."""
from __future__ import annotations


def evaluate(cfg: dict, context: dict | None = None) -> dict:
    """Mengembalikan status nonaktif bila `sentiment.enabled` false (default)."""
    enabled = bool((cfg.get("sentiment") or {}).get("enabled", False))
    if not enabled:
        return {"enabled": False, "score": 0.0, "label": "nonaktif"}
    fg = (context or {}).get("fear_greed")
    score = 0.0
    if isinstance(fg, (int, float)):
        score = max(-1.0, min(1.0, (float(fg) - 50.0) / 50.0))
    return {"enabled": True, "score": round(score, 3), "label": "netral" if abs(score) < 0.2 else ("serakah" if score > 0 else "takut")}
