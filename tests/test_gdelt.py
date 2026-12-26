"""Funding news from GDELT's open article lists: which headlines count, and that no news site is opened."""

import asyncio
from datetime import datetime, timedelta, timezone
import gzip
import json

import pytest

from app.db.models import Lead
from app.services import enrichment
from app.services.providers import gdelt, launches
from app.services.providers.base import ProviderError

NOW = datetime(2026, 12, 22, 12, 20, tzinfo=timezone.utc)


def article(title, desc="", lang="en", n=1):
    return {"date": "2026-12-22T11:56:38.000Z", "url": f"https://paper.example.org/{n}", "title": title, "desc": desc, "lang": lang}


def packed(*rows):
    return gzip.compress("\n".join(json.dumps(row) for row in rows).encode() + b"\nnot json \"lang\": \"en\" seed\n")


GOOD = article("Fernhill raises $2M to restore gardens", "The startup closed a seed round led by Oak Ventures.")


class Answer:
    def __init__(self, status, body=b""):
        self.status, self.headers, self.body = status, {}, body
        self.content = self

    async def read(self, size):
        piece, self.body = self.body[:size], self.body[size:]
        return piece

    async def __aenter__(self):
        return self

    async def __aexit__(self, *_):
        return False


class Session:
    def __init__(self, files, other=404):
        self.files, self.other, self.asked = files, other, []

    def get(self, url, **_):
        self.asked.append(url)
        name = url.rsplit("/", 1)[-1].split(".")[0]
        return Answer(200, self.files[name]) if name in self.files else Answer(self.other)

    async def __aenter__(self):
        return self

    async def __aexit__(self, *_):
        return False


@pytest.fixture(autouse=True)
def nothing_read(monkeypatch):
    monkeypatch.setattr(gdelt, "_done", {})


@pytest.mark.parametrize(("title", "desc", "counts"), [
    ("Fernhill raises $2M", "It closed a seed round led by Oak Ventures.", True),
    ("Fernhill bags Rs 20 crore", "Its maiden institutional funding round.", True),
    ("Fernhill lands $9M Series A", "", True),
    ("Town receives $2 million for its river walk", "State funding for parks.", False),
    ("Fernhill Mines closes $2M private placement", "A funding round for the TSXV company.", False),
    ("Food bank raises $2 million", "A charity's best year, with a round of applause.", False),
])
def test_which_articles_speak_of_a_round(title, desc, counts):
    assert bool(gdelt.pick_articles(packed(article(title, desc)))) is counts


def test_other_languages_and_broken_lines_are_passed_over():
    assert [a["title"] for a in gdelt.pick_articles(packed(GOOD, {**GOOD, "lang": "de"}))] == [GOOD["title"]]
    with pytest.raises(ProviderError):
        gdelt.pick_articles(b"not packed")


def test_a_file_is_read_once_and_a_late_one_is_tried_again():
    session = Session({"20261222114700": packed(GOOD)})
    assert len(asyncio.run(gdelt.funding_articles(session, NOW))) == 1
    assert len(session.asked) == 48 * 12  # the last two days, two of three minutes without a file
    session.asked.clear()
    assert asyncio.run(gdelt.funding_articles(session, NOW)) == []
    assert all(NOW - datetime.strptime(u.rsplit("/", 1)[-1][:14], "%Y%m%d%H%M%S").replace(tzinfo=timezone.utc) <= gdelt.LATE for u in session.asked)
    asyncio.run(gdelt.funding_articles(session, NOW + timedelta(days=5)))
    assert not any(name.startswith("20261222") for name in gdelt._done)


def test_when_gdelt_is_down_it_says_so_soon():
    session = Session({}, other=503)
    with pytest.raises(ProviderError):
        asyncio.run(gdelt.funding_articles(session, NOW))
    assert len(session.asked) <= 2 * gdelt.AT_ONCE


def test_a_scan_makes_leads_of_them_and_opens_no_news_site(monkeypatch):
    session = Session({})
    opened = []

    async def fake_fetch(session, url, **_):
        opened.append(url)
        return b"<rss></rss>"

    async def articles(session):
        return gdelt.pick_articles(packed(GOOD, {**GOOD, "url": "https://other.example.org/2"}, article("Seed round basics", "", n=3)))

    monkeypatch.setattr(launches, "public_session", lambda **_: session)
    monkeypatch.setattr(launches, "fetch_with_safe_redirects", fake_fetch)
    monkeypatch.setattr(launches, "funding_articles", articles)
    (lead,) = asyncio.run(launches.VCFundingProvider().fetch_leads())
    assert (lead.company_name, lead.source, lead.website_url) == ("Fernhill", "VC Funding", None)
    assert "gdelt" in lead.tech_stack and "Oak Ventures" in lead.raw_context and lead.published_at.day == 22
    assert opened == ["https://www.eu-startups.com/feed/"] and session.asked == []


def test_a_newspaper_is_never_taken_for_the_companys_site():
    lead = Lead(title="Fernhill raises $2M", url="https://paper.example.com/1", source="VC Funding", raw_context="", tech_stack=["vc_funding", "gdelt"])
    assert asyncio.run(enrichment._step_a_resolve_from_post(None, lead)) is None


@pytest.mark.parametrize(("title", "company"), [
    ("Saudi foodtech SPICE raises $10 million", "SPICE"), ("Fernhill AI Completes $1 Million Seed Round", "Fernhill AI"),
])
def test_headlines_in_these_forms_give_the_company(title, company):
    assert launches.parse_funding_title(title)[0] == company


@pytest.mark.parametrize(("title", "summary", "link", "company"), [
    ("Garden Startup Raises Rs 2 Crore Seed Funding - Example News - Business", "Pune garden chain Fernhill raises Rs 2 crore to grow.", "fernhill-raises", "Fernhill"),
    ("Leeds garden company raises $2M", "Fernhill, a maker of planters, has new money.", "fernhill-planters", "Fernhill"),
    ("Leeds garden company raises $2M", "Oak Ventures has led the round.", "garden-company-raises", None),
    ("UAE Fintech Fernhill Raises $2M | Example News", "", "x", "Fernhill"),
])
def test_a_headline_without_a_name_never_gives_a_wrong_one(title, summary, link, company):
    headline = launches.own_headline(title)
    assert "Example News" not in headline
    entry = {"summary": summary, "link": f"https://paper.example.org/{link}"}
    assert launches.named_company(launches.parse_funding_title(headline)[0], entry) == company


def test_the_page_credits_gdelt_with_a_link():
    from tests.test_dashboard import HTML
    assert 'href="https://www.gdeltproject.org/"' in HTML
