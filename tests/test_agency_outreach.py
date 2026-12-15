def test_team_outreach_queue_and_25_per_day_send_cap(client):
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
    for step in range(26):
        create_resp = client.post(
            f"/leads/{lead_id}/outreach",
            json={"member_id": member_id, "step_number": (step % 4) + 1, "channel": "email"},
        )
        assert create_resp.status_code == 200
        outreach_ids.append(create_resp.json()["id"])

    due_resp = client.get("/outreach/due?limit=50")
    assert due_resp.status_code == 200
    assert len(due_resp.json()) == 26

    for oid in outreach_ids[:25]:
        sent_resp = client.patch(f"/outreach/{oid}", json={"status": "sent"})
        assert sent_resp.status_code == 200

    capped = client.patch(f"/outreach/{outreach_ids[25]}", json={"status": "sent"})
    assert capped.status_code == 429

    # Lead status moved to contacted, and team pipeline reflects estimated_value
    updated_lead = client.get("/leads/").json()[0]
    assert updated_lead["status"] == "contacted"

    team = client.get("/team").json()
    assert team[0]["assigned_count"] == 1
    assert team[0]["contacted_count"] == 1
    assert team[0]["pipeline_value"] == 2500

def test_send_outreach_requires_mx_and_blocks_duplicate_company_domain(client, session_factory, monkeypatch):
    import asyncio
    from sqlalchemy import update
    from app.db.models import Lead
    from app.services.mailer import SendResult

    async def fake_send(*, to_email: str, subject: str, body: str, provider: str | None = None) -> SendResult:
        return SendResult(provider="resend", message_id="msg_123")

    monkeypatch.setattr("app.api.agency.send_outreach_email", fake_send)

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

    # Blocked before MX verification
    no_mx = client.post(f"/outreach/{draft_1['id']}/send")
    assert no_mx.status_code == 400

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