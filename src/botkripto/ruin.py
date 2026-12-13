"""Simulasi risiko bangkrut (Monte Carlo) untuk menentukan profil aman (Tahap 6)."""
from __future__ import annotations

import random


def simulate_ruin(
    pnls: list[float],
    cfg: dict,
    trials: int = 500,
    horizon: int = 100,
    seed: int = 42,
    risk_scale: float = 1.0,
) -> dict:
    """Estimasi probabilitas menyentuh batas keras (`hard_limit_idr`) dalam `horizon` trade."""
    r = cfg["risk"]
    hard_limit = float(r["max_total_loss_idr"]) * float(r["hard_stop_buffer"])
    if len(pnls) < 10:
        return {"ruin_prob": 1.0, "hard_limit_idr": hard_limit, "sample_n": len(pnls), "weak_sample": True}

    rng = random.Random(seed)
    ruined = 0
    worst_dd = 0.0
    for _ in range(trials):
        eq = 0.0
        peak = 0.0
        hit = False
        for _ in range(horizon):
            eq += rng.choice(pnls) * risk_scale
            if eq > peak:
                peak = eq
            worst_dd = max(worst_dd, peak - eq)
            if eq <= -hard_limit:
                hit = True
                break
        if hit:
            ruined += 1
    return {
        "ruin_prob": round(ruined / max(trials, 1), 4),
        "worst_dd_idr": round(worst_dd, 2),
        "hard_limit_idr": hard_limit,
        "sample_n": len(pnls),
        "weak_sample": len(pnls) < int(r.get("min_sample_trades", 30)),
    }


def recommend_profile(pnls: list[float], cfg: dict) -> str:
    """Pilih profil tertinggi yang probabilitas bangkrutnya <= 1%; default konservatif."""
    profiles = cfg.get("profil") or {}
    base_risk = float((profiles.get("konservatif") or {}).get("risiko_per_trade_idr", 10000))
    if len(pnls) < int(cfg["risk"].get("min_sample_trades", 30)):
        return "konservatif"
    for name in ("sangat_agresif", "agresif", "konservatif"):
        prof = profiles.get(name)
        if not prof:
            continue
        scale = float(prof["risiko_per_trade_idr"]) / max(base_risk, 1.0)
        sim = simulate_ruin(pnls, cfg, risk_scale=scale)
        if sim["ruin_prob"] <= 0.01:
            return name
    return "konservatif"
