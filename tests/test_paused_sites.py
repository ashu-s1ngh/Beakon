"""Sites Beakon must not open until they give permission (PAUSED_SITES), on every way it opens a page."""

import asyncio

import pytest
from pydantic import ValidationError

from app.core.config import Settings, settings
from app.db.models import Lead
from app.services import enrichment
from app.services.providers import launches
from app.services.providers.base import fetch_with_safe_redirects, is_paused

NEWS = ("techcrunch.com", "inc42.com", "entrackr.com")
FEED = """<rss><channel><item><title>Acme raises $4M seed round</title><link>https://www.eu-startups.com/a</link>
<description>Acme makes maps</description></item></channel></rss>"""


class Answer:
    def __init__(self, status, headers=None, body=b""):
        self.status, self.headers, self.body, self.content = status, headers or {}, body, self

    async def read(self, n):
        part, self.body = self.body[:n], self.body[n:]
        return part

    async def __aenter__(self):
        return self

    async def __aexit__(self, *args):
        return False


class Session:
    """Notes each address asked for."""

    def __init__(self, answers=None):
        self.answers, self.asked = answers or {}, []

    def get(self, url, **kwargs):
        self.asked.append(url)
        return self.answers.get(url) or Answer(200, body=FEED.encode())

    async def __aenter__(self):
        return self

    async def __aexit__(self, *args):
        return False


def test_the_three_news_sites_are_paused_as_shipped():
    assert Settings.model_fields["PAUSED_SITES"].get_default(call_default_factory=True) == list(NEWS)


@pytest.mark.parametrize(("url", "paused"), [
    ("https://techcrunch.com/category/venture/feed/", True), ("https://www.inc42.com/x", True), ("https://ENTRACKR.com./rss", True),
    ("https://r.jina.ai/https://inc42.com/buzz/x", True), ("https://r.jina.ai/https://acme.com", False),
    ("https://www.eu-startups.com/feed/", False), ("https://nottechcrunch.com", False), ("https://acme.com/?u=inc42.com", False), (None, False),
])
def test_which_addresses_are_paused(url, paused):
    assert is_paused(url) is paused


@pytest.mark.parametrize("site", NEWS)
def test_a_paused_site_is_never_asked_also_not_after_a_redirect(site):
    session = Session({"https://short.example.org/x": Answer(302, {"Location": f"https://{site}/story"})})
    assert asyncio.run(fetch_with_safe_redirects(session, f"https://{site}/story")) is None
    assert asyncio.run(fetch_with_safe_redirects(session, "https://short.example.org/x")) is None
    assert session.asked == ["https://short.example.org/x"]


def scan(monkeypatch):
    session = Session()
    async def no_articles(session):
        return []

    monkeypatch.setattr(launches, "public_session", lambda **kwargs: session)
    monkeypatch.setattr(launches, "funding_articles", no_articles)
    leads = asyncio.run(launches.VCFundingProvider().fetch_leads())
    return session.asked, leads


def test_a_funding_scan_reads_only_the_feeds_that_are_not_paused(monkeypatch):
    asked, leads = scan(monkeypatch)
    assert asked == ["https://www.eu-startups.com/feed/", "https://www.eu-startups.com/a"]
    assert [lead.company_name for lead in leads] == ["Acme"]


def test_a_site_that_gives_permission_is_read_again_alone(monkeypatch):
    monkeypatch.setattr(settings, "PAUSED_SITES", ["techcrunch.com", "entrackr.com"])
    asked, _ = scan(monkeypatch)
    assert "https://inc42.com/feed/" in asked and not any("techcrunch" in url or "entrackr" in url for url in asked)


def test_with_every_feed_paused_a_scan_finds_nothing_and_does_not_fail(monkeypatch):
    monkeypatch.setattr(settings, "PAUSED_SITES", [*NEWS, "eu-startups.com"])
    assert scan(monkeypatch) == ([], [])


@pytest.mark.parametrize("site", NEWS)
def test_research_on_a_saved_lead_does_not_open_its_article(monkeypatch, site):
    session = Session()

    async def no_model(**kwargs):
        return None

    monkeypatch.setattr(enrichment, "public_session", lambda **kwargs: session)
    monkeypatch.setattr(enrichment, "generate_structured_json", no_model)
    lead = Lead(title="Acme raises $4M", url=f"https://{site}/acme", source="VC Funding", company_name="Acme", tech_stack=[],
                status="new", raw_context="Acme makes maps for hikers")
    result = asyncio.run(enrichment.research_lead_website(lead))
    assert result["article_paused"] is True
    assert session.asked and not any(site in url for url in session.asked)


@pytest.mark.parametrize(("value", "sites"), [("", []), (" WWW.Inc42.com , techcrunch.com", ["inc42.com", "techcrunch.com"])])
def test_the_setting_as_people_type_it(value, sites):
    assert Settings(PAUSED_SITES=value).PAUSED_SITES == sites


@pytest.mark.parametrize("value", ["https://inc42.com", "inc42", "inc42.com/feed"])
def test_a_mistyped_site_is_refused_at_the_start(value):
    with pytest.raises(ValidationError):
        Settings(PAUSED_SITES=value)
