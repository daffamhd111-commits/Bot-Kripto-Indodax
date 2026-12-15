"""Uji operasi enterprise: migrasi SQLite, validasi config, lingkungan, backup/restore, dan health."""
import copy
import json
import sqlite3
import time
from pathlib import Path

import pytest
import yaml

from botkripto import observability, operations, security
from botkripto import cli
from botkripto.config_validation import (ConfigError, apply_env_overlay, deep_merge, resolve_env,
                                         validate_config)
from botkripto.health import health_check
from botkripto.store import SCHEMA_VERSION, Store
from helpers import cfg as base_cfg

ROOT = Path(__file__).parents[1]


def repo_cfg():
    return yaml.safe_load((ROOT / "config" / "bot.yaml").read_text(encoding="utf-8"))


# ------------------------------------------------------------------ konfigurasi & lingkungan
def test_repo_config_is_valid_and_unknown_keys_can_be_strict():
    report = validate_config(repo_cfg(), None)
    assert report["ok"], report["errors"]
    assert report["warnings"]                              # garis HALT dilaporkan, bukan disembunyikan
    bad = repo_cfg()
    bad["nilai_typo"] = 1
    assert validate_config(bad)["ok"]                      # default: peringatan
    assert not validate_config(bad, strict_keys=True)["ok"]


def test_config_rejects_unsafe_risk_invariants():
    bad = repo_cfg()
    bad["risk"]["max_total_loss_idr"] = 0
    bad["risk"]["risk_per_trade_idr"] = 99_999_999
    report = validate_config(bad)
    assert not report["ok"]
    text = " ".join(report["errors"])
    assert "max_total_loss_idr" in text and "risk_per_trade_idr" in text


def test_env_overlay_requires_known_env_and_only_replaces_leaves():
    with pytest.raises(ConfigError):
        resolve_env("staging")
    base = {"mode": "select", "risk": {"max_total_loss_idr": 50000}, "telegram": {"allow_live_switch": False}}
    merged = deep_merge(base, {"mode": "paper", "risk": {"max_total_loss_idr": 40000}})
    assert merged["mode"] == "paper" and merged["risk"]["max_total_loss_idr"] == 40000
    assert merged["telegram"]["allow_live_switch"] is False


def test_repo_env_overlays_keep_paper_defaults_and_never_enable_live():
    for env in ("dev", "test", "production"):
        overlay = yaml.safe_load((ROOT / "config" / "env" / f"{env}.yaml").read_text(encoding="utf-8"))
        assert overlay["mode"] == "paper"
        assert overlay["telegram"]["allow_live_switch"] is False


# ------------------------------------------------------------------ migrasi SQLite
def test_store_schema_is_versioned_idempotent_and_preserves_legacy_data(tmp_path):
    path = tmp_path / "db.sqlite"
    store = Store(str(path))
    assert store.schema_version() == SCHEMA_VERSION
    assert store.migrate() == SCHEMA_VERSION
    store.set("uji", {"nilai": 1})
    store.db.close()

    legacy = tmp_path / "legacy.sqlite"
    conn = sqlite3.connect(legacy)
    conn.executescript(
        """
        CREATE TABLE kv(key TEXT PRIMARY KEY, value TEXT);
        CREATE TABLE positions(pair TEXT PRIMARY KEY, qty REAL, entry_price REAL,
            stop_price REAL, cost_idr REAL, ts REAL);
        CREATE TABLE trades(id INTEGER PRIMARY KEY AUTOINCREMENT, ts REAL, day TEXT,
            pair TEXT, side TEXT, price REAL, qty REAL, fee_idr REAL, pnl_idr REAL, reason TEXT);
        CREATE TABLE decisions(id INTEGER PRIMARY KEY AUTOINCREMENT, ts REAL, pair TEXT, kind TEXT, payload TEXT);
        INSERT INTO kv(key, value) VALUES('lama', '{"ok": true}');
        """
    )
    conn.commit()
    conn.close()

    reopened = Store(str(legacy))
    assert reopened.schema_version() == SCHEMA_VERSION
    assert reopened.get("lama") == {"ok": True}
    reopened.db.close()


# ------------------------------------------------------------------ backup, restore, retensi
def test_restore_roundtrip_and_decision_retention_does_not_touch_trades(tmp_path):
    source, backup, target = tmp_path / "bot.db", tmp_path / "backup.db", tmp_path / "restored.db"
    store = Store(str(source))
    store.set("uji", "aman")
    now = time.time()
    store.db.execute("INSERT INTO decisions(ts,pair,kind,payload) VALUES(?,?,?,?)",
                     (now - 10 * 86400, "BTC/IDR", "lama", "{}"))
    store.db.execute("INSERT INTO decisions(ts,pair,kind,payload) VALUES(?,?,?,?)",
                     (now, "BTC/IDR", "baru", "{}"))
    store.add_trade(now - 10 * 86400, "2026-01-01", "BTC/IDR", "sell", 1000.0, 1.0, 1.0, 5.0, "uji")
    store.db.commit()
    store.db.close()

    assert operations.backup_database(str(source), str(backup))["ok"]
    restored = operations.restore_database(str(backup), str(target))
    assert restored["ok"]
    target_store = Store(str(target))
    assert target_store.get("uji") == "aman"
    target_store.db.close()
    with pytest.raises(FileExistsError):
        operations.restore_database(str(backup), str(target))
    assert operations.restore_database(str(backup), str(target), overwrite=True)["ok"]

    dry = operations.prune_decisions(str(source), 7, now=now, dry_run=True)
    assert dry["deleted"] == 1
    live = operations.prune_decisions(str(source), 7, now=now)
    assert live["deleted"] == 1
    check = Store(str(source))
    assert len(check.decisions("lama")) == 0 and len(check.decisions("baru")) == 1
    assert len(check.trades()) == 1                      # data keuangan tidak dihapus
    check.db.close()


# ------------------------------------------------------------------ observability
def test_observability_redacts_secrets_and_keeps_correlation_id(capsys):
    observability.METRICS.reset()
    with observability.correlation_scope("uji-123"):
        observability.structured_log("contoh", api_key="sk-ant-rahasia-panjang-123456",
                                     nested={"token": "abc"}, jumlah=3)
    line = [row for row in capsys.readouterr().err.splitlines() if row.startswith("{")][-1]
    record = json.loads(line)
    assert record["correlation_id"] == "uji-123"
    assert record["api_key"] == "[redacted]"
    assert record["nested"]["token"] == "[redacted]"
    assert record["jumlah"] == 3

    observability.record_risk(-10_000.0, 40_000.0, 1, 250_000.0)
    observability.record_ai(proposals=2, selected=1)
    snapshot = observability.METRICS.snapshot()
    assert snapshot["gauges"]["risk.used_pct"] == 25.0
    assert snapshot["counters"]["ai.proposals"] == 2


def test_repository_text_has_no_key_shaped_secret():
    files = []
    for folder in ("src", "config", "scripts", "docs", ".github"):
        files += [p for p in (ROOT / folder).rglob("*") if p.is_file() and p.suffix in
                  {".py", ".yaml", ".yml", ".md", ".ps1", ".toml"}]
    for path in files:
        text = path.read_text(encoding="utf-8", errors="replace")
        assert security.redact_keys(text) == text, f"pola kunci terdeteksi di {path}"


# ------------------------------------------------------------------ health
def _heartbeat(path: Path, ts: float, halted: bool = False):
    path.write_text(json.dumps({"ts": ts, "loops": 1, "mode": "paper", "halted": halted, "positions": 0}),
                    encoding="utf-8")


def test_health_check_reports_ok_degraded_and_unhealthy(tmp_path, monkeypatch):
    monkeypatch.delenv("BOT_ENV", raising=False)
    c = base_cfg()
    db, hb = tmp_path / "bot.db", tmp_path / "heartbeat.json"
    c["paths"]["db"], c["heartbeat_path"] = str(db), str(hb)
    store = Store(str(db))
    now = 1_800_000_000.0
    _heartbeat(hb, now)

    assert health_check(c, now)["status"] == "ok"
    _heartbeat(hb, now - 3600)
    assert health_check(c, now)["status"] == "degraded"
    _heartbeat(hb, now)
    store.halt("uji")
    assert health_check(c, now)["status"] == "degraded"

    broken = copy.deepcopy(c)
    broken["risk"]["max_total_loss_idr"] = 0
    assert health_check(broken, now)["status"] == "unhealthy"
    hb.unlink()
    assert health_check(c, now, require_heartbeat=True)["status"] == "unhealthy"
    store.db.close()


def test_cli_validate_config_health_and_prune(monkeypatch, capsys, tmp_path):
    monkeypatch.delenv("BOT_ENV", raising=False)
    c = base_cfg()
    c["paths"]["db"], c["heartbeat_path"] = str(tmp_path / "bot.db"), str(tmp_path / "hb.json")
    store = Store(c["paths"]["db"])
    _heartbeat(Path(c["heartbeat_path"]), time.time())
    monkeypatch.setattr(cli.cfgmod, "load", lambda *_: c)

    with pytest.raises(SystemExit) as exc:
        cli.main(["validate-config"])
    assert exc.value.code == 0
    assert json.loads(capsys.readouterr().out)["ok"]
    cli.main(["health"])
    assert json.loads(capsys.readouterr().out)["status"] == "ok"
    cli.main(["prune-logs", "--days", "30", "--dry-run"])
    assert json.loads(capsys.readouterr().out)["dry_run"] is True

    c["risk"]["max_total_loss_idr"] = 0
    with pytest.raises(SystemExit) as exc:
        cli.main(["health"])
    assert exc.value.code == 1
    store.db.close()


def test_cli_env_flag_is_authoritative_for_validation(monkeypatch, capsys):
    monkeypatch.delenv("BOT_ENV", raising=False)
    c = base_cfg()                                    # entry_engine legacy, ai.required default repo
    monkeypatch.setattr(cli.cfgmod, "load", lambda *_: c)
    with pytest.raises(SystemExit) as exc:
        cli.main(["--env", "production", "validate-config"])
    assert exc.value.code == 1                        # aturan produksi benar-benar diterapkan
    report = json.loads(capsys.readouterr().out)
    assert report["env"] == "production" and not report["ok"]
    assert any("entry_engine" in e for e in report["errors"])
