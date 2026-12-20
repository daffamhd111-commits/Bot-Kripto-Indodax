"""Uji forecast/rencana awal (scanner AI + parlemen) dan pembelajaran berbasis imbalan R."""
from __future__ import annotations

import json
import time
from types import SimpleNamespace

import pandas as pd
import pytest

from botkripto import cli_tools, parliament_audit
from botkripto.ai import Analyst, CandidateRecommendation, Verdict, parse_proposals
from botkripto.parliament_engine import (
    CryptoParliament, Task, format_session, parse_round1,
)
from botkripto.signals import Signal
from botkripto.store import Position, Store
from helpers import cfg, synth


def _r1_text(extra: dict | None = None, vote: str = "BUY") -> str:
    body = {
        "vote": vote, "confidence": 0.7,
        "position_size_multiplier": 0.6 if vote == "BUY" else 0.0,
        "answer": "uji", "key_arguments": ["tren"], "risk_considerations": ["spread"],
        "risk_flags": [],
    }
    if extra:
        body.update(extra)
    return "<critical_scratchpad>ok</critical_scratchpad>" + json.dumps(body)


def _r2_text(vote: str = "APPROVE") -> str:
    return "<critical_scratchpad>ok</critical_scratchpad>" + json.dumps({
        "vote": vote, "agreed_position_multiplier": 0.5 if vote == "APPROVE" else 0.0,
        "amendment": "", "answer": "final", "key_arguments": ["a"],
        "risk_considerations": ["r"], "risk_flags": [],
    })


class _FakeProv:
    def __init__(self, name: str, vendor: str, forecast: dict | None = None):
        self.name, self.vendor, self.forecast, self.calls = name, vendor, forecast, 0

    def chat_configured(self) -> bool:
        return True

    def complete(self, system: str, user: str, kind: str = "decision", json_mode: bool = False):
        self.calls += 1
        if "BABAK 1" in system:
            text = _r1_text(self.forecast)
        else:
            text = _r2_text()
        return SimpleNamespace(text=text, model=self.name, vendor=self.vendor, route=self.name,
                               failed_routes=[])


def _parliament(forecasts: dict[str, dict | None]):
    providers = {
        "claude": _FakeProv("claude", "anthropic", forecasts.get("claude")),
        "kimi": _FakeProv("kimi", "moonshot", forecasts.get("kimi")),
        "deepseek": _FakeProv("deepseek", "deepseek", forecasts.get("deepseek")),
    }
    p_cfg = {
        "min_quorum": 3,
        "factions": [
            {"id": "makro", "chain": ["claude"]},
            {"id": "kuantitatif", "chain": ["kimi"]},
            {"id": "oposisi", "chain": ["deepseek"]},
        ],
    }
    return CryptoParliament(p_cfg, providers, {"mode": "paper"})


def _trade_task(scanner_forecast: dict | None = None) -> Task:
    return Task("trade", data={"candidate": {
        "pair": "BTC/IDR", "harga_sekarang": 100.0, "stop": 95.0, "target_1": 110.0,
        "rencana_dasar_python": {"arah": "NAIK", "horizon_jam": 48,
                                 "target_harga": 110.0, "invalidasi_harga": 95.0},
        "usulan_scanner_ai": scanner_forecast,
    }})


# ------------------------------------------------------------------ parsing forecast parlemen
def test_parse_round1_forecast_is_optional_and_tolerates_invalid_forecast():
    plain = parse_round1(_r1_text())
    assert plain["vote"] == "BUY" and plain["forecast_arah"] is None and plain["forecast_horizon_jam"] is None

    valid = parse_round1(_r1_text({
        "forecast_arah": "naik", "forecast_horizon_jam": 24,
        "forecast_target_harga": 110.0, "forecast_invalidasi_harga": 95.0,
        "forecast_alasan": "momentum positif",
    }))
    assert valid["forecast_arah"] == "NAIK"
    assert valid["forecast_horizon_jam"] == 24.0
    assert valid["forecast_target_harga"] == 110.0 and valid["forecast_invalidasi_harga"] == 95.0
    assert valid["forecast_alasan"] == "momentum positif"

    # Forecast rusak/sebagian TIDAK boleh memveto vote BUY (fitur opsional, bukan gerbang entri).
    partial = parse_round1(_r1_text({"forecast_arah": "NAIK"}))
    assert partial["vote"] == "BUY" and partial["forecast_arah"] is None
    bad_horizon = parse_round1(_r1_text({
        "forecast_arah": "NAIK", "forecast_horizon_jam": 999,
        "forecast_target_harga": 110.0, "forecast_invalidasi_harga": 95.0,
    }))
    assert bad_horizon["vote"] == "BUY" and bad_horizon["forecast_horizon_jam"] is None


# ------------------------------------------------------------------ agregasi parlemen + scanner AI
def test_parliament_aggregates_valid_forecasts_and_reports_plan():
    par = _parliament({
        "claude": {"forecast_arah": "NAIK", "forecast_horizon_jam": 24,
                   "forecast_target_harga": 112.0, "forecast_invalidasi_harga": 94.0,
                   "forecast_alasan": "breakout"},
        "kimi": {"forecast_arah": "NAIK", "forecast_horizon_jam": 48,
                 "forecast_target_harga": 110.0, "forecast_invalidasi_harga": 96.0,
                 "forecast_alasan": "momentum"},
        "deepseek": {"forecast_arah": "NAIK", "forecast_horizon_jam": 36,
                     "forecast_target_harga": 114.0, "forecast_invalidasi_harga": 93.0},
    })
    res = par.convene(_trade_task())
    assert res.decision == "BUY"
    fc = res.forecast
    assert fc["sumber"] == "parlemen" and fc["arah"] == "NAIK"
    assert fc["horizon_jam"] == 36 and fc["target_harga"] == 112.0 and fc["invalidasi_harga"] == 94.0
    assert len(fc["per_kursi"]) == 3 and all(item["valid"] for item in fc["per_kursi"])
    assert "Rencana awal: NAIK" in format_session(res)
    assert res.seats[0]["forecast_arah"] is not None
    assert par._prediction_log and par._prediction_log[0]["forecast"]["forecast_arah"] == "NAIK"


def test_parliament_forecast_falls_back_to_python_then_scanner_ai():
    no_ai = _parliament({})
    res = no_ai.convene(_trade_task())
    assert res.decision == "BUY" and res.forecast["sumber"] == "dasar_python"
    assert res.forecast["target_harga"] == 110.0 and res.forecast["invalidasi_harga"] == 95.0

    scanner = {"arah": "NAIK", "horizon_jam": 12, "target_harga": 108.0,
               "invalidasi_harga": 96.0, "alasan": "gap", "keyakinan": 0.8, "sumber": "scanner_ai"}
    res2 = no_ai.convene(_trade_task(scanner))
    assert res2.forecast["sumber"] == "scanner_ai" and res2.forecast["horizon_jam"] == 12
    assert res2.forecast["keyakinan"] == 0.8

    # Forecast yang bertentangan dengan harga (NAIK tapi target < harga) diabaikan.
    res3 = no_ai.convene(_trade_task({**scanner, "target_harga": 90.0}))
    assert res3.forecast["sumber"] == "dasar_python"


def test_format_session_without_forecast_does_not_add_plan_line():
    res = _parliament({}).convene(Task("chat", "halo", {}))
    assert res.forecast == {}
    assert "Rencana awal" not in format_session(res)


# ------------------------------------------------------------------ scanner AI: forecast per pair
def test_parse_proposals_optional_forecast_and_independent_propose_merge():
    text = json.dumps({
        "pilihan": ["ETH/IDR"], "keyakinan": 0.8, "alasan": "momentum",
        "forecast": {
            "ETH/IDR": {"arah": "NAIK", "horizon_jam": 24, "target_harga": 105.0,
                        "invalidasi_harga": 95.0, "alasan": "breakout"},
            "BTC/IDR": {"arah": "NAIK", "horizon_jam": 24, "target_harga": 105.0,
                        "invalidasi_harga": 95.0},
            "SOL/IDR": "rusak",
        },
    })
    rec = parse_proposals(text, ["ETH/IDR", "BTC/IDR"], 2)
    assert rec.pairs == ["ETH/IDR"]
    assert set(rec.forecasts) == {"ETH/IDR"}
    assert rec.forecasts["ETH/IDR"]["horizon_jam"] == 24.0

    bad = parse_proposals(json.dumps({
        "pilihan": ["ETH/IDR"], "keyakinan": 0.5,
        "forecast": {"ETH/IDR": {"arah": "NAIK", "horizon_jam": 0,
                                 "target_harga": 105.0, "invalidasi_harga": 95.0}},
    }), ["ETH/IDR"], 2)
    assert bad.pairs == ["ETH/IDR"] and bad.forecasts == {}

    class Prov:
        def __init__(self, name, forecast):
            self.name, self.forecast, self.confidence, self.reason = name, forecast, 0.8, "uji"

        def propose_candidates(self, ctx, maximum):
            return CandidateRecommendation(["ETH/IDR"], {}, self.confidence, self.reason, [],
                                           {"ETH/IDR": self.forecast})

    df = synth(260, seed=4)
    price = float(df["close"].iloc[-1])
    uni = [{"pair": "ETH/IDR", "df": df, "price": price,
            "summary": {"pair": "ETH/IDR", "harga": price}}]
    c = cfg()
    analyst = object.__new__(Analyst)
    analyst.cfg, analyst.parliament = c["ai"], None
    analyst.providers = [
        Prov("a", {"arah": "NAIK", "horizon_jam": 12, "target_harga": price * 1.05,
                   "invalidasi_harga": price * 0.97, "alasan": "a"}),
        Prov("b", {"arah": "NAIK", "horizon_jam": 36, "target_harga": price * 1.07,
                   "invalidasi_harga": price * 0.95, "alasan": "b"}),
    ]
    out = analyst.independent_propose(uni, {}, 2)
    assert len(out) == 1
    fc = out[0]["ai_forecast"]
    assert fc["arah"] == "NAIK" and fc["horizon_jam"] == 24 and fc["sumber"] == "scanner_ai"
    assert fc["target_harga"] == pytest.approx(price * 1.06, rel=1e-6)


# ------------------------------------------------------------------ runner: simpan & tinjau forecast
def test_runner_stores_forecast_in_thesis_meta_and_review_prompt(monkeypatch):
    from test_engine_v2 import Panel, make, sig_for

    captured = {}

    class CapturePanel(Panel):
        def review_positions(self, infos, ctx=None):
            captured["infos"] = infos
            return {}

    bot, store, market, notif, clock, price = make(monkeypatch, analyst=CapturePanel())
    bot.panel_async = False
    forecast = {"arah": "NAIK", "horizon_jam": 24, "target_harga": round(price * 1.06, 4),
                "invalidasi_harga": round(price * 0.97, 4), "keyakinan": 0.7,
                "sumber": "parlemen", "alasan": "uji"}
    verdict = Verdict(True, 1.0, 0.7, "ok", [], {"parliament": {"decision": "BUY", "forecast": forecast}})
    bot.maybe_enter("BTC/IDR", market.df, price, clock["t"], "2026-01-01", sig=sig_for(price),
                    verdict=verdict, cand=None)

    thesis = store.decisions("trade_thesis", 10)[0][3]
    assert thesis["forecast"]["arah"] == "NAIK" and thesis["forecast"]["sumber"] == "parlemen"
    meta = store.get("posmeta:BTC/IDR")
    assert meta["forecast"]["target_harga"] == forecast["target_harga"]

    bot._dispatch_review({"BTC/IDR": market.df}, {"BTC/IDR": price}, clock["t"] + 10 * 3600)
    info = captured["infos"][0]
    assert info["rencana_forecast"]["arah"] == "NAIK"
    assert info["umur_jam"] == pytest.approx(10.0, abs=0.1)


def test_record_veto_keeps_scanner_ai_forecast_when_parliament_has_none(monkeypatch):
    from test_engine_v2 import make, sig_for

    bot, store, *_ = make(monkeypatch)
    cand = {"pair": "BTC/IDR", "signal": sig_for(100.0),
            "ai_forecast": {"arah": "NAIK", "horizon_jam": 12, "target_harga": 106.0,
                            "invalidasi_harga": 97.0, "sumber": "scanner_ai"}}
    verdict = Verdict(False, 0.0, 0.0, "panel veto", [], {"parliament": {"decision": "HOLD"}})
    bot._record_veto(cand, 100.0, verdict)
    audit = store.decisions("veto_audit", 5)[0][3]
    assert audit["forecast"]["arah"] == "NAIK" and audit["forecast"]["sumber"] == "scanner_ai"


def test_trade_review_evaluates_forecast_with_reward_r_and_builds_lessons(monkeypatch):
    from test_engine_v2 import make

    bot, store, *_ = make(monkeypatch)
    now = 1_800_000_000.0
    store.log("BTC/IDR", "trade_thesis", {
        "pair": "BTC/IDR", "thesis": "sinyal:uji", "exit_conditions": "stop",
        "entry_price": 100.0, "stop_price": 97.0, "target_price": 110.0, "ts": now - 3600,
        "forecast": {"arah": "NAIK", "horizon_jam": 24, "target_harga": 110.0,
                     "invalidasi_harga": 96.0},
    })
    pos = Position("BTC/IDR", 1.0, 100.0, 97.0, 100.0, now - 3600)
    bot._write_trade_review("BTC/IDR", pos, 8.0, "target", now, meta={"risk_idr": 3.0})
    rev = store.decisions("trade_review", 10)[0][3]
    assert rev["r_multiple"] == pytest.approx(2.667, abs=1e-3)
    assert rev["forecast_correct"] is True and rev["forecast_target_tercapai"] is False
    assert rev["forecast_arah"] == "NAIK" and rev["holding_hours"] == pytest.approx(1.0, abs=0.01)

    store.log("ETH/IDR", "trade_thesis", {
        "pair": "ETH/IDR", "thesis": "sinyal:uji", "exit_conditions": "stop",
        "entry_price": 100.0, "stop_price": 95.0, "target_price": 110.0, "ts": now - 1800,
        "forecast": {"arah": "NAIK", "horizon_jam": 24, "target_harga": 110.0,
                     "invalidasi_harga": 96.0},
    })
    pos2 = Position("ETH/IDR", 1.0, 100.0, 95.0, 100.0, now - 1800)
    bot._write_trade_review("ETH/IDR", pos2, -5.0, "stop loss", now, meta={"risk_idr": 5.0})
    rev2 = store.decisions("trade_review", 10)[0][3]
    assert rev2["r_multiple"] == pytest.approx(-1.0)
    assert rev2["forecast_correct"] is False and rev2["forecast_invalidasi_tercapai"] is True
    assert any("Forecast ETH/IDR NAIK meleset" in x and "R -1.00" in x
               for x in parliament_audit.build_lessons(store))


# ------------------------------------------------------------------ audit veto: forecast + R
def _veto_store_with_forecast(pair: str, forecast: dict) -> tuple[Store, float]:
    store = Store()
    sig = Signal("buy", 100.0, 95.0, 0.05, 0.03, "t", {})
    parliament_audit.record_veto(store, pair, sig, 100.0, "panel veto",
                                 {"decision": "HOLD", "forecast": forecast})
    ts = store.decisions("veto_audit")[0][1]
    assert store.decisions("veto_audit")[0][3]["forecast"]["arah"] == forecast["arah"]
    return store, ts


def test_veto_outcome_evaluates_forecast_with_r_and_forecast_report():
    store, ts = _veto_store_with_forecast("BTC/IDR", {
        "arah": "NAIK", "horizon_jam": 24, "target_harga": 106.0,
        "invalidasi_harga": 95.0, "keyakinan": 0.7, "sumber": "parlemen",
    })
    idx = pd.date_range(pd.Timestamp(ts - 3600, unit="s", tz="UTC").floor("4h"),
                        periods=14, freq="4h", tz="UTC")
    rows = {"open": 100.0, "high": 100.5, "low": 99.5, "close": 100.0, "volume": 1.0}
    df = pd.DataFrame([rows] * 14, index=idx)
    df.iloc[3, df.columns.get_loc("high")] = 107.0
    market = type("M", (), {"candles": lambda self, pair: df})()
    c = cfg()
    assert parliament_audit.evaluate_pending(store, market, c, now=ts + 49 * 3600) == 1
    outcome = store.decisions("veto_outcome")[0][3]
    assert outcome["forecast_correct"] is True and outcome["forecast_target_tercapai"] is True
    # R dihitung dari PnL hipotetis setelah biaya roundtrip dibagi risiko 5% (stop 95 -> 100).
    expected_r = (outcome["hyp_pnl_pct"] / 100.0) / 0.05
    assert outcome["r_multiple"] == pytest.approx(expected_r, abs=0.01)
    assert outcome["r_multiple"] > 0.9
    report = parliament_audit.forecast_report(store)
    assert report["forecast_dinilai"] == 1 and report["forecast_benar"] == 1
    assert report["akurasi_forecast_pct"] == 100.0
    assert report["rata2_r_saat_benar"] == pytest.approx(expected_r, abs=0.01)
    assert report["per_arah"]["NAIK"]["benar"] == 1
    assert report["sumber"]["veto_outcome"] == 1


def test_wrong_forecast_on_veto_becomes_reward_based_lesson():
    store, ts = _veto_store_with_forecast("ETH/IDR", {
        "arah": "TURUN", "horizon_jam": 24, "target_harga": 92.0,
        "invalidasi_harga": 102.0,
    })
    idx = pd.date_range(pd.Timestamp(ts - 3600, unit="s", tz="UTC").floor("4h"),
                        periods=14, freq="4h", tz="UTC")
    rows = {"open": 100.0, "high": 100.5, "low": 99.5, "close": 100.0, "volume": 1.0}
    df = pd.DataFrame([rows] * 14, index=idx)
    df.iloc[3, df.columns.get_loc("high")] = 106.5                    # target veto 2xATR tercapai
    market = type("M", (), {"candles": lambda self, pair: df})()
    c = cfg()
    assert parliament_audit.evaluate_pending(store, market, c, now=ts + 49 * 3600) == 1
    outcome = store.decisions("veto_outcome")[0][3]
    assert outcome["forecast_arah"] == "TURUN" and outcome["forecast_correct"] is False
    assert outcome["r_multiple"] > 0
    lessons = parliament_audit.build_lessons(store)
    assert any("forecast TURUN meleset" in line and "R +" in line for line in lessons)


def test_report_includes_forecast_summary(tmp_path):
    c = cfg()
    c["paths"] = {**c.get("paths", {}), "db": str(tmp_path / "bot.db")}
    out = cli_tools.report(c)
    assert "forecast" in out and "akurasi_forecast_pct" in out["forecast"]
    assert "akurasi_forecast" in out
