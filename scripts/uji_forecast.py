"""Uji kegunaan forecast pada data historis (BACA-SAJA, tanpa order dan tanpa .env).

Menjalankan aturan forecast deterministik (momentum / mean-reversion) pada CSV
candle, lalu membandingkan akurasi arah dengan base rate dan menghitung R bersih
setelah biaya roundtrip. Ini menilai NILAI STRUKTUR forecast, bukan mengklaim
akurasi model AI tertentu.

Pakai (PowerShell):
    .\\.venv\\Scripts\\python.exe scripts\\uji_forecast.py
    .\\.venv\\Scripts\\python.exe scripts\\uji_forecast.py --csv data\\kalibrasi\\BTCIDR.csv --mode both
    .\\.venv\\Scripts\\python.exe scripts\\uji_forecast.py --sweep
"""
from __future__ import annotations

import argparse
import glob
import json
from pathlib import Path

import numpy as np
import pandas as pd
import yaml

from botkripto import forecast_usecase as fu
from botkripto.config import cost_fractions


def load_frame(path: str) -> pd.DataFrame:
    df = pd.read_csv(path, parse_dates=["ts"], index_col="ts")
    return df[["open", "high", "low", "close", "volume"]].astype(float).sort_index()


def _fmt(value, digits: int = 3, suffix: str = "") -> str:
    if value is None:
        return "-"
    return f"{float(value):+.{digits}f}{suffix}" if suffix == "pp" else f"{float(value):.{digits}f}{suffix}"


def print_pair_table(rows: list[dict]) -> None:
    print(f"{'pair':<14}{'n_dir':>7}{'edge_pp':>10}{'avgR':>9}{'win%':>8}{'target%':>10}{'invalid%':>10}")
    for row in rows:
        edge = None if row.get("edge") is None else row["edge"] * 100
        win = None if row.get("win_rate") is None else row["win_rate"] * 100
        target = None if row.get("target_hit") is None else row["target_hit"] * 100
        invalid = None if row.get("invalid_hit") is None else row["invalid_hit"] * 100
        print(f"{str(row.get('pair', '?')):<14}{int(row.get('n_dir') or 0):>7}"
              f"{_fmt(edge, 1, 'pp'):>10}{_fmt(row.get('avg_r'), 3):>9}"
              f"{_fmt(win, 1):>8}{_fmt(target, 1):>10}{_fmt(invalid, 1):>10}")


def run_modes(frames: list[tuple[str, pd.DataFrame]], modes: list[str], args,
              roundtrip: float, quiet: bool = False) -> dict:
    hasil: dict[str, dict] = {}
    for mode in modes:
        rows: list[dict] = []
        for name, df in frames:
            row = fu.run_rule(df, mode=mode, horizon=args.horizon, target_pct=args.target_pct,
                              stop_pct=args.stop_pct, band=args.band, roundtrip=roundtrip)
            row["pair"] = name
            rows.append(row)
        pooled = fu.aggregate(rows, min_sample=args.min_sample)
        if not quiet:
            print(f"\n=== mode: {mode} | horizon {args.horizon} jam | target {args.target_pct:.1f}% "
                  f"| stop {args.stop_pct:.1f}% | band {args.band:.2f} ATR ===")
            print_pair_table(rows)
            print(f"POOLED n={pooled['n_dir']} | edge "
                  f"{_fmt(None if pooled['edge'] is None else pooled['edge'] * 100, 1, 'pp')} "
                  f"| avgR {_fmt(pooled['avg_r'], 3)} | pair R>0 {pooled['pairs_r_pos']}/{pooled['pairs']}")
            print(f"Verdict: {pooled['verdict']} - {fu.verdict_text(pooled['verdict'])}")
        hasil[mode] = {"per_pair": rows, "pooled": pooled}
    return hasil


def run_sweep(frames: list[tuple[str, pd.DataFrame]], modes: list[str], roundtrip: float,
              min_sample: int) -> list[dict]:
    grid = []
    for mode in modes:
        for horizon in (24, 48, 72, 96):
            for target in (5.0, 10.0, 15.0):
                for stop in (2.0, 5.0):
                    rows = [fu.run_rule(df, mode=mode, horizon=horizon, target_pct=target,
                                        stop_pct=stop, roundtrip=roundtrip)
                            for _, df in frames]
                    pooled = fu.aggregate(rows, min_sample=min_sample)
                    grid.append({"mode": mode, "horizon": horizon, "target_pct": target,
                                 "stop_pct": stop, "n_dir": pooled["n_dir"],
                                 "edge": pooled["edge"], "avg_r": pooled["avg_r"],
                                 "pairs_r_pos": pooled["pairs_r_pos"], "pairs": pooled["pairs"],
                                 "verdict": pooled["verdict"]})
    return grid


def print_sweep(grid: list[dict]) -> None:
    print(f"\n{'mode':<10}{'h':>4}{'target%':>9}{'stop%':>7}{'n_dir':>8}{'edge_pp':>10}"
          f"{'avgR':>9}{'pairR>0':>10}")
    for row in sorted(grid, key=lambda item: (item["avg_r"] is None, -(item["avg_r"] or 0))):
        edge = None if row["edge"] is None else row["edge"] * 100
        print(f"{row['mode']:<10}{row['horizon']:>4}{row['target_pct']:>9.1f}{row['stop_pct']:>7.1f}"
              f"{row['n_dir']:>8}{_fmt(edge, 1, 'pp'):>10}{_fmt(row['avg_r'], 3):>9}"
              f"{row['pairs_r_pos']:>4}/{row['pairs']:<5}")
    positive = [row for row in grid if (row["avg_r"] or 0) > 0]
    print(f"\nTitik operasi dengan pooled avgR > 0: {len(positive)}/{len(grid)}")
    if not positive:
        print("Tidak ada kombinasi target/stop/horizon yang menghasilkan R bersih positif pada data ini.")


def main() -> None:
    parser = argparse.ArgumentParser(description="Uji kegunaan forecast pada CSV historis (baca-saja).")
    parser.add_argument("--csv", nargs="+", default=None,
                        help="berkas CSV; default semua data/kalibrasi/*IDR.csv")
    parser.add_argument("--config", default="config/bot.yaml")
    parser.add_argument("--mode", choices=["momentum", "meanrev", "both"], default="both")
    parser.add_argument("--horizon", type=int, default=fu.HORIZON)
    parser.add_argument("--target-pct", type=float, default=fu.TARGET_PCT)
    parser.add_argument("--stop-pct", type=float, default=fu.STOP_PCT)
    parser.add_argument("--band", type=float, default=fu.BAND)
    parser.add_argument("--min-sample", type=int, default=fu.MIN_SAMPLE)
    parser.add_argument("--sweep", action="store_true", help="uji grid target/stop/horizon")
    parser.add_argument("--json", action="store_true", help="keluarkan JSON, bukan tabel")
    args = parser.parse_args()

    cfg = yaml.safe_load(Path(args.config).read_text(encoding="utf-8"))
    roundtrip = float(cost_fractions(cfg)["roundtrip"])
    paths = args.csv or sorted(glob.glob("data/kalibrasi/*IDR.csv"))
    if not paths:
        raise SystemExit("Tidak ada CSV. Beri --csv atau jalankan scripts\\kalibrasi_indodax.py dulu.")

    frames: list[tuple[str, pd.DataFrame]] = []
    for path in paths:
        try:
            frames.append((Path(path).stem, load_frame(path)))
        except Exception as exc:  # pragma: no cover - bergantung berkas pengguna
            print(f"[lewati] {path}: {type(exc).__name__}: {exc}")
    if not frames:
        raise SystemExit("Tidak ada CSV yang bisa dibaca.")

    atr_values = [value for _, df in frames if (value := fu.median_atr_pct(df)) is not None]
    median_atr = float(np.median(atr_values)) if atr_values else None
    modes = ["momentum", "meanrev"] if args.mode == "both" else [args.mode]

    if args.json:
        payload: dict[str, object] = {"biaya_roundtrip": roundtrip, "median_atr_pct": median_atr,
                                      "pair": [name for name, _ in frames]}
        if args.sweep:
            payload["sweep"] = run_sweep(frames, modes, roundtrip, args.min_sample)
        else:
            payload["hasil"] = run_modes(frames, modes, args, roundtrip, quiet=True)
        print(json.dumps(payload, ensure_ascii=False, indent=2, default=str))
        return

    print(f"Pair: {len(frames)} | biaya roundtrip: {roundtrip * 100:.2f}%")
    if median_atr is not None:
        print(f"Median ATR: {median_atr * 100:.3f}% | biaya/ATR: {roundtrip / median_atr:.2f}x"
              f" | target {args.target_pct:.1f}% = {args.target_pct / 100 / roundtrip:.1f}x biaya")
    if args.sweep:
        print_sweep(run_sweep(frames, modes, roundtrip, args.min_sample))
        return
    run_modes(frames, modes, args, roundtrip)


if __name__ == "__main__":
    main()
