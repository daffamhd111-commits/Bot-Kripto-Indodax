"""Telegram chat assistant using public market data, without exchange credentials."""
import concurrent.futures as cf
import math
import queue
import re
import threading
import time
from contextlib import nullcontext
from datetime import datetime, timezone

from . import context, signals


HELP = (
    "Pertanyaan kripto/trading dibahas Parlemen AI (beberapa model berdebat; anggota yang mati otomatis digantikan).\n"
    "Pertanyaan umum dijawab satu AI aktif.\n"
    "Data harga/indikator memakai endpoint publik dan bukan perintah order.\n"
    "Perintah: /help, /reset-chat"
)

_QUERY_STOPWORDS = {
    "ada", "all", "apa", "apakah", "bagaimana", "bagus", "baik", "beli", "buy", "chart",
    "coin", "crypto", "dari", "di", "hari", "harga", "id", "idr", "ini", "jual", "koin",
    "kripto", "market", "mana", "masuk", "now", "price", "rekomendasi", "sekarang",
    "tentang", "terbaik", "terbaru", "token", "today", "untuk", "usd", "usdc", "usdt",
    "vs", "yang",
    # akronim umum yang ditulis huruf besar tetapi bukan koin
    "rsi", "macd", "sma", "ema", "atr", "etf", "ojk", "fed", "cpi", "fomc", "ath", "atl", "dca",
    "tp", "sl", "ok", "ai", "ceo", "api", "app", "rp", "bi", "ihsg", "fud", "fomo", "dyor", "pdf",
    "pln", "bpjs", "ktp", "wib", "utc", "usdt",
}
_QUERY_CUE = re.compile(
    r"\b(?:coin|koin|token|harga|analisis|chart|tentang|rekomendasi|beli|jual|bagaimana|gimana)"
    r"\s+([a-z0-9]{2,20})\b",
    re.IGNORECASE,
)
_CRYPTO_CUES = re.compile(
    r"\b(?:crypto(?:currency)?|kripto|bitcoin|btc|ethereum|eth|altcoin|stablecoin|blockchain|"
    r"koin|coin|indodax|binance|coingecko|defi|nft|web3|solana|bnb|xrp|doge(?:coin)?|"
    r"ltc|bch|trx|shib|pepe|bonk|floki|dogwifhat|brett|popcat|memecoin|meme\s+coin|"
    r"macd|candlestick|halving|airdrop|staking|usdt)\b",
    re.IGNORECASE,
)
# Ticker yang bentrok dengan kata biasa ("ada", "link", "dot", "ton", "sui", "sol") hanya dihitung
# bila ditulis HURUF BESAR. "token"/"SMA"/"RSI" sengaja tidak termasuk (token listrik, SMA = sekolah).
_TICKER_CUES = re.compile(r"\b(?:SOL|ADA|DOT|AVAX|LINK|TON|SUI|EMA|WIF|BOME|BRETT|POPCAT|MOG|TURBO|NEIRO|PNUT|MYRO)\b")
_CRYPTO_FOLLOW_UP = re.compile(r"\b(?:sekarang|gimana|bagaimana|itu|tersebut|lanjut|naik|turun|kondisinya)\b", re.IGNORECASE)


def _number(value):
    try:
        result = float(value)
    except (TypeError, ValueError):
        return None
    return result if math.isfinite(result) else None


def _contains(text: str, value: str) -> bool:
    if not value:
        return False
    return re.search(rf"(?<![a-z0-9]){re.escape(value.lower())}(?![a-z0-9])",
                     text.lower()) is not None


def _explicit_coin_terms(question: str) -> list[str]:
    terms = []
    terms.extend(re.findall(r"(?<![A-Za-z0-9])[A-Z0-9]{2,15}(?![A-Za-z0-9])", question))
    terms.extend(match.group(1) for match in _QUERY_CUE.finditer(question))
    out = []
    for term in terms:
        normalized = term.strip().lower()
        if normalized in _QUERY_STOPWORDS or normalized.isdigit() or normalized in out:
            continue
        out.append(normalized)
    return out

def _history_text(answer: str) -> str:
    """Riwayat percakapan hanya menyimpan keputusan dan jawaban inti, bukan seluruh laporan sidang."""
    decision = re.search(r"Keputusan Konsensus: (\w+)", answer)
    body = re.search(r"\*\*Jawaban\*\*\n(.*?)(?:\n\n\*\*|\Z)", answer, re.S)
    if decision and body:
        return f"[Parlemen: {decision.group(1)}] {body.group(1).strip()}"[:1500]
    return answer[:1500]


class ChatWorker:
    """Antrean + thread untuk memproses chat di luar loop trading (stop loss tidak boleh menunggu LLM)."""

    def __init__(self, chat, notifier, maxsize: int = 5):
        self.chat, self.notify = chat, notifier
        self.queue: queue.Queue = queue.Queue(maxsize=maxsize)
        self.thread = threading.Thread(target=self._run, name="chat-worker", daemon=True)
        self.thread.start()

    def submit(self, message: str) -> None:
        try:
            self.queue.put_nowait(message)
        except queue.Full:
            self.notify.send("Antrean chat penuh; tunggu jawaban sebelumnya selesai lalu coba lagi.")

    def _run(self):
        while True:
            message = self.queue.get()
            try:
                self.chat.handle(message)
            except Exception as exc:  # thread tidak boleh mati
                print(f"[chat] worker error: {type(exc).__name__}")
            finally:
                self.queue.task_done()

    def join(self):
        self.queue.join()


class TelegramChat:
    def __init__(self, cfg, market, analyst, notifier, ctx_fn):
        self.cfg, self.market, self.analyst = cfg, market, analyst
        self.notify, self.ctx_fn = notifier, ctx_fn
        self.history = []
        self._candle_cache = {}
        self._sessions = []          # waktu sidang parlemen terakhir (pembatas biaya per jam)

    def _session_allowed(self) -> bool:
        """Pembatas sidang parlemen per jam: mencegah pembakaran token (denial-of-wallet)."""
        limit = int(self.cfg.get("parliament", {}).get("chat_sessions_per_hour", 40))
        now = time.monotonic()
        self._sessions = [t for t in self._sessions if now - t < 3600]
        if len(self._sessions) >= limit:
            return False
        self._sessions.append(now)
        return True

    def _candles(self, pair):
        """Candle 4 jam jarang berubah; cache singkat menghindari belasan panggilan ccxt per pertanyaan."""
        ttl = self.cfg.get("chat_market", {}).get("candle_cache_seconds", 300)
        hit = self._candle_cache.get(pair)
        if hit and time.monotonic() - hit[0] < ttl:
            return hit[1]
        frame = self.market.candles(pair)
        self._candle_cache[pair] = (time.monotonic(), frame)
        return frame

    def _fetch_tickers(self):
        raw, complete, error = {}, False, None
        if hasattr(self.market, "tickers"):
            try:
                raw = self.market.tickers("IDR")
                complete = isinstance(raw, dict) and bool(raw)
            except Exception as exc:
                error = type(exc).__name__
                print(f"[chat] snapshot ticker Indodax gagal: {error}")
        if not raw:
            raw = {}
            for pair in self.cfg["pairs"]:
                try:
                    raw[pair] = {"last": self.market.last_price(pair)}
                except Exception as exc:
                    print(f"[chat] data pasar {pair} gagal: {type(exc).__name__}")
        return raw, complete, error

    def _safe_ctx(self):
        try:
            return self.ctx_fn()
        except Exception as exc:
            print(f"[chat] konteks eksternal gagal: {type(exc).__name__}")
            return {"unavailable": type(exc).__name__}

    def _is_crypto_related(self, question: str) -> bool:
        if _CRYPTO_CUES.search(question) or _TICKER_CUES.search(question):
            return True
        if self.history and _CRYPTO_FOLLOW_UP.search(question):
            recent = " ".join(item["content"] for item in self.history[-6:])
            return bool(_CRYPTO_CUES.search(recent))
        return False

    def _market_context(self, question: str = "") -> dict:
        timestamp = datetime.now(timezone.utc).isoformat()
        result = {
            "as_of_utc": timestamp,
            "source": "snapshot publik saat pertanyaan diterima; bukan streaming",
            "market_data_requested": True,
            "pairs": {},
        }
        cg_limit = self.cfg.get("chat_market", {}).get("coingecko_top_markets", 100)
        # Tiga sumber independen diambil bersamaan (ccxt hanya dipakai satu thread).
        with cf.ThreadPoolExecutor(max_workers=3) as pool:
            f_tickers = pool.submit(self._fetch_tickers)
            f_cg = pool.submit(context.coingecko_top_markets, cg_limit)
            f_ctx = pool.submit(self._safe_ctx)
            raw_tickers, full_scan_complete, full_scan_error = f_tickers.result()
            global_data = f_cg.result()
            external_context = f_ctx.result()

        ticker_rows = []
        for pair, ticker in raw_tickers.items():
            if not isinstance(pair, str) or not pair.endswith("/IDR") or not isinstance(ticker, dict):
                continue
            price = _number(ticker.get("last") or ticker.get("close"))
            if price is None or price <= 0:
                continue
            quote_volume = _number(ticker.get("quoteVolume"))
            if quote_volume is None:
                base_volume = _number(ticker.get("baseVolume"))
                quote_volume = base_volume * price if base_volume is not None else None
            ticker_rows.append({
                "pair": pair,
                "price_idr": price,
                "last_price_idr": price,
                "change_24h_pct": _number(ticker.get("percentage")),
                "volume_24h_idr": quote_volume,
                "high_24h_idr": _number(ticker.get("high")),
                "low_24h_idr": _number(ticker.get("low")),
                "ticker_time": ticker.get("datetime"),
            })
        ticker_rows.sort(key=lambda row: row["volume_24h_idr"] or 0, reverse=True)
        pairs_by_symbol = {row["pair"].split("/")[0].upper(): row["pair"] for row in ticker_rows}
        indodax_pairs = set(pairs_by_symbol.values())

        global_markets = global_data.get("markets", [])
        if global_data.get("unavailable"):
            print(f"[chat] CoinGecko top market gagal: {global_data['unavailable']}")
        for coin in global_markets:
            symbol = coin.get("symbol", "").upper()
            coin["symbol_pair_exists_on_indodax"] = f"{symbol}/IDR" in indodax_pairs

        requested_symbols = set()
        question_upper = set(re.findall(r"(?<![A-Za-z0-9])[A-Z0-9]{2,15}(?![A-Za-z0-9])", question))
        requested_symbols.update(question_upper.intersection(pairs_by_symbol))
        explicit_terms = _explicit_coin_terms(question)
        requested_symbols.update(term.upper() for term in explicit_terms if term.upper() in pairs_by_symbol)
        for coin in global_markets:
            if (_contains(question, coin.get("name", "")) or
                    coin.get("symbol", "").upper() in question_upper or
                    coin.get("symbol", "").lower() in explicit_terms):
                if coin.get("symbol", "").upper() in pairs_by_symbol:
                    requested_symbols.add(coin["symbol"].upper())

        global_ids = {coin.get("id") for coin in global_markets}
        requested_global = []
        search_errors = []
        known_symbols = set(pairs_by_symbol)
        known_global_terms = {
            term.lower()
            for coin in global_markets
            for term in (coin.get("name", ""), coin.get("symbol", ""))
            if term
        }
        for term in explicit_terms[:3]:
            if term.upper() in known_symbols or term in known_global_terms:
                continue
            lookup = context.coingecko_coin_lookup(term)
            if lookup.get("unavailable"):
                search_errors.append({"query": term, "unavailable": lookup["unavailable"]})
                continue
            matches = lookup.get("matches", [])
            unique_symbol = len(matches) == 1
            for coin in matches:
                symbol = coin.get("symbol", "").upper()
                pair = pairs_by_symbol.get(symbol)
                coin["symbol_pair_exists_on_indodax"] = pair is not None
                if pair and unique_symbol:
                    requested_symbols.add(symbol)
                elif coin.get("id") not in global_ids:
                    requested_global.append(coin)

        deep_limit = self.cfg.get("chat_market", {}).get("max_deep_analysis_pairs", 25)
        deep_limit = min(max(int(deep_limit), 1), 25)
        ordered_pairs = [pairs_by_symbol[symbol] for symbol in sorted(requested_symbols)
                         if symbol in pairs_by_symbol]
        ordered_pairs.extend(row["pair"] for row in ticker_rows if row["pair"] not in ordered_pairs)
        deep_analysis = []
        row_by_pair = {row["pair"]: row for row in ticker_rows}
        for pair in ordered_pairs[:deep_limit]:
            try:
                candles = self._candles(pair)
                signal = signals.evaluate(candles, self.cfg)
                metrics = signals.candidate_metrics(candles, self.cfg, signal)
                deep_analysis.append({
                    **row_by_pair[pair],
                    "rule_signal": signal.action,
                    "signal_reason": signal.reason,
                    "indicators": signal.indicators,
                    "metrics": metrics,
                    "latest_closed_candle_utc": candles.index[-1].isoformat() if not candles.empty else None,
                    "stop_price_idr_if_buy_signal": signal.stop_price if signal.action == "buy" else None,
                })
            except Exception as exc:
                deep_analysis.append({"pair": pair, "unavailable": type(exc).__name__})
                print(f"[chat] analisis candle {pair} gagal: {type(exc).__name__}")
        result["pairs"] = {item["pair"]: item for item in deep_analysis if item.get("pair")}
        result["candidate_ranking"] = sorted(
            [{"pair": item["pair"], "price_idr": item.get("price_idr"),
              "score": item.get("metrics", {}).get("score"), "metrics": item.get("metrics"),
              "stop_price_idr": item.get("stop_price_idr_if_buy_signal"),
              "latest_closed_candle_utc": item.get("latest_closed_candle_utc")}
             for item in deep_analysis
             if item.get("rule_signal") == "buy" and item.get("metrics", {}).get("eligible")],
            key=lambda item: item.get("score") or 0, reverse=True,
        )
        result["indodax"] = {
            "source": "Indodax public ticker API",
            "as_of_utc": timestamp,
            "quote_currency": "IDR",
            "ticker_count": len(ticker_rows),
            "ticker_scan_complete": full_scan_complete and bool(ticker_rows),
            "ticker_scan_error": full_scan_error,
            "tickers": ticker_rows,
            "tickers_truncated": False,
            "deep_analysis_limit": deep_limit,
            "deep_analysis": deep_analysis,
        }
        result["coingecko"] = {key: value for key, value in global_data.items() if key != "markets"}
        result["coingecko"]["markets"] = global_markets
        result["coingecko"]["requested_coin_lookup"] = requested_global[:10]
        result["coingecko"]["lookup_errors"] = search_errors
        result["external_context"] = external_context
        return result

    def handle(self, message: str) -> None:
        text = message.strip()
        command = text.split(maxsplit=1)[0].lower() if text else ""
        if command in ("/help", "/start"):
            self.notify.send(HELP)
            return
        if command in ("/reset-chat", "/new"):
            self.history.clear()
            self.notify.send("Riwayat percakapan dihapus.")
            return
        if not text:
            return
        if text.startswith("/"):
            self.notify.send("Perintah tidak dikenal.\n" + HELP)
            return
        if len(text) > 3000:
            self.notify.send("Pertanyaan terlalu panjang. Batasnya 3000 karakter.")
            return

        typing = getattr(self.notify, "typing", None)
        parliament = getattr(self.analyst, "parliament", None)
        try:
            with (typing() if typing else nullcontext()):
                if self._is_crypto_related(text):
                    market_context = self._market_context(text)
                    if parliament is not None:
                        if not self._session_allowed():
                            limit = self.cfg.get("parliament", {}).get("chat_sessions_per_hour", 40)
                            self.notify.send(f"Batas {limit} sidang parlemen per jam tercapai. Coba lagi nanti.")
                            return
                        answer = self.analyst.parliament_chat(text, market_context, self.history)
                    else:
                        answer = self.analyst.chat(text, market_context, self.history)
                elif parliament is not None:
                    # Non-kripto: satu AI aktif yang paling pintar dan hemat; tanpa data pasar, tanpa sidang.
                    answer = self.analyst.general_chat(text, self.history)
                else:
                    market_context = {
                        "as_of_utc": datetime.now(timezone.utc).isoformat(),
                        "source": "Data pasar tidak diambil karena pertanyaan tidak mengarah ke kripto.",
                        "market_data_requested": False,
                    }
                    answer = self.analyst.chat(text, market_context, self.history)
        except RuntimeError as exc:
            print(f"[chat] permintaan gagal: {exc}")
            self.notify.send(f"Chat belum bisa menjawab: {exc}")
            return
        except Exception as exc:
            print(f"[chat] permintaan gagal: {type(exc).__name__}")
            self.notify.send(f"Chat gagal ({type(exc).__name__}). Periksa log aplikasi.")
            return

        getattr(self.notify, "send_markdown", self.notify.send)(answer)
        self.history.extend([{"role": "user", "content": text},
                             {"role": "assistant", "content": _history_text(answer)}])
        self.history = self.history[-12:]

    def run_forever(self):
        if not self.notify.enabled:
            raise RuntimeError("Telegram belum dikonfigurasi (TELEGRAM_BOT_TOKEN dan TELEGRAM_CHAT_ID)")
        self.notify.send("Mode chat aktif. Tidak ada order trading yang dijalankan.\n" + HELP)
        while True:
            started = time.monotonic()
            for message in self.notify.poll_messages(25):  # long-poll: balasan datang segera
                self.handle(message)
            if time.monotonic() - started < 1.0:  # error jaringan: jangan putaran panas
                time.sleep(2)
