"""The mailbox check before a send (app/services/email_check.py): free checks always, Reoon when a key is set."""

import asyncio
from datetime import datetime, timezone

from pydantic import SecretStr
import pytest

from app.db.models import Lead, OutreachLog
from app.services import email_check
from app.services.email_check import EmailVerdict, basic_verdict, check_email
from app.services.mailer import SendResult


def test_free_checks_refuse_throwaway_inboxes_and_flag_shared_ones():
    assert basic_verdict("x@mailinator.com").blocked
    assert basic_verdict("support@acme.io").status == "role_account"
    assert not basic_verdict("support@acme.io").blocked
    assert basic_verdict("dana@acme.io").status == "not_checked"


class FakeResp:
    def __init__(self, status, body):
        self.status, self._body = status, body
        self.content = self

    async def read(self, n):
        return self._body[:n]

    async def __aenter__(self):
        return self

    async def __aexit__(self, *a):
        return False


def fake_session(status, body, seen):
    class Session:
        def __init__(self, **kw):
            pass

        def get(self, url, params=None, allow_redirects=True):
            seen.append((url, dict(params), allow_redirects))
            return FakeResp(status, body)

        async def __aenter__(self):
            return self

        async def __aexit__(self, *a):
            return False

    return Session


@pytest.mark.parametrize("body,status,expected", [
    (b'{"status":"safe"}', 200, "safe"),
    (b'{"status":"invalid"}', 200, "invalid"),
    (b'{"status":"catch_all"}', 200, "catch_all"),
    (b'{"status":"something new"}', 200, "unknown"),
    (b'not json', 200, "unknown"),
    (b'{"status":"safe"}', 429, "unknown"),
])
def test_reoon_answers_are_read_strictly(monkeypatch, body, status, expected):
    seen = []
    monkeypatch.setattr(email_check.settings, "EMAIL_VERIFY_API_KEY", SecretStr("k-123"))
    monkeypatch.setattr(email_check.aiohttp, "ClientSession", fake_session(status, body, seen))
    verdict = asyncio.run(check_email(" Dana@Acme.io "))
    assert verdict.status == expected and verdict.by == "reoon"
    url, params, redirects = seen[0]
    assert url == "https://emailverifier.reoon.com/api/v1/verify"
    assert params == {"email": "dana@acme.io", "key": "k-123", "mode": "power"} and redirects is False


def test_without_a_key_nothing_leaves_leadsense(monkeypatch):
    monkeypatch.setattr(email_check.settings, "EMAIL_VERIFY_API_KEY", SecretStr(""))

    def no_network(**kw):
        raise AssertionError("no request without a key")

    monkeypatch.setattr(email_check.aiohttp, "ClientSession", no_network)
    assert asyncio.run(check_email("dana@acme.io")).status == "not_checked"


def make_draft(session_factory, email):
    async def go():
        async with session_factory() as session:
            lead = Lead(title="Acme", url=f"https://acme.io/{email}", source="manual", contact_email=email)
            session.add(lead)
            await session.flush()
            draft = OutreachLog(lead_id=lead.id, subject="Hi", body="Hello there", status="draft")
            session.add(draft)
            await session.commit()
            return lead.id, draft.id
    return asyncio.run(go())


@pytest.fixture
def sending(monkeypatch):
    sent, checks = [], []

    async def fake_send(*, to_email, **kw):
        sent.append(to_email)
        return SendResult(provider="gmail", message_id="m1")

    async def mx_ok(session, domain):
        return True

    monkeypatch.setattr("app.api.agency.send_outreach_email", fake_send)
    monkeypatch.setattr("app.api.agency.check_domain_mx", mx_ok)
    monkeypatch.setattr(email_check.settings, "EMAIL_VERIFY_API_KEY", SecretStr("k-123"))
    answers = {}

    async def fake_check(address, timeout_seconds=12.0):
        checks.append(address)
        return EmailVerdict(answers.get(address, "safe"), "reoon")

    monkeypatch.setattr("app.api.agency.check_email", fake_check)
    return sent, checks, answers


def test_an_address_that_would_bounce_is_not_sent_and_the_draft_is_kept(client, session_factory, sending):
    sent, checks, answers = sending
    answers["gone@acme.io"] = "invalid"
    lead_id, draft_id = make_draft(session_factory, "gone@acme.io")
    resp = client.post(f"/outreach/{draft_id}/send")
    assert resp.status_code == 400 and "bounce" in resp.json()["detail"]
    assert sent == []
    lead = next(l for l in client.get("/leads/").json() if l["id"] == lead_id)
    assert lead["email_status"] == "invalid" and lead["email_checked_for"] == "gone@acme.io"

    async def status():
        async with session_factory() as session:
            return (await session.get(OutreachLog, draft_id)).status
    assert asyncio.run(status()) == "draft"


def test_a_good_answer_is_reused_for_30_days_and_a_new_address_is_checked_again(client, session_factory, sending):
    sent, checks, answers = sending
    lead_id, _ = make_draft(session_factory, "dana@acme.io")
    first = client.post(f"/outreach/email-check/{lead_id}").json()
    assert first["status"] == "safe" and not first["blocked"]
    client.post(f"/outreach/email-check/{lead_id}")
    assert checks == ["dana@acme.io"]                       # reused
    client.patch(f"/leads/{lead_id}", json={"contact_email": "sam@acme.io"})
    client.post(f"/outreach/email-check/{lead_id}")
    assert checks == ["dana@acme.io", "sam@acme.io"]         # a different address is checked


def test_an_unclear_answer_still_sends_and_is_asked_again_next_time(client, session_factory, sending):
    sent, checks, answers = sending
    answers["dana@acme.io"] = "unknown"
    lead_id, draft_id = make_draft(session_factory, "dana@acme.io")
    assert client.post(f"/outreach/{draft_id}/send").status_code == 200
    assert sent == ["dana@acme.io"]
    client.post(f"/outreach/email-check/{lead_id}")
    assert checks == ["dana@acme.io", "dana@acme.io"]


def test_providers_say_which_check_runs(client, monkeypatch):
    monkeypatch.setattr(email_check.settings, "EMAIL_VERIFY_API_KEY", SecretStr(""))
    assert client.get("/outreach/providers").json()["email_check"] == "basic"


@pytest.mark.parametrize("value,ok", [
    ("abc123", "abc123"), ('"Ab.c$1/2+="', "Ab.c$1/2+="), ("", ""), ("ab c", None), ("ab\nc", None),
])
def test_the_reoon_key_takes_any_printable_key_and_never_repeats_it(value, ok):
    from app.core.config import Settings
    if ok is None:
        with pytest.raises(Exception) as err:
            Settings(_env_file=None, EMAIL_VERIFY_API_KEY=value)
        assert "EMAIL_VERIFY_API_KEY" in str(err.value) and value not in str(err.value)
    else:
        assert Settings(_env_file=None, EMAIL_VERIFY_API_KEY=value).EMAIL_VERIFY_API_KEY.get_secret_value() == ok
