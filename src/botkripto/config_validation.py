"""Validasi konfigurasi dan pemisahan lingkungan (dev/test/production).

Validasi hanya menolak konfigurasi yang jelas berbahaya atau tidak konsisten; ia tidak
pernah melonggarkan pagar risiko. Overlay lingkungan bersifat aditif dan tidak mengubah
`config/bot.yaml` dasar. Mode live tetap memerlukan flag eksplisit di CLI.
"""
from __future__ import annotations

import copy
import os
from pathlib import Path
from typing import Any

import yaml

from . import security

ENVS = ("dev", "test", "production")
KNOWN_TOP = {
    "mode", "pairs", "timeframe_hours", "capital_idr", "loop_seconds", "trading_market",
    "chat_market", "telegram", "entry_engine", "analysis", "kill_path", "heartbeat_path",
    "strategies", "profil_aktif", "profil", "pause_after_losses", "pause_hours", "events",
    "risk", "fees", "strategy", "ai", "parliament", "sentiment", "news", "paths", "indodax",
}


class ConfigError(ValueError):
    """Konfigurasi tidak valid; pemanggil harus berhenti, bukan menebak nilai pengganti."""


def resolve_env(explicit: str | None = None) -> str | None:
    """Tentukan lingkungan dari argumen atau `BOT_ENV`; None = tanpa overlay."""
    env = (explicit or os.environ.get("BOT_ENV") or "").strip().lower()
    if not env:
        return None
    if env not in ENVS:
        raise ConfigError(f"BOT_ENV tidak dikenal: {env!r} (pilih {', '.join(ENVS)})")
    return env


def deep_merge(base: dict, overlay: dict) -> dict:
    """Gabungkan overlay ke base secara rekursif; overlay menang pada kunci daun."""
    for key, value in overlay.items():
        if isinstance(value, dict) and isinstance(base.get(key), dict):
            deep_merge(base[key], value)
        else:
            base[key] = copy.deepcopy(value)
    return base


def overlay_path(config_path: str, env: str) -> Path:
    return Path(config_path).resolve().parent / "env" / f"{env}.yaml"


def apply_env_overlay(cfg: dict, config_path: str, env: str | None) -> dict:
    """Terapkan `config/env/<env>.yaml` bila lingkungan diminta secara eksplisit."""
    if not env:
        return cfg
    path = overlay_path(config_path, env)
    if not path.is_file():
        raise ConfigError(f"overlay lingkungan tidak ditemukan: {path}")
    overlay = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    if not isinstance(overlay, dict):
        raise ConfigError(f"overlay lingkungan harus berupa mapping: {path}")
    return deep_merge(cfg, overlay)


def _value(cfg: dict, path: str) -> Any:
    node: Any = cfg
    for part in path.split("."):
        if not isinstance(node, dict) or part not in node:
            return None
        node = node[part]
    return node


def _number(errors: list[str], cfg: dict, path: str, minimum: float | None = None,
            maximum: float | None = None, *, required: bool = True) -> float | None:
    value = _value(cfg, path)
    if value is None:
        if required:
            errors.append(f"{path} wajib diisi")
        return None
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        errors.append(f"{path} harus angka (bukan {type(value).__name__})")
        return None
    number = float(value)
    if minimum is not None and number < minimum:
        errors.append(f"{path} = {number:g} di bawah minimum {minimum:g}")
    if maximum is not None and number > maximum:
        errors.append(f"{path} = {number:g} di atas maksimum {maximum:g}")
    return number


def _boolean(errors: list[str], cfg: dict, path: str) -> None:
    value = _value(cfg, path)
    if not isinstance(value, bool):
        errors.append(f"{path} harus true/false")


def _text(errors: list[str], cfg: dict, path: str) -> None:
    value = _value(cfg, path)
    if not isinstance(value, str) or not value.strip():
        errors.append(f"{path} wajib berupa teks tidak kosong")


def validate_config(cfg: dict, env: str | None = None, *, strict_keys: bool = False) -> dict[str, Any]:
    """Periksa bentuk dan invariant konfigurasi. Mengembalikan laporan, tidak mengubah cfg."""
    errors: list[str] = []
    warnings: list[str] = []
    if not isinstance(cfg, dict):
        return {"ok": False, "env": env, "errors": ["konfigurasi akar harus mapping"], "warnings": []}

    unknown = sorted(set(cfg) - KNOWN_TOP)
    if unknown:
        message = "kunci tingkat atas tidak dikenal: " + ", ".join(unknown)
        (errors if strict_keys else warnings).append(message)

    for section in ("risk", "fees", "paths", "trading_market", "strategy", "ai", "parliament"):
        if not isinstance(cfg.get(section), dict):
            errors.append(f"bagian {section} wajib berupa mapping")

    mode = cfg.get("mode")
    if mode not in {"select", "paper", "live", "chat"}:
        errors.append(f"mode harus select|paper|live|chat (ditemukan {mode!r})")
    _number(errors, cfg, "capital_idr", 1.0, 1_000_000_000_000.0)
    tf = _number(errors, cfg, "timeframe_hours", 1, 24)
    if tf is not None and tf != int(tf):
        errors.append("timeframe_hours harus bilangan bulat")
    elif tf is not None and 24 % int(tf) != 0:
        warnings.append("timeframe_hours bukan pembagi 24; candle harian akan dibulatkan")
    _number(errors, cfg, "loop_seconds", 5, 3600)
    _text(errors, cfg, "paths.db")

    # --- biaya: hanya batas kewajaran, bukan pelonggaran pagar
    for name in ("fee_per_side_pct", "cfx_per_side_pct", "tax_sell_pct", "slippage_pct"):
        _number(errors, cfg, f"fees.{name}", 0, 10)
    fee, cfx, tax, slip = (_value(cfg, f"fees.{name}") for name in
                           ("fee_per_side_pct", "cfx_per_side_pct", "tax_sell_pct", "slippage_pct"))
    if all(isinstance(x, (int, float)) for x in (fee, cfx, tax, slip)):
        roundtrip = 2 * (float(fee) + float(cfx)) + float(tax) + 2 * float(slip)
        if roundtrip > 10:
            errors.append(f"biaya putaran {roundtrip:.2f}% tidak wajar (>10%)")

    # --- risiko: invariant yang tidak boleh dilonggarkan diam-diam
    total = _number(errors, cfg, "risk.max_total_loss_idr", 1)
    buffer = _number(errors, cfg, "risk.hard_stop_buffer", 0.05, 0.99)
    per_trade = _number(errors, cfg, "risk.risk_per_trade_idr", 1)
    daily = _number(errors, cfg, "risk.max_daily_loss_idr", 0)
    _number(errors, cfg, "risk.max_open_positions", 1, 20)
    _number(errors, cfg, "risk.max_exposure_pct", 0.01, 1)
    _number(errors, cfg, "risk.min_order_idr", 1)
    _number(errors, cfg, "risk.max_price_deviation_pct", 0.01, 100)
    _number(errors, cfg, "risk.max_data_age_hours", 0.01, 168)
    _number(errors, cfg, "risk.max_consecutive_errors", 1, 100)
    _number(errors, cfg, "risk.min_rr_entry", 1, 20)
    _number(errors, cfg, "risk.min_rr_add", 1, 20)
    _number(errors, cfg, "risk.kelly_fraction", 0.01, 1)
    _number(errors, cfg, "risk.min_sample_trades", 1, 10000)
    _number(errors, cfg, "risk.gap_tolerance_pct", 0.01, 100)
    _number(errors, cfg, "risk.tp_fraction", 0.01, 1)
    _number(errors, cfg, "risk.trail_atr_mult", 0.01, 50)
    _number(errors, cfg, "risk.pump_block_score", 0, 100)
    if total is not None and per_trade is not None and per_trade > total:
        errors.append("risk.risk_per_trade_idr tidak boleh melebihi max_total_loss_idr")
    if total is not None and daily is not None and daily > total:
        errors.append("risk.max_daily_loss_idr tidak boleh melebihi max_total_loss_idr")
    if buffer is not None and total is not None:
        warnings.append(f"garis HALT permanen = Rp{total * buffer:,.0f} (buffer {buffer:g})")

    # --- strategi
    fast = _number(errors, cfg, "strategy.fast", 2, 500)
    slow = _number(errors, cfg, "strategy.slow", 2, 2000)
    regime = _number(errors, cfg, "strategy.regime", 2, 5000)
    _number(errors, cfg, "strategy.atr_mult", 0.01, 20)
    min_stop = _number(errors, cfg, "strategy.min_stop_pct", 0.01, 50)
    max_stop = _number(errors, cfg, "strategy.max_stop_pct", 0.01, 50)
    _number(errors, cfg, "strategy.rsi_max", 1, 100)
    if fast is not None and slow is not None and fast > slow:
        errors.append("strategy.fast tidak boleh lebih besar dari strategy.slow")
    if slow is not None and regime is not None and slow > regime:
        errors.append("strategy.slow tidak boleh lebih besar dari strategy.regime")
    if min_stop is not None and max_stop is not None and min_stop > max_stop:
        errors.append("strategy.min_stop_pct tidak boleh lebih besar dari max_stop_pct")

    # --- mesin analisis dan AI
    _boolean(errors, cfg, "analysis.enabled")
    _number(errors, cfg, "analysis.min_method_support", 1, 5)
    _boolean(errors, cfg, "ai.enabled")
    _boolean(errors, cfg, "ai.required")
    _number(errors, cfg, "ai.max_candidates", 1, 10)
    _number(errors, cfg, "ai.timeout_seconds", 1, 600)
    _boolean(errors, cfg, "ai.propose.enabled")
    _number(errors, cfg, "ai.propose.scan_universe_max", 1, 200)
    _number(errors, cfg, "ai.propose.target_atr", 0.01, 50)
    _boolean(errors, cfg, "ai.propose.require_method_support")

    role = _value(cfg, "parliament.role")
    if role not in {"off", "shadow", "lead"}:
        errors.append(f"parliament.role harus off|shadow|lead (ditemukan {role!r})")
    _number(errors, cfg, "parliament.min_quorum", 1, 6)
    _number(errors, cfg, "parliament.min_quorum_live", 1, 6)
    _number(errors, cfg, "parliament.shadow_daily_sessions", 0, 1000)
    _number(errors, cfg, "parliament.chat_sessions_per_hour", 1, 1000)
    _number(errors, cfg, "parliament.forecast_min_edge_multiple", 1.0, 10.0, required=False)
    _boolean(errors, cfg, "parliament.require_vendor_diversity")
    _boolean(errors, cfg, "parliament.allow_virtual_seats_for_trading")
    if _value(cfg, "parliament.monoculture_policy") not in {"hold", "size_cap", "allow"}:
        errors.append("parliament.monoculture_policy harus hold|size_cap|allow")
    factions = _value(cfg, "parliament.factions")
    if _value(cfg, "parliament.enabled") is True and role != "off":
        if not isinstance(factions, list) or not factions:
            errors.append("parliament.factions wajib berisi minimal satu fraksi saat parlemen aktif")

    # --- Indodax: kunci API hanya lewat HTTPS
    api_version = _value(cfg, "indodax.api_version")
    if api_version not in {"v1", "v2"}:
        errors.append("indodax.api_version harus v1|v2")
    if api_version == "v2":
        base_url = _value(cfg, "indodax.v2_base_url")
        if not isinstance(base_url, str) or not security.is_safe_base_url(base_url):
            errors.append("indodax.v2_base_url wajib URL HTTPS yang aman")
        if not str(_value(cfg, "indodax.v2_signature") or "").strip():
            errors.append("indodax.v2_signature wajib diisi untuk TAPI v2")
    for route in list(((_value(cfg, "ai.providers.deepseek") or {}).get("routes") or [])):
        url = route.get("default_url") if isinstance(route, dict) else None
        if url and not security.is_safe_base_url(str(url)):
            errors.append(f"route AI {route.get('name', '?')} memakai URL non-HTTPS")
    for env_name in ("DEEPSEEK_PRIMARY_URL", "DEEPSEEK_FALLBACK1_URL", "DEEPSEEK_FALLBACK2_URL",
                     "KIMI_BASE_URL"):
        url = os.environ.get(env_name)
        if url and not security.is_safe_base_url(url):
            errors.append(f"{env_name} memakai URL non-HTTPS")

    # --- lingkungan produksi: hanya memperketat, tidak pernah melonggarkan
    if env == "production":
        if _value(cfg, "entry_engine") != "v2":
            errors.append("produksi mewajibkan entry_engine: v2")
        if _value(cfg, "ai.required") is not True:
            errors.append("produksi mewajibkan ai.required: true (gagal AI = tanpa entri)")
        if _value(cfg, "parliament.require_vendor_diversity") is not True:
            errors.append("produksi mewajibkan parliament.require_vendor_diversity: true")
        if _value(cfg, "parliament.allow_virtual_seats_for_trading") is not False:
            errors.append("produksi melarang kursi virtual memutus entri trading")
        if buffer is not None and buffer > 0.9:
            errors.append("produksi mewajibkan risk.hard_stop_buffer <= 0.9")
        if mode == "live" and _value(cfg, "telegram.allow_live_switch") is True:
            warnings.append("produksi live dengan allow_live_switch: true; pertimbangkan mematikannya")
        if mode == "select":
            warnings.append("produksi dengan mode select: mode harus dipilih manual saat startup")

    return {"ok": not errors, "env": env, "errors": errors, "warnings": warnings}


def validate_or_raise(cfg: dict, env: str | None = None, *, strict_keys: bool = False) -> dict[str, Any]:
    report = validate_config(cfg, env, strict_keys=strict_keys)
    if not report["ok"]:
        raise ConfigError("; ".join(report["errors"]))
    return report
