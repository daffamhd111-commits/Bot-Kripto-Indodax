"""Loop utama bot (paper/live)."""
import concurrent.futures as cf
import time
from dataclasses import asdict
from typing import Any
import pandas as pd
from . import signals
from .broker import OrderStatusUnknown
from . import guard, parliament_audit
from .chat import ChatWorker, TelegramChat
from .config import cost_fractions
from .store import Position


def utc_day(ts: float) -> str:
    return time.strftime("%Y-%m-%d", time.gmtime(ts))


TRADING_COMMANDS = (
    "/help", "/status", "/mode", "/modal", "/fee", "/start", "/stop", "/flat",
    "/live", "/confirm-live", "/cancel-live",
)


class Bot:
    def __init__(self, cfg, store, market, broker, risk, analyst, notifier, ctx_fn, clock=time.time,
                 live_broker_factory: Any = None, allow_telegram_live: bool = False,
                 chat_market: Any = None, chat_ctx_fn: Any = None, chat_async: bool = False,
                 panel_async: bool = False, paper_broker_factory: Any = None):
        self.cfg, self.store, self.market, self.broker = cfg, store, market, broker
        self.risk, self.analyst, self.notify, self.ctx_fn, self.clock = risk, analyst, notifier, ctx_fn, clock
        self.live_broker_factory: Any = live_broker_factory
        self.paper_broker_factory: Any = paper_broker_factory
        self.allow_telegram_live = allow_telegram_live
        self.live_confirmation_deadline: float | None = None
        self.trading_scan_offset = 0
        self.trading_scan_universe: list[str] = []
        self._pair_returns: dict[str, list[float]] = {}
        # Chat memakai instance pasar sendiri (ccxt tidak thread-safe) dan, bila async, thread sendiri
        # agar panggilan LLM berdetik-detik tidak menunda stop loss.
        self.chat = TelegramChat(cfg, chat_market or market, analyst, notifier, chat_ctx_fn or ctx_fn)
        self.chat_worker = ChatWorker(self.chat, notifier) if chat_async else None
        self.errors = 0
        self.loops = 0
        self._base_risk = (cfg["risk"]["risk_per_trade_idr"], cfg["risk"]["max_open_positions"])
        self._notified: set[str] = set()
        # Panel AI di thread sendiri (panel_async): stop & batas rugi TIDAK menunggu AI (Arsitektur v2, bagian 1-2).
        self.panel_async = panel_async
        self._panel_job: dict[str, Any] | None = None
        self._panel_pool: cf.ThreadPoolExecutor | None = None

    # ---------- util ----------
    def _status_text(self, prices):
        unreal = self.risk.unrealized(prices)
        pos = ", ".join(f"{p.pair} qty={p.qty:.8f} stop={p.stop_price:,.0f}" for p in self.store.positions()) or "tanpa posisi"
        entri = "OFF" if self.store.get("entries_disabled") else "ON"
        return (f"mode={self.cfg['mode']} entri={entri} halt={self.store.halted()} realized={self.store.realized_total():,.0f} "
                f"unrealized={unreal:,.0f} batas={self.risk.hard_limit_idr():,.0f} | {pos}")

    def halt(self, reason: str, flatten: bool = True, prices=None):
        self.store.halt(reason)
        self.notify.send(f"HALT: {reason}")
        if flatten:
            self.flatten("halt", prices)

    def flatten(self, why, prices=None):
        for p in self.store.positions():
            px = (prices or {}).get(p.pair) or self._safe_price(p.pair) or p.entry_price
            self.exit_position(p.pair, px, why)

    def _safe_price(self, pair):
        try:
            return self.market.last_price(pair)
        except Exception:
            return None

    def _market_snapshot(self):
        market_cfg = self.cfg.get("trading_market", {})
        if not market_cfg.get("scan_all_idr_pairs", False) or not hasattr(self.market, "tickers"):
            prices = {pair: self.market.last_price(pair) for pair in self.cfg["pairs"]}
            return prices, list(self.cfg["pairs"])

        tickers = self.market.tickers("IDR")
        if not isinstance(tickers, dict):
            raise RuntimeError("snapshot ticker IDR tidak valid")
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
        return prices, selected

    def exit_position(self, pair, price, reason):
        pos = self.store.get_position(pair)
        if not pos:
            return
        try:
            if getattr(self.broker, "supports_urgent_sell", False) and reason in (
                "stop loss", "halt", "batas harian", "perintah /flat"
            ):
                fill = self.broker.sell(pair, pos.qty, price, urgent=True)
            else:
                fill = self.broker.sell(pair, pos.qty, price)
        except OrderStatusUnknown as exc:
            self.halt(f"{exc}; periksa order terbuka dan saldo Indodax, rekonsiliasi manual sebelum reset",
                      flatten=False)
            return
        if fill is None:
            self.notify.send(f"PERINGATAN: order jual {pair} belum terisi, coba lagi / cek manual di Indodax")
            return
        pnl = fill.net_idr - pos.cost_idr
        now = self.clock()
        self.store.add_trade(now, utc_day(now), pair, "sell", fill.price, fill.qty, fill.fee_idr, pnl, reason)
        if fill.qty >= pos.qty * 0.999:
            self.store.close_position(pair)
        else:
            self.store.open_position(Position(pair, pos.qty - fill.qty, pos.entry_price, pos.stop_price,
                                              pos.cost_idr * (1 - fill.qty / pos.qty), pos.ts))
        self.notify.send(f"JUAL {pair} @ {fill.price:,.0f} ({reason}) PnL {pnl:,.0f} IDR")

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
        now = self.clock()
        day = utc_day(now)
        self.loops += 1
        self.process_messages()
        if self.store.halted():
            return
        if self.cfg.get("mode") == "chat" and not self.store.positions():
            return
        self._collect_panel()
        self._refresh_audit()
        r = self.cfg["risk"]
        prices = {}
        try:
            prices, scan_pairs = self._market_snapshot()
            self.errors = 0
        except Exception as e:
            self.errors += 1
            self.notify.send(f"error data ({self.errors}): {type(e).__name__}")
            if self.errors >= r["max_consecutive_errors"]:
                self.halt(f"{self.errors} error data berturut-turut", prices=prices)
            return

        # 1) stop loss perangkat lunak
        for p in self.store.positions():
            if prices[p.pair] <= p.stop_price:
                self.exit_position(p.pair, prices[p.pair], "stop loss")

        # 2) batas rugi
        unreal = self.risk.unrealized(prices)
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
        entry_candidates: list[dict[str, Any]] = []
        for pair in scan_pairs:
            try:
                df = self.market.candles(pair)
            except Exception as e:
                self.notify.send(f"error candle {pair}: {type(e).__name__}")
                continue
            if df.empty:
                continue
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

    def _apply_verdicts(self, ranked, verdicts, ctx):
        """Terapkan hasil panel. Waktu dan harga diambil ulang di sini (panel dapat memakan menit)."""
        self.store.log("panel", "candidates", {"ranked": [{"pair": c["pair"], "metrics": c["metrics"]} for c in ranked],
                                                  "opinions": {p: asdict(v) for p, v in verdicts.items()}})
        # Panel dapat memakan menit: waktu dan harga di bawah diambil ulang sebelum order, bukan harga awal siklus.
        now = self.clock()
        day = utc_day(now)
        for c in ranked:
            verdict = verdicts.get(c["pair"])
            price = c["price"]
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
            self.notify.send(f"Sidang parlemen gagal ({type(exc).__name__}): tidak ada entri baru.")
            return
        if not self.store.halted():
            self._apply_verdicts(job["ranked"], verdicts, job["ctx"])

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

    def _record_veto(self, candidate, price, verdict):
        try:
            session = (verdict.opinions or {}).get("parliament") if isinstance(verdict.opinions, dict) else None
            parliament_audit.record_veto(self.store, candidate["pair"], candidate["signal"], price, verdict.reason, session)
        except Exception as exc:
            print(f"[bot] catat veto gagal: {type(exc).__name__}")

    def _refresh_audit(self):
        """past_mistakes untuk parlemen + evaluasi veto lama. Tidak boleh mengganggu loop trading."""
        try:
            if hasattr(self.analyst, "set_past_mistakes"):
                self.analyst.set_past_mistakes(parliament_audit.build_lessons(self.store))
            if self.loops % 30 == 0:
                parliament_audit.evaluate_pending(self.store, self.market, self.cfg, self.clock())
        except Exception as exc:
            print(f"[bot] audit parlemen gagal: {type(exc).__name__}")

    def maybe_enter(self, pair, df, last_price, now, day, sig=None, ctx=None, verdict=None):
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
        if not verdict.allow:
            self.notify.send(f"VETO {pair}: {verdict.reason}")
            return
        close_time = df.index[-1] + pd.Timedelta(hours=self.cfg["timeframe_hours"])
        age_h = max(0.0, (now - close_time.timestamp()) / 3600)
        unreal = self.risk.unrealized({pair: last_price})
        free_cash = self.risk.free_cash()
        if self.broker.live:
            free_cash = min(free_cash, self.broker.quote_balance())
        dec = self.risk.size_entry(sig, free_cash, len(self.store.positions()), unreal, day,
                                   last_price, age_h, verdict.size_mult, ctx.get("hard_flags"))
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
        self.store.open_position(Position(pair, fill.qty, fill.price, stop, fill.net_idr, now))
        self.store.add_trade(now, day, pair, "buy", fill.price, fill.qty, fill.fee_idr, 0.0, sig.reason)
        self.notify.send(f"BELI {pair} Rp{fill.net_idr:,.0f} @ {fill.price:,.0f} stop {stop:,.0f} | AI: {verdict.reason}")

    def _request_live(self):
        if not self.allow_telegram_live:
            self.notify.send("Aktivasi live via Telegram tidak diizinkan.")
            return
        if self.broker.live or self.cfg["mode"] not in ("paper", "chat"):
            self.notify.send("Bot sudah dalam mode live atau mode tidak mendukung peralihan.")
            return
        if self.store.halted() or self.store.positions():
            self.notify.send("Aktivasi live ditolak: bereskan HALT dan semua posisi terlebih dahulu.")
            return
        if self.live_broker_factory is None:
            self.notify.send("Broker live tidak tersedia pada proses ini.")
            return
        self.live_confirmation_deadline = self.clock() + 60
        self.notify.send("Permintaan live disiapkan selama 60 detik. Ini belum membuat order. Balas tepat /confirm-live YES untuk beralih; setelah itu entry tetap OFF sampai /start. /cancel-live membatalkan.")

    def _confirm_live(self, message):
        if message.strip().lower() != "/confirm-live yes":
            self.notify.send("Konfirmasi tidak cocok. Balas tepat /confirm-live YES atau gunakan /cancel-live.")
            return
        if self.live_confirmation_deadline is None or self.clock() > self.live_confirmation_deadline:
            self.live_confirmation_deadline = None
            self.notify.send("Permintaan live tidak ada atau sudah kedaluwarsa. Kirim /live untuk memulai lagi.")
            return
        if (not self.allow_telegram_live or self.broker.live or self.cfg["mode"] not in ("paper", "chat")
                or self.store.halted() or self.store.positions()):
            self.live_confirmation_deadline = None
            self.notify.send("Aktivasi live gagal: gate mode, HALT, atau posisi tidak lagi terpenuhi.")
            return
        try:
            live_broker = self.live_broker_factory()
            live_bal = live_broker.quote_balance()
            if live_bal < self.cfg["risk"]["min_order_idr"]:
                raise RuntimeError("saldo IDR bebas di bawah minimum order")
        except Exception as exc:
            self.live_confirmation_deadline = None
            self.notify.send(f"Aktivasi live ditolak ({type(exc).__name__}); periksa kredensial dan saldo, bot tetap {self.cfg['mode']}.")
            return
        self.live_confirmation_deadline = None
        self.broker = live_broker
        self.cfg["mode"] = "live"
        self.cfg["capital_idr"] = live_bal
        self.store.set("entries_disabled", True)
        self.notify.send(
            f"Mode live aktif (modal otomatis disesuaikan ke saldo IDR bebas Rp{live_bal:,.0f}), "
            "tetapi entry masih OFF. Gunakan /modal <jumlah> bila ingin membatasi modal, "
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

    def _command(self, message):
        parts = message.strip().split()
        cmd = parts[0].lower() if parts else ""
        prices = {p.pair: self._safe_price(p.pair) or p.entry_price for p in self.store.positions()}
        if cmd == "/help":
            self.notify.send(
                "Perintah: /status, /mode chat|paper|live, /modal <jumlah|auto>, /fee <fee%> [pajak%] [cfx%] [slip%], "
                "/start, /stop, /flat, /live, /confirm-live YES, /cancel-live. "
                "Teks biasa hanya untuk chat analisis dan tidak pernah membuat order."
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
            self.notify.send("Entri baru dinonaktifkan (/stop). Posisi lama dan chat tetap berjalan.")
        elif cmd == "/start":
            if self.cfg.get("mode") == "chat":
                self.notify.send("Bot sedang dalam mode CHAT (hanya chat). Pilih /mode paper atau /mode live terlebih dahulu.")
                return
            if self.store.halted():
                self.notify.send("Bot masih HALT; tinjau penyebabnya lalu reset lokal dengan `python -m botkripto reset-halt --confirm`.")
                return
            self.store.set("entries_disabled", False)
            self.notify.send(f"Entri baru diaktifkan (/start), mode={self.cfg['mode']}.")
        elif cmd == "/flat":
            self.halt("perintah /flat", flatten=True, prices=prices)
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

    def run_forever(self):
        self.notify.send(f"Bot start. {self._status_text({})}")
        if hasattr(self.notify, "start_polling"):
            self.notify.start_polling()
        last_hb = 0
        while True:
            try:
                self.step()
            except Exception as e:  # jangan mati diam-diam
                self.errors += 1
                self.notify.send(f"error tak terduga: {type(e).__name__}: {e}")
                if self.errors >= self.cfg["risk"]["max_consecutive_errors"]:
                    self.halt("error berturut-turut", prices=None)
            if time.time() - last_hb > 86400:
                report = parliament_audit.veto_report(self.store)
                self.notify.send("Heartbeat: " + self._status_text({}) + f" | audit veto parlemen: {report}")
                last_hb = time.time()
            self._sleep_responsive(self.cfg["loop_seconds"])
