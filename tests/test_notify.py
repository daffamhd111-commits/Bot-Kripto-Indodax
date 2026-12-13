from botkripto.notify import Notifier


class FakeResponse:
    def __init__(self, payload):
        self.payload = payload

    def raise_for_status(self):
        return None

    def json(self):
        return self.payload


def update(update_id, chat_id, chat_type, user_id, text):
    return {
        "update_id": update_id,
        "message": {
            "chat": {"id": chat_id, "type": chat_type},
            "from": {"id": user_id},
            "text": text,
        },
    }


def configure_telegram(monkeypatch, chat_id, user_id=None):
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", "test-token")
    monkeypatch.setenv("TELEGRAM_CHAT_ID", str(chat_id))
    if user_id is None:
        monkeypatch.delenv("TELEGRAM_USER_ID", raising=False)
    else:
        monkeypatch.setenv("TELEGRAM_USER_ID", str(user_id))


def test_private_chat_accepts_only_the_configured_chat_owner(monkeypatch):
    configure_telegram(monkeypatch, 42)
    monkeypatch.setattr(
        "botkripto.notify.requests.get",
        lambda *args, **kwargs: FakeResponse({
            "ok": True,
            "result": [
                update(1, 42, "private", 42, "hello"),
                update(2, 42, "private", 99, "/flat"),
            ],
        }),
    )

    assert Notifier().poll_messages() == ["hello"]


def test_group_chat_requires_matching_authorized_user(monkeypatch):
    configure_telegram(monkeypatch, -100, user_id=42)
    monkeypatch.setattr(
        "botkripto.notify.requests.get",
        lambda *args, **kwargs: FakeResponse({
            "ok": True,
            "result": [
                update(1, -100, "group", 42, "/stop"),
                update(2, -100, "group", 99, "/flat"),
            ],
        }),
    )

    assert Notifier().poll_messages() == ["/stop"]


def test_group_messages_are_rejected_without_user_allowlist(monkeypatch):
    configure_telegram(monkeypatch, -100)
    monkeypatch.setattr(
        "botkripto.notify.requests.get",
        lambda *args, **kwargs: FakeResponse({
            "ok": True,
            "result": [update(1, -100, "group", 42, "/flat")],
        }),
    )

    assert Notifier().poll_messages() == []


def test_telegram_poll_connection_errors_are_throttled_and_marked(monkeypatch, capsys):
    import requests

    configure_telegram(monkeypatch, 42)

    def fail(*args, **kwargs):
        raise requests.ConnectionError("network unavailable")

    monkeypatch.setattr("botkripto.notify.requests.get", fail)
    notifier = Notifier()

    assert notifier.poll_messages() == []
    assert notifier._poll_failed
    notifier.poll_messages()

    assert capsys.readouterr().out.count("mengambil pesan gagal") == 1


def test_telegram_poll_retry_delay_grows_and_is_capped():
    delay = Notifier._poll_retry_delay

    assert [delay(failures) for failures in (1, 2, 6, 8)] == [2.0, 4.0, 60.0, 60.0]
