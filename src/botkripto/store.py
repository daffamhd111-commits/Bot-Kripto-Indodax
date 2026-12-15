"""Penyimpanan SQLite: posisi, trade, status halt, audit keputusan."""
import json
import sqlite3
import time
from dataclasses import dataclass
from pathlib import Path


@dataclass
class Position:
    pair: str
    qty: float
    entry_price: float
    stop_price: float
    cost_idr: float   # total uang keluar saat beli (termasuk biaya)
    ts: float


SCHEMA_VERSION = 1

# Migrasi berversi: setiap entri hanya dijalankan sekali, dari versi (indeks) ke versi berikutnya.
# Tambahkan skrip baru di akhir daftar dan naikkan SCHEMA_VERSION. Jangan mengubah entri lama.
_MIGRATIONS: tuple[str, ...] = (
    """
    CREATE TABLE IF NOT EXISTS kv(key TEXT PRIMARY KEY, value TEXT);
    CREATE TABLE IF NOT EXISTS positions(pair TEXT PRIMARY KEY, qty REAL, entry_price REAL,
        stop_price REAL, cost_idr REAL, ts REAL);
    CREATE TABLE IF NOT EXISTS trades(id INTEGER PRIMARY KEY AUTOINCREMENT, ts REAL, day TEXT,
        pair TEXT, side TEXT, price REAL, qty REAL, fee_idr REAL, pnl_idr REAL, reason TEXT);
    CREATE TABLE IF NOT EXISTS decisions(id INTEGER PRIMARY KEY AUTOINCREMENT, ts REAL,
        pair TEXT, kind TEXT, payload TEXT);
    CREATE INDEX IF NOT EXISTS idx_decisions_ts ON decisions(ts);
    CREATE INDEX IF NOT EXISTS idx_decisions_kind ON decisions(kind, id DESC);
    """,
)


class Store:
    def __init__(self, path: str = ":memory:"):
        # SQLite dapat membuat berkas DB, tetapi tidak membuat folder induknya.
        # Pastikan `data/` tersedia saat bot pertama kali dijalankan.
        if path != ":memory:" and not path.startswith("file:"):
            Path(path).expanduser().parent.mkdir(parents=True, exist_ok=True)
        self.db = sqlite3.connect(path)
        self.migrate()

    def migrate(self) -> int:
        """Terapkan migrasi yang belum pernah dijalankan; idempoten dan aman untuk DB lama."""
        current = int(self.db.execute("PRAGMA user_version").fetchone()[0])
        if current > SCHEMA_VERSION:
            raise RuntimeError(f"database versi {current} lebih baru dari aplikasi ({SCHEMA_VERSION}); "
                               "jangan turunkan versi aplikasi, pulihkan backup yang sesuai")
        for version in range(current, SCHEMA_VERSION):
            self.db.executescript(_MIGRATIONS[version])
            self.db.execute(f"PRAGMA user_version = {version + 1}")
            self.db.commit()
        return SCHEMA_VERSION

    def schema_version(self) -> int:
        return int(self.db.execute("PRAGMA user_version").fetchone()[0])

    # --- kv
    def get(self, key, default=None):
        r = self.db.execute("SELECT value FROM kv WHERE key=?", (key,)).fetchone()
        return json.loads(r[0]) if r else default

    def set(self, key, value):
        self.db.execute("INSERT INTO kv(key,value) VALUES(?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                        (key, json.dumps(value)))
        self.db.commit()

    # --- halt
    def halted(self) -> str | None:
        return self.get("halted")

    def halt(self, reason: str):
        self.set("halted", reason)

    def reset_halt(self):
        self.set("halted", None)
        self.set("paused_day", None)

    def paused_day(self):
        return self.get("paused_day")

    def pause_day(self, day: str):
        self.set("paused_day", day)

    # --- posisi
    def positions(self) -> list[Position]:
        return [Position(*r) for r in self.db.execute(
            "SELECT pair,qty,entry_price,stop_price,cost_idr,ts FROM positions")]

    def get_position(self, pair) -> Position | None:
        r = self.db.execute("SELECT pair,qty,entry_price,stop_price,cost_idr,ts FROM positions WHERE pair=?",
                            (pair,)).fetchone()
        return Position(*r) if r else None

    def open_position(self, p: Position):
        self.db.execute("INSERT OR REPLACE INTO positions VALUES(?,?,?,?,?,?)",
                        (p.pair, p.qty, p.entry_price, p.stop_price, p.cost_idr, p.ts))
        self.db.commit()

    def close_position(self, pair):
        self.db.execute("DELETE FROM positions WHERE pair=?", (pair,))
        self.db.commit()

    # --- trade
    def add_trade(self, ts, day, pair, side, price, qty, fee_idr, pnl_idr=0.0, reason=""):
        self.db.execute("INSERT INTO trades(ts,day,pair,side,price,qty,fee_idr,pnl_idr,reason) VALUES(?,?,?,?,?,?,?,?,?)",
                        (ts, day, pair, side, price, qty, fee_idr, pnl_idr, reason))
        self.db.commit()

    def realized_total(self) -> float:
        return self.db.execute("SELECT COALESCE(SUM(pnl_idr),0) FROM trades WHERE side='sell'").fetchone()[0]

    def realized_day(self, day: str) -> float:
        return self.db.execute("SELECT COALESCE(SUM(pnl_idr),0) FROM trades WHERE side='sell' AND day=?",
                               (day,)).fetchone()[0]

    def trades(self):
        return self.db.execute("SELECT ts,day,pair,side,price,qty,fee_idr,pnl_idr,reason FROM trades ORDER BY id").fetchall()

    # --- audit
    def log(self, pair, kind, payload: dict):
        self.db.execute("INSERT INTO decisions(ts,pair,kind,payload) VALUES(?,?,?,?)",
                        (time.time(), pair, kind, json.dumps(payload, default=str)))
        self.db.commit()

    def decisions(self, kind: str, limit: int = 200) -> list:
        """Baca log audit terbaru berdasarkan jenis: [(id, ts, pair, payload)]. Hanya-baca."""
        rows = self.db.execute("SELECT id,ts,pair,payload FROM decisions WHERE kind=? ORDER BY id DESC LIMIT ?",
                               (kind, int(limit))).fetchall()
        return [(i, ts, pair, json.loads(payload)) for i, ts, pair, payload in rows]
