"""Utilitas keamanan terpusat: redaksi rahasia, sanitasi data tak tepercaya, validasi URL.

Satu sumber kebenaran agar pola redaksi tidak tersebar dan saling berbeda di tiap modul.
"""
import re
from urllib.parse import urlsplit

# Pola yang berbentuk kunci/token. Aman diterapkan pada teks apa pun (termasuk jawaban AI).
_KEY_SHAPED = [
    (re.compile(r"(?i)sk-or-v1-[A-Za-z0-9_-]{16,}"), "[redacted]"),
    (re.compile(r"(?i)sk-ant-[A-Za-z0-9_-]{12,}"), "[redacted]"),
    (re.compile(r"(?i)\bsk-[A-Za-z0-9_-]{16,}"), "[redacted]"),
    (re.compile(r"\bgsk_[A-Za-z0-9_-]{16,}"), "[redacted]"),
    (re.compile(r"AIza[A-Za-z0-9_-]{12,}"), "[redacted]"),
    (re.compile(r"AQ\.[A-Za-z0-9_-]{10,}"), "[redacted]"),               # format kunci Google baru
    (re.compile(r"\b\d{6,}:[A-Za-z0-9_-]{25,}\b"), "[redacted]"),         # token bot Telegram
    (re.compile(r"https?://[^/@\s]+:[^/@\s]+@"), "[proxy]@"),             # kredensial di URL/proxy
]
# Pola kontekstual: hanya untuk pesan error/log, bukan jawaban AI (bisa memotong teks sah).
_CONTEXTUAL = [
    (re.compile(r"(?i)(authorization\s*[:=]\s*bearer\s+)[^\s,;]+"), r"\1[redacted]"),
    (re.compile(r"(?i)((?:api[_ -]?key|secret|password)\s*[:=]\s*)[^\s,;]+"), r"\1[redacted]"),
    (re.compile(r"(?i)(\btoken\s*[:=]\s*)[^\s,;]+"), r"\1[redacted]"),
]


def redact_keys(text) -> str:
    """Hapus hanya string berbentuk kunci API/token. Dipakai pada setiap pesan keluar ke Telegram."""
    if not isinstance(text, str):
        return ""
    for pattern, repl in _KEY_SHAPED:
        text = pattern.sub(repl, text)
    return text


def redact(text, limit: int = 240) -> str:
    """Redaksi penuh untuk pesan error/log, dengan spasi dipadatkan dan panjang dibatasi."""
    text = redact_keys(text)
    for pattern, repl in _CONTEXTUAL:
        text = pattern.sub(repl, text)
    return re.sub(r"\s+", " ", text).strip()[:limit]


_CONTROL = re.compile(r"[\x00-\x08\x0b-\x1f\x7f]")


def sanitize_text(value: str, max_len: int = 300) -> str:
    """Netralkan teks tak tepercaya (berita, ringkasan model lain) sebelum masuk prompt.

    Kurung sudut diganti agar tidak dapat menutup tag data (</berita>) atau membuka
    tag kontrol (<critical_scratchpad>) dari dalam konten.
    """
    text = value if isinstance(value, str) else str(value)
    text = _CONTROL.sub(" ", text)
    text = text.replace("<", "\u2039").replace(">", "\u203a")
    return re.sub(r"\s+", " ", text).strip()[:max_len]


def sanitize_untrusted(obj, max_len: int = 300, depth: int = 0):
    """Sanitasi rekursif struktur JSON-like. Kedalaman dibatasi untuk mencegah payload patologis."""
    if depth > 8:
        return None
    if isinstance(obj, str):
        return sanitize_text(obj, max_len)
    if isinstance(obj, dict):
        return {sanitize_text(str(k), 80): sanitize_untrusted(v, max_len, depth + 1) for k, v in list(obj.items())[:200]}
    if isinstance(obj, (list, tuple)):
        return [sanitize_untrusted(v, max_len, depth + 1) for v in list(obj)[:200]]
    return obj


def is_safe_base_url(url: str) -> bool:
    """Kunci API hanya boleh dikirim lewat HTTPS (kecuali loopback untuk pengujian lokal)."""
    try:
        parsed = urlsplit(url)
    except ValueError:
        return False
    if not parsed.hostname:
        return False
    if parsed.scheme == "https":
        return True
    return parsed.scheme == "http" and parsed.hostname in ("localhost", "127.0.0.1", "::1")
