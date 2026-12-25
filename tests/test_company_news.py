"""A stored company that launches, raises or hires: the news goes to its lead and moves the score."""

import asyncio
from datetime import datetime, timedelta, timezone

import pytest
from sqlalchemy import select

from app.db.models import Lead, RadarConfig
from app.schemas.lead import LeadCreate
from app.services import triage
from app.services.cleanup import find_useless
from app.services.company_news import recent_news
from app.services.leads import save_new_leads
from app.services.shortlist import reason_now

NOW = datetime.now(timezone.utc)


def stored(n=1, **fields):
    return Lead(**{
        "title": "Acme: invoices for florists", "url": f"https://example.org/{n}", "source": "Show HN", "company_name": "Acme",
        "tech_stack": ["show_hn", "launch"], "website_url": "https://acme.io", "status": "new", "score_rationale": [],
        "radar_score": 40, "ai_score": 50, "icp_fit": 5, "triaged_at": NOW - timedelta(days=39), "triage_attempts": 5,
        "published_at": NOW - timedelta(days=40), "created_at": NOW - timedelta(days=40), **fields,
    })


def found(n, *tags, days=1, site="https://www.acme.io/jobs", title="Acme is hiring a video editor"):
    return LeadCreate(title=title, url=f"https://news.example.org/{n}", source="HN Hiring", tech_stack=list(tags), website_url=site,
                      published_at=None if days is None else NOW - timedelta(days=days))


@pytest.fixture
def scan(session_factory):
    def run(rows, *batches):
        async def go():
            async with session_factory() as db:
                db.add_all([*rows, RadarConfig(industry="SaaS", offer="films", target_location="US", weight_gap=35, weight_recency=25,
                                               weight_fit=20, weight_contact=20)])
                await db.commit()
            saved = []
            for batch in batches:
                async with session_factory() as db:
                    saved.append(len(await save_new_leads(db, batch)))
            async with session_factory() as db:
                return saved, (await db.execute(select(Lead).order_by(Lead.id))).scalars().all()
        return asyncio.run(go())
    return run


def test_the_same_launch_on_another_site_is_no_news(scan):
    saved, (before,) = scan([stored()], [found(1, "launch", days=39)])
    assert saved == [0] and before.news is None and before.radar_score == 40  # the same launch on another site


def test_hiring_after_a_launch_is_news(scan):
    saved, (lead,) = scan([stored()], [found(1, "hiring")], [found(1, "hiring")], [found(2, "hiring")])
    assert saved == [0, 0, 0] and [item["kind"] for item in lead.news] == ["hiring"]
    assert lead.radar_score > 40 and "Also hiring: Acme is hiring a video editor" in lead.score_rationale
    assert not any("Old signal" in note for note in lead.score_rationale)
    assert reason_now(lead, NOW).kind == "hiring" and reason_now(lead, NOW).url == "https://news.example.org/1"
    # The news gets old like any other signal.
    assert recent_news(lead, NOW + timedelta(days=31)) == [] and reason_now(lead, NOW + timedelta(days=31)) is None


def test_a_second_launch_months_later_is_news(scan):
    _, (lead,) = scan([stored()], [found(1, "launch", title="Acme 2.0")])
    assert "Also launched: Acme 2.0" in lead.score_rationale


@pytest.mark.parametrize("fields", [{"status": "archived"}, {"status": "lost"}, {"website_url": "https://acme.dev"}])
def test_another_site_or_a_closed_lead_gets_no_news(scan, fields):
    _, leads = scan([stored(**fields)], [found(1, "hiring")])
    assert leads[0].news is None and leads[0].radar_score == 40


def test_old_news_is_none_and_a_paid_request_is_a_lead_of_its_own(scan):
    saved, leads = scan([stored()], [found(1, "hiring", days=45)], [found(2, "paid_request")])
    assert saved == [0, 1] and leads[0].news is None


def test_a_contacted_lead_gets_the_news_and_keeps_its_stage(scan):
    _, (lead,) = scan([stored(status="contacted")], [found(1, "funded", days=None, title="Acme raises $2M")])
    assert lead.status == "contacted" and lead.news[0]["kind"] == "funding"


def test_the_ai_judges_a_lead_with_news_again_and_is_told(monkeypatch, session_factory, scan):
    scan([stored(triaged_at=NOW), stored(2, website_url="https://other.io", triaged_at=NOW)], [])

    prompts = []

    async def fake(prompt, schema, **_):
        prompts.append(prompt)
        return schema(items=[triage.TriageItem(id=1, is_buyer_signal=True, icp_fit=8, ai_score=85)])
    monkeypatch.setattr(triage, "generate_structured_json", fake)

    async def go():
        async with session_factory() as db:
            await save_new_leads(db, [found(1, "hiring")])
            return await triage.recheck_judged(db, None)
    assert asyncio.run(go()) == 1 and len(prompts) == 1
    assert '"news": ["Acme is hiring a video editor"]' in prompts[0] and "other.io" not in prompts[0]


def test_news_keeps_an_old_lead_out_of_the_cleanup(session_factory, scan):
    scan([stored(radar_score=70), stored(2, website_url="https://other.io", company_name="Other", radar_score=70)], [found(1, "hiring")])

    async def go():
        async with session_factory() as db:
            return [(c.lead.id, c.reason) for c in (await find_useless(db, NOW, 20))[0]]
    assert asyncio.run(go()) == [(2, "stale")]
