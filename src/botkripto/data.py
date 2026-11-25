"""Data pasar Indodax via ccxt (publik, tanpa kunci) + resample + CSV."""
import time
import pandas as pd

AGG = {"open": "first", "high": "max", "low": "min", "close": "last", "volume": "sum"}


def to_df(rows) -> pd.DataFrame:
    df = pd.DataFrame(rows, columns=["ts", "open", "high", "low", "close", "volume"])
    df["ts"] = pd.to_datetime(df["ts"], unit="ms", utc=True)
    return df.drop_duplicates("ts").set_index("ts").sort_index().astype(float)


def resample(df: pd.DataFrame, hours: int) -> pd.DataFrame:
    if hours <= 1:
        return df
    out = df.resample(f"{hours}h", label="left", closed="left").agg(AGG).dropna()
    return out


def closed_only(df: pd.DataFrame, hours: int, now: pd.Timestamp | None = None) -> pd.DataFrame:
    """Buang candle yang belum selesai."""
    now = now or pd.Timestamp.now(tz="UTC")
    return df[df.index + pd.Timedelta(hours=hours) <= now]


class IndodaxMarket:
    def __init__(self, cfg, exchange=None):
        if exchange is None:
            import ccxt
            exchange = ccxt.indodax({"enableRateLimit": True})
        self.ex = exchange
        self.hours = cfg["timeframe_hours"]
        self._candle_cache = {}
        self._candle_ttl = float(cfg.get("trading_market", {}).get("candle_cache_seconds", 180))

    def last_price(self, pair: str) -> float:
        t = self.ex.fetch_ticker(pair)
        p = t.get("last") or t.get("close")
        if not p:
            raise RuntimeError(f"harga {pair} kosong")
        return float(p)

    def tickers(self, quote_currency: str = "IDR") -> dict[str, dict]:
        """Ambil snapshot ticker publik sekaligus untuk semua pair quote-currency."""
        rows = self.ex.fetch_tickers()
        if not isinstance(rows, dict):
            raise RuntimeError("respons ticker Indodax tidak valid")
        suffix = f"/{quote_currency.upper()}"
        return {
            symbol: ticker for symbol, ticker in rows.items()
            if isinstance(symbol, str) and symbol.endswith(suffix) and isinstance(ticker, dict)
        }

    def depth(self, pair: str, levels: int = 10) -> dict:
        """Spread dan kedalaman order book (IDR) dari data publik. Dipakai Parlemen AI, bukan RiskManager."""
        book = self.ex.fetch_order_book(pair, limit=levels)
        bids, asks = book.get("bids") or [], book.get("asks") or []
        if not bids or not asks:
            raise RuntimeError(f"order book {pair} kosong")
        bid, ask = float(bids[0][0]), float(asks[0][0])
        mid = (bid + ask) / 2
        return {"bid": bid, "ask": ask, "spread_pct": round((ask - bid) / mid * 100, 4),
                "bid_depth_idr": round(sum(float(p) * float(q) for p, q, *_ in bids[:levels])),
                "ask_depth_idr": round(sum(float(p) * float(q) for p, q, *_ in asks[:levels])),
                "levels": levels}

    def candles(self, pair: str, bars_1h: int = 1500) -> pd.DataFrame:
        if self._candle_ttl > 0:
            hit = self._candle_cache.get((pair, bars_1h))
            if hit and time.monotonic() - hit[0] < self._candle_ttl:
                return hit[1]
        rows = self.ex.fetch_ohlcv(pair, "1h", limit=bars_1h)
        if not rows:
            raise RuntimeError(f"candle {pair} kosong")
        df = closed_only(resample(to_df(rows), self.hours), self.hours)
        if self._candle_ttl > 0:
            self._candle_cache[(pair, bars_1h)] = (time.monotonic(), df)
        return df


def download(exchange, pair: str, since_ms: int, limit: int = 1000) -> pd.DataFrame:
    rows, since = [], since_ms
    while True:
        batch = exchange.fetch_ohlcv(pair, "1h", since=since, limit=limit)
        if not batch:
            break
        rows += batch
        nxt = batch[-1][0] + 3600_000
        if nxt <= since or len(batch) < 2:
            break
        since = nxt
        time.sleep(exchange.rateLimit / 1000)
    return to_df(rows)


def load_csv(path: str) -> pd.DataFrame:
    df = pd.read_csv(path, parse_dates=["ts"])
    df["ts"] = pd.to_datetime(df["ts"], utc=True)
    return df.set_index("ts").sort_index().astype(float)
