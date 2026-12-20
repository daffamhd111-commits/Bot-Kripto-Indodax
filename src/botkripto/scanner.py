"""Pemindai (Arsitektur v2, bagian 5 dan 9 #1, #4, #5, #8): memeringkat pasangan dan menghasilkan kandidat BERANGKA.

Urutan filter (semua di Python): sudah punya posisi -> fitur lengkap -> likuiditas (volume, spread) -> anomali pompa
(data pasar) -> rezim -> strategi yang berlaku pada rezim -> rasio untung-rugi BERSIH >= min_rr_entry -> ekspektasi
statistik setup. Setiap penolakan dicatat dengan alasannya agar terlihat mengapa bot jarang masuk.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import cast

import pandas as pd

from . import features, guard
from .config import cost_fractions
from .strategies import candidates_for_regime


@dataclass
class ScanResult:
    candidates: list[dict] = field(default_factory=list)
    rejections: dict = field(default_factory=dict)
    examples: dict = field(default_factory=dict)

    def reject(self, reason: str, pair: str) -> None:
        self.rejections[reason] = self.rejections.get(reason, 0) + 1
        bucket = self.examples.setdefault(reason, [])
        if len(bucket) < 3:
            bucket.append(pair)

    def summary(self) -> str:
        parts = [f"{k}={v}" for k, v in sorted(self.rejections.items(), key=lambda kv: -kv[1])]
        return f"{len(self.candidates)} kandidat; ditolak: " + (", ".join(parts) or "-")


def _main(frame) -> pd.DataFrame:
    return frame["main"] if isinstance(frame, dict) else frame


def _score(feat: dict, rr: float, rank: float | None, exhaustion: float, expectancy: float | None) -> float:
    momentum = feat.get("momentum_20_pct", 0.0) if features.finite(feat, "momentum_20_pct") else 0.0
    volume = feat.get("volume_ratio_20", 1.0) if features.finite(feat, "volume_ratio_20") else 1.0
    score = (35 * min(rr / 3.0, 1.0) + 20 * min(max(momentum, 0.0) / 10.0, 1.0)
             + 15 * min(max(volume - 1.0, 0.0) / 2.0, 1.0) + 15 * ((rank if rank is not None else 50.0) / 100.0)
             + 15 * (1.0 - exhaustion / 100.0))
    if expectancy is not None and expectancy > 0:
        score += min(expectancy, 5.0)             # bonus kecil, hanya bila ada statistik yang cukup
    return round(max(0.0, min(score, 100.0)), 2)


def _btc_regime_ok(btc_df, cfg: dict) -> tuple[bool, str]:
    """Gerbang rezim BTC: blokir entri baru bila BTC dalam downtrend (MA cepat < MA lambat)."""
    if not bool(cfg.get("trading_market", {}).get("btc_downtrend_block_entry", True)):
        return True, "btc_regime_dimatikan"
    if btc_df is None or len(btc_df) < 50:
        return True, "btc_data_kurang"
    fast_ma = int(cfg.get("trading_market", {}).get("btc_regime_ma_fast", 20))
    slow_ma = int(cfg.get("trading_market", {}).get("btc_regime_ma_slow", 50))
    close = btc_df["close"].astype(float)
    fast = close.rolling(fast_ma).mean().iloc[-1]
    slow = close.rolling(slow_ma).mean().iloc[-1]
    if fast < slow:
        return False, "btc_downtrend"
    return True, "btc_uptrend"


def _local_premium_ok(ticker: dict, cfg: dict) -> tuple[bool, str, float | None]:
    """Cek selisih harga IDR lokal vs global (premium/diskonto)."""
    tm = cfg.get("trading_market", {})
    max_pct = float(tm.get("local_premium_max_pct", 2.0))
    block_pct = float(tm.get("local_premium_block_pct", 5.0))
    premium = ticker.get("premium_pct") if isinstance(ticker, dict) else None
    if premium is None:
        return True, "premium_data_tidak_tersedia", None
    premium = float(premium)
    if abs(premium) >= block_pct:
        return False, f"premium_anomali_{premium:+.2f}%", premium
    if abs(premium) >= max_pct:
        return False, f"premium_waspada_{premium:+.2f}%", premium
    return True, f"premium_normal_{premium:+.2f}%", premium


def _slippage_from_depth(depth: dict | None, amount_idr: float) -> float | None:
    """Estimasi slippage dari kedalaman order book untuk ukuran order sebenarnya."""
    if not depth or "unavailable" in depth:
        return None
    try:
        ask_depth = float(depth.get("ask_depth_idr", 0))
        bid_depth = float(depth.get("bid_depth_idr", 0))
        if ask_depth <= 0 or bid_depth <= 0:
            return None
        # Slippage estimasi (dalam persen): proporsi ukuran order terhadap kedalaman x spread_pct
        spread_pct = float(depth.get("spread_pct", 0))
        ratio = amount_idr / max(ask_depth, bid_depth)
        est_slippage = spread_pct * ratio
        return round(min(max(est_slippage, 0.0), 10.0), 3)  # cap 10%
    except (TypeError, ValueError):
        return None


def scan(frames: dict, cfg: dict, *, only=None, open_pairs=(), disabled=(), enabled=None, tickers: dict | None = None,
         depths: dict | None = None, prices: dict | None = None, btc_pair: str = "BTC/IDR", stats_fn=None) -> ScanResult:
    """`frames`: {pair: DataFrame utama} atau {pair: {"main", "1h", "1d"}}. `only` = pair dengan candle baru."""
    r = cfg["risk"]
    rt = cost_fractions(cfg)["roundtrip"]
    min_sample = int(r.get("min_sample_trades", 30))
    block_score = float(r.get("pump_block_score", 5))
    tickers, depths, prices = tickers or {}, depths or {}, prices or {}
    if enabled is None:
        enabled = (cfg.get("strategies") or {}).get("enabled")
    result = ScanResult()
    mains = {p: _main(f) for p, f in frames.items()}
    btc = mains.get(btc_pair)

    # --- Gerbang rezim BTC: blokir entri pair LAIN saat BTC downtrend ---
    # Gunakan frame 1j bila tersedia agar selaras dengan komentar konfigurasi btc_regime_ma_fast/slow.
    btc_frame = frames.get(btc_pair)
    btc_regime_df = btc_frame.get("1h") if isinstance(btc_frame, dict) and btc_frame.get("1h") is not None else btc
    btc_ok, btc_reason = _btc_regime_ok(btc_regime_df, cfg)

    rs = {p: features.relative_strength(df, btc) for p, df in mains.items() if p != btc_pair}
    rank = features.percentile_rank(rs, min_count=4)

    for pair in (only if only is not None else list(mains)):
        df = mains.get(pair)
        if df is None:
            continue
        if pair not in open_pairs and pair != btc_pair and not btc_ok:
            result.reject(f"btc_{btc_reason}", pair)
            continue
        if pair in open_pairs:
            result.reject("sudah_ada_posisi", pair)
            continue
        feat = features.extract(df, cfg)
        if feat is None:
            result.reject("fitur_belum_lengkap", pair)
            continue
        liq = features.liquidity_check(tickers.get(pair), cfg)
        if not liq["ok"]:
            result.reject("likuiditas", pair)
            continue
        anomaly = features.pump_anomaly(feat, depths.get(pair), cfg)
        if anomaly["score"] >= block_score:
            result.reject("anomali_pompa", pair)
            continue
        # --- Cek premium lokal IDR vs global ---
        ticker = tickers.get(pair, {})
        prem_ok, prem_reason, prem_val = _local_premium_ok(ticker, cfg)
        if not prem_ok:
            result.reject(prem_reason, pair)
            continue
        if prem_val is not None:
            feat = dict(feat)
            feat["local_premium_pct"] = prem_val
        regime = features.regime_of(feat)
        frame = frames[pair]
        ctx = {"regime": regime, "rs_pct": rs.get(pair), "rs_rank": rank.get(pair),
               "mtf": features.mtf_alignment(frame, cfg) if isinstance(frame, dict) else None}
        signals_ = candidates_for_regime(feat, ctx, cfg, enabled, disabled)
        if not signals_:
            result.reject(f"tidak_ada_setup_{regime}", pair)
            continue
        exhaustion = features.exhaustion_score(feat)
        best = None
        for sig in signals_:
            evidence = features.method_evidence(feat, ctx, sig, cfg)
            analysis_cfg = cfg.get("analysis") or {}
            if analysis_cfg.get("enabled", False) and (
                    evidence["hard_veto"] or evidence["support"] < int(analysis_cfg.get("min_method_support", 3))):
                result.reject("konsensus_metode_kurang", pair)
                continue
            entry = float(prices.get(pair) or sig.price)
            if sig.target_1 is None:
                result.reject("target_tidak_tersedia", pair)
                continue
            rr = guard.reward_risk(entry, sig.stop_price, sig.target_1, rt)
            if rr is None:
                result.reject("rr_tidak_tersedia", pair)
                continue
            if not guard.check_rr(rr, "entry", r).ok:
                result.reject("rr_bersih_kurang", pair)
                continue
            stats = stats_fn(sig.strategy) if stats_fn else None
            sample_ok = bool(stats and stats.get("n", 0) >= min_sample)
            if sample_ok and stats is not None and stats["expectancy"] <= 0:
                result.reject("ekspektasi_negatif", pair)
                continue
            # --- Slippage dari kedalaman order book untuk ukuran order minimum (diperiksa ulang ukuran asli di runner) ---
            depth = depths.get(pair)
            order_idr = float(r.get("min_order_idr", 50000.0) or 50000.0)
            slippage_est = _slippage_from_depth(depth, order_idr)
            if slippage_est is not None and slippage_est > 1.0:
                # Kurangi RR efektif karena slippage
                rr = max(0.0, rr - slippage_est / 100.0)
                if not guard.check_rr(rr, "entry", r).ok:
                    result.reject("slippage_terlalu_besar", pair)
                    continue
            score = _score(feat, rr, rank.get(pair), exhaustion,
                           stats.get("expectancy") if sample_ok and stats is not None else None)
            cand = {"pair": pair, "df": df, "price": entry, "signal": sig, "strategy": sig.strategy, "rr": round(rr, 3),
                    "regime": regime, "exhaustion": exhaustion, "anomaly": anomaly, "sample_ok": sample_ok,
                    "stats": stats, "liquidity": liq, "mtf": ctx["mtf"], "method_evidence": evidence,
                    "metrics": {"score": score, "eligible": True, "strategy": sig.strategy, "regime": regime,
                                "rr_bersih": round(rr, 3), "atr_pct": round(sig.atr_pct * 100, 3),
                                "stop_pct": round(sig.stop_pct * 100, 3), "rsi": round(feat["rsi"], 2),
                                "momentum_20_pct": round(feat.get("momentum_20_pct", 0.0), 3),
                                "volume_ratio_20": round(feat.get("volume_ratio_20", 0.0), 3)
                                if features.finite(feat, "volume_ratio_20") else None,
                                "skor_kejenuhan": exhaustion, "rs_rank": rank.get(pair),
                                "dukungan_metode": evidence["support"], "pertentangan_metode": evidence["against"],
                                "sampel_statistik": "cukup" if sample_ok else "kurang (ukuran minimum)",
                                "premium_pct": prem_val,
                                "slippage_est_pct": slippage_est}}
            if best is None:
                best = cand
            elif score > cast(dict, best)["metrics"]["score"]:
                best = cand
        if best is not None:
            result.candidates.append(best)
    result.candidates.sort(key=lambda c: c["metrics"]["score"], reverse=True)
    return result
