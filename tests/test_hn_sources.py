"""Launch HN and HN Who is hiring: offline, with the HN search API faked."""

import asyncio
import json
import time

import pytest

from app.services.providers import get_provider, list_sources
from app.services.providers import hackernews as hn
from app.services.providers.base import ProviderError, RateLimitError
from app.db.models import Lead
from app.services.scorer import detect_intent_cues


def run(coro):
    return asyncio.run(coro)


def insert_lead(session_factory, **fields) -> int:
    """Leads from HN sources come from a sync, not the API (which takes manual leads only)."""

    async def go():
        async with session_factory() as session:
            lead = Lead(**fields)
            session.add(lead)
            await session.commit()
            return lead.id

    return run(go())


@pytest.fixture(autouse=True)
def reset_thread_cache(monkeypatch):
    monkeypatch.setattr(hn, "_hiring_thread", None)


def fake_algolia(responses: dict, calls: list):
    """`responses` maps a label to the payload `_algolia_get` returns for it."""

    async def _get(session, url, params, label):
        calls.append((url, dict(params), label))
        key = "thread" if "author_whoishiring" in str(params.get("tags")) else label
        return responses[key]

    return _get


# --- registration --------------------------------------------------------------------------------------------


def test_new_sources_are_registered():
    assert {"launch_hn", "hn_hiring"} <= set(list_sources())
    assert isinstance(get_provider("launch_hn"), hn.LaunchHNProvider)
    assert isinstance(get_provider("HN_Hiring"), hn.WhoIsHiringProvider)


# --- Launch HN -----------------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    "title,expected",
    [
        ("Launch HN: Acme (YC W26) – Invoices that pay themselves", ("Acme", "YC W26")),
        ("Launch HN: Deep Thought (YC S25) - Agents for ops", ("Deep Thought", "YC S25")),
        ("Launch HN: Solo: a CRM", ("Solo", None)),
        ("Launch HN: Beta (YC X2026)", ("Beta", "YC X2026")),
        ("Show HN: Acme (YC W26)", (None, None)),
        ("Ask HN: Launch HN etiquette?", (None, None)),
    ],
)
def test_parse_launch_title(title, expected):
    assert hn.parse_launch_title(title) == expected


def test_launch_hn_builds_funded_founder_leads(monkeypatch):
    calls: list = []
    payload = {"hits": [
        {"objectID": "101", "title": "Launch HN: Acme (YC W26) – Invoices that pay themselves", "author": "jane_acme",
         "url": "https://acme.io", "story_text": "Hi HN, we're Jane and Tom from Acme.", "created_at_i": 1765000000},
        {"objectID": "102", "title": "Ask HN: what do you think of Launch HN posts?", "author": "x"},
        {"objectID": "103", "title": "Launch HN: Beta (YC S25) - Ops agents", "author": "tom",
         "url": "https://github.com/beta/beta", "story_text": "<p>Try it at <a href=\"https://beta.dev/try\">beta</a></p>"},
        {"objectID": "abc", "title": "Launch HN: Bad id (YC W26)"},
        "not a dict",
    ]}
    monkeypatch.setattr(hn, "_algolia_get", fake_algolia({"Launch HN": payload}, calls))

    leads = run(hn.LaunchHNProvider().fetch_leads("invoices"))

    assert calls[0][1]["query"] == "Launch HN invoices" and calls[0][1]["tags"] == "story"
    age_floor = int(calls[0][1]["numericFilters"].split(">")[1])
    assert abs(time.time() - hn.LAUNCH_MAX_AGE_SECONDS - age_floor) < 60
    assert [lead.company_name for lead in leads] == ["Acme", "Beta"]
    acme, beta = leads
    assert acme.source == "Launch HN" and acme.author == "jane_acme"
    assert str(acme.url) == "https://news.ycombinator.com/item?id=101"
    assert acme.website_url == "https://acme.io"
    assert {"launch_hn", "launch", "yc", "funded"} <= set(acme.tech_stack)
    assert acme.published_at is not None
    # A GitHub repo is not the company's site; the link in the post is.
    assert beta.website_url == "https://beta.dev/try"
    assert "Funding signal" in detect_intent_cues(acme.title, acme.source, acme.tech_stack)
    assert "Launch signal" in detect_intent_cues(acme.title, acme.source, acme.tech_stack)


def test_launch_hn_rejects_bad_keyword():
    with pytest.raises(ValueError):
        run(hn.LaunchHNProvider().fetch_leads("a&tags=comment"))


# --- Who is hiring -------------------------------------------------------------------------------------------


THREAD = {"hits": [
    {"objectID": "900", "title": "Ask HN: Who wants to be hired? (December 2026)"},
    {"objectID": "901", "title": "Ask HN: Who is hiring? (December 2026)"},
    {"objectID": "800", "title": "Ask HN: Who is hiring? (November 2026)"},
]}


def hiring_comments():
    return {"hits": [
        {"objectID": "1", "parent_id": 901, "author": "jane_ceo", "created_at_i": 1765000000,
         "comment_text": "Acme | Video Producer | Remote (US) | Full-time | <a href=\"https://acme.io/jobs\">acme.io/jobs</a>"
                         "<p>We make invoicing software and need someone to own our product videos. "
                         "Email me directly: jane [at] acme [dot] io</p>"},
        {"objectID": "2", "parent_id": 1, "author": "curious", "comment_text": "Is this role open to EU folks? Asking for a friend."},
        {"objectID": "3", "parent_id": 901, "author": "rec", "comment_text": "TopTalent Recruiting | Many roles | Remote<p>We place engineers at great startups everywhere.</p>"},
        {"objectID": "4", "parent_id": 901, "author": "short", "comment_text": "hi"},
        {"objectID": "5", "parent_id": 901, "author": "bob", "comment_text": "Beta Labs is hiring a growth marketer. Reach hiring@beta.dev, see https://beta.dev"},
    ]}


def test_who_is_hiring_keeps_top_level_company_posts(monkeypatch):
    calls: list = []
    monkeypatch.setattr(hn, "_algolia_get", fake_algolia({"thread": THREAD, "Who is hiring": hiring_comments()}, calls))

    leads = run(hn.WhoIsHiringProvider().fetch_leads("video"))

    assert calls[1][0] == hn.HN_SEARCH_URL
    assert calls[1][1] == {"tags": "comment,story_901", "query": "video", "hitsPerPage": hn.HIRING_HITS}
    assert len(leads) == 2
    acme, beta = leads
    assert acme.source == "HN Hiring" and acme.company_name == "Acme" and acme.author == "jane_ceo"
    assert acme.title.startswith("Hiring: Acme | Video Producer")
    assert acme.website_url == "https://acme.io/jobs"
    assert acme.raw_context.endswith("Contact: jane@acme.io")
    assert str(acme.url) == "https://news.ycombinator.com/item?id=1"
    assert {"hn_hiring", "hiring"} <= set(acme.tech_stack)
    assert "Hiring/growth signal" in detect_intent_cues(acme.title, acme.source, acme.tech_stack)
    assert beta.company_name is None and beta.website_url == "https://beta.dev"
    assert "hiring@beta.dev" in beta.raw_context


def test_who_is_hiring_context_fits_and_keeps_contact(monkeypatch):
    long_post = {"hits": [{"objectID": "7", "parent_id": 901, "author": "a",
                           "comment_text": "Gamma | Editor | Remote<p>" + "We build things. " * 200 + "Mail ceo@gamma.io</p>"}]}
    monkeypatch.setattr(hn, "_algolia_get", fake_algolia({"thread": THREAD, "Who is hiring": long_post}, []))
    (lead,) = run(hn.WhoIsHiringProvider().fetch_leads("editor"))
    assert len(lead.raw_context) <= 700
    assert lead.raw_context.endswith("Contact: ceo@gamma.io")


def test_who_is_hiring_thread_is_cached(monkeypatch):
    calls: list = []
    monkeypatch.setattr(hn, "_algolia_get", fake_algolia({"thread": THREAD, "Who is hiring": {"hits": []}}, calls))
    run(hn.WhoIsHiringProvider().fetch_leads("video"))
    run(hn.WhoIsHiringProvider().fetch_leads("design"))
    assert [c[2] for c in calls if "author_whoishiring" in str(c[1].get("tags"))] == ["Who is hiring"]


def test_who_is_hiring_without_thread_is_a_provider_error(monkeypatch):
    monkeypatch.setattr(hn, "_algolia_get", fake_algolia({"thread": {"hits": [{"objectID": "1", "title": "Ask HN: Who is hiring? fake"}]}}, []))
    with pytest.raises(ProviderError):
        run(hn.WhoIsHiringProvider().fetch_leads("video"))


@pytest.mark.parametrize(
    "html,company",
    [
        ("Acme | Engineer | Remote<p>We build invoicing tools for small shops.</p>", "Acme"),
        ("We are Acme and we are hiring designers for our new product line", None),
    ],
)
def test_parse_hiring_post_company(html, company):
    assert hn.parse_hiring_post(html)["company"] == company


def test_parse_hiring_post_reads_cloudflare_style_hidden_email():
    key = 0x21
    hex_value = f"{key:02x}" + bytes(b ^ key for b in b"cto@delta.io").hex()
    post = hn.parse_hiring_post(f'Delta | CTO office | Remote<p>Write <span data-cfemail="{hex_value}">x</span> today please</p>')
    assert post["emails"] == ["cto@delta.io"]


# --- the shared request helper ------------------------------------------------------------------------------


class FakeResponse:
    def __init__(self, status: int, body: bytes):
        self.status = status
        self._body = body
        self.content = self

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        return False

    async def iter_chunked(self, size):
        yield self._body

    async def read(self):
        return self._body


class FakeSession:
    def __init__(self, response):
        self.response = response
        self.kwargs = None

    def get(self, url, **kwargs):
        self.kwargs = kwargs
        return self.response


@pytest.mark.parametrize(
    "status,body,error",
    [
        (429, b"", RateLimitError),
        (500, b"", ProviderError),
        (200, b"not json", ProviderError),
        (200, json.dumps({"hits": "x"}).encode(), ProviderError),
        (200, json.dumps([1]).encode(), ProviderError),
    ],
)
def test_algolia_get_errors(status, body, error, monkeypatch):
    async def fake_read(response):
        return response._body

    monkeypatch.setattr(hn, "read_limited_body", fake_read)
    with pytest.raises(error):
        run(hn._algolia_get(FakeSession(FakeResponse(status, body)), hn.HN_BASE_URL, {}, "x"))


def test_algolia_get_never_follows_redirects(monkeypatch):
    async def fake_read(response):
        return response._body

    monkeypatch.setattr(hn, "read_limited_body", fake_read)
    session = FakeSession(FakeResponse(200, b'{"hits": []}'))
    assert run(hn._algolia_get(session, hn.HN_BASE_URL, {"q": 1}, "x")) == {"hits": []}
    assert session.kwargs["allow_redirects"] is False


# --- research uses the post ---------------------------------------------------------------------------------


def test_research_takes_founder_and_email_from_hiring_post(client, session_factory, monkeypatch):
    lead_id = insert_lead(
        session_factory,
        title="Hiring: Acme | Video Producer | Remote",
        url="https://news.ycombinator.com/item?id=1",
        source="HN Hiring",
        author="jane_ceo",
        company_name="Acme",
        website_url="https://acme.io",
        raw_context="Acme | Video Producer. I'm Jane Doe, CEO of Acme. Contact: jane@acme.io",
    )
    fetched: list[str] = []

    async def fake_fetch(session, url, **kwargs):
        fetched.append(url)
        if url.rstrip("/") == "https://acme.io":
            return b"<html><body><a href='mailto:hello@acme.io'>hi</a></body></html>"
        return None

    monkeypatch.setattr("app.services.enrichment.fetch_with_safe_redirects", fake_fetch)
    data = client.post(f"/leads/{lead_id}/research").json()

    assert "https://hacker-news.firebaseio.com/v0/user/jane_ceo.json" in fetched
    assert data["lead"]["contact_email"] == "jane@acme.io"
    assert data["lead"]["email_source"] == "decision maker"
    assert data["people"][0]["name"] == "Jane Doe" and data["people"][0]["email_status"] == "found"


def test_research_escapes_author_in_profile_url(client, session_factory, monkeypatch):
    lead_id = insert_lead(
        session_factory, title="Launch HN: Acme (YC W26)", url="https://news.ycombinator.com/item?id=2",
        source="Launch HN", author="a/../../evil?x=1",
    )
    fetched: list[str] = []

    async def fake_fetch(session, url, **kwargs):
        fetched.append(url)
        return None

    monkeypatch.setattr("app.services.enrichment.fetch_with_safe_redirects", fake_fetch)
    client.post(f"/leads/{lead_id}/research")
    profile = [u for u in fetched if "firebaseio" in u]
    assert profile == ["https://hacker-news.firebaseio.com/v0/user/a%2F..%2F..%2Fevil%3Fx%3D1.json"]


@pytest.mark.parametrize(
    "text,founders_post,names",
    [
        ("Hi HN! We're Jane and Tom, the founders of Acme (YC W26).", False, ["Jane", "Tom"]),
        ("Hey HN, I'm Ben Carter, founder of Fold.", False, ["Ben Carter"]),
        ("Hi HN, we're Priya and Raj from Acme.", True, ["Priya", "Raj"]),
        ("Hi HN, we're Priya and Raj from Acme.", False, []),
        ("I'm Excited to share this. We are Building the future", True, []),
        ("This is Our Team from Acme", True, []),
    ],
)
def test_people_from_post(text, founders_post, names):
    from app.services.contacts import people_from_post

    assert [p["name"] for p in people_from_post(text, founders_post=founders_post)] == names


def test_first_name_founder_matches_first_at_domain():
    from app.services.contacts import build_people, people_from_post

    people = build_people(people_from_post("We're Jane and Tom, founders"), ["jane@acme.io"], [], "acme.io")
    assert [(p["name"], p["email"], p["email_status"]) for p in people] == [
        ("Jane", "jane@acme.io", "found"), ("Tom", "tom@acme.io", "guessed"),
    ]
