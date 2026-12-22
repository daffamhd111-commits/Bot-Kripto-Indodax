"""Uji forecast/rencana awal (scanner AI + parlemen) dan pembelajaran berbasis imbalan R."""
from __future__ import annotations

import json
import time
from types import SimpleNamespace

import pandas as pd
import pytest

from botkripto import cli_tools, parliament_audit
from botkripto.ai import (Analyst, CandidateRecommendation, Verdict, _merge_forecasts, parse_proposals)
from botkripto.parliament_engine import (
    CryptoParliament, InvalidResponse, Task, format_session, parse_round1,
)
from botkripto.runner import Bot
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
    def __init__(self, name: str, vendor: str, forecast: dict | None = None, vote: str = "BUY"):
        self.name, self.vendor, self.forecast, self.vote = name, vendor, forecast, vote
        self.calls = 0

    def chat_configured(self) -> bool:
        return True

    def complete(self, system: str, user: str, kind: str = "decision", json_mode: bool = False):
        self.calls += 1
        if "BABAK 1" in system:
            text = _r1_text(self.forecast, vote=self.vote)
        elif self.vote == "SELL":
            text = _r2_text("VETO")
        else:
            text = _r2_text()
        return SimpleNamespace(text=text, model=self.name, vendor=self.vendor, route=self.name,
                               failed_routes=[])


def _default_vote(forecast: dict | None) -> str:
    if not isinstance(forecast, dict):
        return "BUY"
    return {"NAIK": "BUY", "TURUN": "HOLD", "SAMPING": "HOLD"}.get(
        str(forecast.get("forecast_arah") or "").upper(), "BUY")


def _parliament(forecasts: dict[str, dict | None]):
    providers = {
        "claude": _FakeProv("claude", "anthropic", forecasts.get("claude"), _default_vote(forecasts.get("claude"))),
        "kimi": _FakeProv("kimi", "moonshot", forecasts.get("kimi"), _default_vote(forecasts.get("kimi"))),
        "deepseek": _FakeProv("deepseek", "deepseek", forecasts.get("deepseek"),
                              _default_vote(forecasts.get("deepseek"))),
    }
    p_cfg = {
        "min_quorum": 3,
        "factions": [
            {"id": "makro", "chain": ["claude"]},
            {"id": "kuantitatif", "chain": ["kimi"]},
            {"id": "oposisi", "chain": ["deepseek"]},
        ],
    }
    return CryptoParliament(p_cfg, providers, {"mode": "paper", "fees": cfg()["fees"]})


def _trade_task(scanner_forecast: dict | None = None) -> Task:
    return Task("trade", data={"candidate": {
        "pair": "BTC/IDR", "harga_sekarang": 100.0, "stop": 95.0, "target_1": 110.0,
        "rencana_dasar_python": {"arah": "NAIK", "horizon_jam": 48,
                                 "target_harga": 110.0, "invalidasi_harga": 95.0},
        "usulan_scanner_ai": scanner_forecast,
    }})


# ------------------------------------------------------------------ parsing forecast parlemen
def test_parse_round1_forecast_required_for_trade_and_optional_for_non_trade():
    plain = parse_round1(_r1_text())
    assert plain["vote"] == "BUY" and plain["forecast_arah"] is None and plain["forecast_horizon_jam"] is None
    with pytest.raises(InvalidResponse, match="forecast wajib"):
        parse_round1(_r1_text(), require_forecast=True)

    valid = parse_round1(_r1_text({
        "forecast_arah": "naik", "forecast_horizon_jam": 24,
        "forecast_target_harga": 110.0, "forecast_invalidasi_harga": 95.0,
        "forecast_alasan": "momentum positif",
    }), require_forecast=True)
    assert valid["forecast_arah"] == "NAIK"
    assert valid["forecast_horizon_jam"] == 24.0
    assert valid["forecast_target_harga"] == 110.0 and valid["forecast_invalidasi_harga"] == 95.0
    assert valid["forecast_alasan"] == "momentum positif"

    # Tugas trade: forecast rusak/sebagian atau vote tidak koheren = InvalidResponse (gagal-tertutup).
    for bad in (
        {"forecast_arah": "NAIK"},
        {"forecast_arah": "NAIK", "forecast_horizon_jam": 999,
         "forecast_target_harga": 110.0, "forecast_invalidasi_harga": 95.0},
        {"forecast_arah": "TURUN", "forecast_horizon_jam": 24,
         "forecast_target_harga": 90.0, "forecast_invalidasi_harga": 105.0},
    ):
        with pytest.raises(InvalidResponse):
            parse_round1(_r1_text(bad), require_forecast=True)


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
    assert fc["layak_buy"] is True and fc["forecast_valid"] == 3 and fc["dukungan_buy"] == 3
    assert fc["biaya_putaran_pct"] == pytest.approx(1.05, abs=1e-3)
    assert "Rencana awal: NAIK" in format_session(res) and "layak BUY: ya" in format_session(res)
    assert res.seats[0]["forecast_arah"] is not None
    assert par._prediction_log and par._prediction_log[0]["forecast"]["forecast_arah"] == "NAIK"


def test_parliament_forecast_falls_back_to_python_then_scanner_ai_but_blocks_buy():
    no_ai = _parliament({})
    res = no_ai.convene(_trade_task())
    assert res.decision == "HOLD"                     # semua kursi tanpa forecast valid = gagal-tertutup
    assert res.forecast["sumber"] == "dasar_python" and res.forecast["layak_buy"] is False
    assert res.forecast["target_harga"] == 110.0 and res.forecast["invalidasi_harga"] == 95.0
    assert res.forecast["forecast_valid"] == 0

    scanner = {"arah": "NAIK", "horizon_jam": 12, "target_harga": 108.0,
               "invalidasi_harga": 96.0, "alasan": "gap", "keyakinan": 0.8, "sumber": "scanner_ai"}
    res2 = no_ai.convene(_trade_task(scanner))
    assert res2.decision == "HOLD"
    assert res2.forecast["sumber"] == "scanner_ai" and res2.forecast["horizon_jam"] == 12
    assert res2.forecast["keyakinan"] == 0.8 and res2.forecast["layak_buy"] is False

    # Forecast yang bertentangan dengan harga (NAIK tapi target < harga) diabaikan.
    res3 = no_ai.convene(_trade_task({**scanner, "target_harga": 90.0}))
    assert res3.forecast["sumber"] == "dasar_python" and res3.decision == "HOLD"


def test_format_session_without_forecast_does_not_add_plan_line():
    res = _parliament({}).convene(Task("chat", "halo", {}))
    assert res.forecast == {}
    assert "Rencana awal" not in format_session(res)


# ------------------------------------------------------------------ scanner AI: forecast per pair
def test_parse_proposals_requires_forecast_and_independent_propose_merge():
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

    # Pair terpilih tanpa forecast valid dibuang (gagal-tertutup).
    bad = parse_proposals(json.dumps({
        "pilihan": ["ETH/IDR"], "keyakinan": 0.5,
        "forecast": {"ETH/IDR": {"arah": "NAIK", "horizon_jam": 0,
                                 "target_harga": 105.0, "invalidasi_harga": 95.0}},
    }), ["ETH/IDR"], 2)
    assert bad.pairs == [] and bad.forecasts == {}
    assert any("forecast" in flag for flag in bad.flags)
    missing = parse_proposals(json.dumps({"pilihan": ["ETH/IDR"], "keyakinan": 0.5}), ["ETH/IDR"], 2)
    assert missing.pairs == []
    partial = parse_proposals(json.dumps({
        "pilihan": ["ETH/IDR", "BTC/IDR"], "keyakinan": 0.5,
        "forecast": {"ETH/IDR": {"arah": "NAIK", "horizon_jam": 24, "target_harga": 105.0,
                                 "invalidasi_harga": 95.0}},
    }), ["ETH/IDR", "BTC/IDR"], 2)
    assert partial.pairs == ["ETH/IDR"] and set(partial.forecasts) == {"ETH/IDR"}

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
    analyst.cfg, analyst.parliament, analyst.root_cfg = c["ai"], None, c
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

    # Target di bawah biaya putaran / arah TURUN / tanpa forecast = pair dibuang (gagal-tertutup).
    for bad_forecast in (
        {"arah": "NAIK", "horizon_jam": 24, "target_harga": price * 1.002,
         "invalidasi_harga": price * 0.97, "alasan": "terlalu tipis"},
        {"arah": "TURUN", "horizon_jam": 24, "target_harga": price * 0.9,
         "invalidasi_harga": price * 1.05, "alasan": "bearish"},
        None,
    ):
        class BadProv(Prov):
            def propose_candidates(self, ctx, maximum, _fc=bad_forecast):
                return CandidateRecommendation(["ETH/IDR"], {}, 0.8, "uji", [],
                                               {"ETH/IDR": _fc} if _fc is not None else {})

        bad_analyst = object.__new__(Analyst)
        bad_analyst.cfg, bad_analyst.parliament, bad_analyst.root_cfg = c["ai"], None, c
        bad_analyst.providers = [BadProv("a", None), BadProv("b", None)]
        assert bad_analyst.independent_propose(uni, {}, 2) == []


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
                "sumber": "parlemen", "layak_buy": True, "alasan": "uji"}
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


# ------------------------------------------------------------------ kasus batas kualitas forecast
def test_parse_forecast_edges_accept_numeric_strings_reject_bool_nan_and_empty():
    parsed = parse_round1(_r1_text({
        "forecast_arah": "naik", "forecast_horizon_jam": "24",
        "forecast_target_harga": "110.5", "forecast_invalidasi_harga": "95",
        "forecast_alasan": "ok",
    }))
    assert parsed["vote"] == "BUY" and parsed["forecast_arah"] == "NAIK"
    assert parsed["forecast_horizon_jam"] == 24.0
    assert parsed["forecast_target_harga"] == 110.5 and parsed["forecast_invalidasi_harga"] == 95.0

    bad_cases = [
        {"forecast_arah": "NAIK", "forecast_horizon_jam": True,
         "forecast_target_harga": 110.0, "forecast_invalidasi_harga": 95.0},
        {"forecast_arah": "NAIK", "forecast_horizon_jam": float("nan"),
         "forecast_target_harga": 110.0, "forecast_invalidasi_harga": 95.0},
        {"forecast_arah": "NAIK", "forecast_horizon_jam": 24,
         "forecast_target_harga": float("inf"), "forecast_invalidasi_harga": 95.0},
        {"forecast_arah": "NAIK", "forecast_horizon_jam": "abc",
         "forecast_target_harga": 110.0, "forecast_invalidasi_harga": 95.0},
        {"forecast_arah": "NAIK", "forecast_horizon_jam": 24,
         "forecast_target_harga": "", "forecast_invalidasi_harga": 95.0},
        {"forecast_arah": "ATAS", "forecast_horizon_jam": 24,
         "forecast_target_harga": 110.0, "forecast_invalidasi_harga": 95.0},
    ]
    for bad in bad_cases:
        out = parse_round1(_r1_text(bad))
        assert out["vote"] == "BUY" and out["forecast_arah"] is None
        assert out["forecast_horizon_jam"] is None and out["forecast_target_harga"] is None


def test_parliament_forecast_mixed_directions_uses_winning_levels_but_blocks_buy():
    par = _parliament({
        "claude": {"forecast_arah": "NAIK", "forecast_horizon_jam": 24,
                   "forecast_target_harga": 112.0, "forecast_invalidasi_harga": 94.0},
        "kimi": {"forecast_arah": "NAIK", "forecast_horizon_jam": 36,
                 "forecast_target_harga": 114.0, "forecast_invalidasi_harga": 93.0},
        "deepseek": {"forecast_arah": "TURUN", "forecast_horizon_jam": 4,
                     "forecast_target_harga": 90.0, "forecast_invalidasi_harga": 105.0},
    }, )
    res = par.convene(_trade_task())
    fc = res.forecast
    # TURUN dari minoritas tidak mendukung BUY: keputusan HOLD (gagal-tertutup), tetapi level mayoritas
    # NAIK tetap dihitung dari kursi yang sepakat.
    assert res.decision == "HOLD" and "APPROVE tidak sah" in res.reason
    assert fc["sumber"] == "parlemen" and fc["arah"] == "NAIK"
    assert fc["horizon_jam"] == 30
    assert fc["target_harga"] == pytest.approx(113.0)
    assert fc["invalidasi_harga"] == pytest.approx(93.5)
    assert len(fc["per_kursi"]) == 3 and all(item["valid"] for item in fc["per_kursi"])
    assert fc["dukungan_buy"] == 2 and fc["layak_buy"] is False


def test_scanner_samping_and_bool_forecasts_validated_then_fallback():
    no_ai = _parliament({})
    good = {"arah": "SAMPING", "horizon_jam": "12", "target_harga": "105",
            "invalidasi_harga": "95", "keyakinan": "0.8", "alasan": "range"}
    res = no_ai.convene(_trade_task(good))
    fc = res.forecast
    assert res.decision == "HOLD" and fc["layak_buy"] is False
    assert fc["sumber"] == "scanner_ai" and fc["arah"] == "SAMPING"
    assert fc["horizon_jam"] == 12 and fc["target_harga"] == pytest.approx(105.0)
    assert fc["invalidasi_harga"] == pytest.approx(95.0) and fc["keyakinan"] == 0.8

    for field, value in (("target_harga", 90.0), ("invalidasi_harga", 110.0),
                         ("horizon_jam", True), ("horizon_jam", 0), ("target_harga", float("nan"))):
        bad = {**good, field: value}
        res_bad = no_ai.convene(_trade_task(bad))
        out = res_bad.forecast
        assert out["sumber"] == "dasar_python", (field, value)
        assert res_bad.decision == "HOLD"


def test_merge_forecasts_mixed_direction_and_invalid_items():
    out = _merge_forecasts([
        ({"arah": "NAIK", "horizon_jam": 12, "target_harga": 106.0,
          "invalidasi_harga": 97.0, "alasan": "a"}, 0.9),
        ({"arah": "NAIK", "horizon_jam": 36, "target_harga": 108.0,
          "invalidasi_harga": 95.0, "alasan": "b"}, 0.6),
        ({"arah": "TURUN", "horizon_jam": 6, "target_harga": 90.0,
          "invalidasi_harga": 105.0, "alasan": "c", "keyakinan": 0.1}, 0.1),
        ({"arah": "SAMPING", "horizon_jam": 6, "target_harga": 90.0,
          "invalidasi_harga": 105.0}, 0.9),                       # SAMPING tidak konsisten dengan harga
        ({"arah": "NAIK", "horizon_jam": "nan", "target_harga": 110.0,
          "invalidasi_harga": 95.0}, 0.9),                        # horizon tidak valid
    ], 100.0)
    assert out is not None and out["sumber"] == "scanner_ai" and out["arah"] == "NAIK"
    assert out["horizon_jam"] == 24
    assert out["target_harga"] == pytest.approx(107.0)
    assert out["invalidasi_harga"] == pytest.approx(96.0)
    # Keyakinan hanya diambil dari provider yang sepakat dengan arah mayoritas.
    assert out["keyakinan"] == pytest.approx(0.6)

    only_bad = _merge_forecasts([
        ({"arah": "NAIK", "horizon_jam": 24, "target_harga": 90.0,
          "invalidasi_harga": 95.0}, 0.8),
    ], 100.0)
    assert only_bad is None


def test_evaluate_forecast_samping_boundaries_horizon_and_missing_r():
    f = {"arah": "SAMPING", "horizon_jam": 24, "target_harga": 105.0,
         "invalidasi_harga": 95.0, "sumber": "parlemen"}
    inside = parliament_audit.evaluate_forecast(f, 100.0, 103.0, None, elapsed_hours=10.0)
    assert inside["forecast_correct"] is True
    assert inside["forecast_target_tercapai"] is False
    assert inside["forecast_invalidasi_tercapai"] is False
    assert inside["forecast_horizon_terpenuhi"] is True
    assert inside["r_multiple"] is None and inside["forecast_sumber"] == "parlemen"

    late = parliament_audit.evaluate_forecast(f, 100.0, 103.0, 0.0, elapsed_hours=30.0)
    assert late["forecast_horizon_terpenuhi"] is False and late["r_multiple"] == 0.0

    above = parliament_audit.evaluate_forecast(f, 100.0, 106.0, 1.5, elapsed_hours=5.0)
    assert above["forecast_correct"] is False
    assert above["forecast_target_tercapai"] is True
    assert above["forecast_invalidasi_tercapai"] is False      # tidak lagi dobel-hitung

    below = parliament_audit.evaluate_forecast(f, 100.0, 94.0, -1.0, elapsed_hours=5.0)
    assert below["forecast_correct"] is False
    assert below["forecast_target_tercapai"] is False
    assert below["forecast_invalidasi_tercapai"] is True

    no_elapsed = parliament_audit.evaluate_forecast(
        {"arah": "NAIK", "target_harga": 110.0, "invalidasi_harga": 95.0}, 100.0, 101.0)
    assert no_elapsed["forecast_horizon_terpenuhi"] is None
    assert no_elapsed["forecast_sumber"] == "tidak_diketahui"

    assert parliament_audit.evaluate_forecast(None, 100.0, 110.0) == {}
    assert parliament_audit.evaluate_forecast({"arah": "NAIK"}, 0.0, 110.0) == {}
    assert parliament_audit.evaluate_forecast({"arah": "NAIK"}, True, 110.0) == {}
    assert parliament_audit.evaluate_forecast({"arah": "ATAS"}, 100.0, 110.0) == {}


def test_forecast_report_breakdown_by_source_target_horizon_and_small_sample():
    store = Store()
    base = {
        "forecast_arah": "NAIK", "forecast_correct": True,
        "forecast_target_harga": 110.0, "forecast_invalidasi_harga": 95.0,
        "forecast_target_tercapai": True, "forecast_invalidasi_tercapai": False,
        "forecast_horizon_terpenuhi": True, "r_multiple": 2.0,
        "forecast_sumber": "parlemen",
    }
    store.log("BTC/IDR", "trade_review", {**base, "pair": "BTC/IDR", "pnl_idr": 200.0, "thesis": "uji"})
    store.log("ETH/IDR", "veto_outcome", {
        "ref": 1, "pair": "ETH/IDR", "forecast_arah": "TURUN", "forecast_correct": False,
        "forecast_target_harga": 90.0, "forecast_invalidasi_harga": 105.0,
        "forecast_target_tercapai": False, "forecast_invalidasi_tercapai": True,
        "forecast_horizon_terpenuhi": False, "r_multiple": -1.0,
        "forecast_sumber": "scanner_ai", "hyp_pnl_pct": 2.0,
        "veto_correct": False, "result": "target_first",
    })
    rep = parliament_audit.forecast_report(store, min_sample=30)
    assert rep["forecast_dinilai"] == 2 and rep["forecast_benar"] == 1 and rep["forecast_salah"] == 1
    assert rep["akurasi_forecast_pct"] == 50.0
    assert rep["per_sumber"]["parlemen"]["dinilai"] == 1
    assert rep["per_sumber"]["parlemen"]["akurasi_pct"] == 100.0
    assert rep["per_sumber"]["scanner_ai"]["dinilai"] == 1
    assert rep["per_sumber"]["scanner_ai"]["rata2_r"] == -1.0
    assert rep["per_arah"]["NAIK"]["benar"] == 1 and rep["per_arah"]["TURUN"]["salah"] == 1
    assert rep["target_dinilai"] == 2 and rep["target_tercapai_pct"] == 50.0
    assert rep["invalidasi_dinilai"] == 2 and rep["invalidasi_tercapai_pct"] == 50.0
    assert rep["horizon_dinilai"] == 2 and rep["horizon_dipatuhi_pct"] == 50.0
    assert rep["min_sampel"] == 30 and rep["sampel_cukup"] is False
    assert "Sampel 2 < 30" in rep["catatan"]

    text = Bot._format_forecast_report(None, rep)
    assert "Sumber parlemen: 1 dinilai, akurasi 100.0%, R +2.00" in text
    assert "Sumber scanner_ai: 1 dinilai, akurasi 0.0%, R -1.00" in text
    assert "Hasil dalam horizon forecast: 50.0%" in text
    assert "Sampel 2 < 30" in text

    rep2 = parliament_audit.forecast_report(store, min_sample=2)
    assert rep2["sampel_cukup"] is True and rep2["catatan"] == ""


def test_record_veto_falls_back_to_python_base_plan(monkeypatch):
    from test_engine_v2 import make, sig_for

    bot, store, *_ = make(monkeypatch)
    cand = {"pair": "BTC/IDR", "signal": sig_for(100.0)}
    verdict = Verdict(False, 0.0, 0.0, "panel veto", [], {"parliament": {"decision": "HOLD"}})
    bot._record_veto(cand, 100.0, verdict)
    audit = store.decisions("veto_audit", 5)[0][3]
    fc = audit["forecast"]
    assert fc["sumber"] == "dasar_python" and fc["arah"] == "NAIK"
    assert fc["target_harga"] == pytest.approx(106.0)
    assert fc["invalidasi_harga"] == pytest.approx(98.0)
    assert fc["horizon_jam"] >= 1


def test_forecast_end_to_end_does_not_change_order_and_feeds_report_and_lessons(monkeypatch):
    from test_engine_v2 import Panel, make

    class ForecastPanel(Panel):
        def __init__(self, forecast):
            super().__init__(allow=True, size=0.5, review=lambda infos: {})
            self.forecast = forecast

        def select_candidates(self, ranked, ctx):
            out = {}
            for c in ranked:
                parliament = {"decision": "BUY"}
                if self.forecast is not None:
                    parliament["forecast"] = dict(self.forecast)
                out[c["pair"]] = Verdict(True, self.size, 0.7, "parlemen uji", [],
                                         {"parliament": parliament})
            return out

    def enter(forecast):
        bot, store, market, notif, clock, price = make(
            monkeypatch, role="lead", analyst=ForecastPanel(forecast))
        bot.panel_async = False
        bot.step()
        return bot, store, market, clock, price

    forecast = {"arah": "NAIK", "horizon_jam": 24, "target_harga": 140.0,
                "invalidasi_harga": 90.0, "keyakinan": 0.8,
                "sumber": "parlemen", "layak_buy": True, "alasan": "uji integrasi"}

    class NoForecastPanel(ForecastPanel):
        def select_candidates(self, ranked, ctx):
            out = {}
            for c in ranked:
                out[c["pair"]] = Verdict(True, self.size, 0.7, "parlemen uji", [],
                                         {"parliament": {"decision": "BUY"}})
            return out

    bot_f, store_f, market_f, clock_f, price_f = enter(forecast)
    bot_b, store_b, market_b, notif_b, clock_b, price_b = make(
        monkeypatch, role="lead", analyst=NoForecastPanel(None))
    bot_b.panel_async = False
    bot_b.step()

    pos_f, pos_b = store_f.positions(), store_b.positions()
    assert len(pos_f) == 1 and len(pos_b) == 0   # tanpa forecast layak BUY = HOLD (gagal-tertutup)
    assert any("gerbang forecast parlemen" in m for m in notif_b.msgs)
    pf = pos_f[0]
    meta_f = store_f.get("posmeta:BTC/IDR")
    # Forecast tidak boleh mengubah order/ukuran/stop/target resmi dari Python.
    assert pf.entry_price == pytest.approx(price_f)
    assert meta_f["forecast"]["sumber"] == "parlemen"
    assert meta_f["forecast"]["target_harga"] == pytest.approx(140.0)

    thesis = store_f.decisions("trade_thesis", 5)[0][3]
    assert thesis["forecast"]["arah"] == "NAIK"
    assert "forecast:NAIK/24j" in thesis["thesis"]

    # Order resmi tetap dihitung Python, bukan forecast (target sinyal 6%, stop 2%).
    assert meta_f["target_1"] == pytest.approx(price_f * 1.06, rel=1e-6)
    assert pf.stop_price == pytest.approx(price_f * 0.98, rel=1e-6)

    market_f.price = price_f * 0.95
    clock_f["t"] += 4 * 3600
    bot_f.step()
    assert not store_f.positions()
    reviews = store_f.decisions("trade_review", 5)
    assert len(reviews) == 1
    rev = reviews[0][3]
    assert rev["exit_reason"] == "stop loss"
    assert rev["forecast_sumber"] == "parlemen" and rev["forecast_arah"] == "NAIK"
    assert rev["forecast_correct"] is False and rev["r_multiple"] < 0
    assert rev["forecast_horizon_terpenuhi"] is True
    assert rev["forecast_elapsed_hours"] == pytest.approx(4.0, abs=0.05)

    report = parliament_audit.forecast_report(store_f)
    assert report["forecast_dinilai"] == 1 and report["sumber"]["trade_review"] == 1
    assert report["per_sumber"]["parlemen"]["dinilai"] == 1
    assert report["sampel_cukup"] is False
    lessons = parliament_audit.build_lessons(store_f)
    assert any("Forecast BTC/IDR NAIK meleset" in line and "R -" in line for line in lessons)
