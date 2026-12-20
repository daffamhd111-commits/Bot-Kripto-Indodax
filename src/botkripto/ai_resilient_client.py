"""OpenAI-compatible provider cascade with resilient Windows networking.

Ketahanan terhadap perubahan katalog model: bila sebuah jalur menjawab 404 (model dihentikan),
router memanggil ``models.list()`` pada endpoint itu, memilih model teks aktif, lalu mengulang
permintaan. Jalur yang gagal diberi jeda sementara (cooldown) alih-alih di-retry berlapis.
"""
from dataclasses import dataclass
import os
import re
import socket
import ssl
import threading
import time
from typing import Any, cast
from urllib.parse import urlsplit
from urllib.request import getproxies

import httpx
import truststore
from openai import APIConnectionError, APIStatusError, APITimeoutError, NotFoundError, OpenAI

from . import security


@dataclass(frozen=True)
class ProviderNode:
    name: str
    base_url: str
    api_key: str
    model: str
    reasoning_effort: str | None = None
    json_mode: bool = True
    model_hints: tuple = ()      # urutan preferensi (substring id model) saat memilih pengganti
    allow_paid: bool = False     # OpenRouter: tanpa ini pengganti dibatasi ke model ':free'


# Model non-teks / bukan untuk chat completion: diabaikan saat memilih pengganti.
NON_TEXT_MARKERS = (
    "whisper", "audio", "tts", "speech", "transcribe", "guard", "safeguard", "embed", "moderation",
    "rerank", "imagen", "image", "veo", "dall", "diffusion", "sdxl", "flux", "orpheus", "playai",
    "lyria", "aqa", "live", "compound", "ocr", "vision-only",
)
_SAFE_MODEL_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:/-]{0,119}$")


def _safe_error(exc: Exception) -> str:
    status = getattr(exc, "status_code", None)
    detail = security.redact(getattr(exc, "message", "") or str(exc), limit=220)
    suffix = f" HTTP {status}" if status else ""
    return f"{type(exc).__name__}{suffix}" + (f": {detail}" if detail else "")


def vendor_of(base_url: str, model: str) -> str:
    """Keluarga model/penyedia di balik sebuah jalur. Dipakai menilai independensi antar-anggota sidang."""
    host = (urlsplit(base_url).hostname or "").lower()
    m = (model or "").lower()
    if m.startswith("models/"):
        m = m[len("models/"):]
    if "anthropic" in host or m.startswith("claude"):
        return "anthropic"
    if "googleapis" in host or m.startswith("gemini") or m.startswith("google/"):
        return "google"
    if "moonshot" in host or "kimi" in m:
        return "moonshot"
    if "nvidia" in host or "nemotron" in m:
        return "nvidia"
    if "openrouter" in host:
        return m.split("/", 1)[0] if "/" in m else "openrouter"
    if "groq" in host:
        for key, vendor in (("gpt-oss", "openai"), ("qwen", "alibaba"), ("llama", "meta"),
                            ("kimi", "moonshot"), ("deepseek", "deepseek"), ("mistral", "mistral")):
            if key in m:
                return vendor
        return "groq"
    if "deepseek" in host:
        return "deepseek"
    return host or "unknown"


def pick_text_models(model_ids, node: ProviderNode, exclude=()) -> list[str]:
    """Saring id model dari ``models.list()``: hanya teks, aman, aktif; urut sesuai preferensi."""
    host = (urlsplit(node.base_url).hostname or "").lower()
    excluded = {e.lower() for e in exclude}
    current_prefix = node.model.split("/", 1)[0].lower() if "/" in node.model else ""
    candidates = []
    for raw in model_ids:
        if not isinstance(raw, str) or not _SAFE_MODEL_ID.match(raw):
            continue
        model_id = raw[len("models/"):] if raw.startswith("models/") else raw   # Gemini OpenAI-compat
        low = model_id.lower()
        if low in excluded or any(marker in low for marker in NON_TEXT_MARKERS):
            continue
        if "openrouter" in host and not node.allow_paid and not low.endswith(":free"):
            continue
        candidates.append(model_id)

    def rank(item):
        index, model_id = item
        low = model_id.lower()
        hint = next((i for i, h in enumerate(node.model_hints) if h.lower() in low), len(node.model_hints))
        same_vendor = 0 if current_prefix and low.startswith(current_prefix + "/") else 1
        return (hint, same_vendor, index)

    return [model_id for _, model_id in sorted(enumerate(candidates), key=rank)]


def _model_gone(exc: Exception) -> bool:
    """404 / model dihentikan: layak mencari pengganti lewat katalog model."""
    status = getattr(exc, "status_code", None)
    if isinstance(exc, NotFoundError) or status == 404:
        return True
    if status == 400:
        text = (getattr(exc, "message", "") or str(exc)).lower()
        return any(key in text for key in ("decommission", "model_not_found", "does not exist", "no longer supported"))
    return False


class ResilientLLMRouter:
    def __init__(self, agent_role: str, chain: list[ProviderNode], timeout_sec: float = 25.0,
                 force_ipv4: bool = True, use_system_ssl: bool = True, cooldown_hard: float = 900.0,
                 cooldown_rate: float = 90.0, cooldown_soft: float = 45.0, clock=time.monotonic,
                 max_model_discovery: int = 2):
        self.agent_role = agent_role
        self.chain = [node for node in chain if node.base_url and node.api_key and node.model
                      and security.is_safe_base_url(node.base_url)]
        self.timeout_sec = max(1.0, float(timeout_sec))
        self.force_ipv4 = force_ipv4
        self.use_system_ssl = use_system_ssl
        self.cooldown_hard, self.cooldown_rate, self.cooldown_soft = cooldown_hard, cooldown_rate, cooldown_soft
        self.clock = clock
        self.max_model_discovery = max(0, max_model_discovery)
        self._http_clients = {}
        self._cool_until: dict[tuple, float] = {}
        self._model_override: dict[tuple, str] = {}
        self._lock = threading.Lock()
        self.last_failures: list[str] = []

    # ---------- jaringan ----------
    @staticmethod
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

    def _proxy_for(self, base_url: str):
        parsed = urlsplit(base_url)
        proxies = getproxies()
        proxy = proxies.get(parsed.scheme) or proxies.get("all")
        no_proxy = os.environ.get("NO_PROXY") or os.environ.get("no_proxy") or proxies.get("no", "")
        if proxy and parsed.hostname and self._no_proxy_match(parsed.hostname, parsed.port or 443, no_proxy):
            return None
        return proxy

    def _ssl_context(self):
        if self.use_system_ssl:
            return truststore.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
        return ssl.create_default_context()

    def _http_client(self, node: ProviderNode):
        proxy = self._proxy_for(node.base_url)
        cache_key = (proxy, self.force_ipv4, self.use_system_ssl)
        with self._lock:
            if cache_key not in self._http_clients:
                local_address = "0.0.0.0" if self.force_ipv4 else None
                # httpx 0.28: transport= kustom mematikan pembacaan proxy otomatis, jadi proxy
                # diberikan langsung ke transport. retries=0: pengulangan ditangani router (cooldown).
                transport = httpx.HTTPTransport(
                    local_address=local_address,
                    retries=0,
                    verify=self._ssl_context(),
                    proxy=proxy,
                )
                self._http_clients[cache_key] = httpx.Client(
                    transport=transport,
                    timeout=httpx.Timeout(self.timeout_sec, connect=min(8.0, self.timeout_sec)),
                    trust_env=True,
                    follow_redirects=True,
                )
            return self._http_clients[cache_key]

    def _openai_client(self, node: ProviderNode):
        return OpenAI(
            api_key=node.api_key,
            base_url=node.base_url.rstrip("/") + "/",
            http_client=self._http_client(node),
            timeout=self.timeout_sec,
            max_retries=0,
        )

    # ---------- cooldown ----------
    @staticmethod
    def _key(node: ProviderNode) -> tuple:
        return (node.name, node.base_url, node.model)

    def _cooldown_for(self, exc: Exception) -> float:
        status = getattr(exc, "status_code", None)
        text = (getattr(exc, "message", "") or str(exc)).lower()
        if status in (401, 402, 403, 404):
            return self.cooldown_hard
        if status == 429:
            quota = any(k in text for k in ("quota", "credit", "insufficient", "billing", "balance"))
            return self.cooldown_hard if quota else self.cooldown_rate
        if status in (500, 502, 503, 504, 529) or isinstance(exc, (APITimeoutError, APIConnectionError)):
            return self.cooldown_soft
        return 0.0  # jawaban kosong/terpotong: bukan gangguan jalur

    def _cool(self, node: ProviderNode, exc: Exception, force_hard: bool = False):
        seconds = self.cooldown_hard if force_hard else self._cooldown_for(exc)
        if seconds > 0:
            with self._lock:
                self._cool_until[self._key(node)] = self.clock() + seconds

    def _cooling(self, node: ProviderNode) -> float:
        with self._lock:
            return max(0.0, self._cool_until.get(self._key(node), 0.0) - self.clock())

    def reset_cooldowns(self):
        with self._lock:
            self._cool_until.clear()

    # ---------- permintaan ----------
    def _call(self, node: ProviderNode, model: str, system_prompt: str, user_prompt: str,
              max_tokens: int, json_mode: bool):
        kwargs = {
            "model": model,
            "messages": [
                {"role": "system", "content": system_prompt},
                {"role": "user", "content": user_prompt},
            ],
            "max_tokens": max_tokens,
        }
        if json_mode and node.json_mode:
            kwargs["response_format"] = cast(Any, {"type": "json_object"})
        if node.reasoning_effort:
            kwargs["extra_body"] = cast(Any, {"reasoning_effort": node.reasoning_effort})
        host = (urlsplit(node.base_url).hostname or "").lower()
        if host == "openrouter.ai" or host.endswith(".openrouter.ai"):
            extra_headers: dict[str, str] = {"X-OpenRouter-Title": os.environ.get("OPENROUTER_APP_TITLE", "bot-kripto")}
            referer = os.environ.get("OPENROUTER_HTTP_REFERER")
            if referer:
                extra_headers["HTTP-Referer"] = referer
            kwargs["extra_headers"] = cast(Any, extra_headers)
        response = self._openai_client(node).chat.completions.create(**cast(Any, kwargs))
        content = response.choices[0].message.content
        if not isinstance(content, str) or not content.strip():
            raise RuntimeError(f"jawaban kosong (finish_reason={response.choices[0].finish_reason})")
        return content.strip()

    def discover_models(self, node: ProviderNode, exclude=()) -> list[str]:
        """Ambil katalog aktif endpoint ini dan kembalikan kandidat model teks (terurut)."""
        try:
            listing = self._openai_client(node).models.list()
            ids = [getattr(item, "id", None) for item in listing]
        except Exception:
            return []
        return pick_text_models(ids, node, exclude)

    def _result(self, node, model, content, errors, discovered=False):
        return {
            "status": "OK",
            "agent": self.agent_role,
            "provider_used": node.name,
            "model_used": model,
            "vendor": vendor_of(node.base_url, model),
            "content": content,
            "failed_routes": errors.copy(),
            "model_discovered": discovered,
        }

    def chat(self, system_prompt: str, user_prompt: str, max_tokens: int = 1024,
             json_mode: bool = False) -> dict:
        errors = []
        if not self.chain:
            raise RuntimeError(f"Tidak ada route yang terkonfigurasi untuk agen '{self.agent_role}'")
        for node in self.chain:
            left = self._cooling(node)
            if left > 0:
                errors.append(f"{node.name}: cooldown {left:.0f}s lagi")
                continue
            model = self._model_override.get(self._key(node), node.model)
            try:
                content = self._call(node, model, system_prompt, user_prompt, max_tokens, json_mode)
                self.last_failures = errors.copy()
                return self._result(node, model, content, errors, model != node.model)
            except Exception as exc:
                if not _model_gone(exc):
                    errors.append(f"{node.name}: {_safe_error(exc)}")
                    self._cool(node, exc)
                    continue
                errors.append(f"{node.name}: model '{model}' tidak tersedia ({_safe_error(exc)})")
                # Katalog model berubah: cari pengganti aktif pada endpoint yang sama lalu ulangi.
                for replacement in self.discover_models(node, exclude={model, node.model})[: self.max_model_discovery]:
                    try:
                        content = self._call(node, replacement, system_prompt, user_prompt, max_tokens, json_mode)
                    except Exception as retry_exc:
                        errors.append(f"{node.name}: pengganti '{replacement}' gagal ({_safe_error(retry_exc)})")
                        if not _model_gone(retry_exc):
                            self._cool(node, retry_exc)
                            break
                        continue
                    with self._lock:
                        self._model_override[self._key(node)] = replacement
                    self.last_failures = errors.copy()
                    return self._result(node, replacement, content, errors, True)
                else:
                    self._cool(node, exc, force_hard=True)
                    continue
        self.last_failures = errors.copy()
        raise RuntimeError(f"Seluruh jalur untuk agen '{self.agent_role}' gagal: " + " | ".join(errors))

    def preflight(self) -> list[dict]:
        """Diagnose DNS and TCP/TLS for each configured route without making a model call."""
        results = []
        for node in self.chain:
            parsed = urlsplit(node.base_url)
            host, port = parsed.hostname, parsed.port or (443 if parsed.scheme == "https" else 80)
            if not host:
                results.append({"route": node.name, "dns": False, "tcp_tls": False,
                                "detail": "base URL tidak memiliki hostname"})
                continue
            proxy = self._proxy_for(node.base_url)
            proxy_parsed = urlsplit(proxy) if proxy else None
            lookup_host = proxy_parsed.hostname if proxy_parsed else host
            lookup_port = proxy_parsed.port if proxy_parsed and proxy_parsed.port else port
            family = socket.AF_INET if self.force_ipv4 else socket.AF_UNSPEC
            try:
                addresses = socket.getaddrinfo(lookup_host, lookup_port, family, socket.SOCK_STREAM)
            except OSError as exc:
                results.append({"route": node.name, "dns": False, "tcp_tls": False,
                                "detail": f"DNS {lookup_host}: {type(exc).__name__}"})
                continue

            if proxy:
                try:
                    response = self._http_client(node).get(node.base_url)
                    results.append({"route": node.name, "dns": True, "tcp_tls": True,
                                    "detail": f"DNS proxy {lookup_host}: OK; TCP/TLS/API endpoint: HTTP {response.status_code}"})
                except Exception as exc:
                    results.append({"route": node.name, "dns": True, "tcp_tls": False,
                                    "detail": f"DNS proxy {lookup_host}: OK; TCP/TLS via proxy: {_safe_error(exc)}"})
                continue

            tcp_tls_ok, last_error = False, "tidak ada alamat IPv4"
            for family, socktype, proto, _, sockaddr in addresses:
                raw_socket = None
                try:
                    raw_socket = socket.socket(family, socktype, proto)
                    raw_socket.settimeout(min(8.0, self.timeout_sec))
                    if self.force_ipv4:
                        raw_socket.bind(("0.0.0.0", 0))
                    raw_socket.connect(sockaddr)
                    if parsed.scheme == "https":
                        with self._ssl_context().wrap_socket(raw_socket, server_hostname=host):
                            raw_socket = None
                    tcp_tls_ok = True
                    break
                except OSError as exc:
                    last_error = f"{type(exc).__name__}: {exc}"
                finally:
                    if raw_socket is not None:
                        raw_socket.close()
            results.append({"route": node.name, "dns": True, "tcp_tls": tcp_tls_ok,
                            "detail": f"DNS {lookup_host}: OK; TCP/TLS {'OK' if tcp_tls_ok else 'GAGAL ' + last_error}"})
        return results
