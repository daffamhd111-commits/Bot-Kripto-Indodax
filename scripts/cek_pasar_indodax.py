"""Eksplorasi awal data publik Indodax (BACA-SAJA). Tidak memakai kunci API."""
from __future__ import annotations

import json
import time

import requests

S = requests.Session()
S.headers.update({"Accept": "application/json", "User-Agent": "botkripto-kalibrasi/1.0"})


def get(url: str, **kw):
    r = S.get(url, timeout=20, **kw)
    return r.status_code, r.json() if r.headers.get("content-type", "").startswith("application/json") else r.text


if __name__ == "__main__":
    st, pairs = get("https://indodax.com/api/pairs")
    print("pairs", st, type(pairs), len(pairs) if isinstance(pairs, list) else "")
    if isinstance(pairs, list):
        print(json.dumps(pairs[0], indent=2)[:900])
        idr = [p for p in pairs if p.get("symbol", "").endswith("IDR")]
        print("jumlah pair IDR:", len(idr))
        print("field kunci:", sorted({k for p in idr for k in p}))
        maint = [p["symbol"] for p in idr if p.get("is_maintenance") or p.get("is_market_suspended")]
        print("maintenance/suspended:", maint[:20], "total", len(maint))
        fees = sorted({(p.get("trade_fee_percent"), p.get("trade_fee_percent_taker"), p.get("trade_fee_percent_maker")) for p in idr})
        print("fee unik:", fees)
        mins = sorted({float(p.get("trade_min_base_currency") or 0) for p in idr})
        print("min order IDR unik:", mins[:10], "...", mins[-5:])

    st, tk = get("https://api.indodax.com/api/v2/ticker/24hr")
    print("ticker24", st, type(tk), len(tk) if isinstance(tk, list) else "")
    if isinstance(tk, list):
        print(json.dumps(tk[0], indent=2)[:600])
