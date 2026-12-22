import argparse
import json
import sys
from . import config as cfgmod


def build_live_broker(cfg):
    from .broker import IndodaxBroker, IndodaxV2Broker
    ver = str((cfg.get("indodax") or {}).get("api_version") or "v1").strip().lower()
    if ver == "v1":
        return IndodaxBroker(cfg)
    if ver == "v2":
        return IndodaxV2Broker(cfg)
    raise RuntimeError(f"indodax.api_version tidak dikenal: {ver!r} (harus v1 atau v2)")


def build_bot(cfg, live: bool, allow_telegram_live=False, i_understand=False, mode_selection_pending=False,
              env=None):
    from .config_validation import resolve_env, validate_config
    report = validate_config(cfg, resolve_env() if env is None else env)
    if not report["ok"]:
        raise SystemExit("Konfigurasi tidak valid: " + "; ".join(report["errors"]))
    for warning in report["warnings"]:
        print(f"[konfigurasi] {warning}", file=sys.stderr)
    from .store import Store
    from .data import IndodaxMarket, Pacer
    from .broker import PaperBroker
    from .risk import RiskManager
    from .ai import Analyst
    from .notify import Notifier
    from .context import gather
    store = Store(cfg["paths"]["db"])
    broker = build_live_broker(cfg) if live else PaperBroker(cfg)
    if live:
        try:
            cfg["capital_idr"] = broker.quote_balance()
        except Exception as exc:
            raise SystemExit(f"Gagal membaca saldo IDR Indodax saat startup live: {type(exc).__name__}") from exc
    from .runner import Bot
    ttl = cfg.get("chat_market", {}).get("context_cache_seconds", 300)
    pacer = Pacer()      # satu anggaran request: trading + chat tidak boleh menggandakan laju 180/menit
    return Bot(cfg, store, IndodaxMarket(cfg, pacer=pacer), broker, RiskManager(cfg, store), Analyst(cfg),
               Notifier(),
               lambda: gather(cfg), live_broker_factory=lambda: build_live_broker(cfg),
               allow_telegram_live=allow_telegram_live,
               i_understand=i_understand,
               mode_selection_pending=mode_selection_pending,
               chat_market=IndodaxMarket(cfg, pacer=pacer), chat_ctx_fn=lambda: gather(cfg, ttl=ttl),
               chat_async=True, panel_async=True, paper_broker_factory=lambda: PaperBroker(cfg))


def build_chat(cfg):
    from .data import IndodaxMarket
    from .ai import Analyst
    from .notify import Notifier
    from .context import gather
    from .chat import TelegramChat
    notifier = Notifier()
    if not notifier.enabled:
        sys.exit("Isi TELEGRAM_BOT_TOKEN dan TELEGRAM_CHAT_ID di .env untuk mode chat.")
    ttl = cfg.get("chat_market", {}).get("context_cache_seconds", 300)
    return TelegramChat(cfg, IndodaxMarket(cfg), Analyst(cfg), notifier, lambda: gather(cfg, ttl=ttl))


def _check_ai(cfg, a) -> int:
    from .ai import Analyst
    analyst = Analyst(cfg)
    parliament = analyst.parliament
    if parliament is None:
        rows = analyst.diagnose()
        for r in rows:
            print(f"[{'OK ' if r['ok'] else 'GAGAL'}] {r['provider']:<9} {r['seconds']:>5}s  {r['detail']}")
        return 0 if rows and all(r["ok"] for r in rows) else 1

    print("== Probe provider (paralel) ==")
    rows = parliament.probe()
    for r in rows:
        if r["ok"]:
            via = f" via {r['route']}" if r.get("route") and r["route"] != r["provider"] else ""
            print(f"[OK   ] {r['provider']:<9} {r['seconds']:>5}s  model={r['model']} vendor={r['vendor']}{via}")
            if r.get("fallback"):
                print(f"          jalur cadangan yang gagal: {r['fallback']}")
        else:
            print(f"[GAGAL] {r['provider']:<9} {r['seconds']:>5}s  [{r['kind']}] {r['detail']}")
    deepseek = parliament.providers.get("deepseek")
    if deepseek is not None and any(r["provider"] == "deepseek" and not r["ok"] for r in rows):
        try:
            for item in deepseek._router().preflight():
                print(f"          jaringan {item['route']}: DNS={'OK' if item['dns'] else 'GAGAL'} "
                      f"TCP/TLS={'OK' if item['tcp_tls'] else 'GAGAL'}")
        except Exception as exc:
            print(f"          preflight gagal: {type(exc).__name__}")
        for skipped in getattr(deepseek, "skipped_routes", []):
            print(f"          dilewati: {skipped}")

    if a.sidang and a.matikan:
        for name in [n.strip() for n in a.matikan.split(",") if n.strip()]:
            parliament.health.mark_failure(name, "simulasi: HTTP 401 dimatikan manual lewat --matikan")
            print(f"(simulasi) {name} dipaksa standby")
    print("\n== Susunan sidang saat ini ==")
    for line in parliament.roster():
        print(" -", line)

    if a.sidang:
        from .parliament_engine import Task, format_session
        context = {"as_of_utc": "simulasi", "source": "DATA SINTETIS dari check-ai (bukan pasar nyata)",
                   "market_data_requested": True,
                   "tickers": [{"pair": "BTC/IDR", "price_idr": 1_000_000_000, "change_24h_pct": 1.2, "quote_volume_idr": 9e10}],
                   "deep_analysis": [{"pair": "BTC/IDR", "signal": "hold", "rsi": 55, "trend": "naik pelan"}],
                   "external_context": {"fear_greed": 55, "headlines": []}}
        print("\n== Sidang simulasi ==")
        result = parliament.convene(Task("chat", question="Simulasi: bagaimana kondisi BTC/IDR dan apa sikap yang wajar?", data=context))
        print(format_session(result, "Sidang Simulasi check-ai"))
        print(f"(selesai {result.elapsed}s; keputusan={result.decision}; kursi={len(result.quorum)}; "
              f"majelis_ganda={result.majelis_ganda}; nonaktif={[i['faction'] for i in result.inactive]})")
    ok = [r for r in rows if r["ok"]]
    if a.strict:
        return 0 if len(ok) == len(rows) else 1
    return 0 if ok else 1


def _check_indodax(cfg, client=None) -> int:
    import os
    from . import indodax_v2 as v2, security
    icfg = cfg.get("indodax") or {}
    ver = str(icfg.get("api_version") or "v1").strip().lower()
    print(f"== Diagnosa Indodax (api_version={ver}) ==")
    if ver == "v1":
        if client is None:
            key = os.environ.get("INDODAX_API_KEY") or ""
            sec = os.environ.get("INDODAX_API_SECRET") or ""
            if not key or not sec:
                print("[GAGAL] INDODAX_API_KEY / INDODAX_API_SECRET belum tersedia untuk autentikasi baca-saja.")
                return 1
            import ccxt
            client = ccxt.indodax({"apiKey": key, "secret": sec, "enableRateLimit": True})
        try:
            balance = client.fetch_balance()
            idr = (balance.get("free") or {}).get("IDR")
            if idr is None:
                print("[GAGAL] API V1 merespons, tetapi saldo IDR bebas tidak tersedia.")
                return 1
            print("[OK   ] Autentikasi V1 dan pembacaan saldo berhasil (baca-saja; tidak menguji izin order).")
            return 0
        except Exception as exc:
            detail = str(exc)
            if "bad_sign" in detail.lower():
                print("[GAGAL] Indodax menolak autentikasi (bad_sign). Periksa pasangan key/secret dan pastikan "
                      "versi kunci cocok dengan indodax.api_version; jangan kirim kredensial ke chat.")
            else:
                print(f"[GAGAL] {security.redact_keys(detail)}")
            return 1
    if ver != "v2":
        print(f"[GAGAL] api_version tidak dikenal: {ver!r} (harus v1 atau v2).")
        return 1
    if client is None:
        base_url = (os.environ.get("INDODAX_V2_BASE_URL") or icfg.get("v2_base_url") or "").strip()
        sig_alg = (icfg.get("v2_signature") or "").strip()
        if not base_url or not sig_alg:
            print("[GAGAL] v2_base_url atau v2_signature kosong. Lihat docs/indodax_v2_spec.md.")
            return 1
        if not security.is_safe_base_url(base_url):
            print("[GAGAL] v2_base_url wajib menggunakan HTTPS.")
            return 1
        key = os.environ.get("INDODAX_API_KEY") or ""
        sec = os.environ.get("INDODAX_API_SECRET") or ""
        if not key or not sec:
            print("[GAGAL] INDODAX_API_KEY / INDODAX_API_SECRET belum diisi di .env.")
            return 1
        client = v2.IndodaxV2Client(
            base_url=base_url, api_key=key, secret_key=sec, signature_alg=sig_alg,
            recv_window_ms=int(icfg.get("recv_window_ms", 5000)),
            max_clock_skew_ms=int(icfg.get("max_clock_skew_ms", 2000)),
            timeout_seconds=float(icfg.get("timeout_seconds", 10)),
        )
    try:
        acc = client.get_balances()
        idr_free = 0.0
        for item in acc.get("balances") or []:
            if str(item.get("asset", "")).upper() == "IDR":
                idr_free = float(item.get("free") or 0)
                break
        can_trade = acc.get("canTrade")
        print("[OK   ] HTTPS, selisih jam, tanda tangan HMAC-SHA256, dan izin View berfungsi.")
        print(f"[OK   ] Saldo IDR bebas: Rp{idr_free:,.0f}")
        if can_trade is True:
            print("[OK   ] Izin Spot Trading (canTrade): aktif.")
        elif can_trade is False:
            print("[GAGAL] Izin Spot Trading (canTrade): TIDAK aktif pada kunci API V2 ini.")
            return 1
        else:
            print("[INFO ] Izin trade tidak dapat diverifikasi tanpa order.")
        return 0
    except Exception as exc:
        print(f"[GAGAL] {security.redact_keys(str(exc))}")
        return 1


def main(argv=None):
    ap = argparse.ArgumentParser(prog="botkripto")
    ap.add_argument("--config", default="config/bot.yaml")
    ap.add_argument("--env", default=None, choices=["dev", "test", "production"],
                    help="lingkungan overlay config/env/<env>.yaml (default: BOT_ENV bila diatur)")
    sub = ap.add_subparsers(dest="cmd")
    r = sub.add_parser("run", help="jalankan bot (default: paper + chat + kontrol mode via Telegram)")
    r.add_argument("--i-understand", action="store_true", help="wajib untuk mode live saat startup")
    r.add_argument("--allow-telegram-live", action="store_true", help="ikut konfigurasi, izinkan kontrol mode via Telegram")
    r.add_argument("--no-telegram-live", action="store_true", help="nonaktifkan peralihan mode live via Telegram")
    b = sub.add_parser("backtest", help="backtest dari CSV hasil download")
    b.add_argument("--csv", required=True)
    b.add_argument("--pair", default="BTC/IDR")
    d = sub.add_parser("download", help="unduh candle 1 jam Indodax ke CSV")
    d.add_argument("--pair", default="BTC/IDR")
    d.add_argument("--days", type=int, default=365)
    d.add_argument("--out", required=True)
    sub.add_parser("chat", help="jalankan chat Telegram tanpa mengaktifkan trading")
    c = sub.add_parser("check-ai", help="uji tiap provider AI, tampilkan susunan Parlemen AI (tanpa Telegram/trading)")
    c.add_argument("--sidang", action="store_true", help="jalankan 1 sidang parlemen nyata (data sintetis; memakai token)")
    c.add_argument("--matikan", default="", help="simulasi: anggap provider ini mati, mis. claude,kimi (hanya untuk --sidang)")
    c.add_argument("--strict", action="store_true", help="exit 1 bila ada provider yang gagal (default: 1 hanya bila semua gagal)")
    k = sub.add_parser("calibrate", help="statistik per strategi (walk-forward, biaya penuh) dari CSV; disimpan untuk Kelly")
    k.add_argument("--csv", nargs="+", required=True)
    k.add_argument("--btc-csv", default=None, help="CSV BTC/IDR untuk kekuatan relatif (strategi rotasi)")
    k.add_argument("--no-save", action="store_true")
    sr = sub.add_parser("scan-report", help="apa yang diputuskan pemindai pada candle terakhir dari CSV, dan alasan penolakan")
    sr.add_argument("--csv", nargs="+", required=True)
    sub.add_parser("report", help="laporan A/B bayangan, jurnal per strategi, presisi veto, kelayakan parlemen untuk live")
    sub.add_parser("ruin", help="simulasi risiko bangkrut dan profil yang disarankan")
    st = sub.add_parser("stress", help="uji stres (gap, bursa mati, spread, kuorum mati) memakai sizing asli")
    st.add_argument("--stop-pct", type=float, default=3.0)
    st.add_argument("--all-profiles", action="store_true")
    st.add_argument("--strict", action="store_true", help="exit 1 bila ada pelanggaran batas rugi absolut")
    sub.add_parser("check-modal", help="apakah ukuran order cukup di atas minimum order dan RR tidak tergerus biaya")
    w = sub.add_parser("watchdog", help="pengawas terpisah: peringatan Telegram bila detak bot berhenti")
    w.add_argument("--max-age", type=float, default=300.0)
    w.add_argument("--interval", type=float, default=30.0)
    w.add_argument("--once", action="store_true")
    sub.add_parser("check-live", help="gerbang kesiapan live (penasihat, lokal): bukti paper, profil, batas terkunci, stres")
    sub.add_parser("check-indodax", help="uji koneksi, jam, tanda tangan, dan izin Indodax V2 (baca-saja)")
    sub.add_parser("status", help="tampilkan status")
    backup = sub.add_parser("backup-db", help="buat backup SQLite konsisten dan periksa integritas")
    backup.add_argument("--out", required=True, help="berkas backup baru; tidak boleh menimpa yang sudah ada")
    sub.add_parser("verify-db", help="periksa integritas SQLite secara baca-saja")
    restore = sub.add_parser("restore-db", help="salin backup tervalidasi ke target (bot harus berhenti)")
    restore.add_argument("--from", dest="source", required=True, help="berkas backup yang sudah diverifikasi")
    restore.add_argument("--to", required=True, help="target database; gunakan salinan, bukan langsung data/bot.db")
    restore.add_argument("--overwrite", action="store_true", help="izinkan menimpa target yang sudah ada")
    restore.add_argument("--confirm", action="store_true", help="wajib: konfirmasi tindakan manual")
    prune = sub.add_parser("prune-logs", help="hapus audit decisions lebih tua dari batas (trade tidak dihapus)")
    prune.add_argument("--days", type=int, required=True, help="retensi audit dalam hari (minimal 1)")
    prune.add_argument("--dry-run", action="store_true", help="hitung tanpa menghapus")
    health = sub.add_parser("health", help="health check baca-saja untuk service/container")
    health.add_argument("--strict", action="store_true", help="exit 1 bila status degraded (bukan ok)")
    health.add_argument("--require-heartbeat", action="store_true", help="heartbeat hilang/basi = unhealthy")
    vc = sub.add_parser("validate-config", help="periksa konfigurasi tanpa menjalankan bot")
    vc.add_argument("--strict", action="store_true", help="kunci tingkat atas tak dikenal = error")
    z = sub.add_parser("reset-halt", help="hidupkan lagi setelah halt (tinjau manual dulu)")
    z.add_argument("--confirm", action="store_true")
    a = ap.parse_args(argv)
    for stream in (sys.stdout, sys.stderr):  # konsol Windows (cp1252) gagal mencetak karakter non-ASCII
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8", errors="replace")
    cfg = cfgmod.load(a.config, a.env)

    if a.cmd == "backtest":
        from .data import load_csv, resample
        df = resample(load_csv(a.csv), cfg["timeframe_hours"])
        from .backtest import report
        print(json.dumps(report(df, cfg, a.pair), indent=2))
    elif a.cmd == "download":
        import time, ccxt
        from .data import download
        ex = ccxt.indodax({"enableRateLimit": True})
        df = download(ex, a.pair, int((time.time() - a.days * 86400) * 1000))
        df.to_csv(a.out)
        print(f"{len(df)} candle -> {a.out}")
    elif a.cmd == "calibrate":
        from . import cli_tools
        print(json.dumps(cli_tools.calibrate(cfg, a.csv, a.btc_csv, not a.no_save), indent=2, ensure_ascii=False, default=str))
    elif a.cmd == "scan-report":
        from . import cli_tools
        print(json.dumps(cli_tools.scan_report(cfg, a.csv), indent=2, ensure_ascii=False, default=str))
    elif a.cmd == "report":
        from . import cli_tools
        print(json.dumps(cli_tools.report(cfg), indent=2, ensure_ascii=False, default=str))
    elif a.cmd == "ruin":
        from . import cli_tools
        print(json.dumps(cli_tools.ruin_report(cfg), indent=2, ensure_ascii=False, default=str))
    elif a.cmd == "stress":
        from . import cli_tools, stress as stress_mod
        print(cli_tools.stress_report(cfg, a.stop_pct / 100.0, a.all_profiles))
        if a.strict and stress_mod.run(cfg, a.stop_pct / 100.0)["pelanggaran"]:
            sys.exit(1)
    elif a.cmd == "check-modal":
        from . import cli_tools
        print(cli_tools.modal_report(cfg))
    elif a.cmd == "watchdog":
        from . import cli_tools
        sys.exit(cli_tools.watch(cfg, a.max_age, a.interval, a.once))
    elif a.cmd == "check-live":
        from . import live_gate
        from .store import Store
        rows = live_gate.evaluate(cfg, Store(cfg["paths"]["db"]))
        for row in rows:
            print(f"[{'LULUS' if row['lulus'] else 'GAGAL'}] {row['syarat']}")
        ok = all(r["lulus"] for r in rows)
        print("\nHasil: " + ("semua syarat bukti terpenuhi (BUKAN jaminan untung)." if ok else "belum siap live: lanjutkan paper trading."))
        sys.exit(0 if ok else 1)
    elif a.cmd == "check-ai":
        sys.exit(_check_ai(cfg, a))
    elif a.cmd == "check-indodax":
        sys.exit(_check_indodax(cfg))
    elif a.cmd == "status":
        from .store import Store
        s = Store(cfg["paths"]["db"])
        from .parliament_audit import forecast_report, veto_report
        print(json.dumps({"halted": s.halted(), "realized": s.realized_total(),
                          "positions": [p.__dict__ for p in s.positions()],
                          "last_market_error": s.get("last_market_error"),
                          "audit_veto_parlemen": veto_report(s),
                          "akurasi_forecast": forecast_report(
                              s, min_sample=int(cfg["risk"].get("min_sample_trades", 30)))},
                         indent=2, default=str))
    elif a.cmd == "backup-db":
        from .operations import backup_database
        print(json.dumps(backup_database(cfg["paths"]["db"], a.out), ensure_ascii=False))
    elif a.cmd == "verify-db":
        from .operations import verify_database
        result = verify_database(cfg["paths"]["db"])
        print(json.dumps(result, ensure_ascii=False))
        sys.exit(0 if result["ok"] else 1)
    elif a.cmd == "restore-db":
        if not a.confirm:
            sys.exit("Tambahkan --confirm setelah menghentikan bot dan meninjau saldo/order.")
        from .operations import restore_database
        print(json.dumps(restore_database(a.source, a.to, a.overwrite), ensure_ascii=False))
    elif a.cmd == "prune-logs":
        from .operations import prune_decisions
        print(json.dumps(prune_decisions(cfg["paths"]["db"], a.days, dry_run=a.dry_run), ensure_ascii=False))
    elif a.cmd == "health":
        from .health import health_check
        result = health_check(cfg, require_heartbeat=a.require_heartbeat, env=a.env)
        print(json.dumps(result, ensure_ascii=False, indent=2, default=str))
        if result["status"] == "unhealthy" or (a.strict and result["status"] != "ok"):
            sys.exit(1)
    elif a.cmd == "validate-config":
        from .config_validation import resolve_env, validate_config
        report = validate_config(cfg, a.env or resolve_env(), strict_keys=a.strict)
        print(json.dumps(report, ensure_ascii=False, indent=2, default=str))
        sys.exit(0 if report["ok"] else 1)
    elif a.cmd == "reset-halt":
        from .store import Store
        if not a.confirm:
            sys.exit("Tambahkan --confirm setelah meninjau penyebab halt.")
        Store(cfg["paths"]["db"]).reset_halt()
        print("Halt direset.")
    elif a.cmd == "chat":
        build_chat(cfg).run_forever()
    elif a.cmd in ("run", None):
        cfg_mode = cfg.get("mode", "select")
        live = cfg_mode == "live"
        if live and not getattr(a, "i_understand", False):
            sys.exit("Mode live: tambahkan --i-understand (rugi bisa terjadi; batas Rp50.000 adalah target desain, bukan jaminan).")
        allow_telegram_live = (bool((cfg.get("telegram") or {}).get("allow_live_switch", False))
                               and bool(getattr(a, "allow_telegram_live", False))
                               and not bool(getattr(a, "no_telegram_live", False)))
        extra = {"env": a.env} if a.env else {}
        build_bot(
            cfg,
            live,
            allow_telegram_live=allow_telegram_live,
            i_understand=bool(getattr(a, "i_understand", False)),
            mode_selection_pending=(cfg_mode == "select"),
            **extra,
        ).run_forever()


if __name__ == "__main__":
    main()
