"""Pengujian Indodax TAPI v2 (Fase 1-3: penandatangan, baca-saja, order idempoten, keamanan)."""
from decimal import Decimal
from pathlib import Path
import re

import pytest

from botkripto import indodax_v2 as v2
from botkripto.broker import OrderStatusUnknown
from fake_indodax import FakeIndodaxV2Server


def _client(srv: FakeIndodaxV2Server, now_ms: int = 1_700_000_000_000, **kw) -> v2.IndodaxV2Client:
    return v2.IndodaxV2Client(
        "https://api.indodax.com",
        srv.api_key,
        srv.secret_key,
        time_provider=lambda: now_ms,
        sleep_fn=lambda _s: None,
        transport=srv,
        min_poll_interval=0.0,
        **kw,
    )


def test_repository_config_selects_indodax_v2():
    from helpers import cfg

    assert cfg()["indodax"]["api_version"] == "v2"


def test_official_hmac_sha256_vector():
    # Vektor tetap dari INDODAX-TradeAPI-2-Private.md (bagian SIGNED Endpoint Examples)
    secret = "f60617a68fcce028f0a90bc9eb765d17379eb548cc935c01a7ee3186eecf870e9b68f27a31bcfe8d"
    payload = "symbol=btcidr&limit=100&timestamp=1578304294000&recvWindow=5000"
    assert v2.sign(secret, payload, "sha256") == "58b503019a8f2754af7097b4d981913a8dca9e5cb2b408061cbd48736a940558"


def test_signed_request_deterministic_and_https_enforced():
    prep = v2.build_signed_request(
        "https://api.indodax.com/", "K", "S", "sha256", "POST", "/api/v2/order",
        params={"symbol": "btcidr", "side": "BUY", "price": "100000"},
        now_ms=1_700_000_000_000, recv_window=5000,
    )
    assert prep.body == "symbol=btcidr&side=BUY&price=100000&timestamp=1700000000000&recvWindow=5000"
    assert prep.headers["Sign"] == v2.sign("S", prep.body, "sha256")
    assert prep.headers["X-APIKEY"] == "K"

    with pytest.raises(v2.IndodaxError, match="HTTPS"):
        v2.build_signed_request("http://api.indodax.com", "K", "S", "sha256", "GET", "/api/v2/account")


def test_symbol_roundtrip_and_quantization_no_scientific_notation():
    assert v2.to_v2_symbol("BTC/IDR") == "btcidr"
    assert v2.from_v2_symbol("btcidr") == "BTC/IDR"
    assert v2.from_v2_symbol("ETHIDR") == "ETH/IDR"
    with pytest.raises(v2.OrderRejectedError):
        v2.to_v2_symbol("BTC/USDT")

    q = v2.quantize_down("0.00001999", 8)
    assert q == Decimal("0.00001999")
    assert "e" not in v2.format_decimal(Decimal("0.00000001")).lower()
    assert v2.format_decimal(v2.quantize_down("123456.78", Decimal("1000"))) == "123000"


def test_no_withdraw_code_or_word_in_v2_module():
    src = Path("src/botkripto/indodax_v2.py").read_text(encoding="utf-8").lower()
    assert not re.search(r"withdraw|fiat/withdraw|capital/withdraw", src)


def test_readonly_endpoints_and_error_mapping():
    srv = FakeIndodaxV2Server()
    cli = _client(srv)
    acc = cli.get_balances()
    assert acc["canTrade"] is True
    assert cli.open_orders("BTC/IDR") == []

    srv.fail_next_get_500 = True
    assert cli.get_balances()["uid"] == 123456  # GET diulang tepat 1x pada 500
    assert srv.requests.count(("GET", "/api/v2/account")) == 3

    srv.rate_limit_next = True
    with pytest.raises(v2.RateLimitError) as rl:
        cli.get_balances()
    assert rl.value.retry_after == 0.01

    srv.permission_denied = True
    with pytest.raises(v2.PermissionDeniedError, match="Reading"):
        cli.get_balances()


def test_clock_skew_rejected_and_secrets_never_leak():
    srv = FakeIndodaxV2Server(server_time_ms=1_700_000_010_000)
    cli = _client(srv, now_ms=1_700_000_000_000, max_clock_skew_ms=2000)
    with pytest.raises(v2.ClockSkewError, match="Sinkronkan jam Windows"):
        cli.get_balances()

    srv2 = FakeIndodaxV2Server(api_key="RAHASIA-KEY-999", secret_key="RAHASIA-SECRET-999")
    srv2.permission_denied = True
    cli2 = _client(srv2)
    with pytest.raises(v2.PermissionDeniedError) as exc_info:
        cli2.get_balances()
    assert "RAHASIA-KEY-999" not in str(exc_info.value)
    assert "RAHASIA-SECRET-999" not in repr(exc_info.value)


def test_idempotent_post_timeout_found_vs_unknown_and_no_post_retry():
    srv = FakeIndodaxV2Server()
    srv.fail_next_post_timeout = True
    srv.post_creates_order_on_timeout = True
    cli = _client(srv)

    logs = []
    res = cli.create_order_idempotent("BTC/IDR", "BUY", Decimal("1000000"), Decimal("0.05"),
                                    audit_log=lambda p, k, d: logs.append((p, k, d)))
    assert res["orderId"] == 1001
    assert len(logs) == 1 and logs[0][1] == "v2_order_intent"
    assert srv.requests.count(("POST", "/api/v2/order")) == 1  # POST TIDAK pernah di-retry

    srv.fail_next_post_timeout = True
    srv.post_creates_order_on_timeout = False
    with pytest.raises(OrderStatusUnknown):
        cli.create_order_idempotent("BTC/IDR", "BUY", Decimal("1000000"), Decimal("0.05"))
    assert srv.requests.count(("POST", "/api/v2/order")) == 2  # hanya 1 POST per percobaan


def test_insufficient_balance_and_cancel_order():
    srv = FakeIndodaxV2Server()
    cli = _client(srv)
    with pytest.raises(v2.InsufficientBalanceError):
        cli.create_order_idempotent("BTC/IDR", "BUY", Decimal("1000000"), Decimal("5"))

    srv.next_fill_ratio = 0.0
    o = cli.create_order_idempotent("BTC/IDR", "BUY", Decimal("1000000"), Decimal("0.05"))
    cancelled = cli.cancel_order("BTC/IDR", order_id=o["orderId"])
    assert cancelled["orderId"] == o["orderId"]
    assert cli.get_order("BTC/IDR", order_id=o["orderId"])["status"] == "CANCELLED"


def test_v2_broker_full_partial_unfilled_and_stop_loss():
    from botkripto.broker import IndodaxV2Broker
    from botkripto import cli as climod
    from helpers import cfg

    class FakePubEx:
        markets = {"BTC/IDR": {"precision": {"price": 0, "amount": 8}, "limits": {"cost": {"min": 10000}}}}
        def load_markets(self): return self.markets
        def fetch_ticker(self, p): return {"ask": 1_000_000, "bid": 999_000}

    srv = FakeIndodaxV2Server()
    c = cfg()
    c["indodax"] = {"api_version": "v2", "v2_base_url": "https://api.indodax.com", "v2_signature": "sha256", "fill_poll_seconds": 0}
    b = IndodaxV2Broker(c, client=_client(srv), exchange=FakePubEx(), sleep_fn=lambda _s: None)

    assert b.quote_balance() == 1_000_000.0
    assert b.base_balance("BTC/IDR") == 0.1

    # Terisi penuh
    srv.next_fill_ratio = 1.0
    f = b.buy("BTC/IDR", 100_000, 1_000_000)
    assert f is not None and f.qty > 0 and f.net_idr <= 100_000 * 1.01

    # Terisi sebagian -> sisa dibatalkan dan dihitung dari executedQty
    srv.next_fill_ratio = 0.5
    fp = b.buy("BTC/IDR", 100_000, 1_000_000)
    assert fp is not None and fp.qty < f.qty

    # Tidak terisi -> None
    srv.next_fill_ratio = 0.0
    assert b.buy("BTC/IDR", 100_000, 1_000_000) is None

    # Jual stop-loss darurat (urgent=True)
    srv.next_fill_ratio = 1.0
    s = b.sell("BTC/IDR", 0.05, 999_000, urgent=True)
    assert s is not None and s.net_idr < s.price * s.qty

    # Config v2 tanpa base_url berhenti jelas
    c_bad = cfg()
    c_bad["indodax"] = {"api_version": "v2", "v2_base_url": "", "v2_signature": ""}
    with pytest.raises(RuntimeError, match="docs/indodax_v2_spec.md"):
        climod.build_live_broker(c_bad)


def test_check_indodax_never_posts_order(capsys):
    from botkripto import cli as climod
    from helpers import cfg

    srv = FakeIndodaxV2Server()
    srv.forbid_post_order = True
    c = cfg()
    c["indodax"] = {"api_version": "v2", "v2_base_url": "https://api.indodax.com", "v2_signature": "sha256"}
    rc = climod._check_indodax(c, client=_client(srv))
    out = capsys.readouterr().out
    assert rc == 0
    assert "Saldo IDR bebas" in out and srv.api_key not in out and srv.secret_key not in out


def test_check_indodax_v1_uses_ccxt_balance_read_only(monkeypatch, capsys):
    import sys
    from types import SimpleNamespace

    from botkripto import cli as climod
    from helpers import cfg

    captured = {}

    class ReadOnlyClient:
        def fetch_balance(self):
            return {"free": {"IDR": 12345}}

    def create_client(options):
        captured.update(options)
        return ReadOnlyClient()

    monkeypatch.setenv("INDODAX_API_KEY", "test-api-key")
    monkeypatch.setenv("INDODAX_API_SECRET", "test-api-secret")
    monkeypatch.setitem(sys.modules, "ccxt", SimpleNamespace(indodax=create_client))

    c = cfg()
    c["indodax"] = {"api_version": "v1"}
    rc = climod._check_indodax(c)
    out = capsys.readouterr().out

    assert rc == 0
    assert captured == {
        "apiKey": "test-api-key",
        "secret": "test-api-secret",
        "enableRateLimit": True,
    }
    assert "baca-saja" in out
    assert "test-api-key" not in out and "test-api-secret" not in out


def test_check_indodax_v1_fails_without_credentials(monkeypatch, capsys):
    from botkripto import cli as climod
    from helpers import cfg

    monkeypatch.delenv("INDODAX_API_KEY", raising=False)
    monkeypatch.delenv("INDODAX_API_SECRET", raising=False)
    c = cfg()
    c["indodax"] = {"api_version": "v1"}

    assert climod._check_indodax(c) == 1
    assert "belum tersedia" in capsys.readouterr().out


def test_check_indodax_v1_explains_bad_signature_without_echoing_credentials(capsys):
    from botkripto import cli as climod
    from helpers import cfg

    class InvalidCredentials:
        def fetch_balance(self):
            raise RuntimeError('{"error":"Invalid credentials. Bad sign.","error_code":"bad_sign"}')

    c = cfg()
    c["indodax"] = {"api_version": "v1"}
    rc = climod._check_indodax(c, client=InvalidCredentials())
    out = capsys.readouterr().out

    assert rc == 1
    assert "bad_sign" in out
    assert "versi kunci cocok" in out

