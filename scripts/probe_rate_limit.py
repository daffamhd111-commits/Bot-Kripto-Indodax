"""Ukur perilaku rate limit endpoint publik Indodax (BACA-SAJA, tanpa kunci API).

Tujuan: mengganti tebakan `request_interval_ms` dengan pengukuran nyata.
Tidak mengirim order, tidak memakai kunci, tidak menyentuh .env.

Pakai (PowerShell):
    .\\.venv\\Scripts\\python.exe scripts\\probe_rate_limit.py
"""
from __future__ import annotations

import json
import socket
import statistics
import time
from urllib.parse import urlparse

import requests

TARGETS = {
    "tradingview_history_v2": "https://indodax.com/tradingview/history_v2?symbol=BTCIDR&tf=60&from={frm}&to={to}",
    "public_tickers_v1": "https://indodax.com/api/tickers",
    "tapi_v2_public_pairs": "https://api.indodax.com/api/v2/pairs",
}
HEADER_KEYS = ("x-ratelimit-limit", "x-ratelimit-remaining", "x-ratelimit-reset",
               "retry-after", "x-rate-limit-limit", "x-rate-limit-remaining", "ratelimit-limit")


def probe(name: str, url: str, n: int = 12, pause_s: float = 0.0) -> dict:
    now_s = int(time.time())
    s = requests.Session()
    rows = []
    for i in range(n):
        u = url.format(frm=now_s - 7200, to=now_s) if "{frm}" in url else url
        t0 = time.perf_counter()
        status, headers, err = None, {}, None
        try:
            r = s.get(u, timeout=15, headers={"Accept": "application/json"})
            status = r.status_code
            headers = {k.lower(): v for k, v in r.headers.items() if k.lower() in HEADER_KEYS}
            if status == 429:
                err = "429"
        except (requests.RequestException, socket.timeout) as exc:
            err = type(exc).__name__
        ms = (time.perf_counter() - t0) * 1000
        rows.append({"i": i, "status": status, "ms": round(ms, 1), "headers": headers, "error": err})
        if pause_s:
            time.sleep(pause_s)
    ok_ms = [r["ms"] for r in rows if r["status"] == 200]
    return {
        "target": name,
        "n": n,
        "pause_ms": int(pause_s * 1000),
        "ok": sum(1 for r in rows if r["status"] == 200),
        "http_429": sum(1 for r in rows if r["status"] == 429),
        "errors": sorted({r["error"] for r in rows if r["error"]}),
        "latency_ms_median": round(statistics.median(ok_ms), 1) if ok_ms else None,
        "latency_ms_max": round(max(ok_ms), 1) if ok_ms else None,
        "rate_limit_headers": next((r["headers"] for r in rows if r["headers"]), {}),
        "rows": rows,
    }


def main() -> None:
    out = {"ts": int(time.time()), "catatan": "BACA-SAJA; tanpa kunci API; bukan order live", "hasil": []}
    # 1) Burst tanpa jeda: cari ambang 429 (jika ada).
    out["hasil"].append(probe("tradingview_history_v2", TARGETS["tradingview_history_v2"], n=12, pause_s=0.0))
    # 2) Jeda 250 ms seperti config saat ini.
    out["hasil"].append(probe("tradingview_history_v2", TARGETS["tradingview_history_v2"], n=8, pause_s=0.25))
    # 3) Endpoint publik lain yang dipakai/dipertimbangkan.
    out["hasil"].append(probe("public_tickers_v1", TARGETS["public_tickers_v1"], n=3, pause_s=0.5))
    out["hasil"].append(probe("tapi_v2_public_pairs", TARGETS["tapi_v2_public_pairs"], n=3, pause_s=0.5))

    with open("data/kalibrasi/rate_limit.json", "w", encoding="utf-8") as fh:
        json.dump(out, fh, indent=2, ensure_ascii=False)
    for r in out["hasil"]:
        print(f"{r['target']:24s} n={r['n']:2d} pause={r['pause_ms']:4d}ms ok={r['ok']:2d} "
              f"429={r['http_429']} err={r['errors']} median={r['latency_ms_median']}ms "
              f"headers={r['rate_limit_headers']}")


if __name__ == "__main__":
    main()
