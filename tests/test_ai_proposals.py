"""Uji usulan kandidat independen AI: validasi keluaran, kuorum, dan pagar Python di runner.

Usulan AI hanya menunjuk pair. Rencana entry/stop/target, RR bersih, bukti metode, anomali,
parlemen, dan RiskManager tetap dihitung/diperiksa Python.
"""
import json

import pandas as pd
import pytest

from botkripto import features
from botkripto.ai import (Analyst, CandidateRecommendation, ClaudeAnalyst, DeepSeekAnalyst,
                          GeminiAnalyst, KimiAnalyst, Verdict, parse_proposals)
from botkripto.broker import PaperBroker
from botkripto.risk import RiskManager
from botkripto.runner import Bot
from botkripto.scanner import ScanResult
from botkripto.store import Store
from botkripto.strategies import StrategySignal
from helpers import cfg, synth


class Prov:
    def __init__(self, name, pairs, confidence=0.7, reason="uji"):
        self.name, self.pairs, self.confidence, self.reason = name, pairs, confidence, reason

    def propose_candidates(self, ctx, maximum):
        rows = {str(r.get("pair")): r for r in (ctx.get("ai_scan_universe") or [])}
        forecasts = {}
        for pair in self.pairs[:maximum]:
            price = float((rows.get(pair) or {}).get("harga") or 100.0)
            forecasts[pair] = {"arah": "NAIK", "horizon_jam": 24, "target_harga": price * 1.06,
                               "invalidasi_harga": price * 0.97, "alasan": "uji"}
        return CandidateRecommendation(self.pairs[:maximum], {}, self.confidence, self.reason, [], forecasts)


class Notif:
    enabled = False

    def __init__(self):
        self.msgs = []

    def send(self, text):
        self.msgs.append(text)

    def poll_messages(self, *a, **k):
        return []


class Mkt:
    def __init__(self, df, price):
        self.df, self.price = df, price
        self.depth_data = {"bid": price * 0.999, "ask": price * 1.001, "spread_pct": 0.2,
                           "bid_depth_idr": 5e7, "ask_depth_idr": 5e7, "levels": 10}

    def last_price(self, pair):
        return self.price

    def candles(self, pair):
        return self.df

    def depth(self, pair, levels=10):
        return self.depth_data


def analyst_with(c, providers):
    analyst = object.__new__(Analyst)
    analyst.cfg, analyst.providers, analyst.parliament = c["ai"], providers, None
    analyst.root_cfg = c
    return analyst


def universe(pairs, df):
    price = float(df["close"].iloc[-1])
    return [{"pair": pair, "df": df, "price": price,
             "summary": {"pair": pair, "harga": price, "tren": "tren_naik"}} for pair in pairs]


def bot_for(c, df, price):
    store = Store()
    bot = Bot(c, store, Mkt(df, price), PaperBroker(c), RiskManager(c, store), object(), Notif(),
              lambda: {"hard_flags": [], "headlines": []})
    bot._tickers = {"BTC/IDR": {"quoteVolume": 2e9, "bid": price * 0.999, "ask": price * 1.001},
                    "ETH/IDR": {"quoteVolume": 2e9, "bid": price * 0.999, "ask": price * 1.001}}
    return bot


def proposal(pair="BTC/IDR", df=None, price=0.0, votes=2):
    if price <= 0 and df is not None and len(df):
        price = float(df["close"].iloc[-1])
    ai_forecast = {
        "arah": "NAIK", "horizon_jam": 24,
        "target_harga": price * 1.06 if price > 0 else 106.0,
        "invalidasi_harga": price * 0.97 if price > 0 else 97.0,
        "alasan": "uji", "sumber": "scanner_ai",
    }
    return {"pair": pair, "df": df, "price": price, "ai_votes": votes,
            "ai_confidence": 0.7, "ai_reasons": ["tren naik"], "ai_forecast": ai_forecast}


# ---------------------------------------------------------------- validasi keluaran & kuorum
def test_parse_proposals_rejects_pair_outside_universe_and_extra_picks():
    assert parse_proposals('{"pilihan":["BTC/IDR"],"keyakinan":0.5}', ["ETH/IDR"], 2).pairs == []
    ok = parse_proposals(json.dumps({
        "pilihan": ["ETH/IDR"], "keyakinan": 0.5,
        "forecast": {"ETH/IDR": {"arah": "NAIK", "horizon_jam": 24, "target_harga": 105.0,
                                 "invalidasi_harga": 95.0}},
    }), ["ETH/IDR"], 2)
    assert ok.pairs == ["ETH/IDR"] and ok.confidence == 0.5
    too_many = parse_proposals(json.dumps({
        "pilihan": ["ETH/IDR", "BTC/IDR"], "keyakinan": 0.5,
        "forecast": {
            "ETH/IDR": {"arah": "NAIK", "horizon_jam": 24, "target_harga": 105.0, "invalidasi_harga": 95.0},
            "BTC/IDR": {"arah": "NAIK", "horizon_jam": 24, "target_harga": 105.0, "invalidasi_harga": 95.0},
        },
    }), ["ETH/IDR", "BTC/IDR"], 1)
    assert too_many.pairs == []


def test_every_provider_has_propose_candidates():
    for cls in (DeepSeekAnalyst, ClaudeAnalyst, GeminiAnalyst, KimiAnalyst):
        assert callable(getattr(cls, "propose_candidates"))


def test_independent_propose_requires_majority_and_known_pair():
    c = cfg()
    df = synth(260, seed=1)
    uni = universe(["ETH/IDR", "BTC/IDR"], df)
    two_of_three = analyst_with(c, [Prov("a", ["ETH/IDR"]), Prov("b", ["ETH/IDR"]), Prov("c", [])])
    assert [item["pair"] for item in two_of_three.independent_propose(uni, {}, 2)] == ["ETH/IDR"]
    one_of_two = analyst_with(c, [Prov("a", ["ETH/IDR"]), Prov("b", [])])
    assert one_of_two.independent_propose(uni, {}, 2) == []
    unknown = analyst_with(c, [Prov("a", ["SOL/IDR"]), Prov("b", ["SOL/IDR"])])
    assert unknown.independent_propose(uni, {}, 2) == []


def test_independent_propose_respects_config_and_universe_cap():
    c = cfg()
    df = synth(260, seed=2)
    uni = universe(["ETH/IDR", "BTC/IDR"], df)
    c["ai"]["propose"]["scan_universe_max"] = 1
    hidden = analyst_with(c, [Prov("a", ["BTC/IDR"]), Prov("b", ["BTC/IDR"])])
    assert hidden.independent_propose(uni, {}, 2) == []       # BTC tidak ditampilkan ke AI
    c["ai"]["propose"]["enabled"] = False
    shown = analyst_with(c, [Prov("a", ["ETH/IDR"]), Prov("b", ["ETH/IDR"])])
    assert shown.independent_propose(uni, {}, 2) == []


# ---------------------------------------------------------------- rencana & pagar di runner
def test_ai_proposal_becomes_python_trade_plan_with_rr_and_method_support():
    c = cfg()
    c["analysis"]["enabled"] = True
    c["ai"]["propose"]["target_atr"] = 6.0
    df = synth(420, seed=3, drift=0.0015, vol=0.01, hours=4)
    price = float(df["close"].iloc[-1])
    bot = bot_for(c, df, price)
    cand = bot._ai_proposal_candidate(proposal(df=df, price=price), {"BTC/IDR": {"main": df}},
                                      {"BTC/IDR": price}, {"BTC/IDR": 5.0}, {"BTC/IDR": 90.0},
                                      "BTC/IDR", True, "btc_uptrend")

    assert cand is not None and cand["strategy"] == "ai_proposal"
    feat = features.extract(df, c)
    assert cand["signal"].target_1 == pytest.approx(price + 6.0 * feat["atr"])
    assert cand["signal"].stop_price == pytest.approx(price * (1 - cand["signal"].stop_pct))
    assert cand["metrics"]["rr_bersih"] >= c["risk"]["min_rr_entry"]
    assert cand["metrics"]["dukungan_metode"] >= c["analysis"]["min_method_support"]
    assert cand["sample_ok"] is False and cand["stats"] is None


def test_ai_proposal_rejected_when_forecast_missing_or_not_layak_buy():
    c = cfg()
    c["analysis"]["enabled"] = True
    df = synth(420, seed=3, drift=0.0015, vol=0.01, hours=4)
    price = float(df["close"].iloc[-1])
    for bad in (
        {k: v for k, v in proposal(df=df, price=price).items() if k != "ai_forecast"},
        {**proposal(df=df, price=price), "ai_forecast": {
            "arah": "NAIK", "horizon_jam": 24, "target_harga": price * 1.002,
            "invalidasi_harga": price * 0.97, "alasan": "tipis", "sumber": "scanner_ai"}},
        {**proposal(df=df, price=price), "ai_forecast": {
            "arah": "TURUN", "horizon_jam": 24, "target_harga": price * 0.9,
            "invalidasi_harga": price * 1.05, "alasan": "bearish", "sumber": "scanner_ai"}},
    ):
        bot = bot_for(c, df, price)
        assert bot._ai_proposal_candidate(bad, {"BTC/IDR": {"main": df}}, {"BTC/IDR": price},
                                          {"BTC/IDR": 5.0}, {"BTC/IDR": 90.0},
                                          "BTC/IDR", True, "btc_uptrend") is None
        assert any("forecast tidak layak BUY" in message for message in bot.notify.msgs)


def test_ai_proposal_rejected_when_rr_or_method_evidence_fails():
    c = cfg()
    c["analysis"]["enabled"] = True
    df = synth(420, seed=3, drift=0.0015, vol=0.01, hours=4)
    price = float(df["close"].iloc[-1])
    frames, prices = {"BTC/IDR": {"main": df}}, {"BTC/IDR": price}
    rr_fail = bot_for(c, df, price)
    rr_fail.cfg["ai"]["propose"]["target_atr"] = 0.5
    assert rr_fail._ai_proposal_candidate(proposal(df=df, price=price), frames, prices,
                                          {"BTC/IDR": 5.0}, {"BTC/IDR": 90.0},
                                          "BTC/IDR", True, "btc_uptrend") is None

    method_fail = bot_for(c, df, price)
    method_fail.cfg["analysis"]["min_method_support"] = 5
    assert method_fail._ai_proposal_candidate(proposal(df=df, price=price), frames, prices,
                                              {"BTC/IDR": 5.0}, {"BTC/IDR": 90.0},
                                              "BTC/IDR", True, "btc_uptrend") is None


def test_ai_proposal_per_pair_gates_btc_regime_and_ticker():
    c = cfg()
    c["analysis"]["enabled"] = True
    df = synth(420, seed=3, drift=0.0015, vol=0.01, hours=4)
    price = float(df["close"].iloc[-1])
    bot = bot_for(c, df, price)
    frames, prices = {"ETH/IDR": {"main": df}}, {"ETH/IDR": price}
    down = bot._ai_proposal_candidate(proposal(pair="ETH/IDR", df=df, price=price), frames, prices,
                                      {"ETH/IDR": 5.0}, {"ETH/IDR": 90.0},
                                      "BTC/IDR", False, "btc_downtrend")
    assert down is None and any("rezim BTC" in message for message in bot.notify.msgs)

    bot._tickers = {}
    assert bot._ai_proposal_candidate(proposal(df=df, price=price), frames, prices,
                                      {"ETH/IDR": 5.0}, {"ETH/IDR": 90.0},
                                      "BTC/IDR", True, "btc_uptrend") is None


def test_ai_proposal_rejected_when_pair_already_held_or_has_intent():
    c = cfg()
    c["analysis"]["enabled"] = True
    df = synth(420, seed=1, drift=0.0015, vol=0.01, hours=4)
    price = float(df["close"].iloc[-1])
    bot = bot_for(c, df, price)
    bot._intents["BTC/IDR"] = {"deadline": float("inf")}
    assert bot._ai_proposal_candidate(proposal(df=df, price=price), {"BTC/IDR": {"main": df}},
                                      {"BTC/IDR": price}, {}, {}, "BTC/IDR", True, "btc_uptrend") is None


# ---------------------------------------------------------------- sambungan ke siklus v2
class ProposalPanel:
    parliament = object()

    def __init__(self, pairs):
        self.pairs, self.calls, self.proposed_calls, self.ranked = pairs, 0, 0, []

    def independent_propose(self, universe, ctx, max_proposals=2):
        self.proposed_calls += 1
        price = float(universe[0]["df"]["close"].iloc[-1])
        return [proposal(pair=pair, df=universe[0]["df"], price=price)
                for pair in self.pairs[:max_proposals]]

    def select_candidates(self, ranked, ctx):
        self.calls += 1
        self.ranked = [c["pair"] for c in ranked]
        return {c["pair"]: Verdict(False, 0.0, 0.7, "uji", []) for c in ranked}

    def review_positions(self, infos, ctx=None):
        return {}

    def chat(self, *a):
        return "x"


def run_cycle(monkeypatch, role, panel, scan_factory=None):
    c = cfg()
    c["analysis"]["enabled"] = True
    c["ai"]["propose"]["target_atr"] = 6.0
    c["parliament"].update({"enabled": True, "role": role})
    df = synth(420, seed=1, drift=0.0015, vol=0.01, hours=4)
    price = float(df["close"].iloc[-1])
    bot = bot_for(c, df, price)
    bot.analyst = panel
    bot._entries_allowed = lambda *args: True
    result = scan_factory(df, price) if scan_factory else ScanResult()
    monkeypatch.setattr("botkripto.runner.scanner_mod.scan", lambda *a, **k: result)
    now = (df.index[-1] + pd.Timedelta(hours=4)).timestamp() + 60
    bot._step_v2({"BTC/IDR": price}, ["BTC/IDR"], now, "2026-01-01")
    return panel, bot


def scanned_candidate(df, price, pair="BTC/IDR"):
    stop_pct = 0.02
    signal = StrategySignal("tren", "buy", price, price * (1 - stop_pct), stop_pct, 0.02,
                            price * 1.06, "uji", {"close": price}, "tren_naik")
    return {"pair": pair, "df": df, "price": price, "signal": signal, "strategy": "tren",
            "metrics": {"score": 70}, "sample_ok": False}


def test_ai_proposals_fill_unused_slots_only_when_parliament_leads(monkeypatch):
    panel, bot = run_cycle(monkeypatch, "lead", ProposalPanel(["BTC/IDR"]))
    assert panel.calls == 1 and panel.ranked == ["BTC/IDR"]
    # Bot A adalah pembanding aturan tetap; usulan AI tidak boleh masuk ke kurva A.
    assert "BTC/IDR" not in bot.shadow.book_a.positions


def test_ai_proposals_ignored_when_role_is_not_lead(monkeypatch):
    panel, _ = run_cycle(monkeypatch, "off", ProposalPanel(["BTC/IDR"]))
    assert panel.calls == 0 and panel.ranked == []


def test_ai_proposals_not_called_when_scanner_fills_slots(monkeypatch):
    def two_candidates(df, price):
        return ScanResult(candidates=[scanned_candidate(df, price),
                                      scanned_candidate(df, price, "ETH/IDR")])

    panel, _ = run_cycle(monkeypatch, "lead", ProposalPanel(["BTC/IDR"]), scan_factory=two_candidates)
    assert panel.proposed_calls == 0          # slot penuh: AI tidak dipanggil sama sekali
    assert panel.calls == 1 and len(panel.ranked) == 2
