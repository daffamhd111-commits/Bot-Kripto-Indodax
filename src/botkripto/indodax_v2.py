"""Klien Indodax Trade API 2.0 (TAPI v2) murni: penandatangan HMAC, kuantisasi Decimal, dan idempotensi.

Tanpa ccxt dan tanpa akses database langsung. Seluruh pesan galat melewati redaksi rahasia.
"""
from __future__ import annotations

import hashlib
import hmac
import os
import re
import secrets
import ssl
import threading
import time
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation, ROUND_DOWN
from email.utils import parsedate_to_datetime
from urllib.parse import urlencode, urlsplit
from urllib.request import getproxies

import httpx
import truststore

from . import security
from .broker import OrderStatusUnknown

_CLIENT_ID_RE = re.compile(r"^[A-Za-z0-9_-]{1,36}$")


# ----------------------------------------------------------------------------- hierarki galat
class IndodaxError(RuntimeError):
    """Galat dasar adaptor Indodax TAPI v2."""

    def __init__(self, message: str, code: int | None = None, status: int | None = None):
        self.code = code
        self.status = status
        super().__init__(security.redact(message, limit=300))


class AuthError(IndodaxError):
    pass


class PermissionDeniedError(IndodaxError):
    pass


class ClockSkewError(IndodaxError):
    pass


class RateLimitError(IndodaxError):
    def __init__(self, message: str, retry_after: float | None = None, code: int | None = None, status: int | None = 429):
        self.retry_after = retry_after
        super().__init__(message, code=code, status=status)


class InsufficientBalanceError(IndodaxError):
    pass


class OrderRejectedError(IndodaxError):
    pass


class OrderNotFoundError(IndodaxError):
    pass


class NetworkError(IndodaxError):
    pass


# ----------------------------------------------------------------------------- simbol, kuantisasi, ID
def to_v2_symbol(pair: str) -> str:
    """Konversi simbol internal ('BTC/IDR') ke simbol TAPI v2 ('btcidr'). Tolak non-IDR."""
    raw = str(pair or "").strip().upper()
    if "/" not in raw:
        raise OrderRejectedError(f"format pasangan tidak valid: {pair!r}")
    base, quote = raw.split("/", 1)
    if quote != "IDR" or not base.isalnum():
        raise OrderRejectedError(f"hanya pasangan /IDR yang didukung, bukan {pair!r}")
    return f"{base}{quote}".lower()


def from_v2_symbol(symbol: str) -> str:
    """Konversi simbol TAPI v2 ('btcidr' / 'BTCIDR') ke simbol internal ('BTC/IDR')."""
    raw = str(symbol or "").strip().upper()
    if not raw.endswith("IDR") or len(raw) < 4:
        raise OrderRejectedError(f"simbol V2 bukan pasangan IDR: {symbol!r}")
    return f"{raw[:-3]}/IDR"


def step_from_precision(precision: int | float | Decimal | str) -> Decimal:
    """Ubah presisi ccxt/bursa (jumlah desimal int atau ukuran tick) menjadi step Decimal."""
    if isinstance(precision, int) and not isinstance(precision, bool):
        return Decimal("1") if precision <= 0 else Decimal(f"1e-{precision}")
    d = Decimal(str(precision))
    if d <= 0:
        raise ValueError("step presisi harus positif")
    if d >= 1 and d == d.to_integral_value() and not isinstance(precision, str):
        # ccxt kadang memberi float integer untuk jumlah desimal (mis. 8.0)
        return Decimal("1") if int(d) <= 0 else Decimal(f"1e-{int(d)}")
    return d


def quantize_down(value: Decimal | str | float | int, step: Decimal | str | int) -> Decimal:
    """Kuantisasi ke bawah sesuai kelipatan `step` menggunakan Decimal (tanpa float/notasi ilmiah)."""
    try:
        d_val = value if isinstance(value, Decimal) else Decimal(str(value))
        d_step = step if isinstance(step, Decimal) else step_from_precision(step)
    except (InvalidOperation, ValueError) as exc:
        raise OrderRejectedError(f"angka tidak valid untuk kuantisasi: {exc}") from exc
    if d_step <= 0:
        raise OrderRejectedError("step kuantisasi harus positif")
    units = (d_val / d_step).to_integral_value(rounding=ROUND_DOWN)
    return units * d_step


def format_decimal(value: Decimal) -> str:
    """Format Decimal menjadi string desimal murni tanpa notasi ilmiah."""
    s = format(value.normalize(), "f")
    if "." in s:
        s = s.rstrip("0").rstrip(".")
    return s or "0"


def make_client_order_id(now_ms: int) -> str:
    """Buat clientOrderId unik <= 36 karakter ([A-Za-z0-9_-])."""
    cid = f"bk-{int(now_ms)}-{secrets.token_hex(3)}"
    if not _CLIENT_ID_RE.match(cid):
        raise ValueError("clientOrderId tidak memenuhi aturan karakter")
    return cid


# ----------------------------------------------------------------------------- penandatangan
def sign(secret: str, total_params: str, algorithm: str = "sha256") -> str:
    """Hitung tanda tangan HMAC heksadesimal (sha256 untuk V2, sha512 untuk legacy)."""
    alg = algorithm.strip().lower()
    if alg == "sha256":
        digest = hashlib.sha256
    elif alg == "sha512":
        digest = hashlib.sha512
    else:
        raise ValueError(f"algoritma tanda tangan tidak didukung: {algorithm!r}")
    return hmac.new(secret.encode("utf-8"), total_params.encode("utf-8"), digest).hexdigest()


@dataclass(frozen=True)
class PreparedRequest:
    method: str
    url: str
    headers: dict[str, str]
    body: str
    query_string: str
    total_params: str


def build_signed_request(
    base_url: str,
    api_key: str,
    secret_key: str,
    algorithm: str,
    method: str,
    path: str,
    params: dict | None = None,
    now_ms: int | None = None,
    recv_window: int = 5000,
) -> PreparedRequest:
    """Bangun permintaan TAPI v2 bertanda tangan dengan payload persis sama dengan yang dikirim."""
    clean_base = str(base_url or "").strip().rstrip("/")
    if not clean_base or not security.is_safe_base_url(clean_base):
        raise IndodaxError("URL Indodax V2 wajib menggunakan HTTPS")
    if not api_key or not secret_key:
        raise AuthError("INDODAX_API_KEY / INDODAX_API_SECRET belum diisi")
    http_method = method.strip().upper()
    clean_path = "/" + path.lstrip("/")

    ordered: list[tuple[str, str]] = []
    seen: set[str] = set()
    for k, v in (params or {}).items():
        if v is None:
            continue
        key = str(k)
        seen.add(key)
        ordered.append((key, str(v)))
    if "timestamp" not in seen:
        ts = int(now_ms if now_ms is not None else time.time() * 1000)
        ordered.append(("timestamp", str(ts)))
    if "recvWindow" not in seen and recv_window:
        ordered.append(("recvWindow", str(int(recv_window))))

    encoded = urlencode(ordered)
    sig = sign(secret_key, encoded, algorithm)
    headers = {
        "Accept": "application/json",
        "X-APIKEY": api_key,
        "Sign": sig,
    }
    if http_method in ("GET", "DELETE"):
        url = f"{clean_base}{clean_path}?{encoded}" if encoded else f"{clean_base}{clean_path}"
        return PreparedRequest(http_method, url, headers, "", encoded, encoded)
    if http_method == "POST":
        headers["Content-Type"] = "application/x-www-form-urlencoded"
        url = f"{clean_base}{clean_path}"
        return PreparedRequest(http_method, url, headers, encoded, "", encoded)
    raise ValueError(f"metode HTTP tidak didukung: {method!r}")


# ----------------------------------------------------------------------------- klien HTTP
def _no_proxy_match(host: str, port: int, no_proxy: str) -> bool:
    for entry in no_proxy.split(","):
        entry = entry.strip().lower()
        if not entry:
            continue
        if entry == "*":
            return True
        if ":" in entry and not entry.startswith("["):
            entry, port_text = entry.rsplit(":", 1)
            if port_text.isdigit() and int(port_text) != port:
                continue
        entry = entry.lstrip(".")
        if host.lower() == entry or host.lower().endswith("." + entry):
            return True
    return False


def _proxy_for(base_url: str) -> str | None:
    parsed = urlsplit(base_url)
    proxies = getproxies()
    proxy = proxies.get(parsed.scheme) or proxies.get("all")
    no_proxy = os.environ.get("NO_PROXY") or os.environ.get("no_proxy") or proxies.get("no", "")
    if proxy and parsed.hostname and _no_proxy_match(parsed.hostname, parsed.port or 443, no_proxy):
        return None
    return proxy


class IndodaxV2Client:
    """Klien HTTP Indodax TAPI v2 dengan pembatas laju, cek jam, dan pemetaan galat."""

    def __init__(
        self,
        base_url: str,
        api_key: str,
        secret_key: str,
        signature_alg: str = "sha256",
        recv_window_ms: int = 5000,
        max_clock_skew_ms: int = 2000,
        timeout_seconds: float = 10.0,
        time_provider=None,
        sleep_fn=time.sleep,
        transport: httpx.BaseTransport | None = None,
        min_poll_interval: float = 1.0,
        force_ipv4: bool | None = None,
        use_system_ssl: bool | None = None,
    ):
        clean_base = str(base_url or "").strip().rstrip("/")
        if not clean_base or not security.is_safe_base_url(clean_base):
            raise IndodaxError("v2_base_url Indodax wajib HTTPS dan tidak boleh kosong")
        if not signature_alg or signature_alg.strip().lower() not in ("sha256", "sha512"):
            raise IndodaxError("v2_signature harus sha256 atau sha512")
        self.base_url = clean_base
        self.api_key = api_key
        self.secret_key = secret_key
        self.signature_alg = signature_alg.strip().lower()
        self.recv_window_ms = int(recv_window_ms)
        self.max_clock_skew_ms = int(max_clock_skew_ms)
        self.timeout_seconds = max(1.0, float(timeout_seconds))
        self.time_provider = time_provider or (lambda: int(time.time() * 1000))
        self.sleep_fn = sleep_fn
        self.min_poll_interval = max(0.0, float(min_poll_interval))
        self.force_ipv4 = (
            os.environ.get("FORCE_IPV4", "true").lower() == "true" if force_ipv4 is None else force_ipv4
        )
        self.use_system_ssl = (
            os.environ.get("USE_SYSTEM_SSL", "true").lower() == "true" if use_system_ssl is None else use_system_ssl
        )
        self._lock = threading.Lock()
        self._last_call: dict[str, float] = {}
        self._blocked_until: float = 0.0
        self._client = self._build_client(transport)

    def _build_client(self, transport: httpx.BaseTransport | None) -> httpx.Client:
        if transport is None:
            ssl_ctx = (
                truststore.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
                if self.use_system_ssl
                else ssl.create_default_context()
            )
            transport = httpx.HTTPTransport(
                local_address="0.0.0.0" if self.force_ipv4 else None,
                retries=0,
                verify=ssl_ctx,
                proxy=_proxy_for(self.base_url),
            )
        return httpx.Client(
            transport=transport,
            timeout=httpx.Timeout(self.timeout_seconds, connect=min(8.0, self.timeout_seconds)),
            trust_env=True,
        )

    def close(self) -> None:
        self._client.close()

    def _redact_secret_text(self, text: str) -> str:
        out = str(text or "")
        for s in (self.api_key, self.secret_key):
            if s:
                out = out.replace(s, "[redacted]")
        return security.redact(out, limit=280)

    def _throttle(self, bucket: str) -> None:
        with self._lock:
            now_mono = time.monotonic()
            if self._blocked_until > now_mono:
                wait = self._blocked_until - now_mono
                self.sleep_fn(wait)
                now_mono = time.monotonic()
            if self.min_poll_interval > 0:
                last = self._last_call.get(bucket)
                if last is not None:
                    gap = self.min_poll_interval - (now_mono - last)
                    if gap > 0:
                        self.sleep_fn(gap)
            self._last_call[bucket] = time.monotonic()

    def _check_clock_header(self, resp: httpx.Response, sent_ms: int) -> None:
        date_hdr = resp.headers.get("Date") or resp.headers.get("date")
        if not date_hdr:
            return
        try:
            server_ms = int(parsedate_to_datetime(date_hdr).timestamp() * 1000)
        except Exception:
            return
        skew = abs(server_ms - sent_ms)
        if skew > self.max_clock_skew_ms:
            raise ClockSkewError(
                f"Jam komputer berbeda dari server Indodax lebih dari {self.max_clock_skew_ms} ms "
                f"(selisih ~{skew} ms). Sinkronkan jam Windows (Settings > Time & language > Sync now).",
                status=resp.status_code,
            )

    def _map_error(self, resp: httpx.Response, payload) -> IndodaxError:
        status = resp.status_code
        code = payload.get("code") if isinstance(payload, dict) else None
        raw_msg = payload.get("msg") if isinstance(payload, dict) else resp.text
        msg = self._redact_secret_text(str(raw_msg or f"HTTP {status}"))

        if status == 429 or code == -1003:
            ra_raw = resp.headers.get("Retry-After")
            try:
                ra = float(ra_raw) if ra_raw is not None else 2.0
            except ValueError:
                ra = 2.0
            with self._lock:
                self._blocked_until = max(self._blocked_until, time.monotonic() + min(ra, 60.0))
            return RateLimitError(f"batas laju Indodax terlampaui: {msg}", retry_after=ra, code=code, status=status)
        if code == -1021:
            return ClockSkewError(
                f"Jam komputer berbeda dari server Indodax lebih dari {self.max_clock_skew_ms} ms. "
                "Sinkronkan jam Windows (Settings > Time & language > Sync now).",
                code=code,
                status=status,
            )
        if status == 403 or code == -2015:
            return PermissionDeniedError(
                f"Akses ditolak Indodax V2 ({msg}). Pastikan kunci API versi V2 dan izin View/Reading serta Spot Trading aktif.",
                code=code,
                status=status,
            )
        if status == 401 or code in (-1002, -1022, -2014):
            return AuthError(f"Autentikasi Indodax V2 gagal: {msg}", code=code, status=status)
        if status == 404 or code in (-2013, 1112):
            return OrderNotFoundError(f"Order tidak ditemukan: {msg}", code=code, status=status)
        if code == -2010 and any(w in msg.lower() for w in ("insufficient", "balance", "saldo")):
            return InsufficientBalanceError(f"Saldo tidak mencukupi: {msg}", code=code, status=status)
        if status == 400 or (isinstance(code, int) and code < 0 and code != -1001):
            return OrderRejectedError(f"Permintaan/order ditolak Indodax: {msg}", code=code, status=status)
        if status >= 500 or code == -1001:
            return NetworkError(f"Galat server Indodax HTTP {status}: {msg}", code=code, status=status)
        return IndodaxError(f"Galat Indodax HTTP {status}: {msg}", code=code, status=status)

    def _request(self, method: str, path: str, params: dict | None = None, bucket: str | None = None):
        http_method = method.strip().upper()
        max_attempts = 2 if http_method == "GET" else 1
        last_exc: Exception | None = None

        for attempt in range(max_attempts):
            self._throttle(bucket or f"{http_method}:{path}")
            sent_ms = int(self.time_provider())
            prep = build_signed_request(
                self.base_url, self.api_key, self.secret_key, self.signature_alg,
                http_method, path, params=params, now_ms=sent_ms, recv_window=self.recv_window_ms,
            )
            try:
                resp = self._client.request(
                    prep.method,
                    prep.url,
                    headers=prep.headers,
                    content=prep.body.encode("utf-8") if prep.body else None,
                )
            except httpx.HTTPError as exc:
                last_exc = NetworkError(f"koneksi Indodax gagal ({type(exc).__name__}): {self._redact_secret_text(str(exc))}")
                if attempt + 1 < max_attempts:
                    self.sleep_fn(0.5)
                    continue
                raise last_exc from exc

            self._check_clock_header(resp, sent_ms)
            try:
                payload = resp.json()
            except ValueError:
                payload = None

            if resp.status_code >= 400 or (isinstance(payload, dict) and isinstance(payload.get("code"), int) and payload["code"] < 0):
                err = self._map_error(resp, payload)
                if http_method == "GET" and isinstance(err, NetworkError) and attempt + 1 < max_attempts:
                    last_exc = err
                    self.sleep_fn(0.5)
                    continue
                raise err

            if payload is None:
                raise NetworkError(f"respons Indodax bukan JSON valid (HTTP {resp.status_code})", status=resp.status_code)
            return payload

        assert last_exc is not None
        raise last_exc

    # ------------------------------------------------------------------------- endpoint baca-saja
    def get_balances(self, omit_zero: bool = False) -> dict:
        params = {"omitZeroBalances": "true"} if omit_zero else {}
        return self._request("GET", "/api/v2/account", params=params, bucket="account")

    def open_orders(self, pair: str | None = None) -> list[dict]:
        params = {"symbol": to_v2_symbol(pair)} if pair else {}
        data = self._request("GET", "/api/v2/openOrders", params=params, bucket="openOrders")
        return data if isinstance(data, list) else data.get("data", [])

    def get_order(self, pair: str, order_id: str | int | None = None, client_order_id: str | None = None) -> dict:
        params: dict[str, str] = {"symbol": to_v2_symbol(pair)}
        if order_id is not None:
            params["orderId"] = str(order_id)
        elif client_order_id is not None:
            params["origClientOrderId"] = str(client_order_id)
        else:
            raise ValueError("order_id atau client_order_id wajib diisi")
        return self._request("GET", "/api/v2/order", params=params, bucket="get_order")

    def order_histories(self, pair: str, limit: int = 100) -> list[dict]:
        params = {"symbol": to_v2_symbol(pair), "limit": int(limit)}
        res = self._request("GET", "/api/v2/order/histories", params=params, bucket="order_histories")
        return res.get("data", []) if isinstance(res, dict) else res

    def my_trades(
        self,
        pair: str,
        order_id: str | None = None,
        client_order_id: str | None = None,
        limit: int = 500,
    ) -> list[dict]:
        params: dict[str, object] = {"symbol": to_v2_symbol(pair), "limit": int(limit)}
        if order_id is not None:
            params["orderId"] = str(order_id)
        if client_order_id is not None:
            params["clientOrderId"] = str(client_order_id)
        res = self._request("GET", "/api/v2/myTrades", params=params, bucket="myTrades")
        return res.get("data", []) if isinstance(res, dict) else res

    # ------------------------------------------------------------------------- buat & batal order
    def create_order(
        self,
        pair: str,
        side: str,
        price: Decimal,
        quantity: Decimal,
        client_order_id: str,
        time_in_force: str = "GTC",
        stp_mode: str = "EXPIRE_MAKER",
    ) -> dict:
        if not _CLIENT_ID_RE.match(client_order_id):
            raise OrderRejectedError("clientOrderId tidak valid")
        if price <= 0 or quantity <= 0:
            raise OrderRejectedError("harga dan jumlah order harus positif")
        params = {
            "symbol": to_v2_symbol(pair),
            "side": side.strip().upper(),
            "type": "LIMIT",
            "price": format_decimal(price),
            "quantity": format_decimal(quantity),
            "newClientOrderId": client_order_id,
            "timeInForce": time_in_force,
            "selfTradePreventionMode": stp_mode,
        }
        return self._request("POST", "/api/v2/order", params=params, bucket=f"order:{params['symbol']}")

    def cancel_order(self, pair: str, order_id: str | int | None = None, client_order_id: str | None = None) -> dict:
        params: dict[str, str] = {"symbol": to_v2_symbol(pair)}
        if order_id is not None:
            params["orderId"] = str(order_id)
        elif client_order_id is not None:
            params["origClientOrderId"] = str(client_order_id)
        else:
            raise ValueError("order_id atau client_order_id wajib diisi")
        return self._request("DELETE", "/api/v2/order", params=params, bucket=f"cancel:{params['symbol']}")

    def create_order_idempotent(
        self,
        pair: str,
        side: str,
        price: Decimal,
        quantity: Decimal,
        audit_log=None,
    ) -> dict:
        """Buat order dengan clientOrderId unik; jika POST gagal jaringan/5xx, cek status sebelum HALT."""
        cid = make_client_order_id(int(self.time_provider()))
        if audit_log is not None:
            audit_log(pair, "v2_order_intent", {
                "clientOrderId": cid, "side": side.upper(),
                "price": format_decimal(price), "quantity": format_decimal(quantity),
            })
        try:
            return self.create_order(pair, side, price, quantity, cid)
        except NetworkError as exc:
            # 5.6: Jangan kirim ulang POST! Cek status lewat origClientOrderId maks 3x, jeda 2 detik.
            for attempt in range(3):
                if attempt > 0:
                    self.sleep_fn(2.0)
                try:
                    return self.get_order(pair, client_order_id=cid)
                except OrderNotFoundError:
                    continue
                except IndodaxError:
                    continue
            raise OrderStatusUnknown(pair, side.lower(), cid) from exc
