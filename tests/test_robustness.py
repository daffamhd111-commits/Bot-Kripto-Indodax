"""Tes untuk perbaikan: blok thinking, token reasoning, retry Kimi, diskusi paralel, Telegram, .env."""
import json
import threading
import time

import pytest

from botkripto import ai, config
from botkripto.ai_resilient_client import ProviderNode, ResilientLLMRouter
from botkripto.chat import ChatWorker, TelegramChat
from botkripto.notify import Notifier, split_message, to_telegram_html
from helpers import cfg, synth


# ---------------------------------------------------------------- Claude
class Block:
    def __init__(self, type, text=None):
        self.type = type
        if text is not None:
            self.text = text


class ClaudeClient:
    def __init__(self, blocks, stop_reason="end_turn"):
        self.blocks, self.stop_reason, self.messages = blocks, stop_reason, self

    def create(self, **kw):
        self.kw = kw
        return type("R", (), {"content": self.blocks, "stop_reason": self.stop_reason})()


def claude(monkeypatch, client, **extra):
    monkeypatch.setenv("CLAUDE_MODEL", "claude-sonnet-5-5")
    monkeypatch.setenv("ANTHROPIC_API_KEY", "k")
    return ai.ClaudeAnalyst({**cfg()["ai"], **extra}, client)


def test_claude_reads_text_after_a_thinking_block(monkeypatch):
    client = ClaudeClient([Block("thinking"), Block("text", "jawaban akhir")])
    assert claude(monkeypatch, client).chat("q", {}, []) == "jawaban akhir"


def test_claude_verdict_survives_thinking_block(monkeypatch):
    body = json.dumps({"keputusan": "izinkan", "ukuran": 0.5, "keyakinan": 0.6, "alasan": "ok"})
    provider = claude(monkeypatch, ClaudeClient([Block("thinking"), Block("text", body)]))
    from botkripto.signals import Signal
    assert provider.review("BTC/IDR", Signal("buy", 100.0, 97.0, 0.03, 0.02, "t", {}), {}).allow


def test_claude_sends_effort_and_budget_and_explains_token_exhaustion(monkeypatch):
    client = ClaudeClient([Block("thinking")], stop_reason="max_tokens")
    provider = claude(monkeypatch, client, effort="medium", chat_max_tokens=1234)
    with pytest.raises(RuntimeError, match="token habis oleh thinking"):
        provider.chat("q", {}, [])
    assert client.kw["output_config"] == {"effort": "medium"}
    assert client.kw["max_tokens"] == 1234


# ---------------------------------------------------------------- Gemini
class GeminiClient:
    def __init__(self, text=None, finish="STOP"):
        self.text, self.finish, self.models = text, finish, self

    def generate_content(self, **kw):
        self.kw = kw
        cand = type("C", (), {"finish_reason": self.finish})()
        return type("R", (), {"text": self.text, "candidates": [cand]})()


def test_gemini_sets_thinking_level_and_reports_empty_answer(monkeypatch):
    monkeypatch.setenv("GEMINI_MODEL", "gemini-4-hydrogen")
    monkeypatch.setenv("GEMINI_API_KEY", "k")
    client = GeminiClient(text=None, finish="FinishReason.MAX_TOKENS")
    provider = ai.GeminiAnalyst({**cfg()["ai"], "thinking_level": "low"}, client)
    with pytest.raises(RuntimeError, match="thinking_level"):
        provider.chat("q", {}, [])
    assert client.kw["config"]["thinking_config"] == {"thinking_level": "LOW"}


# ---------------------------------------------------------------- Kimi
class Resp:
    def __init__(self, status, body, headers=None):
        self.status_code, self._body, self.headers = status, body, headers or {}

    def json(self):
        return self._body


def kimi(monkeypatch, responses, **extra):
    monkeypatch.setenv("MOONSHOT_API_KEY", "k")
    monkeypatch.setenv("KIMI_MODEL", "kimi-k3.1-pro")
    monkeypatch.setattr("botkripto.ai.time.sleep", lambda s: None)
    seen = []
    it = iter(responses)

    def post(url, **kw):
        seen.append(kw["json"])
        return next(it)

    monkeypatch.setattr("botkripto.ai.requests.post", post)
    return ai.KimiAnalyst({**cfg()["ai"]["providers"]["kimi"], **cfg()["ai"], **extra}), seen


OK = {"choices": [{"message": {"content": "halo"}, "finish_reason": "stop"}]}


def test_kimi_limits_reasoning_effort_and_retries_rate_limit(monkeypatch):
    limited = Resp(429, {"error": {"type": "rate_limit_reached_error", "message": "x"}}, {"Retry-After": "1"})
    provider, seen = kimi(monkeypatch, [limited, Resp(200, OK)])
    assert provider.chat("q", {}, []) == "halo"
    assert len(seen) == 2 and seen[0]["reasoning_effort"] == "low"


def test_kimi_does_not_retry_when_quota_exhausted(monkeypatch):
    quota = Resp(429, {"error": {"type": "exceeded_current_quota_error", "message": "habis"}})
    provider, seen = kimi(monkeypatch, [quota, Resp(200, OK)])
    with pytest.raises(RuntimeError, match="top-up"):
        provider.chat("q", {}, [])
    assert len(seen) == 1


def test_kimi_explains_unfunded_account_and_length_cutoff(monkeypatch):
    provider, _ = kimi(monkeypatch, [Resp(404, {"error": {"message": "not found"}})])
    with pytest.raises(RuntimeError, match="KIMI_MODEL"):
        provider.chat("q", {}, [])
    provider, _ = kimi(monkeypatch, [Resp(200, {"choices": [{"message": {"content": ""}, "finish_reason": "length"}]})])
    with pytest.raises(RuntimeError, match="reasoning_effort"):
        provider.chat("q", {}, [])


# ---------------------------------------------------------------- Nemotron
def nemotron(monkeypatch, responses, **extra):
    monkeypatch.setenv("NEMOTRON_API_KEY", "k")
    monkeypatch.setenv("NEMOTRON_MODEL", "nvidia/nemotron-3.5-super-vl-120b-a12b")
    monkeypatch.setattr("botkripto.ai.time.sleep", lambda s: None)
    seen = []
    it = iter(responses)

    def post(url, **kw):
        seen.append(kw["json"])
        return next(it)

    monkeypatch.setattr("botkripto.ai.requests.post", post)
    return ai.NemotronAnalyst({**cfg()["ai"]["providers"]["nemotron"], **cfg()["ai"], **extra}), seen


def test_nemotron_chat_enables_thinking_inside_body(monkeypatch):
    provider, seen = nemotron(monkeypatch, [Resp(200, OK)])
    assert provider.chat("q", {}, []) == "halo"
    assert seen[0]["max_completion_tokens"] > 0
    assert seen[0]["chat_template_kwargs"] == {"enable_thinking": True}
    assert "extra_body" not in seen[0]   # requests mentah: extra_body tidak dikenal NVIDIA NIM


def test_nemotron_decision_disables_thinking(monkeypatch):
    body = {"choices": [{"message": {"content": "{\"keputusan\": \"izinkan\"}"}}]}
    provider, seen = nemotron(monkeypatch, [Resp(200, body)])
    provider.complete("s", "p", kind="decision")
    assert "chat_template_kwargs" not in seen[0]
    assert "extra_body" not in seen[0]
    assert seen[0]["max_completion_tokens"] == cfg()["ai"]["decision_max_tokens"]


def test_nemotron_reports_validation_detail(monkeypatch):
    bad = Resp(400, {"message": "Validation: Unsupported parameter(s): `extra_body`", "type": "Bad Request", "code": 400})
    provider, _ = nemotron(monkeypatch, [bad])
    with pytest.raises(RuntimeError, match="Unsupported parameter"):
        provider.chat("q", {}, [])


def test_resilient_router_falls_through_to_groq_when_openrouter_fails(monkeypatch):
    attempted = []

    class FakeCompletions:
        def __init__(self, api_key): self.api_key = api_key
        def create(self, **kwargs):
            attempted.append((self.api_key, kwargs))
            if self.api_key == "openrouter-key":
                raise RuntimeError("network blocked")
            message = type("Message", (), {"content": "jawaban dari Groq"})()
            choice = type("Choice", (), {"message": message, "finish_reason": "stop"})()
            return type("Response", (), {"choices": [choice]})()

    class FakeOpenAI:
        def __init__(self, api_key, **kwargs):
            self.chat = type("Chat", (), {"completions": FakeCompletions(api_key)})()

    monkeypatch.setattr("botkripto.ai_resilient_client.OpenAI", FakeOpenAI)
    nodes = [
        ProviderNode("OpenRouter", "https://openrouter.ai/api/v1", "openrouter-key", "deepseek/deepseek-r1:free"),
        ProviderNode("Groq", "https://api.groq.com/openai/v1", "groq-key", "deepseek-r1-distill-llama-70b"),
    ]
    router = ResilientLLMRouter("auditor", nodes, force_ipv4=False, use_system_ssl=False)
    monkeypatch.setattr(router, "_http_client", lambda node: object())

    result = router.chat("system", "prompt", max_tokens=64)

    assert [key for key, _ in attempted] == ["openrouter-key", "groq-key"]
    assert result["provider_used"] == "Groq"
    assert result["content"] == "jawaban dari Groq"
    assert "OpenRouter" in result["failed_routes"][0]
    assert "openrouter-key" not in result["failed_routes"][0]


def test_resilient_router_preflight_reports_dns_and_tls(monkeypatch):
    class FakeSocket:
        def settimeout(self, value): pass
        def bind(self, address): assert address[0] == "0.0.0.0"
        def connect(self, address): assert address[0] == "127.0.0.1"
        def close(self): pass

    class FakeTLS:
        def wrap_socket(self, sock, server_hostname):
            assert server_hostname == "api.example.test"
            return self
        def __enter__(self): return self
        def __exit__(self, *args): return False

    monkeypatch.setattr("botkripto.ai_resilient_client.socket.getaddrinfo",
                        lambda *args, **kwargs: [(2, 1, 6, "", ("127.0.0.1", 443))])
    monkeypatch.setattr("botkripto.ai_resilient_client.socket.socket", lambda *args: FakeSocket())
    node = ProviderNode("test", "https://api.example.test/v1", "key", "model")
    router = ResilientLLMRouter("test-role", [node], force_ipv4=True, use_system_ssl=False)
    monkeypatch.setattr(router, "_proxy_for", lambda url: None)
    monkeypatch.setattr(router, "_ssl_context", lambda: FakeTLS())

    result = router.preflight()

    assert result[0]["dns"] is True
    assert result[0]["tcp_tls"] is True
    assert "DNS api.example.test: OK" in result[0]["detail"]


def test_error_redaction_covers_google_and_telegram_secrets():
    text = ("key AQ.Ab8RN6Jabcdefghijk token 9042123456:AAHabcdefghijklmnopqrstuvwxyz123 "
            "Groq gsk_abcdefghijklmnopqrstuvwxyz012345")
    out = ai._safe_error_detail(text)
    assert "AQ.Ab8" not in out and "AAHabc" not in out and "gsk_abc" not in out


# ---------------------------------------------------------------- diskusi chat
class P:
    def __init__(self, name, answers, delay=0.0):
        self.name, self.answers, self.delay = name, iter(answers), delay

    def chat_configured(self):
        return True

    def chat(self, q, ctx, history):
        time.sleep(self.delay)
        a = next(self.answers)
        if isinstance(a, Exception):
            raise a
        return a


def panel(*providers, **extra):
    p = ai.Analyst({**cfg(), "ai": {**cfg()["ai"], **extra}})
    p.chat_providers = list(providers)
    return p


def test_discussion_continues_with_survivors_when_one_provider_fails():
    a = P("claude", ["a1", "a2", "sintesis"])
    b = P("gemini", ["b1", "b2"])
    c = P("kimi", [RuntimeError("HTTP 401")])
    out = panel(a, b, c).chat("q", {}, [])
    assert out.startswith("sintesis") and "kimi" in out  # tetap sintesis + catatan kegagalan


def test_peer_review_failure_continues_with_two_surviving_models():
    failed = P("claude", ["draft claude", RuntimeError("peer review timeout")])
    gemini = P("gemini", ["draft gemini", "review gemini", "sintesis gemini"])
    kimi = P("kimi", ["draft kimi", "review kimi", "sintesis kimi"])

    out = panel(failed, gemini, kimi).chat("q", {}, [])

    assert out.startswith("sintesis gemini")
    assert "claude" in out
    assert "jawaban tunggal" not in out


def test_synthesis_falls_through_to_next_healthy_model():
    claude = P("claude", ["draft claude", "review claude", RuntimeError("synthesis timeout")])
    gemini = P("gemini", ["draft gemini", "review gemini", "sintesis gemini"])

    out = panel(claude, gemini).chat("q", {}, [])

    assert out.startswith("sintesis gemini")
    assert "sintesis claude" in out


def test_unconfigured_provider_no_longer_cancels_discussion():
    off = P("kimi", [])
    off.chat_configured = lambda: False
    out = panel(P("claude", ["a1", "a2", "sintesis"]), P("gemini", ["b1", "b2"]), off).chat("q", {}, [])
    assert out == "sintesis"


def test_peer_review_can_be_disabled_to_save_calls():
    a, b = P("claude", ["a1", "sintesis"]), P("gemini", ["b1"])
    assert panel(a, b, chat_peer_review=False).chat("q", {}, []) == "sintesis"


def test_stages_run_in_parallel():
    a = P("claude", ["a1", "a2", "s"], delay=0.3)
    b = P("gemini", ["b1", "b2"], delay=0.3)
    start = time.monotonic()
    panel(a, b).chat("q", {}, [])
    assert time.monotonic() - start < 1.1  # berurutan akan >= 1.5 detik


def test_slow_provider_is_cut_off_by_stage_timeout():
    slow = P("kimi", ["x"], delay=2.0)
    fast = P("claude", ["jawaban cepat"])
    start = time.monotonic()
    out = panel(fast, slow, stage_timeout_seconds=0.3).chat("q", {}, [])
    assert time.monotonic() - start < 1.5
    assert "jawaban cepat" in out and "kimi" in out


def test_trading_panel_stays_fail_closed_and_unanimous(monkeypatch):
    from botkripto.signals import Signal
    sig = Signal("buy", 100.0, 97.0, 0.03, 0.02, "t", {})

    class V:
        def __init__(self, name, v): self.name, self.v = name, v
        def review(self, *a): return self.v
        def critique(self, *a): return self.v

    allow = ai.Verdict(True, 1.0, 0.8, "ok")
    p = ai.Analyst(cfg())
    p.providers = [V("claude", allow), V("gemini", allow), V("kimi", ai.veto("gagal"))]
    assert not p.review("BTC/IDR", sig, {}).allow


# ---------------------------------------------------------------- intent & cache chat
class Notif:
    def __init__(self):
        self.sent, self.markdown, self.typing_calls = [], [], 0

    def send(self, t): self.sent.append(t)
    def send_markdown(self, t): self.markdown.append(t)

    def typing(self):
        from contextlib import contextmanager

        @contextmanager
        def cm():
            self.typing_calls += 1
            yield
        return cm()


class Spy:
    def __init__(self): self.calls = []

    def chat(self, q, ctx, history):
        self.calls.append(ctx)
        return "**ok**"


class Boom:
    def tickers(self, q): raise AssertionError("tidak boleh ambil pasar")
    def last_price(self, p): raise AssertionError("tidak boleh ambil pasar")


@pytest.mark.parametrize("text", [
    "Apakah ada cara menabung yang baik?", "Cara beli token listrik PLN", "Anak saya masuk SMA", "Tolong cek RSI Siloam"])
def test_ordinary_indonesian_words_do_not_trigger_market_scan(text):
    spy, n = Spy(), Notif()
    TelegramChat(cfg(), Boom(), spy, n, lambda: (_ for _ in ()).throw(AssertionError)).handle(text)
    assert spy.calls[0]["market_data_requested"] is False


@pytest.mark.parametrize("text", ["Gimana BTC?", "analisis SOL dong", "harga ADA sekarang", "ETH naik?"])
def test_real_crypto_questions_still_detected(text):
    assert TelegramChat(cfg(), Boom(), Spy(), Notif(), lambda: {})._is_crypto_related(text)


@pytest.mark.parametrize("text", ["harga BONK", "cek FLOKI", "analisis WIF", "meme coin yang ramai"])
def test_meme_coin_questions_trigger_crypto_market_scan(text):
    assert TelegramChat(cfg(), Boom(), Spy(), Notif(), lambda: {})._is_crypto_related(text)


def test_common_acronyms_do_not_trigger_coingecko_lookup(monkeypatch):
    from botkripto import chat as chatmod
    assert chatmod._explicit_coin_terms("Apa itu RSI dan MACD untuk ETF di OJK?") == []


def test_answer_uses_markdown_sender_and_typing_indicator(monkeypatch):
    monkeypatch.setattr("botkripto.chat.context.coingecko_top_markets", lambda l: {"markets": []})

    class M:
        def last_price(self, p): return 1
        def candles(self, p): return synth(250, hours=4)

    n = Notif()
    TelegramChat(cfg(), M(), Spy(), n, lambda: {}).handle("halo kripto")
    assert n.markdown == ["**ok**"] and n.sent == [] and n.typing_calls == 1


def test_candles_are_cached_between_questions(monkeypatch):
    monkeypatch.setattr("botkripto.chat.context.coingecko_top_markets", lambda l: {"markets": []})

    class M:
        calls = 0
        def last_price(self, p): return 1
        def candles(self, p):
            M.calls += 1
            return synth(250, hours=4)

    chat = TelegramChat(cfg(), M(), Spy(), Notif(), lambda: {})
    chat.handle("btc?")
    first = M.calls
    chat.handle("btc lagi?")
    assert first > 0 and M.calls == first


def test_chat_worker_does_not_block_caller():
    gate, done = threading.Event(), threading.Event()

    class Slow:
        def handle(self, m):
            gate.wait(2)
            done.set()

    worker = ChatWorker(Slow(), Notif())
    start = time.monotonic()
    worker.submit("pertanyaan")
    assert time.monotonic() - start < 0.2 and not done.is_set()
    gate.set()
    worker.join()
    assert done.is_set()


# ---------------------------------------------------------------- Telegram
def telegram(monkeypatch):
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", "t")
    monkeypatch.setenv("TELEGRAM_CHAT_ID", "42")
    monkeypatch.delenv("TELEGRAM_USER_ID", raising=False)
    return Notifier()


class R:
    def __init__(self, payload, status=200): self.payload, self.status_code = payload, status
    def raise_for_status(self):
        if self.status_code >= 400 and self.status_code != 400:
            raise RuntimeError("http")
    def json(self): return self.payload


def msg(uid, text, date=None):
    m = {"chat": {"id": 42, "type": "private"}, "from": {"id": 42}, "text": text}
    if date is not None:
        m["date"] = date
    return {"update_id": uid, "message": m}


def test_stale_messages_from_while_bot_was_off_are_ignored(monkeypatch):
    n = telegram(monkeypatch)
    now = time.time()
    monkeypatch.setattr("botkripto.notify.requests.get", lambda *a, **k: R(
        {"ok": True, "result": [msg(1, "/flat", now - 3600), msg(2, "halo", now - 5)]}))
    assert n.poll_messages() == ["halo"]
    assert n.offset == 3  # update lama tetap dikonfirmasi, tidak diproses ulang


def test_409_conflict_is_reported_not_raised(monkeypatch, capsys):
    n = telegram(monkeypatch)
    monkeypatch.setattr("botkripto.notify.requests.get", lambda *a, **k: R({}, 409))
    assert n.poll_messages() == []
    assert "409 Conflict" in capsys.readouterr().out


def test_background_polling_feeds_poll_messages(monkeypatch):
    n = telegram(monkeypatch)
    batches = iter([[msg(1, "/stop")], [msg(2, "halo")]])

    def get(*a, **k):
        try:
            return R({"ok": True, "result": next(batches)})
        except StopIteration:
            time.sleep(0.05)
            return R({"ok": True, "result": []})

    monkeypatch.setattr("botkripto.notify.requests.get", get)
    n.start_polling(long_poll=0)
    got = []
    for _ in range(60):
        got += n.poll_messages()
        if len(got) >= 2:
            break
        time.sleep(0.05)
    n.stop_polling()
    assert got == ["/stop", "halo"]


def test_html_rejected_falls_back_to_plain_text(monkeypatch):
    n = telegram(monkeypatch)
    sent = []

    def post(url, json=None, timeout=None):
        sent.append(json)
        return R({"ok": True}, 400 if json.get("parse_mode") else 200)

    monkeypatch.setattr("botkripto.notify.requests.post", post)
    n.send_markdown("**tebal**")
    assert sent[0]["parse_mode"] == "HTML" and "parse_mode" not in sent[1] and sent[1]["text"] == "**tebal**"


def test_unicode_print_failure_never_blocks_delivery(monkeypatch):
    n = telegram(monkeypatch)
    sent = []
    monkeypatch.setattr("botkripto.notify.requests.post", lambda url, json=None, timeout=None: sent.append(json) or R({"ok": True}))

    def bad_print(*a, **k):
        raise UnicodeEncodeError("charmap", "x", 0, 1, "boom")

    monkeypatch.setattr("builtins.print", bad_print)
    n.send("naik \u2192 turun \U0001F680")
    assert sent


def test_markdown_conversion_escapes_html_and_handles_tables():
    out = to_telegram_html("## Judul\n**BTC** <5% & `x`\n- a\n| h |\n|---|\n| 1 |")
    assert "<b>Judul</b>" in out and "&lt;5% &amp;" in out and "• a" in out and "<pre>| h |" in out


def test_long_answers_split_on_paragraph_boundaries():
    text = "\n\n".join(f"p{i} " + "x" * 900 for i in range(10))
    parts = split_message(text)
    assert all(len(p) <= 3800 for p in parts) and all(p.startswith("p") for p in parts)
    assert "".join(parts).count("x") == 9000


# ---------------------------------------------------------------- .env
def test_env_file_handles_inline_comments_bom_and_quotes(monkeypatch, tmp_path):
    for k in ("A_KEY", "B_ID", "C_Q", "D_MODEL"):
        monkeypatch.delenv(k, raising=False)
    f = tmp_path / ".env"
    f.write_bytes("\ufeffA_KEY=abc\r\nB_ID=   # opsional\r\nC_Q=\"x # y\"\r\nD_MODEL=gem-4  # catatan\r\n".encode("utf-8"))
    config.load_env(str(f))
    import os
    assert (os.environ["A_KEY"], os.environ["B_ID"], os.environ["C_Q"], os.environ["D_MODEL"]) == ("abc", "", "x # y", "gem-4")


def test_slow_chat_does_not_delay_stop_loss_in_bot_step():
    """Regresi keselamatan: dulu step() menunggu LLM (menit) sebelum memeriksa stop loss."""
    from test_bot import Notif as BotNotif, Market, FakeAI, uptrend_df
    from botkripto.broker import PaperBroker
    from botkripto.risk import RiskManager
    from botkripto.runner import Bot
    from botkripto.store import Store
    import pandas as pd

    gate = threading.Event()

    class SlowAI(FakeAI):
        def chat(self, *a):
            gate.wait(3)
            return "lambat"

    c = cfg()
    df = uptrend_df()
    store, n = Store(), BotNotif()
    t = (df.index[-1] + pd.Timedelta(hours=4)).timestamp() + 60
    bot = Bot(c, store, Market(df, float(df["close"].iloc[-1])), PaperBroker(c), RiskManager(c, store),
              SlowAI(), n, lambda: {}, clock=lambda: t, chat_async=True)
    n.messages.append("Bagaimana kondisi BTC hari ini?")
    start = time.monotonic()
    bot.step()
    assert time.monotonic() - start < 1.5  # tidak menunggu LLM
    gate.set()
    bot.chat_worker.join()
