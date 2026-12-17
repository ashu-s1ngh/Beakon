import pytest
from pydantic import SecretStr

from app.core.config import settings
from app.services import mailer
from app.services.mailer import MailerConfigError, _send_via_smtp

KEY = "test-key-123"

READ_ROUTES = (
    "/leads/",
    "/leads/export",
    "/leads/radar",
    "/leads/radar/presets",
    "/leads/sources",
    "/leads/1/similar",
    "/team",
    "/outreach/due",
    "/outreach/suppressions",
    "/runs/recent",
)


@pytest.fixture
def keyed(monkeypatch):
    monkeypatch.setattr(settings, "AUTH_REQUIRED", True)
    monkeypatch.setattr(settings, "API_WRITE_KEY", SecretStr(KEY))


@pytest.mark.parametrize("path", READ_ROUTES)
def test_reads_refuse_without_key(client, keyed, path):
    assert client.get(path).status_code == 401
    assert client.get(path, headers={"X-API-Key": "wrong"}).status_code == 401


@pytest.mark.parametrize("path", READ_ROUTES)
def test_reads_accept_key(client, keyed, path):
    by_header = client.get(path, headers={"X-API-Key": KEY})
    by_bearer = client.get(path, headers={"Authorization": f"Bearer {KEY}"})
    # 404 is fine for /leads/1/similar on an empty database: the key was accepted.
    assert by_header.status_code in (200, 404)
    assert by_bearer.status_code == by_header.status_code


def test_reads_need_key_when_auth_required_and_key_missing(client, monkeypatch):
    monkeypatch.setattr(settings, "AUTH_REQUIRED", True)
    monkeypatch.setattr(settings, "API_WRITE_KEY", SecretStr(""))
    assert client.get("/leads/").status_code == 401


def test_health_and_dashboard_stay_open(client, keyed):
    assert client.get("/health").status_code == 200
    assert client.get("/", follow_redirects=False).status_code == 307


def test_reads_open_in_local_dev_without_key(client, monkeypatch):
    monkeypatch.setattr(settings, "AUTH_REQUIRED", False)
    monkeypatch.setattr(settings, "API_WRITE_KEY", SecretStr(""))
    assert client.get("/leads/").status_code == 200


class FakeSMTP:
    instances: list["FakeSMTP"] = []

    def __init__(self, host, port, timeout=None, context=None):
        self.host, self.port, self.context = host, port, context
        self.calls: list[tuple] = []
        FakeSMTP.instances.append(self)

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def starttls(self, context=None):
        self.calls.append(("starttls", context))

    def login(self, user, password):
        self.calls.append(("login", user))

    def send_message(self, msg, from_addr=None, to_addrs=None):
        self.calls.append(("send", to_addrs))


class FakeSMTPSSL(FakeSMTP):
    pass


@pytest.fixture
def smtp(monkeypatch):
    FakeSMTP.instances = []
    monkeypatch.setattr(mailer.smtplib, "SMTP", FakeSMTP)
    monkeypatch.setattr(mailer.smtplib, "SMTP_SSL", FakeSMTPSSL)
    monkeypatch.setattr(settings, "SMTP_HOST", "smtp.example.com")
    monkeypatch.setattr(settings, "SMTP_USERNAME", "user")
    monkeypatch.setattr(settings, "SMTP_PASSWORD", SecretStr("pw"))
    monkeypatch.setattr(settings, "OUTREACH_REPLY_TO", "")
    return monkeypatch


def send():
    return _send_via_smtp(
        to_email="a@b.com", subject="hi", body="hello", from_header="Me <me@x.com>", from_email="me@x.com"
    )


def test_port_465_with_tls_uses_implicit_tls(smtp):
    smtp.setattr(settings, "SMTP_PORT", 465)
    smtp.setattr(settings, "SMTP_USE_TLS", True)
    send()
    (server,) = FakeSMTP.instances
    assert isinstance(server, FakeSMTPSSL)
    assert server.context is not None and server.context.check_hostname
    assert [c[0] for c in server.calls] == ["login", "send"]


def test_port_587_with_tls_uses_verified_starttls(smtp):
    smtp.setattr(settings, "SMTP_PORT", 587)
    smtp.setattr(settings, "SMTP_USE_TLS", True)
    send()
    (server,) = FakeSMTP.instances
    assert not isinstance(server, FakeSMTPSSL)
    kind, context = server.calls[0]
    assert kind == "starttls" and context is not None and context.check_hostname
    assert [c[0] for c in server.calls] == ["starttls", "login", "send"]


@pytest.mark.parametrize("port", [465, 587, 25])
def test_login_without_tls_is_refused(smtp, port):
    smtp.setattr(settings, "SMTP_PORT", port)
    smtp.setattr(settings, "SMTP_USE_TLS", False)
    with pytest.raises(MailerConfigError):
        send()
    assert FakeSMTP.instances == []


def test_no_tls_allowed_without_credentials(smtp):
    smtp.setattr(settings, "SMTP_PORT", 1025)
    smtp.setattr(settings, "SMTP_USE_TLS", False)
    smtp.setattr(settings, "SMTP_USERNAME", "")
    smtp.setattr(settings, "SMTP_PASSWORD", SecretStr(""))
    send()
    (server,) = FakeSMTP.instances
    assert [c[0] for c in server.calls] == ["send"]
