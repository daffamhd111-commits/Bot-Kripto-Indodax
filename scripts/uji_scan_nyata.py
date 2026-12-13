"""Uji jalur pemindaian NYATA dengan data publik Indodax (BACA-SAJA, tanpa order).

Membuktikan: ticker -> saring likuiditas -> candle (dengan paginasi) -> scanner Python.
Tidak memakai kunci API dan tidak mengirim order.

Pakai (PowerShell):
    .\\.venv\\Scripts\\python.exe scripts\\uji_scan_nyata.py
"""
from __future__ import annotations

import json
import time

import yaml

from botkripto import scanner
from botkripto.data import IndodaxMarket

TOP_N = 8


def main() -> None:
    cfg = yaml.safe_load(open("config/bot.yaml", encoding="utf-8"))
    market = IndodaxMarket(cfg)
    t0 = time.perf_counter()
    tickers = market.tickers("IDR")
    print(f"ticker: {len(tickers)} pair IDR ({(time.perf_counter()-t0)*1000:.0f} ms)")

    min_vol = float(cfg["trading_market"]["min_quote_volume_idr"])
    max_spread = float(cfg["trading_market"]["max_spread_pct"])
    layak = []
    for pair, t in tickers.items():
        try:
            vol = float(t.get("quoteVolume") or 0)
            bid, ask = float(t.get("bid") or 0), float(t.get("ask") or 0)
        except (TypeError, ValueError):
            continue
        spread = (ask - bid) / ((ask + bid) / 2) * 100 if bid > 0 and ask > 0 else 999
        if vol >= min_vol and spread <= max_spread:
            layak.append((pair, vol, spread))
    layak.sort(key=lambda r: r[1], reverse=True)
    print(f"lolos saringan volume >= {min_vol:,.0f} & spread <= {max_spread}%: {len(layak)} pair")

    pilih = ["BTC/IDR"] + [p for p, _, _ in layak if p != "BTC/IDR"][:TOP_N]
    frames, prices = {}, {}
    for pair in pilih:
        try:
            frames[pair] = market.frames(pair)["main"]
            prices[pair] = float(tickers[pair].get("last") or 0)
        except Exception as exc:
            print(f"  {pair}: candle gagal ({type(exc).__name__}: {exc})")
    print(f"candle siap: {len(frames)} pair ({(time.perf_counter()-t0):.1f} s total)")

    hasil = scanner.scan(frames, cfg, only=[p for p in frames if p != "BTC/IDR"], open_pairs=set(),
                         tickers=tickers, prices=prices, btc_pair="BTC/IDR")
    print("ringkasan:", hasil.summary())
    print("penolakan:", json.dumps(hasil.rejections, ensure_ascii=False))
    for c in hasil.candidates:
        print("kandidat:", c["pair"], c["strategy"], "rr=", c["rr"], "skor=", c["metrics"]["score"])


if __name__ == "__main__":
    main()
