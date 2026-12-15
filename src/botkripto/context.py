"""Konteks tambahan: berita (RSS), Fear & Greed, harga pembanding. Semua tahan-gagal."""
import concurrent.futures as cf
import math
import re
import time
from copy import deepcopy
from datetime import datetime, timezone
import xml.etree.ElementTree as ET
from email.utils import parsedate_to_datetime
import requests

UA = {"User-Agent": "botkripto/0.1"}
COINGECKO = "https://api.coingecko.com/api/v3"
_CG_CACHE_TTL = 60
_cg_market_cache = {}
_cg_search_cache = {}
_cg_price_cache = {}


def _number_or_none(value):
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return number if math.isfinite(number) else None


def coingecko_top_markets(limit: int = 100, timeout: int = 10) -> dict:
    """Snapshot top assets by market cap; cached briefly to respect public API limits."""
    limit = min(max(limit, 1), 100)
    cached = _cg_market_cache.get(limit)
    if cached and time.monotonic() - cached[0] < _CG_CACHE_TTL:
        return deepcopy(cached[1])
    try:
        response = requests.get(
            f"{COINGECKO}/coins/markets",
            params={"vs_currency": "idr", "order": "market_cap_desc", "per_page": limit,
                    "page": 1, "sparkline": "false", "price_change_percentage": "24h"},
            timeout=timeout, headers=UA,
        )
        response.raise_for_status()
        payload = response.json()
        if not isinstance(payload, list):
            raise ValueError("format CoinGecko markets tidak valid")
        markets = []
        for item in payload:
            if not isinstance(item, dict) or not item.get("id"):
                continue
            markets.append({
                "id": str(item["id"]),
                "name": str(item.get("name") or ""),
                "symbol": str(item.get("symbol") or "").upper(),
                "market_cap_rank": item.get("market_cap_rank"),
                "price_idr": _number_or_none(item.get("current_price")),
                "change_24h_pct": _number_or_none(item.get("price_change_percentage_24h")),
                "volume_24h_idr": _number_or_none(item.get("total_volume")),
                "market_cap_idr": _number_or_none(item.get("market_cap")),
                "last_updated": item.get("last_updated"),
            })
        result = {
            "source": "CoinGecko",
            "as_of_utc": datetime.now(timezone.utc).isoformat(),
            "markets": markets,
        }
        _cg_market_cache[limit] = (time.monotonic(), result)
        return deepcopy(result)
    except (requests.RequestException, ValueError, TypeError) as exc:
        if cached:  # lebih baik data basi yang diberi label daripada tidak ada sama sekali
            stale = deepcopy(cached[1])
            stale["stale"] = True
            stale["stale_age_seconds"] = round(time.monotonic() - cached[0])
            stale["refresh_error"] = type(exc).__name__
            return stale
        return {"source": "CoinGecko", "unavailable": type(exc).__name__, "markets": []}


def _coingecko_search(query: str, timeout: int) -> list[dict]:
    cached = _cg_search_cache.get(query)
    if cached and time.monotonic() - cached[0] < _CG_CACHE_TTL:
        return deepcopy(cached[1])
    response = requests.get(f"{COINGECKO}/search", params={"query": query},
                            timeout=timeout, headers=UA)
    response.raise_for_status()
    payload = response.json()
    if not isinstance(payload, dict) or not isinstance(payload.get("coins"), list):
        raise ValueError("format CoinGecko search tidak valid")
    coins = []
    for coin in payload["coins"]:
        if not isinstance(coin, dict) or not coin.get("id"):
            continue
        coins.append({
            "id": str(coin["id"]),
            "name": str(coin.get("name") or ""),
            "symbol": str(coin.get("symbol") or "").upper(),
            "market_cap_rank": coin.get("market_cap_rank"),
        })
    _cg_search_cache[query] = (time.monotonic(), coins)
    return deepcopy(coins)


def coingecko_coin_lookup(query: str, timeout: int = 10) -> dict:
    """Resolve an explicitly mentioned coin and fetch its public IDR/24h quote."""
    term = re.sub(r"[^a-zA-Z0-9 -]", "", query).strip().lower()[:64]
    if len(term) < 2:
        return {"source": "CoinGecko", "query": term, "matches": []}
    cache_key = term
    cached = _cg_price_cache.get(cache_key)
    if cached and time.monotonic() - cached[0] < _CG_CACHE_TTL:
        return deepcopy(cached[1])
    try:
        matches = [
            coin for coin in _coingecko_search(term, timeout)
            if coin["symbol"].lower() == term or coin["name"].strip().lower() == term
        ]
        def _coin_sort_key(coin):
            rank = _number_or_none(coin["market_cap_rank"])
            return rank if rank is not None else float("inf")

        matches.sort(key=_coin_sort_key)
        matches = matches[:5]
        if not matches:
            return {"source": "CoinGecko", "query": term, "matches": []}
        ids = ",".join(coin["id"] for coin in matches)
        response = requests.get(
            f"{COINGECKO}/simple/price",
            params={"ids": ids, "vs_currencies": "idr,usd", "include_market_cap": "true",
                    "include_24hr_vol": "true", "include_24hr_change": "true"},
            timeout=timeout, headers=UA,
        )
        response.raise_for_status()
        payload = response.json()
        if not isinstance(payload, dict):
            raise ValueError("format CoinGecko price tidak valid")
        result_matches = []
        for coin in matches:
            price = payload.get(coin["id"]) or {}
            if not isinstance(price, dict):
                price = {}
            result_matches.append({
                **coin,
                "price_idr": _number_or_none(price.get("idr")),
                "price_usd": _number_or_none(price.get("usd")),
                "change_24h_pct_idr": _number_or_none(price.get("idr_24h_change")),
                "volume_24h_idr": _number_or_none(price.get("idr_24h_vol")),
                "market_cap_idr": _number_or_none(price.get("idr_market_cap")),
            })
        result = {
            "source": "CoinGecko",
            "as_of_utc": datetime.now(timezone.utc).isoformat(),
            "query": term,
            "matches": result_matches,
        }
        _cg_price_cache[cache_key] = (time.monotonic(), result)
        return deepcopy(result)
    except (requests.RequestException, ValueError, TypeError) as exc:
        return {"source": "CoinGecko", "query": term, "unavailable": type(exc).__name__, "matches": []}


def fear_greed(timeout=10):
    try:
        j = requests.get("https://api.alternative.me/fng/?limit=1", timeout=timeout, headers=UA).json()
        d = j["data"][0]
        return {"value": int(d["value"]), "label": d["value_classification"]}
    except Exception:
        return None


def btc_usd(timeout=10):
    try:
        j = requests.get("https://api.coingecko.com/api/v3/simple/price",
                         params={"ids": "bitcoin", "vs_currencies": "usd", "include_24hr_change": "true"},
                         timeout=timeout, headers=UA).json()
        return {"usd": j["bitcoin"]["usd"], "chg24h_pct": j["bitcoin"].get("usd_24h_change")}
    except Exception:
        return None


def parse_rss(xml_text: str, source: str) -> list[dict]:
    items = []
    root = ET.fromstring(xml_text)
    for it in root.iter("item"):
        title = (it.findtext("title") or "").strip()
        pub = it.findtext("pubDate")
        try:
            ts = parsedate_to_datetime(pub).timestamp() if pub else None
        except Exception:
            ts = None
        if title:
            items.append({"title": title, "source": source, "ts": ts})
    return items


def news(cfg: dict, now: float | None = None, timeout=10) -> dict:
    n = cfg["news"]
    now = now or time.time()
    out, ok, fail = [], 0, 0

    def fetch(url):
        r = requests.get(url, timeout=timeout, headers=UA)
        r.raise_for_status()
        return parse_rss(r.text, url.split("/")[2])

    feeds = list(n["feeds"])
    if feeds:
        with cf.ThreadPoolExecutor(max_workers=len(feeds)) as pool:
            for fut in [pool.submit(fetch, url) for url in feeds]:
                try:
                    out += fut.result()
                    ok += 1
                except Exception:
                    fail += 1
    return filter_news(out, n, now, ok, fail)


def filter_news(items, n, now, ok=1, fail=0) -> dict:
    kws = [k.lower() for k in n["keywords"]]
    flags_words = [w.lower() for w in n["hard_flag_words"]]
    max_age = n["max_age_hours"] * 3600
    keep, flags = [], set()
    for it in sorted(items, key=lambda x: x["ts"] or 0, reverse=True):
        if it["ts"] and now - it["ts"] > max_age:
            continue
        t = it["title"].lower()
        words = set(re.findall(r"[a-z0-9]+", t))
        if not any(k in t for k in kws):
            continue
        keep.append(it)
        flags |= {w for w in flags_words if w in words}
    return {"headlines": keep[: n["max_headlines"]], "hard_flags": sorted(flags),
            "feeds_ok": ok, "feeds_failed": fail}


_gather_cache: dict = {"ts": 0.0, "value": None}


def gather(cfg: dict, ttl: float = 0) -> dict:
    """Konteks eksternal (berita, Fear&Greed, BTC/USD) diambil paralel.

    ttl>0 dipakai chat agar pertanyaan beruntun tidak memanggil ulang semua sumber; jalur
    keputusan trading memakai ttl=0 (selalu segar). Hasil gagal tidak disimpan di cache.
    """
    now = time.monotonic()
    if ttl and _gather_cache["value"] is not None and now - _gather_cache["ts"] < ttl:
        out = deepcopy(_gather_cache["value"])
        out["cache_age_seconds"] = round(now - _gather_cache["ts"])
        return out
    with cf.ThreadPoolExecutor(max_workers=3) as pool:
        f_news, f_fng, f_btc = pool.submit(news, cfg), pool.submit(fear_greed), pool.submit(btc_usd)
        result = {"fear_greed": f_fng.result(), "btc_usd": f_btc.result(), **f_news.result()}
    result["as_of_utc"] = datetime.now(timezone.utc).isoformat()
    if ttl and (result["fear_greed"] is not None or result.get("feeds_ok")):
        _gather_cache.update(ts=time.monotonic(), value=deepcopy(result))
    return result
