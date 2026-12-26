import asyncio
from datetime import datetime, timedelta, timezone

from sqlalchemy import select, update

from app.db.models import Lead, OutreachLog, SuppressedEmail
from app.services.mailer import MailerSendError, SendResult


def test_team_outreach_queue_and_25_per_day_send_cap(client, session_factory, monkeypatch):
    member_resp = client.post(
        "/team",
        json={"name": "Ashu Singh", "role": "Founder", "specialty": "ai", "initials": "AS"},
    )
    assert member_resp.status_code == 200
    member_id = member_resp.json()["id"]

    lead_resp = client.post(
        "/leads/",
        json={"title": "Need AI workflow", "url": "https://example.com/ai-1", "source": "manual"},
    )
    assert lead_resp.status_code == 200
    lead_id = lead_resp.json()["id"]

    # Assign lead to team member
    patch_lead = client.patch(f"/leads/{lead_id}", json={"assigned_to_id": member_id, "estimated_value": 2500})
    assert patch_lead.status_code == 200

    # Queue 26 outreach items and mark 25 as sent; 26th must return 429
    outreach_ids = []
    for n in range(26):
        each = lead_id if n == 0 else client.post(
            "/leads/", json={"title": f"Lead {n}", "url": f"https://example.com/queue-{n}", "source": "manual"}
        ).json()["id"]
        create_resp = client.post(
            f"/leads/{each}/outreach",
            json={"member_id": member_id, "step_number": 1, "channel": "email"},
        )
        assert create_resp.status_code == 200
        outreach_ids.append(create_resp.json()["id"])

    due_resp = client.get("/outreach/due?limit=50")
    assert due_resp.status_code == 200
    assert len(due_resp.json()) == 26

    # Marking a draft sent records an email the user sent themselves: logged as manual, never capped.
    for oid in outreach_ids[:25]:
        sent_resp = client.patch(f"/outreach/{oid}", json={"status": "sent"})
        assert sent_resp.status_code == 200
        assert sent_resp.json()["provider"] == "manual"
    assert client.patch(f"/outreach/{outreach_ids[25]}", json={"status": "sent"}).status_code == 200

    # The cap counts what Beakon itself delivered today: 25 of those, and the next platform send is refused.
    async def fill_cap():
        async with session_factory() as session:
            other = Lead(title="Other", url="https://example.com/cap-other", source="manual",
                         contact_email="ceo@capped.io", mx_verified=True)
            session.add(other)
            await session.flush()
            now = datetime.now(timezone.utc)
            for i in range(25):
                session.add(OutreachLog(lead_id=other.id, subject="s", body="b", status="sent", provider="smtp",
                                        recipient_email=f"p{i}@elsewhere{i}.io", sent_at=now))
            fresh = Lead(title="Fresh", url="https://example.com/cap-fresh", source="manual",
                         contact_email="founder@fresh.io", mx_verified=True)
            session.add(fresh)
            await session.flush()
            draft = OutreachLog(lead_id=fresh.id, subject="s", body="b", status="draft")
            session.add(draft)
            await session.commit()
            return draft.id

    draft_id = asyncio.run(fill_cap())

    async def mx_ok(session, domain: str) -> bool:
        return True

    monkeypatch.setattr("app.api.agency.check_domain_mx", mx_ok)
    capped = client.post(f"/outreach/{draft_id}/send")
    assert capped.status_code == 429

    # Lead status moved to contacted, and team pipeline reflects estimated_value
    updated_lead = next(l for l in client.get("/leads/").json() if l["id"] == lead_id)
    assert updated_lead["status"] == "contacted"

    team = client.get("/team").json()
    assert team[0]["assigned_count"] == 1
    assert team[0]["contacted_count"] == 1
    assert team[0]["pipeline_value"] == 2500


def test_send_outreach_requires_mx_and_blocks_duplicate_company_domain(client, session_factory, monkeypatch):
    async def fake_send(*, to_email: str, subject: str, body: str, provider: str | None = None, signature: str = "", from_name: str = "", reply_to=None, from_email=None) -> SendResult:
        return SendResult(provider="resend", message_id="msg_123")

    async def fake_mx(session, domain: str) -> bool:
        return True

    monkeypatch.setattr("app.api.agency.send_outreach_email", fake_send)
    monkeypatch.setattr("app.api.agency.check_domain_mx", fake_mx)

    resp_1 = client.post(
        "/leads/",
        json={"title": "Acme Launch", "url": "https://example.com/acme-1", "source": "manual"},
    )
    assert resp_1.status_code == 200
    lead_1 = resp_1.json()
    client.patch(f"/leads/{lead_1['id']}", json={"contact_email": "founder@acme.io"})

    draft_1 = client.post(
        f"/leads/{lead_1['id']}/outreach",
        json={"step_number": 1, "channel": "email", "subject": "Quick idea", "body": "Hi there"},
    ).json()

    # An address added by hand is checked live at send time: a domain without MX is refused, and stays unverified.
    async def no_mx_check(session, domain: str) -> bool:
        return False

    monkeypatch.setattr("app.api.agency.check_domain_mx", no_mx_check)
    no_mx = client.post(f"/outreach/{draft_1['id']}/send")
    assert no_mx.status_code == 400
    assert next(l for l in client.get("/leads/").json() if l["id"] == lead_1["id"])["mx_verified"] is False
    monkeypatch.setattr("app.api.agency.check_domain_mx", fake_mx)

    async def _set_mx(lid: int):
        async with session_factory() as session:
            await session.execute(update(Lead).where(Lead.id == lid).values(mx_verified=True))
            await session.commit()

    asyncio.run(_set_mx(lead_1["id"]))

    sent = client.post(f"/outreach/{draft_1['id']}/send")
    assert sent.status_code == 200
    assert sent.json()["status"] == "sent"
    assert sent.json()["provider"] == "resend"
    assert sent.json()["recipient_email"] == "founder@acme.io"

    # Second lead on same company domain @acme.io must be blocked (409)
    resp_2 = client.post(
        "/leads/",
        json={"title": "Acme Second Signal", "url": "https://example.com/acme-2", "source": "manual"},
    )
    assert resp_2.status_code == 200
    lead_2 = resp_2.json()
    client.patch(f"/leads/{lead_2['id']}", json={"contact_email": "cto@acme.io"})
    asyncio.run(_set_mx(lead_2["id"]))

    draft_2 = client.post(
        f"/leads/{lead_2['id']}/outreach",
        json={"step_number": 1, "channel": "email", "subject": "Follow up", "body": "Hey"},
    ).json()
    dup = client.post(f"/outreach/{draft_2['id']}/send")
    assert dup.status_code == 409


def test_concurrent_send_only_sends_once_and_failure_reverts_draft(client, session_factory, monkeypatch):
    import httpx2 as httpx  # the client Starlette's test client uses (requirements-dev.txt); `httpx` may not be installed
    from app.main import app as fastapi_app

    send_calls = 0

    async def slow_send(*, to_email: str, subject: str, body: str, provider: str | None = None, signature: str = "", from_name: str = "", reply_to=None, from_email=None) -> SendResult:
        nonlocal send_calls
        send_calls += 1
        await asyncio.sleep(0.05)
        return SendResult(provider="smtp", message_id="msg_once")

    async def fake_mx(session, domain: str) -> bool:
        return True

    monkeypatch.setattr("app.api.agency.send_outreach_email", slow_send)
    monkeypatch.setattr("app.api.agency.check_domain_mx", fake_mx)

    lead = client.post(
        "/leads/",
        json={"title": "Race Test", "url": "https://example.com/race-1", "source": "manual"},
    ).json()
    client.patch(f"/leads/{lead['id']}", json={"contact_email": "ceo@racetest.io"})

    async def _set_mx(lid: int):
        async with session_factory() as session:
            await session.execute(update(Lead).where(Lead.id == lid).values(mx_verified=True))
            await session.commit()

    asyncio.run(_set_mx(lead["id"]))

    draft = client.post(
        f"/leads/{lead['id']}/outreach",
        json={"step_number": 1, "channel": "email", "subject": "Hi", "body": "Body"},
    ).json()

    async def _fire_two():
        transport = httpx.ASGITransport(app=fastapi_app)
        async with httpx.AsyncClient(transport=transport, base_url="http://127.0.0.1") as ac:
            return await asyncio.gather(
                ac.post(f"/outreach/{draft['id']}/send"),
                ac.post(f"/outreach/{draft['id']}/send"),
            )

    r1, r2 = asyncio.run(_fire_two())
    statuses = sorted([r1.status_code, r2.status_code])
    assert statuses == [200, 409]
    assert send_calls == 1

    # Failure on another draft reverts status to draft and records error_message
    async def failing_send(*, to_email: str, subject: str, body: str, provider: str | None = None, signature: str = "", from_name: str = "", reply_to=None, from_email=None) -> SendResult:
        raise MailerSendError("SMTP timeout")

    monkeypatch.setattr("app.api.agency.send_outreach_email", failing_send)
    lead_2 = client.post(
        "/leads/",
        json={"title": "Fail Revert Test", "url": "https://example.com/fail-1", "source": "manual"},
    ).json()
    client.patch(f"/leads/{lead_2['id']}", json={"contact_email": "ceo@failtest.io"})
    asyncio.run(_set_mx(lead_2["id"]))

    draft_2 = client.post(
        f"/leads/{lead_2['id']}/outreach",
        json={"step_number": 1, "channel": "email", "subject": "Hi", "body": "Body"},
    ).json()
    fail_resp = client.post(f"/outreach/{draft_2['id']}/send")
    assert fail_resp.status_code == 502

    due_items = client.get("/outreach/due").json()
    reverted = [item for item in due_items if item["id"] == draft_2["id"]]
    assert len(reverted) == 1
    assert reverted[0]["status"] == "draft"
    assert "SMTP timeout" in (reverted[0]["error_message"] or "")


def test_patch_contact_email_resets_mx_and_send_rechecks_mx(client, session_factory, monkeypatch):
    async def fake_send(*, to_email: str, subject: str, body: str, provider: str | None = None, signature: str = "", from_name: str = "", reply_to=None, from_email=None) -> SendResult:
        return SendResult(provider="smtp", message_id="msg_mx")

    monkeypatch.setattr("app.api.agency.send_outreach_email", fake_send)

    lead = client.post(
        "/leads/",
        json={"title": "MX Reset", "url": "https://example.com/mx-1", "source": "manual"},
    ).json()
    client.patch(f"/leads/{lead['id']}", json={"contact_email": "good@valid.io"})

    async def _set_mx(lid: int):
        async with session_factory() as session:
            await session.execute(
                update(Lead)
                .where(Lead.id == lid)
                .values(mx_verified=True, mx_checked_at=datetime.now(timezone.utc))
            )
            await session.commit()

    asyncio.run(_set_mx(lead["id"]))

    # Editing contact_email must reset mx_verified and mx_checked_at
    patched = client.patch(
        f"/leads/{lead['id']}",
        json={"contact_email": "bad@no-mx-domain-at-all.invalid"},
    )
    assert patched.status_code == 200
    assert patched.json()["mx_verified"] is False
    assert patched.json()["mx_checked_at"] is None

    draft = client.post(
        f"/leads/{lead['id']}/outreach",
        json={"step_number": 1, "channel": "email", "subject": "Hi", "body": "Body"},
    ).json()
    blocked = client.post(f"/outreach/{draft['id']}/send")
    assert blocked.status_code == 400

    # Even if mx_verified is True in DB, send-time MX check returning False blocks send
    asyncio.run(_set_mx(lead["id"]))

    async def false_mx(session, domain: str) -> bool:
        return False

    monkeypatch.setattr("app.api.agency.check_domain_mx", false_mx)
    rechecked_fail = client.post(f"/outreach/{draft['id']}/send")
    assert rechecked_fail.status_code == 400

    async def _get_mx(lid: int) -> bool:
        async with session_factory() as session:
            row = (await session.execute(select(Lead).where(Lead.id == lid))).scalar_one()
            return row.mx_verified

    assert asyncio.run(_get_mx(lead["id"])) is False


def test_followup_steps_and_domain_dedupe_expiry(client, session_factory, monkeypatch):
    async def fake_send(*, to_email: str, subject: str, body: str, provider: str | None = None, signature: str = "", from_name: str = "", reply_to=None, from_email=None) -> SendResult:
        return SendResult(provider="resend", message_id="msg_followup")

    async def fake_mx(session, domain: str) -> bool:
        return True

    monkeypatch.setattr("app.api.agency.send_outreach_email", fake_send)
    monkeypatch.setattr("app.api.agency.check_domain_mx", fake_mx)

    lead = client.post(
        "/leads/",
        json={"title": "Followup Co", "url": "https://example.com/followup-1", "source": "manual"},
    ).json()
    client.patch(f"/leads/{lead['id']}", json={"contact_email": "founder@followup.io"})

    async def _set_mx(lid: int):
        async with session_factory() as session:
            await session.execute(update(Lead).where(Lead.id == lid).values(mx_verified=True))
            await session.commit()

    asyncio.run(_set_mx(lead["id"]))

    step1 = client.post(
        f"/leads/{lead['id']}/outreach",
        json={"step_number": 1, "channel": "email", "subject": "Step 1", "body": "Hi"},
    ).json()
    assert client.post(f"/outreach/{step1['id']}/send").status_code == 200

    # Step 2 immediately after step 1 is blocked (409)
    step2 = client.post(
        f"/leads/{lead['id']}/outreach",
        json={"step_number": 2, "channel": "email", "subject": "Step 2", "body": "Checking in"},
    ).json()
    too_soon = client.post(f"/outreach/{step2['id']}/send")
    assert too_soon.status_code == 409

    # Age step 1 by 4 days -> step 2 succeeds
    async def _age_send(oid: int, days: int):
        async with session_factory() as session:
            await session.execute(
                update(OutreachLog)
                .where(OutreachLog.id == oid)
                .values(sent_at=datetime.now(timezone.utc) - timedelta(days=days))
            )
            await session.commit()

    asyncio.run(_age_send(step1["id"], 4))
    step2_ok = client.post(f"/outreach/{step2['id']}/send")
    assert step2_ok.status_code == 200
    assert step2_ok.json()["step_number"] == 2

    # If lead replies, step 3 is blocked even after waiting
    client.patch(f"/outreach/{step2['id']}", json={"status": "replied"})
    step3 = client.post(
        f"/leads/{lead['id']}/outreach",
        json={"step_number": 3, "channel": "email", "subject": "Step 3", "body": "Bump"},
    ).json()
    replied_block = client.post(f"/outreach/{step3['id']}/send")
    assert replied_block.status_code == 409

    # Domain dedupe expires after 30 days when no reply was received
    lead_a = client.post(
        "/leads/",
        json={"title": "Domain A", "url": "https://example.com/dom-a", "source": "manual"},
    ).json()
    client.patch(f"/leads/{lead_a['id']}", json={"contact_email": "alice@expire.io"})
    asyncio.run(_set_mx(lead_a["id"]))
    draft_a = client.post(
        f"/leads/{lead_a['id']}/outreach",
        json={"step_number": 1, "channel": "email", "subject": "Hi A", "body": "Hello"},
    ).json()
    assert client.post(f"/outreach/{draft_a['id']}/send").status_code == 200
    asyncio.run(_age_send(draft_a["id"], 31))

    lead_b = client.post(
        "/leads/",
        json={"title": "Domain B", "url": "https://example.com/dom-b", "source": "manual"},
    ).json()
    client.patch(f"/leads/{lead_b['id']}", json={"contact_email": "bob@expire.io"})
    asyncio.run(_set_mx(lead_b["id"]))
    draft_b = client.post(
        f"/leads/{lead_b['id']}/outreach",
        json={"step_number": 1, "channel": "email", "subject": "Hi B", "body": "Hello"},
    ).json()
    assert client.post(f"/outreach/{draft_b['id']}/send").status_code == 200


def test_suppression_list_and_manual_patch_metadata(client, session_factory, monkeypatch):
    async def fake_send(*, to_email: str, subject: str, body: str, provider: str | None = None, signature: str = "", from_name: str = "", reply_to=None, from_email=None) -> SendResult:
        return SendResult(provider="smtp", message_id="msg_sup")

    async def fake_mx(session, domain: str) -> bool:
        return True

    monkeypatch.setattr("app.api.agency.send_outreach_email", fake_send)
    monkeypatch.setattr("app.api.agency.check_domain_mx", fake_mx)

    # Add email to suppression list
    sup = client.post(
        "/outreach/suppressions",
        json={"email": "OptOut@Example.io", "reason": "unsubscribe"},
    )
    assert sup.status_code == 200
    sup_id = sup.json()["id"]
    assert sup.json()["email"] == "optout@example.io"

    listed = client.get("/outreach/suppressions").json()
    assert len(listed) == 1

    lead = client.post(
        "/leads/",
        json={"title": "OptOut Lead", "url": "https://example.com/optout-1", "source": "manual"},
    ).json()
    client.patch(f"/leads/{lead['id']}", json={"contact_email": "optout@example.io"})

    async def _set_mx(lid: int):
        async with session_factory() as session:
            await session.execute(update(Lead).where(Lead.id == lid).values(mx_verified=True))
            await session.commit()

    asyncio.run(_set_mx(lead["id"]))

    draft = client.post(
        f"/leads/{lead['id']}/outreach",
        json={"step_number": 1, "channel": "email", "subject": "Hi", "body": "Body"},
    ).json()
    blocked = client.post(f"/outreach/{draft['id']}/send")
    assert blocked.status_code == 409

    # Remove suppression -> send succeeds
    removed = client.delete(f"/outreach/suppressions/{sup_id}")
    assert removed.status_code == 204
    assert client.post(f"/outreach/{draft['id']}/send").status_code == 200

    # Manual PATCH status=sent records recipient_email, and bounced auto-suppresses
    lead_2 = client.post(
        "/leads/",
        json={"title": "Manual & Bounce", "url": "https://example.com/bounce-1", "source": "manual"},
    ).json()
    client.patch(f"/leads/{lead_2['id']}", json={"contact_email": "bounce@example.io"})
    draft_2 = client.post(
        f"/leads/{lead_2['id']}/outreach",
        json={"step_number": 1, "channel": "email", "subject": "Hi", "body": "Body"},
    ).json()
    manual_sent = client.patch(f"/outreach/{draft_2['id']}", json={"status": "sent"})
    assert manual_sent.status_code == 200
    assert manual_sent.json()["recipient_email"] == "bounce@example.io"

    client.patch(f"/outreach/{draft_2['id']}", json={"status": "bounced"})

    async def _is_suppressed(email: str) -> bool:
        async with session_factory() as session:
            row = (
                await session.execute(select(SuppressedEmail).where(SuppressedEmail.email == email))
            ).scalar_one_or_none()
            return row is not None

    assert asyncio.run(_is_suppressed("bounce@example.io")) is True