"""stress (sizing asli), feasibility, watchdog, deadman, kalibrasi/laporan/ruin lewat CSV+DB, dan CLI."""
import json
import time

import pytest

from botkripto import cli, cli_tools, deadman, feasibility, operations, stress, watchdog
from botkripto.store import Store
from helpers import cfg, synth


def conf(tmp_path=None, **risk):
    c = cfg()
    c["capital_idr"] = 1_000_000
    c["risk"].update(risk)
    if tmp_path is not None:
        c["paths"] = {**c.get("paths", {}), "db": str(tmp_path / "bot.db")}
    return c


# ------------------------------------------------------------------ stress
def test_stress_uses_real_sizing_and_gap_cap_keeps_20pct_gap_within_hard_stop():
    res = stress.run(conf())
    rows = {r["skenario"]: r for r in res["skenario"]}
    hard = conf()["risk"]["max_total_loss_idr"] * conf()["risk"]["hard_stop_buffer"]
    assert rows["gap -10% melewati stop"]["lolos"] and rows["gap -20% melewati stop"]["rugi_idr"] <= hard + 1
    assert res["posisi"] >= 1 and res["eksposur_idr"] > 0


def test_stress_reports_violation_honestly_for_gap_beyond_tolerance():
    res = stress.run(conf())
    bad = [r for r in res["skenario"] if not r["lolos"]]
    assert [r["skenario"] for r in bad] == ["gap -30% melewati stop"] and "agar lolos" in bad[0]["catatan"]
    assert res["pelanggaran"]


def test_without_gap_cap_the_same_gap_breaks_the_absolute_limit():
    """Bukti bahwa batas gap memang bekerja: tanpa dia gap -20% melewati Rp50.000."""
    res = stress.run(conf(gap_tolerance_pct=0))
    gap20 = next(r for r in res["skenario"] if r["skenario"].startswith("gap -20%"))
    assert gap20["rugi_idr"] > conf()["risk"]["max_total_loss_idr"] and not gap20["lolos"]


def test_aggressive_profiles_cannot_exceed_gap_budget_in_aggregate():
    out = stress.run_all_profiles(conf())
    assert set(out) == {"konservatif", "agresif", "sangat_agresif"}
    for result in out.values():
        gap20 = next(r for r in result["skenario"] if r["skenario"].startswith("gap -20%"))
        assert gap20["rugi_idr"] <= 40_000 + 1                      # total eksposur semua posisi ikut dibatasi


def test_stress_no_entry_when_capital_too_small():
    c = conf()
    c["capital_idr"] = 10_000
    assert stress.run(c)["skenario"] == []


def test_stress_text_marks_violations():
    assert "PELANGGARAN" in stress.format_text(stress.run(conf())) and "LOLOS" in stress.format_text(stress.run(conf()))


# ------------------------------------------------------------------ feasibility
def test_check_modal_flags_cost_drag_and_target_requirement():
    res = feasibility.check_modal(conf())
    row = next(r for r in res["baris"] if r["stop_pct"] == 2.0)
    assert res["biaya_putaran_pct"] > 0.8 and row["target_minimum_pct"] > 6 and row["penuh_di_atas_min_order"]
    assert any("memakan banyak edge" in n for n in res["catatan"])
    # Peringatan harus jujur: fee resmi 0,20% (config 0,30% konservatif) dan minimum order resmi Rp10.000.
    assert "0,20%" in res["peringatan"] and "Rp10.000" in res["peringatan"]
    assert "BELUM diverifikasi" in res["peringatan"]


def test_check_modal_warns_when_sizes_fall_below_min_order():
    res = feasibility.check_modal(conf(min_order_idr=500_000))
    assert not any(r["penuh_di_atas_min_order"] for r in res["baris"])
    assert any("gap" in n.lower() or "minimum order" in n.lower() for n in res["catatan"])


# ------------------------------------------------------------------ watchdog
def write_hb(path, ts, halted=False):
    path.write_text(json.dumps({"ts": ts, "loops": 1, "mode": "paper", "halted": halted, "positions": 0}), encoding="utf-8")


def test_check_heartbeat_states(tmp_path):
    hb = tmp_path / "hb.json"
    assert watchdog.check_heartbeat(str(hb), 1000)["state"] == "missing"
    write_hb(hb, 900)
    assert watchdog.check_heartbeat(str(hb), 1000, 300)["state"] == "ok"
    assert watchdog.check_heartbeat(str(hb), 2000, 300)["state"] == "stale"
    write_hb(hb, 990, halted=True)
    assert watchdog.check_heartbeat(str(hb), 1000)["state"] == "halted"
    hb.write_text("bukan json")
    assert watchdog.check_heartbeat(str(hb), 1000)["state"] == "unreadable"


class N:
    def __init__(self):
        self.msgs = []

    def send(self, t):
        self.msgs.append(t)


def test_watchdog_alerts_only_on_state_change_and_reports_recovery(tmp_path):
    hb, n = tmp_path / "hb.json", N()
    now = {"t": 1000.0}
    steps = iter(range(6))

    def sleep(_):
        i = next(steps)
        if i == 1:
            now["t"] = 5000.0                        # bot berhenti: detak basi
        if i == 3:
            write_hb(hb, now["t"])                   # bot pulih
        if i == 4:
            raise StopIteration

    write_hb(hb, 1000.0)
    with pytest.raises(StopIteration):
        watchdog.run(str(hb), n, max_age_seconds=300, clock=lambda: now["t"], sleep=sleep)
    assert len(n.msgs) == 2 and "tidak ada detak" in n.msgs[0] and "pulih" in n.msgs[1]   # tidak spam tiap putaran


def test_watchdog_once_returns_message_for_missing_file(tmp_path):
    n = N()
    sent = watchdog.run(str(tmp_path / "tidak-ada.json"), n, once=True)
    assert len(sent) == 1 and "tidak ada" in sent[0]


# ------------------------------------------------------------------ backup SQLite
def test_database_backup_is_consistent_verified_and_never_overwrites(tmp_path):
    source, destination = tmp_path / "source.db", tmp_path / "backup.db"
    store = Store(str(source))
    store.set("uji", {"nilai": 1})

    before = operations.verify_database(str(source))
    result = operations.backup_database(str(source), str(destination))

    assert before["ok"] and result["ok"]
    assert Store(str(destination)).get("uji") == {"nilai": 1}
    with pytest.raises(FileExistsError):
        operations.backup_database(str(source), str(destination))
    with pytest.raises(ValueError):
        operations.backup_database(str(source), str(source))


# ------------------------------------------------------------------ deadman
class Resp:
    status_code = 200


def test_deadman_signs_with_sha512_and_key_header_and_respects_rate_limit():
    import hashlib
    import hmac
    calls, t = [], {"v": 1000.0}
    d = deadman.DeadmanSwitch("KUNCI-V1", "RAHASIA", post=lambda u, data, headers, timeout: calls.append((u, data, headers)) or Resp(),
                              clock=lambda: t["v"], countdown_ms=60000)
    assert d.heartbeat(["BTC/IDR", "ETH/IDR"])
    url, body, headers = calls[0]
    assert url == "https://indodax.com/tapi/countdownCancelAll" and headers["Key"] == "KUNCI-V1"
    assert headers["Sign"] == hmac.new(b"RAHASIA", body.encode(), hashlib.sha512).hexdigest()
    assert "pair=btc_idr%2Ceth_idr" in body and "countdownTime=60000" in body
    assert d.heartbeat(["BTC/IDR"]) is False                    # terlalu rapat: dilewati
    t["v"] += 2
    assert d.heartbeat(["BTC/IDR"]) is True and len(calls) == 2
    assert d.disarm(["BTC/IDR"]) and "countdownTime=0" in calls[-1][1]


def test_deadman_never_raises_and_redacts(capsys):
    def boom(*a):
        raise ConnectionError("gagal gsk_abcdef1234567890abcdef")

    d = deadman.DeadmanSwitch("k", "s", post=boom, clock=lambda: 1.0)
    assert d.heartbeat(["BTC/IDR"]) is False and "gsk_" not in capsys.readouterr().out
    assert d.heartbeat([]) is False


def test_deadman_requires_v1_credentials():
    with pytest.raises(ValueError, match="kunci V1"):
        deadman.DeadmanSwitch("", "")


# ------------------------------------------------------------------ kalibrasi, pemindai, laporan, ruin lewat CSV + DB
def csv_for(tmp_path, name, **kw):
    df = synth(**{"n": 5000, "hours": 1, "seed": 5, "drift": 0.0003, "vol": 0.01, **kw})
    df.index.name = "ts"
    path = tmp_path / name
    df.to_csv(path)
    return str(path)


def test_calibrate_saves_per_strategy_stats_and_scanner_can_read_them(tmp_path):
    c = conf(tmp_path)
    out = cli_tools.calibrate(c, [csv_for(tmp_path, "BTCIDR.csv"), csv_for(tmp_path, "ETHIDR.csv", seed=6)], csv_for(tmp_path, "BTCIDR.csv"))
    assert out["pooled"]["n"] >= 0 and any("TANPA AI" in w for w in out["peringatan"])
    assert "diagnostik_volatilitas_momentum" in out
    assert any("tidak mengubah keputusan entry" in w for w in out["peringatan"])
    assert {p["pair"] for p in out["per_pair"]} == {"BTC/IDR", "ETH/IDR"}
    assert all("diagnostik_volatilitas_momentum" in p for p in out["per_pair"])
    assert Store(c["paths"]["db"]).get("bt_stats") == out["per_strategi"]


def test_scan_report_explains_rejections(tmp_path):
    out = cli_tools.scan_report(conf(tmp_path), [csv_for(tmp_path, "BTCIDR.csv"), csv_for(tmp_path, "XRPIDR.csv", seed=8)])
    assert "ditolak" in out["ringkasan"] and isinstance(out["kandidat"], list) and out["penolakan"]


def test_report_combines_shadow_journal_veto_and_live_gate(tmp_path):
    c = conf(tmp_path)
    store = Store(c["paths"]["db"])
    coverage = {"ts": 1.0, "requested": ["BTC/IDR"], "ready": {},
                "skipped": {"BTC/IDR": {"kind": "no_data", "reason": "hanya 162 candle 4j (< 202)"}},
                "failed": {}}
    store.set("data_scan_summary", coverage)
    for i in range(3):
        store.log("BTC/IDR", "journal", {"ts": i, "strategy": "tren", "pnl_idr": 1000.0 * (1 if i else -1), "fee_idr": 0, "reason": "x", "ret_pct": 1.0, "r": 1})
    out = cli_tools.report(c)
    assert out["jurnal_per_strategi"]["tren"]["n"] == 3 and out["keputusan_live"]["approved"] is False
    assert out["keputusan_live"]["mode_recommended"] == "aturan_tetap" and "Tidak ada jaminan" in " ".join(out["catatan"])
    assert out["cakupan_data_terakhir"] == coverage


def test_ruin_report_falls_back_to_shadow_and_flags_weak_sample(tmp_path):
    out = cli_tools.ruin_report(conf(tmp_path))
    assert out["sumber"].startswith("bot bayangan") and out["simulasi"]["weak_sample"] and out["profil_disarankan"] == "konservatif"


# ------------------------------------------------------------------ CLI
def test_cli_commands_run_end_to_end(tmp_path, capsys, monkeypatch):
    cfg_file = tmp_path / "bot.yaml"
    import yaml
    c = cfg()
    c["paths"] = {**c.get("paths", {}), "db": str(tmp_path / "bot.db")}
    c["heartbeat_path"] = str(tmp_path / "hb.json")
    cfg_file.write_text(yaml.safe_dump(c), encoding="utf-8")
    monkeypatch.setattr(cli.cfgmod, "load_env", lambda *a, **k: None)
    cli.main(["--config", str(cfg_file), "check-modal"])
    assert "Modal Rp" in capsys.readouterr().out
    cli.main(["--config", str(cfg_file), "stress", "--stop-pct", "3"])
    assert "gap -20%" in capsys.readouterr().out
    with pytest.raises(SystemExit) as exc:
        cli.main(["--config", str(cfg_file), "stress", "--strict"])
    assert exc.value.code == 1                                         # gap -30% = pelanggaran tercatat
    cli.main(["--config", str(cfg_file), "ruin"])
    assert "profil_disarankan" in capsys.readouterr().out
    cli.main(["--config", str(cfg_file), "report"])
    assert "keputusan_live" in capsys.readouterr().out
    with pytest.raises(SystemExit) as exc:
        cli.main(["--config", str(cfg_file), "watchdog", "--once"])
    assert exc.value.code == 2                                         # berkas detak belum ada
    capsys.readouterr()
    cli.main(["--config", str(cfg_file), "backup-db", "--out", str(tmp_path / "backup.db")])
    assert json.loads(capsys.readouterr().out)["ok"]
    with pytest.raises(SystemExit) as exc:
        cli.main(["--config", str(cfg_file), "verify-db"])
    assert exc.value.code == 0 and json.loads(capsys.readouterr().out)["ok"]


def test_telegram_live_requires_config_and_explicit_cli_opt_in(monkeypatch):
    seen = []

    class BotStub:
        def run_forever(self):
            return None

    config = {"mode": "paper", "telegram": {"allow_live_switch": False}}
    monkeypatch.setattr(cli.cfgmod, "load", lambda *_: config)
    monkeypatch.setattr(cli, "build_bot",
                        lambda cfg, live, allow_telegram_live=False, i_understand=False, mode_selection_pending=False: (seen.append(allow_telegram_live) or BotStub()))

    cli.main(["run", "--allow-telegram-live"])
    assert seen[-1] is False

    config["telegram"]["allow_live_switch"] = True
    cli.main(["run"])
    assert seen[-1] is False

    cli.main(["run", "--allow-telegram-live"])
    assert seen[-1] is True

    cli.main(["run", "--allow-telegram-live", "--no-telegram-live"])
    assert seen[-1] is False


# ------------------------------------------------------------------ kill switch & gerbang live
def test_kill_switch_file_halts_and_flattens_open_positions(tmp_path):
    from botkripto.broker import PaperBroker
    from botkripto.risk import RiskManager
    from botkripto.runner import Bot
    from botkripto.store import Position

    class M:
        def last_price(self, pair): return 100.0
        def candles(self, pair): raise RuntimeError("tidak dipakai")

    class Nf:
        enabled = False
        msgs = []
        def send(self, t): self.msgs.append(t)
        def poll_messages(self, *a, **k): return []

    c = conf()
    c["kill_path"] = str(tmp_path / "KILL")
    store, nf = Store(), Nf()
    bot = Bot(c, store, M(), PaperBroker(c), RiskManager(c, store), object(), nf, lambda: {})
    store.open_position(Position("BTC/IDR", 1.0, 100.0, 95.0, 100.0, 0))
    bot.step()
    assert not store.halted() and store.positions()                     # tanpa berkas: berjalan normal
    (tmp_path / "KILL").write_text("")
    bot.step()
    assert store.halted() and "kill switch" in store.halted() and store.positions() == []
    assert any("HALT" in m for m in nf.msgs)


def test_live_gate_requires_evidence_and_locked_limits(tmp_path):
    from botkripto import live_gate
    c = conf(tmp_path)
    store = Store(c["paths"]["db"])
    rows = {r["syarat"].split(" (")[0]: r["lulus"] for r in live_gate.evaluate(c, store)}
    assert rows["profil konservatif untuk live pertama"] and not any(
        v for k, v in rows.items() if k.startswith("jumlah trade") or k.startswith("ekspektasi") or k.startswith("hasil bersih"))
    for i in range(40):
        win = i % 5 < 3
        store.log("BTC/IDR", "journal", {"ts": i, "strategy": "tren", "pnl_idr": 3000.0 if win else -2000.0, "fee_idr": 0,
                                         "reason": "x", "ret_pct": 3.0 if win else -2.0, "r": 1})
    ok = {r["syarat"].split(" (")[0]: r["lulus"] for r in live_gate.evaluate(c, store)}
    assert all(v for k, v in ok.items() if k.startswith(("jumlah trade", "ekspektasi", "hasil bersih")))
    c["risk"]["max_total_loss_idr"] = 100000                               # melonggarkan batas terkunci = GAGAL
    assert not [r for r in live_gate.evaluate(c, store) if r["syarat"].startswith("batas rugi")][0]["lulus"]
