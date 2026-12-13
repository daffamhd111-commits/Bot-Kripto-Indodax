"""Jurnal trade terstruktur dan pemantau pembusukan strategi (Arsitektur v2, bagian 9 #10, #11).

Disimpan di tabel `decisions` (jenis 'journal') sehingga bertahan setelah bot dimulai ulang. Satu entri = satu POSISI
(bagian yang dijual bertahap digabung), lengkap dengan strategi, alasan keluar, dan hasil bersih setelah biaya.
"""
from __future__ import annotations

from dataclasses import dataclass


@dataclass
class JournalEntry:
    ts: float
    pair: str
    strategy: str
    pnl_idr: float
    fee_idr: float = 0.0
    reason: str = ""
    ret_pct: float = 0.0          # hasil bersih relatif terhadap modal posisi (untuk statistik/Kelly)
    r: float = 0.0                # kelipatan risiko awal


class TradeJournal:
    """Mencatat hasil trade per strategi dan menonaktifkan strategi yang membusuk."""

    def __init__(self, entries: list[JournalEntry] | None = None):
        self.entries: list[JournalEntry] = list(entries or [])

    def record(self, ts: float, pair: str, strategy: str, pnl_idr: float, fee_idr: float = 0.0, reason: str = "",
               ret_pct: float = 0.0, r: float = 0.0) -> None:
        self.entries.append(JournalEntry(ts, pair, strategy, float(pnl_idr), float(fee_idr), reason, float(ret_pct), float(r)))

    # ---------- persistensi ----------
    @classmethod
    def from_store(cls, store, limit: int = 2000) -> "TradeJournal":
        rows = reversed(store.decisions("journal", limit))        # decisions() terbaru dulu -> balik ke lama->baru
        entries = []
        for _, ts, pair, p in rows:
            entries.append(JournalEntry(float(p.get("ts", ts)), pair, p.get("strategy", "legacy"), float(p.get("pnl_idr", 0.0)),
                                        float(p.get("fee_idr", 0.0)), p.get("reason", ""), float(p.get("ret_pct", 0.0)),
                                        float(p.get("r", 0.0))))
        return cls(entries)

    @staticmethod
    def write(store, ts: float, pair: str, strategy: str, pnl_idr: float, fee_idr: float, reason: str,
              ret_pct: float, r: float) -> None:
        store.log(pair, "journal", {"ts": ts, "strategy": strategy, "pnl_idr": round(pnl_idr, 2), "fee_idr": round(fee_idr, 2),
                                    "reason": str(reason)[:120], "ret_pct": round(ret_pct, 4), "r": round(r, 4)})

    # ---------- statistik ----------
    def strategy_stats(self, strategy: str, window: int = 20) -> dict:
        rows = [e.pnl_idr for e in self.entries if e.strategy == strategy]
        recent = rows[-window:] if window > 0 else rows
        n = len(recent)
        if n == 0:
            return {"n": 0, "win_rate": 0.0, "avg_win": 0.0, "avg_loss": 0.0, "expectancy": 0.0}
        wins = [p for p in recent if p > 0]
        losses = [-p for p in recent if p < 0]
        win_rate = len(wins) / n
        avg_win = sum(wins) / len(wins) if wins else 0.0
        avg_loss = sum(losses) / len(losses) if losses else 0.0
        exp = win_rate * avg_win - (1.0 - win_rate) * avg_loss
        return {"n": n, "win_rate": round(win_rate, 4), "avg_win": round(avg_win, 2),
                "avg_loss": round(avg_loss, 2), "expectancy": round(exp, 2)}

    def pct_trades(self, strategy: str) -> list[dict]:
        """Format yang dipahami strategies.stats.stats_from_trades (hasil dalam % per posisi)."""
        return [{"strategy": e.strategy, "ret_pct": e.ret_pct, "r": e.r} for e in self.entries if e.strategy == strategy]

    def is_decayed(self, strategy: str, min_trades: int = 10, window: int = 20) -> bool:
        st = self.strategy_stats(strategy, window=window)
        return st["n"] >= min_trades and st["expectancy"] <= 0.0

    def disabled_strategies(self, min_trades: int = 10, window: int = 20) -> set[str]:
        names = {e.strategy for e in self.entries if e.strategy != "legacy"}
        return {name for name in names if self.is_decayed(name, min_trades=min_trades, window=window)}
