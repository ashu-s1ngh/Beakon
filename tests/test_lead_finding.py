"""2026-12-23: the new sources, one lead per company, grounded website search, and scans that do run when hosted."""
import asyncio
import importlib.util
import json
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest
import sqlalchemy as sa
from sqlalchemy.engine import make_url
from alembic.migration import MigrationContext
from alembic.operations import Operations
from apscheduler.schedulers.asyncio import AsyncIOScheduler

from app import main
from app.core.config import settings
from app.core.filters import host_matches_company, is_excluded_host, is_large_company, site_key
from app.db.models import Lead, ScanRun
from app.db.session import pool_options
from app.schemas.lead import LeadCreate
from app.services import automation, enrichment, pitch_rules
from app.services.contacts import works_elsewhere
from app.services.enrichment import _company_names, _extract_first_search_candidate
from app.services.leads import save_new_leads
from app.services.providers import RateLimitError, creative_jobs, get_provider, hackernews, list_sources
from app.services.providers.creative_jobs import CreativeJobsProvider, _job_lead
from app.services.providers.github_launches import GitHubLaunchesProvider
from app.services.providers.launches import parse_funding_title
from app.services.providers.links import first_company_url
from app.services.providers.yc import YCDirectoryProvider, recent_batches
from app.services.radar import AGENCY_MODE_PRESETS, blend_with_ai, search_plan
from app.services.scorer import needed_services

NOW = datetime.now(timezone.utc)


def lead_in(url, website=None, tags=(), title="Acme launches"):
    return LeadCreate(title=title, url=url, source="Show HN", website_url=website, tech_stack=list(tags))


@pytest.mark.parametrize(("title", "company"), [
    ("Acme raises $4M seed to automate invoices", "Acme"),
    ("Berlin-based startup Nordlicht secures \u20ac3.5 million for solar", "Nordlicht"),
    ("Exclusive: Fintech startup Kosh raises Rs 12 crore", "Kosh"),
    ("Sweden\u2019s Einride secures over \u20ac18.7 million in financing", "Einride"),
    ("Ice Cream Brand HOCCO Bags \u20b9400 Cr To Expand Pan-India", "HOCCO"),
    ("Exclusive: Rio Innobev set to raise Rs 41 Cr at 2X valuation jump", "Rio Innobev"),
    ("[Update] Exclusive: Traya Raises \u20b9400 Cr From Verlinvest", "Traya"),
    ("Deeptech\u2019s Gravity Check, Traya Nets \u20b9400 Cr & More", None),
    ("Why most founders get pricing wrong", None),
    ("Summit Ventures closes $400M fund", None),
    ("Giant raises $900M at a $10B valuation", None),
    ("YC Winter 2027 applications are open", None),
])
def test_only_headlines_of_one_company_raising_become_leads(title, company):
    parsed = parse_funding_title(title)
    assert (parsed[0] if parsed else None) == company


def test_one_company_is_stored_once_unless_it_asks_for_paid_work(session_factory):
    async def scenario():
        async with session_factory() as db:
            first = await save_new_leads(db, [
                lead_in("https://news.ycombinator.com/item?id=1", "https://acme.io"),
                lead_in("https://www.producthunt.com/posts/acme", "https://www.acme.io/launch"),
            ])
            again = await save_new_leads(db, [lead_in("https://github.com/acme/acme", "https://acme.io")])
            asking = await save_new_leads(db, [
                lead_in("https://news.ycombinator.com/item?id=9", "https://acme.io", ["paid_request"]),
            ])
            none = await save_new_leads(db, [lead_in(f"https://news.ycombinator.com/item?id=2{i}") for i in range(2)])
            return len(first), len(again), len(asking), len(none)

    assert asyncio.run(scenario()) == (1, 0, 1, 2)


def test_hosts():
    assert is_excluded_host("docs.github.com") and not is_excluded_host("notgithub.com")
    assert site_key("https://www.acme.io/x?y=1") == "acme.io" and site_key("https://acme.github.io") is None
    assert host_matches_company("getacme.com", "Acme") and host_matches_company("www.acme.ai", "Acme AI")
    assert not host_matches_company("www.trekbikes.com", "Bicycle")
    assert is_large_company("https://openai.com/x") and not is_large_company("https://acme.com")
    assert first_company_url('<p>See https:&#x2F;&#x2F;acme.io&#x2F;demo</p>') == "https://acme.io/demo"


def test_a_search_result_must_carry_the_companys_name():
    lead = Lead(title="Show HN: Bicycle \u2013 a fast build tool", url="https://news.ycombinator.com/item?id=1", author="jo")
    assert _company_names(lead) == ["Bicycle"]
    results = "[Trek](https://www.trekbikes.com/) [Bicycle](https://bicycle.dev/docs)"
    assert _extract_first_search_candidate(results, ["Bicycle"]) == "https://bicycle.dev"
    assert _extract_first_search_candidate("[Trek](https://www.trekbikes.com/)", ["Bicycle"]) is None


def test_a_guessed_site_must_say_what_the_lead_says(monkeypatch):
    pages = {
        "https://nootie.com": b"<title>nootie.com is for sale</title>",
        "https://nootie.in": b"<title>Nootie</title><p>Shampoo and grooming for dogs and cats</p>",
    }

    async def fake_fetch(session, url, **kwargs):
        return pages.get(url)

    monkeypatch.setattr(enrichment, "fetch_with_safe_redirects", fake_fetch)
    lead = Lead(title="Nootie raises Rs 11 Cr", url="https://entrackr.com/a", company_name="Nootie",
                raw_context="The brand sells grooming products and shampoo for pets.")
    assert asyncio.run(enrichment._guess_sites(None, lead)) == ["https://nootie.in"]
    lead.raw_context = "Quarterly satellite telemetry"
    assert asyncio.run(enrichment._guess_sites(None, lead)) == []


def test_a_namesake_found_by_search_is_refused(monkeypatch):
    page = b"<title>Cherrypick</title><p>Magic Playwall and decor for kids</p>"

    async def fake_fetch(session, url, **kwargs):
        return page

    async def fake_search(session, lead):
        return "https://cherrypick.com"

    monkeypatch.setattr(enrichment, "fetch_with_safe_redirects", fake_fetch)
    monkeypatch.setattr(enrichment, "_step_c_search_company_web", fake_search)
    lead = Lead(title="Cherrypick", url="https://www.producthunt.com/products/cherrypick-2", company_name="Cherrypick",
                raw_context="Pick interface variations your design agent draws")
    assert asyncio.run(enrichment._search_sites(None, lead)) == []
    page = b"<title>Cherrypick</title><p>Interface variations from a design agent</p>"
    assert asyncio.run(enrichment._search_sites(None, lead)) == ["https://cherrypick.com"]


def test_someone_elses_github_is_not_the_companys():
    lead = Lead(title="Consus", url="https://news.ycombinator.com/item?id=1", company_name="Consus", author="ericm")

    def own(handle):
        return enrichment._is_own_github({"platform": "github", "url": f"https://github.com/{handle}"}, lead, "gateway.consus.io", [])

    assert own("consus-io") and own("ericm") and not own("pacocoursey")


def test_postgres_connections_are_checked_before_use():
    assert pool_options(make_url("postgresql+asyncpg://h/d"))["pool_pre_ping"] is True
    assert pool_options(make_url("sqlite+aiosqlite://")) == {}


def test_research_that_read_no_site_is_tried_again(monkeypatch):
    lead = Lead(title="Nootie", url="https://entrackr.com/a", enrichment_json='{"pages_checked": [], "people": []}')

    class Tried(Exception):
        pass

    def no_session(**kwargs):
        raise Tried

    monkeypatch.setattr(enrichment, "public_session", no_session)
    with pytest.raises(Tried):
        asyncio.run(enrichment.research_lead_website(lead))
    lead.enrichment_json = '{"pages_checked": ["https://nootie.in"], "company_match": "same"}'
    assert asyncio.run(enrichment.research_lead_website(lead))["cached"] is True


def test_section_addresses_lead_to_the_main_site():
    assert enrichment._normalize_root("https://careers.acme.io/jobs/1") == "https://acme.io"
    assert enrichment._normalize_root("https://www.acme.io/x") == "https://www.acme.io"
    assert enrichment._normalize_root("https://app.co.uk/x") == "https://app.co.uk"


def test_paid_work_on_hn_is_told_from_jobs_and_closed_posts():
    assert hackernews._is_paid_request("SEEKING FREELANCER | Remote | Landing page")
    assert hackernews._is_paid_request("Acme | Webflow designer | REMOTE | Contract")
    assert not hackernews._is_paid_request("Acme | Webflow designer | REMOTE | Full-time")
    assert not hackernews._is_paid_request("Acme | Webflow designer | Full-time (Contractor)")
    assert not hackernews._is_paid_request("APPLICATIONS CLOSED Acme | Webflow designer | Contract")


def test_a_paid_request_is_not_buried_by_the_ai_check():
    low = dict(buyer=False, ai_score=15, icp_fit=2)
    assert blend_with_ai(90, **low) == 25
    assert blend_with_ai(90, **low, paid_request=True) == 70
    assert blend_with_ai(20, **low, paid_request=True) == 20  # a job seeker's post stays low


def test_the_plain_paid_request_pitch_offers_the_work_and_keeps_the_source_private():
    email, dm = pitch_rules.paid_request_pitch("Hugh", "garden3d", ["paid_request", "needs_film"])
    assert "video and motion" in email and not pitch_rules.reveals_source(email) and not pitch_rules.reveals_source(dm)
    assert pitch_rules.paid_request_pitch("Hugh", "garden3d", ["needs_film"]) is None


@pytest.mark.parametrize("role,elsewhere", [
    ("CEO, Rewardful", True), ("Co-founder, CEO \u00b7 Siftly", True), ("Founder at Visibly", True),
    ("CEO", False), ("Co-founder, CTO", False), ("CEO, Petrichor", False), ("VP of Sales, Europe", False), (None, False),
])
def test_a_quoted_customer_is_not_the_companys_founder(role, elsewhere):
    assert works_elsewhere(role, "Petrichor", "trypetrichor.com") is elsewhere


def test_a_funding_article_is_not_the_companys_website():
    lead = Lead(source="VC Funding", title="Nootie raises Rs 11 Cr", company_name="Nootie", raw_context="",
                url="https://entrackr.com/snippets/nootie-raises", website_url="https://entrackr.com")
    assert asyncio.run(enrichment._step_a_resolve_from_post(None, lead)) is None


def test_services_asked_for():
    assert "needs_film" in needed_services("Need a video editor for a launch film")
    assert "needs_web" in needed_services("Looking for someone to build a landing page")
    assert "needs_software" in needed_services("WhatsApp automation for our clinic")
    assert not needed_services("Night nurse in Ohio")


def test_every_scan_varies_and_one_list_sources_are_asked_once():
    words = ["saas", "ai tools", "devtools"]
    rounds = [search_plan("show_hn", words, turn=t) for t in range(5)]
    assert all(r[:3] == words for r in rounds) and len({r[3] for r in rounds}) == 5
    assert search_plan("reddit", words) == ["saas,ai tools,devtools"]
    for source in AGENCY_MODE_PRESETS["full_service"]["enabled_sources"]:
        assert source in list_sources() and get_provider(source).source_name and search_plan(source, words)


def test_yc_companies():
    assert recent_batches(datetime(2026, 12, 23, tzinfo=timezone.utc), 5) == [
        "fall-2026", "summer-2026", "spring-2026", "winter-2026", "fall-2025"]
    company = {"name": "Acme", "website": "http://acme.io", "slug": "acme", "team_size": 3, "status": "Active",
               "batch": "Fall 2026", "one_liner": "Invoices, done", "launched_at": int(NOW.timestamp()) - 9999}
    lead = YCDirectoryProvider._lead(company)
    assert lead.website_url == "https://acme.io" and lead.company_name == "Acme" and "funded" in lead.tech_stack
    assert YCDirectoryProvider._lead({**company, "team_size": 400}) is None
    assert YCDirectoryProvider._lead({**company, "website": ""}) is None


def test_github_launches_keep_products_of_teams_only():
    repo = {"name": "acme", "description": "Invoices", "html_url": "https://github.com/acmehq/acme", "homepage": "https://acme.io/docs",
            "owner": {"type": "Organization", "login": "acmehq"}, "created_at": "2026-12-01T00:00:00Z"}
    assert GitHubLaunchesProvider._lead(repo).website_url == "https://acme.io"
    assert GitHubLaunchesProvider._lead({**repo, "homepage": "https://acme.github.io"}) is None
    assert GitHubLaunchesProvider._lead({**repo, "owner": {"type": "User", "login": "jo"}}) is None


def test_job_posts():
    job = {"company": "Acme", "url": "https://remotive.com/jobs/1", "text": "<p>Cut our ads.</p>", "published": NOW}
    paid = _job_lead(title="Video Editor", kind="freelance", **job)
    assert {"paid_request", "needs_film"} <= set(paid.tech_stack)
    assert "paid_request" not in _job_lead(title="Video Editor", kind="full time", **job).tech_stack
    assert _job_lead(title="Staff Accountant", kind="contract", **job) is None
    assert _job_lead(title="Video Editor", kind="contract", **{**job, "published": NOW - timedelta(days=90)}) is None


def test_one_dead_job_board_does_not_hide_the_others(monkeypatch):
    async def fake_fetch(session, url, **kwargs):
        if "remotive" in url:
            return json.dumps({"jobs": [{"title": "Motion Designer", "company_name": "Acme", "job_type": "contract",
                                         "url": "https://remotive.com/jobs/1", "description": "x"}]}).encode()
        raise RateLimitError("limit")

    monkeypatch.setattr(creative_jobs, "fetch_with_safe_redirects", fake_fetch)
    assert [x.company_name for x in asyncio.run(CreativeJobsProvider().fetch_leads("all"))] == ["Acme"]


def test_a_limit_part_way_keeps_the_leads_already_found(client, monkeypatch):
    asked = []

    class Fake:
        async def fetch_leads(self, keyword):
            asked.append(keyword)
            if len(asked) == 2:
                raise RateLimitError("limit")
            return [lead_in("https://news.ycombinator.com/item?id=77")]

    monkeypatch.setattr("app.api.leads.get_provider", lambda source: Fake())
    answer = client.post("/leads/sync?source=show_hn&keyword=radar")
    assert answer.status_code == 200 and len(answer.json()) == 1 and len(asked) == 2
    lead_id = answer.json()[0]["id"]
    assert client.get(f"/leads/{lead_id}").json()["id"] == lead_id
    assert client.get("/leads/999999").status_code == 404


# --- hosted on a free plan --------------------------------------------------------------------------------------

def test_hosted_jobs_are_added_only_on_a_host(monkeypatch):
    scheduler = AsyncIOScheduler(timezone="UTC")
    main.add_hosted_jobs(scheduler)
    assert scheduler.get_jobs() == []
    monkeypatch.setattr(settings, "RENDER_EXTERNAL_URL", "https://leads.example.com")
    main.add_hosted_jobs(scheduler)
    assert {job.id for job in scheduler.get_jobs()} == {"catch_up_scan", "resume_research", "resume_shortlist"}  # nothing that keeps a free host awake


@pytest.mark.parametrize(("minutes_ago", "scans"), [(None, 1), (180, 1), (10, 0)])
def test_catch_up_scan_runs_only_when_none_ran_lately(session_factory, monkeypatch, minutes_ago, scans):
    ran = []

    async def fake_scan():
        ran.append(1)

    async def scenario():
        if minutes_ago is not None:
            async with session_factory() as db:
                db.add(ScanRun(source="show_hn", keyword="saas", status="success", started_at=NOW - timedelta(minutes=minutes_ago)))
                await db.commit()
        await automation.catch_up_scan(timedelta(minutes=60))

    monkeypatch.setattr(automation, "session_factory", session_factory)
    monkeypatch.setattr(automation, "auto_sync_github_gigs", fake_scan)
    asyncio.run(scenario())
    assert len(ran) == scans


def test_migration_moves_saved_settings_and_back(monkeypatch):
    path = next((Path(__file__).resolve().parents[1] / "alembic" / "versions").glob("q8f9a0b1c2d3*.py"))
    spec = importlib.util.spec_from_file_location("full_service_migration", path)
    migration = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(migration)
    engine = sa.create_engine("sqlite://")
    with engine.begin() as conn:
        conn.execute(sa.text("CREATE TABLE radar_configs (id INTEGER PRIMARY KEY, agency_mode VARCHAR, enabled_sources JSON)"))
        conn.execute(migration.configs.insert().values(id=1, agency_mode="video_creative", enabled_sources=["show_hn", "github"]))
        monkeypatch.setattr(migration, "op", Operations(MigrationContext.configure(conn)))
        monkeypatch.setattr(migration, "context", type("C", (), {"is_offline_mode": staticmethod(lambda: False)}))
        migration.upgrade()
        row = conn.execute(sa.select(migration.configs)).one()
        assert row.agency_mode == "full_service" and "github" not in row.enabled_sources
        assert {"show_hn", "creative_jobs", "hn_freelance"} <= set(row.enabled_sources)
        migration.downgrade()
        row = conn.execute(sa.select(migration.configs)).one()
        assert row.agency_mode == "video_creative" and "creative_jobs" not in row.enabled_sources


@pytest.mark.parametrize(("first", "second", "stored"), [
    ("https://www.foo.ai/", "https://foo.ai/launch", 1),
    ("https://foo.ai/", "https://app.foo.ai/", 1),
    ("https://www.foo.co.uk/", "https://foo.co.uk/", 1),
    ("https://app.co.uk/", "https://jobs.co.uk/", 2),
])
def test_scans_store_a_company_with_a_short_name_once(session_factory, first, second, stored):
    async def scenario():
        count = 0
        for n, site in enumerate((first, second)):
            async with session_factory() as db:
                count += len(await save_new_leads(db, [lead_in(f"https://news.ycombinator.com/item?id={n}", website=site)]))
        return count

    assert asyncio.run(scenario()) == stored


def test_a_story_about_a_net_loss_is_no_raise():
    assert parse_funding_title("Sarvam\u2019s FY26 Net Loss Widens To \u20b9366 Cr As GPU Costs Surge") is None
    assert parse_funding_title("Metafin Nets \u20b9150 Cr From Lightrock To Expand Rural Solar Financing")[0] == "Metafin"


def test_one_round_in_two_news_sites_is_one_lead(session_factory):
    def news(n, company, source="VC Funding", tags=("vc_funding", "funded")):
        return LeadCreate(title=f"{company} raises", url=f"https://news.example.org/{n}", source=source, tech_stack=list(tags), company_name=company)

    async def run():
        async with session_factory() as db:
            counts = [len(await save_new_leads(db, [news(1, "Hocco"), news(2, "HOCCO"), news(3, "Zouk")]))]
            counts.append(len(await save_new_leads(db, [news(4, "Zouk"), news(5, "Traya"), news(6, "Zouk", "Product Hunt", ("launch",))])))
            for row in (await db.execute(sa.select(Lead))).scalars():
                row.created_at -= timedelta(days=61)
            await db.commit()
            counts.append(len(await save_new_leads(db, [news(7, "Zouk")])))
            return counts

    assert asyncio.run(run()) == [2, 2, 1]
