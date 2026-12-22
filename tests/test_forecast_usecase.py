"""Uji alat penilai kegunaan forecast (bukan strategi, tidak menyentuh order)."""
from __future__ import annotations

import numpy as np
import pandas as pd
import pytest

from botkripto import forecast_usecase as fu


def _trend(n: int = 200, step: float = 0.001) -> pd.DataFrame:
    close = 100.0 * (1.0 + step) ** np.arange(n)
    high = close * 1.001
    low = close * 0.999
    idx = pd.date_range("2026-01-01", periods=n, freq="h", tz="UTC")
    return pd.DataFrame({"open": close, "high": high, "low": low, "close": close,
                         "volume": 1.0}, index=idx)


def test_simulate_mendahulukan_invalidasi_bila_kedua_kena_di_bar_yang_sama():
    high = np.array([100.0, 106.0, 106.0])
    low = np.array([100.0, 97.0, 97.0])
    close = np.array([100.0, 100.0, 100.0])
    forecast = {"arah": "NAIK", "entry": 100.0, "target": 105.0, "invalid": 98.0}
    assert fu._simulate(high, low, close, 0, forecast, 24) == (98.0, 1, "invalid")


def test_simulate_target_tercapai():
    high = np.array([100.0, 106.0])
    low = np.array([100.0, 99.0])
    close = np.array([100.0, 105.0])
    forecast = {"arah": "NAIK", "entry": 100.0, "target": 105.0, "invalid": 98.0}
    assert fu._simulate(high, low, close, 0, forecast, 24) == (105.0, 1, "target")


def test_r_multiple_memperhitungkan_biaya_roundtrip():
    forecast = {"arah": "NAIK", "entry": 100.0, "target": 106.0, "invalid": 95.0}
    assert fu._r_multiple(forecast, 106.0, 0.01) == pytest.approx(1.0)
    assert fu._r_multiple(forecast, 95.0, 0.01) == pytest.approx(-1.2)


def test_base_rate_naik_dan_turun():
    close = np.array([1.0, 2.0, 3.0, 4.0])
    assert fu.base_rate(close, 1, "NAIK", lookback=0) == pytest.approx(1.0)
    assert fu.base_rate(close, 1, "TURUN", lookback=0) == pytest.approx(0.0)


def test_run_rule_momentum_untung_di_tren_naik_dan_meanrev_rugi():
    df = _trend()
    momentum = fu.run_rule(df, mode="momentum", horizon=24, target_pct=5.0, stop_pct=2.0,
                           roundtrip=0.0105)
    meanrev = fu.run_rule(df, mode="meanrev", horizon=24, target_pct=5.0, stop_pct=2.0,
                          roundtrip=0.0105)
    assert momentum["n_dir"] > 0 and meanrev["n_dir"] > 0
    assert momentum["avg_r"] > 0 > meanrev["avg_r"]
    assert momentum["target_cukup"] is True


def test_run_rule_menolak_data_pendek():
    result = fu.run_rule(_trend(20))
    assert result["n_dir"] == 0
    assert "data tidak cukup" in str(result["alasan"])


def test_target_dinilai_cukup_hanya_bila_jauh_di_atas_biaya():
    assert fu._target_cukup(5.0, 0.0105) is True
    assert fu._target_cukup(1.0, 0.0105) is False
    assert fu._cost_to_target(5.0, 0.0105) == pytest.approx(0.21)


def _row(n: int, edge: float, avg_r: float, pairs_r_pos: int = 1) -> dict:
    return {"n_dir": n, "acc": 0.5 + edge, "base": 0.5, "edge": edge, "avg_r": avg_r,
            "win_rate": 0.4, "target_hit": 0.1, "invalid_hit": 0.2, "horizon_exit": 0.7,
            "pairs_r_pos": pairs_r_pos}


def test_aggregate_menolak_kesimpulan_bila_sampel_kurang():
    pooled = fu.aggregate([_row(5, 0.1, 0.5)], min_sample=30)
    assert pooled["verdict"] == "belum_cukup_sampel"


def test_aggregate_menyatakan_tidak_terbukti_bila_edge_atau_r_negatif():
    pooled = fu.aggregate([_row(100, -0.01, -0.2)], min_sample=30)
    assert pooled["verdict"] == "tidak_terbukti"
    assert "belum terbukti" in fu.verdict_text(pooled["verdict"])


def test_aggregate_layak_diuji_lanjut_hanya_bila_edge_dan_r_positif():
    pooled = fu.aggregate([_row(100, 0.03, 0.2)], min_sample=30)
    assert pooled["verdict"] == "layak_diuji_lanjut"
    assert "bukan bukti AI" in fu.verdict_text(pooled["verdict"])


def test_aggregate_butuh_mayoritas_pair_positif():
    rows = [_row(40, 0.03, 0.2), _row(40, 0.03, -0.01), _row(40, 0.03, -0.01)]
    pooled = fu.aggregate(rows, min_sample=30)
    assert pooled["n_dir"] == 120
    assert pooled["pairs_r_pos"] == 1
    assert pooled["avg_r"] > 0
    assert pooled["verdict"] == "tidak_terbukti"


def test_aggregate_tanpa_hasil_tidak_menyimpulkan():
    pooled = fu.aggregate([], min_sample=30)
    assert pooled["n_dir"] == 0
    assert pooled["verdict"] == "belum_cukup_sampel"


def test_median_atr_pct_positif():
    value = fu.median_atr_pct(_trend())
    assert value is not None and value > 0
