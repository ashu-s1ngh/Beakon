"""Scoring fixes A1-A5 and grounded/public-only fetching (E16)."""
import asyncio
import json
from datetime import datetime, timedelta, timezone
import xml.etree.ElementTree as ET

import pytest
from sqlalchemy import select

from app.db.models import Lead, RadarConfig
from app.schemas.lead import LeadCreate
from app.services import triage
from app.services.providers import base, youtube
from app.services.providers.base import (
    NonPublicAddressError,
    PublicOnlyResolver,
    feed_item_date,
    is_public_address,
    parse_source_date,
)
from app.services.providers.reddit import _post_leads
from app.services.radar import (
    AGENCY_MODE_PRESETS,
    apply_radar_scoring,
    blend_with_ai,
    calculate_radar_score,
    set_lead_score,
)
from app.services.scorer import ProgressionEngine, detect_intent_cues, is_funding_signal
from app.services.triage import BatchTriageResponse, TriageItem, domain_is_grounded

NOW = datetime(2026, 12, 17, 12, tzinfo=timezone.utc)


def video_config() -> RadarConfig:
    preset = {k: v for k, v in AGENCY_MODE_PRESETS["video_creative"].items() if k != "label"}
    return RadarConfig(**preset, agency_mode="video_creative", excluded_domains="", negative_keywords="")


def lead(**overrides) -> Lead:
    values = {
        "title": "Why I hate my landlord",
        "url": "https://www.reddit.com/r/SaaS/comments/abc/x",
        "source": "Reddit",
        "author": "bob",
        "tech_stack": [],
        "score_rationale": [],
        "comfort_score": 0,
        "created_at": NOW,
    }
    values.update(overrides)
    return Lead(**values)


def score(item: Lead) -> tuple[int, list[str]]:
    return calculate_radar_score(item, video_config(), ProgressionEngine(), now=NOW)


# A1: the ICP is matched against what the lead says, not against tags or the URL.

def test_search_keyword_and_provider_tags_do_not_match_the_industry():
    tagged = lead(tech_stack=["b2b saas", "reddit", "b2b", "saas"])
    _, reasons = score(tagged)
    assert not any(r.startswith("Industry match") for r in reasons)


def test_subreddit_name_in_the_url_does_not_match_the_industry():
    _, reasons = score(lead(url="https://www.reddit.com/r/SaaS/comments/abc/b2b_saas"))
    assert not any(r.startswith("Industry match") for r in reasons)


def test_industry_named_in_the_text_still_matches():
    _, reasons = score(lead(raw_context="We are a B2B SaaS for invoices"))
    assert "Industry match: b2b saas" in reasons


def test_location_matches_the_website_host():
    cfg = video_config()
    cfg.target_location = "India"
    _, reasons = calculate_radar_score(lead(website_url="https://acme.in"), cfg, ProgressionEngine(), now=NOW)
    assert any(r.startswith("Location match") for r in reasons)


def test_irrelevant_post_now_scores_well_below_a_real_buyer():
    noise, _ = score(lead(tech_stack=["b2b saas", "reddit", "b2b", "saas"], published_at=NOW - timedelta(hours=2)))
    buyer, _ = score(lead(
        title="Acme AI raises $4M seed, looking for help with launch video",
        raw_context="We build AI tools for B2B SaaS teams.",
        tech_stack=["reddit"],
        published_at=NOW - timedelta(hours=2),
    ))
    assert buyer - noise >= 30


# A2: recency comes from the signal's own date.

def test_recency_ignores_when_the_lead_was_stored():
    _, reasons = score(lead(created_at=NOW, published_at=NOW - timedelta(days=60)))
    assert "Fresh signal (<=48h)" not in reasons
    assert "Old signal (>30d)" in reasons


def test_unknown_publish_date_is_never_fresh():
    _, reasons = score(lead(created_at=NOW, published_at=None))
    assert not any("Fresh" in r or "Recent" in r for r in reasons)


def test_fresh_publish_date_is_fresh():
    _, reasons = score(lead(published_at=NOW - timedelta(hours=3)))
    assert "Fresh signal (<=48h)" in reasons


@pytest.mark.parametrize(
    "raw, expected",
    [
        (1765972800, datetime(2025, 12, 17, 12, tzinfo=timezone.utc)),
        (1765972800.5, datetime(2025, 12, 17, 12, 0, 0, 500000, tzinfo=timezone.utc)),
        ("2026-12-01T10:00:00Z", datetime(2026, 12, 1, 10, tzinfo=timezone.utc)),
        ("2026-12-01T15:30:00+05:30", datetime(2026, 12, 1, 10, tzinfo=timezone.utc)),
        ("2026-12-01T10:00:00", datetime(2026, 12, 1, 10, tzinfo=timezone.utc)),
        ("Tue, 01 Dec 2026 10:00:00 GMT", datetime(2026, 12, 1, 10, tzinfo=timezone.utc)),
        ("Tue, 01 Dec 2026 12:00:00 +0200", datetime(2026, 12, 1, 10, tzinfo=timezone.utc)),
    ],
)
def test_source_dates_are_read_as_utc(raw, expected):
    assert parse_source_date(raw) == expected


@pytest.mark.parametrize("raw", [None, "", "yesterday", "x" * 65, True, 10**20, float("nan"), [], {}])
def test_unreadable_source_dates_are_unknown(raw):
    assert parse_source_date(raw) is None


def test_feed_item_date_reads_rss_and_atom():
    rss = ET.fromstring("<item><pubDate>Tue, 01 Dec 2026 10:00:00 GMT</pubDate></item>")
    atom = ET.fromstring(
        '<entry xmlns="http://www.w3.org/2005/Atom"><updated>2026-12-02T00:00:00Z</updated></entry>'
    )
    assert feed_item_date(rss) == datetime(2026, 12, 1, 10, tzinfo=timezone.utc)
    assert feed_item_date(atom) == datetime(2026, 12, 2, tzinfo=timezone.utc)
    assert feed_item_date(ET.fromstring("<item/>")) is None


def test_a_publish_date_in_the_future_is_not_believed():
    future = LeadCreate(title="t", url="https://acme.com/a", source="RSS",
                        published_at=datetime.now(timezone.utc) + timedelta(days=3))
    naive = LeadCreate(title="t", url="https://acme.com/a", source="RSS", published_at=datetime(2026, 1, 1))
    assert future.published_at is None
    assert naive.published_at == datetime(2026, 1, 1, tzinfo=timezone.utc)


def test_reddit_posts_carry_their_created_time():
    raw = b"""<feed xmlns="http://www.w3.org/2005/Atom"><entry><title>Need a launch video</title>
        <link href="https://www.reddit.com/r/startups/comments/1/x/"/><published>2025-12-17T12:00:00+00:00</published></entry></feed>"""
    (post,) = _post_leads(raw, hiring=True)
    assert post.published_at == datetime(2025, 12, 17, 12, tzinfo=timezone.utc)


# A3: gap findings reach the score.

def test_stalled_youtube_channel_is_tagged_as_a_content_gap(monkeypatch):
    old = (datetime.now(timezone.utc) - timedelta(days=60)).isoformat()
    feed = (
        '<feed xmlns="http://www.w3.org/2005/Atom"><title>Acme</title>'
        f"<entry><published>{old}</published></entry></feed>"
    ).encode()

    async def fake_fetch(session, url, **kwargs):
        return feed

    monkeypatch.setattr(youtube, "fetch_with_safe_redirects", fake_fetch)
    monkeypatch.setattr(youtube.settings, "YOUTUBE_CHANNEL_IDS", ["UC123"])
    (found,) = asyncio.run(youtube.YouTubeProvider().fetch_leads("video"))
    assert "cadence_drop" in found.tech_stack
    assert "Demo/content gap" in detect_intent_cues(found.title, found.source, found.tech_stack)


def test_research_tags_a_missing_hero_video_and_stores_the_real_score(client, session_factory, monkeypatch):
    async def seed():
        async with session_factory() as db:
            db.add(RadarConfig(**{k: v for k, v in AGENCY_MODE_PRESETS["video_creative"].items() if k != "label"}))
            item = Lead(title="Acme launches", url="https://acme.com/launch", source="Product Hunt",
                        tech_stack=["product_hunt", "launch"], score_rationale=[], comfort_score=3)
            db.add(item)
            await db.commit()
            return item.id

    lead_id = asyncio.run(seed())

    def dossier(hero_video):
        async def fake_research(item, cfg, *, force=False, profile=None):
            return {"website_url": "https://acme.com", "contact_email": None, "mx_verified": False,
                    "detected_gaps": [], "company_summary": "", "mx_label": "", "pages_checked": [],
                    "hero_video": hero_video}
        return fake_research

    monkeypatch.setattr("app.api.leads.research_lead_website", dossier(False))
    body = client.post(f"/leads/{lead_id}/research").json()["lead"]
    assert "no_video" in body["tech_stack"]
    assert body["score_rationale"][0] == f"Radar score: {body['radar_score']}/100"
    assert "Demo/content gap" in body["score_rationale"]

    monkeypatch.setattr("app.api.leads.research_lead_website", dossier(True))
    body = client.post(f"/leads/{lead_id}/research?force=true").json()["lead"]
    assert "no_video" not in body["tech_stack"]

    monkeypatch.setattr("app.api.leads.research_lead_website", dossier(None))
    body = client.post(f"/leads/{lead_id}/research?force=true").json()["lead"]
    assert "no_video" not in body["tech_stack"]


# A4: funding wording.

@pytest.mark.parametrize("title", [
    "Acme AI raises $4M seed",
    "Acme raised a seed round",
    "Acme closes $12 million Series A",
    "Acme is raising a pre-seed round",
    "Acme backed by $2.5M from angels",
    "Acme lands Rs 40 crore funding",
])
def test_funding_titles_are_detected(title):
    assert is_funding_signal(title)


@pytest.mark.parametrize("title", [
    "This raises questions about our pricing",
    "Seed data for my Postgres tests",
    "Spent $40 on ads, here is what happened",
])
def test_non_funding_titles_are_not(title):
    assert not is_funding_signal(title)


# A5: the 0-100 score is stored and blended once.

def test_apply_radar_scoring_stores_the_full_score():
    item = lead(published_at=NOW)
    apply_radar_scoring([item], video_config(), now=NOW)
    assert item.radar_score is not None
    assert item.score_rationale[0] == f"Radar score: {item.radar_score}/100"
    assert item.comfort_score == max(1, min(5, round(item.radar_score / 20)))


def test_blend_with_ai():
    assert blend_with_ai(80, buyer=None, ai_score=None, icp_fit=None) == 80
    assert blend_with_ai(80, buyer=False, ai_score=90, icp_fit=9) == 25
    assert blend_with_ai(50, buyer=True, ai_score=90, icp_fit=7) == round(0.65 * 90 + 0.35 * 50) + 4


def test_set_lead_score_keeps_one_ai_note_first():
    item = lead()
    set_lead_score(item, 77, ["Radar score: 10/100", "AI fit: 3/10", "Launch signal"], "AI fit: 9/10")
    assert item.score_rationale == ["Radar score: 77/100", "AI fit: 9/10", "Launch signal"]
    assert (item.radar_score, item.confidence_tier) == (77, "high_fit")


# E16: the AI may only pick a domain the lead itself names.

@pytest.mark.parametrize("host, expected", [
    ("acme.ai", True),
    ("www.acme.ai", True),
    ("evil.com", False),
    ("notacme.ai", False),
    ("acme.ai.evil.com", False),
    ("cme.ai", False),
    ("", False),
    ("localhost", False),
])
def test_domain_hint_must_be_named_by_the_lead(host, expected):
    item = lead(title="Show HN: Acme", raw_context="Try it at https://acme.ai/signup today")
    assert domain_is_grounded(host, item) is expected


def test_triage_ignores_an_ungrounded_domain_hint(session_factory, monkeypatch):
    async def run(hint, n):
        async with session_factory() as db:
            item = Lead(title="Show HN: Acme", url=f"https://news.ycombinator.com/item?id={n}",
                        source="Show HN", raw_context="Launching acme.ai today", tech_stack=[],
                        score_rationale=[], comfort_score=0)
            db.add(item)
            await db.commit()

            async def fake_llm(**kwargs):
                return BatchTriageResponse(items=[TriageItem(
                    id=item.id, is_buyer_signal=True, icp_fit=8, ai_score=80, domain_hint=hint)])

            monkeypatch.setattr(triage, "generate_structured_json", fake_llm)
            monkeypatch.setattr(triage, "_last_triage_at", 0.0)
            await triage.auto_triage_new_leads(db, None)
            stored = (await db.execute(select(Lead).where(Lead.id == item.id))).scalar_one()
            return stored.website_url

    assert asyncio.run(run("attacker-site.com", 1)) is None
    assert asyncio.run(run("acme.ai/some/path", 2)) == "https://acme.ai"


# E16: connections go to public addresses only.

@pytest.mark.parametrize("address, expected", [
    ("93.184.216.34", True),
    ("2606:2800:220:1:248:1893:25c8:1946", True),
    ("127.0.0.1", False),
    ("10.0.0.5", False),
    ("192.168.1.1", False),
    ("169.254.169.254", False),
    ("100.64.0.1", False),
    ("0.0.0.0", False),
    ("::1", False),
    ("fe80::1%eth0", False),
    ("::ffff:10.0.0.1", False),
    ("::ffff:127.0.0.1", False),
    ("224.0.0.1", False),
    ("not-an-ip", False),
])
def test_is_public_address(address, expected):
    assert is_public_address(address) is expected


class FakeResolver:
    def __init__(self, hosts):
        self.hosts = hosts
        self.closed = False

    async def resolve(self, host, port=0, family=0):
        return [{"hostname": host, "host": h, "port": port, "family": 2, "proto": 0, "flags": 0} for h in self.hosts]

    async def close(self):
        self.closed = True


def test_resolver_passes_public_names():
    result = asyncio.run(PublicOnlyResolver(FakeResolver(["93.184.216.34"])).resolve("acme.com", 443))
    assert result[0]["host"] == "93.184.216.34"


@pytest.mark.parametrize("hosts", [["10.0.0.5"], ["93.184.216.34", "127.0.0.1"], ["169.254.169.254"], []])
def test_resolver_refuses_a_name_with_any_private_address(hosts):
    with pytest.raises(NonPublicAddressError):
        asyncio.run(PublicOnlyResolver(FakeResolver(hosts)).resolve("rebind.example.net", 443))


def test_public_session_uses_the_public_only_resolver():
    async def build():
        session = base.public_session()
        try:
            return type(session.connector._resolver)
        finally:
            await session.close()

    assert asyncio.run(build()) is PublicOnlyResolver


# Launch HN scoring: funding lasts a quarter, and industry words match what posts actually say.

from app.services.radar import _recency_subscore, industry_variants  # noqa: E402


@pytest.mark.parametrize(
    "days,lasting,expected",
    [
        (1, True, (1.0, "Fresh signal (<=48h)")),
        (5, True, (0.9, "Recent signal (<=7d)")),
        (20, True, (0.7, "Funded within 30d")),
        (60, True, (0.45, "Funded within 90d")),
        (120, True, (0.05, "Old signal (>30d)")),
        (20, False, (0.2, None)),
        (60, False, (0.05, "Old signal (>30d)")),
    ],
)
def test_funding_fades_over_a_quarter(days, lasting, expected):
    assert _recency_subscore(NOW - timedelta(days=days), NOW, lasting=lasting) == expected


def test_industry_variants_expand_each_word():
    variants = industry_variants("ai tools")
    assert variants[0] == "ai tools" and {"llm", "agents", "rag"} <= set(variants)
    assert industry_variants("fashion") == ["fashion"]


def test_six_week_old_yc_launch_of_a_dev_tool_scores_as_a_real_lead():
    launch, reasons = score(lead(
        title="Launch HN: Consus (YC F24) - LLM gateway for companies handling sensitive data",
        source="Launch HN",
        tech_stack=["launch_hn", "launch", "yc", "funded"],
        author="founder",
        published_at=NOW - timedelta(days=42),
    ))
    stale_rant, _ = score(lead(
        title="Anyone else tired of meetings?", tech_stack=["reddit"], published_at=NOW - timedelta(days=42),
    ))
    assert "Funded within 90d" in reasons
    assert any(r.startswith("Industry match") for r in reasons)
    assert launch >= 60
    assert launch - stale_rant >= 30
