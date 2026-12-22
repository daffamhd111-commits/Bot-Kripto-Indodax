"""Perintah operasional (kalibrasi, laporan, stres, ruin, kelayakan modal, pengawas). Tipis: logika ada di modul masing-masing."""
from __future__ import annotations

import json
from pathlib import Path

import pandas as pd

from . import feasibility, ruin, scanner, stress, watchdog
from .journal import TradeJournal
from .shadow import ShadowAB
from .strategies import stats as strat_stats


def _frames(cfg: dict, csvs: list[str]) -> dict:
    from .data import load_csv, resample
    out = {}
    for path in csvs:
        name = Path(path).stem.upper().replace("IDR", "/IDR").replace("//", "/").replace("_", "")
        if "/" not in name:
            name = f"{name}/IDR"
        out[name] = resample(load_csv(path), cfg["timeframe_hours"])
    return out


def calibrate(cfg: dict, csvs: list[str], btc_csv: str | None = None, save: bool = True) -> dict:
    """Statistik per strategi dari simulasi walk-forward (biaya penuh). Disimpan ke DB untuk Kelly/sampel minimum."""
    from .data import load_csv, resample
    min_sample = int(cfg["risk"].get("min_sample_trades", 30))
    frames = _frames(cfg, csvs)
    btc = resample(load_csv(btc_csv), cfg["timeframe_hours"]) if btc_csv else frames.get("BTC/IDR")
    rs_values = {}
    if btc is not None:
        for pair, df in frames.items():
            if pair == "BTC/IDR":
                continue
            pair_return = df["close"].pct_change(20) * 100
            btc_return = btc["close"].reindex(df.index, method="ffill").pct_change(20) * 100
            rs_values[pair] = pair_return - btc_return
    rs_ranks = None
    if len(rs_values) >= 4:
        rs_matrix = pd.DataFrame(rs_values)
        rs_ranks = rs_matrix.rank(axis=1, pct=True, method="average") * 100
        rs_ranks[rs_matrix.count(axis=1) < 4] = float("nan")
    pooled, per_file = [], []
    for pair, df in frames.items():
        rank_series = rs_ranks[pair].reindex(df.index) if rs_ranks is not None and pair in rs_ranks else None
        trades = strat_stats.simulate(df, cfg, btc_df=btc, rs_rank_series=rank_series)
        per_file.append({"pair": pair, "candle": len(df), "trade": len(trades),
                         "walk_forward": strat_stats.walk_forward(df, cfg, btc_df=btc, rs_rank_series=rank_series),
                         "diagnostik_volatilitas_momentum": strat_stats.volatility_bucket_stats(trades, min_sample)})
        pooled += trades
    per_strategy = strat_stats.per_strategy(pooled, min_sample)
    if save:
        from .store import Store
        Store(cfg["paths"]["db"]).set("bt_stats", per_strategy)
    return {"pooled": strat_stats.stats_from_trades(pooled, min_sample), "per_strategi": per_strategy, "per_pair": per_file,
            "diagnostik_volatilitas_momentum": strat_stats.volatility_bucket_stats(pooled, min_sample),
            "peringatan": ["Backtest TANPA AI dan berita; bukan bukti performa bot penuh.",
                           "Biaya (fee/pajak/slippage) di config berlabel placeholder.",
                           "Segmentasi rank ATR per candle sinyal hanya diagnostik; tidak mengubah keputusan entry dan bukan bukti keunggulan.",
                           "Kalibrasi v2 memakai fill candle berikutnya dan candle harian yang telah selesai; ranking RS hanya tersedia bila sedikitnya 4 pair berbagi data.",
                           f"Sampel < {min_sample} trade ditandai lemah dan TIDAK dipakai untuk Kelly (ukuran minimum)."]}


def scan_report(cfg: dict, csvs: list[str]) -> dict:
    """Apa yang akan diputuskan pemindai pada candle terakhir tiap CSV, dan mengapa bot jarang masuk."""
    frames = _frames(cfg, csvs)
    res = scanner.scan(frames, cfg, only=list(frames))
    return {"ringkasan": res.summary(), "penolakan": res.rejections, "contoh": res.examples,
            "kandidat": [{"pair": c["pair"], "strategi": c["strategy"], "rr_bersih": c["rr"], "skor": c["metrics"]["score"],
                          "dukungan_metode": c["method_evidence"]["support"],
                          "pertentangan_metode": c["method_evidence"]["against"],
                          "bukti_metode": c["method_evidence"]["methods"],
                          "sampel": c["metrics"]["sampel_statistik"]} for c in res.candidates]}


def report(cfg: dict) -> dict:
    from . import parliament_audit
    from .report import weekly_report
    from .store import Store
    store = Store(cfg["paths"]["db"])
    shadow = ShadowAB.from_dict(store.get("shadow_ab"), cfg["capital_idr"])
    journal = TradeJournal.from_store(store)
    min_sample = int(cfg["risk"].get("min_sample_trades", 30))
    names = sorted({e.strategy for e in journal.entries})
    out = weekly_report(shadow, store, min_trades=min_sample)
    out["jurnal_per_strategi"] = {n: strat_stats.stats_from_trades(journal.pct_trades(n), min_sample) for n in names}
    out["statistik_backtest"] = store.get("bt_stats") or {}
    out["pemindai_terakhir"] = store.get("scan_summary")
    out["cakupan_data_terakhir"] = store.get("data_scan_summary")
    out["veto"] = parliament_audit.veto_report(store)
    out["forecast"] = parliament_audit.forecast_report(store, min_sample=min_sample)
    out["catatan"] = ["Hasil A/B memakai buku virtual (ukuran disederhanakan): pembanding relatif, bukan prediksi saldo.",
                      "Tidak ada jaminan untung. Parlemen baru boleh memimpin live bila 'keputusan_live.approved' true."]
    return out


def ruin_report(cfg: dict) -> dict:
    from .store import Store
    store = Store(cfg["paths"]["db"])
    pnls = [e.pnl_idr for e in TradeJournal.from_store(store).entries]
    shadow = ShadowAB.from_dict(store.get("shadow_ab"), cfg["capital_idr"])
    source = "jurnal trade nyata (paper/live)"
    if len(pnls) < 10:
        pnls, source = list(shadow.a.pnls), "bot bayangan A (virtual)"
    return {"sumber": source, "simulasi": ruin.simulate_ruin(pnls, cfg), "profil_disarankan": ruin.recommend_profile(pnls, cfg),
            "catatan": "sampel kecil = tidak andal; profil dinaikkan hanya manual setelah bukti."}


def stress_report(cfg: dict, stop_pct: float, all_profiles: bool) -> str:
    if all_profiles:
        return "\n\n".join(stress.format_text(r) for r in stress.run_all_profiles(cfg, stop_pct).values())
    return stress.format_text(stress.run(cfg, stop_pct))


def modal_report(cfg: dict) -> str:
    return feasibility.format_text(feasibility.check_modal(cfg))


def watch(cfg: dict, max_age: float, interval: float, once: bool) -> int:
    from .notify import Notifier
    path = cfg.get("heartbeat_path")
    if not path:
        print("heartbeat_path kosong di config; tidak ada yang dipantau.")
        return 1
    sent = watchdog.run(path, Notifier(), max_age_seconds=max_age, interval=interval, once=once)
    if once:
        status = watchdog.check_heartbeat(path, __import__("time").time(), max_age)
        print(json.dumps({k: v for k, v in status.items() if k != "data"}, ensure_ascii=False))
        return 0 if status["state"] == "ok" else 2
    return 0
