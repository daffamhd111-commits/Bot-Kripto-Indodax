"""Backtest dengan biaya, slippage, batas rugi absolut yang sama dengan bot live (tanpa AI/berita)."""
import numpy as np
import pandas as pd
from . import signals
from .broker import PaperBroker
from .risk import RiskManager
from .store import Store, Position


def run(df: pd.DataFrame, cfg: dict, pair: str = "BTC/IDR") -> dict:
    store = Store(":memory:")
    risk = RiskManager(cfg, store)
    broker = PaperBroker(cfg)
    warm = cfg["strategy"]["regime"] + 2
    n = len(df)
    pending = None
    curve, halted_at = [], None

    def do_sell(px, ts, day, reason):
        pos = store.get_position(pair)
        f = broker.sell(pair, pos.qty, px)
        store.add_trade(ts.timestamp(), day, pair, "sell", f.price, f.qty, f.fee_idr, f.net_idr - pos.cost_idr, reason)
        store.close_position(pair)

    for i in range(warm, n):
        bar, ts = df.iloc[i], df.index[i]
        day = str(ts.date())
        pos = store.get_position(pair)
        if pending and pending[0] == "buy" and not pos:
            f = broker.buy(pair, pending[1], float(bar["open"]))
            store.open_position(Position(pair, f.qty, f.price, f.price * (1 - pending[2]), f.net_idr, ts.timestamp()))
            store.add_trade(ts.timestamp(), day, pair, "buy", f.price, f.qty, f.fee_idr, 0.0, "entry")
        elif pending and pending[0] == "sell" and pos:
            do_sell(float(bar["open"]), ts, day, "sinyal keluar")
        pending = None
        pos = store.get_position(pair)
        if pos and float(bar["low"]) <= pos.stop_price:
            do_sell(min(float(bar["open"]), pos.stop_price), ts, day, "stop loss")
            pos = None
        close = float(bar["close"])
        unreal = risk.unrealized({pair: close})
        action, _ = risk.check_loss_limits(unreal, day)
        if action == "halt":
            if pos:
                do_sell(close, ts, day, "halt")
            store.halt("batas rugi total")
            halted_at = ts
            curve.append(cfg["capital_idr"] + store.realized_total())
            break
        if action == "pause":
            if pos:
                do_sell(close, ts, day, "batas harian")
                pos = None
            store.pause_day(day)
        sig = signals.evaluate(df.iloc[max(0, i - 299): i + 1], cfg, in_position=pos is not None)
        if pos and sig.action == "sell":
            pending = ("sell",)
        elif not pos and sig.action == "buy" and i + 1 < n:
            d = risk.size_entry(sig, risk.free_cash(), 0, 0.0, day, sig.price, 0.0, 1.0, None)
            if d.approved:
                pending = ("buy", d.idr_amount, sig.stop_pct)
        curve.append(cfg["capital_idr"] + store.realized_total() + risk.unrealized({pair: close}))

    sells = [t for t in store.trades() if t[3] == "sell"]
    pnls = np.array([t[7] for t in sells]) if sells else np.array([])
    eq = np.array(curve) if curve else np.array([cfg["capital_idr"]])
    peak = np.maximum.accumulate(eq)
    maxdd = float((peak - eq).max())
    gains, losses = pnls[pnls > 0].sum(), -pnls[pnls < 0].sum()
    first, last = float(df["close"].iloc[warm]), float(df["close"].iloc[min(n - 1, warm + len(curve) - 1)])
    return {
        "bars": len(curve), "trades": len(sells),
        "pnl_idr": float(eq[-1] - cfg["capital_idr"]),
        "max_drawdown_idr": maxdd,
        "win_rate": float((pnls > 0).mean()) if len(pnls) else 0.0,
        "profit_factor": float(gains / losses) if losses > 0 else (float("inf") if gains > 0 else 0.0),
        "buy_hold_pnl_idr": float(cfg["capital_idr"] * (last / first - 1)) if first else 0.0,
        "halted_at": str(halted_at) if halted_at else None,
        "max_loss_cap_idr": cfg["risk"]["max_total_loss_idr"],
    }


def report(df: pd.DataFrame, cfg: dict, pair: str) -> dict:
    """Seluruh data, plus 40% terakhir sebagai potongan out-of-sample kasar."""
    warm = cfg["strategy"]["regime"] + 2
    cut = max(warm, int(len(df) * 0.6))
    return {"seluruh": run(df, cfg, pair), "40%_terakhir": run(df.iloc[cut - warm:], cfg, pair)}
