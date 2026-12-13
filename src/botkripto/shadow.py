"""Bot bayangan A/B pada data yang sama + aturan kelayakan parlemen untuk live (Arsitektur v2, bagian 7).

Bot A = aturan tetap, Bot B = dipimpin parlemen. Keduanya buku VIRTUAL (tanpa order sungguhan) yang memakai aturan
posisi, biaya, dan ukuran yang sama sehingga perbandingannya adil. Parlemen baru boleh memimpin live bila B terbukti
lebih baik dari A setelah biaya pada sampel yang cukup. Keterbatasan: sizing virtual disederhanakan (tanpa batas
harian/portofolio), jadi angkanya pembanding relatif, bukan prediksi saldo.
"""
from __future__ import annotations

import math
from dataclasses import dataclass, field

from . import guard
from . import position_manager as pm
from .config import cost_fractions


@dataclass
class ShadowCurve:
    name: str
    capital_idr: float
    pnls: list[float] = field(default_factory=list)
    fees: list[float] = field(default_factory=list)
    guard_rejections: int = 0
    quorum_rejections: int = 0
    faction_deltas: dict[str, list[float]] = field(default_factory=dict)

    def record_trade(self, net_pnl_idr: float, fee_idr: float = 0.0) -> None:
        self.pnls.append(float(net_pnl_idr))
        self.fees.append(float(fee_idr))

    def record_rejection(self, kind: str = "guard") -> None:
        if kind == "quorum":
            self.quorum_rejections += 1
        else:
            self.guard_rejections += 1

    def record_faction_value(self, faction_id: str, delta_idr: float) -> None:
        self.faction_deltas.setdefault(faction_id, []).append(float(delta_idr))

    def summary(self) -> dict:
        eq = peak = self.capital_idr
        maxdd = 0.0
        for p in self.pnls:
            eq += p
            peak = max(peak, eq)
            maxdd = max(maxdd, peak - eq)
        return {"name": self.name, "trades": len(self.pnls), "net_pnl_idr": round(sum(self.pnls), 2),
                "total_fee_idr": round(sum(self.fees), 2), "max_drawdown_idr": round(maxdd, 2),
                "guard_rejections": self.guard_rejections, "quorum_rejections": self.quorum_rejections,
                "faction_value_idr": {k: round(sum(v), 2) for k, v in self.faction_deltas.items()}}

    def to_dict(self) -> dict:
        return {"pnls": self.pnls, "fees": self.fees, "guard": self.guard_rejections, "quorum": self.quorum_rejections,
                "factions": self.faction_deltas}

    def load(self, d: dict) -> None:
        self.pnls, self.fees = list(d.get("pnls", [])), list(d.get("fees", []))
        self.guard_rejections, self.quorum_rejections = int(d.get("guard", 0)), int(d.get("quorum", 0))
        self.faction_deltas = {k: list(v) for k, v in (d.get("factions") or {}).items()}


class VirtualBook:
    """Buku virtual: membuka dan mengelola posisi dengan position_manager.decide() yang sama dengan runner."""

    def __init__(self, curve: ShadowCurve):
        self.curve = curve
        self.positions: dict[str, dict] = {}

    def open(self, pair: str, price: float, stop: float, target: float | None, strategy: str, risk_idr: float,
             cfg: dict, ts: float, size_mult: float = 1.0) -> bool:
        if pair in self.positions or price <= 0 or stop <= 0 or stop >= price:
            return False
        c, r = cost_fractions(cfg), cfg["risk"]
        amount = guard.position_amount(risk_idr * size_mult, (price - stop) / price, c["roundtrip"])
        amount = min(amount, r["max_exposure_pct"] * cfg["capital_idr"] / max(1, r.get("max_open_positions", 1)))
        if amount < r["min_order_idr"]:
            self.curve.record_rejection("guard")
            return False
        entry = price * (1 + c["slip"])
        qty = amount / (entry * (1 + c["fee_rate"]))
        self.positions[pair] = {"state": pm.new_state(entry, stop, target, ts, strategy), "qty": qty, "cost": amount}
        return True

    def _sell(self, pair: str, price: float, fraction: float, cfg: dict) -> tuple[float, float]:
        c, pos = cost_fractions(cfg), self.positions[pair]
        qty = pos["qty"] * fraction
        proceeds = qty * price * (1 - c["slip"]) * (1 - c["fee_rate"] - c["tax_sell"])
        cost = pos["cost"] * fraction
        fee = qty * price * (c["fee_rate"] + c["tax_sell"])
        pos["qty"] -= qty
        pos["cost"] -= cost
        return proceeds - cost, fee

    def on_price(self, pair: str, price: float, cfg: dict, atr: float | None = None, exhaustion: float | None = None,
                 now_ts: float | None = None) -> None:
        pos = self.positions.get(pair)
        if pos is None:
            return
        state = pos["state"]
        act = pm.decide(state, price, cfg, atr=atr, exhaustion=exhaustion, now_ts=now_ts,
                        bar_seconds=float(cfg.get("timeframe_hours", 4)) * 3600)
        if act["action"] == "EXIT":
            pnl, fee = self._sell(pair, price, 1.0, cfg)
            self.curve.record_trade(pnl + pos.get("realized", 0.0), fee + pos.get("fees", 0.0))
            del self.positions[pair]
        elif act["action"] == "PARTIAL":
            pnl, fee = self._sell(pair, price, act["fraction"], cfg)
            pos["realized"] = pos.get("realized", 0.0) + pnl
            pos["fees"] = pos.get("fees", 0.0) + fee
            pm.apply_partial(state, act["new_stop"])
        elif act["action"] == "TIGHTEN":
            state["stop"] = max(state["stop"], act["new_stop"])

    def to_dict(self) -> dict:
        return {"positions": self.positions}

    def load(self, d: dict) -> None:
        self.positions = dict(d.get("positions") or {})


class ShadowAB:
    """Membandingkan Bot A (aturan tetap) vs Bot B (dipimpin parlemen) pada data yang sama."""

    def __init__(self, capital_idr: float):
        self.a = ShadowCurve("A_aturan_tetap", capital_idr)
        self.b = ShadowCurve("B_parlemen", capital_idr)
        self.book_a, self.book_b = VirtualBook(self.a), VirtualBook(self.b)

    def to_dict(self) -> dict:
        return {"a": self.a.to_dict(), "b": self.b.to_dict(), "book_a": self.book_a.to_dict(), "book_b": self.book_b.to_dict()}

    @classmethod
    def from_dict(cls, d: dict | None, capital_idr: float) -> "ShadowAB":
        ab = cls(capital_idr)
        if d:
            ab.a.load(d.get("a", {}))
            ab.b.load(d.get("b", {}))
            ab.book_a.load(d.get("book_a", {}))
            ab.book_b.load(d.get("book_b", {}))
        return ab

    def parliament_approved_for_live(self, min_trades: int = 30) -> dict:
        sa, sb = self.a.summary(), self.b.summary()
        if min(sa["trades"], sb["trades"]) < min_trades:
            return {"approved": False, "confidence": "lemah", "mode_recommended": "aturan_tetap",
                    "reason": f"sampel belum cukup (A={sa['trades']}, B={sb['trades']}, minimal={min_trades})"}
        better_pnl = sb["net_pnl_idr"] > sa["net_pnl_idr"]
        acceptable_dd = sb["max_drawdown_idr"] <= max(sa["max_drawdown_idr"] * 1.25, 1.0)
        approved = better_pnl and acceptable_dd
        return {"approved": approved, "confidence": "cukup", "mode_recommended": "parlemen" if approved else "aturan_tetap",
                "reason": ("Bot B unggul bersih setelah biaya dengan drawdown terkendali" if approved
                           else "Bot B belum mengungguli aturan tetap (Bot A); jalankan aturan tetap")}
