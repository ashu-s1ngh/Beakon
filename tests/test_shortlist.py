"""The daily shortlist: what "ready to pitch" asks of a lead, and the research Beakon does by itself to get there."""

import asyncio
from datetime import datetime, timedelta, timezone
import json

import pytest
from pydantic import SecretStr
from sqlalchemy import select

from app.core.config import settings
from app.db.models import Lead, OutreachLog, SuppressedEmail
from app.services import automation, shortlist
from app.services.company_match import SiteMatch
from app.services.enrichment import DossierAudit, check_site, research_lead_website
from app.services.pitch_rules import paid_request_pitch, safe_fallback_dm, safe_fallback_pitch

NOW = datetime.now(timezone.utc)
PITCH = "Hi Maya,\n\nFernhill plans bike deliveries, and that is easier to get once you see one route fill up. Want a rough cut?"


def dossier(**changes) -> dict:
    return {
        "website_url": "https://fernhill.com", "site_check": "ok", "company_match": "same", "ai_answered": True, "founder_name": "Maya Lind",
        "people": [{"name": "Maya Lind", "role": "Co-founder", "email": "maya@fernhill.com", "email_status": "found",
                    "linkedin": "https://www.linkedin.com/in/maya-lind", "x": None, "profile_page": "https://fernhill.com/team"}],
        "contact_email": "maya@fernhill.com", "mx_verified": True, "mx_domain": "fernhill.com",
        "contact_emails": [{"email": "maya@fernhill.com", "source": "mailto", "category": "personal", "page": "https://fernhill.com/contact"}],
        "company_summary": "Fernhill plans city deliveries by bike.", "outreach_pitch": PITCH, "outreach_dm": PITCH, **changes,
    }


def lead(n: int = 1, *, found=None, **changes) -> Lead:
    values = {
        "title": "Fernhill raises $4M", "url": f"https://news.example.org/{n}", "source": "VC Funding", "company_name": "Fernhill",
        "tech_stack": ["vc_funding", "funded"], "radar_score": 80, "status": "new", "website_url": "https://fernhill.com",
        "triaged_at": NOW, "created_at": NOW, "published_at": NOW - timedelta(days=2), "email_source": "mailto",
        "enrichment_json": json.dumps(found) if found else None, **changes,
    }
    return Lead(**values)


def test_a_ready_lead_shows_its_reason_its_contact_with_proof_and_its_pitch():
    pick = shortlist.judge(lead(found=dossier()), NOW)
    assert (pick.reason.kind, pick.reason.signal) == ("funding", "Fernhill raises $4M")
    assert (pick.contact.value, pick.contact.name, pick.contact.role) == ("maya@fernhill.com", "Maya Lind", "Co-founder")
    assert pick.contact.proof_url == "https://fernhill.com/contact"
    assert pick.pitch == PITCH


NOBODY = {"people": [], "founder_name": None}


@pytest.mark.parametrize(("changes", "missing"), [
    ({"site_check": "for_sale"}, "site"),
    ({"site_check": "unsure"}, "site"),
    ({"site_check": "unread"}, "site"),
    ({"company_match": "different"}, "company"),
    ({"company_match": "unclear"}, "company"),
    ({"company_match": "unanswered"}, "company"),
    ({"company_match": None}, "site"),  # read before sites were matched with their company
    ({**NOBODY, "contact_emails": [{"email": "service@atom.com", "source": "mailto", "page": "https://fernhill.com"}], "mx_domain": "atom.com"}, "contact"),
    ({**NOBODY, "contact_emails": [{"email": "maya@fernhill.com", "source": "mailto"}]}, "contact"),  # no page to show for it
    ({**NOBODY, "contact_emails": [{"email": "privacy@fernhill.com", "source": "mailto", "page": "https://fernhill.com"}]}, "contact"),
    ({**NOBODY, "contact_emails": [{"email": "uaecustomercare@fernhill.com", "source": "mailto", "page": "https://fernhill.com"}]}, "contact"),
    ({**NOBODY, "mx_verified": False}, "contact"),
    ({**NOBODY, "mx_domain": "other.com"}, "contact"),
    ({"outreach_pitch": safe_fallback_pitch("Maya", "Fernhill", "a video")}, "pitch"),
    ({"outreach_pitch": paid_request_pitch("Maya", "Fernhill", ["paid_request", "needs_film"])[0]}, "pitch"),
    ({"outreach_pitch": PITCH.replace("Maya", "Robert")}, "pitch"),  # nobody research found
    ({"outreach_pitch": PITCH.replace("Maya", "[Name]")}, "pitch"),
    ({"outreach_pitch": PITCH + " Congrats on the seed round."}, "pitch"),
    ({"outreach_pitch": "Hi Maya, we make short films for all kinds of teams. Want one?"}, "pitch"),
])
def test_a_lead_that_misses_something_is_not_ready(changes, missing):
    assert shortlist.judge(lead(found=dossier(**changes)), NOW) == missing


def test_a_founders_own_profile_stands_in_for_a_missing_address():
    found = dossier(contact_emails=[], contact_email=None)
    pick = shortlist.judge(lead(found=found), NOW)
    assert (pick.contact.kind, pick.contact.proof_url) == ("linkedin", "https://fernhill.com/team")
    found["outreach_dm"] = safe_fallback_dm("Maya", "Fernhill", "a video")
    assert shortlist.judge(lead(found=found), NOW) == "pitch"
    found["people"][0]["role"] = "Office manager"
    assert shortlist.judge(lead(found=found), NOW) == "contact"


def test_a_blocked_or_suppressed_address_is_no_contact():
    alone = dossier(**NOBODY, outreach_pitch=PITCH.replace("Maya", "there"))
    assert isinstance(shortlist.judge(lead(found=alone), NOW), shortlist.Pick)
    assert shortlist.judge(lead(found=alone), NOW, frozenset({"maya@fernhill.com"})) == "contact"
    assert shortlist.judge(lead(found=alone, email_status="invalid", email_checked_for="maya@fernhill.com"), NOW) == "contact"


@pytest.mark.parametrize(("tags", "days", "kind"), [
    (["launch"], 5, "launch"), (["launch"], 31, None), (["vc_funding"], 60, "funding"), (["funded"], 91, None),
    (["paid_request", "hiring"], 3, "asking"), (["hiring"], 25, "hiring"), (["saas"], 1, None),
])
def test_a_reason_has_an_age_limit(tags, days, kind):
    reason = shortlist.reason_now(lead(tech_stack=tags, published_at=NOW - timedelta(days=days)), NOW)
    assert (reason.kind if reason else None) == kind


# --- the page at the company's address --------------------------------------------------------------------------

@pytest.mark.parametrize(("answered", "page", "verdict"), [
    ("https://metafin.ai", "<h1>Metafin</h1> Solar loans <a href='mailto:hi@metafin.ai'>", "ok"),
    ("https://metafin.ai", "<h1>Metafin.ai</h1> Buy this domain", "for_sale"),
    ("https://metafin.ai", "Metafin.ai is for sale", "for_sale"),
    ("https://metafin.ai", '<h1>Metafin.ai</h1><a href="mailto:service@atom.com">Contact</a>', "for_sale"),
    ("https://www.atom.com/name/Metafin", "Metafin", "for_sale"),
    ("https://www.bigbank.com", "Loans for everyone", "moved"),
    ("https://metafin.com", "Solar loans", "ok"),
])
def test_check_site(answered, page, verdict):
    assert check_site("https://metafin.ai", answered, page, lead(company_name="Metafin")) == verdict


def test_check_site_is_unsure_when_nothing_says_the_name():
    assert check_site("https://try-solar.io", "https://try-solar.io", "Loans", lead(company_name="Metafin")) == "unsure"


def serve(monkeypatch, pages: dict[str, str], audit: DossierAudit | None = None):
    async def fetch(session, url, *, trace=None, **kwargs):
        if "dns" in url:
            return json.dumps({"Status": 0, "Answer": [{"type": 15, "data": "10 mx.example.org."}]}).encode()
        page = pages.get(url)
        if page is not None and trace is not None:
            trace.append(url)
        return page.encode() if page is not None else None

    async def answer(**kwargs):
        if kwargs["schema"] is SiteMatch:
            return SiteMatch(lead_makes="x", page_makes="x", agrees="z", only_for="none", verdict="same")
        return audit

    monkeypatch.setattr("app.services.enrichment.fetch_with_safe_redirects", fetch)
    monkeypatch.setattr("app.services.enrichment.generate_structured_json", answer)


def test_research_takes_nothing_from_a_page_that_sells_the_domain(monkeypatch):
    serve(monkeypatch, {"https://metafin.ai": '<h1>Metafin.ai</h1><a href="mailto:service@atom.com">x</a><a href="https://www.linkedin.com/company/atomdotcom">y</a>'})
    stored = lead(company_name="Metafin", title="Metafin raises Rs 150 Cr", website_url="https://metafin.ai", contact_email="service@atom.com")
    result = asyncio.run(research_lead_website(stored))
    assert result["site_check"] == "for_sale" and result["website_url"] is None
    assert result["contact_email"] is None and result["contact_emails"] == [] and result["socials"] == []


def test_research_finds_the_real_site_behind_a_domain_that_is_for_sale(monkeypatch):
    serve(monkeypatch, {
        "https://metafin.ai": "Metafin.ai is for sale",
        "https://metafin.in": '<h1>Metafin</h1> solar loans for rural homes <a href="mailto:hello@metafin.in">Write</a>',
    })
    stored = lead(company_name="Metafin", title="Metafin offers solar loans for rural homes", website_url="https://metafin.ai")
    result = asyncio.run(research_lead_website(stored))
    assert (result["site_check"], result["website_url"]) == ("ok", "https://metafin.in")
    assert result["contact_emails"][0]["page"] == "https://metafin.in"


def test_an_address_from_the_companys_own_post_outlives_a_wrong_site(monkeypatch):
    serve(monkeypatch, {"https://metafin.ai": "Metafin.ai is for sale"})
    stored = lead(company_name="Metafin", website_url="https://metafin.ai", contact_email="jo@metafin.in", raw_context="Write to jo@metafin.in")
    assert asyncio.run(research_lead_website(stored))["contact_email"] == "jo@metafin.in"


def test_researched_from_end_to_end_a_lead_becomes_ready(monkeypatch):
    serve(monkeypatch, {
        "https://fernhill.com": '<h1>Fernhill</h1> bike deliveries <a href="/team">Team</a>',
        "https://fernhill.com/team": '<p>Maya Lind, Co-founder</p><a href="mailto:maya@fernhill.com">Mail</a><a href="https://www.linkedin.com/in/maya-lind">in</a>',
    }, DossierAudit(company_summary="Bike deliveries.", detected_gaps=[], outreach_pitch=PITCH, dm_pitch=PITCH))
    stored = lead(raw_context="Fernhill plans city deliveries by cargo bike.")
    result = asyncio.run(research_lead_website(stored))
    stored.enrichment_json = json.dumps(result)
    pick = shortlist.judge(stored, NOW)
    assert isinstance(pick, shortlist.Pick), pick
    assert (pick.contact.value, pick.contact.proof_url) == ("maya@fernhill.com", "https://fernhill.com/team")


# --- the round of research --------------------------------------------------------------------------------------

@pytest.fixture
def ai(monkeypatch):
    monkeypatch.setattr(settings, "GEMINI_API_KEY", SecretStr("test"))


def run_round(session_factory, leads, found=lambda item: dossier(), extra=()):
    """Stores the leads, runs one round with a made-up researcher; returns the companies researched, in order."""
    order = []

    async def research(db, item):
        order.append(item.company_name)
        answer = found(item)
        if isinstance(answer, Exception):
            raise answer
        item.enrichment_json = json.dumps(answer)
        await db.commit()

    async def scenario():
        async with session_factory() as db:
            db.add_all([*leads, *extra])
            await db.commit()
        await shortlist.fill_shortlist(session_factory, research)

    asyncio.run(scenario())
    return order


def company(n: int, **changes) -> Lead:
    return lead(n, company_name=f"Co{n}", website_url=f"https://co{n}.com", **changes)


def own(item) -> dict:
    return dossier(website_url=item.website_url, contact_emails=[], outreach_dm=f"Hi Maya, {item.company_name} would film well.")


def test_the_round_takes_the_best_leads_and_stops_at_five(session_factory, ai):
    leads = [company(n, radar_score=60 + n, source=f"S{n}") for n in range(1, 9)]
    assert run_round(session_factory, leads, own) == ["Co8", "Co7", "Co6", "Co5", "Co4"]


def test_a_full_list_is_still_improved_by_a_better_lead(session_factory, ai):
    ready = [company(n, radar_score=70, found=own(company(n))) for n in range(1, 6)]
    assert run_round(session_factory, [*ready, company(8, radar_score=90), company(9, radar_score=65)], own) == ["Co8"]


def test_only_beakons_own_open_fresh_leads_are_researched(session_factory, ai):
    leads = [
        company(1), company(2, status="contacted"), company(3, added_details={"gap": "x"}), company(4, triaged_at=None),
        company(5, radar_score=59), company(6, created_at=NOW - timedelta(days=15)), company(7, tech_stack=["saas"]),
        company(8),
    ]
    leads[7].id = 800
    sent = OutreachLog(lead_id=800, subject="s", body="b", status="sent")
    assert run_round(session_factory, leads, lambda item: dossier(site_check="unsure"), [sent]) == ["Co1"]


def test_one_source_with_many_leads_leaves_room_for_the_others(session_factory, ai):
    leads = [company(n, radar_score=80, source="YC Directory") for n in range(1, 9)] + [company(20, radar_score=74, source="Show HN")]
    assert "Co20" in run_round(session_factory, leads, own)[:5]


def test_the_days_allowance_holds_over_a_restart(session_factory, ai, monkeypatch):
    monkeypatch.setattr(settings, "SHORTLIST_DAILY_RESEARCH", 3)
    fails = lambda item: dossier(site_check="unsure")  # noqa: E731
    assert len(run_round(session_factory, [company(n) for n in range(1, 7)], fails)) == 3
    assert run_round(session_factory, [], fails) == []


def test_a_failing_lead_is_passed_over_and_not_repeated(session_factory, ai):
    fails = lambda item: RuntimeError("down")  # noqa: E731
    assert len(run_round(session_factory, [company(1), company(2)], fails)) == 2
    assert run_round(session_factory, [], fails) == []


def test_the_round_stops_when_no_model_answers_and_needs_a_key(session_factory, monkeypatch):
    silent = lambda item: dossier(ai_answered=False, site_check="unsure")  # noqa: E731
    monkeypatch.setattr(settings, "GEMINI_API_KEY", SecretStr(""))
    monkeypatch.setattr(settings, "GROQ_API_KEY", SecretStr(""))
    assert run_round(session_factory, [company(n) for n in range(1, 7)], silent) == []
    monkeypatch.setattr(settings, "GROQ_API_KEY", SecretStr("test"))
    assert len(run_round(session_factory, [], silent)) == 2


def test_retries_wait():
    old = company(1, found=dossier(ai_answered=False), shortlist_checked_at=NOW - timedelta(hours=7))
    assert shortlist._due(old, NOW)
    old.shortlist_checked_at = NOW - timedelta(hours=5)
    assert not shortlist._due(old, NOW)
    unread = company(1, found=dossier(site_check="unread"), shortlist_checked_at=NOW - timedelta(days=4))
    assert shortlist._due(unread, NOW)
    for match, due in ((None, True), ("unanswered", True), ("unclear", False), ("different", False)):
        assert shortlist._due(company(1, found=dossier(company_match=match), shortlist_checked_at=NOW - timedelta(hours=7)), NOW) is due
    unread.enrichment_json = json.dumps(dossier(site_check="for_sale"))
    assert not shortlist._due(unread, NOW)


def test_the_list_over_the_api(client, session_factory):
    async def store():
        async with session_factory() as db:
            db.add_all([
                lead(1, found=dossier(), shortlist_checked_at=NOW), lead(2, found=dossier(), radar_score=70),  # the same company
                company(3, found=dossier(site_check="for_sale"), shortlist_checked_at=NOW), company(4),
                company(5, found=dossier(**NOBODY, website_url="https://co5.com", contact_email="no@fernhill.com",
                                         contact_emails=[{"email": "no@fernhill.com", "source": "mailto", "page": "https://co5.com"}])),
                SuppressedEmail(email="No@fernhill.com"),
            ])
            await db.commit()

    asyncio.run(store())
    body = client.get("/api/leads/shortlist").json()
    assert [item["company_name"] for item in body["leads"]] == ["Fernhill"]
    item = body["leads"][0]
    assert item["contact"]["proof_url"] == "https://fernhill.com/contact" and item["pitch"] == PITCH
    assert (body["checked_today"], body["waiting"], body["missed"]) == (2, 1, {"site": 1})


def test_research_clears_a_wrong_site_but_not_one_somebody_gave(client, session_factory, monkeypatch):
    serve(monkeypatch, {"https://metafin.ai": "Metafin.ai is for sale"})

    async def store():
        async with session_factory() as db:
            db.add_all([lead(n, company_name="Metafin", website_url="https://metafin.ai", contact_email="service@atom.com", added_details=d)
                        for n, d in ((1, None), (2, {"gap": "x"}))])
            await db.commit()

    async def read():
        async with session_factory() as db:
            return [(r.website_url, r.contact_email) for r in (await db.execute(select(Lead).order_by(Lead.id))).scalars()]

    asyncio.run(store())
    for n in (1, 2):
        assert client.post(f"/leads/{n}/research").status_code == 200
    assert asyncio.run(read()) == [(None, None), ("https://metafin.ai", "service@atom.com")]


def test_a_scan_starts_the_shortlist(client, monkeypatch):
    started = []

    async def start():
        started.append(True)

    class Quiet:
        async def fetch_leads(self, keyword):
            return []

    monkeypatch.setattr(automation, "after_scan", start)
    monkeypatch.setattr("app.api.leads.get_provider", lambda source: Quiet())
    monkeypatch.setattr("app.services.automation.GitHubProvider", Quiet)
    assert client.post("/leads/sync?source=show_hn&keyword=ai").status_code == 200
    asyncio.run(automation.auto_sync_github_gigs())
    assert len(started) == 2


def test_the_page_asks_the_address_the_server_answers(client):
    from tests.test_dashboard import JS

    assert "`${API_BASE}/api/leads/shortlist`" in JS
    assert client.get("/api/leads/shortlist").json()["leads"] == []
