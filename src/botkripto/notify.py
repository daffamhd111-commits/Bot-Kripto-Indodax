"""Telegram: notifikasi, perintah, dan tanya pasar. Tanpa token = log konsol."""
import html
import json
import os
import queue
import re
import threading
import time
from contextlib import contextmanager
from typing import Any

import requests

from . import security

MAX_PART = 3800  # batas Telegram 4096 karakter; sisakan ruang


def _log(message: str) -> None:
    """print yang tidak pernah melempar (konsol Windows cp1252 gagal untuk karakter seperti '->' atau emoji)."""
    try:
        print(message)
    except UnicodeEncodeError:
        try:
            print(message.encode("ascii", "replace").decode("ascii"))
        except Exception:
            pass
    except Exception:
        pass


def split_message(text: str, limit: int = MAX_PART) -> list[str]:
    """Pecah di batas paragraf/baris agar kalimat dan format tidak terpotong di tengah."""
    text = text.strip()
    if len(text) <= limit:
        return [text] if text else []
    parts, current = [], ""

    def flush():
        nonlocal current
        if current.strip():
            parts.append(current.strip())
        current = ""

    for block in text.split("\n\n"):
        candidate = f"{current}\n\n{block}" if current else block
        if len(candidate) <= limit:
            current = candidate
            continue
        flush()
        if len(block) <= limit:
            current = block
            continue
        for line in block.split("\n"):  # paragraf raksasa: pecah per baris, lalu paksa per karakter
            while len(line) > limit:
                flush()
                parts.append(line[:limit])
                line = line[limit:]
            candidate = f"{current}\n{line}" if current else line
            if len(candidate) <= limit:
                current = candidate
            else:
                flush()
                current = line
    flush()
    return parts


_FENCE = re.compile(r"```[A-Za-z0-9_+-]*\n?(.*?)```", re.S)
_TABLE = re.compile(r"(?:^[ \t]*\|.*\|[ \t]*(?:\n|$))+", re.M)


def to_telegram_html(text: str) -> str:
    """Markdown ringan dari LLM -> subset HTML Telegram. Selalu meng-escape &, <, >."""
    stash: list[str] = []

    def keep(markup: str) -> str:
        stash.append(markup)
        return f"\x00{len(stash) - 1}\x00"

    esc = lambda s: html.escape(s, quote=False)
    text = _FENCE.sub(lambda m: keep("<pre>" + esc(m.group(1).strip("\n")) + "</pre>"), text)
    text = _TABLE.sub(lambda m: keep("<pre>" + esc(m.group(0).strip("\n")) + "</pre>") + "\n", text)
    text = re.sub(r"`([^`\n]+)`", lambda m: keep("<code>" + esc(m.group(1)) + "</code>"), text)
    text = esc(text)
    text = re.sub(r"^[ \t]{0,3}#{1,6}[ \t]+(.+?)[ \t]*#*[ \t]*$", r"<b>\1</b>", text, flags=re.M)
    text = re.sub(r"\*\*([^\n*][^\n]*?)\*\*", r"<b>\1</b>", text)
    text = re.sub(r"(?<!\w)__([^\n_][^\n]*?)__(?!\w)", r"<b>\1</b>", text)
    text = re.sub(r"^([ \t]*)[-*][ \t]+", "\\1• ", text, flags=re.M)
    text = re.sub(r"\[([^\]\n]+)\]\((https?://[^\s)]+)\)", r'<a href="\2">\1</a>', text)
    return re.sub(r"\x00(\d+)\x00", lambda m: stash[int(m.group(1))], text)


class Notifier:
    def __init__(self):
        self.token = os.environ.get("TELEGRAM_BOT_TOKEN")
        self.chat = os.environ.get("TELEGRAM_CHAT_ID")
        self.user_id = os.environ.get("TELEGRAM_USER_ID")
        self.offset = None
        try:
            self.max_message_age = int(os.environ.get("TELEGRAM_MAX_MESSAGE_AGE", "300"))
        except ValueError:
            self.max_message_age = 300
        self._inbox: queue.Queue = queue.Queue()
        self._pending_callbacks: list[str] = []
        self._poll_thread = None
        self._stop = threading.Event()
        self._warned_conflict = False
        self._poll_failed = False
        self._poll_error_logged = float("-inf")
        if self.user_id and not self.user_id.isdecimal():
            raise ValueError("TELEGRAM_USER_ID harus berupa ID numerik Telegram")

    @property
    def enabled(self):
        return bool(self.token and self.chat)

    @staticmethod
    def _poll_retry_delay(failures: int) -> float:
        return min(60.0, float(2 ** min(max(failures, 1), 6)))

    # ---------- kirim ----------
    def _post(self, method: str, payload: dict, timeout: int = 15):
        return requests.post(f"https://api.telegram.org/bot{self.token}/{method}", json=payload, timeout=timeout)

    def _send_part(self, part: str, use_html: bool, reply_markup: dict | None = None) -> None:
        payload: dict[str, Any] = {"chat_id": self.chat, "text": part}
        if use_html:
            payload["parse_mode"] = "HTML"
            payload["disable_web_page_preview"] = True
        if reply_markup:
            payload["reply_markup"] = reply_markup
        for attempt in range(2):
            response = self._post("sendMessage", payload)
            status = getattr(response, "status_code", 200)
            if status == 400 and use_html:  # entitas HTML ditolak -> kirim ulang sebagai teks biasa
                payload = {"chat_id": self.chat, "text": part}
                use_html = False
                if reply_markup:
                    payload["reply_markup"] = reply_markup
                continue
            if status == 429 and attempt == 0:
                try:
                    wait = float(response.json().get("parameters", {}).get("retry_after", 2))
                except (ValueError, AttributeError):
                    wait = 2.0
                time.sleep(min(wait, 15.0))
                continue
            break
        response.raise_for_status()
        result = response.json()
        if not isinstance(result, dict) or not result.get("ok"):
            _log("[telegram] API menolak pengiriman pesan")

    def _deliver(self, text: str, use_html: bool, reply_markup: dict | None = None) -> None:
        text = security.redact_keys(text)  # lapis terakhir: kunci/token tidak boleh keluar ke log maupun Telegram
        _log(f"[notif] {text}")
        if not self.enabled:
            return
        try:
            for part in split_message(text):
                self._send_part(part, use_html, reply_markup)
        except (requests.RequestException, ValueError) as exc:
            _log(f"[telegram] pengiriman pesan gagal: {type(exc).__name__}")

    def send_keyboard(self, text: str, keyboard: list[list[dict]]) -> None:
        """Kirim pesan dengan tombol inline (reply_markup) yang bisa diklik."""
        reply_markup = {"inline_keyboard": keyboard}
        self._deliver(text, False, reply_markup)

    def _answer_callback_query(self, callback_query_id: str) -> None:
        """Balas callback query agar tombol Telegram tidak menampilkan loading."""
        try:
            self._post("answerCallbackQuery", {"callback_query_id": callback_query_id})
        except Exception:
            pass

    def send(self, text: str):
        """Teks apa adanya (notifikasi trading)."""
        self._deliver(text, False)

    def send_markdown(self, text: str):
        """Jawaban AI: Markdown ringan diubah ke HTML Telegram, fallback ke teks biasa."""
        self._deliver(text, True)

    @contextmanager
    def typing(self):
        """Tampilkan 'sedang mengetik' selama pekerjaan panjang (aksi Telegram hanya bertahan ~5 detik)."""
        if not self.enabled:
            yield
            return
        done = threading.Event()

        def beat():
            while not done.is_set():
                try:
                    self._post("sendChatAction", {"chat_id": self.chat, "action": "typing"}, timeout=5)
                except Exception:
                    pass
                done.wait(4.0)

        thread = threading.Thread(target=beat, name="telegram-typing", daemon=True)
        thread.start()
        try:
            yield
        finally:
            done.set()

    # ---------- terima ----------
    def _fetch(self, timeout: int = 0) -> list[str]:
        """Satu putaran getUpdates (long-poll bila timeout>0). Hanya teks dari chat/pengguna yang diizinkan."""
        self._poll_failed = False
        params = {"offset": self.offset, "timeout": timeout, "allowed_updates": json.dumps(["message", "callback_query"])}
        try:
            response = requests.get(f"https://api.telegram.org/bot{self.token}/getUpdates",
                                    params=params, timeout=timeout + 10)
            if getattr(response, "status_code", 200) == 409:
                if not self._warned_conflict:
                    _log("[telegram] 409 Conflict: ada proses bot lain yang memakai token yang sama "
                         "(mis. 'chat' dan 'run' berjalan bersamaan, atau proses lama belum mati). Hentikan salah satunya.")
                    self._warned_conflict = True
                return []
            self._warned_conflict = False
            response.raise_for_status()
            updates = response.json()
        except (requests.RequestException, ValueError) as exc:
            self._poll_failed = True
            now = time.monotonic()
            if now - self._poll_error_logged >= 60:
                _log(f"[telegram] mengambil pesan gagal: {type(exc).__name__}")
                self._poll_error_logged = now
            return []
        if not isinstance(updates, dict) or not updates.get("ok") or not isinstance(updates.get("result"), list):
            _log("[telegram] respons getUpdates tidak valid")
            return []
        messages = []
        callbacks = []
        for u in updates["result"]:
            if not isinstance(u, dict) or "update_id" not in u:
                _log("[telegram] update Telegram tidak valid")
                continue
            self.offset = u["update_id"] + 1
            # Tangani callback query (klik tombol inline)
            cq = u.get("callback_query") or {}
            if isinstance(cq, dict) and cq.get("data"):
                cq_from = cq.get("from") or {}
                cq_sender_id = str(cq_from.get("id", ""))
                if self.user_id and cq_sender_id != self.user_id:
                    continue
                self._answer_callback_query(str(cq.get("id") or ""))
                callbacks.append(cq.get("data", ""))
            m = u.get("message") or {}
            if not isinstance(m, dict):
                continue
            chat = m.get("chat") or {}
            sender = m.get("from") or {}
            if not isinstance(chat, dict) or not isinstance(sender, dict):
                continue
            chat_id = str(chat.get("id", ""))
            sender_id = str(sender.get("id", ""))
            if chat_id != str(self.chat):
                continue
            if self.user_id and sender_id != self.user_id:
                continue
            if chat.get("type") == "private" and sender_id != chat_id:
                continue
            if chat.get("type") != "private" and not self.user_id:
                continue
            sent_at = m.get("date")
            if (self.max_message_age and isinstance(sent_at, (int, float))
                    and time.time() - sent_at > self.max_message_age):
                _log("[telegram] pesan lama (dikirim saat bot mati) diabaikan")
                continue
            if chat_id:
                t = (m.get("text") or "").strip()
                if t:
                    messages.append(t)
        self._pending_callbacks.extend(callbacks)
        return messages

    def start_polling(self, long_poll: int = 25) -> None:
        """Polling Telegram di thread sendiri supaya perintah/chat diterima tanpa menunggu loop trading."""
        if not self.enabled or (self._poll_thread and self._poll_thread.is_alive()):
            return
        self._stop.clear()

        def loop():
            failures = 0
            while not self._stop.is_set():
                started = time.monotonic()
                for message in self._fetch(long_poll):
                    self._inbox.put(message)
                if self._poll_failed:
                    failures += 1
                    self._stop.wait(self._poll_retry_delay(failures))
                else:
                    failures = 0
                    if time.monotonic() - started < 1.0:  # respons cepat kosong -> jangan putaran panas
                        self._stop.wait(2.0)

        self._poll_thread = threading.Thread(target=loop, name="telegram-poll", daemon=True)
        self._poll_thread.start()

    def stop_polling(self) -> None:
        self._stop.set()

    def poll_messages(self, timeout: int = 0) -> list[str]:
        """Ambil pesan baru. Bila thread polling aktif, kuras kotak masuk; bila tidak, panggil getUpdates langsung."""
        if not self.enabled:
            return []
        if self._poll_thread is not None and self._poll_thread.is_alive():
            drained = []
            try:
                while True:
                    drained.append(self._inbox.get_nowait())
            except queue.Empty:
                pass
            return drained
        return self._fetch(timeout)

    def poll_commands(self) -> list[str]:
        """Kompatibilitas pemanggil lama."""
        return [m.lower() for m in self.poll_messages()
                if m.lower() in ("/status", "/start", "/stop", "/flat")]

    def poll_callbacks(self) -> list[str]:
        """Ambil data callback query (klik tombol inline) yang tertunda."""
        cbs, self._pending_callbacks = self._pending_callbacks, []
        return cbs
