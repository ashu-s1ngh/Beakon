"""Sending through the Gmail API over HTTPS: what Render's free plan allows, since it blocks SMTP ports.

Google is faked: the tests check what is sent where, that tokens never surface in errors, and how a provider is chosen.
"""

import asyncio
import base64
import email
from email import policy

import pytest
from pydantic import SecretStr

from app.services import mailer


class FakeResponse:
    def __init__(self, status, data):
        self.status, self.data = status, data

    async def json(self, content_type=None):
        return self.data

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        return False


class FakeGoogle:
    def __init__(self, token_status=200, token_data=None, send_status=200, send_data=None, error=None):
        self.answers = {
            mailer.GMAIL_TOKEN_URL: FakeResponse(token_status, {"access_token": "ya29.access"} if token_data is None else token_data),
            mailer.GMAIL_SEND_URL: FakeResponse(send_status, {"id": "18c0ffee"} if send_data is None else send_data),
        }
        self.error = error
        self.posts = []

    def __call__(self, **kwargs):
        return self

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        return False

    def post(self, url, **kwargs):
        self.posts.append((url, kwargs))
        if self.error:
            raise self.error
        return self.answers[url]


@pytest.fixture
def gmail_env(monkeypatch):
    s = mailer.settings
    monkeypatch.setattr(s, "GMAIL_CLIENT_ID", "123.apps.googleusercontent.com")
    monkeypatch.setattr(s, "GMAIL_CLIENT_SECRET", SecretStr("GOCSPX-secret"))
    monkeypatch.setattr(s, "GMAIL_REFRESH_TOKEN", SecretStr("1//0refresh-token"))
    monkeypatch.setattr(s, "GMAIL_SENDER", "ashu@gmail.com")
    monkeypatch.setattr(s, "OUTREACH_PROVIDER", "auto")
    monkeypatch.setattr(s, "OUTREACH_FROM_NAME", "LeadSense")
    monkeypatch.setattr(s, "OUTREACH_REPLY_TO", "")
    monkeypatch.setattr(s, "OUTREACH_UNSUBSCRIBE_TEXT", "")
    monkeypatch.setattr(s, "RESEND_API_KEY", SecretStr("re_key"))
    monkeypatch.setattr(s, "SMTP_HOST", "smtp.gmail.com")

    def install(**kwargs):
        fake = FakeGoogle(**kwargs)
        monkeypatch.setattr("app.services.mailer.aiohttp.ClientSession", fake)
        return fake

    return install


def sent_message(fake):
    url, kwargs = fake.posts[1]
    assert url == mailer.GMAIL_SEND_URL
    raw = base64.urlsafe_b64decode(kwargs["json"]["raw"])
    return email.message_from_bytes(raw, policy=policy.default), kwargs


def send(**kwargs):
    base = {"to_email": "maya@nimbus.io", "subject": "quick idea for Nimbus", "body": "Hi Maya,\n\nAn idea."}
    return asyncio.run(mailer.send_outreach_email(**{**base, **kwargs}))


def test_auto_prefers_gmail_and_sends_from_the_owner_with_signature_and_opt_out(gmail_env):
    fake = gmail_env()
    result = send(signature="Best,\nAshu Singh", from_name="Ashu from Kora Studios")
    assert (result.provider, result.message_id) == ("gmail", "18c0ffee")

    token_url, token_kwargs = fake.posts[0]
    assert token_url == "https://oauth2.googleapis.com/token"
    assert token_kwargs["data"]["grant_type"] == "refresh_token"
    msg, kwargs = sent_message(fake)
    assert kwargs["headers"]["Authorization"] == "Bearer ya29.access"
    assert msg["From"] == "Ashu from Kora Studios <ashu@gmail.com>"
    assert msg["To"] == "maya@nimbus.io"
    assert msg["Message-ID"].endswith("@gmail.com>")
    body = msg.get_content()
    assert body.index("An idea.") < body.index("Best,\nAshu Singh") < body.index(mailer.DEFAULT_UNSUBSCRIBE_TEXT)


def test_only_googles_two_fixed_addresses_are_called(gmail_env):
    fake = gmail_env()
    send()
    assert [url for url, _ in fake.posts] == [
        "https://oauth2.googleapis.com/token",
        "https://gmail.googleapis.com/gmail/v1/users/me/messages/send",
    ]


@pytest.mark.parametrize("kwargs,expected", [
    ({"token_status": 400, "token_data": {"error": "invalid_grant", "error_description": "1//0refresh-token expired"}}, "sign-in was refused (400)"),
    ({"token_data": {}}, "sign-in was refused (200)"),
    ({"send_status": 403, "send_data": {"error": {"message": "GOCSPX-secret insufficient"}}}, "refused the message (403)"),
    ({"error": OSError("ya29.access boom")}, "Gmail request failed: OSError"),
])
def test_errors_name_the_status_never_a_token_or_googles_text(gmail_env, kwargs, expected):
    gmail_env(**kwargs)
    with pytest.raises(mailer.MailerSendError) as err:
        send()
    text = str(err.value)
    assert expected in text
    for secret in ("1//0refresh-token", "GOCSPX-secret", "ya29.access", "invalid_grant", "expired"):
        assert secret not in text


def test_a_name_cannot_add_an_address_or_a_header(gmail_env):
    fake = gmail_env()
    send(from_name='Ashu, evil@x.io\r\nBcc: all@x.io')
    msg, _ = sent_message(fake)
    assert msg["Bcc"] is None
    assert [addr.addr_spec for addr in msg["From"].addresses] == ["ashu@gmail.com"]


def test_without_a_profile_name_the_configured_name_is_used(gmail_env):
    fake = gmail_env()
    send()
    msg, _ = sent_message(fake)
    assert msg["From"] == "LeadSense <ashu@gmail.com>"


def test_asking_for_gmail_without_its_settings_is_a_config_error(gmail_env, monkeypatch):
    gmail_env()
    monkeypatch.setattr(mailer.settings, "GMAIL_REFRESH_TOKEN", SecretStr(""))
    with pytest.raises(mailer.MailerConfigError):
        send(provider="gmail")


def test_auto_without_gmail_falls_back_to_resend(gmail_env, monkeypatch):
    gmail_env()
    monkeypatch.setattr(mailer.settings, "GMAIL_SENDER", "")
    monkeypatch.setattr(mailer.settings, "RESEND_FROM_EMAIL", "ashu@kora.example")  # not left to the local .env
    calls = []

    async def fake_resend(**kwargs):
        calls.append(kwargs)
        return mailer.SendResult(provider="resend", message_id="r1")

    monkeypatch.setattr(mailer, "_send_via_resend", fake_resend)
    assert send().provider == "resend"


@pytest.mark.parametrize("bad", ["has space", "line\nbreak", "tab\there", "ünicode"])
def test_gmail_credentials_must_be_header_safe(bad):
    from app.core.config import Settings
    with pytest.raises(Exception):
        Settings(GMAIL_REFRESH_TOKEN=bad, _env_file=None)


def test_profile_keeps_a_from_name(client):
    resp = client.put("/outreach/profile", json={"sender_name": "Ashu Singh", "from_name": "Ashu  from Kora Studios"})
    assert resp.status_code == 200 and resp.json()["from_name"] == "Ashu from Kora Studios"
    assert client.put("/outreach/profile", json={"from_name": "a\nb"}).status_code == 422


def test_the_dashboard_can_ask_for_gmail(client, session_factory, monkeypatch):
    from tests.test_outreach_tracking import insert_lead

    seen = {}

    async def fake_send(**kwargs):
        seen.update(kwargs)
        return mailer.SendResult(provider="gmail", message_id="g1")

    async def mx_ok(session, domain):
        return True

    monkeypatch.setattr("app.api.agency.send_outreach_email", fake_send)
    monkeypatch.setattr("app.api.agency.check_domain_mx", mx_ok)
    client.put("/outreach/profile", json={"from_name": "Ashu from Kora Studios"})
    lead_id = insert_lead(session_factory, url="https://nimbus.io/x", contact_email="maya@nimbus.io")
    draft = client.post(f"/leads/{lead_id}/outreach", json={"body": "Hi"}).json()
    resp = client.post(f"/outreach/{draft['id']}/send", json={"provider": "gmail"})
    assert resp.status_code == 200 and resp.json()["provider"] == "gmail"
    assert seen["provider"] == "gmail" and seen["from_name"] == "Ashu from Kora Studios"


def test_readiness_says_which_way_sends_and_never_a_secret(gmail_env, client):
    # Session 37: the From addresses are listed now, so the dashboard can offer them; keys and tokens never are.
    gmail_env()
    body = client.get("/outreach/providers").json()
    assert body["gmail"] is True and body["sends_with"] == "gmail"
    assert body["senders"] == ["ashu@gmail.com"]
    for secret in ("GOCSPX-secret", "1//0refresh-token", "re_key", "secret"):
        assert secret not in str(body).lower()


def test_readiness_without_anything_set_up(monkeypatch, client):
    s = mailer.settings
    for name in ("GMAIL_REFRESH_TOKEN", "RESEND_API_KEY"):
        monkeypatch.setattr(s, name, SecretStr(""))
    monkeypatch.setattr(s, "SMTP_HOST", "")
    monkeypatch.setattr(s, "OUTREACH_PROVIDER", "auto")
    assert client.get("/outreach/providers").json()["sends_with"] is None


def test_a_follow_up_is_sent_as_a_reply_in_the_same_gmail_thread(gmail_env):
    fake = gmail_env(send_data={"id": "18c0ffee", "threadId": "18cabc123"})
    first = send()
    assert first.thread_id == "18cabc123" and first.rfc_message_id.startswith("<")

    fake2 = gmail_env()
    send(subject="Re: quick idea for Nimbus", reply_to=mailer.ThreadRef(first.rfc_message_id, first.thread_id))
    msg, kwargs = sent_message(fake2)
    assert kwargs["json"]["threadId"] == "18cabc123"
    assert msg["In-Reply-To"] == first.rfc_message_id == msg["References"]


@pytest.mark.parametrize("ref", [
    mailer.ThreadRef("<x>\r\nBcc: all@evil.io", "18cabc123; drop"),
    mailer.ThreadRef("no-brackets@x", "../../users"),
])
def test_stored_thread_ids_of_odd_shape_are_not_used(gmail_env, ref):
    fake = gmail_env()
    send(reply_to=ref)
    msg, kwargs = sent_message(fake)
    assert "threadId" not in kwargs["json"] and msg["In-Reply-To"] is None and msg["Bcc"] is None


def backdate_sends(session_factory, days: int = 5):
    """Moves every sent email back in time: a follow-up waits some days after the previous one."""
    from datetime import datetime, timedelta, timezone
    from sqlalchemy import update
    from app.db.models import OutreachLog

    async def go():
        async with session_factory() as session:
            await session.execute(update(OutreachLog).where(OutreachLog.status == "sent").values(
                sent_at=datetime.now(timezone.utc) - timedelta(days=days)))
            await session.commit()

    asyncio.run(go())


def test_follow_ups_reuse_the_first_emails_thread_and_subject(client, session_factory, monkeypatch):
    from tests.test_outreach_tracking import insert_lead

    calls = []

    async def fake_send(**kwargs):
        calls.append(kwargs)
        n = len(calls)
        return mailer.SendResult(provider="gmail", message_id=f"g{n}", rfc_message_id=f"<m{n}@gmail.com>",
                                 thread_id="18cabc123" if n == 1 else "18cabc123")

    async def mx_ok(session, domain):
        return True

    monkeypatch.setattr("app.api.agency.send_outreach_email", fake_send)
    monkeypatch.setattr("app.api.agency.check_domain_mx", mx_ok)
    lead_id = insert_lead(session_factory, url="https://nimbus.io/t", contact_email="maya@nimbus.io")
    first = client.post(f"/leads/{lead_id}/outreach", json={"subject": "nimbus demo", "body": "Hi"}).json()
    assert client.post(f"/outreach/{first['id']}/send").status_code == 200
    assert calls[0]["reply_to"] is None and calls[0]["subject"] == "nimbus demo"

    bump = client.post(f"/leads/{lead_id}/outreach", json={"step_number": 2, "subject": "following up", "body": "Bump"}).json()
    backdate_sends(session_factory)
    sent = client.post(f"/outreach/{bump['id']}/send").json()
    assert calls[1]["subject"] == "Re: nimbus demo" and sent["subject"] == "Re: nimbus demo"
    assert calls[1]["reply_to"] == mailer.ThreadRef("<m1@gmail.com>", "18cabc123")

    backdate_sends(session_factory)
    third = client.post(f"/leads/{lead_id}/outreach", json={"step_number": 3, "body": "Last one"}).json()
    client.post(f"/outreach/{third['id']}/send")
    assert calls[2]["subject"] == "Re: nimbus demo" and calls[2]["reply_to"].rfc_message_id == "<m1@gmail.com>"


def test_a_follow_up_with_no_earlier_email_keeps_its_own_subject(client, session_factory, monkeypatch):
    from tests.test_outreach_tracking import insert_lead

    calls = []

    async def fake_send(**kwargs):
        calls.append(kwargs)
        return mailer.SendResult(provider="gmail", message_id="g1")

    async def mx_ok(session, domain):
        return True

    monkeypatch.setattr("app.api.agency.send_outreach_email", fake_send)
    monkeypatch.setattr("app.api.agency.check_domain_mx", mx_ok)
    lead_id = insert_lead(session_factory, url="https://solo.io/t", contact_email="sam@solo.io")
    bump = client.post(f"/leads/{lead_id}/outreach", json={"step_number": 2, "subject": "checking in", "body": "Hi"}).json()
    client.post(f"/outreach/{bump['id']}/send")
    assert calls[0]["subject"] == "checking in" and calls[0]["reply_to"] is None


def test_a_send_as_address_can_be_picked_and_others_are_refused(gmail_env, monkeypatch):
    monkeypatch.setattr(mailer.settings, "GMAIL_SEND_AS", "hello@korastudios.example")
    fake = gmail_env()
    result = send(from_email="Hello@KoraStudios.example", from_name="Ashu from Kora Studios")
    msg, _ = sent_message(fake)
    assert msg["From"] == "Ashu from Kora Studios <hello@korastudios.example>"
    assert msg["Message-ID"].endswith("@korastudios.example>")
    assert result.from_email == "hello@korastudios.example"
    assert send().from_email == "ashu@gmail.com"                     # the account's own address by default
    with pytest.raises(mailer.MailerConfigError, match="send-as"):
        send(from_email="ceo@bigcorp.example")
    with pytest.raises(mailer.MailerConfigError, match="only when sending with Gmail"):
        send(from_email="hello@korastudios.example", provider="resend")


@pytest.mark.parametrize("value,ok", [
    ("a@kora.example, B@Kora.example", "a@kora.example,b@kora.example"),
    ("", ""),
    ("not an address", None),
    ("a@kora.example\r\nBcc: x@y.z", None),
])
def test_send_as_setting_holds_only_addresses(value, ok):
    from app.core.config import Settings
    if ok is None:
        with pytest.raises(Exception):
            Settings(_env_file=None, GMAIL_SEND_AS=value)
    else:
        assert Settings(_env_file=None, GMAIL_SEND_AS=value).GMAIL_SEND_AS == ok


def test_a_follow_up_goes_from_the_address_the_first_email_used(gmail_env, client, session_factory, monkeypatch):
    monkeypatch.setattr(mailer.settings, "GMAIL_SEND_AS", "hello@korastudios.example")
    seen = []

    async def fake_send(**kw):
        seen.append(kw.get("from_email"))
        return mailer.SendResult(provider="gmail", message_id="m", from_email=kw.get("from_email") or "ashu@gmail.com")

    async def mx_ok(session, domain):
        return True

    monkeypatch.setattr("app.api.agency.send_outreach_email", fake_send)
    monkeypatch.setattr("app.api.agency.check_domain_mx", mx_ok)
    gmail_env()
    lead = client.post("/leads/", json={"title": "Nimbus", "url": "https://nimbus.io/x", "source": "manual"}).json()
    client.patch(f"/leads/{lead['id']}", json={"contact_email": "maya@nimbus.io"})
    first = client.post(f"/leads/{lead['id']}/outreach", json={"step_number": 1, "channel": "email", "subject": "idea", "body": "Hi"}).json()
    sent = client.post(f"/outreach/{first['id']}/send", json={"from_email": "hello@korastudios.example"}).json()
    assert sent["sender_email"] == "hello@korastudios.example"
    backdate_sends(session_factory, days=4)
    second = client.post(f"/leads/{lead['id']}/outreach", json={"step_number": 2, "channel": "email", "subject": "idea", "body": "Bump"}).json()
    assert client.post(f"/outreach/{second['id']}/send").status_code == 200
    assert seen == ["hello@korastudios.example", "hello@korastudios.example"]
    bad = client.post(f"/outreach/{second['id']}/send", json={"from_email": "nope"})
    assert bad.status_code == 422


@pytest.mark.parametrize("value,ok", [
    ("Kora Studios <Hello@Kora.example>", "hello@kora.example"),
    ('"hello@kora.example"; mailto:ashu@gmail.com', "hello@kora.example,ashu@gmail.com"),
    ("  hello@kora.example ,", "hello@kora.example"),
    ("a@kora.example b@kora.example", None),
])
def test_send_as_takes_addresses_the_way_people_paste_them(value, ok):
    from app.core.config import Settings
    if ok is None:
        with pytest.raises(Exception, match="GMAIL_SEND_AS"):
            Settings(_env_file=None, GMAIL_SEND_AS=value)
    else:
        assert Settings(_env_file=None, GMAIL_SEND_AS=value).GMAIL_SEND_AS == ok
