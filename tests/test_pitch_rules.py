"""Pitches never say where a lead was found: the rule is given to the model and its answer is checked."""

import asyncio
import json

import pytest

from app.db.models import Lead
from app.services import enrichment
from app.services.pitch_rules import SOURCE_PRIVACY_RULE, reveals_source, safe_fallback_dm, safe_fallback_pitch


def insert_lead(session_factory, **fields) -> int:
    async def go():
        async with session_factory() as session:
            lead = Lead(**fields)
            session.add(lead)
            await session.commit()
            return lead.id

    return asyncio.run(go())


@pytest.mark.parametrize(
    "text",
    [
        "Saw your Launch HN post, congrats!",
        "Loved your Show HN",
        "Congrats on the $4M seed round",
        "Congrats on raising your pre-seed",
        "Noticed you're hiring a video producer",
        "Saw the job post for a designer",
        "Found you on Product Hunt",
        "Your trademark filing caught my eye",
        "Saw you in the latest YC batch",
        "We scraped your site and found gaps",
        "I audited your homepage",
        "Your website lacks a hero video",
        "Saw your thread on r/SaaS",
        "LeadSense flagged you",
    ],
)
def test_reveals_source_catches_giveaways(text):
    assert reveals_source(text)


@pytest.mark.parametrize(
    "text",
    [
        "Came across Acme and had an idea for a 30-second launch video.",
        "Your onboarding flow could land faster as a short demo clip.",
        "Love what Acme does for invoicing teams. Open to a quick idea?",
        "",
        None,
        "Thread-safe exports are neat; a quick walkthrough video would show it in seconds.",
    ],
)
def test_reveals_source_allows_product_talk(text):
    assert not reveals_source(text)


def test_safe_fallback_names_no_source_and_no_username():
    pitch = safe_fallback_pitch(None, None, "a short demo")
    assert pitch.startswith("Hi there,\n\nI came across your product")
    assert not reveals_source(pitch)
    # A real short email now, not a one-liner, greeting the first name only.
    assert safe_fallback_pitch("Jane Doe", "Acme", "x").startswith("Hi Jane,\n\nI came across Acme")
    assert 70 <= len(pitch.split()) <= 140
    dm = safe_fallback_dm("Jane Doe", "Acme", "a short demo")
    assert dm.startswith("Hi Jane, came across Acme") and not reveals_source(dm) and len(dm.split()) <= 45


def test_research_drops_a_pitch_that_names_the_source(client, session_factory, monkeypatch):
    lead_id = insert_lead(
        session_factory,
        title="Launch HN: Acme (YC W26) - invoices that pay themselves",
        url="https://news.ycombinator.com/item?id=1",
        source="Launch HN",
        author="jane_hn_handle",
        company_name="Acme",
        website_url="https://acme.io",
        raw_context="Hi HN, I'm Jane Doe, founder of Acme.",
    )
    seen: dict = {}

    async def fake_fetch(session, url, **kwargs):
        if url.rstrip("/") == "https://acme.io":
            return b"<html><body><h1>Acme</h1></body></html>"
        return None

    async def fake_llm(prompt, schema, **kwargs):
        seen["system"] = kwargs.get("system_instruction", "")
        return schema(company_summary="Acme", founder_name="Jane Doe", founder_role="Founder",
                      best_contact_email=None, detected_gaps=[],
                      outreach_pitch="Hi Jane, saw your Launch HN post and the YC W26 news. Congrats on the funding!")

    monkeypatch.setattr("app.services.enrichment.fetch_with_safe_redirects", fake_fetch)
    monkeypatch.setattr("app.services.enrichment.generate_structured_json", fake_llm)

    data = client.post(f"/leads/{lead_id}/research").json()
    assert SOURCE_PRIVACY_RULE in seen["system"]
    pitch = data["outreach_pitch"]
    assert not reveals_source(pitch)
    assert pitch.startswith("Hi Jane,\n\nI came across Acme")
    assert "jane_hn_handle" not in pitch
    assert not reveals_source(data["outreach_dm"])


def test_research_keeps_a_clean_pitch(client, session_factory, monkeypatch):
    lead_id = insert_lead(session_factory, title="Acme", url="https://acme.io/x", source="manual", website_url="https://acme.io")

    async def fake_fetch(session, url, **kwargs):
        return None

    async def fake_llm(prompt, schema, **kwargs):
        return schema(company_summary="Acme", detected_gaps=[], outreach_pitch="Love Acme. A 30-second demo could help.")

    monkeypatch.setattr("app.services.enrichment.fetch_with_safe_redirects", fake_fetch)
    monkeypatch.setattr("app.services.enrichment.generate_structured_json", fake_llm)
    assert client.post(f"/leads/{lead_id}/research").json()["outreach_pitch"] == "Love Acme. A 30-second demo could help."


@pytest.mark.parametrize(
    "draft,expected_start",
    [
        ("Congrats on raising your seed! Want a launch video?", "Hi Jane,\n\nI came across Acme"),
        ("Acme's onboarding would shine in a short demo.", "Acme's onboarding would shine"),
    ],
)
def test_regenerate_checks_the_model_answer(draft, expected_start, monkeypatch):
    lead = Lead(title="Show HN: Acme", url="https://news.ycombinator.com/item?id=3", source="Show HN",
                author="jane_hn", company_name="Acme",
                enrichment_json=json.dumps({"founder_name": "Jane", "detected_gaps": ["No hero product video detected"]}))
    seen: dict = {}

    async def fake_llm(prompt, schema, **kwargs):
        seen["system"] = kwargs.get("system_instruction", "")
        return schema(outreach_pitch=draft, dm_pitch="Saw your Show HN post, want a video?")

    monkeypatch.setattr(enrichment, "generate_structured_json", fake_llm)
    pitch, dm = asyncio.run(enrichment.regenerate_outreach_pitch(lead))
    assert SOURCE_PRIVACY_RULE in seen["system"]
    assert pitch.startswith(expected_start)
    assert not reveals_source(pitch) and "jane_hn" not in pitch
    # The DM is checked on its own: this one names the source, so the safe one replaces it.
    assert not reveals_source(dm) and "jane_hn" not in dm


def test_regenerate_fallback_without_model_names_no_source(monkeypatch):
    lead = Lead(title="Hiring: Acme | Video Producer", url="https://news.ycombinator.com/item?id=4",
                source="HN Hiring", author="hiring_mgr")

    async def no_llm(prompt, schema, **kwargs):
        return None

    monkeypatch.setattr(enrichment, "generate_structured_json", no_llm)
    pitch, dm = asyncio.run(enrichment.regenerate_outreach_pitch(lead))
    assert pitch.startswith("Hi there,\n\nI came across your product")
    assert not reveals_source(pitch) and "hiring_mgr" not in pitch
    assert not reveals_source(dm) and "hiring_mgr" not in dm


def test_draft_defaults_name_no_source(client, session_factory):
    lead_id = insert_lead(
        session_factory, title="Hiring: Acme | Video Producer | Remote", url="https://news.ycombinator.com/item?id=5",
        source="HN Hiring", author="hiring_mgr", company_name="Acme",
        enrichment_json=json.dumps({"outreach_pitch": "Saw you're hiring a video producer!", "founder_name": "Jane"}),
    )
    draft = client.post(f"/leads/{lead_id}/outreach", json={"step_number": 1, "channel": "email"}).json()
    assert draft["subject"] == "quick idea for Acme"
    assert draft["body"].startswith("Hi Jane,\n\nI came across Acme")
    assert not reveals_source(draft["subject"] + " " + draft["body"])


def test_draft_keeps_what_the_user_wrote(client, session_factory):
    lead_id = insert_lead(session_factory, title="Acme", url="https://acme.io/y", source="manual")
    draft = client.post(
        f"/leads/{lead_id}/outreach",
        json={"step_number": 1, "channel": "email", "subject": "Hello", "body": "Saw your Show HN, nice work"},
    ).json()
    assert (draft["subject"], draft["body"]) == ("Hello", "Saw your Show HN, nice work")
