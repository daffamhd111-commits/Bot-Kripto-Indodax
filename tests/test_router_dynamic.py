"""ResilientLLMRouter: katalog model dinamis (404), cooldown, proxy, vendor."""
import httpx
import openai
import pytest

from botkripto import ai_resilient_client as arc
from botkripto.ai_resilient_client import ProviderNode, ResilientLLMRouter, pick_text_models, vendor_of

GROQ = "https://api.groq.com/openai/v1"


def err(status, message="x"):
    request = httpx.Request("POST", GROQ + "/chat/completions")
    response = httpx.Response(status, request=request)
    cls = {404: openai.NotFoundError, 400: openai.BadRequestError, 401: openai.AuthenticationError,
           429: openai.RateLimitError, 500: openai.InternalServerError}[status]
    return cls(message, response=response, body=None)


class Msg:
    def __init__(self, content):
        self.message = type("M", (), {"content": content})()
        self.finish_reason = "stop"


class FakeClient:
    def __init__(self, behaviors, catalog=()):
        self.behaviors, self.catalog, self.calls, self.list_calls = behaviors, list(catalog), [], 0
        outer = self
        self.chat = type("C", (), {"completions": type("CC", (), {"create": staticmethod(outer._create)})()})()
        self.models = type("MM", (), {"list": staticmethod(outer._list)})()

    def _create(self, **kw):
        self.calls.append(kw["model"])
        out = self.behaviors.get(kw["model"], "ok-" + kw["model"])
        if isinstance(out, Exception):
            raise out
        return type("R", (), {"choices": [Msg(out)]})()

    def _list(self):
        self.list_calls += 1
        return [type("Mo", (), {"id": i})() for i in self.catalog]


def router(client, nodes, now=None, **kw):
    r = ResilientLLMRouter("uji", nodes, clock=(lambda: now[0]) if now else None or __import__("time").monotonic, **kw)
    r._openai_client = lambda node: client
    return r


def node(model="qwen/qwen3-32b", name="Groq", url=GROQ, **kw):
    return ProviderNode(name, url, "k", model, **kw)


def test_404_triggers_catalog_discovery_and_retry_without_failing():
    client = FakeClient({"qwen/qwen3-32b": err(404, "model not found")},
                        catalog=["whisper-large-v3", "meta-llama/llama-guard-4-12b", "openai/gpt-oss-120b"])
    r = router(client, [node()])
    out = r.chat("s", "u")
    assert out["content"] == "ok-openai/gpt-oss-120b" and out["model_discovered"] and out["vendor"] == "openai"
    assert client.calls == ["qwen/qwen3-32b", "openai/gpt-oss-120b"] and client.list_calls == 1
    assert "tidak tersedia" in out["failed_routes"][0]


def test_discovered_model_is_remembered_no_second_404():
    client = FakeClient({"qwen/qwen3-32b": err(404)}, catalog=["openai/gpt-oss-120b"])
    r = router(client, [node()])
    r.chat("s", "u")
    r.chat("s", "u")
    assert client.calls.count("qwen/qwen3-32b") == 1 and client.list_calls == 1


def test_discovery_skips_non_text_models_and_honours_hints():
    ids = ["whisper-large-v3", "playai-tts", "llama-guard-4", "text-embedding-3", "openai/gpt-oss-20b",
           "qwen/qwen3.6-27b", "openai/gpt-oss-120b", "groq/compound", "bad id!"]
    n = node(model_hints=("gpt-oss-120b", "qwen3.6"))
    assert pick_text_models(ids, n, exclude={"x"}) == ["openai/gpt-oss-120b", "qwen/qwen3.6-27b", "openai/gpt-oss-20b"]


def test_without_hints_first_active_text_model_in_catalog_order_wins():
    assert pick_text_models(["whisper-x", "alpha-chat", "beta-chat"], node(model="gone")) == ["alpha-chat", "beta-chat"]


def test_gemini_openai_endpoint_models_prefix_is_stripped():
    n = node(model="gemini-gone", url="https://generativelanguage.googleapis.com/v1beta/openai/")
    assert pick_text_models(["models/gemini-2.5-flash", "models/gemini-2.5-flash-image", "models/embedding-001"], n) == ["gemini-2.5-flash"]


def test_openrouter_replacements_are_free_only_unless_allowed():
    ids = ["deepseek/deepseek-v4-flash", "deepseek/deepseek-r1-0528:free", "openai/gpt-5"]
    n = node(model="deepseek/deepseek-r1:free", url="https://openrouter.ai/api/v1")
    assert pick_text_models(ids, n) == ["deepseek/deepseek-r1-0528:free"]
    paid = node(model="deepseek/deepseek-r1:free", url="https://openrouter.ai/api/v1", allow_paid=True)
    assert "deepseek/deepseek-v4-flash" in pick_text_models(ids, paid)


def test_decommissioned_400_is_treated_like_missing_model():
    client = FakeClient({"old": err(400, "The model `old` has been decommissioned")}, catalog=["new-chat"])
    assert router(client, [node(model="old")]).chat("s", "u")["content"] == "ok-new-chat"


def test_comma_candidates_become_ordered_nodes_and_first_alive_wins():
    nodes = [node(model="m1", name="Groq[m1]"), node(model="m2", name="Groq[m2]")]
    client = FakeClient({"m1": err(401)})
    out = router(client, nodes).chat("s", "u")
    assert out["content"] == "ok-m2" and out["provider_used"] == "Groq[m2]" and client.list_calls == 0   # 401 bukan 404


def test_no_replacement_cools_node_hard_then_falls_to_next_route_and_recovers():
    now = [0.0]
    dead, alive = node(model="gone", name="A"), node(model="fine", name="B", url="https://openrouter.ai/api/v1")
    client = FakeClient({"gone": err(404)}, catalog=[])
    r = router(client, [dead, alive], now=now)
    assert r.chat("s", "u")["provider_used"] == "B"
    client.calls.clear()
    out = r.chat("s", "u")                                     # A sedang cooldown: tidak dipanggil sama sekali
    assert "gone" not in client.calls and "cooldown" in out["failed_routes"][0]
    now[0] = 901.0                                             # jeda habis -> auto-rejoin
    r.chat("s", "u")
    assert "gone" in client.calls


def test_transient_failure_gets_short_cooldown_not_discovery():
    now = [0.0]
    client = FakeClient({"m": err(500)})
    r = router(client, [node(model="m")], now=now)
    with pytest.raises(RuntimeError, match="gagal"):
        r.chat("s", "u")
    with pytest.raises(RuntimeError, match="cooldown"):
        r.chat("s", "u")
    now[0] = 46.0
    client.behaviors = {}
    assert r.chat("s", "u")["content"] == "ok-m" and client.list_calls == 0


def test_quota_429_is_hard_but_plain_429_is_short():
    r = ResilientLLMRouter("x", [node()])
    assert r._cooldown_for(err(429, "You exceeded your current quota")) == r.cooldown_hard
    assert r._cooldown_for(err(429, "rate limit reached")) == r.cooldown_rate
    assert r._cooldown_for(err(401)) == r.cooldown_hard and r._cooldown_for(RuntimeError("jawaban kosong")) == 0


def test_all_routes_failing_raises_with_every_reason():
    client = FakeClient({"a": err(401), "b": err(500)})
    r = router(client, [node(model="a", name="A"), node(model="b", name="B")])
    with pytest.raises(RuntimeError) as exc:
        r.chat("s", "u")
    assert "A:" in str(exc.value) and "B:" in str(exc.value)


def test_plain_http_routes_are_dropped_from_chain():
    assert ResilientLLMRouter("x", [node(url="http://evil.example.com/v1")]).chain == []


def test_proxy_is_given_directly_to_transport_and_transport_retries_disabled(monkeypatch):
    captured = {}

    class FakeTransport:
        def __init__(self, **kw):
            captured.update(kw)

        def handle_request(self, request):
            raise AssertionError("tidak dipakai")

        def close(self):
            pass

    monkeypatch.setattr(arc.httpx, "HTTPTransport", FakeTransport)
    monkeypatch.setattr(arc, "getproxies", lambda: {"https": "http://proxy.kantor:3128"})
    monkeypatch.delenv("NO_PROXY", raising=False)
    monkeypatch.delenv("no_proxy", raising=False)
    r = ResilientLLMRouter("x", [node()])
    r._http_client(node())
    assert captured["proxy"] == "http://proxy.kantor:3128" and captured["retries"] == 0


def test_no_proxy_bypass_is_respected(monkeypatch):
    monkeypatch.setattr(arc, "getproxies", lambda: {"https": "http://proxy.kantor:3128"})
    monkeypatch.setenv("NO_PROXY", "api.groq.com")
    assert ResilientLLMRouter("x", [node()])._proxy_for(GROQ) is None


def test_vendor_attribution_distinguishes_real_independence():
    assert vendor_of("https://openrouter.ai/api/v1", "deepseek/deepseek-r1:free") == "deepseek"
    assert vendor_of(GROQ, "openai/gpt-oss-120b") == "openai"
    assert vendor_of(GROQ, "qwen/qwen3.6-27b") == "alibaba"
    assert vendor_of("https://generativelanguage.googleapis.com/v1beta/openai/", "gemini-2.5-flash") == "google"
    assert vendor_of("https://openrouter.ai/api/v1", "google/gemini-2.5-flash:free") == "google"   # lewat OpenRouter tetap Google
