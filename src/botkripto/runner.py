"""Loop utama bot (paper/live)."""
import concurrent.futures as cf
import dataclasses
import json
import math
import sys
import time
import traceback
from dataclasses import asdict
from typing import Any, Callable, cast
import pandas as pd
from . import signals
from . import observability
from .broker import OrderStatusUnknown
from . import features, guard, parliament_audit, security
from . import position_manager as pm
from . import scanner as scanner_mod
from .ai import Verdict
from .journal import TradeJournal
from .shadow import ShadowAB
from .strategies import StrategySignal
from .strategies import stats as strat_stats
from .data import MarketDataError
from .chat import ChatWorker, TelegramChat
from .config import cost_fractions
from .store import Position
from .adapters import MarketPort
from .execution import ExecutionPort, UrgentExecutionPort
from .risk_engine import RiskPort
from .ai_panel import AnalystPort


def utc_day(ts: float) -> str:
    return time.strftime("%Y-%m-%d", time.gmtime(ts))


TRADING_COMMANDS = (
    "/help", "/status", "/mode", "/modal", "/fee", "/start", "/stop", "/flat", "/reset-halt",
    "/live", "/confirm-live", "/cancel-live",
)


class Bot:
    def __init__(self, cfg: dict, store: Any, market: MarketPort, broker: ExecutionPort, risk: RiskPort,
                 analyst: AnalystPort, notifier: Any, ctx_fn: Callable[[], dict], clock: Callable[[], float] = time.time,
                 live_broker_factory: Any = None, allow_telegram_live: bool = False,
                 chat_market: Any = None, chat_ctx_fn: Any = None, chat_async: bool = False,
                 panel_async: bool = False, paper_broker_factory: Any = None,
                 i_understand: bool = False, mode_selection_pending: bool = False):
        self.cfg, self.store, self.market, self.broker = cfg, store, market, broker
        self.risk, self.analyst, self.notify, self.ctx_fn, self.clock = risk, analyst, notifier, ctx_fn, clock
        self.live_broker_factory: Any = live_broker_factory
        self.paper_broker_factory: Any = paper_broker_factory
        self.allow_telegram_live = allow_telegram_live
        self.i_understand = i_understand
        self.live_confirmation_deadline: float | None = None
        self.reset_halt_deadline: float | None = None
        self.mode_selection_pending = mode_selection_pending
        self.trading_scan_offset = 0
        self.trading_scan_universe: list[str] = []
        self._pair_returns: dict[str, list[float]] = {}
        # Chat memakai instance pasar sendiri (ccxt tidak thread-safe) dan, bila async, thread sendiri
        # agar panggilan LLM berdetik-detik tidak menunda stop loss.
        self.chat = TelegramChat(cfg, chat_market or market, analyst, notifier, chat_ctx_fn or ctx_fn)
        self.chat_worker = ChatWorker(self.chat, notifier) if chat_async else None
        self.errors = 0              # kegagalan snapshot harga berturut-turut
        self.step_errors = 0         # exception tak terduga di step() berturut-turut
        self.loops = 0
        self._notify_at: dict[str, float] = {}
        self._pair_fail: dict[str, int] = {}
        self._quarantine: dict[str, float] = {}
        self._base_risk = (cfg["risk"]["risk_per_trade_idr"], cfg["risk"]["max_open_positions"])
        self._notified: set[str] = set()
        # Panel AI di thread sendiri (panel_async): stop & batas rugi TIDAK menunggu AI (Arsitektur v2, bagian 1-2).
        self.panel_async = panel_async
        self._panel_job: dict[str, Any] | None = None
        self._panel_pool: cf.ThreadPoolExecutor | None = None
        # --- v2: bot bayangan A/B, niat order ber-TTL, cache fitur/jurnal
        self.shadow = ShadowAB.from_dict(self.store.get("shadow_ab"), cfg["capital_idr"])
        self._intents: dict[str, dict] = {}
        self._feat_cache: dict = {}
        self._tickers: dict = {}
        self._journal_cache: tuple[int, TradeJournal | None] = (-1, None)
        self._decay_notified: set[str] = set()
        self._shadow_sig = None
        self._load_faction_weights()

    # ---------- util ----------
    def _notify_ttl(self, key: str, text: str, ttl: float | None = None):
        """Kirim pesan sama paling sering sekali per `ttl` detik (hindari banjir Telegram)."""
        ttl = float(self.cfg.get("trading_market", {}).get("report_cooldown_seconds", 3600) if ttl is None else ttl)
        now = time.monotonic()
        if now - self._notify_at.get(key, -1e18) >= ttl:
            self._notify_at[key] = now
            self.notify.send(text)

    def _load_candles(self, scan_pairs, include_timeframes: bool = False) -> dict:
        """Ambil candle tiap pair dengan isolasi penuh. Pair tanpa data (normal untuk pair baru/jarang diperdagangkan)
        dilewati dengan alasan tersimpan; Telegram hanya diberi ringkasan bila ada masalah yang penting."""
        frames, skipped, failed = {}, {}, {}
        held = {p.pair for p in self.store.positions()}
        for pair in scan_pairs:
            if self._quarantine.get(pair, 0.0) > time.monotonic() and pair not in held:
                skipped[pair] = {"kind": "karantina", "reason": "pair sedang dikarantina"}
                continue
            try:
                loader = getattr(self.market, "frames", None) if include_timeframes else None
                loaded = loader(pair) if callable(loader) else self.market.candles(pair)
            except MarketDataError as exc:
                skipped[pair] = {"kind": exc.kind, "reason": security.redact(str(exc), 160)}
                continue
            except Exception as exc:
                failed[pair] = f"{type(exc).__name__}: {security.redact(str(exc), 120)}"
                continue
            if isinstance(loaded, dict):
                loaded = {name: df for name, df in loaded.items()
                          if isinstance(df, pd.DataFrame) and not df.empty}
                df = loaded.get("main")
            else:
                df = loaded
            if df is None or df.empty:
                skipped[pair] = {"kind": "kosong", "reason": "frame candle kosong"}
                continue
            frames[pair] = loaded if isinstance(loaded, dict) else df
        counts: dict[str, int] = {}
        for detail in skipped.values():
            kind = detail["kind"]
            counts[kind] = counts.get(kind, 0) + 1
        self.store.set("data_scan_summary", {
            "ts": time.time(),
            "requested": list(scan_pairs),
            "ready": {pair: len(df["main"] if isinstance(df, dict) else df) for pair, df in frames.items()},
            "timeframes": {pair: {name: len(frame) for name, frame in df.items()}
                           if isinstance(df, dict) else {"main": len(df)} for pair, df in frames.items()},
            "skipped": skipped,
            "failed": failed,
        })
        print(f"[data] {len(frames)} pair siap, {len(skipped)} dilewati {counts or ''}, {len(failed)} gagal"
              + (f" (mis. {next(iter(failed.items()))})" if failed else ""))
        for pair in held:
            if pair in failed or pair in skipped:
                self._notify_ttl(f"datapos:{pair}", f"PERINGATAN: data candle posisi {pair} bermasalah "
                                 f"({failed.get(pair) or skipped.get(pair)}); stop tetap dipantau lewat harga ticker", 900)
        if scan_pairs and not frames:
            self._notify_ttl("data-outage", f"Seluruh {len(scan_pairs)} pair gagal/ dilewati di putaran ini "
                             f"({counts or 'gagal'}); cek koneksi atau pembatasan laju Indodax", 3600)
        elif failed and len(failed) >= max(3, len(scan_pairs) // 2):
            self._notify_ttl("data-degraded", f"{len(failed)} dari {len(scan_pairs)} pair gagal diambil "
                             f"(mis. {next(iter(failed.values()))})", 3600)
        return frames

    def _pair_failed(self, pair: str, exc: Exception):
        """Satu pair bermasalah tidak boleh menghentikan pair lain. Gagal berulang -> karantina 1 jam."""
        n = self._pair_fail.get(pair, 0) + 1
        self._pair_fail[pair] = n
        print(f"[bot] gagal memproses {pair} ({n}x): {type(exc).__name__}: {security.redact(str(exc), 160)}", file=sys.stderr)
        if n >= 3:
            self._quarantine[pair] = time.monotonic() + 3600
            self._pair_fail[pair] = 0
        if self.store.get_position(pair):
            self._notify_ttl(f"pairerr:{pair}", f"PERINGATAN: gagal memproses posisi {pair}: {type(exc).__name__}", 900)

    def _status_text(self, prices):
        """Status bot dalam format plain text rapi untuk Telegram."""
        unreal = self.risk.unrealized(prices)
        pos = ", ".join(f"{p.pair} qty={p.qty:.8f} stop={p.stop_price:,.0f}" for p in self.store.positions()) or "tanpa posisi"
        entri = "OFF" if self.store.get("entries_disabled") else "ON"
        mode_emoji = {"paper": "📝", "live": "🔴", "chat": "💬"}.get(self.cfg.get("mode", "paper"), "⚪")
        halt_emoji = "🛑" if self.store.halted() else "✅"
        lines = [
            f"{mode_emoji} Status Bot",
            f"Mode: {self.cfg.get('mode', 'paper').upper()} | Entri: {entri} | {halt_emoji} HALT: {'YA' if self.store.halted() else 'TIDAK'}",
            f"Realized: Rp{self.store.realized_total():,.0f} | Unrealized: Rp{unreal:,.0f} | Batas: Rp{self.risk.hard_limit_idr():,.0f}",
            f"Posisi: {pos}",
        ]
        err = self.store.get("last_market_error")
        if (isinstance(err, dict) and err.get("detail") and not self.store.halted()
                and self.clock() - float(err.get("ts") or 0) < 86400):
            lines.append(f"⚠️ Error data terakhir: {err.get('kind', '?')}: {err.get('detail')}")
        soft = self.store.get("soft_halt") or {}
        if soft.get("active"):
            lines.append(
                f"⏸️ Soft halt aktif: coba ulang dalam {int(soft.get('until', 0) - self.clock()) // 60} menit. Entri OFF."
            )
        return "\n".join(lines)

    def halt(self, reason: str, flatten: bool = True, prices=None):
        self.reset_halt_deadline = None
        self.store.halt(reason)
        observability.METRICS.set("health.halted", 1)
        observability.structured_log("halt", level="error", reason=reason, flatten=flatten)
        self.notify.send(f"🛑 HALT: {reason}")
        if flatten:
            self.flatten("halt", prices)

    # ---------- soft halt + auto-recovery ----------
    def _enter_soft_halt(self, now: float, r: dict, reason: str) -> None:
        """Masuk soft halt: tidak entri baru, coba ulang otomatis setelah jeda.
        Hanya menjadi HALT permanen bila retries habis."""
        retries = int(self.store.get("soft_halt_retries") or 0) + 1
        max_retries = int(r.get("soft_halt_max_retries", 3))
        retry_minutes = int(r.get("soft_halt_retry_minutes", 30))
        until = now + retry_minutes * 60.0
        self.store.set("soft_halt", {"active": True, "since": now, "until": until,
                                     "reason": reason, "retries": retries})
        self.store.set("soft_halt_retries", retries)
        self.store.set("entries_disabled", True)
        if retries >= max_retries:
            # Retries habis → HALT permanen, butuh reset manual.
            self.store.set("soft_halt", {"active": False, "retries": retries,
                                         "reason": reason, "retries_exhausted": True})
            self.halt(f"HALT permanen (soft halt retries habis): {reason}", prices=None)
            self.notify.send(
                f"Soft halt retries habis ({retries}/{max_retries}). Bot HALT permanen. "
                f"Reset manual: `python -m botkripto reset-halt --confirm` atau Telegram `/reset-halt` + YES."
            )
        else:
            self.notify.send(
                f"Soft halt ke-{retries}/{max_retries}: {reason}. "
                f"Coba ulang otomatis dalam {retry_minutes} menit. Entri baru OFF selama soft halt."
            )

    def _exit_soft_halt(self, now: float) -> None:
        """Keluar dari soft halt setelah data berhasil diambil ulang.
        Entri baru tetap membutuhkan /start dari pengguna (tidak otomatis ON)."""
        sh = self.store.get("soft_halt") or {}
        retries = sh.get("retries", 0)
        self.store.set("soft_halt", {"active": False, "retries": retries,
                                     "reason": sh.get("reason"), "recovered_at": now})
        self.errors = 0
        self.step_errors = 0
        self.notify.send(
            f"Soft halt selesai (data pulih setelah {retries} percobaan gagal sebelumnya). "
            "Entri baru masih OFF; kirim /start setelah yakin kondisi aman."
        )

    def flatten(self, why, prices=None):
        for p in self.store.positions():
            px = (prices or {}).get(p.pair) or self._safe_price(p.pair) or p.entry_price
            self.exit_position(p.pair, px, why)

    def _safe_price(self, pair):
        try:
            return self.market.last_price(pair)
        except Exception:
            return None

    def _tradable(self, pair, ticker, quote_volume, price, market_cfg) -> bool:
        """Saring pair yang tidak layak dipindai SEBELUM mengambil candle (hemat panggilan API)."""
        cooling = getattr(self.market, "cooling", None)
        if cooling is not None and cooling(pair) > 0:
            return False
        min_volume = float(market_cfg.get("min_quote_volume_idr", 0) or 0)
        if min_volume and quote_volume < min_volume:
            return False
        max_spread = float(market_cfg.get("max_spread_pct", 0) or 0)
        try:
            bid, ask = float(ticker.get("bid") or 0), float(ticker.get("ask") or 0)
        except (TypeError, ValueError):
            bid = ask = 0.0
        if max_spread and bid > 0 and ask > 0 and (ask - bid) / ((ask + bid) / 2) * 100 > max_spread:
            return False
        return True

    def _market_snapshot(self):
        market_cfg = self.cfg.get("trading_market", {})
        if not market_cfg.get("scan_all_idr_pairs", False) or not hasattr(self.market, "tickers"):
            prices = {pair: self.market.last_price(pair) for pair in self.cfg["pairs"]}
            return prices, list(self.cfg["pairs"])

        tickers = self.market.tickers("IDR")
        if not isinstance(tickers, dict):
            raise RuntimeError("snapshot ticker IDR tidak valid")
        self._tickers = tickers
        held = {p.pair for p in self.store.positions()}
        rows = []
        prices = {}
        for pair, ticker in tickers.items():
            if not isinstance(pair, str) or not pair.endswith("/IDR") or not isinstance(ticker, dict):
                continue
            try:
                price = float(ticker.get("last") or ticker.get("close") or 0)
            except (TypeError, ValueError):
                continue
            if price <= 0:
                continue
            quote_volume = ticker.get("quoteVolume")
            try:
                quote_volume = float(quote_volume) if quote_volume is not None else None
            except (TypeError, ValueError):
                quote_volume = None
            if quote_volume is None:
                try:
                    quote_volume = float(ticker.get("baseVolume") or 0) * price
                except (TypeError, ValueError):
                    quote_volume = 0.0
            prices[pair] = price
            if pair not in held and not self._tradable(pair, ticker, quote_volume, price, market_cfg):
                continue
            rows.append((pair, max(0.0, quote_volume)))
        if not rows:
            raise RuntimeError("snapshot ticker IDR tidak berisi pair dengan harga valid")

        rows.sort(key=lambda row: row[1], reverse=True)
        ranked_universe = [pair for pair, _ in rows]
        available = set(ranked_universe)
        queued = [pair for pair in self.trading_scan_universe if pair in available]
        queued_set = set(queued)
        queued.extend(pair for pair in ranked_universe if pair not in queued_set)
        self.trading_scan_universe = queued
        universe = self.trading_scan_universe
        limit = max(1, int(market_cfg.get("candle_pairs_per_cycle", 25)))
        if len(universe) <= limit:
            selected = universe
            self.trading_scan_offset = 0
        else:
            start = self.trading_scan_offset % len(universe)
            selected = [universe[(start + offset) % len(universe)] for offset in range(limit)]
            self.trading_scan_offset = (start + limit) % len(universe)

        for position in self.store.positions():
            if position.pair not in prices:
                price = self._safe_price(position.pair)
                if price is None:
                    raise RuntimeError(f"harga posisi terbuka {position.pair} tidak tersedia")
                prices[position.pair] = price
            if position.pair not in selected:
                selected.append(position.pair)
        # Posisi terbuka didahulukan: data candle-nya tidak tertunda oleh antrean pair lain
        # (urutan saja; keputusan, ambang, dan pagar risiko tidak berubah).
        selected.sort(key=lambda pair: pair not in held)
        return prices, selected

    def exit_position(self, pair, price, reason, fraction: float = 1.0):
        pos = self.store.get_position(pair)
        if not pos:
            return
        fraction = min(max(float(fraction), 0.0), 1.0)
        qty = pos.qty * fraction
        try:
            if getattr(self.broker, "supports_urgent_sell", False) and reason in (
                "stop loss", "halt", "batas harian", "perintah /flat"
            ):
                fill = cast(UrgentExecutionPort, self.broker).sell(pair, qty, price, urgent=True)
            else:
                fill = self.broker.sell(pair, qty, price)
        except OrderStatusUnknown as exc:
            self.halt(f"{exc}; periksa order terbuka dan saldo Indodax, rekonsiliasi manual sebelum reset",
                      flatten=False)
            return
        if fill is None:
            self.notify.send(f"PERINGATAN: order jual {pair} belum terisi, coba lagi / cek manual di Indodax")
            return
        cost_part = pos.cost_idr * min(1.0, fill.qty / pos.qty)      # biaya modal HANYA bagian yang dijual
        pnl = fill.net_idr - cost_part
        now = self.clock()
        self.store.add_trade(now, utc_day(now), pair, "sell", fill.price, fill.qty, fill.fee_idr, pnl, reason)
        meta = self._meta(pair)
        if meta:
            meta["realized_pnl"] = meta.get("realized_pnl", 0.0) + pnl
            meta["fees"] = meta.get("fees", 0.0) + fill.fee_idr
        if fill.qty >= pos.qty * 0.999:
            self.store.close_position(pair)
            self._journal_close(pair, now, pos, meta, pnl, fill.fee_idr, reason)
            self._drop_meta(pair)
            # --- Ulasan pasca-trade: bandingkan thesis vs hasil aktual ---
            self._write_trade_review(pair, pos, pnl, reason, now, meta=meta)
            # --- Kalibrasi bobot fraksi parlemen dari hasil nyata ---
            parliament = getattr(self.analyst, "parliament", None)
            if parliament is not None and hasattr(parliament, "update_faction_weights_from_outcome"):
                try:
                    parliament.update_faction_weights_from_outcome(pair, pnl > 0)
                    self._save_faction_weights(parliament)
                except Exception as exc:
                    print(f"[bot] update bobot fraksi {pair} gagal: {type(exc).__name__}")
        else:
            self.store.open_position(Position(pair, pos.qty - fill.qty, pos.entry_price, pos.stop_price,
                                              pos.cost_idr - cost_part, pos.ts))
            if meta:
                self._set_meta(pair, meta)
        mode_tag = "LIVE" if self.broker.live else "PAPER"
        self.notify.send(
            f"[{mode_tag}] JUAL {pair} qty={fill.qty:.8f} | bersih=Rp{fill.net_idr:,.0f} @ {fill.price:,.0f} "
            f"| fee=Rp{fill.fee_idr:,.0f} ({reason}) PnL {pnl:+,.0f} IDR"
        )

    def process_messages(self):
        """Perintah trading dijalankan di thread utama (store SQLite); teks biasa diteruskan ke chat."""
        messages = self.notify.poll_messages() if hasattr(self.notify, "poll_messages") else self.notify.poll_commands()
        for message in messages:
            cmd = message.strip().split(maxsplit=1)[0].lower() if message.strip() else ""
            if cmd in TRADING_COMMANDS:
                self._command(message)
            elif self.chat_worker is not None:
                self.chat_worker.submit(message)
            else:
                self.chat.handle(message)

    def _sleep_responsive(self, seconds):
        """Tidur per detik sambil memeriksa Telegram, agar /stop dan /flat tidak menunggu 60 detik."""
        deadline = time.monotonic() + seconds
        while time.monotonic() < deadline:
            time.sleep(min(1.0, max(0.0, deadline - time.monotonic())))
            try:
                self.process_messages()
                self._collect_panel()
            except Exception as e:
                print(f"[bot] error memproses pesan/panel: {type(e).__name__}")

    # ---------- satu putaran ----------
    def step(self):
        observability.set_correlation_id(observability.new_correlation_id())
        now = self.clock()
        day = utc_day(now)
        self.loops += 1
        observability.structured_log("step_start", loops=self.loops, mode=self.cfg.get("mode"),
                                     role=self._role())
        self._heartbeat(now)
        self.process_messages()
        kill = self.cfg.get("kill_path")
        if kill and not self.store.halted():
            import pathlib
            if pathlib.Path(kill).exists():     # kill switch: tutup semua posisi dan berhenti
                return self.halt(f"kill switch: berkas {kill} ditemukan (hapus berkasnya lalu jalankan reset-halt)")
        if self.store.halted():
            observability.METRICS.set("health.halted", 1)
            return
        observability.METRICS.set("health.halted", 0)
        if self.cfg.get("mode") == "chat" and not self.store.positions():
            return
        self._collect_panel()
        self._refresh_audit()
        r = self.cfg["risk"]
        prices = {}
        snapshot_started = time.monotonic()
        try:
            prices, scan_pairs = self._market_snapshot()
            self.errors = 0
            observability.record_data_success(now, len(prices), time.monotonic() - snapshot_started)
            # Auto-recovery: bila bot dalam soft halt dan snapshot berhasil, keluar dari soft halt.
            sh = self.store.get("soft_halt")
            if sh and sh.get("active"):
                self._exit_soft_halt(now)
        except Exception as e:
            self.errors += 1
            observability.record_data_error(now, e)
            detail = security.redact_keys(security.redact(str(e), limit=180))
            error = {"ts": now, "kind": type(e).__name__, "detail": detail}
            self.store.set("last_market_error", error)
            self._notify_ttl("market-snapshot-error",
                             f"Snapshot pasar gagal ({self.errors} berturut-turut): "
                             f"{type(e).__name__}: {detail}", 900)
            if self.errors >= r["max_consecutive_errors"]:
                self._enter_soft_halt(now, r, f"{self.errors} error data berturut-turut: {type(e).__name__}: {detail}")
            return

        # Jika dalam soft halt, tetap jeda entri baru sampai auto-recovery menyetujui.
        if self.store.get("soft_halt", {}).get("active"):
            self._notify_ttl("soft-halt-waiting",
                             f"Bot dalam soft halt (auto-recovery): mencoba kembali setiap "
                             f"{int(r.get('soft_halt_retry_minutes', 30))} menit. Entri baru tetap OFF.",
                             900)
            return

        # 1) stop loss perangkat lunak
        for p in self.store.positions():
            if prices[p.pair] <= p.stop_price:
                self.exit_position(p.pair, prices[p.pair], "stop loss")

        # 2) batas rugi
        unreal = self.risk.unrealized(prices)
        observability.record_risk(unreal, self.risk.hard_limit_idr(), len(self.store.positions()),
                                  self.risk.free_cash())
        action, why = self.risk.check_loss_limits(unreal, day)
        if action == "halt":
            return self.halt(why, prices=prices)
        if action == "pause":
            self.store.pause_day(day)
            self.notify.send(f"JEDA: {why}")
            self.flatten("batas harian", prices)
            return

        # 3) rekonsiliasi live
        if self.broker.live and self.loops % 10 == 0:
            for p in self.store.positions():
                bal = self.broker.base_balance(p.pair)
                if bal is not None and bal < p.qty * 0.98:
                    return self.halt(f"saldo {p.pair} di bursa ({bal}) < catatan ({p.qty})", flatten=False)

        # 4) candle baru -> evaluasi sinyal. Entry dikumpulkan dahulu agar
        # panel dapat membandingkan kandidat pada candle yang sama.
        if self.cfg.get("mode") == "chat":
            return
        if self._v2():
            self._step_v2(prices, scan_pairs, now, day)
            return
        entry_candidates: list[dict[str, Any]] = []
        frames = self._load_candles(scan_pairs)
        for pair, df in frames.items():
            try:
                self._pair_returns[pair] = df["close"].pct_change().dropna().tail(100).tolist()
                last_ts = df.index[-1].isoformat()
                if self.store.get(f"last_candle:{pair}") == last_ts:
                    continue
                self.store.set(f"last_candle:{pair}", last_ts)
                pos = self.store.get_position(pair)
                if pos:
                    sig = signals.evaluate(df, self.cfg, True)
                    if sig.action == "sell":
                        self.exit_position(pair, prices[pair], sig.reason)
                else:
                    sig = signals.evaluate(df, self.cfg, False)
                    self.store.log(pair, "signal", {"action": sig.action, "reason": sig.reason, "ind": sig.indicators})
                    if sig.action == "buy":
                        entry_candidates.append({"pair": pair, "df": df, "price": prices[pair], "signal": sig,
                                                 "metrics": signals.candidate_metrics(df, self.cfg, sig)})
                self._pair_fail.pop(pair, None)
            except Exception as exc:  # satu pair bermasalah tidak boleh membatalkan pair lain
                self._pair_failed(pair, exc)

        if not entry_candidates:
            return
        if not self._entries_allowed(now, day, prices):
            return
        # Kompatibilitas untuk panel/test lama: mode baru aktif bila Analyst
        # menyediakan pemilihan kandidat bersama.
        if not hasattr(self.analyst, "select_candidates"):
            for c in entry_candidates:
                self.maybe_enter(c["pair"], c["df"], c["price"], now, day, sig=c["signal"])
            return
        ctx = self.ctx_fn()
        ranked = sorted(entry_candidates, key=lambda c: c["metrics"].get("score", 0), reverse=True)
        self._enrich_candidates(ranked)
        panel_ctx = self._panel_context(ctx, prices, day)
        if self.panel_async:
            if self._panel_job is not None:
                self.notify.send("Sidang parlemen sebelumnya masih berjalan; kandidat candle ini dilewati.")
                return
            if self._panel_pool is None:
                self._panel_pool = cf.ThreadPoolExecutor(max_workers=1, thread_name_prefix="panel")
            self._panel_job = {"future": self._panel_pool.submit(self.analyst.select_candidates, ranked, panel_ctx),
                               "ranked": ranked, "ctx": ctx, "started": time.monotonic()}
            return
        self._apply_verdicts(ranked, self.analyst.select_candidates(ranked, panel_ctx), ctx)

    # =====================================================================================
    # Arsitektur v2: pemindai -> pagar keras -> eksekusi; manajemen posisi; bot bayangan A/B
    # =====================================================================================
    def _v2(self) -> bool:
        return self.cfg.get("entry_engine", "legacy") == "v2"

    def _role(self) -> str:
        """off (aturan tetap saja) | shadow (aturan tetap mengeksekusi, parlemen dicatat) | lead (parlemen memimpin)."""
        if getattr(self.analyst, "parliament", None) is None or not hasattr(self.analyst, "select_candidates"):
            return "off"
        return (self.cfg.get("parliament") or {}).get("role", "off")

    def _heartbeat(self, now):
        """Berkas detak untuk proses pengawas terpisah (`watchdog`): bila berhenti diperbarui, ada peringatan."""
        path = self.cfg.get("heartbeat_path")
        if not path:
            return
        try:
            import pathlib
            target = pathlib.Path(path)
            target.parent.mkdir(parents=True, exist_ok=True)
            tmp = target.with_suffix(".tmp")
            tmp.write_text(json.dumps({"ts": now, "loops": self.loops, "mode": self.cfg.get("mode"),
                                       "halted": bool(self.store.halted()), "positions": len(self.store.positions()),
                                       "correlation_id": observability.current_correlation_id() or None,
                                       "risk_used_pct": observability.METRICS.snapshot()["gauges"].get("risk.used_pct"),
                                       "last_market_error": self.store.get("last_market_error")}),
                           encoding="utf-8")
            tmp.replace(target)
        except OSError as exc:
            print(f"[bot] tulis heartbeat gagal: {type(exc).__name__}")

    # ---------- meta posisi (strategi, target, tp_done) di kv store ----------
    def _meta(self, pair: str) -> dict:
        meta = self.store.get(f"posmeta:{pair}")
        return dict(meta) if isinstance(meta, dict) else {}

    def _set_meta(self, pair: str, meta: dict) -> None:
        self.store.set(f"posmeta:{pair}", meta)

    def _drop_meta(self, pair: str) -> None:
        self.store.set(f"posmeta:{pair}", None)

    def _journal_close(self, pair, now, pos, meta, pnl, fee, reason):
        total = (meta or {}).get("realized_pnl", pnl)
        fees = (meta or {}).get("fees", fee)
        cost0 = (meta or {}).get("cost0") or pos.cost_idr
        risk = (meta or {}).get("risk_idr") or 0.0
        TradeJournal.write(self.store, now, pair, (meta or {}).get("strategy", "legacy"), total, fees, reason,
                           total / cost0 * 100.0 if cost0 else 0.0, total / risk if risk else 0.0)
        self._journal_cache = (-1, None)

    def _write_trade_review(self, pair: str, pos, pnl: float, reason: str, now: float, meta: dict | None = None) -> None:
        """Bandingkan thesis + forecast masuk vs hasil aktual. Evaluasi memakai imbalan R nyata."""
        try:
            rows = self.store.decisions("trade_thesis", 50)
            thesis = None
            for _, ts, p, payload in rows:  # store.decisions() sudah ORDER BY id DESC (terbaru di depan)
                if p == pair and isinstance(payload, dict):
                    thesis = payload
                    break
            if not thesis:
                return
            thesis_entry = thesis.get("entry_price", 0)
            try:
                pos_entry = float(pos.entry_price)
            except (TypeError, ValueError):
                pos_entry = 0.0
            # Evaluasi memakai harga masuk aktual (fill) bila tersedia, bukan estimasi sebelum order.
            entry_price = pos_entry if math.isfinite(pos_entry) and pos_entry > 0 else thesis_entry
            try:
                basis_entry = float(entry_price)
            except (TypeError, ValueError):
                basis_entry = 0.0
            if not math.isfinite(basis_entry) or basis_entry <= 0:
                basis_entry = 0.0
            exit_price = basis_entry + (pnl / pos.qty if pos.qty else 0)
            thesis_text = thesis.get("thesis", "")
            exit_cond = thesis.get("exit_conditions", "")
            # Apakah tesis benar (untuk alasan yang tepat) atau hanya kebetulan untung?
            thesis_correct = False
            if pnl > 0:
                # Untung: cek apakah karena thesis atau kebetulan
                if "sinyal:" in thesis_text or "ai:" in thesis_text:
                    thesis_correct = True  # punya dasar analisis
            risk_idr = float((meta or {}).get("risk_idr") or 0.0)
            if risk_idr <= 0:
                try:
                    risk_per_unit = basis_entry - float(thesis.get("stop_price") or 0.0)
                    risk_idr = max(0.0, risk_per_unit) * float(pos.qty or 0.0)
                except (TypeError, ValueError):
                    risk_idr = 0.0
            r_multiple = round(pnl / risk_idr, 3) if risk_idr > 0 else None
            holding_hours = None
            thesis_ts = thesis.get("ts")
            if isinstance(thesis_ts, (int, float)) and not isinstance(thesis_ts, bool):
                holding_hours = round(max(0.0, (now - float(thesis_ts)) / 3600.0), 2)
            forecast = thesis.get("forecast") if isinstance(thesis.get("forecast"), dict) else {}
            fc_eval = (parliament_audit.evaluate_forecast(
                forecast, basis_entry, exit_price, r_multiple, elapsed_hours=holding_hours)
                if forecast else {})
            # Catat ulasan
            review = {
                "pair": pair,
                "entry_price": entry_price,
                "exit_price": exit_price,
                "pnl_idr": round(pnl, 2),
                "exit_reason": reason,
                "thesis": thesis_text,
                "exit_conditions": exit_cond,
                "thesis_correct": thesis_correct,
                "ts": now,
                "r_multiple": r_multiple,
            }
            if forecast:
                review["forecast"] = forecast
            if fc_eval:
                review.update(fc_eval)
                review["r_multiple"] = r_multiple
            if holding_hours is not None:
                review["holding_hours"] = holding_hours
            self.store.log(pair, "trade_review", review)
        except Exception as exc:
            print(f"[bot] tulis trade_review gagal: {type(exc).__name__}")

    def _journal(self) -> TradeJournal:
        if self._journal_cache[0] != self.loops or self._journal_cache[1] is None:
            self._journal_cache = (self.loops, TradeJournal.from_store(self.store))
        journal = self._journal_cache[1]
        assert journal is not None
        return journal

    def _disabled_strategies(self) -> set:
        r = self.cfg["risk"]
        disabled = self._journal().disabled_strategies(int(r.get("decay_min_trades", 10)), int(r.get("decay_window", 20)))
        for name in disabled - self._decay_notified:
            self._decay_notified.add(name)
            self.notify.send(f"Strategi '{name}' dinonaktifkan otomatis: ekspektasi bergulir <= 0 (tinjau manual).")
        return disabled

    def _stats_fn(self, strategy: str):
        """Statistik setup: jurnal trade nyata bila sampel cukup, jika tidak hasil kalibrasi backtest walk-forward."""
        min_sample = int(self.cfg["risk"].get("min_sample_trades", 30))
        live = strat_stats.stats_from_trades(self._journal().pct_trades(strategy), min_sample)
        if live["n"] >= min_sample:
            return live
        bt = (self.store.get("bt_stats") or {}).get(strategy)
        if bt and bt.get("n", 0) >= min_sample:
            return bt
        return live if live["n"] >= (bt or {}).get("n", 0) else bt

    def _risk_cap(self, cand: dict, unreal: float) -> float:
        """Risiko per trade dari statistik setup (Kelly pecahan); sampel kurang = ukuran minimum. Hanya memperkecil."""
        r = self.cfg["risk"]
        remaining = self.risk.hard_limit_idr() - self.risk.loss_so_far(unreal)
        stats = cand.get("stats") if cand.get("sample_ok") else None
        return guard.risk_per_trade(r["risk_per_trade_idr"], stats, self.cfg["capital_idr"], remaining, r)

    def _feat(self, pair: str, df):
        if df is None or len(df) == 0:
            return None
        key = (pair, df.index[-1])
        if self._feat_cache.get(pair, (None, None))[0] != key:
            self._feat_cache[pair] = (key, features.extract(df, self.cfg))
        return self._feat_cache[pair][1]

    # ---------- siklus v2 ----------
    def _step_v2(self, prices, scan_pairs, now, day):
        held = {p.pair for p in self.store.positions()}
        virtual = set(self.shadow.book_a.positions) | set(self.shadow.book_b.positions)
        btc = "BTC/IDR"
        pairs = list(dict.fromkeys(list(scan_pairs) + sorted(held | virtual)))
        if btc not in pairs and btc in prices:
            pairs.append(btc)                                   # acuan kekuatan relatif
        frames = self._load_candles(pairs, include_timeframes=True)
        main_frames = {pair: frame_set["main"] if isinstance(frame_set, dict) else frame_set
                       for pair, frame_set in frames.items()}
        self._manage_positions_v2(prices, main_frames, now)
        self._shadow_manage(prices, main_frames, now)
        self._process_intents(prices, now, day)
        new_pairs = []
        for pair, frame_set in frames.items():
            if pair not in scan_pairs:
                continue
            try:
                df = frame_set["main"] if isinstance(frame_set, dict) else frame_set
                self._pair_returns[pair] = df["close"].pct_change().dropna().tail(100).tolist()
                ts = df.index[-1].isoformat()
                if self.store.get(f"last_candle:{pair}") == ts:
                    continue
                self.store.set(f"last_candle:{pair}", ts)
                new_pairs.append(pair)
                self._pair_fail.pop(pair, None)
            except Exception as exc:
                self._pair_failed(pair, exc)
        if not new_pairs:
            self._notify_ttl(
                "scan-no-new-candle",
                f"Trading {self.cfg.get('mode', 'unknown')}: belum ada candle tertutup "
                f"{self.cfg.get('timeframe_hours', 4)} jam yang baru; pemindai dan Parlemen menunggu. "
                f"Posisi terbuka: {len(held)}.",
            )
            return
        role = self._role()
        if self.cfg.get("mode") == "live":
            approved = self.shadow.parliament_approved_for_live(
                int(self.cfg["risk"].get("min_sample_trades", 30)))
            if role != "lead" or not approved["approved"]:
                self._notify_ttl("live-entry-gate",
                                 "Entri live v2 ditahan: parlemen harus memimpin dan bukti bayangan A/B "
                                 f"harus memenuhi syarat ({approved['reason']}).", 3600)
                return
        if role == "lead" and held & set(new_pairs):
            self._dispatch_review(main_frames, prices, now)
        if not self._entries_allowed(now, day, prices):
            return
        scan = scanner_mod.scan(frames, self.cfg, only=new_pairs, open_pairs=held | set(self._intents),
                                disabled=self._disabled_strategies(), tickers=self._tickers, prices=prices,
                                depths=self._tickers_depths if hasattr(self, "_tickers_depths") else {},
                                btc_pair=btc, stats_fn=self._stats_fn)
        print(f"[scan] {scan.summary()}")
        self.store.set("scan_summary", {"ts": now, "text": scan.summary()})

        # --- AI Dual-Signal: AI boleh MENUNJUK pair tambahan; rencana, pagar, dan ukuran tetap dihitung Python ---
        ctx_panel = self.ctx_fn()
        max_candidates = max(1, int(self.cfg.get("ai", {}).get("max_candidates", 2)))
        proposal_cands = []
        ai_proposals = []
        # AI hanya mengisi slot yang tidak dipakai pemindai dan hanya saat parlemen memimpin eksekusi.
        # Jadi jumlah sidang/entri maksimum tidak bertambah dan kandidat aturan tetap tidak tergeser.
        if role == "lead" and len(scan.candidates) < max_candidates:
            btc_df = main_frames.get(btc)
            # Kekuatan relatif dihitung lintas semua frame yang dimuat (sama seperti pemindai), bukan hanya candle baru.
            rs_map = {p: features.relative_strength(df, btc_df) for p, df in main_frames.items() if p != btc}
            ai_universe = []
            for pair in new_pairs:
                df = main_frames.get(pair)
                if df is None or len(df) == 0:
                    continue
                feat = self._feat(pair, df)
                if feat is None:
                    continue
                row = self._ai_market_row(pair, df, feat, prices.get(pair, 0.0))
                if row:
                    ai_universe.append({"pair": pair, "df": df, "price": prices.get(pair, 0.0), "summary": row})
            rank = features.percentile_rank(rs_map, min_count=4)
            if ai_universe and hasattr(self.analyst, "independent_propose"):
                try:
                    ai_proposals = self.analyst.independent_propose(
                        ai_universe, ctx_panel, max_candidates - len(scan.candidates))
                except Exception as exc:
                    observability.METRICS.incr("ai.proposal_errors")
                    observability.structured_log("ai_proposal_error", level="warning",
                                                 error=f"{type(exc).__name__}: {exc}")
                    print(f"[ai] independent_propose gagal: {type(exc).__name__}")
            btc_ok, btc_reason = scanner_mod._btc_regime_ok(btc_df, self.cfg)
            for proposal in ai_proposals:
                cand = self._ai_proposal_candidate(proposal, frames, prices, rs_map, rank, btc, btc_ok, btc_reason)
                if cand is not None:
                    proposal_cands.append(cand)
                    self.store.log(cand["pair"], "ai_proposal", {
                        "alasan": proposal.get("ai_reasons", [])[:3], "suara": proposal.get("ai_votes", 0),
                        "rr_bersih": cand["metrics"].get("rr_bersih"),
                        "dukungan_metode": cand["metrics"].get("dukungan_metode"),
                        "forecast": proposal.get("ai_forecast")})
            observability.record_ai(proposals=len(ai_proposals), selected=len(proposal_cands))

        if not scan.candidates and not proposal_cands:
            extra = (f" Usulan AI: {len(ai_proposals)} pair, tidak ada yang lolos pagar Python."
                     if ai_proposals else "")
            self._notify_ttl(
                "scan-no-candidate",
                f"Pemindaian {self.cfg.get('mode', 'unknown')}: {len(new_pairs)} pair diperiksa; "
                f"{scan.summary()}.{extra} Tidak ada kandidat yang dikirim ke Parlemen; tidak ada order baru.",
            )
            return

        # Gabungkan kandidat scanner + usulan AI yang sudah lolos pagar Python (deduplikasi berdasarkan pair).
        scanner_cands = scan.candidates[:max_candidates]
        seen_pairs = {c["pair"] for c in scanner_cands}
        merged = list(scanner_cands)
        for cand in proposal_cands:
            if cand["pair"] not in seen_pairs:
                merged.append(cand)
                seen_pairs.add(cand["pair"])

        ranked = merged[:max_candidates]
        self._enrich_candidates(ranked)
        ranked = self._post_depth_filter(ranked)
        if not ranked:
            self._notify_ttl(
                "scan-candidates-rejected",
                f"Pemindaian {self.cfg.get('mode', 'unknown')}: semua kandidat tersaring oleh pemeriksaan "
                "kedalaman/anomali; tidak ada sidang atau order baru.",
            )
            return
        # Enrich dengan deteksi celah (gap/inefficiency) untuk opportunity tambahan.
        self._enrich_with_gap(ranked)
        for c in ranked:                                         # Bot A (aturan tetap) selalu dicatat di bayangan
            if not c.get("ai_proposal"):                         # usulan AI bukan aturan tetap; jangan cemari Bot A
                self._shadow_open(self.shadow.book_a, c, now, 1.0, c["price"])
        if role == "lead":
            summary = ", ".join(
                f"{c['pair']} ({c.get('strategy', 'strategi')}, skor {c.get('metrics', {}).get('score', '-')})"
                for c in ranked
            )
            self.notify.send(f"Kandidat dikirim ke Parlemen ({self.cfg.get('mode', 'unknown')}): {summary}. "
                             "Belum ada order; menunggu hasil sidang dan gerbang risiko.")
            self._dispatch_panel(ranked, self.ctx_fn(), prices, day, "lead")
            return
        for c in ranked:
            self._enter_rules(c, now, day)
        if role == "shadow":
            self._dispatch_panel(ranked, self.ctx_fn(), prices, day, "shadow")

    def _post_depth_filter(self, ranked):
        """Anomali pompa dari order book (spread melebar, timpang) baru terlihat setelah kedalaman diambil."""
        block = float(self.cfg["risk"].get("pump_block_score", 5))
        keep = []
        for c in ranked:
            feat = features.extract(c["df"], self.cfg)
            anomaly = features.pump_anomaly(feat or {}, c.get("depth"), self.cfg)
            if anomaly["score"] >= block:
                self.notify.send(f"TOLAK {c['pair']}: anomali pompa {anomaly['flags']}")
                continue
            c["anomaly"] = anomaly
            keep.append(c)
        return keep

    def _enter_rules(self, c, now, day):
        verdict = Verdict(True, 1.0, 1.0, f"aturan tetap [{c['strategy']}]", [])
        self.maybe_enter(c["pair"], c["df"], c["price"], now, day, sig=c["signal"], verdict=verdict, cand=c)

    def _dispatch_panel(self, ranked, ctx, prices, day, mode):
        cap = int((self.cfg.get("parliament") or {}).get("shadow_daily_sessions", 20))
        if mode in ("lead", "shadow"):
            used = int(self.store.get(f"panel_sessions:{day}") or 0)
            if used >= cap:
                if mode == "lead":
                    self._notify_ttl("lead-panel-cap", "Sidang entri harian mencapai batas; kandidat ditahan.", 3600)
                return
            self.store.set(f"panel_sessions:{day}", used + 1)
        panel_ctx = self._panel_context(ctx, prices, day)
        if self.panel_async:
            if self._panel_job is not None:
                self.notify.send("Sidang parlemen sebelumnya masih berjalan; kandidat candle ini dilewati.")
                return
            if self._panel_pool is None:
                self._panel_pool = cf.ThreadPoolExecutor(max_workers=1, thread_name_prefix="panel")
            self._panel_job = {"future": self._panel_pool.submit(self.analyst.select_candidates, ranked, panel_ctx),
                               "ranked": ranked, "ctx": ctx, "started": time.monotonic(), "mode": mode, "kind": "entry"}
            return
        self._apply_verdicts(ranked, self.analyst.select_candidates(ranked, panel_ctx), ctx, mode)

    # ---------- niat order ber-TTL (parlemen memimpin) ----------
    def _make_intent(self, c, verdict, ctx, price, now, day):
        r = self.cfg["risk"]
        prop = (verdict.opinions or {}).get("proposal") or {}
        limit, ttl = prop.get("harga_limit"), prop.get("ttl_menit") or r.get("order_ttl_max_min", 60)
        problems = list(guard.check_ttl(ttl, r).reasons)
        if limit:
            problems += guard.check_price_band(limit, price, r).reasons     # di luar band: DITOLAK, bukan dipotong
        if problems:
            self.notify.send(f"TOLAK usulan parlemen {c['pair']}: {'; '.join(problems)}")
            return
        sig = c["signal"]
        target = prop.get("target_1")
        if target and sig.target_1 and price < target < sig.target_1:      # target terkecil yang dipakai
            sig = dataclasses.replace(sig, target_1=float(target))
        self._intents[c["pair"]] = {"cand": {**c, "signal": sig}, "verdict": verdict, "limit": limit, "ctx": ctx,
                                    "deadline": now + float(ttl) * 60.0, "ref_price": price}
        self._process_intents({c["pair"]: price}, now, day)

    def _process_intents(self, prices, now, day):
        r = self.cfg["risk"]
        for pair, it in list(self._intents.items()):
            if now > it["deadline"]:
                del self._intents[pair]
                self.notify.send(f"Usulan beli {pair} kedaluwarsa (TTL) tanpa terisi")
                continue
            price = prices.get(pair)
            if not price or (it["limit"] and price > it["limit"]):
                continue                                                    # tunggu harga turun ke limit
            drift = guard.check_price_band(price, it["ref_price"], r)
            if not drift.ok:
                del self._intents[pair]
                self.notify.send(f"Usulan beli {pair} dibatalkan: {'; '.join(drift.reasons)}")
                continue
            del self._intents[pair]
            cand = it["cand"]
            self.maybe_enter(pair, cand["df"], price, now, day, sig=cand["signal"], ctx=it["ctx"],
                             verdict=it["verdict"], cand=cand)

    # ---------- manajemen posisi ----------
    def _manage_positions_v2(self, prices, frames, now):
        bar = float(self.cfg.get("timeframe_hours", 4)) * 3600.0
        for pos in list(self.store.positions()):
            price = prices.get(pos.pair)
            if not price:
                continue
            try:
                meta = self._meta(pos.pair) or pm.new_state(pos.entry_price, pos.stop_price, None, pos.ts, "legacy")
                state = {**meta, "entry": pos.entry_price, "stop": pos.stop_price}
                feat = self._feat(pos.pair, frames.get(pos.pair))
                act = pm.decide(state, price, self.cfg, atr=feat["atr"] if feat else None,
                                exhaustion=features.exhaustion_score(feat) if feat else None, now_ts=now, bar_seconds=bar)
                self._apply_action(pos, act, price)
            except Exception as exc:
                self._pair_failed(pos.pair, exc)

    def _set_stop(self, pos, new_stop, reason):
        chk = guard.check_stop_tighten(new_stop, pos.stop_price, self._fresh_price(pos.pair) or pos.entry_price * 10)
        if not chk.ok:
            return False
        self.store.open_position(Position(pos.pair, pos.qty, pos.entry_price, new_stop, pos.cost_idr, pos.ts))
        self.notify.send(f"STOP {pos.pair} naik ke {new_stop:,.0f} ({reason})")
        return True

    def _apply_action(self, pos, act, price):
        kind = act["action"]
        if kind == "EXIT":
            self.exit_position(pos.pair, price, act["reason"])
        elif kind == "PARTIAL":
            self.exit_position(pos.pair, price, act["reason"], fraction=act["fraction"])
            left = self.store.get_position(pos.pair)
            if left:
                meta = self._meta(pos.pair)
                if meta:
                    meta["tp_done"] = True
                    self._set_meta(pos.pair, meta)
                if act["new_stop"] > left.stop_price:
                    self.store.open_position(Position(left.pair, left.qty, left.entry_price, act["new_stop"],
                                                      left.cost_idr, left.ts))
                    self.notify.send(f"STOP {pos.pair} digeser ke {act['new_stop']:,.0f} setelah ambil untung")
        elif kind == "TIGHTEN":
            self._set_stop(pos, act["new_stop"], act["reason"])

    # ---------- tinjauan posisi oleh parlemen (hanya mode lead) ----------
    def _dispatch_review(self, frames, prices, now):
        if self._panel_job is not None or not hasattr(self.analyst, "review_positions"):
            return
        infos = []
        for pos in self.store.positions():
            price, meta = prices.get(pos.pair), self._meta(pos.pair)
            feat = self._feat(pos.pair, frames.get(pos.pair))
            if not price or not feat:
                continue
            state = {**(meta or pm.new_state(pos.entry_price, pos.stop_price, None, pos.ts, "legacy")),
                     "entry": pos.entry_price, "stop": pos.stop_price}
            infos.append({"pair": pos.pair, "harga": price, "entry": pos.entry_price, "stop": pos.stop_price,
                          "target_1": state.get("target_1"), "tp_done": state.get("tp_done", False),
                          "untung_R": round(pm.profit_r(state, price), 2), "skor_kejenuhan": features.exhaustion_score(feat),
                          "atr": feat["atr"], "strategi": state.get("strategy", "legacy"),
                          "rencana_forecast": state.get("forecast") if isinstance(state.get("forecast"), dict) else {},
                          "umur_jam": round(max(0.0, (now - pos.ts) / 3600.0), 2)})
        if not infos:
            return
        if self._panel_pool is None:
            self._panel_pool = cf.ThreadPoolExecutor(max_workers=1, thread_name_prefix="panel")
        ctx = {"as_of": now}
        if self.panel_async:
            self._panel_job = {"future": self._panel_pool.submit(self.analyst.review_positions, infos, ctx),
                               "started": time.monotonic(), "kind": "review"}
        else:
            self._apply_review(self.analyst.review_positions(infos, ctx))

    def _apply_review(self, results):
        """KETATKAN_STOP (1 suara, hanya menaikkan stop) dan JUAL_DINI (2 dari 3 suara): keduanya hanya mengurangi risiko."""
        for pair, tally in (results or {}).items():
            pos = self.store.get_position(pair)
            price = self._fresh_price(pair)
            if not pos or not price:
                continue
            if tally["aksi"] == "JUAL_DINI":
                self.exit_position(pair, price, "usulan parlemen: jual dini")
            elif tally["aksi"] == "KETATKAN_STOP" and tally.get("stop_baru"):
                self._set_stop(pos, tally["stop_baru"], "usulan parlemen")

    # ---------- bot bayangan A/B ----------
    def _shadow_open(self, book, c, now, size_mult, price):
        sig = c["signal"]
        r = self.cfg["risk"]
        stats = c.get("stats") if c.get("sample_ok") else None
        risk = guard.risk_per_trade(r["risk_per_trade_idr"], stats, self.cfg["capital_idr"], self.risk.hard_limit_idr(), r)
        if risk <= 0:
            book.curve.record_rejection("guard")
            return
        if book.open(c["pair"], price, price * (1 - sig.stop_pct), sig.target_1, c["strategy"], risk, self.cfg, now, size_mult):
            self._save_shadow()

    def _shadow_manage(self, prices, frames, now):
        for book in (self.shadow.book_a, self.shadow.book_b):
            for pair in list(book.positions):
                price = prices.get(pair)
                if not price:
                    continue
                feat = self._feat(pair, frames.get(pair))
                book.on_price(pair, price, self.cfg, atr=feat["atr"] if feat else None,
                              exhaustion=features.exhaustion_score(feat) if feat else None, now_ts=now)
        self._save_shadow()

    def _save_shadow(self):
        sig = (len(self.shadow.a.pnls), len(self.shadow.b.pnls), len(self.shadow.book_a.positions),
               len(self.shadow.book_b.positions), self.shadow.a.guard_rejections, self.shadow.b.guard_rejections,
               self.shadow.b.quorum_rejections)
        if sig != self._shadow_sig:
            self._shadow_sig = sig
            self.store.set("shadow_ab", self.shadow.to_dict())

    def _apply_verdicts(self, ranked, verdicts, ctx, mode: str = "legacy"):
        """Terapkan hasil panel. Waktu dan harga diambil ulang di sini (panel dapat memakan menit).

        mode: legacy (panel memveto, aturan lama mengeksekusi) | lead (parlemen memimpin eksekusi lewat niat order
        ber-TTL) | shadow (aturan tetap sudah mengeksekusi; hasil parlemen hanya dicatat di bot bayangan B)."""
        self.store.log("panel", "candidates", {"ranked": [{"pair": c["pair"], "metrics": c["metrics"]} for c in ranked],
                                                  "opinions": {p: asdict(v) for p, v in verdicts.items()}})
        now = self.clock()
        day = utc_day(now)
        for c in ranked:
            verdict = verdicts.get(c["pair"])
            price = c["price"]
            if mode in ("lead", "shadow"):
                if verdict is None:
                    self.notify.send(f"PARLEMEN HOLD {c['pair']}: tidak ada keputusan untuk kandidat ini; "
                                     "tidak ada order baru.")
                    continue
                if not verdict.allow:
                    self._record_veto(c, price, verdict)
                    self.shadow.b.record_rejection("quorum" if "kuorum" in verdict.reason else "guard")
                    self.notify.send(f"PARLEMEN HOLD {c['pair']} [{c.get('strategy', 'strategi')}]: "
                                     f"{verdict.reason}. Tidak ada order baru.")
                    continue
                fresh = self._fresh_price(c["pair"])
                if fresh is None:
                    self.notify.send(f"PARLEMEN BUY {c['pair']} ditahan: harga pasar segar tidak tersedia; "
                                     "tidak ada order.")
                    continue
                if mode == "lead":
                    proposal = (verdict.opinions or {}).get("proposal") or {}
                    limit = proposal.get("harga_limit")
                    condition = f"menunggu harga <= {float(limit):,.0f}" if limit else "belum melewati gerbang risiko"
                    self.notify.send(f"PARLEMEN BUY {c['pair']} [{c.get('strategy', 'strategi')}]: "
                                     f"disetujui sebagai kandidat; {condition}. Ini belum berarti order sudah dibuat.")
                else:
                    self.notify.send(f"PARLEMEN BUY {c['pair']} [{c.get('strategy', 'strategi')}] "
                                     "dicatat untuk Bot B bayangan; keputusan ini tidak mengirim order.")
                self._shadow_open(self.shadow.book_b, c, now, verdict.size_mult, fresh)
                if mode == "lead":
                    self._make_intent(c, verdict, ctx, fresh, now, day)
                continue
            if verdict is not None and not verdict.allow:
                self._record_veto(c, price, verdict)
            elif verdict is not None:
                price = self._fresh_price(c["pair"])
                if price is None:  # gagal tertutup: tanpa harga segar tidak ada entri
                    self.notify.send(f"TOLAK {c['pair']}: harga segar setelah panel AI tidak tersedia")
                    continue
                band = guard.check_price_band(price, c["price"], self.cfg["risk"])
                if not band.ok:  # harga bergerak jauh selama debat: batalkan, bukan kejar
                    self.notify.send(f"TOLAK {c['pair']}: harga berubah setelah panel AI ({'; '.join(band.reasons)})")
                    continue
            self.maybe_enter(c["pair"], c["df"], price, now, day, sig=c["signal"], ctx=ctx, verdict=verdict)

    def _collect_panel(self):
        """Ambil hasil panel yang sudah selesai (dipanggil tiap putaran dan tiap detik saat tidur)."""
        job = self._panel_job
        if job is None:
            return
        future = job["future"]
        limit = float(self.cfg.get("ai", {}).get("stage_timeout_seconds", 150)) * 3
        if not future.done():
            if time.monotonic() - job["started"] > limit:
                self._panel_job = None  # hasil yang datang terlambat diabaikan
                self.notify.send("Sidang parlemen melewati batas waktu: entri candle ini dibatalkan (stop tetap berjalan).")
            return
        self._panel_job = None
        try:
            verdicts = future.result()
        except Exception as exc:
            detail = security.redact_keys(security.redact(str(exc), limit=180))
            self.notify.send(f"Sidang parlemen gagal ({type(exc).__name__}: {detail}); "
                             "kandidat ditahan dan tidak ada entri baru.")
            return
        if self.store.halted():
            return
        if job.get("kind") == "review":
            self._apply_review(verdicts)
        else:
            self._apply_verdicts(job["ranked"], verdicts, job["ctx"], job.get("mode", "legacy"))

    def _notify_once(self, key: str, text: str):
        if key not in self._notified:
            self._notified.add(key)
            self.notify.send(text)

    def _entries_allowed(self, now, day, prices) -> bool:
        """Kalender peristiwa dan pelambat otomatis. Hanya dapat MENUNDA entri; tidak pernah melonggarkan."""
        r = self.cfg["risk"]
        blackout = guard.check_event_blackout(now, self.cfg.get("events"), float(r.get("event_blackout_hours", 6)))
        if not blackout.ok:
            self._notify_once(f"blackout:{day}:{blackout.reasons[0]}", "Entri baru ditahan: " + "; ".join(blackout.reasons))
            return False
        sells = [(t[0], t[7]) for t in self.store.trades() if t[3] == "sell"]
        th = guard.throttle(self.cfg, self.risk.loss_so_far(self.risk.unrealized(prices)), sells, now)
        base_risk, base_pos = self._base_risk
        chosen = guard.profile(self.cfg, th["profile"])
        if chosen and th["profile"] != self.cfg.get("profil_aktif"):  # turun profil: hanya memperkecil dari nilai dasar
            r["risk_per_trade_idr"] = min(base_risk, chosen["risiko_per_trade_idr"])
            r["max_open_positions"] = min(base_pos, chosen["maks_posisi"])
        else:
            r["risk_per_trade_idr"], r["max_open_positions"] = base_risk, base_pos
        if th["reason"]:
            self._notify_once(f"throttle:{day}:{th['reason']}", "Pelambat otomatis: " + th["reason"])
        return not th["paused"]

    def _fresh_price(self, pair):
        try:
            price = float(self.market.last_price(pair))
            return price if price > 0 else None
        except Exception as exc:
            print(f"[bot] harga segar {pair} gagal: {type(exc).__name__}")
            return None

    def _enrich_candidates(self, ranked):
        """Spread dan kedalaman order book untuk kandidat teratas; AI tidak boleh mengarang data ini."""
        depth = getattr(self.market, "depth", None)
        if depth is None:
            return
        for c in ranked[: max(1, int(self.cfg.get("ai", {}).get("max_candidates", 2)))]:
            try:
                c["depth"] = depth(c["pair"])
            except Exception as exc:
                c["depth"] = {"unavailable": type(exc).__name__}

    # ---------- deteksi opportunity di celah (gap / inefficiency) ----------
    def _detect_gap_opportunity(self, pair: str, df, price: float) -> dict | None:
        """Deteksi celah pasar (price gap, volume spike, volatilitas anomali) sebagai
        sinyal opportunity tambahan. Tidak mengubah pagu risiko; hanya menandai pair
        yang layak diperhatikan oleh strategi/Parlemen."""
        if df is None or len(df) < 2:
            return None
        cfg_gap = self.cfg.get("trading_market", {})
        min_gap_pct = float(cfg_gap.get("gap_min_pct", 1.5))
        gap_vol_mult = float(cfg_gap.get("gap_volatility_multiplier", 2.0))
        vol_spike_mult = float(cfg_gap.get("volume_spike_multiplier", 2.0))
        min_atr_pct = float(cfg_gap.get("volatility_regime_min_atr_pct", 0.5))
        max_atr_pct = float(cfg_gap.get("volatility_regime_max_atr_pct", 8.0))

        closes = df["close"].astype(float)
        opens = df["open"].astype(float)
        highs = df["high"].astype(float)
        lows = df["low"].astype(float)
        vols = df["volume"].astype(float) if "volume" in df.columns else pd.Series([0.0] * len(df))

        prev_close = closes.iloc[-2]
        curr_open = opens.iloc[-1]
        curr_close = closes.iloc[-1]
        curr_vol = vols.iloc[-1] if len(vols) > 0 else 0.0
        avg_vol = vols.iloc[-21:-1].mean() if len(vols) >= 21 else vols.iloc[:-1].mean() if len(vols) > 1 else 0.0

        # ATR sederhana (14) untuk normalisasi gap
        tr = pd.concat([
            (highs - lows).abs(),
            (highs - closes.shift(1)).abs(),
            (lows - closes.shift(1)).abs(),
        ], axis=1).max(axis=1)
        atr = tr.rolling(14).mean().iloc[-1]
        atr_pct = (atr / curr_close * 100) if curr_close > 0 else 0.0

        gap_pct = ((curr_open - prev_close) / prev_close * 100) if prev_close > 0 else 0.0
        vol_ratio = (curr_vol / avg_vol) if avg_vol > 0 else 0.0

        gap_abs = abs(gap_pct)
        is_gap_significant = gap_abs >= min_gap_pct and gap_abs >= gap_vol_mult * atr_pct
        is_vol_spike = vol_ratio >= vol_spike_mult
        is_volatile_regime = min_atr_pct <= atr_pct <= max_atr_pct

        if not (is_gap_significant or is_vol_spike or is_volatile_regime):
            return None

        # Arah opportunity: gap down (overreaction) = potensi beli; gap up = potensi jual posisi lama
        direction = "neutral"
        if gap_pct <= -min_gap_pct:
            direction = "gap_down_buy"   # harga terbuka jauh di bawah, potensi mean reversion ke atas
        elif gap_pct >= min_gap_pct:
            direction = "gap_up_sell"    # harga terbuka jauh di atas, potensi ambil untung / short term top

        return {
            "pair": pair,
            "gap_pct": round(gap_pct, 2),
            "atr_pct": round(atr_pct, 2),
            "vol_ratio": round(vol_ratio, 2),
            "is_gap_significant": is_gap_significant,
            "is_vol_spike": is_vol_spike,
            "is_volatile_regime": is_volatile_regime,
            "direction": direction,
            "price": price,
        }

    # ---------- usulan kandidat independen dari AI (rencana tetap dihitung Python) ----------
    def _ai_market_row(self, pair: str, df, feat: dict, price: float) -> dict | None:
        """Ringkasan tren/gap dari fitur Python untuk dibaca AI. Angka di sini bukan keputusan."""
        try:
            close = float(df["close"].iloc[-1])
            prev = float(df["close"].iloc[-2]) if len(df) > 1 else close
            open_last = float(df["open"].iloc[-1])
            gap = (open_last / prev - 1) * 100 if prev else 0.0
            return {"pair": pair, "harga": round(float(price or close), 8),
                    "perubahan_candle_pct": round((close / prev - 1) * 100, 2) if prev else 0.0,
                    "gap_terakhir_pct": round(gap, 2),
                    "rsi": round(float(feat.get("rsi", 50.0)), 1),
                    "tren": features.regime_of(feat),
                    "fast_slow_pct": round(float(feat.get("fast_slow_pct", 0.0)), 2),
                    "momentum_20_pct": round(float(feat.get("momentum_20_pct", 0.0)), 2),
                    "atr_pct": round(float(feat.get("atr_pct", 0.0)) * 100, 2),
                    "volume_ratio_20": round(float(feat.get("volume_ratio_20", 0.0)), 2)}
        except Exception:
            return None

    def _ai_proposal_candidate(self, proposal: dict, frames: dict, prices: dict, rs_map: dict,
                               rank: dict, btc: str, btc_ok: bool, btc_reason: str) -> dict | None:
        """Ubah usulan AI menjadi kandidat berangka. Semua pagar Python yang sama tetap berlaku.

        AI hanya menunjuk pair; entry/stop/target dihitung dari ATR Python (target TIDAK direkayasa agar
        lolos RR). Kandidat harus lolos likuiditas, premium lokal, rezim BTC, bukti metode, RR bersih,
        anomali pompa, parlemen (kuorum), kedalaman order book, dan RiskManager.
        """
        pair = str(proposal.get("pair") or "")
        df = proposal.get("df")
        feat = self._feat(pair, df) if df is not None else None
        price = float(prices.get(pair) or proposal.get("price") or 0.0)
        if feat is None or price <= 0:
            return None
        from .parliament_engine import forecast_supports_buy
        forecast = proposal.get("ai_forecast")
        fc_ok, fc_why = forecast_supports_buy(forecast if isinstance(forecast, dict) else {}, price, self.cfg)
        if not fc_ok:
            self.notify.send(f"TOLAK usulan AI {pair}: forecast tidak layak BUY ({fc_why})")
            return None
        if pair in {p.pair for p in self.store.positions()} or pair in self._intents:
            return None
        if pair != btc and not btc_ok:
            self.notify.send(f"TOLAK usulan AI {pair}: rezim BTC {btc_reason}")
            return None
        ticker = self._tickers.get(pair) if isinstance(self._tickers, dict) else None
        if not ticker:
            return None
        liq = features.liquidity_check(ticker, self.cfg)
        if not liq["ok"]:
            return None
        prem_ok, prem_reason, prem_val = scanner_mod._local_premium_ok(ticker, self.cfg)
        if not prem_ok:
            self.notify.send(f"TOLAK usulan AI {pair}: {prem_reason}")
            return None
        regime = features.regime_of(feat)
        if regime == "turun":
            return None
        s = self.cfg["strategy"]
        atr, atr_pct = float(feat.get("atr", 0.0)), float(feat.get("atr_pct", 0.0))
        if atr <= 0 or atr_pct <= 0:
            return None
        stop_pct = max(s["atr_mult"] * atr_pct, s["min_stop_pct"] / 100)
        if stop_pct > s["max_stop_pct"] / 100:
            return None
        propose_cfg = (self.cfg.get("ai") or {}).get("propose") or {}
        target_atr = float(propose_cfg.get("target_atr", 3.0))
        stop_price = price * (1 - stop_pct)
        target = price + target_atr * atr
        frame_set = frames.get(pair)
        mtf = features.mtf_alignment(frame_set, self.cfg) if isinstance(frame_set, dict) else None
        ctx = {"regime": regime, "rs_pct": rs_map.get(pair), "rs_rank": rank.get(pair), "mtf": mtf}
        reason = "usulan AI: " + "; ".join(str(r) for r in (proposal.get("ai_reasons") or [])[:2])
        sig = StrategySignal("ai_proposal", "buy", price, stop_price, stop_pct, atr_pct, target,
                             reason, {"close": price, "atr": atr, "atr_pct": atr_pct, "rsi": feat.get("rsi"),
                                      "sma_fast": feat.get("sma_fast"), "sma_slow": feat.get("sma_slow"),
                                      "sma_regime": feat.get("sma_regime")}, regime)
        evidence = features.method_evidence(feat, ctx, sig, self.cfg)
        analysis = self.cfg.get("analysis") or {}
        if propose_cfg.get("require_method_support", True) and analysis.get("enabled", False):
            if evidence["hard_veto"] or evidence["support"] < int(analysis.get("min_method_support", 3)):
                return None
        rr = guard.reward_risk(price, stop_price, target, cost_fractions(self.cfg)["roundtrip"])
        if not guard.check_rr(rr, "entry", self.cfg["risk"]).ok:
            return None
        anomaly = features.pump_anomaly(feat, None, self.cfg)
        if anomaly["score"] >= float(self.cfg["risk"].get("pump_block_score", 5)):
            return None
        metrics = signals.candidate_metrics(cast(pd.DataFrame, df), self.cfg, cast(Any, sig))
        metrics.update({"strategy": "ai_proposal", "regime": regime, "rr_bersih": round(rr, 3) if rr else None,
                        "stop_pct": round(stop_pct * 100, 3), "atr_pct": round(atr_pct * 100, 3),
                        "rsi": round(float(feat.get("rsi", 50.0)), 2),
                        "dukungan_metode": evidence["support"], "pertentangan_metode": evidence["against"],
                        "sampel_statistik": "belum ada (usulan AI)", "premium_pct": prem_val,
                        "ai_votes": proposal.get("ai_votes", 0)})
        return {"pair": pair, "df": df, "price": price, "signal": sig, "strategy": "ai_proposal",
                "rr": round(rr, 3) if rr else None, "regime": regime,
                "exhaustion": features.exhaustion_score(feat), "anomaly": anomaly,
                "sample_ok": False, "stats": None, "liquidity": liq, "mtf": mtf,
                "method_evidence": evidence, "metrics": metrics, "ai_proposal": True,
                "ai_votes": proposal.get("ai_votes", 0), "ai_confidence": proposal.get("ai_confidence", 0.0),
                "ai_forecast": proposal.get("ai_forecast") if isinstance(proposal.get("ai_forecast"), dict) else None}

    def _enrich_with_gap(self, ranked):
        """Tambahkan informasi gap/inefficiency ke setiap kandidat."""
        tm = self.cfg.get("trading_market", {})
        if not tm.get("gap_min_pct"):
            return
        for c in ranked:
            pair = c["pair"]
            df = c.get("df")
            price = c.get("price")
            gap = self._detect_gap_opportunity(pair, df, price)
            c["gap"] = gap
            if gap:
                self.notify.send(
                    f"CELAH {pair}: gap={gap['gap_pct']}% | atr={gap['atr_pct']}% | "
                    f"vol_x={gap['vol_ratio']} | arah={gap['direction']}"
                )

    def _panel_context(self, ctx, prices, day):
        """Konteks tambahan khusus panel (sisa anggaran rugi, trade terakhir). ctx asli untuk RiskManager tetap utuh."""
        r = self.cfg["risk"]
        unreal = self.risk.unrealized(prices)
        loss = self.risk.loss_so_far(unreal)
        recent = [{"pair": t[2], "pnl_idr": round(t[7]), "reason": t[8]}
                  for t in reversed(self.store.trades()) if t[3] == "sell"][:5]
        return {**ctx, "risk_budget": {
            "max_total_loss_idr": r["max_total_loss_idr"], "hard_stop_limit_idr": self.risk.hard_limit_idr(),
            "loss_so_far_idr": round(loss), "remaining_to_hard_stop_idr": round(max(0.0, self.risk.hard_limit_idr() - loss)),
            "daily_loss_limit_idr": r["max_daily_loss_idr"],
            "daily_pnl_idr": round(self.store.realized_day(day) + unreal),
            "open_positions": len(self.store.positions()), "max_open_positions": r["max_open_positions"],
            "risk_per_trade_idr": r["risk_per_trade_idr"]}, "recent_trades": recent}

    def _entry_forecast(self, cand, verdict, sig, price) -> dict:
        """Rencana awal untuk evaluasi (parlemen -> usulan scanner AI -> dasar Python). Tidak mengubah order."""
        try:
            opinions = getattr(verdict, "opinions", None) if verdict is not None else None
            session = opinions.get("parliament") if isinstance(opinions, dict) else None
            forecast = session.get("forecast") if isinstance(session, dict) else None
            if isinstance(forecast, dict) and forecast.get("arah"):
                result = dict(forecast)
                if not result.get("sumber"):
                    result["sumber"] = "parlemen"
                return result
            if isinstance(cand, dict) and isinstance(cand.get("ai_forecast"), dict):
                ai_fc = dict(cand["ai_forecast"])
                if ai_fc.get("arah"):
                    if not ai_fc.get("sumber"):
                        ai_fc["sumber"] = "scanner_ai"
                    return ai_fc
        except Exception:
            pass
        try:
            price_f = float(price)
            stop_f = float(getattr(sig, "stop_price", 0.0) or 0.0)
            target_raw = getattr(sig, "target_1", None)
            target_f = float(target_raw) if target_raw else price_f * (1.0 + 2.0 * float(getattr(sig, "atr_pct", 0.0) or 0.0))
            if price_f <= 0 or stop_f <= 0 or target_f <= 0:
                return {}
            pcfg = self.cfg.get("parliament") or {}
            raw_horizon = pcfg.get("forecast_horizon_hours")
            if raw_horizon is None:
                raw_horizon = pcfg.get("audit_horizon_hours", 48)
            try:
                horizon_value = float(raw_horizon)
            except (TypeError, ValueError):
                horizon_value = 48.0
            if not math.isfinite(horizon_value):
                horizon_value = 48.0
            horizon = max(1, min(168, int(horizon_value)))
            try:
                confidence = float(getattr(verdict, "confidence", 0.0) or 0.0)
            except (TypeError, ValueError):
                confidence = 0.0
            if not math.isfinite(confidence):
                confidence = 0.0
            return {
                "arah": "NAIK", "horizon_jam": horizon,
                "target_harga": round(target_f, 4), "invalidasi_harga": round(stop_f, 4),
                "keyakinan": round(max(0.0, min(1.0, confidence)), 3),
                "sumber": "dasar_python", "alasan": "rencana dasar Python dari sinyal entry",
            }
        except (TypeError, ValueError):
            return {}

    def _record_veto(self, candidate, price, verdict):
        try:
            session = (verdict.opinions or {}).get("parliament") if isinstance(verdict.opinions, dict) else None
            # Evaluasi veto memakai urutan yang sama dengan entri: forecast parlemen -> scanner AI ->
            # rencana dasar Python, agar setiap veto punya pembanding yang dapat dinilai.
            forecast = self._entry_forecast(
                candidate, verdict, candidate.get("signal") if isinstance(candidate, dict) else None, price)
            if forecast:
                session = {**(session if isinstance(session, dict) else {}), "forecast": forecast}
            parliament_audit.record_veto(self.store, candidate["pair"], candidate["signal"], price, verdict.reason, session)
        except Exception as exc:
            print(f"[bot] catat veto gagal: {type(exc).__name__}")

    def _format_veto_report(self, report: dict) -> str:
        """Format laporan audit veto parlemen menjadi teks yang mudah dibaca."""
        if not report:
            return "📊 Audit veto parlemen: belum ada data"
        lines = ["📊 Audit veto parlemen:"]
        lines.append(f"  • Dinilai: {report.get('veto_dinilai', 0)}")
        lines.append(f"  • Benar: {report.get('veto_benar', 0)}")
        lines.append(f"  • Salah: {report.get('veto_salah', 0)}")
        pct = report.get('presisi_veto_pct')
        lines.append(f"  • Presisi: {f'{pct:.1f}%' if pct is not None else '—'}")
        rugi = report.get('rata2_rugi_dihindari_pct')
        lines.append(f"  • Rata-rata rugi dihindari: {f'{rugi:.1f}%' if rugi is not None else '—'}")
        peluang = report.get('rata2_peluang_terlewat_pct')
        lines.append(f"  • Rata-rata peluang terlewat: {f'{peluang:.1f}%' if peluang is not None else '—'}")
        menunggu = report.get('veto_menunggu_evaluasi', 0)
        lines.append(f"  • Menunggu evaluasi: {menunggu}")
        return "\n".join(lines)

    def _format_forecast_report(self, report: dict) -> str:
        """Format ringkasan akurasi forecast dan imbalan R."""
        if not report or not report.get("forecast_dinilai"):
            return "🎯 Akurasi forecast (rencana awal): belum ada data dinilai"
        lines = ["🎯 Akurasi forecast (rencana awal, dinilai dengan R):"]
        lines.append(f"  • Dinilai: {report.get('forecast_dinilai', 0)} "
                     f"(benar {report.get('forecast_benar', 0)}, salah {report.get('forecast_salah', 0)})")
        pct = report.get('akurasi_forecast_pct')
        lines.append(f"  • Akurasi arah: {f'{pct:.1f}%' if pct is not None else '—'}")
        for key, label in (("rata2_r", "Rata-rata R"), ("rata2_r_saat_benar", "Rata-rata R saat benar"),
                           ("rata2_r_saat_salah", "Rata-rata R saat salah")):
            value = report.get(key)
            lines.append(f"  • {label}: {f'{value:+.2f}' if value is not None else '—'}")
        per_sumber = report.get("per_sumber")
        if isinstance(per_sumber, dict):
            for source in sorted(per_sumber):
                item = per_sumber[source]
                if not isinstance(item, dict):
                    continue
                acc = item.get("akurasi_pct")
                avg_r = item.get("rata2_r")
                acc_text = f"{acc:.1f}%" if isinstance(acc, (int, float)) and not isinstance(acc, bool) else "—"
                r_text = f"{avg_r:+.2f}" if isinstance(avg_r, (int, float)) and not isinstance(avg_r, bool) else "—"
                name = security.sanitize_text(str(source), 40)
                lines.append(f"  • Sumber {name}: {item.get('dinilai', 0)} dinilai, "
                             f"akurasi {acc_text}, R {r_text}")
        horizon_pct = report.get("horizon_dipatuhi_pct")
        if horizon_pct is not None:
            lines.append(f"  • Hasil dalam horizon forecast: {horizon_pct:.1f}% "
                         f"({report.get('horizon_dinilai', 0)} dinilai)")
        if report.get("sampel_cukup") is False:
            lines.append(f"  • Sampel {report.get('forecast_dinilai', 0)} < {report.get('min_sampel', 30)}; "
                         "belum cukup untuk menyimpulkan kualitas forecast.")
        return "\n".join(lines)

    def _load_faction_weights(self) -> None:
        """Muat bobot fraksi parlemen tersimpan dari SQLite agar pembelajaran bertahan lintas restart."""
        parliament = getattr(self.analyst, "parliament", None)
        weights = getattr(parliament, "faction_weights", None)
        if not isinstance(weights, dict):
            return
        saved = self.store.get("faction_weights")
        if not isinstance(saved, dict):
            return
        floor = float(getattr(parliament, "faction_min_weight", 0.2))
        for fid in list(weights):
            val = saved.get(fid)
            if isinstance(val, (int, float)) and not isinstance(val, bool):
                weights[fid] = round(max(floor, min(1.0, float(val))), 3)

    def _save_faction_weights(self, parliament) -> None:
        weights = getattr(parliament, "faction_weights", None)
        if isinstance(weights, dict):
            self.store.set("faction_weights", {str(k): float(v) for k, v in weights.items()})

    def _refresh_audit(self):
        """past_mistakes untuk parlemen + evaluasi veto lama. Tidak boleh mengganggu loop trading."""
        try:
            if hasattr(self.analyst, "set_past_mistakes"):
                self.analyst.set_past_mistakes(parliament_audit.build_lessons(self.store))
            if self.loops % 30 == 0:
                parliament = getattr(self.analyst, "parliament", None)
                updated = parliament_audit.evaluate_pending(self.store, self.market, self.cfg, self.clock(),
                                                            parliament=parliament)
                if updated and parliament is not None:
                    self._save_faction_weights(parliament)
        except Exception as exc:
            print(f"[bot] audit parlemen gagal: {type(exc).__name__}")

    @staticmethod
    def _parliament_forecast_gate(verdict) -> tuple[bool, str]:
        """Gerbang akhir: keputusan parlemen yang mengizinkan BUY wajib punya forecast layak BUY.

        Verdict tanpa opini parlemen (mis. mode aturan tetap / AI nonaktif) tidak disentuh agar jalur
        legacy tetap berjalan. Bila opini parlemen ADA, forecast hilang/tidak layak = gagal-tertutup.
        """
        opinions = getattr(verdict, "opinions", None)
        session = opinions.get("parliament") if isinstance(opinions, dict) else None
        if not isinstance(session, dict):
            return True, ""
        forecast = session.get("forecast")
        if isinstance(forecast, dict) and forecast.get("layak_buy") is True:
            return True, ""
        reason = str(forecast.get("alasan_layak") or "") if isinstance(forecast, dict) else ""
        return False, reason or "forecast parlemen tidak tersedia atau belum layak BUY"

    def maybe_enter(self, pair, df, last_price, now, day, sig=None, ctx=None, verdict=None, cand=None):
        sig = sig or signals.evaluate(df, self.cfg, False)
        # Pemanggil lama masih mencatat sinyal di sini; jalur pemeringkatan
        # bersama sudah mencatatnya sebelum diskusi panel.
        if sig is not None and ctx is None:
            self.store.log(pair, "signal", {"action": sig.action, "reason": sig.reason, "ind": sig.indicators})
        if sig.action != "buy":
            return
        ctx = ctx if ctx is not None else self.ctx_fn()
        verdict = verdict if verdict is not None else self.analyst.review(pair, sig, ctx)
        self.store.log(pair, "ai", asdict(verdict))
        if verdict.allow:
            fc_ok, fc_why = self._parliament_forecast_gate(verdict)
            if not fc_ok:
                self.store.log(pair, "forecast_gate", {"allowed": False, "reason": fc_why})
                self.notify.send(f"VETO {pair}: gerbang forecast parlemen: {fc_why}")
                return
        if not verdict.allow:
            self.notify.send(f"VETO {pair}: {verdict.reason}")
            return
        close_time = df.index[-1] + pd.Timedelta(hours=self.cfg["timeframe_hours"])
        age_h = max(0.0, (now - close_time.timestamp()) / 3600)
        unreal = self.risk.unrealized({pair: last_price})
        free_cash = self.risk.free_cash()
        if self.broker.live:
            quote_balance = self.broker.quote_balance()
            if quote_balance is None:
                self.notify.send(f"TOLAK {pair}: saldo IDR bebas tidak tersedia dari broker live")
                return
            free_cash = min(free_cash, quote_balance)
        dec = self.risk.size_entry(sig, free_cash, len(self.store.positions()), unreal, day,
                                   last_price, age_h, verdict.size_mult, ctx.get("hard_flags"),
                                   risk_cap_idr=self._risk_cap(cand, unreal) if cand is not None else None)
        self.store.log(pair, "risk", {"approved": dec.approved, "amount": dec.idr_amount, "reason": dec.reason})
        if not dec.approved:
            self.notify.send(f"TOLAK {pair}: {dec.reason}")
            return
        if self.broker.live and hasattr(self.broker, "min_order_idr"):
            pair_min = self.broker.min_order_idr(pair)
            if pair_min and dec.idr_amount < pair_min:
                reason = f"ukuran order {dec.idr_amount:,.0f} di bawah minimum bursa {pair_min:,.0f}"
                self.store.log(pair, "risk", {"approved": False, "amount": dec.idr_amount, "reason": reason})
                self.notify.send(f"TOLAK {pair}: {reason}")
                return
        if cand is not None:  # pagar v2 yang mengikat strategi ber-target: RR bersih dan kedalaman order book
            target = getattr(sig, "target_1", None)
            checks = []
            if target:
                rr = guard.reward_risk(last_price, last_price * (1 - sig.stop_pct), target, self.risk.cost["roundtrip"])
                checks.append(guard.check_rr(rr, "entry", self.cfg["risk"]))
            if cand.get("depth") is not None:
                checks.append(guard.check_depth(cand["depth"], dec.idr_amount, self.cfg["risk"]))
            bad = [reason for chk in checks if not chk.ok for reason in chk.reasons]
            if bad:
                reason = "; ".join(bad)
                self.store.log(pair, "risk", {"approved": False, "amount": 0.0, "reason": reason})
                self.notify.send(f"TOLAK {pair}: {reason}")
                return
        open_positions = self.store.positions()
        if open_positions:
            open_risks = {p.pair: max(0.0, p.qty * (p.entry_price - p.stop_price)) for p in open_positions}
            new_ret = self._pair_returns.get(pair, [])
            corrs = {
                (p.pair, pair): guard.pair_correlation(self._pair_returns.get(p.pair, []), new_ret)
                for p in open_positions
            }
            heat = guard.check_portfolio_heat(
                pair, dec.idr_amount * sig.stop_pct, open_risks, corrs,
                float(self.cfg["risk"]["risk_per_trade_idr"]), self.cfg["risk"],
            )
            if not heat.ok:
                reason = "; ".join(heat.reasons)
                self.store.log(pair, "risk", {"approved": False, "amount": 0.0, "reason": reason})
                self.notify.send(f"TOLAK {pair}: {reason}")
                return
        # Hitung stop/target sebelum jurnal thesis (berdasarkan harga estimasi)
        est_stop = last_price * (1 - sig.stop_pct)
        est_target = getattr(sig, "target_1", None)
        forecast = self._entry_forecast(cand, verdict, sig, last_price)
        
        # --- Tulis thesis masuk dan syarat keluar SEBELUM pembelian (jurnal) ---
        thesis_reasons = []
        if sig:
            thesis_reasons.append(f"sinyal:{sig.reason}")
        if verdict and verdict.reason:
            thesis_reasons.append(f"ai:{verdict.reason[:100]}")
        if cand:
            thesis_reasons.append(f"strategi:{cand.get('strategy','?')}")
            thesis_reasons.append(f"regime:{cand.get('regime','?')}")
            thesis_reasons.append(f"rr_bersih:{cand.get('metrics',{}).get('rr_bersih','?')}")
            if cand.get("premium_pct") is not None:
                thesis_reasons.append(f"premium_idr:{cand['premium_pct']:+.2f}%")
            if cand.get("slippage_est_pct") is not None:
                thesis_reasons.append(f"slippage_est:{cand['slippage_est_pct']}%")
        if forecast.get("arah"):
            thesis_reasons.append(f"forecast:{forecast.get('arah')}/{forecast.get('horizon_jam')}j")
        thesis = "; ".join(thesis_reasons) if thesis_reasons else "tanpa detail"
        exit_conditions = f"stop:{sig.stop_pct*100:.2f}% | target:{est_target or '-'}"
        self.store.log(pair, "trade_thesis", {
            "pair": pair,
            "thesis": thesis,
            "exit_conditions": exit_conditions,
            "entry_price": last_price,
            "stop_price": est_stop,
            "target_price": est_target,
            "strategy": cand.get("strategy") if cand else "legacy",
            "forecast": forecast,
            "ts": now,
        })
        
        try:
            fill = self.broker.buy(pair, dec.idr_amount, last_price)
        except OrderStatusUnknown as exc:
            self.halt(f"{exc}; periksa order terbuka dan saldo Indodax, rekonsiliasi manual sebelum reset",
                      flatten=False)
            return
        if fill is None:
            self.notify.send(f"order beli {pair} tidak terisi")
            return
        stop = fill.price * (1 - sig.stop_pct)
        target = getattr(sig, "target_1", None)
        self.store.open_position(Position(pair, fill.qty, fill.price, stop, fill.net_idr, now))
        self.store.add_trade(now, day, pair, "buy", fill.price, fill.qty, fill.fee_idr, 0.0, sig.reason)
        state = pm.new_state(fill.price, stop, target, now, getattr(sig, "strategy", "legacy"),
                             fill.net_idr * (sig.stop_pct + self.risk.cost["roundtrip"]))
        state.update({"cost0": fill.net_idr, "fees": fill.fee_idr})
        if forecast:
            state["forecast"] = forecast
        self._set_meta(pair, state)
        extra = f" target {target:,.0f}" if target else ""
        mode_tag = "LIVE" if self.broker.live else "PAPER"
        self.notify.send(
            f"[{mode_tag}] BELI {pair} qty={fill.qty:.8f} | total=Rp{fill.net_idr:,.0f} @ {fill.price:,.0f} "
            f"| fee=Rp{fill.fee_idr:,.0f} stop {stop:,.0f}{extra} [{state['strategy']}] | {verdict.reason}"
        )

    def _request_live(self):
        if not self.allow_telegram_live:
            self.notify.send("❌ Aktivasi live via Telegram tidak diizinkan.")
            return
        if self.broker.live or self.cfg["mode"] not in ("paper", "chat", "select"):
            self.notify.send("ℹ️ Bot sudah dalam mode live atau mode tidak mendukung peralihan.")
            return
        if self.store.halted() or self.store.positions():
            self.notify.send("🚫 Aktivasi live ditolak: bereskan HALT dan semua posisi dulu.")
            return
        if self.live_broker_factory is None:
            self.notify.send("⚠️ Broker live tidak tersedia pada proses ini.")
            return
        self.live_confirmation_deadline = self.clock() + 60
        self.notify.send(
            "🔴 Permintaan Aktivasi Live (60 detik)\n"
            "Ini belum membuat order. Balas /confirm-live YES untuk beralih.\n"
            "Setelah aktivasi, entry tetap OFF sampai /start.\n"
            "Ketik /cancel-live untuk membatalkan."
        )

    def _confirm_live(self, message):
        if message.strip().lower() != "/confirm-live yes":
            self.notify.send("❌ Konfirmasi tidak cocok. Balas /confirm-live YES atau ketik /cancel-live.")
            return
        if self.live_confirmation_deadline is None or self.clock() > self.live_confirmation_deadline:
            self.live_confirmation_deadline = None
            self.notify.send("⏰ Permintaan live sudah kedaluwarsa. Kirim /live untuk memulai lagi.")
            return
        if (not self.allow_telegram_live or self.broker.live or self.cfg["mode"] not in ("paper", "chat", "select")
                or self.store.halted() or self.store.positions()):
            self.live_confirmation_deadline = None
            self.notify.send("🚫 Aktivasi live gagal: mode tidak sesuai, bot HALT, atau masih ada posisi.")
            return
        try:
            live_broker = self.live_broker_factory()
            live_bal = live_broker.quote_balance()
            if live_bal < self.cfg["risk"]["min_order_idr"]:
                raise RuntimeError("saldo IDR bebas di bawah minimum order")
        except Exception as exc:
            self.live_confirmation_deadline = None
            self.notify.send(
                f"🚫 Aktivasi live ditolak ({type(exc).__name__}). Periksa kredensial dan saldo, bot tetap {self.cfg['mode']}."
            )
            return
        self.live_confirmation_deadline = None
        self.broker = live_broker
        self.cfg["mode"] = "live"
        self.cfg["capital_idr"] = live_bal
        self.store.set("entries_disabled", True)
        self.notify.send(
            f"🔴 Mode Live Aktif. Modal otomatis disesuaikan ke saldo IDR bebas: Rp{live_bal:,.0f}\n"
            "Entry masih OFF. Gunakan /modal <jumlah> bila ingin membatasi modal, "
            "lalu kirim /start untuk mengizinkan entry."
        )

    def _switch_mode(self, target: str):
        target = target.strip().lower()
        if target == "chat":
            self.live_confirmation_deadline = None
            self.cfg["mode"] = "chat"
            if self.store.positions():
                self.notify.send("Mode diubah ke CHAT (hanya chat). Masih ada posisi terbuka: stop loss tetap dipantau. Kirim /flat jika ingin menutup semua posisi.")
            else:
                self.notify.send("Mode diubah ke CHAT (hanya chat). Bot tidak memindai pasar atau membuat order; chat Telegram tetap aktif.")
        elif target == "paper":
            self.live_confirmation_deadline = None
            if self.broker.live:
                if self.store.positions():
                    self.notify.send("Tidak bisa pindah ke mode paper saat masih ada posisi live terbuka. Tutup posisi dulu (/flat) atau tunggu tertutup.")
                    return
                if self.paper_broker_factory is None:
                    self.notify.send("PaperBroker tidak tersedia pada proses ini.")
                    return
                self.broker = self.paper_broker_factory()
            self.cfg["mode"] = "paper"
            self.notify.send("Mode diubah ke PAPER. Gunakan /start untuk mengizinkan entri atau /stop untuk jeda entri.")
        elif target == "live":
            self._request_live()
        else:
            self.notify.send(f"Mode saat ini: {self.cfg['mode']}. Gunakan: /mode chat | /mode paper | /mode live")

    def _set_capital(self, arg: str):
        arg = arg.strip().lower()
        if not arg:
            self.notify.send(f"Modal aktif: Rp{self.cfg['capital_idr']:,.0f}. Gunakan: /modal <jumlah> atau /modal auto (khusus live).")
            return
        if arg == "auto":
            if not self.broker.live:
                self.notify.send("/modal auto hanya tersedia di mode live.")
                return
            try:
                bal = self.broker.quote_balance()
            except Exception as exc:
                self.notify.send(f"Gagal membaca saldo Indodax ({type(exc).__name__}).")
                return
            self.cfg["capital_idr"] = bal
            self.notify.send(f"Modal disesuaikan otomatis ke saldo IDR bebas Indodax: Rp{bal:,.0f}.")
            return
        try:
            amount = float(arg.replace("_", "").replace(",", ""))
        except ValueError:
            self.notify.send("Format salah. Contoh: /modal 2000000 atau /modal auto")
            return
        min_ord = self.cfg["risk"]["min_order_idr"]
        if amount < min_ord:
            self.notify.send(f"Modal minimal Rp{min_ord:,.0f}.")
            return
        self.cfg["capital_idr"] = amount
        self.notify.send(f"Modal bot diubah menjadi Rp{amount:,.0f}.")

    def _set_fees(self, args: list[str]):
        f = self.cfg["fees"]
        if not args:
            rt = self.risk.cost["roundtrip"] * 100
            self.notify.send(
                f"Biaya saat ini: fee={f['fee_per_side_pct']}% | cfx={f['cfx_per_side_pct']}% | "
                f"pajak_jual={f['tax_sell_pct']}% | slippage={f['slippage_pct']}% (roundtrip={rt:.2f}%).\n"
                "Ubah: /fee <fee%> [pajak_jual%] [cfx%] [slippage%]"
            )
            return
        try:
            vals = [float(x.replace("%", "").replace(",", ".")) for x in args[:4]]
        except ValueError:
            self.notify.send("Format salah. Contoh: /fee 0.30 0.21 0.02 0.10")
            return
        if any(v < 0 or v >= 10 for v in vals):
            self.notify.send("Nilai persentase biaya harus antara 0 dan 10.")
            return
        keys = ("fee_per_side_pct", "tax_sell_pct", "cfx_per_side_pct", "slippage_pct")
        for k, v in zip(keys, vals):
            f[k] = v
        self.risk.cost = cost_fractions(self.cfg)
        self.broker.c = cost_fractions(self.cfg)
        rt = self.risk.cost["roundtrip"] * 100
        self.notify.send(
            f"Biaya diperbarui: fee={f['fee_per_side_pct']}% | cfx={f['cfx_per_side_pct']}% | "
            f"pajak_jual={f['tax_sell_pct']}% | slippage={f['slippage_pct']}% (roundtrip={rt:.2f}%)."
        )

    def _reset_halt(self, message: str):
        """Reset HALT dua langkah dari Telegram. Pemeriksaan order/saldo tetap tanggung jawab manusia."""
        reason = self.store.halted()
        if not reason:
            self.notify.send("✅ Bot tidak sedang HALT. Semua aman.")
            return
        if message.strip().lower() != "/reset-halt yes":
            positions = self.store.positions()
            pos = ", ".join(f"{p.pair} qty={p.qty:.8f}" for p in positions) or "tanpa posisi"
            err = self.store.get("last_market_error")
            extra = ""
            if isinstance(err, dict) and err.get("detail"):
                extra = f"\n⚠️ Error data terakhir: {err.get('kind', '?')}: {err.get('detail')}"
            self.reset_halt_deadline = self.clock() + 60
            self.notify.send(
                f"🛑 HALT Aktif\n"
                f"Alasan: {reason}{extra}\n"
                f"Posisi tercatat: {pos}\n\n"
                "Ketik tepat /reset-halt YES dalam 60 detik untuk mereset.\n"
                "⚠️ Periksa order terbuka dan saldo di Indodax SEBELUM reset.\n"
                "Setelah reset, entri tetap OFF sampai Anda kirim /start."
            )
            return
        if self.reset_halt_deadline is None or self.clock() > self.reset_halt_deadline:
            self.reset_halt_deadline = None
            self.notify.send("⏰ Konfirmasi reset sudah kedaluwarsa. Kirim /reset-halt lagi.")
            return
        self.reset_halt_deadline = None
        self.store.reset_halt()
        self.store.set("entries_disabled", True)
        self._intents.clear()                 # niat order lama tidak boleh dieksekusi setelah reset
        self.errors = 0
        self.step_errors = 0
        self.notify.send(
            "✅ HALT direset via Telegram.\n"
            "Entri tetap OFF. Kirim /start setelah yakin kondisi aman.\n"
            "Jika penyebabnya belum beres, bot dapat HALT lagi."
        )

    def _command(self, message):
        parts = message.strip().split()
        cmd = parts[0].lower() if parts else ""
        prices = {p.pair: self._safe_price(p.pair) or p.entry_price for p in self.store.positions()}
        if cmd == "/help":
            self.notify.send(
                "📋 Perintah Bot\n"
                "• /status — lihat status bot, posisi, dan batas rugi\n"
                "• /mode paper|live|chat — ganti mode trading\n"
                "• /modal <jumlah|auto> — atur modal bot\n"
                "• /fee <fee%> [pajak%] [cfx%] [slip%] — atur biaya transaksi\n"
                "• /start — izinkan entri beli baru\n"
                "• /stop — matikan entri baru (posisi lama tetap dipantau)\n"
                "• /flat — tutup semua posisi dan aktifkan HALT\n"
                "• /reset-halt — lihat alasan HALT, lalu kirim /reset-halt YES (60 detik)\n"
                "• /live — minta aktivasi mode live (2 langkah)\n"
                "• /confirm-live YES — konfirmasi aktivasi live\n"
                "• /cancel-live — batalkan permintaan live\n"
                "• /help — tampilkan pesan ini\n\n"
                "Teks biasa hanya untuk chat analisis dan TIDAK PERNAH membuat order."
            )
        elif cmd == "/status":
            self.notify.send(self._status_text(prices))
        elif cmd == "/mode":
            self._switch_mode(parts[1] if len(parts) > 1 else "")
        elif cmd == "/modal":
            self._set_capital(parts[1] if len(parts) > 1 else "")
        elif cmd == "/fee":
            self._set_fees(parts[1:])
        elif cmd == "/stop":
            self.store.set("entries_disabled", True)
            self.notify.send("⛔ Entri baru dimatikan. Posisi lama dan chat tetap berjalan. Stop loss tetap aktif.")
        elif cmd == "/start":
            if self.cfg.get("mode") == "chat":
                self.notify.send("💬 Bot sedang mode CHAT (hanya chat). Pilih /mode paper atau /mode live dulu.")
                return
            if self.store.halted():
                self.notify.send(
                    "🛑 Bot masih HALT. Tinjau penyebabnya lalu reset:\n"
                    "• Lokal: python -m botkripto reset-halt --confirm\n"
                    "• Telegram: /reset-halt lalu /reset-halt YES (60 detik)"
                )
                return
            self.store.set("entries_disabled", False)
            self.notify.send(f"✅ Entri baru diaktifkan. Mode: {self.cfg['mode']}.")
        elif cmd == "/flat":
            self.halt("perintah /flat", flatten=True, prices=prices)
        elif cmd == "/reset-halt":
            self._reset_halt(message)
        elif cmd == "/live":
            if len(parts) != 1:
                self.notify.send("Gunakan /live tanpa argumen.")
            else:
                self._request_live()
        elif cmd == "/confirm-live":
            self._confirm_live(message)
        elif cmd == "/cancel-live":
            self.live_confirmation_deadline = None
            self.notify.send("Permintaan aktivasi live dibatalkan.")

    def _mode_selection_keyboard(self) -> list[list[dict]]:
        """Tombol inline untuk pemilihan mode saat startup."""
        return [
            [{"text": "\U0001f4dd Paper Trading", "callback_data": "mode_paper"}],
            [{"text": "\U0001f534 Live Trading", "callback_data": "mode_live"}],
            [{"text": "\U0001f4ac Chat Only", "callback_data": "mode_chat"}],
        ]

    def _send_mode_selection(self) -> None:
        """Kirim pesan sambutan dengan tombol pilih mode."""
        welcome = (
            "\U0001f44b Halo! Bot Kripto Indodax siap.\n\n"
            "Silakan pilih mode trading:\n\n"
            f"\u2022 \U0001f4dd Paper — simulasi, uang virtual, aman untuk uji coba\n"
            f"\u2022 \U0001f534 Live — uang asli di Indodax, butuh konfirmasi manual\n"
            f"\u2022 \U0001f4ac Chat — hanya analisis Telegram, tidak ada order\n\n"
            "Klik tombol di bawah untuk memilih mode:"
        )
        self.notify.send_keyboard(welcome, self._mode_selection_keyboard())

    def _handle_callback(self, data: str) -> None:
        """Tangani klik tombol inline (callback query)."""
        if data == "mode_paper":
            self.cfg["mode"] = "paper"
            self.mode_selection_pending = False
            self.store.set("entries_disabled", True)
            self.notify.send(
                "\u2705 Anda sekarang berada di mode PAPER (simulasi, uang virtual).\n"
                "Kirim /start untuk mengizinkan entri beli baru."
            )
        elif data == "mode_live":
            if not self.i_understand:
                self.notify.send(
                    "\u26a0 Mode Live butuh flag --i-understand saat menjalankan bot.\n"
                    "Contoh: python -m botkripto run --i-understand\n"
                    "Atau pilih mode Paper terlebih dahulu."
                )
                return
            if not self.allow_telegram_live:
                self.notify.send(
                    "\u26a0 Aktivasi live via Telegram tidak diizinkan.\n"
                    "Jalankan dengan --allow-telegram-live atau pilih mode Paper."
                )
                return
            if self.store.halted() or self.store.positions():
                self.notify.send("\u26a0 Tidak bisa beralih ke Live saat bot HALT atau masih ada posisi.")
                return
            self.cfg["mode"] = "live"
            self.mode_selection_pending = False
            if self.live_broker_factory:
                try:
                    live_broker = self.live_broker_factory()
                    self.broker = live_broker
                    self.cfg["capital_idr"] = live_broker.quote_balance()
                except Exception as exc:
                    self.cfg["mode"] = "select"
                    self.notify.send(f"\u26a0 Gagal menghubungkan broker live: {type(exc).__name__}")
                    return
            self.store.set("entries_disabled", True)
            self.notify.send(
                f"\U0001f534 Anda sekarang berada di mode LIVE (uang asli di Indodax).\n"
                f"Modal: Rp{self.cfg['capital_idr']:,.0f}\n"
                "Entry masih OFF. Kirim /modal lalu /start untuk mengizinkan entri."
            )
        elif data == "mode_chat":
            self.cfg["mode"] = "chat"
            self.mode_selection_pending = False
            self.store.set("entries_disabled", True)
            self.notify.send(
                "\U0001f4ac Anda sekarang berada di mode CHAT (hanya analisis).\n"
                "Bot tidak memindai pasar atau membuat order."
            )
        else:
            self.notify.send(f"\u26a0 Tombol tidak dikenal: {data}")

    def run_forever(self):
        if hasattr(self.notify, "start_polling"):
            self.notify.start_polling()

        # Jika mode masih select, tampilkan pemilihan mode dan jangan trading dulu.
        if self.cfg.get("mode") == "select" or self.mode_selection_pending:
            self._send_mode_selection()

        last_hb = 0
        while True:
            # 1) Tangani klik tombol inline SEBELUM step, agar mode terpilih segera berlaku.
            for cb in self.notify.poll_callbacks() if hasattr(self.notify, "poll_callbacks") else []:
                self._handle_callback(cb)

            # Jika masih menunggu pilihan mode, jangan trading.
            # Gunakan jeda pendek agar klik tombol inline segera diproses dan
            # pesan konfirmasi muncul segera (user tidak perlu klik berkali-kali).
            if self.cfg.get("mode") == "select" or self.mode_selection_pending:
                self._sleep_responsive(min(2.0, float(self.cfg.get("loop_seconds", 30))))
                continue

            try:
                self.step()
                self.step_errors = 0
            except Exception as e:
                self.step_errors += 1
                msg = security.redact(f"{type(e).__name__}: {e}", 200)
                print(f"[bot] step gagal ({self.step_errors}x): {msg}", file=sys.stderr)
                traceback.print_exc()
                self._notify_ttl("step-error", f"error tak terduga ({self.step_errors}x berturut-turut): {msg}", 900)
                if self.step_errors >= self.cfg["risk"]["max_consecutive_errors"]:
                    self.halt(f"{self.step_errors} error tak terduga berturut-turut: {msg}", prices=None)

            if time.time() - last_hb > 86400:
                report = parliament_audit.veto_report(self.store)
                veto_lines = self._format_veto_report(report)
                forecast_lines = self._format_forecast_report(parliament_audit.forecast_report(
                    self.store, min_sample=int(self.cfg["risk"].get("min_sample_trades", 30))))
                self.notify.send("\u2764 Heartbeat Harian\n" + self._status_text({}) + "\n" + veto_lines
                                 + "\n" + forecast_lines)
                last_hb = time.time()
            self._sleep_responsive(self.cfg["loop_seconds"])
