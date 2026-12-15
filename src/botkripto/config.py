import os
import re
from pathlib import Path
import yaml

from . import guard


def _parse_env_value(raw: str) -> str:
    v = raw.strip()
    if v[:1] in ("\"", "'"):  # nilai bertanda kutip: ambil sampai kutip penutup
        end = v.find(v[0], 1)
        return v[1:end] if end != -1 else v[1:]
    if v.startswith("#"):  # "KEY=   # komentar" -> nilai kosong
        return ""
    m = re.search(r"\s#", v)  # komentar inline hanya bila didahului spasi
    return (v[:m.start()] if m else v).strip()


def load_env(path: str = ".env") -> None:
    """Muat .env (utf-8, BOM aman). Variabel yang sudah ada di lingkungan TIDAK ditimpa."""
    p = Path(path)
    if not p.exists():
        return
    for line in p.read_text(encoding="utf-8-sig").splitlines():
        line = line.strip()
        if line and not line.startswith("#") and "=" in line:
            k, v = line.split("=", 1)
            os.environ.setdefault(k.strip(), _parse_env_value(v))


def load(path: str = "config/bot.yaml", env: str | None = None) -> dict:
    cfg_path = Path(path)
    load_env()                                         # relatif terhadap CWD
    load_env(str(cfg_path.resolve().parent.parent / ".env"))  # akar proyek, walau dijalankan dari folder lain
    cfg = yaml.safe_load(cfg_path.read_text(encoding="utf-8"))
    from .config_validation import apply_env_overlay, resolve_env
    resolved = resolve_env(env)                        # None = tanpa overlay (perilaku lama)
    if resolved:
        cfg = apply_env_overlay(cfg, str(cfg_path), resolved)
    guard.apply_profile(cfg)  # profil aktif -> risk.risk_per_trade_idr / max_open_positions
    return cfg


def cost_fractions(cfg: dict) -> dict:
    f = cfg["fees"]
    fee_rate = (f["fee_per_side_pct"] + f["cfx_per_side_pct"]) / 100
    return {
        "fee_rate": fee_rate,
        "tax_sell": f["tax_sell_pct"] / 100,
        "slip": f["slippage_pct"] / 100,
        "roundtrip": (2 * fee_rate) + f["tax_sell_pct"] / 100 + 2 * f["slippage_pct"] / 100,
    }
