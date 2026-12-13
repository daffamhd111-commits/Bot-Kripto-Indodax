from botkripto import guard
from botkripto.risk import RiskManager
from botkripto.signals import Signal
from botkripto.store import Store, Position
from helpers import cfg


def sig(stop_pct=0.03, atr_pct=0.02, price=1_000_000_000):
    return Signal("buy", price, price * (1 - stop_pct), stop_pct, atr_pct, "t", {})


def mk():
    c = cfg()
    s = Store()
    return c, s, RiskManager(c, s)


def test_loss_at_stop_never_exceeds_risk_budget():
    c, s, r = mk()
    d = r.size_entry(sig(), r.free_cash(), 0, 0.0, "2026-01-01", 1_000_000_000, 0.1)
    assert d.approved
    # rugi saat stop = jumlah * (stop + biaya putaran) <= risk_per_trade
    loss = d.idr_amount * (0.03 + r.cost["roundtrip"])
    assert loss <= c["risk"]["risk_per_trade_idr"] + 1e-6


def test_total_loss_cap_halts_before_50k():
    c, s, r = mk()
    s.add_trade(1, "d1", "BTC/IDR", "sell", 1, 1, 0, -39_000)
    assert r.check_loss_limits(0.0, "d1")[0] is None or r.check_loss_limits(0.0, "d1")[0] == "pause"
    s.add_trade(2, "d2", "BTC/IDR", "sell", 1, 1, 0, -1_500)
    assert r.check_loss_limits(0.0, "d3")[0] == "halt"  # -40.500 <= -40.000
    assert r.hard_limit_idr() < c["risk"]["max_total_loss_idr"]


def test_unrealized_counts_toward_cap():
    c, s, r = mk()
    s.open_position(Position("BTC/IDR", 0.001, 1_000_000_000, 970_000_000, 1_000_000, 0))
    unreal = r.unrealized({"BTC/IDR": 900_000_000})
    assert unreal < -100_000 + 1  # turun 10% -> rugi besar, lebih dari batas
    assert r.check_loss_limits(-45_000, "d")[0] == "halt"


def test_budget_shrinks_as_losses_accumulate():
    c, s, r = mk()
    s.add_trade(1, "d1", "BTC/IDR", "sell", 1, 1, 0, -35_000)
    d = r.size_entry(sig(), r.free_cash(), 0, 0.0, "d2", 1_000_000_000, 0.1)
    # sisa anggaran 40.000-35.000 = 5.000 -> ukuran kecil, kemungkinan di bawah minimum order
    assert not d.approved or d.idr_amount * (0.03 + r.cost["roundtrip"]) <= 5_000 + 1e-6


def test_rejections():
    c, s, r = mk()
    args = dict(capital_idr_free=r.free_cash(), n_open=0, unrealized=0.0, day="d", ticker_price=1_000_000_000,
                data_age_hours=0.1)
    assert not r.size_entry(sig(), **args, hard_flags=["hack"]).approved
    assert not r.size_entry(sig(), **{**args, "n_open": 3}).approved
    assert not r.size_entry(sig(), **{**args, "data_age_hours": 99}).approved
    assert not r.size_entry(sig(), **{**args, "ticker_price": 1_050_000_000}).approved
    assert not r.size_entry(sig(atr_pct=0.001), **args).approved       # gerak terlalu kecil vs biaya
    assert not r.size_entry(sig(), **args, ai_mult=1.5).approved       # AI tidak boleh memperbesar
    assert not r.size_entry(Signal("hold"), **args).approved
    s.halt("tes")
    assert not r.size_entry(sig(), **args).approved


def test_conservative_profile_allows_three_positions_and_blocks_fourth():
    c, s, r = mk()
    guard.apply_profile(c)
    args = dict(capital_idr_free=r.free_cash(), unrealized=0.0, day="d", ticker_price=1_000_000_000,
                data_age_hours=0.1)

    assert c["risk"]["max_open_positions"] == 3
    for i in range(3):
        decision = r.size_entry(sig(), capital_idr_free=r.free_cash(), n_open=len(s.positions()),
                                unrealized=0.0, day="d", ticker_price=1_000_000_000, data_age_hours=0.1)
        assert decision.approved
        s.open_position(Position(f"P{i}/IDR", decision.idr_amount / 100.0, 100.0, 97.0, decision.idr_amount, 0))
        total_exposure = sum(p.cost_idr for p in s.positions())
        worst_gap_loss = total_exposure * (
            c["risk"]["gap_tolerance_pct"] / 100 + r.cost["roundtrip"]
        )
        assert worst_gap_loss <= r.hard_limit_idr() + 1e-6

    blocked = r.size_entry(sig(), n_open=3, **args)
    assert not blocked.approved and blocked.reason == "batas posisi terbuka"


def test_stress_fills_three_positions_with_gap_loss_within_hard_limit():
    from botkripto import stress

    c, _, r = mk()
    guard.apply_profile(c)
    result = stress.run(c)
    gap_case = next(row for row in result["skenario"] if row["skenario"] == "gap -20% melewati stop")

    assert result["posisi"] == 3
    assert gap_case["lolos"] and gap_case["rugi_idr"] <= r.hard_limit_idr()


def test_pause_and_disabled():
    c, s, r = mk()
    args = dict(capital_idr_free=r.free_cash(), n_open=0, unrealized=0.0, day="d", ticker_price=1_000_000_000,
                data_age_hours=0.1)
    s.pause_day("d")
    assert not r.size_entry(sig(), **args).approved
    s.reset_halt()
    s.set("entries_disabled", True)
    assert not r.size_entry(sig(), **args).approved


def test_daily_loss_pause():
    c, s, r = mk()
    s.add_trade(1, "d1", "BTC/IDR", "sell", 1, 1, 0, -20_500)
    assert r.check_loss_limits(0.0, "d1")[0] == "pause"
