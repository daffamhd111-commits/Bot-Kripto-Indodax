"""Deadman Switch Indodax (opsional, NONAKTIF default). Membatalkan ORDER TERBUKA bila detak berhenti.

Batasan yang jujur, penting dibaca:
- Ia membatalkan order terbuka, BUKAN menjual posisi. Stop bot bersifat perangkat lunak dan TIDAK terlindungi olehnya.
  Bot ini tidak meninggalkan order terbuka (order limit diisi/dibatalkan dalam jendela singkat), jadi manfaatnya kecil.
- Endpoint resmi memakai API LAMA: POST https://indodax.com/tapi/countdownCancelAll, HMAC-SHA512, header `Key`.
  Kunci TAPI v2 TIDAK berlaku di sini; butuh kunci V1 terpisah (INDODAX_V1_API_KEY / INDODAX_V1_API_SECRET).
- Nama parameter (`pair`, `countdownTime` dalam ms) diambil dari ringkasan dokumentasi resmi dan BELUM diuji ke server
  Indodax: verifikasi manual sebelum diaktifkan. Batas laju resmi: 10 permintaan per 10 detik.
"""
from __future__ import annotations

import hashlib
import hmac
import time
from typing import Any, Callable, cast
from urllib.parse import urlencode

from . import security

ENDPOINT = "https://indodax.com/tapi/countdownCancelAll"


class DeadmanSwitch:
    def __init__(self, api_key: str, secret: str, post: Callable[[str, str, dict, int], Any] | None = None, clock=time.time, countdown_ms: int = 120_000, min_interval: float = 1.0):
        if not (api_key and secret):
            raise ValueError("Deadman Switch butuh kunci V1 (INDODAX_V1_API_KEY dan INDODAX_V1_API_SECRET)")
        self._key, self._secret, self._clock = api_key, secret, clock
        self.countdown_ms, self.min_interval = countdown_ms, float(min_interval)
        self._post, self._last = post, 0.0
        if post is None:
            import requests
            self._post = lambda url, data, headers, timeout: requests.post(url, data=data, headers=headers, timeout=timeout)

    def _signed(self, pairs: list[str], countdown_ms: int) -> tuple[str, dict]:
        body = urlencode({"pair": ",".join(p.lower().replace("/", "_") for p in pairs), "countdownTime": countdown_ms,
                          "timestamp": int(self._clock() * 1000), "recvWindow": 5000})
        sign = hmac.new(self._secret.encode(), body.encode(), hashlib.sha512).hexdigest()
        return body, {"Key": self._key, "Sign": sign, "Content-Type": "application/x-www-form-urlencoded"}

    def heartbeat(self, pairs: list[str]) -> bool:
        """Perbarui hitung mundur. Mengembalikan False bila dilewati (batas laju) atau gagal; tidak pernah melempar."""
        if not pairs or self._clock() - self._last < self.min_interval:
            return False
        body, headers = self._signed(pairs, self.countdown_ms)
        try:
            response = cast(Callable[[str, str, dict, int], Any], self._post)(ENDPOINT, body, headers, 10)
            self._last = self._clock()
            return getattr(response, "status_code", 200) < 400
        except Exception as exc:
            print(f"[deadman] gagal: {security.redact(f'{type(exc).__name__}: {exc}', 120)}")
            return False

    def disarm(self, pairs: list[str]) -> bool:
        """Hentikan hitung mundur (countdownTime=0) saat bot berhenti normal."""
        if not pairs:
            return False
        body, headers = self._signed(pairs, 0)
        try:
            return getattr(cast(Callable[[str, str, dict, int], Any], self._post)(ENDPOINT, body, headers, 10), "status_code", 200) < 400
        except Exception:
            return False
