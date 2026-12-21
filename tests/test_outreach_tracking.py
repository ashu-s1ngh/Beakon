"""Tracking outreach the user does by hand, replies, follow-up reminders, and the sender's portfolio profile.

The owner reaches many leads outside LeadSense (their own Gmail, LinkedIn, X, a call) after finding the contact
themselves. Those must be recordable, never capped as if LeadSense sent them, and must not block a later email.
"""

import asyncio
from datetime import datetime, timedelta, timezone

import pytest
from sqlalchemy import select

from app.db.models import Lead, OutreachLog, SuppressedEmail
from app.services import mailer
from app.services.mailer import SendResult
from app.services.outreach_profile import PITCH_LENGTH_WORDS, build_signature, pitch_instructions
from app.db.models import OutreachProfile


def insert_lead(session_factory, **fields) -> int:
    fields.setdefault("title", "Acme")
    fields.setdefault("source", "manual")

    async def go():
        async with session_factory() as session:
            lead = Lead(**fields)
            session.add(lead)
            await session.commit()
            return lead.id

    return asyncio.run(go())


def get_lead(client, lead_id: int) -> dict:
    return next(l for l in client.get("/leads/").json() if l["id"] == lead_id)


def fill_daily_cap(session_factory, count: int = 25, provider: str = "smtp") -> None:
    async def go():
        async with session_factory() as session:
            other = Lead(title="Other", url="https://other.io/x", source="manual")
            session.add(other)
            await session.flush()
            now = datetime.now(timezone.utc)
            for i in range(count):
                session.add(OutreachLog(lead_id=other.id, subject="s", body="b", status="sent", provider=provider,
                                        recipient_email=f"p{i}@d{i}.io", sent_at=now))
            await session.commit()

    asyncio.run(go())


@pytest.fixture
def sent_mail(monkeypatch):
    calls: list[dict] = []

    async def fake_send(**kwargs) -> SendResult:
        calls.append(kwargs)
        return SendResult(provider="smtp", message_id="m1")

    async def mx_ok(session, domain: str) -> bool:
        return True

    monkeypatch.setattr("app.api.agency.send_outreach_email", fake_send)
    monkeypatch.setattr("app.api.agency.check_domain_mx", mx_ok)
    return calls


# ---------- message bodies keep their paragraphs ----------

def test_a_multi_paragraph_email_can_be_queued_and_edited(client, session_factory):
    lead_id = insert_lead(session_factory, url="https://acme.io/1")
    body = "Hi Jane,\r\n\r\nLoved the product.\n\n\tWould a demo help?"
    draft = client.post(f"/leads/{lead_id}/outreach", json={"subject": "Hi", "body": body})
    assert draft.status_code == 200
    assert draft.json()["body"] == "Hi Jane,\n\nLoved the product.\n\n\tWould a demo help?"
    edited = client.patch(f"/outreach/{draft.json()['id']}", json={"body": "One\n\nTwo"})
    assert edited.status_code == 200 and edited.json()["body"] == "One\n\nTwo"
    assert client.patch(f"/leads/{lead_id}", json={"outreach_pitch": "A\n\nB", "notes": "x\ny"}).status_code == 200


@pytest.mark.parametrize("bad", ["a\x00b", "a\u200bb", "a\u2028b", "a\x1b[31mb", "a\u202eb"])
def test_other_control_characters_are_still_refused_in_bodies(client, session_factory, bad):
    lead_id = insert_lead(session_factory, url="https://acme.io/2")
    assert client.post(f"/leads/{lead_id}/outreach", json={"body": bad}).status_code == 422
    assert client.post(f"/leads/{lead_id}/touches", json={"channel": "email", "note": bad}).status_code == 422


# ---------- contact logged by hand ----------

def test_logging_a_linkedin_message_moves_the_lead_and_sets_a_reminder(client, session_factory):
    lead_id = insert_lead(session_factory, url="https://acme.io/3")
    resp = client.post(f"/leads/{lead_id}/touches", json={
        "channel": "linkedin", "contact_detail": "https://www.linkedin.com/in/jane", "body": "Hi Jane",
        "note": "Found her on the team page", "follow_up_days": 5,
    })
    assert resp.status_code == 200
    log = resp.json()
    assert (log["status"], log["provider"], log["channel"]) == ("sent", "manual", "linkedin")
    assert log["contact_detail"] == "https://www.linkedin.com/in/jane"
    assert log["note"] == "Found her on the team page"
    assert log["recipient_email"] is None

    lead = get_lead(client, lead_id)
    assert lead["status"] == "contacted"
    due = datetime.fromisoformat(lead["next_follow_up_at"])
    assert timedelta(days=4, hours=23) < due - datetime.fromisoformat(log["sent_at"]) <= timedelta(days=5)

    history = client.get(f"/leads/{lead_id}/outreach").json()
    assert [h["id"] for h in history] == [log["id"]]


def test_logged_contact_is_never_capped(client, session_factory):
    fill_daily_cap(session_factory)
    lead_id = insert_lead(session_factory, url="https://acme.io/4")
    assert client.post(f"/leads/{lead_id}/touches", json={"channel": "email", "contact_detail": "jane@acme.io"}).status_code == 200
    draft = client.post(f"/leads/{lead_id}/outreach", json={"step_number": 2}).json()
    assert client.patch(f"/outreach/{draft['id']}", json={"status": "sent"}).status_code == 200


def test_logged_contact_does_not_use_up_the_platform_cap(client, session_factory, sent_mail):
    for i in range(25):
        lid = insert_lead(session_factory, url=f"https://hand{i}.io/x")
        assert client.post(f"/leads/{lid}/touches", json={"channel": "email", "contact_detail": f"a@hand{i}.io"}).status_code == 200
    lead_id = insert_lead(session_factory, url="https://acme.io/cap", contact_email="jane@acme.io")
    draft = client.post(f"/leads/{lead_id}/outreach", json={"body": "Hi"}).json()
    assert client.post(f"/outreach/{draft['id']}/send").status_code == 200


def test_a_dm_does_not_block_a_later_email_but_a_logged_email_does(client, session_factory, sent_mail):
    lead_id = insert_lead(session_factory, url="https://acme.io/5", contact_email="jane@acme.io", mx_verified=True)
    client.post(f"/leads/{lead_id}/touches", json={"channel": "x_dm", "contact_detail": "@jane"})
    draft = client.post(f"/leads/{lead_id}/outreach", json={"step_number": 1, "body": "Hi"}).json()
    assert client.post(f"/outreach/{draft['id']}/send").status_code == 200

    other = insert_lead(session_factory, url="https://beta.io/1", contact_email="sam@beta.io", mx_verified=True)
    client.post(f"/leads/{other}/touches", json={"channel": "email"})
    again = client.post(f"/leads/{other}/outreach", json={"step_number": 1, "body": "Hi"}).json()
    # They were already emailed from the user's own inbox: a second first email is refused.
    assert client.post(f"/outreach/{again['id']}/send").status_code == 409


def test_logging_email_to_a_blocked_address_is_refused(client, session_factory):
    lead_id = insert_lead(session_factory, url="https://acme.io/6", contact_email="jane@acme.io")
    assert client.post("/outreach/suppressions", json={"email": "jane@acme.io"}).status_code == 200
    assert client.post(f"/leads/{lead_id}/touches", json={"channel": "email"}).status_code == 409
    # Another channel is the user's call.
    assert client.post(f"/leads/{lead_id}/touches", json={"channel": "phone"}).status_code == 200


@pytest.mark.parametrize("payload", [
    {"channel": "email", "sent_at": (datetime.now(timezone.utc) + timedelta(days=2)).isoformat()},
    {"channel": "email", "sent_at": (datetime.now(timezone.utc) - timedelta(days=400)).isoformat()},
    {"channel": "fax"},
    {"channel": "email", "follow_up_days": 61},
    {"channel": "email", "provider": "smtp"},
])
def test_logged_contact_input_is_checked(client, session_factory, payload):
    lead_id = insert_lead(session_factory, url="https://acme.io/7")
    assert client.post(f"/leads/{lead_id}/touches", json=payload).status_code == 422


def test_a_past_date_and_no_reminder_are_kept(client, session_factory):
    lead_id = insert_lead(session_factory, url="https://acme.io/8")
    when = (datetime.now(timezone.utc) - timedelta(days=3)).replace(microsecond=0)
    log = client.post(f"/leads/{lead_id}/touches", json={"channel": "phone", "sent_at": when.isoformat(), "follow_up_days": 0}).json()
    assert datetime.fromisoformat(log["sent_at"]) == when
    assert get_lead(client, lead_id)["next_follow_up_at"] is None


def test_unknown_lead_is_404(client):
    assert client.post("/leads/999/touches", json={"channel": "email"}).status_code == 404
    assert client.get("/leads/999/outreach").status_code == 404
    assert client.post("/leads/999/reply", json={"outcome": "interested"}).status_code == 404


# ---------- replies ----------

def test_a_reply_marks_the_message_and_clears_the_reminder(client, session_factory):
    lead_id = insert_lead(session_factory, url="https://acme.io/9")
    log = client.post(f"/leads/{lead_id}/touches", json={"channel": "linkedin"}).json()
    resp = client.post(f"/leads/{lead_id}/reply", json={"outcome": "interested", "note": "Wants a quote"})
    assert resp.status_code == 200
    assert resp.json()["id"] == log["id"]
    assert resp.json()["status"] == "positive_reply"
    assert resp.json()["replied_at"] is not None
    assert resp.json()["note"] == "Wants a quote"
    lead = get_lead(client, lead_id)
    assert lead["status"] == "replied" and lead["next_follow_up_at"] is None

    assert client.post(f"/leads/{lead_id}/reply", json={"outcome": "booked"}).status_code == 200
    assert get_lead(client, lead_id)["status"] == "booked"


def test_unsubscribe_blocks_the_address_for_good(client, session_factory):
    lead_id = insert_lead(session_factory, url="https://acme.io/10", contact_email="jane@acme.io")
    client.post(f"/leads/{lead_id}/touches", json={"channel": "email"})
    client.post(f"/leads/{lead_id}/reply", json={"outcome": "unsubscribe"})
    assert get_lead(client, lead_id)["status"] == "lost"

    async def blocked():
        async with session_factory() as session:
            return (await session.execute(select(SuppressedEmail.email))).scalars().all()

    assert asyncio.run(blocked()) == ["jane@acme.io"]


def test_a_reply_with_nothing_sent_still_moves_the_lead(client, session_factory):
    lead_id = insert_lead(session_factory, url="https://acme.io/11")
    resp = client.post(f"/leads/{lead_id}/reply", json={"outcome": "not_interested"})
    assert resp.status_code == 200 and resp.json() is None
    assert get_lead(client, lead_id)["status"] == "lost"


# ---------- deleting a mistake ----------

def test_a_logged_contact_can_be_deleted_and_the_lead_goes_back(client, session_factory):
    lead_id = insert_lead(session_factory, url="https://acme.io/12")
    log = client.post(f"/leads/{lead_id}/touches", json={"channel": "phone"}).json()
    assert client.delete(f"/outreach/{log['id']}").status_code == 204
    lead = get_lead(client, lead_id)
    assert lead["status"] == "new" and lead["next_follow_up_at"] is None
    assert client.delete(f"/outreach/{log['id']}").status_code == 404


def test_an_email_leadsense_sent_cannot_be_deleted(client, session_factory, sent_mail):
    lead_id = insert_lead(session_factory, url="https://acme.io/13", contact_email="jane@acme.io", mx_verified=True)
    draft = client.post(f"/leads/{lead_id}/outreach", json={"body": "Hi"}).json()
    client.post(f"/outreach/{draft['id']}/send")
    assert client.delete(f"/outreach/{draft['id']}").status_code == 409


# ---------- platform sends set a reminder too ----------

def test_a_platform_send_sets_a_reminder_and_carries_the_signature(client, session_factory, sent_mail):
    client.put("/outreach/profile", json={"sender_name": "Ashu", "portfolio_url": "https://studio.example.com/work"})
    lead_id = insert_lead(session_factory, url="https://acme.io/14", contact_email="jane@acme.io")
    draft = client.post(f"/leads/{lead_id}/outreach", json={"body": "Hi"}).json()
    assert client.post(f"/outreach/{draft['id']}/send").status_code == 200
    lead = get_lead(client, lead_id)
    assert lead["status"] == "contacted" and lead["next_follow_up_at"] is not None and lead["mx_verified"] is True
    assert "Portfolio: https://studio.example.com/work" in sent_mail[0]["signature"]
    assert sent_mail[0]["signature"].startswith("Best,\nAshu")


# ---------- the lead's own contact details ----------

def test_contact_details_found_by_hand_can_be_saved(client, session_factory):
    lead_id = insert_lead(session_factory, url="https://acme.io/15")
    ok = client.patch(f"/leads/{lead_id}", json={"contact_social_url": "https://www.linkedin.com/in/jane"})
    assert ok.status_code == 200 and ok.json()["contact_social_url"] == "https://www.linkedin.com/in/jane"
    for bad in ("http://linkedin.com/in/jane", "javascript:alert(1)", "https://127.0.0.1/x", "https://localhost/x"):
        assert client.patch(f"/leads/{lead_id}", json={"contact_social_url": bad}).status_code == 422, bad
    assert client.patch(f"/leads/{lead_id}", json={"contact_social_url": ""}).json()["contact_social_url"] is None


def test_reminder_can_be_set_and_cleared_and_a_reply_status_clears_it(client, session_factory):
    lead_id = insert_lead(session_factory, url="https://acme.io/16")
    when = (datetime.now(timezone.utc) + timedelta(days=2)).isoformat()
    assert client.patch(f"/leads/{lead_id}", json={"next_follow_up_at": when}).json()["next_follow_up_at"]
    assert client.patch(f"/leads/{lead_id}", json={"next_follow_up_at": None}).json()["next_follow_up_at"] is None
    client.patch(f"/leads/{lead_id}", json={"next_follow_up_at": when})
    assert client.patch(f"/leads/{lead_id}", json={"status": "won"}).json()["next_follow_up_at"] is None
    far = (datetime.now(timezone.utc) + timedelta(days=500)).isoformat()
    assert client.patch(f"/leads/{lead_id}", json={"next_follow_up_at": far}).status_code == 422


def test_research_keeps_an_email_the_user_entered(client, session_factory, monkeypatch):
    lead_id = insert_lead(session_factory, url="https://acme.io/17", website_url="https://acme.io")
    client.patch(f"/leads/{lead_id}", json={"contact_email": "jane@acme.io"})

    async def fake_research(lead, cfg, *, force=False, profile=None):
        return {"contact_email": "info@acme.io", "email_source": "site", "mx_verified": True, "mx_label": "ok",
                "company_summary": "", "detected_gaps": [], "pages_checked": [], "outreach_pitch": "Hi"}

    monkeypatch.setattr("app.api.leads.research_lead_website", fake_research)
    assert client.post(f"/leads/{lead_id}/research").status_code == 200
    lead = get_lead(client, lead_id)
    assert lead["contact_email"] == "jane@acme.io" and lead["email_source"] == "manual"
    # Same domain: research's MX answer applies to the kept address.
    assert lead["mx_verified"] is True


# ---------- the sender's profile ----------

def test_profile_round_trip_and_signature(client):
    assert client.get("/outreach/profile").json()["signature"] == ""
    resp = client.put("/outreach/profile", json={
        "sender_name": "Ashu  Singh", "sender_title": "Founder, Studio",
        "portfolio_url": "https://studio.example.com",
        "booking_url": "https://cal.com/studio/15min",
        "work_samples": [{"title": "Launch film for Nova", "url": "https://vimeo.com/123"}],
        "closing_line": "P.S. Happy to send a rough cut first.",
        "pitch_length": "detailed",
    })
    assert resp.status_code == 200
    data = resp.json()
    assert data["sender_name"] == "Ashu Singh"
    assert data["signature"] == (
        "Best,\nAshu Singh\nFounder, Studio\n\n"
        "Some recent work:\n- Launch film for Nova: https://vimeo.com/123\n"
        "Portfolio: https://studio.example.com\nBook a quick call: https://cal.com/studio/15min\n\n"
        "P.S. Happy to send a rough cut first."
    )
    assert client.get("/outreach/profile").json() == data

    off = client.put("/outreach/profile", json={**{k: data[k] for k in ("sender_name", "portfolio_url")}, "include_in_emails": False})
    assert off.json()["signature"] == ""


@pytest.mark.parametrize("payload", [
    {"portfolio_url": "http://studio.example.com"},
    {"portfolio_url": "https://192.168.1.10/work"},
    {"booking_url": "javascript:alert(1)"},
    {"work_samples": [{"title": "x", "url": "ftp://a.io"}]},
    {"work_samples": [{"title": "x", "url": ""}]},
    {"work_samples": [{"title": f"w{i}", "url": "https://a.io"} for i in range(4)]},
    {"pitch_length": "essay"},
    {"sender_name": "a\x00b"},
    {"closing_line": "line one\nline two"},
    {"signature": "injected"},
])
def test_profile_input_is_checked(client, payload):
    assert client.put("/outreach/profile", json=payload).status_code == 422


def test_signature_is_added_once_above_the_opt_out(monkeypatch):
    monkeypatch.setattr(mailer.settings, "OUTREACH_UNSUBSCRIBE_TEXT", "")
    body = mailer._append_unsubscribe_footer(mailer._append_signature("Hi Jane", "Best,\nAshu"))
    assert body == "Hi Jane\n\nBest,\nAshu\n\n--\n" + mailer.DEFAULT_UNSUBSCRIBE_TEXT
    assert mailer._append_signature("Hi Jane\n\nBest,\nAshu", "Best,\nAshu") == "Hi Jane\n\nBest,\nAshu"
    assert mailer._append_signature("Hi", "") == "Hi"


# ---------- longer, structured pitches ----------

@pytest.mark.parametrize("length", sorted(PITCH_LENGTH_WORDS))
def test_pitch_instructions_set_the_length_and_shape(length):
    low, high = PITCH_LENGTH_WORDS[length]
    text = pitch_instructions(OutreachProfile(pitch_length=length, include_in_emails=True, work_samples=[]))
    assert f"{low} to {high} words" in text
    assert "paragraphs" in text and "dm_pitch" in text


def test_pitch_names_only_real_work_and_leaves_the_sign_off_to_the_signature():
    profile = OutreachProfile(sender_name="Ashu", include_in_emails=True, pitch_length="standard",
                              work_samples=[{"title": "Nova launch film", "url": "https://vimeo.com/1"}])
    text = pitch_instructions(profile)
    assert "do not invent others: Nova launch film" in text
    assert "signature is added automatically" in text
    bare = pitch_instructions(None)
    assert "without claiming past clients" in bare
    assert build_signature(None) == ""


def test_research_asks_for_the_configured_length(client, session_factory, monkeypatch):
    client.put("/outreach/profile", json={"pitch_length": "short"})
    lead_id = insert_lead(session_factory, url="https://acme.io/18", website_url="https://acme.io", company_name="Acme")
    seen: dict = {}

    async def fake_fetch(session, url, **kwargs):
        return None

    async def fake_llm(prompt, schema, **kwargs):
        seen["system"] = kwargs.get("system_instruction", "")
        return schema(company_summary="Acme", detected_gaps=[], outreach_pitch="Hi Jane,\n\nA real email.",
                      dm_pitch="Short DM about Acme.")

    monkeypatch.setattr("app.services.enrichment.fetch_with_safe_redirects", fake_fetch)
    monkeypatch.setattr("app.services.enrichment.generate_structured_json", fake_llm)
    data = client.post(f"/leads/{lead_id}/research").json()
    low, high = PITCH_LENGTH_WORDS["short"]
    assert f"{low} to {high} words" in seen["system"]
    assert data["outreach_pitch"] == "Hi Jane,\n\nA real email."
    assert data["outreach_dm"] == "Short DM about Acme."


@pytest.mark.parametrize("provider", ["gmail", "resend", "smtp"])
def test_every_way_leadsense_sends_counts_toward_the_daily_cap(client, session_factory, sent_mail, provider):
    # Found 2026-12-21: Gmail sends were left out of the count, so the cap never stopped a Gmail send.
    fill_daily_cap(session_factory, provider=provider)
    lead_id = insert_lead(session_factory, url="https://acme.io/gcap", contact_email="jane@acme.io", mx_verified=True)
    draft = client.post(f"/leads/{lead_id}/outreach", json={"body": "Hi"}).json()
    assert client.post(f"/outreach/{draft['id']}/send").status_code == 429
    assert sent_mail == []


@pytest.mark.parametrize("bad", ["a@b", "x@localhost", '"evil"@acme.io', "a@[127.0.0.1]", "a@1.2.3.4", "a..b@acme.io",
                                 ".a@acme.io", "a@-acme.io", "a@acme.c0m", "jane@acme"])
def test_an_email_leadsense_cannot_send_to_is_refused_when_entered(client, session_factory, bad):
    lead_id = insert_lead(session_factory, url="https://acme.io/em")
    resp = client.patch(f"/leads/{lead_id}", json={"contact_email": bad})
    assert resp.status_code == 422 and resp.json()["detail"][0]["type"] == "invalid_email"


@pytest.mark.parametrize("good", ["jane@acme.io", "Jane.Doe+leads@Mail.Acme.co.uk", "o'neil@acme.io".replace("'", ""), "a_b-c@x-y.dev"])
def test_ordinary_business_addresses_are_kept(client, session_factory, good):
    lead_id = insert_lead(session_factory, url="https://acme.io/ok")
    assert client.patch(f"/leads/{lead_id}", json={"contact_email": good}).status_code == 200
    assert get_lead(client, lead_id)["contact_email"] == good.lower()


def test_a_bad_address_already_stored_is_not_sent_to(client, session_factory, sent_mail):
    lead_id = insert_lead(session_factory, url="https://acme.io/old", contact_email="a@1.2.3.4", mx_verified=True)
    draft = client.post(f"/leads/{lead_id}/outreach", json={"body": "Hi"}).json()
    assert client.post(f"/outreach/{draft['id']}/send").status_code == 400
    assert sent_mail == []


def test_conversion_counts_every_lead_by_source_and_channel(client, session_factory, sent_mail):
    a = insert_lead(session_factory, url="https://a.io/1", source="Show HN", contact_email="a@a.io", mx_verified=True)
    b = insert_lead(session_factory, url="https://b.io/1", source="Show HN")
    c = insert_lead(session_factory, url="https://c.io/1", source="VC Funding")
    insert_lead(session_factory, url="https://d.io/1", source="VC Funding")   # never contacted
    insert_lead(session_factory, url="https://e.io/1", source="GitHub", status="won")  # stage says so, nothing logged

    draft = client.post(f"/leads/{a}/outreach", json={"body": "Hi"}).json()
    assert client.post(f"/outreach/{draft['id']}/send").status_code == 200
    client.post(f"/leads/{b}/touches", json={"channel": "linkedin"})
    client.post(f"/leads/{c}/touches", json={"channel": "linkedin"})
    client.patch(f"/leads/{b}", json={"status": "booked"})
    client.patch(f"/leads/{a}", json={"status": "replied"})

    data = client.get("/outreach/conversion").json()
    by = {row["source"]: row for row in data["sources"]}
    assert by["Show HN"] == {"source": "Show HN", "leads": 2, "contacted": 2, "replied": 2, "booked": 1, "won": 0,
                             "reply_rate": 1.0, "booked_rate": 0.5}
    assert by["VC Funding"]["contacted"] == 1 and by["VC Funding"]["reply_rate"] == 0.0
    assert by["GitHub"]["won"] == 1 and by["GitHub"]["contacted"] == 1
    ch = {row["channel"]: row for row in data["channels"]}
    assert ch["email"] == {"channel": "email", "leads_contacted": 1, "replied": 1, "reply_rate": 1.0}
    assert ch["linkedin"]["leads_contacted"] == 2 and ch["linkedin"]["replied"] == 1
    assert data["totals"]["contacted"] == 4 and data["totals"]["leads"] == 5


def test_conversion_with_nothing_contacted_has_no_rates(client, session_factory):
    insert_lead(session_factory, url="https://z.io/1", source="Reddit")
    data = client.get("/outreach/conversion").json()
    assert data["sources"][0]["reply_rate"] is None and data["channels"] == [] and data["totals"]["reply_rate"] is None


def test_leads_can_be_narrowed_on_the_server(client, session_factory):
    insert_lead(session_factory, url="https://a.io/f", title="Show HN: Nimbus 100%_off agents", source="Show HN", radar_score=90, status="contacted")
    insert_lead(session_factory, url="https://b.io/f", title="Hiring: Revieve", source="HN Hiring", radar_score=60)
    insert_lead(session_factory, url="https://c.io/f", title="Kora", source="Show HN", radar_score=40, company_name="Nimbus Labs")
    titles = lambda **q: sorted(l["title"] for l in client.get("/leads/", params=q).json())  # noqa: E731
    assert titles(source="Show HN") == ["Kora", "Show HN: Nimbus 100%_off agents"]
    assert titles(min_score=60) == ["Hiring: Revieve", "Show HN: Nimbus 100%_off agents"]
    assert titles(status="contacted") == ["Show HN: Nimbus 100%_off agents"]
    assert titles(q="nimbus") == ["Kora", "Show HN: Nimbus 100%_off agents"]      # title or company
    assert titles(q="%_") == ["Show HN: Nimbus 100%_off agents"]                    # wildcards match themselves
    assert titles(q="__") == []
    assert client.get("/leads/", params={"status": "nonsense"}).status_code == 422
    assert client.get("/leads/", params={"min_score": 101}).status_code == 422


def test_usage_counts_what_scans_found_this_month_and_has_no_cap(client, session_factory):
    from app.db.models import ScanRun

    async def go():
        async with session_factory() as session:
            now = datetime.now(timezone.utc)
            session.add_all([
                ScanRun(source="show_hn", keyword="k", saved_count=7, started_at=now),
                ScanRun(source="reddit", keyword="k", saved_count=3, started_at=now),
                ScanRun(source="reddit", keyword="k", saved_count=40, started_at=now.replace(day=1) - timedelta(days=3)),
            ])
            await session.commit()

    asyncio.run(go())
    insert_lead(session_factory, url="https://u.io/1")
    assert client.get("/leads/usage").json() == {"found_this_month": 10, "found_last_month": 40, "stored": 1}
