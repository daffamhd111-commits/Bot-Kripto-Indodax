"""Backtest dengan biaya, slippage, batas rugi absolut yang sama dengan bot live (tanpa AI/berita)."""
from __future__ import annotations

import copy
import numpy as np
import pandas as pd

from . import signals, guard
from .broker import PaperBroker
from .config import cost_fractions
from .risk import RiskManager
from .store import Position, Store


def _run_v2(df: pd.DataFrame, cfg: dict, pair: str) -> dict:
    """Simulasi v2 memakai strategi yang sama dengan pemindai, fill candle berikutnya, dan sizing konservatif."""
    from .strategies import stats as strat_stats

    capital = float(cfg["capital_idr"])
    r = cfg["risk"]
    costs = cost_fractions(cfg)
    hard_limit = float(r["max_total_loss_idr"]) * float(r["hard_stop_buffer"])
    trades = strat_stats.simulate(df, cfg)
    equity, peak, maxdd = capital, capital, 0.0
    daily_pnl, pnls, gains, losses = {}, [], 0.0, 0.0
    halted_at = None
    counted = 0
    sells = []

    for trade in trades:
        day = str(trade["entry_ts"])[:10]
        loss_so_far = max(0.0, capital - equity)
        remaining = max(0.0, hard_limit - loss_so_far)
        daily_left = float(r["max_daily_loss_idr"]) + daily_pnl.get(day, 0.0)
        entry_ts = pd.Timestamp(trade["entry_ts"]).timestamp()
        throttle = guard.throttle(cfg, loss_so_far, sells, entry_ts)
        if throttle["paused"]:
            continue
        profile = guard.profile(cfg, throttle["profile"])
        profile_risk = min(float(r["risk_per_trade_idr"]),
                           float((profile or {}).get("risiko_per_trade_idr", r["risk_per_trade_idr"])))
        risk_idr = min(guard.risk_per_trade(profile_risk, None, capital, remaining, r), daily_left)
        risk_frac = float(trade.get("risk_frac", 0.0))
        if not np.isfinite(risk_frac) or risk_frac <= 0:
            continue
        amount = min(risk_idr / risk_frac, capital * float(r["max_exposure_pct"]), max(0.0, equity))
        gap_cap = guard.max_gap_amount(remaining, 0.0, float(r.get("gap_tolerance_pct", 20)) / 100.0,
                                       costs["roundtrip"])
        amount = min(amount, gap_cap)
        if amount < float(r["min_order_idr"]):
            continue

        pnl = amount * float(trade["ret_pct"]) / 100.0
        equity += pnl
        exit_ts = pd.Timestamp(trade["exit_ts"])
        exit_day = str(trade["exit_ts"])[:10]
        daily_pnl[exit_day] = daily_pnl.get(exit_day, 0.0) + pnl
        sells.append((exit_ts.timestamp(), pnl))
        pnls.append(pnl)
        counted += 1
        gains += max(0.0, pnl)
        losses += max(0.0, -pnl)
        peak = max(peak, equity)
        maxdd = max(maxdd, peak - equity)
        if capital - equity >= hard_limit:
            halted_at = trade["exit_ts"]
            break

    warm = int(cfg["strategy"]["regime"]) + 2
    closes = df["close"].to_numpy(dtype=float)
    first = float(closes[warm]) if len(df) > warm else 0.0
    last = float(closes[-1]) if len(df) > warm else first
    return {
        "bars": max(0, len(df) - warm),
        "trades": counted,
        "pnl_idr": equity - capital,
        "max_drawdown_idr": maxdd,
        "win_rate": sum(p > 0 for p in pnls) / len(pnls) if pnls else 0.0,
        "profit_factor": gains / losses if losses > 0 else (float("inf") if gains > 0 else 0.0),
        "buy_hold_pnl_idr": capital * (last / first - 1.0) if first else 0.0,
        "halted_at": halted_at,
        "max_loss_cap_idr": float(r["max_total_loss_idr"]),
        "simulasi": "v2; ukuran risiko minimum sampel, batas gap/harian/total; tanpa AI/berita",
    }


def run(df: pd.DataFrame, cfg: dict, pair: str = "BTC/IDR") -> dict:
    if cfg.get("entry_engine") == "v2":
        return _run_v2(df, cfg, pair)
    store = Store(":memory:")
    risk = RiskManager(cfg, store)
    broker = PaperBroker(cfg)
    warm = int(cfg["strategy"]["regime"]) + 2
    n = len(df)
    pending: tuple[str, float, float] | None = None
    curve: list[float] = []
    halted_at: pd.Timestamp | None = None

    opens = df["open"].to_numpy(dtype=float)
    lows = df["low"].to_numpy(dtype=float)
    closes = df["close"].to_numpy(dtype=float)
    capital_idr = float(cfg["capital_idr"])

    def do_sell(px: float, ts: pd.Timestamp, day: str, reason: str) -> None:
        pos = store.get_position(pair)
        if pos is None:
            return
        f = broker.sell(pair, pos.qty, px)
        store.add_trade(ts.timestamp(), day, pair, "sell", f.price, f.qty, f.fee_idr, f.net_idr - pos.cost_idr, reason)
        store.close_position(pair)

    for i in range(warm, n):
        raw_ts = df.index[i]
        ts = raw_ts if isinstance(raw_ts, pd.Timestamp) else pd.Timestamp(str(raw_ts))
        day = str(ts.date())
        open_px = float(opens[i])
        low_px = float(lows[i])
        close_px = float(closes[i])

        pos = store.get_position(pair)
        if pending is not None:
            p_side, p_amount, p_stop = pending
            if p_side == "buy" and pos is None:
                f = broker.buy(pair, p_amount, open_px)
                store.open_position(Position(pair, f.qty, f.price, f.price * (1.0 - p_stop), f.net_idr, ts.timestamp()))
                store.add_trade(ts.timestamp(), day, pair, "buy", f.price, f.qty, f.fee_idr, 0.0, "entry")
            elif p_side == "sell" and pos is not None:
                do_sell(open_px, ts, day, "sinyal keluar")
            pending = None

        pos = store.get_position(pair)
        if pos is not None and low_px <= pos.stop_price:
            do_sell(min(open_px, pos.stop_price), ts, day, "stop loss")
            pos = None

        unreal = risk.unrealized({pair: close_px})
        action, _ = risk.check_loss_limits(unreal, day)
        if action == "halt":
            if pos is not None:
                do_sell(close_px, ts, day, "halt")
            store.halt("batas rugi total")
            halted_at = ts
            curve.append(capital_idr + store.realized_total())
            break
        if action == "pause":
            if pos is not None:
                do_sell(close_px, ts, day, "batas harian")
                pos = None
            store.pause_day(day)

        sig = signals.evaluate(df.iloc[max(0, i - 299): i + 1], cfg, in_position=pos is not None)
        if pos is not None and sig.action == "sell":
            pending = ("sell", 0.0, 0.0)
        elif pos is None and sig.action == "buy" and i + 1 < n:
            d = risk.size_entry(sig, risk.free_cash(), 0, 0.0, day, sig.price, 0.0, 1.0, None)
            if d.approved:
                pending = ("buy", float(d.idr_amount), float(sig.stop_pct or 0.0))

        curve.append(capital_idr + store.realized_total() + risk.unrealized({pair: close_px}))

    sells = [t for t in store.trades() if t[3] == "sell"]
    pnls = [float(t[7]) for t in sells]
    eq = np.array(curve, dtype=float) if curve else np.array([capital_idr], dtype=float)
    peak = np.maximum.accumulate(eq)
    maxdd = float(np.max(peak - eq))
    gains = sum(p for p in pnls if p > 0.0)
    losses = -sum(p for p in pnls if p < 0.0)
    first = float(closes[warm]) if n > warm else 0.0
    last = float(closes[min(n - 1, warm + len(curve) - 1)]) if n > warm and curve else first

    return {
        "bars": len(curve),
        "trades": len(sells),
        "pnl_idr": float(eq[-1] - capital_idr),
        "max_drawdown_idr": maxdd,
        "win_rate": (sum(1 for p in pnls if p > 0.0) / len(pnls)) if pnls else 0.0,
        "profit_factor": (gains / losses) if losses > 0.0 else (float("inf") if gains > 0.0 else 0.0),
        "buy_hold_pnl_idr": (capital_idr * (last / first - 1.0)) if first else 0.0,
        "halted_at": str(halted_at) if halted_at is not None else None,
        "max_loss_cap_idr": cfg["risk"]["max_total_loss_idr"],
    }


def report(df: pd.DataFrame, cfg: dict, pair: str = "BTC/IDR") -> dict:
    """Seluruh data, plus 40% terakhir sebagai potongan out-of-sample kasar."""
    warm = int(cfg["strategy"]["regime"]) + 2
    cut = max(warm, int(len(df) * 0.6))
    return {"seluruh": run(df, cfg, pair), "40%_terakhir": run(df.iloc[cut - warm:], cfg, pair)}


def walk_forward(df: pd.DataFrame, cfg: dict, pair: str = "BTC/IDR", folds: int = 3) -> dict:
    """Validasi walk-forward: data latih dan data uji terpisah di beberapa rentang waktu."""
    warm = int(cfg["strategy"]["regime"]) + 2
    usable = len(df) - warm
    if usable < folds * 20 or folds < 2:
        res = run(df, cfg, pair)
        return {"folds": [res], "approved": False, "reason": "data tidak cukup untuk walk-forward"}
    step = usable // folds
    results = []
    for k in range(folds):
        test_start = warm + k * step
        test_end = len(df) if k == folds - 1 else warm + (k + 1) * step
        slice_df = df.iloc[max(0, test_start - warm): test_end]
        results.append(run(slice_df, cfg, pair))
    positive_folds = sum(1 for r in results if r["pnl_idr"] > 0)
    halted_any = any(r["halted_at"] is not None for r in results)
    # Strategi yang hanya bagus pada satu rentang waktu tidak boleh dipakai.
    approved = (not halted_any) and positive_folds > (folds / 2) and sum(r["trades"] for r in results) > 0
    return {
        "folds": results,
        "positive_folds": positive_folds,
        "total_folds": folds,
        "approved": approved,
        "reason": "konsisten lintas rentang waktu" if approved else "hanya bagus di satu rentang atau kena halt",
    }


def parameter_sensitivity(
    df: pd.DataFrame,
    cfg: dict,
    pair: str = "BTC/IDR",
    fast_values: tuple[int, ...] = (15, 20, 25),
    slow_values: tuple[int, ...] = (40, 50, 60),
) -> list[dict]:
    """Uji sensitivitas parameter SMA cepat/lambat untuk mendeteksi overfitting."""
    out = []
    for f in fast_values:
        for s in slow_values:
            if f >= s:
                continue
            c = copy.deepcopy(cfg)
            c["strategy"]["fast"] = f
            c["strategy"]["slow"] = s
            res = run(df, c, pair)
            out.append({
                "fast": f,
                "slow": s,
                "pnl_idr": res["pnl_idr"],
                "trades": res["trades"],
                "max_drawdown_idr": res["max_drawdown_idr"],
            })
    return out