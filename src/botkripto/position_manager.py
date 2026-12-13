"""Manajer posisi (Arsitektur v2, bagian 5 dan 9 #6, #10). Murni: tidak ada jaringan/database/AI.

`decide()` dipakai SAMA PERSIS oleh backtest (strategies/stats.py), bot bayangan, dan runner, sehingga aturan yang
diuji adalah aturan yang dijalankan. Semua perubahan stop hanya MENAIKKAN (guard.check_stop_tighten); AI tidak dapat
menurunkan stop atau menunda penjualan akibat stop.
"""
from __future__ import annotations

from . import guard
from .config import cost_fractions


def new_state(entry: float, stop: float, target_1: float | None, ts: float, strategy: str = "",
              risk_idr: float = 0.0) -> dict:
    return {"entry": float(entry), "stop": float(stop), "initial_stop": float(stop),
            "target_1": float(target_1) if target_1 else None, "tp_done": False, "ts": float(ts),
            "strategy": strategy, "adds": 0, "realized_pnl": 0.0, "risk_idr": float(risk_idr)}


def profit_r(state: dict, price: float) -> float:
    """Untung berjalan dalam kelipatan risiko awal (R)."""
    risk = state["entry"] - state["initial_stop"]
    return (price - state["entry"]) / risk if risk > 0 else 0.0


def decide(state: dict, price: float, cfg: dict, *, atr: float | None = None, exhaustion: float | None = None,
           now_ts: float | None = None, bar_seconds: float = 14400.0) -> dict:
    """-> {"action": EXIT|PARTIAL|TIGHTEN|HOLD, "reason", "new_stop"?, "fraction"?}. Urutan prioritas tetap."""
    r = cfg["risk"]
    rt = cost_fractions(cfg)["roundtrip"]
    entry, stop = state["entry"], state["stop"]
    if price <= stop:
        return {"action": "EXIT", "reason": "stop loss"}

    target = state.get("target_1")
    breakeven = entry * (1 + rt)
    if target and not state["tp_done"] and price >= target:
        new_stop = breakeven if breakeven < price else stop
        return {"action": "PARTIAL", "fraction": float(r.get("tp_fraction", 0.5)), "new_stop": max(stop, new_stop),
                "reason": "ambil untung bertahap di target_1"}

    exh = float(exhaustion or 0.0)
    if exh >= float(r.get("exhaustion_exit_score", 80)) and price > breakeven:
        return {"action": "EXIT", "reason": f"momentum jenuh (skor {exh:.0f})"}

    if now_ts is not None:
        bars = (now_ts - state["ts"]) / bar_seconds
        stalled = (price - entry) < 0.5 * (entry - state["initial_stop"])
        if bars >= float(r.get("time_stop_bars", 12)) and stalled:
            return {"action": "EXIT", "reason": f"time stop ({bars:.0f} candle tanpa progres)"}

    pr = profit_r(state, price)
    candidate, why = None, ""
    be_at = float(r.get("breakeven_at_r", 1.0))
    tighten_at = float(r.get("exhaustion_tighten_score", 60))
    if atr and atr > 0 and (state["tp_done"] or pr >= be_at or (exh >= tighten_at and price > entry)):
        mult = float(r.get("trail_atr_mult", 2.0))
        if exh >= tighten_at:
            mult = min(mult, 1.0)                       # kejenuhan: ketatkan trailing
        candidate, why = price - mult * atr, "trailing stop ATR" + (" (kejenuhan)" if exh >= tighten_at else "")
    if pr >= be_at and breakeven < price:
        if candidate is None or breakeven > candidate:
            candidate, why = breakeven, "geser stop ke impas"
    if candidate is not None and guard.check_stop_tighten(candidate, stop, price).ok:
        return {"action": "TIGHTEN", "new_stop": candidate, "reason": why}
    return {"action": "HOLD", "reason": ""}


def apply_partial(state: dict, new_stop: float) -> dict:
    state["tp_done"] = True
    state["stop"] = max(state["stop"], new_stop)
    return state


def decide_add(state: dict, price: float, atr: float, cfg: dict, *, max_adds: int, risk_per_trade: float,
               remaining_budget: float, committed_risk: float) -> dict | None:
    """Tambah posisi HANYA ke pemenang: untung >= 1R dan stop sudah di impas, rasio untung-rugi tambahan >= 1:3
    (dihitung Python), dan total risiko tetap di dalam sisa anggaran. Profil konservatif (maks_tambahan 0) = tidak pernah."""
    r = cfg["risk"]
    rt = cost_fractions(cfg)["roundtrip"]
    if max_adds <= state.get("adds", 0) or atr <= 0:
        return None
    if profit_r(state, price) < 1.0 or state["stop"] < state["entry"]:
        return None
    rr = guard.reward_risk(price, state["stop"], price + 3.0 * atr, rt)
    if not guard.check_rr(rr, "add", r).ok:
        return None
    add_risk = min(0.5 * risk_per_trade, max(0.0, remaining_budget - committed_risk))
    if add_risk <= 0:
        return None
    amount = guard.position_amount(add_risk, (price - state["stop"]) / price, rt)
    if amount < float(r.get("min_order_idr", 0)):          # tambahan di bawah minimum order tidak ada gunanya
        return None
    return {"action": "ADD", "amount_idr": amount, "risk_idr": add_risk, "rr": rr}
