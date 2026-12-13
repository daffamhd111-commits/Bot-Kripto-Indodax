"""Lapisan risiko: gerbang wajib sebelum order. Batas rugi total bersifat ABSOLUT (Rupiah)."""
from dataclasses import dataclass
from . import guard
from .config import cost_fractions
from .signals import Signal


@dataclass
class Decision:
    approved: bool
    idr_amount: float = 0.0
    reason: str = ""


class RiskManager:
    def __init__(self, cfg: dict, store):
        self.cfg = cfg
        self.r = cfg["risk"]
        self.cost = cost_fractions(cfg)
        self.store = store

    def free_cash(self) -> float:
        used = sum(p.cost_idr for p in self.store.positions())
        return self.cfg["capital_idr"] + self.store.realized_total() - used

    def unrealized(self, prices: dict) -> float:
        """Estimasi untung/rugi belum realisasi bila dijual sekarang (sudah dipotong fee, pajak, slippage)."""
        c = self.cost
        total = 0.0
        for p in self.store.positions():
            px = prices.get(p.pair, p.entry_price)
            total += p.qty * px * (1 - c["fee_rate"] - c["tax_sell"] - c["slip"]) - p.cost_idr
        return total

    # ---- batas kerugian ----
    def hard_limit_idr(self) -> float:
        return self.r["max_total_loss_idr"] * self.r["hard_stop_buffer"]

    def check_loss_limits(self, unrealized: float, day: str):
        """Return (aksi, alasan). aksi: 'halt' (permanen), 'pause' (sampai besok), atau None."""
        total = self.store.realized_total() + unrealized
        if total <= -self.hard_limit_idr():
            return "halt", f"batas rugi total tercapai: {total:,.0f} IDR (batas {self.hard_limit_idr():,.0f})"
        daily = self.store.realized_day(day) + unrealized
        if daily <= -self.r["max_daily_loss_idr"]:
            return "pause", f"batas rugi harian tercapai: {daily:,.0f} IDR"
        return None, ""

    def loss_so_far(self, unrealized: float) -> float:
        return max(0.0, -(self.store.realized_total() + unrealized))

    # ---- penentuan ukuran dan persetujuan entri ----
    def size_entry(self, sig: Signal, capital_idr_free: float, n_open: int, unrealized: float,
                   day: str, ticker_price: float, data_age_hours: float,
                   ai_mult: float = 1.0, hard_flags: list | None = None, risk_cap_idr: float | None = None) -> Decision:
        r = self.r
        if self.store.halted():
            return Decision(False, reason=f"bot halt: {self.store.halted()}")
        if self.store.paused_day() == day:
            return Decision(False, reason="dijeda sampai besok (rugi harian)")
        if self.store.get("entries_disabled"):
            return Decision(False, reason="entri dinonaktifkan (/stop)")
        if hard_flags:
            return Decision(False, reason=f"kata kunci berita berisiko: {','.join(hard_flags)}")
        if sig.action != "buy" or sig.stop_price <= 0 or sig.stop_pct <= 0:
            return Decision(False, reason="bukan sinyal beli bersetop valid")
        if n_open >= r["max_open_positions"]:
            return Decision(False, reason="batas posisi terbuka")
        if data_age_hours > r["max_data_age_hours"]:
            return Decision(False, reason=f"data basi ({data_age_hours:.1f} jam)")
        dev = abs(ticker_price - sig.price) / sig.price * 100
        if dev > r["max_price_deviation_pct"]:
            return Decision(False, reason=f"harga menyimpang {dev:.2f}% dari candle terakhir")
        if sig.atr_pct * 2 < r["min_edge_multiple"] * self.cost["roundtrip"]:
            return Decision(False, reason="gerak yang diharapkan terlalu kecil dibanding biaya")
        if not (0.0 < ai_mult <= 1.0):
            return Decision(False, reason="pengali AI tidak valid")

        # Risiko posisi yang SUDAH terbuka (bila kena stop) dikurangkan: total risiko tidak melebihi sisa anggaran.
        committed = guard.open_risk(self.store.positions())
        usable_total = self.hard_limit_idr() - self.loss_so_far(unrealized) - committed
        daily_left = r["max_daily_loss_idr"] + (self.store.realized_day(day) + unrealized)
        risk_idr = min(r["risk_per_trade_idr"], usable_total, daily_left)
        if risk_cap_idr is not None:            # batas dari statistik setup / Kelly: hanya boleh memperkecil
            risk_idr = min(risk_idr, max(0.0, float(risk_cap_idr)))
        risk_idr *= ai_mult                     # pengali AI selalu memperkecil ukuran yang sudah dibatasi
        if risk_idr <= 0:
            return Decision(False, reason="anggaran risiko habis")
        # rugi saat stop kena = jumlah * (jarak stop + biaya putaran + slippage sudah di roundtrip)
        amount = risk_idr / (sig.stop_pct + self.cost["roundtrip"])
        cap_exposure = r["max_exposure_pct"] * self.cfg["capital_idr"]
        amount = min(amount, cap_exposure, capital_idr_free)
        # Batas gap: stop bersifat perangkat lunak, jadi rugi saat gap dibatasi oleh UKURAN posisi (bukan stop).
        gap_pct = float(r.get("gap_tolerance_pct", 0) or 0)
        if gap_pct > 0:
            positions = self.store.positions()
            exposure = sum(p.cost_idr for p in positions)
            remaining = self.hard_limit_idr() - self.loss_so_far(unrealized)
            # Sisakan ruang untuk biaya posisi yang sudah terbuka dan bagi anggaran gap ke slot tersisa.
            gap_budget = remaining - exposure * self.cost["roundtrip"]
            gap_cap = guard.max_gap_amount(gap_budget, exposure, gap_pct, self.cost["roundtrip"])
            slots_left = max(1, int(r["max_open_positions"]) - n_open)
            amount = min(amount, gap_cap / slots_left * ai_mult)
        if amount < r["min_order_idr"]:
            return Decision(False, reason=f"ukuran order {amount:,.0f} di bawah minimum {r['min_order_idr']:,.0f}")
        return Decision(True, idr_amount=amount, reason="disetujui")
