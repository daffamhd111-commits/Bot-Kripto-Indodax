"""Uji regresi untuk temuan audit parlemen, scanner, fitur, dan adaptor AI."""
from __future__ import annotations

import pandas as pd
import pytest

from botkripto import features, parliament_engine as pe, scanner
from botkripto.ai import Analyst, CandidateRecommendation, KimiAnalyst, NemotronAnalyst
from botkripto.ai_resilient_client import vendor_of
from botkripto.strategies import StrategySignal
from helpers import cfg


def _make_df(n: int = 260, start_price: float = 1000.0, step: float = 2.0, freq: str = "4h") -> pd.DataFrame:
    idx = pd.date_range("2026-01-01", periods=n, freq=freq, tz="UTC")
    closes = [start_price + i * step for i in range(n)]
    return pd.DataFrame({
        "open": [c - 0.5 for c in closes],
        "high": [c + 1.0 for c in closes],
        "low": [c - 1.0 for c in closes],
        "close": closes,
        "volume": [1000.0] * n,
    }, index=idx)


def test_slippage_from_depth_uses_order_amount_without_double_percent():
    depth = {"spread_pct": 0.5, "ask_depth_idr": 50_000_000.0, "bid_depth_idr": 50_000_000.0}
    est = scanner._slippage_from_depth(depth, 50_000.0)
    # 0.5 * (50_000 / 50_000_000) = 0.0005 -> dibulatkan 0.001
    assert est == pytest.approx(0.001, abs=1e-6)
    assert est < 0.05


def test_method_evidence_breakout_matches_strategy_ge():
    c = cfg()
    feat = {
        "close": 100.0,
        "breakout_high": 100.0,
        "volume_ratio_20": 1.5,
        "rsi": 55.0,
        "momentum_20_pct": 5.0,
        "atr_pct": 0.02,
    }
    sig = StrategySignal("tren", "buy", 100.0, 96.0, 0.04, 0.02, 110.0, "uji", {}, "tren_naik")
    ctx = {"regime": "tren_naik", "mtf": {"aligned": 3, "of": 3}, "rs_pct": 5.0, "rs_rank": 90.0}
    ev = features.method_evidence(feat, ctx, sig, c)
    assert ev["methods"]["breakout_volume"] == "support"


def test_nemotron_uses_default_model_when_env_unset(monkeypatch):
    monkeypatch.setenv("NEMOTRON_API_KEY", "nv-test-key")
    monkeypatch.delenv("NEMOTRON_MODEL", raising=False)
    analyst = NemotronAnalyst({"default_model": "nvidia/nemotron-3.5-super-vl-120b-a12b"})
    assert analyst.chat_configured() is True
    assert analyst._model() == "nvidia/nemotron-3.5-super-vl-120b-a12b"


def test_vendor_of_recognizes_nvidia_nemotron():
    assert vendor_of("https://integrate.api.nvidia.com/v1", "nvidia/nemotron-3.5-super-vl-120b-a12b") == "nvidia"
    assert vendor_of("https://example.com/v1", "nemotron-test") == "nvidia"


def test_kimi_and_nemotron_reject_insecure_http_url(monkeypatch):
    monkeypatch.setenv("MOONSHOT_API_KEY", "sk-test")
    monkeypatch.setenv("KIMI_MODEL", "kimi-test")
    monkeypatch.setenv("KIMI_BASE_URL", "http://insecure.example.com/v1")
    with pytest.raises(RuntimeError, match="https"):
        KimiAnalyst({})._generate("sys", "user", "decision")

    monkeypatch.setenv("NEMOTRON_API_KEY", "nv-test")
    monkeypatch.setenv("NEMOTRON_MODEL", "nemotron-test")
    monkeypatch.setenv("NEMOTRON_BASE_URL", "http://insecure.example.com/v1")
    with pytest.raises(RuntimeError, match="https"):
        NemotronAnalyst({})._generate("sys", "user", "decision")


def test_independent_propose_counts_only_configured_providers():
    class Prov:
        def __init__(self, name, pairs, configured=True):
            self.name, self.pairs, self._configured = name, pairs, configured

        def chat_configured(self):
            return self._configured

        def propose_candidates(self, ctx, maximum):
            return CandidateRecommendation(
                self.pairs[:maximum], {}, 0.7, "ok", [],
                {"ETH/IDR": {"arah": "NAIK", "horizon_jam": 24, "target_harga": 1600.0,
                             "invalidasi_harga": 1450.0, "alasan": "uji"}})

    c = cfg()
    df = _make_df()
    analyst = object.__new__(Analyst)
    analyst.cfg = c["ai"]
    analyst.root_cfg = c
    analyst.parliament = None
    analyst.providers = [
        Prov("claude", ["ETH/IDR"], configured=True),
        Prov("gemini", ["ETH/IDR"], configured=True),
        Prov("kimi", [], configured=True),
        Prov("deepseek", [], configured=False),
        Prov("nemotron", [], configured=False),
    ]
    uni = [{"pair": "ETH/IDR", "df": df, "price": 1500.0, "summary": {"pair": "ETH/IDR", "harga": 1500.0}}]
    out = analyst.independent_propose(uni, {}, 2)
    assert [item["pair"] for item in out] == ["ETH/IDR"]


def test_parliament_records_candidate_brief_fields_and_does_not_loosen_size():
    class FakeProv:
        def __init__(self, name, vendor, r1_size, r2_size):
            self.name, self.vendor, self.r1_size, self.r2_size = name, vendor, r1_size, r2_size
            self.calls = 0

        def chat_configured(self):
            return True

        def complete(self, system, user, kind="decision", json_mode=False):
            self.calls += 1
            if "BABAK 1" in system:
                text = (
                    "<critical_scratchpad>ok</critical_scratchpad>"
                    f'{{"vote":"BUY","confidence":0.8,"position_size_multiplier":{self.r1_size},'
                    '"forecast_arah":"NAIK","forecast_horizon_jam":24,'
                    '"forecast_target_harga":1100000000.0,"forecast_invalidasi_harga":960000000.0,'
                    '"forecast_alasan":"momentum",'
                    '"answer":"ya","key_arguments":[],"risk_considerations":[],"risk_flags":[]}'
                )
            else:
                text = (
                    "<critical_scratchpad>ok</critical_scratchpad>"
                    f'{{"vote":"APPROVE","agreed_position_multiplier":{self.r2_size},'
                    '"amendment":"","answer":"ya","key_arguments":[],"risk_considerations":[],"risk_flags":[]}'
                )
            return type("C", (), {"text": text, "model": self.name, "vendor": self.vendor, "route": self.name, "failed_routes": []})()

    providers = {
        "claude": FakeProv("claude", "anthropic", r1_size=0.9, r2_size=0.4),
        "kimi": FakeProv("kimi", "moonshot", r1_size=0.8, r2_size=0.5),
        "deepseek": FakeProv("deepseek", "deepseek", r1_size=0.7, r2_size=0.6),
    }
    p_cfg = {
        "min_quorum": 3,
        "faction_weights": {"makro": 0.9, "kuantitatif": 1.0, "oposisi": 1.0},
        "factions": [
            {"id": "makro", "chain": ["claude"]},
            {"id": "kuantitatif", "chain": ["kimi"]},
            {"id": "oposisi", "chain": ["deepseek"]},
        ],
    }
    parl = pe.CryptoParliament(p_cfg, providers, {"mode": "paper"})
    task = pe.Task("trade", data={
        "candidate": {
            "pair": "BTC/IDR",
            "harga_sekarang": 1_000_000_000.0,
            "stop": 970_000_000.0,
            "target_1": 1_090_000_000.0,
        }
    })
    res = parl.convene(task)
    assert res.decision == "BUY"
    # Harus memakai batas paling ketat (min dari Babak 2 = 0.4), bukan rata-rata tertimbang Babak 1 (~0.79)
    assert res.position_size_factor == pytest.approx(0.4, abs=1e-6)
    assert len(parl._prediction_log) == 3
    for row in parl._prediction_log:
        assert row["entry"] == 1_000_000_000.0
        assert row["stop"] == 970_000_000.0
        assert row["target"] == 1_090_000_000.0


def test_config_rotasi_rr_feasible_and_parliament_kimi_primary_claude_backup():
    from pathlib import Path
    import yaml

    raw = yaml.safe_load((Path(__file__).resolve().parents[1] / "config" / "bot.yaml").read_text(encoding="utf-8"))
    rotasi = raw["strategies"]["rotasi"]
    min_rr = float(raw["risk"]["min_rr_entry"])
    assert float(rotasi["target_atr"]) / float(rotasi["stop_atr"]) > min_rr

    factions = {f["id"]: f["chain"] for f in raw["parliament"]["factions"]}
    assert factions["kuantitatif"][0] == "kimi"
    for fid, chain in factions.items():
        assert chain[0] != "claude", f"claude tidak boleh primary pada fraksi {fid}"
        assert "claude" in chain, f"claude tetap tersedia sebagai backup pada fraksi {fid}"


def test_write_trade_review_uses_latest_thesis_and_saves_review():
    from botkripto.broker import PaperBroker
    from botkripto.risk import RiskManager
    from botkripto.runner import Bot
    from botkripto.store import Position, Store

    class NoopNotif:
        enabled = False

        def send(self, text):
            pass

        def poll_messages(self, *a, **k):
            return []

    class NoopMkt:
        def last_price(self, pair):
            return 100.0

        def candles(self, pair):
            return _make_df()

    c = cfg()
    store = Store()
    bot = Bot(c, store, NoopMkt(), PaperBroker(c), RiskManager(c, store), object(), NoopNotif(), lambda: {})
    store.log("BTC/IDR", "trade_thesis", {
        "pair": "BTC/IDR", "thesis": "sinyal:lama", "exit_conditions": "stop:2%", "entry_price": 90.0, "ts": 1.0,
    })
    store.log("BTC/IDR", "trade_thesis", {
        "pair": "BTC/IDR", "thesis": "sinyal:terbaru", "exit_conditions": "stop:3%", "entry_price": 100.0, "ts": 2.0,
    })
    pos = Position("BTC/IDR", 1.0, 100.0, 97.0, 100.0, 2.0)
    bot._write_trade_review("BTC/IDR", pos, 10.0, "target", 3.0)
    reviews = store.decisions("trade_review", 10)
    assert len(reviews) == 1
    assert reviews[0][3]["thesis"] == "sinyal:terbaru"
    assert reviews[0][3]["thesis_correct"] is True


def test_parliament_audit_passes_target_first_not_veto_correct():
    import time
    from botkripto import parliament_audit
    from botkripto.store import Store

    class FakeParl:
        def __init__(self):
            self.calls = []

        def update_faction_weights_from_outcome(self, pair, target_hit_first):
            self.calls.append((pair, target_hit_first))

    class FakeMkt:
        def __init__(self, df):
            self._df = df

        def candles(self, pair):
            return self._df

    store = Store()
    old_ts = time.time() - 72 * 3600
    store.db.execute(
        "INSERT INTO decisions(ts,pair,kind,payload) VALUES(?,?,?,?)",
        (old_ts, "BTC/IDR", "veto_audit",
         '{"price":100.0,"stop":95.0,"target":110.0,"reason":"uji"}'),
    )
    store.db.commit()
    idx = pd.date_range(pd.Timestamp(old_ts, unit="s", tz="UTC"), periods=5, freq="4h")
    df = pd.DataFrame({
        "open": [100, 101, 105, 108, 111],
        "high": [102, 106, 112, 112, 112],
        "low": [99, 100, 104, 107, 110],
        "close": [101, 105, 110, 111, 111],
        "volume": [10, 10, 10, 10, 10],
    }, index=idx)
    parl = FakeParl()
    c = cfg()
    c["parliament"]["audit_horizon_hours"] = 48
    n = parliament_audit.evaluate_pending(store, FakeMkt(df), c, now=time.time(), parliament=parl)
    assert n == 1
    assert parl.calls == [("BTC/IDR", True)]


def test_faction_weights_persist_across_bot_restart():
    from botkripto.broker import PaperBroker
    from botkripto.risk import RiskManager
    from botkripto.runner import Bot
    from botkripto.store import Store

    class NoopNotif:
        enabled = False

        def send(self, text):
            pass

        def poll_messages(self, *a, **k):
            return []

    class NoopMkt:
        def last_price(self, pair):
            return 100.0

        def candles(self, pair):
            return _make_df()

    class FakeParl:
        def __init__(self):
            self.faction_weights = {"makro": 1.0, "kuantitatif": 1.0, "oposisi": 1.0}
            self.faction_min_weight = 0.2

    class FakeAnalyst:
        def __init__(self):
            self.parliament = FakeParl()

    c = cfg()
    store = Store()
    analyst1 = FakeAnalyst()
    bot1 = Bot(c, store, NoopMkt(), PaperBroker(c), RiskManager(c, store), analyst1, NoopNotif(), lambda: {})
    analyst1.parliament.faction_weights["makro"] = 0.72
    bot1._save_faction_weights(analyst1.parliament)

    # Simulasi restart: objek Bot & Analyst baru dengan Store yang sama
    analyst2 = FakeAnalyst()
    Bot(c, store, NoopMkt(), PaperBroker(c), RiskManager(c, store), analyst2, NoopNotif(), lambda: {})
    assert analyst2.parliament.faction_weights["makro"] == pytest.approx(0.72, abs=1e-6)
    assert analyst2.parliament.faction_weights["kuantitatif"] == pytest.approx(1.0, abs=1e-6)


def test_build_lessons_includes_losing_trade_reviews():
    from botkripto import parliament_audit
    from botkripto.store import Store

    store = Store()
    store.log("ETH/IDR", "trade_review", {
        "pair": "ETH/IDR",
        "pnl_idr": -4500.0,
        "exit_reason": "stop loss",
        "thesis": "sinyal:breakout lemah volume tipis",
    })
    lessons = parliament_audit.build_lessons(store, limit=5)
    assert any("Ulasan ETH/IDR rugi" in line and "breakout lemah" in line for line in lessons)


def test_faction_weight_recovers_on_good_brier_and_penalizes_bad_brier():
    parl = pe.CryptoParliament(
        {"factions": [{"id": "makro", "chain": ["gemini"]}], "faction_calibration_alpha": 0.2,
         "faction_min_weight": 0.2, "faction_weights": {"makro": 0.6}},
        {},
        {"mode": "paper"},
    )
    # Prediksi bagus (p=0.9, outcome=1 -> brier=0.01 < 0.25): bobot harus naik/pulih, tetap <= 1.0
    parl._prediction_log = [{"faction_id": "makro", "pair": "BTC/IDR", "entry": 1.0,
                             "stop": 0.9, "target": 1.2, "probability": 0.9, "ts": 1.0}]
    parl.update_faction_weights_from_outcome("BTC/IDR", True)
    assert parl.faction_weights["makro"] > 0.6
    assert parl.faction_weights["makro"] <= 1.0

    # Prediksi buruk (p=0.9, outcome=0 -> brier=0.81 > 0.25): bobot harus turun
    before = parl.faction_weights["makro"]
    parl._prediction_log = [{"faction_id": "makro", "pair": "ETH/IDR", "entry": 1.0,
                             "stop": 0.9, "target": 1.2, "probability": 0.9, "ts": 2.0}]
    parl.update_faction_weights_from_outcome("ETH/IDR", False)
    assert parl.faction_weights["makro"] < before
    assert parl.faction_weights["makro"] >= 0.2


def test_forecast_report_computes_brier_skill_and_overconfidence():
    from botkripto import parliament_audit
    from botkripto.store import Store

    store = Store()
    store.log("BTC/IDR", "trade_review", {
        "forecast_correct": True, "forecast_arah": "NAIK", "forecast_sumber": "parlemen",
        "forecast_keyakinan": 0.8, "r_multiple": 1.5,
    })
    store.log("ETH/IDR", "veto_outcome", {
        "forecast_correct": False, "forecast_arah": "NAIK", "forecast_sumber": "parlemen",
        "forecast_keyakinan": 0.6, "r_multiple": -1.0,
    })
    rep = parliament_audit.forecast_report(store, min_sample=2)
    # brier = ((0.8-1)^2 + (0.6-0)^2)/2 = (0.04 + 0.36)/2 = 0.20
    assert rep["brier_dinilai"] == 2
    assert rep["brier_score"] == pytest.approx(0.20, abs=1e-4)
    assert rep["brier_skill"] == pytest.approx(0.20, abs=1e-4)  # 1 - 0.20/0.25
    assert rep["avg_confidence"] == pytest.approx(0.70, abs=1e-4)
    assert rep["overconfidence_gap"] == pytest.approx(0.20, abs=1e-4)  # 0.70 - 0.50


def test_forecast_usecase_excludes_right_censored_tail_bars():
    from botkripto import forecast_usecase as fu

    df = _make_df(n=80, start_price=1000.0, step=5.0, freq="1h")
    res = fu.run_rule(df, mode="momentum", horizon=10, target_pct=5.0, stop_pct=2.0,
                      band=0.5, lookback=10, atr_n=5)
    # Maksimal bar yang dievaluasi = len(df) - horizon - lookback = 80 - 10 - 10 = 60
    assert res["n_dir"] + res["n_samping"] == 60




