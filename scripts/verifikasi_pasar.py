"""Verifikasi baca-saja: field ticker ccxt Indodax + pacing request interval bot.

Tidak memakai kunci API, tidak mengirim order. Memakai endpoint publik.
"""
from __future__ import annotations

import time

import ccxt
import yaml

from botkripto.data import IndodaxMarket


def main() -> None:
    cfg = yaml.safe_load(open("config/bot.yaml", encoding="utf-8"))
    interval = int(cfg["trading_market"]["request_interval_ms"])
    print("ccxt.indodax rateLimit bawaan:", ccxt.indodax().rateLimit, "ms | pacing bot:", interval, "ms")

    market = IndodaxMarket(cfg)             # jalur nyata bot: pacing sendiri, limiter ccxt mati

    t0 = time.perf_counter()
    tickers = market.tickers("IDR")
    dt = (time.perf_counter() - t0) * 1000
    print(f"tickers('IDR'): {len(tickers)} pair dalam {dt:.0f} ms")
    for pair in ("BTC/IDR", "ETH/IDR", "SOL/IDR", "XRP/IDR"):
        t = tickers.get(pair) or {}
        print(pair, {k: t.get(k) for k in ("last", "bid", "ask", "quoteVolume")})

    for pair in ("BTC/IDR", "ETH/IDR", "SOL/IDR"):
        t0 = time.perf_counter()
        try:
            fr = market.frames(pair, bars_1h=1500)
            print(f"{pair}: ok main={len(fr['main'])} 1h={len(fr['1h'])} "
                  f"terakhir={fr['main'].index[-1]} ({(time.perf_counter()-t0)*1000:.0f} ms)")
        except Exception as exc:
            print(f"{pair}: GAGAL {type(exc).__name__}: {exc}")


if __name__ == "__main__":
    main()
