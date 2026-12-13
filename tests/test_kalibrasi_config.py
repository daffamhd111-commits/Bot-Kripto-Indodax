"""Regresi kalibrasi: config tidak boleh lebih longgar dari fakta resmi Indodax.

Fakta sumber (diukur/dibaca 2026-12-13, lihat docs/indodax_v2_spec.md bagian 4):
- Public-RestAPI.md: "Public API rate limited to 180request/minute" (V1, base indodax.com).
- INDODAX-TradeAPI-2-Public.md: 300 requests per minute (V2, base api.indodax.com).
- https://indodax.com/api/pairs: trade_min_base_currency = Rp10.000; trade_fee_percent_taker = 0,20%.

Bila pemilik sengaja ingin mengubah angka ini, uji harus diubah bersama alasannya, bukan dilemahkan diam-diam.
"""
from helpers import cfg

RATE_LIMIT_V1_PER_MENIT = 180      # resmi
MIN_ORDER_RESMI_IDR = 10_000       # resmi (api /pairs, seluruh pair IDR saat diukur)
FEE_TAKER_RESMI_PCT = 0.20         # resmi (api /pairs)


def test_interval_request_tidak_melampaui_rate_limit_resmi():
    interval_ms = float(cfg()["trading_market"]["request_interval_ms"])
    assert interval_ms > 0
    assert 60_000.0 / interval_ms <= RATE_LIMIT_V1_PER_MENIT


def test_min_order_tidak_di_bawah_minimum_bursa():
    assert float(cfg()["risk"]["min_order_idr"]) >= MIN_ORDER_RESMI_IDR


def test_biaya_tidak_di_bawah_fee_taker_resmi():
    fees = cfg()["fees"]
    assert float(fees["fee_per_side_pct"]) >= FEE_TAKER_RESMI_PCT
    assert float(fees["slippage_pct"]) >= 0.0


def test_min_candle_cukup_untuk_strategi_regime():
    c = cfg()
    assert int(c["trading_market"]["min_candles"]) >= int(c["strategy"]["regime"]) + 2


def test_ambang_likuiditas_positif():
    tm = cfg()["trading_market"]
    assert float(tm["min_quote_volume_idr"]) > 0
    assert float(tm["max_spread_pct"]) > 0
    assert float(tm["local_premium_block_pct"]) > float(tm["local_premium_max_pct"])
