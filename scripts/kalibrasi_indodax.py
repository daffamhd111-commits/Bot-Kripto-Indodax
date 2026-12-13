"""Kalibrasi parameter pasar dari data publik Indodax yang NYATA (BACA-SAJA).

Tidak memakai kunci API, tidak mengirim order, tidak menyentuh `.env`.
Hasil ditulis ke `data/kalibrasi/` (laporan.json + CSV candle 1 jam).

Pakai (PowerShell):
    .\\.venv\\Scripts\\python.exe scripts\\kalibrasi_indodax.py
    .\\.venv\\Scripts\\python.exe -m botkripto calibrate --csv data\\kalibrasi\\BTCIDR.csv --csv data\\kalibrasi\\ETHIDR.csv
    .\\.venv\\Scripts\\python.exe -m botkripto scan-report --csv data\\kalibrasi\\BTCIDR.csv --csv data\\kalibrasi\\ETHIDR.csv

Sumber resmi:
- https://indodax.com/api/pairs (Public-RestAPI.md): min order, fee taker/maker, maintenance
- https://api.indodax.com/api/v2/ticker/24hr (INDODAX-TradeAPI-2-Public.md): volume & spread 24 jam
- https://api.indodax.com/api/v2/depth (INDODAX-TradeAPI-2-Public.md): kedalaman order book
- https://indodax.com/tradingview/history_v2 (Public-RestAPI.md): candle 1 jam
- Rate limit publik: 180 req/menit (V1), 300 req/menit (V2) — tertulis di dokumen resmi.
"""
from __future__ import annotations

import json
import math
import time
from pathlib import Path

import numpy as np
import pandas as pd
import requests

OUT = Path("data/kalibrasi")
PAIRS_URL = "https://indodax.com/api/pairs"
TICKER_URL = "https://api.indodax.com/api/v2/ticker/24hr"
DEPTH_URL = "https://api.indodax.com/api/v2/depth?symbol={symbol}&limit={limit}"
CANDLE_URL = ("https://indodax.com/tradingview/history_v2?symbol={symbol}&tf=60&from={frm}&to={to}")
USER_AGENT = "botkripto-kalibrasi/1.0 (baca-saja)"
PACE_S = 0.25                     # 4 req/detik, jauh di bawah 180-300 req/menit (resmi)
CANDLE_DAYS = 120
DEPTH_TOP_N = 40
CANDLE_TOP_N = 12
ORDER_SIZES_IDR = (50_000, 100_000, 200_000)

S = requests.Session()
S.headers.update({"Accept": "application/json", "User-Agent": USER_AGENT})


def get_json(url: str, tries: int = 3):
    last = None
    for i in range(tries):
        try:
            r = S.get(url, timeout=25)
            if r.status_code == 200:
                return r.json()
            last = f"HTTP {r.status_code}"
            if r.status_code == 429:
                time.sleep(5 * (i + 1))
        except requests.RequestException as exc:      # pragma: no cover - jaringan
            last = type(exc).__name__
            time.sleep(2 * (i + 1))
        finally:
            time.sleep(PACE_S)
    raise RuntimeError(f"gagal mengambil {url}: {last}")


def pct(values, q):
    return float(np.percentile(values, q)) if len(values) else float("nan")


def money(v):
    return round(float(v), 0)


# ---------------------------------------------------------------- ticker & spread
def ambil_pasar() -> dict:
    pairs = get_json(PAIRS_URL)
    tickers = get_json(TICKER_URL)
    info = {p["symbol"]: p for p in pairs if str(p.get("symbol", "")).endswith("IDR")}
    rows = []
    for t in tickers:
        sym = t.get("symbol", "")
        if sym not in info:
            continue
        meta = info[sym]
        last = float(t.get("lastPrice") or 0)
        bid = float(t.get("bidPrice") or 0)
        ask = float(t.get("askPrice") or 0)
        vol = float(t.get("quoteVolume") or 0)
        if last <= 0:
            continue
        mid = (bid + ask) / 2 if bid > 0 and ask > 0 else last
        spread = (ask - bid) / mid * 100 if bid > 0 and ask > 0 and mid > 0 else None
        rows.append({
            "symbol": sym,
            "quote_volume_idr": vol,
            "spread_pct": spread,
            "last": last,
            "maintenance": bool(meta.get("is_maintenance") or meta.get("is_market_suspended")),
            "min_order_idr": float(meta.get("trade_min_base_currency") or 0),
        })
    return {"pairs": rows, "info": info}


def ringkas_volume_spread(rows: list[dict]) -> dict:
    aktif = [r for r in rows if not r["maintenance"]]
    vols = [r["quote_volume_idr"] for r in aktif]
    spreads_all = [r["spread_pct"] for r in aktif if r["spread_pct"] is not None]
    out = {
        "jumlah_pair_idr": len(rows),
        "jumlah_terpantau": len(aktif),
        "maintenance_atau_suspend": sorted(r["symbol"] for r in rows if r["maintenance"]),
        "volume_idr_24j_persentil": {f"p{q}": money(pct(vols, q)) for q in (10, 25, 50, 60, 70, 75, 80, 90, 95, 99)},
        "spread_pct_persentil_semua": {f"p{q}": round(pct(spreads_all, q), 3) for q in (10, 25, 50, 75, 90, 95, 99)},
        "pair_lolos_ambang_volume": {},
        "spread_pada_ambang_volume": {},
    }
    for amb in (50_000_000, 100_000_000, 250_000_000, 500_000_000, 1_000_000_000, 2_000_000_000):
        lolos = [r for r in aktif if r["quote_volume_idr"] >= amb]
        out["pair_lolos_ambang_volume"][f"{amb}"] = len(lolos)
        sp = [r["spread_pct"] for r in lolos if r["spread_pct"] is not None]
        out["spread_pada_ambang_volume"][f"{amb}"] = {
            f"p{q}": round(pct(sp, q), 3) for q in (50, 75, 90, 95, 99)
        } if sp else {}
    return out


# ---------------------------------------------------------------- kedalaman
def slippage_pct(depth: dict, size_idr: float, side: str = "buy") -> float | None:
    """Slippage eksekusi untuk `size_idr` dari snapshot order book (tanpa fee)."""
    levels = depth.get("asks" if side == "buy" else "bids") or []
    best = None
    sisa = size_idr
    nilai = 0.0
    qty_total = 0.0
    for price, qty in levels:
        p, q = float(price), float(qty)
        if p <= 0 or q <= 0:
            continue
        best = best if best is not None else p
        isi = min(sisa, p * q)
        nilai += isi
        qty_total += isi / p
        sisa -= isi
        if sisa <= 0:
            break
    if best is None or qty_total <= 0 or sisa > 0:
        return None
    harga_rata = nilai / qty_total
    return (harga_rata / best - 1) * 100 if side == "buy" else (1 - harga_rata / best) * 100


def ambil_kedalaman(rows: list[dict]) -> dict:
    top = sorted([r for r in rows if not r["maintenance"]], key=lambda r: r["quote_volume_idr"], reverse=True)[:DEPTH_TOP_N]
    per_pair = {}
    for r in top:
        try:
            depth = get_json(DEPTH_URL.format(symbol=r["symbol"], limit=100))
        except RuntimeError as exc:
            per_pair[r["symbol"]] = {"error": str(exc)}
            continue
        entry = {"quote_volume_idr": money(r["quote_volume_idr"]), "spread_pct": r["spread_pct"]}
        for size in ORDER_SIZES_IDR:
            entry[f"slippage_buy_{size}"] = (round(slippage_pct(depth, size, "buy"), 4)
                                             if slippage_pct(depth, size, "buy") is not None else None)
            entry[f"slippage_sell_{size}"] = (round(slippage_pct(depth, size, "sell"), 4)
                                              if slippage_pct(depth, size, "sell") is not None else None)
        per_pair[r["symbol"]] = entry
    agg = {}
    for size in ORDER_SIZES_IDR:
        for sisi in ("buy", "sell"):
            vals = [v[f"slippage_{sisi}_{size}"] for v in per_pair.values()
                    if isinstance(v, dict) and v.get(f"slippage_{sisi}_{size}") is not None]
            agg[f"{sisi}_{size}"] = {f"p{q}": round(pct(vals, q), 4) for q in (50, 75, 90, 95, 99)} if vals else {}
    return {"top_n": DEPTH_TOP_N, "agregat_slippage_pct": agg, "per_pair": per_pair}


# ---------------------------------------------------------------- candle
def ambil_candle(symbol: str, days: int) -> pd.DataFrame:
    now = int(time.time())
    frm = now - days * 86400
    frames = []
    # Potong per 21 hari agar respons tidak terlalu besar.
    step = 21 * 86400
    cursor = frm
    while cursor < now:
        end = min(cursor + step, now)
        data = get_json(CANDLE_URL.format(symbol=symbol, frm=cursor, to=end))
        if data:
            frames.append(pd.DataFrame(data))
        cursor = end
    if not frames:
        return pd.DataFrame()
    df = pd.concat(frames, ignore_index=True)
    df["ts"] = pd.to_datetime(df["Time"], unit="s", utc=True)
    df = df.rename(columns={"Open": "open", "High": "high", "Low": "low", "Close": "close", "Volume": "volume"})
    df["volume"] = pd.to_numeric(df["volume"], errors="coerce").fillna(0.0)
    return df[["ts", "open", "high", "low", "close", "volume"]].drop_duplicates("ts").set_index("ts").sort_index()


def statistik_candle(df4: pd.DataFrame) -> dict:
    if df4.empty or len(df4) < 30:
        return {"candle": len(df4)}
    close = df4["close"]
    prev_close = close.shift(1)
    gap = (df4["open"] / prev_close - 1) * 100
    gap = gap.replace([np.inf, -np.inf], np.nan).dropna()
    tr = pd.concat([
        df4["high"] - df4["low"],
        (df4["high"] - prev_close).abs(),
        (df4["low"] - prev_close).abs(),
    ], axis=1).max(axis=1)
    atr = tr.rolling(14).mean()
    atr_pct = (atr / close * 100).replace([np.inf, -np.inf], np.nan).dropna()
    vol = df4["volume"]
    vol_ratio = (vol / vol.rolling(20).mean()).replace([np.inf, -np.inf], np.nan).dropna()
    abs_gap = gap.abs()
    return {
        "candle_4j": int(len(df4)),
        "gap_abs_pct_max": round(float(abs_gap.max()), 3),
        "gap_abs_pct_persentil": {f"p{q}": round(pct(abs_gap, q), 3) for q in (50, 75, 90, 95, 99, 99.9)},
        "gap_ge_1_5_pct": round(float((abs_gap >= 1.5).mean() * 100), 3),
        "gap_ge_2_pct": round(float((abs_gap >= 2.0).mean() * 100), 3),
        "gap_ge_3_pct": round(float((abs_gap >= 3.0).mean() * 100), 3),
        "atr_pct_persentil": {f"p{q}": round(pct(atr_pct, q), 3) for q in (5, 10, 25, 50, 75, 90, 95)},
        "atr_pct_di_bawah_0_5": round(float((atr_pct < 0.5).mean() * 100), 3),
        "atr_pct_di_atas_8": round(float((atr_pct > 8.0).mean() * 100), 3),
        "volume_ratio_persentil": {f"p{q}": round(pct(vol_ratio, q), 3) for q in (50, 75, 90, 95, 99)},
    }


def ambil_premium_lokal(tickers: list[dict]) -> dict:
    """Premium IDR vs global: BTCIDR dibanding BTCUSDT x USDTIDR (proxy kurs dari bursa)."""
    px = {t.get("symbol"): float(t.get("lastPrice") or 0) for t in tickers}
    usdtidr = px.get("USDTIDR") or 0
    out = {"usdt_idr": usdtidr, "pairs": {}}
    if usdtidr <= 0:
        return out
    for base in ("BTC", "ETH", "SOL", "XRP", "ADA", "DOGE"):
        lokal = px.get(f"{base}IDR")
        global_usdt = px.get(f"{base}USDT")
        if lokal and global_usdt:
            global_idr = global_usdt * usdtidr
            out["pairs"][base] = round((lokal / global_idr - 1) * 100, 3)
    vals = list(out["pairs"].values())
    if vals:
        out["abs_pct"] = {f"p{q}": round(pct([abs(v) for v in vals], q), 3) for q in (50, 75, 90, 100)}
        out["maks_abs_pct"] = round(max(abs(v) for v in vals), 3)
    return out


def premium_histori(days: int) -> dict:
    """Premium IDR vs global sepanjang `days`: BTCIDR / (BTCUSDT x USDTIDR) - 1, per jam."""
    out = {"catatan": "Premium = harga IDR di Indodax dibanding harga global (USDT) x USDTIDR, per jam."}
    lokal = {}
    for base in ("BTC", "ETH"):
        try:
            df = ambil_candle(f"{base}IDR", days)
            df.to_csv(OUT / f"{base}IDR.csv", index_label="ts")
            dfu = ambil_candle(f"{base}USDT", days)
            dfu.to_csv(OUT / f"{base}USDT.csv", index_label="ts")
        except RuntimeError as exc:
            out[base] = {"error": str(exc)}
            continue
        lokal[base] = (df["close"], dfu["close"])
    try:
        usdt = ambil_candle("USDTIDR", days)["close"]
    except RuntimeError as exc:
        out["error"] = str(exc)
        return out
    for base, (df_idr, df_usdt) in lokal.items():
        joined = pd.concat({"idr": df_idr, "usdt": df_usdt, "kurs": usdt}, axis=1).dropna()
        if joined.empty:
            out[base] = {"baris": 0}
            continue
        prem = (joined["idr"] / (joined["usdt"] * joined["kurs"]) - 1) * 100
        abs_prem = prem.abs()
        out[base] = {
            "baris": int(len(prem)),
            "premium_pct_persentil": {f"p{q}": round(pct(abs_prem, q), 3) for q in (50, 75, 90, 95, 99)},
            "premium_pct_max": round(float(abs_prem.max()), 3),
            "jam_lebih_2_pct": round(float((abs_prem > 2.0).mean() * 100), 2),
            "jam_lebih_5_pct": round(float((abs_prem > 5.0).mean() * 100), 2),
        }
    return out


def ukur_batas_riwayat() -> dict:
    """Ukur berapa candle 1 jam yang dikembalikan satu respons history_v2 (bukan tebakan)."""
    now = int(time.time())
    data = get_json(CANDLE_URL.format(symbol="BTCIDR", frm=now - 62 * 86400, to=now))
    return {"candle_1h_per_respons": len(data or []), "rentang_diminta_hari": 62,
            "catatan": "respons tunggal dipotong server; perlu paginasi until untuk riwayat lebih panjang"}



def main() -> None:
    OUT.mkdir(parents=True, exist_ok=True)
    t0 = time.time()
    pasar = ambil_pasar()
    rows = pasar["pairs"]
    laporan = {
        "ts": int(time.time()),
        "catatan": "BACA-SAJA; data publik Indodax; tanpa kunci API; tanpa order",
        "sumber": {
            "pairs": PAIRS_URL, "ticker": TICKER_URL, "depth": DEPTH_URL,
            "candle": "https://indodax.com/tradingview/history_v2",
            "rate_limit_resmi": {"v1_per_menit": 180, "v2_per_menit": 300},
        },
        "fee_resmi": {
            "taker_pct": sorted({i.get("trade_fee_percent_taker") for i in pasar["info"].values()}),
            "maker_pct": sorted({i.get("trade_fee_percent_maker") for i in pasar["info"].values()}),
            "min_order_idr": sorted({float(i.get("trade_min_base_currency") or 0) for i in pasar["info"].values()}),
        },
        "volume_dan_spread": ringkas_volume_spread(rows),
        "premium_lokal": ambil_premium_lokal(get_json(TICKER_URL)),
        "kedalaman": ambil_kedalaman(rows),
    }

    # Candle: UTC top volume agar hasil kalibrasi mewakili pair yang benar-benar dipindai.
    top = sorted([r for r in rows if not r["maintenance"]], key=lambda r: r["quote_volume_idr"], reverse=True)
    simbol = ["BTCIDR"] + [r["symbol"] for r in top if r["symbol"] != "BTCIDR"][: CANDLE_TOP_N - 1]
    candle_stat = {}
    for sym in simbol:
        try:
            df1 = ambil_candle(sym, CANDLE_DAYS)
        except RuntimeError as exc:
            candle_stat[sym] = {"error": str(exc)}
            continue
        if df1.empty:
            candle_stat[sym] = {"candle": 0}
            continue
        df1.to_csv(OUT / f"{sym}.csv", index_label="ts")
        df4 = df1.resample("4h", label="left", closed="left").agg(
            {"open": "first", "high": "max", "low": "min", "close": "last", "volume": "sum"}).dropna()
        candle_stat[sym] = statistik_candle(df4)
    laporan["candle"] = candle_stat
    laporan["premium_histori"] = premium_histori(CANDLE_DAYS)
    laporan["batas_riwayat"] = ukur_batas_riwayat()
    laporan["durasi_detik"] = round(time.time() - t0, 1)

    (OUT / "laporan.json").write_text(json.dumps(laporan, indent=2, ensure_ascii=False), encoding="utf-8")
    print(json.dumps({k: laporan[k] for k in ("fee_resmi", "volume_dan_spread", "premium_lokal")},
                     indent=2, ensure_ascii=False))
    print("slippage agregat:", json.dumps(laporan["kedalaman"]["agregat_slippage_pct"], ensure_ascii=False))
    print("premium histori:", json.dumps(laporan["premium_histori"], ensure_ascii=False))
    print("batas riwayat:", json.dumps(laporan["batas_riwayat"], ensure_ascii=False))
    print("candle:", json.dumps(candle_stat, indent=1, ensure_ascii=False)[:3000])
    print(f"laporan lengkap: {OUT / 'laporan.json'} ({laporan['durasi_detik']} s)")


if __name__ == "__main__":
    main()
