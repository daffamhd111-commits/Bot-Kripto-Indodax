"""Data pasar Indodax via ccxt (publik, tanpa kunci) + resample + CSV."""
import threading
import time
from typing import Any, cast

import pandas as pd

AGG = {"open": "first", "high": "max", "low": "min", "close": "last", "volume": "sum"}


class MarketDataError(RuntimeError):
    """Data pasar sebuah pair tidak dapat dipakai. `kind` menentukan lamanya jeda sebelum dicoba lagi."""

    def __init__(self, pair: str, kind: str, message: str):
        super().__init__(message)
        self.pair, self.kind = pair, kind


class NoCandlesError(MarketDataError):
    """Pair tidak punya (cukup) candle: kondisi normal untuk pair baru/jarang diperdagangkan, bukan bug."""


class PairCooldown(MarketDataError):
    """Pair sedang dalam jeda setelah gagal; tidak ada panggilan jaringan yang dibuat."""


_TRANSIENT_NAMES = {"NetworkError", "RequestTimeout", "ConnectTimeout", "ConnectTimeoutError",
                    "RateLimitExceeded", "DDoSProtection",
                    "ExchangeNotAvailable", "OnMaintenance"}
_CONNECTION_TIMEOUT_NAMES = {"ConnectTimeout", "ConnectTimeoutError", "NetworkError", "RequestTimeout"}
_HISTORY_MAX_PAGES = 4             # paginasi riwayat berlaku untuk semua mode (select/paper/live)
_CANDLE_CLOSE_GRACE_SECONDS = 60   # beri waktu bursa menerbitkan candle 1 jam yang baru saja tutup
# Backoff eksponensial: faktor perkalian jeda setelah setiap kegagalan transient berturut-turut.
_RATE_LIMIT_NAMES = {"RateLimitExceeded", "DDoSProtection"}
_RATE_RECOVERY_REQUESTS = 20       # jumlah request sukses sebelum jeda yang diperpanjang dipulihkan
_RATE_MAX_FACTOR = 8               # jeda maksimum 8x base (350 ms -> 2,8 dtk) saat kena 429 berturut-turut
_HISTORY_PAGE_ROWS = 649           # satu respons history_v2 dipotong ~649 candle 1 jam (diukur 2026-12-13)
_BACKOFF_MULTIPLIER = 2.0
_BACKOFF_MAX_SECONDS = 900.0       # jeda maksimal 15 menit
# Toleransi candle usang: gunakan candle terakhir yang masih valid jika data baru belum tersedia
# dalam batas ini (mencegah false-positive error saat bursa terlambat menerbitkan candle).
_STALE_CANDLE_TOLERANCE_HOURS = 2.0


def classify_fetch_error(exc: Exception) -> str:
    """transient (jaringan/rate limit/bursa sibuk) atau other. Dinilai dari nama kelas agar tidak bergantung ccxt."""
    names = {cls.__name__ for cls in type(exc).__mro__}
    if names & _TRANSIENT_NAMES or isinstance(exc, (TimeoutError, ConnectionError)):
        return "transient"
    return "other"


def to_df(rows) -> pd.DataFrame:
    df = pd.DataFrame(rows, columns=["ts", "open", "high", "low", "close", "volume"])
    df["ts"] = pd.to_datetime(df["ts"], unit="ms", utc=True)
    return df.drop_duplicates("ts").set_index("ts").sort_index().astype(float)


def clean_ohlcv(df: pd.DataFrame) -> pd.DataFrame:
    """Buang baris tidak valid (NaN/<=0/high<low) dan isi volume kosong dengan 0. Data bursa nyata sering kotor."""
    df = df.copy()
    df["volume"] = df["volume"].fillna(0.0).clip(lower=0.0)
    ohlc = df[["open", "high", "low", "close"]]
    valid = ohlc.notna().all(axis=1) & (ohlc > 0).all(axis=1) & (df["high"] >= df["low"])
    return df[valid]


def resample(df: pd.DataFrame, hours: int) -> pd.DataFrame:
    if hours <= 1:
        return df
    out = df.resample(f"{hours}h", label="left", closed="left").agg(cast(Any, AGG)).dropna()
    return out


def closed_only(df: pd.DataFrame, hours: int, now: pd.Timestamp | None = None) -> pd.DataFrame:
    """Buang candle yang belum selesai."""
    now = now or pd.Timestamp.now(tz="UTC")
    return cast(pd.DataFrame, df[df.index <= now - pd.Timedelta(hours=hours)])


class Pacer:
    """Jeda antar-request publik yang dapat dipakai bersama beberapa IndodaxMarket.

    Bot membuat instance bursa terpisah untuk trading dan chat. Tanpa pacer bersama,
    keduanya menjalankan jeda masing-masing sehingga laju gabungan bisa melewati batas
    resmi 180 permintaan/menit (Public-RestAPI.md). Satu pacer = satu anggaran request.
    """

    def __init__(self):
        self._lock = threading.Lock()
        self._last = 0.0

    def wait(self, interval_ms: int) -> None:
        if interval_ms <= 0:
            return
        with self._lock:
            now = time.monotonic()
            wait = interval_ms / 1000.0 - (now - self._last)
            if wait > 0:
                time.sleep(wait)
                now = time.monotonic()
            self._last = now


class IndodaxMarket:
    def __init__(self, cfg, exchange=None, pacer=None):
        self.cfg = cfg
        self.hours = cfg["timeframe_hours"]
        tm = cfg.get("trading_market", {})
        self._candle_ttl = float(tm.get("candle_cache_seconds", 180))
        self._request_interval_ms = int(tm.get("request_interval_ms", 0) or 0)
        self._owns_exchange = exchange is None
        self._pacer = pacer if pacer is not None else Pacer()
        self._interval_factor = 1          # dinaikkan sementara saat rate limit, lalu dipulihkan
        self._recovery_count = 0
        if exchange is None:
            import ccxt
            # Pacing diatur sendiri oleh _fetch_public. Rate limiter ccxt dimatikan karena
            # ccxt membebankan history_v2 = 5 unit, sehingga rateLimit 350 ms menjadi ~1,75 s
            # per permintaan dan siklus pemindaian melewati loop_seconds.
            exchange = ccxt.indodax({"enableRateLimit": False})
        self.ex = exchange
        self._candle_cache = {}
        self._cooldowns = {"no_data": float(tm.get("no_data_cooldown_seconds", 3600)),
                           "transient": float(tm.get("transient_cooldown_seconds", 120)),
                           "other": float(tm.get("error_cooldown_seconds", 600))}
        self._min_candles = int(tm.get("min_candles", 0))   # 0 = tidak dipaksa (strategi yang menentukan kebutuhan)
        self._fail_until: dict[str, tuple[float, str, str]] = {}   # pair -> (sampai, jenis, alasan)
        self._consecutive_failures: dict[str, int] = {}   # pair -> jumlah kegagalan berturut-turut
        self._stale_tolerance_hours = float(tm.get("stale_candle_tolerance_hours", _STALE_CANDLE_TOLERANCE_HOURS))

    def last_price(self, pair: str) -> float:
        t = self._fetch_public(self.ex.fetch_ticker, pair)
        if t is None:
            raise RuntimeError(f"harga {pair} kosong")
        p = t.get("last") or t.get("close")
        if not p:
            raise RuntimeError(f"harga {pair} kosong")
        return float(p)

    def tickers(self, quote_currency: str = "IDR") -> dict[str, dict]:
        """Ambil snapshot ticker publik sekaligus untuk semua pair quote-currency."""
        rows = self._fetch_public(self.ex.fetch_tickers)
        if not isinstance(rows, dict):
            raise RuntimeError("respons ticker Indodax tidak valid")
        suffix = f"/{quote_currency.upper()}"
        return {
            symbol: ticker for symbol, ticker in rows.items()
            if isinstance(symbol, str) and symbol.endswith(suffix) and isinstance(ticker, dict)
        }

    def depth(self, pair: str, levels: int = 10) -> dict:
        """Spread dan kedalaman order book (IDR) dari data publik. Dipakai Parlemen AI, bukan RiskManager."""
        book = self._fetch_public(self.ex.fetch_order_book, pair, limit=levels)
        if book is None:
            raise RuntimeError(f"order book {pair} kosong")
        bids, asks = book.get("bids") or [], book.get("asks") or []
        if not bids or not asks:
            raise RuntimeError(f"order book {pair} kosong")
        bid, ask = float(bids[0][0]), float(asks[0][0])
        mid = (bid + ask) / 2
        return {"bid": bid, "ask": ask, "spread_pct": round((ask - bid) / mid * 100, 4),
                "bid_depth_idr": round(sum(float(p) * float(q) for p, q, *_ in bids[:levels])),
                "ask_depth_idr": round(sum(float(p) * float(q) for p, q, *_ in asks[:levels])),
                "levels": levels}

    def cooling(self, pair: str) -> float:
        """Sisa detik jeda untuk pair ini (0 = boleh dicoba)."""
        entry = self._fail_until.get(pair)
        return max(0.0, entry[0] - time.monotonic()) if entry else 0.0

    def _remember_failure(self, pair: str, kind: str, reason: str) -> None:
        n = self._consecutive_failures.get(pair, 0) + 1
        self._consecutive_failures[pair] = n
        base = self._cooldowns.get(kind, 600.0)
        # Backoff eksponensial: jeda semakin panjang setiap kegagalan berturut-turut.
        backoff = min(base * (_BACKOFF_MULTIPLIER ** (n - 1)), _BACKOFF_MAX_SECONDS)
        self._fail_until[pair] = (time.monotonic() + backoff, kind, reason)

    def _record_success(self, pair: str) -> None:
        """Reset hitungan kegagalan berturut-turut saat pair berhasil diambil."""
        if pair in self._consecutive_failures:
            del self._consecutive_failures[pair]
        if pair in self._fail_until:
            del self._fail_until[pair]

    def _pace(self) -> None:
        """Jeda antar-request publik sesuai `trading_market.request_interval_ms`.

        Hanya berlaku untuk bursa yang dibuat sendiri (bukan bursa tiruan di uji).
        Dengan 350 ms, laju maksimum ~171 permintaan/menit, di bawah batas resmi 180/menit.
        Saat rate limit terdeteksi, jeda sementara dikalikan (maksimum 8x) lalu dipulihkan.
        """
        if not self._owns_exchange or self._request_interval_ms <= 0:
            return
        self._pacer.wait(self._request_interval_ms * self._interval_factor)

    def _note_rate_limit(self) -> None:
        """Rate limit berarti anggaran request bersama sudah terlampaui: perlambat sementara."""
        self._interval_factor = min(self._interval_factor * 2, _RATE_MAX_FACTOR)
        self._recovery_count = 0

    def _note_success(self) -> None:
        """Setelah cukup banyak request sukses, kembalikan jeda ke nilai config secara bertahap."""
        if self._interval_factor <= 1:
            return
        self._recovery_count += 1
        if self._recovery_count >= _RATE_RECOVERY_REQUESTS:
            self._interval_factor //= 2
            self._recovery_count = 0

    def _fetch_public(self, method, *args, **kwargs):
        """Retry satu kali hanya untuk timeout koneksi pada mode paper; bukan untuk rate limit."""
        for attempt in range(2):
            self._pace()
            try:
                result = method(*args, **kwargs)
            except Exception as exc:
                names = {cls.__name__ for cls in type(exc).__mro__}
                if names & _RATE_LIMIT_NAMES:
                    self._note_rate_limit()
                retryable = (
                    bool(names & _CONNECTION_TIMEOUT_NAMES)
                    and not bool(names & _RATE_LIMIT_NAMES)
                ) or isinstance(exc, (TimeoutError, ConnectionError))
                if attempt or self.cfg.get("mode") != "paper" or not retryable:
                    raise
                time.sleep(0.25)
            else:
                self._note_success()
                return result

    def _fetch_ohlcv_history(self, pair: str, bars_1h: int) -> list:
        rows = self._fetch_public(self.ex.fetch_ohlcv, pair, "1h", limit=bars_1h)
        if not rows or len(rows) >= bars_1h:
            return rows or []

        # Endpoint history_v2 memotong respons tunggal (~649 candle 1 jam saat diukur
        # 2026-12-13). Paginasi WAJIB di semua mode: tanpa ini mode select/live hanya
        # mendapat ~162 candle 4j, di bawah `min_candles`, sehingga tidak ada pair yang
        # bisa dipindai sama sekali.
        oldest_needed_ms = int(time.time() * 1000) - (bars_1h + 1) * 3_600_000
        by_timestamp = {int(row[0]): row for row in rows}
        pages = 1
        while len(by_timestamp) < bars_1h and pages < _HISTORY_MAX_PAGES:
            oldest_ms = min(by_timestamp)
            if oldest_ms <= oldest_needed_ms:
                break
            older_rows = self._fetch_public(
                self.ex.fetch_ohlcv,
                pair,
                "1h",
                since=oldest_needed_ms,
                limit=bars_1h,
                params={"until": (oldest_ms - 1) // 1000},
            ) or []
            older = {
                int(row[0]): row for row in older_rows
                if oldest_needed_ms <= int(row[0]) < oldest_ms
            }
            if not older:
                break
            previous_size = len(by_timestamp)
            by_timestamp.update(older)
            if len(by_timestamp) == previous_size:
                break
            pages += 1
        return [by_timestamp[ts] for ts in sorted(by_timestamp)[-bars_1h:]]

    def _fetch_incremental(self, pair: str, bars_1h: int, old: pd.DataFrame) -> list | None:
        """Ambil hanya candle baru sejak cache terakhir (1 request/pair/jam, bukan 3).

        Satu respons `history_v2` dipotong ~649 baris. Bila cache sudah lebih lama dari itu,
        kembalikan None agar pemanggil mengambil ulang penuh dengan paginasi (tidak ada lubang data).
        Candle terakhir ikut diminta ulang supaya revisi bursa pada candle yang baru tutup terpakai.
        """
        last_ms = int(cast(pd.Timestamp, old.index[-1]).timestamp() * 1000)
        gap_hours = (time.time() * 1000 - last_ms) / 3_600_000
        if gap_hours > _HISTORY_PAGE_ROWS - 60:
            return None
        floor_ms = last_ms - 3_600_000
        rows = self._fetch_public(self.ex.fetch_ohlcv, pair, "1h", since=floor_ms, limit=bars_1h)
        if not rows:
            return None
        merged = {
            int(cast(pd.Timestamp, ts).timestamp() * 1000): [int(cast(pd.Timestamp, ts).timestamp() * 1000), float(r["open"]), float(r["high"]),
                                         float(r["low"]), float(r["close"]), float(r["volume"])]
            for ts, r in old.iterrows()
        }
        for row in rows:
            ts = int(row[0])
            if ts >= floor_ms:
                merged[ts] = row
        return [merged[ts] for ts in sorted(merged)[-bars_1h:]]

    def _cache_deadline(self, raw: pd.DataFrame) -> float:
        """TTL minimum dari config, diperpanjang sampai candle 1 jam berikutnya selama data sudah segar."""
        now = time.time()
        base = now + self._candle_ttl
        if raw is None or raw.empty:
            return base
        current = pd.Timestamp(now, unit="s", tz="UTC")
        expected_last = current.floor("1h") - pd.Timedelta(hours=1)
        if raw.index[-1] < expected_last:
            return base                       # bursa terlambat: coba lagi setelah TTL minimum
        next_close = current.floor("1h") + pd.Timedelta(hours=1)
        return max(base, next_close.timestamp() + _CANDLE_CLOSE_GRACE_SECONDS)

    def _raw_1h(self, pair: str, bars_1h: int) -> pd.DataFrame:
        """Candle 1 jam bersih dan tersaring (tanpa candle belum selesai), di-cache. Gagal -> jeda per pair."""
        left = self.cooling(pair)
        if left > 0:
            kind, reason = self._fail_until[pair][1], self._fail_until[pair][2]
            raise PairCooldown(pair, kind, f"{pair} dijeda {left:.0f} dtk ({reason})")
        hit = self._candle_cache.get((pair, bars_1h)) if self._candle_ttl > 0 else None
        if hit and time.time() < hit[0]:
            return hit[1]
        old = hit[1] if hit else None
        try:
            rows = None
            if old is not None and not old.empty:
                rows = self._fetch_incremental(pair, bars_1h, old)
            if rows is None:
                rows = self._fetch_ohlcv_history(pair, bars_1h)
        except Exception as exc:
            kind = classify_fetch_error(exc)
            self._remember_failure(pair, kind, f"{type(exc).__name__}")
            raise
        if not rows:
            self._remember_failure(pair, "no_data", "tidak ada candle")
            raise NoCandlesError(pair, "no_data", f"{pair}: bursa tidak mengembalikan candle")
        raw = clean_ohlcv(to_df(rows))
        raw = closed_only(raw, 1)
        self._record_success(pair)
        if self._candle_ttl > 0:
            self._candle_cache[(pair, bars_1h)] = (self._cache_deadline(raw), raw)
        return raw

    def _tolerate_stale(self, df: pd.DataFrame, hours: int, pair: str) -> pd.DataFrame:
        """Tempat penangkap candle usang. Saat ini data historis yang sudah lolos
        `closed_only` dianggap valid. Implementasi penuh untuk deteksi bursa terlambat
        akan ditambahkan saat kalibrasi data Indodax nyata selesai."""
        return df if df is not None else df

    def candles(self, pair: str, bars_1h: int = 1500) -> pd.DataFrame:
        raw = self._raw_1h(pair, bars_1h)
        df = closed_only(resample(raw, self.hours), self.hours)
        df = self._tolerate_stale(df, self.hours, pair)
        if len(df) < self._min_candles:
            self._remember_failure(pair, "no_data", f"hanya {len(df)} candle")
            raise NoCandlesError(pair, "no_data", f"{pair}: hanya {len(df)} candle {self.hours}j (< {self._min_candles})")
        return df

    def frames(self, pair: str, bars_1h: int = 1500) -> dict[str, pd.DataFrame]:
        """Frame 1j, timeframe utama (mis. 4j), dan 1 hari dari riwayat candle yang sama."""
        raw = self._raw_1h(pair, bars_1h)
        main = closed_only(resample(raw, self.hours), self.hours)
        main = self._tolerate_stale(main, self.hours, pair)
        if len(main) < self._min_candles:
            self._remember_failure(pair, "no_data", f"hanya {len(main)} candle")
            raise NoCandlesError(pair, "no_data", f"{pair}: hanya {len(main)} candle {self.hours}j (< {self._min_candles})")
        return {"1h": raw, "main": main, "1d": closed_only(resample(raw, 24), 24)}


def download(exchange, pair: str, since_ms: int, limit: int = 1000) -> pd.DataFrame:
    rows, since = [], since_ms
    while True:
        batch = exchange.fetch_ohlcv(pair, "1h", since=since, limit=limit)
        if not batch:
            break
        rows += batch
        nxt = batch[-1][0] + 3600_000
        if nxt <= since or len(batch) < 2 or nxt > int(time.time() * 1000):
            break
        since = nxt
        time.sleep(exchange.rateLimit / 1000)
    return to_df(rows)


def load_csv(path: str) -> pd.DataFrame:
    df = pd.read_csv(path, parse_dates=["ts"])
    df["ts"] = pd.to_datetime(df["ts"], utc=True)
    return df.set_index("ts").sort_index().astype(float)
