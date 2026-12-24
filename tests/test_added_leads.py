"""Leads somebody found themselves (app/api/added.py, app/services/added_leads.py): stored once, scored with the
rest, merged only into what is empty, never sent."""

import asyncio
import json

import pytest
from pydantic import SecretStr
from sqlalchemy import select

from app.api import added
from app.core.config import settings
from app.core.filters import company_domain
from app.db.models import Lead, OutreachLog
from app.schemas.lead import NOTES_MAX_LENGTH, LeadCreate
from app.services.added_leads import ADDED_NOTE, company_key, drain_research, social_key
from app.services.leads import save_new_leads


@pytest.fixture(autouse=True)
def queue_started(monkeypatch):
    """The background worker stands still: a test sees that it was asked, and runs the queue itself."""
    asked = []

    async def fake():
        asked.append(1)

    monkeypatch.setattr(added, "resume_research", fake)
    return asked


@pytest.fixture
def add(client):
    def post(**lead):
        resp = client.post("/api/leads", json={"company_name": "Foo", **lead})
        assert resp.status_code == 200, resp.text
        return resp.json()

    return post


# ---------- dedupe ----------

@pytest.mark.parametrize("again", ["foo.ai", "https://foo.ai", "http://WWW.foo.ai/pricing#top", "https://app.foo.ai/login"])
def test_one_site_is_one_lead_however_its_address_is_written(add, client, again):
    first = add(website_url="www.Foo.ai/?x=1")
    assert (first["outcome"], first["matched_on"]) == ("created", None)
    second = add(company_name="Something else", website_url=again)
    assert (second["outcome"], second["matched_on"], second["lead"]["id"]) == ("existing", "domain", first["lead"]["id"])
    assert second["lead"]["company_name"] == "Foo" and second["merged_fields"] == []
    assert len(client.get("/leads/").json()) == 1


def test_email_case_makes_no_second_lead(add):
    first = add(contact_email="Jane@Foo.ai")
    assert first["lead"]["contact_email"] == "jane@foo.ai"
    second = add(company_name="Other", contact_email="JANE@foo.AI")
    assert (second["matched_on"], second["lead"]["id"]) == ("email", first["lead"]["id"])


def test_a_profile_link_is_known_however_it_was_copied(add):
    first = add(contact_social_url="https://in.linkedin.com/in/Jane-Doe/?utm_source=share")
    second = add(company_name="Other", contact_social_url="https://www.linkedin.com/in/jane-doe")
    assert (second["matched_on"], second["lead"]["id"]) == ("social_url", first["lead"]["id"])
    assert social_key("https://twitter.com/Foo") == social_key("https://mobile.x.com/foo/") == "x.com/foo"
    assert social_key("https://linkedin.com/") is None
    assert social_key("https://facebook.com/profile.php?id=1") != social_key("https://facebook.com/profile.php?id=2")


def test_the_company_name_is_the_last_thing_asked(add):
    first = add(company_name="Foo Labs, Inc.", website_url="foo.ai")
    by_name = add(company_name="foo labs", contact_email="hi@foolabs.co")
    assert (by_name["matched_on"], by_name["lead"]["id"]) == ("company_name", first["lead"]["id"])
    bar = add(company_name="Bar", website_url="bar.ai", contact_email="jo@bar.ai")
    both = add(company_name="Foo Labs", website_url="bar.ai")  # the site beats the name
    assert (both["matched_on"], both["lead"]["id"]) == ("domain", bar["lead"]["id"])
    assert company_key("Inc") == "inc" and company_key("...") is None


def test_shared_sites_are_no_companys_domain(add):
    add(company_name="Foo", website_url="https://github.com/foo")
    assert add(company_name="Bar", website_url="https://github.com/bar")["outcome"] == "created"


def test_a_lead_a_scan_stored_is_found(add, session_factory):
    async def scan():
        async with session_factory() as db:
            await save_new_leads(db, [LeadCreate(title="Foo", url="https://news.ycombinator.com/item?id=1", source="Show HN", website_url="https://foo.ai/")])

    asyncio.run(scan())
    assert add(website_url="foo.ai")["matched_on"] == "domain"


def test_five_leads_can_come_from_one_article(add):
    page = "https://news.example.com/roundup"
    leads = [add(company_name=f"Foo {n}", website_url=f"foo{n}.ai", source_url=page)["lead"] for n in range(3)]
    assert len({lead["url"] for lead in leads}) == 3
    assert all(lead["added_details"]["source_url"] == page for lead in leads)
    # nothing public left to link to: still stored
    add(company_name="Zed", contact_email="jo@zed.ai", source_url=page)


def test_country_endings_are_not_taken_for_a_name():
    assert company_domain("https://www.foo.co.uk/") == company_domain("https://foo.co.uk") == "foo.co.uk"
    assert company_domain("https://app.co.uk") != company_domain("https://jobs.co.uk")
    assert company_domain("https://www.x.com/foo") is None


# ---------- merge ----------

def test_merge_fills_empty_fields_only_and_appends_notes_and_drafts(add):
    first = add(website_url="foo.ai", contact_email="jane@foo.ai", contact_name="Jane", notes="first", status="qualified",
                dm_drafts=[{"channel": "linkedin", "text": "Hi Jane"}])["lead"]
    sent = dict(website_url="foo.ai/other", contact_email="other@foo.ai", contact_name="Tom", contact_role="CEO", gap="No demo video",
                contact_social_url="https://x.com/foo", notes="second", status="lost", merge=True,
                dm_drafts=[{"channel": "linkedin", "text": "Hi Jane"}, {"channel": "x_dm", "text": "Hello"}])
    merged = add(**sent)
    lead = merged["lead"]
    assert (merged["outcome"], merged["matched_on"]) == ("merged", "domain")
    assert merged["merged_fields"] == ["contact_social_url", "contact_role", "gap", "dm_drafts", "notes"]
    for kept in ("id", "website_url", "contact_email", "status", "title"):
        assert lead[kept] == first[kept], kept
    details = lead["added_details"]
    assert (details["contact_name"], details["contact_role"], details["gap"]) == ("Jane", "CEO", "No demo video")
    assert details["dm_drafts"] == [{"channel": "linkedin", "text": "Hi Jane"}, {"channel": "x_dm", "text": "Hello"}]
    assert lead["notes"] == "first\n\nsecond"
    again = add(**sent)  # sent twice changes nothing more
    assert (again["outcome"], again["merged_fields"], again["lead"]["notes"]) == ("existing", [], "first\n\nsecond")


def test_without_merge_an_existing_lead_is_left_alone(add, queue_started):
    first = add(website_url="foo.ai")["lead"]
    second = add(website_url="foo.ai", notes="x", contact_email="a@foo.ai", research=True)
    assert second["lead"] == first and second["research_queued"] is False and queue_started == []


def test_two_companies_of_one_name_are_not_mixed(add):
    add(company_name="Mercury", website_url="mercury.com")
    other = add(company_name="Mercury", website_url="mercury-video.io", contact_email="jo@mercury-video.io", merge=True)
    assert (other["outcome"], other["matched_on"], other["lead"]["contact_email"]) == ("existing", "company_name", None)
    assert "different website" in other["warnings"][0]


def test_notes_never_grow_past_what_the_lead_page_can_save(add):
    add(website_url="foo.ai", notes="a" * (NOTES_MAX_LENGTH - 5))
    full = add(website_url="foo.ai", notes="b" * 50, merge=True)
    assert len(full["lead"]["notes"]) == NOTES_MAX_LENGTH - 5 and "Notes" in full["warnings"][0]


# ---------- score ----------

@pytest.mark.parametrize("lead", [
    {},
    {"signal_type": "funding", "signal_summary": "Raised $4M seed for its B2B SaaS in India", "signal_date": "2026-12-20",
     "contact_email": "jane@foo.ai", "gap": "No product video", "country": "India",
     "tags": ["paid_request", "needs film", "needs-web", "needs_software", "no_video", "hiring", "launch"]},
    {"signal_type": "press", "signal_summary": "Looking for a job, hire me", "signal_date": "2001-01-01"},
    {"company_name": "Google", "website_url": "google.com"},
])
def test_the_score_stays_between_0_and_100(add, lead):
    stored = add(**{"website_url": "foo.ai", **lead})["lead"]
    assert 0 <= stored["radar_score"] <= 100 and 0 <= stored["comfort_score"] <= 5
    merged = add(**{"website_url": "foo.ai", **lead, "notes": "again", "merge": True})["lead"]
    assert 0 <= merged["radar_score"] <= 100


def test_a_fresh_funded_lead_beats_a_bare_one_and_says_why(add):
    bare = add(company_name="Bare", website_url="bare.ai")["lead"]
    funded = add(website_url="foo.ai", signal_type="funding", signal_summary="closed a $4M seed round", tags=["Needs film"])["lead"]
    assert funded["radar_score"] > bare["radar_score"]
    assert f"{ADDED_NOTE}closed a $4M seed round" in funded["score_rationale"]
    assert {"Funding signal", "Needs film"} <= set(funded["score_rationale"]) and "needs_film" in funded["tech_stack"]
    assert funded["source"] == "Manual research" and len(funded["score_rationale"]) <= 8


# ---------- what is refused ----------

@pytest.mark.parametrize(("lead", "kind"), [
    ({}, "contact_missing"),
    ({"contact_email": "not an email"}, "invalid_email"),
    ({"website_url": "http://localhost:8000"}, "url_not_public"),
    ({"website_url": "javascript:alert(1)//x.com"}, None),
    ({"website_url": "foo.ai", "signal_type": "rumour"}, "literal_error"),
    ({"website_url": "foo.ai", "signal_date": "2999-01-01"}, "signal_date_ahead"),
    ({"website_url": "foo.ai", "send": True}, "extra_forbidden"),
    ({"website_url": "foo.ai", "company_name": " "}, "string_too_short"),
])
def test_bad_leads_are_refused(client, lead, kind):
    resp = client.post("/api/leads", json={"company_name": "Foo", **lead})
    assert resp.status_code == 422 and client.get("/leads/").json() == []
    if kind:
        assert resp.json()["detail"][0]["type"] == kind


def test_it_needs_the_same_key_as_the_rest(client, monkeypatch):
    monkeypatch.setattr(settings, "AUTH_REQUIRED", True)
    monkeypatch.setattr(settings, "API_WRITE_KEY", SecretStr("w" * 40))
    lead = {"company_name": "Foo", "website_url": "foo.ai"}
    assert client.post("/api/leads", json=lead).status_code == 401
    assert client.post("/api/leads/bulk", json={"leads": [lead]}).status_code == 401
    assert client.post("/api/leads", json=lead, headers={"X-API-Key": "w" * 40}).status_code == 200


# ---------- bulk ----------

def test_bulk_answers_in_order_and_one_bad_row_costs_only_itself(client, add):
    add(company_name="Old", website_url="old.ai")
    rows = [
        {"company_name": "A", "website_url": "a-site.ai"},
        {"company_name": "Nobody"},
        {"company_name": "Old again", "website_url": "www.old.ai"},
        {"company_name": "A twice", "website_url": "https://a-site.ai/x"},
        {"company_name": "Old again", "website_url": "old.ai", "notes": "hi", "merge": True},
        {"company_name": "B", "contact_email": "SECRET not an email"},
        {"company_name": "C", "website_url": "c-site.ai"},
    ]
    resp = client.post("/api/leads/bulk", json={"leads": rows})
    out = resp.json()
    assert [r["index"] for r in out] == list(range(7))
    assert [r["outcome"] for r in out] == ["created", "invalid", "existing", "existing", "merged", "invalid", "created"]
    assert [r["lead"] and r["lead"]["company_name"] for r in out] == ["A", None, "Old", "A", "Old", None, "C"]
    assert out[3]["lead"]["id"] == out[0]["lead"]["id"]
    assert "website_url" in out[1]["errors"][0] and "SECRET" not in resp.text


def test_bulk_takes_fifty_and_no_more(client):
    rows = [{"company_name": f"Co {n}", "website_url": f"co{n}.ai"} for n in range(51)]
    assert client.post("/api/leads/bulk", json={"leads": rows}).status_code == 422
    assert client.post("/api/leads/bulk", json={"leads": []}).status_code == 422
    out = client.post("/api/leads/bulk", json={"leads": rows[:50]}).json()
    assert [r["lead"]["company_name"] for r in out] == [r["company_name"] for r in rows[:50]]


# ---------- research, and nothing sent ----------

def test_research_is_queued_once_each_and_one_failure_does_not_stop_it(add, session_factory, queue_started):
    ids = [add(company_name=n, website_url=f"{n}-site.ai", research=True)["lead"]["id"] for n in ("a", "b", "c")]
    add(company_name="d", website_url="d-site.ai")
    assert len(queue_started) == 3
    seen = []

    async def research(db, lead):
        seen.append(lead.id)
        if lead.id == ids[1]:
            raise RuntimeError("site down")

    assert asyncio.run(drain_research(session_factory, research)) == 3 and seen == ids
    assert asyncio.run(drain_research(session_factory, research)) == 0


def test_an_article_is_never_read_as_the_companys_site(add, session_factory):
    from app.services.enrichment import _step_a_resolve_from_post

    lead_id = add(contact_email="jo@gmail.com", source_url="https://some-news-site.com/foo-raises")["lead"]["id"]

    async def site():
        async with session_factory() as db:
            lead = (await db.execute(select(Lead).where(Lead.id == lead_id))).scalar_one()
            return await _step_a_resolve_from_post(None, lead)

    assert asyncio.run(site()) is None


def test_a_lead_with_only_an_email_can_be_researched(add, session_factory, monkeypatch):
    from app.services import enrichment

    lead_id = add(contact_email="jo@gmail.com")["lead"]["id"]
    reached = []

    async def resolve(session, lead, excluded):
        reached.append(lead.id)
        raise RuntimeError("far enough")

    monkeypatch.setattr(enrichment, "_step_a_resolve_from_post", resolve)

    async def run():
        async with session_factory() as db:
            lead = (await db.execute(select(Lead).where(Lead.id == lead_id))).scalar_one()
            with pytest.raises(RuntimeError, match="far enough"):
                await enrichment.research_lead_website(lead)

    asyncio.run(run())
    assert reached == [lead_id]


def test_dm_drafts_stay_out_of_the_send_queue_and_a_giveaway_is_flagged(add, client, session_factory):
    told = add(website_url="foo.ai", dm_drafts=[{"channel": "linkedin", "text": "Saw you on Product Hunt"}])
    assert "how the lead was found" in told["warnings"][0]
    assert client.get("/outreach/due").json() == []

    async def logs():
        async with session_factory() as db:
            return (await db.execute(select(OutreachLog))).scalars().all()

    assert asyncio.run(logs()) == []


# ---------- Claude's tools ----------

def test_claude_adds_leads_through_the_same_rules(client, monkeypatch):
    monkeypatch.setattr(settings, "MCP_ACCESS_KEY", SecretStr("k" * 40))

    def rpc(method, params):
        return client.post("/mcp", json={"jsonrpc": "2.0", "id": 1, "method": method, "params": params},
                           headers={"Authorization": "Bearer " + "k" * 40}).json()["result"]

    def tool(name, **args):
        out = rpc("tools/call", {"name": name, "arguments": args})
        return out["isError"], out["content"][0]["text"]

    tools = {t["name"]: t for t in rpc("tools/list", {})["tools"]}
    for name in ("add_lead", "add_leads_bulk"):
        said = tools[name]["description"].lower()
        assert "you found yourself" in said and "nothing is sent" in said
        assert "domain, email, social link and name" in said
        assert tools[name]["annotations"]["destructiveHint"] is False

    failed, text = tool("add_lead", company_name="Foo", website_url="foo.ai", tags=["needs_film"], research=False,
                        dm_drafts=[{"channel": "x_dm", "text": "Hi"}])
    assert not failed and json.loads(text)["lead"]["added_details"]["dm_drafts"][0]["text"] == "Hi"
    failed, text = tool("add_leads_bulk", leads=[{"company_name": "Bar", "website_url": "bar.ai"}, {"company_name": "x"}, {"company_name": "Foo", "website_url": "www.foo.ai"}])
    rows = json.loads(text)
    assert not failed and [r["outcome"] for r in rows] == ["created", "invalid", "existing"] and rows[2]["matched_on"] == "domain"
    for bad in ({"company_name": "Foo"}, {"company_name": "Foo", "website_url": "foo.ai", "research": "yes"},
                {"company_name": "Foo", "website_url": "foo.ai", "tags": "film"}, {"company_name": "Foo", "send": True}):
        assert tool("add_lead", **bad)[0], bad
    assert tool("add_leads_bulk", leads=[])[0] and tool("add_leads_bulk", leads=["Foo"])[0]


def test_the_tool_offers_exactly_what_the_route_takes():
    from app.api.mcp import ADD_LEAD_FIELDS
    from app.schemas.lead import AddedLeadCreate

    assert set(ADD_LEAD_FIELDS) == set(AddedLeadCreate.model_fields)
