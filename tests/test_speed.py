"""What makes the dashboard quick: one light answer with every lead, packed answers, files the browser may keep, sources
read side by side, and AI models that just failed asked last."""

import asyncio
from datetime import datetime, timedelta, timezone
from pathlib import Path
import re

import pytest
from pydantic import BaseModel
from sqlalchemy import select

from app.core.asset_cache import ASK_AGAIN, DASHBOARD_DIR, KEEP, VERSIONS, cache_rule, file_version
from app.core.config import settings
from app.db.models import Lead, RadarConfig
from app.schemas.lead import LeadCreate
from app.services import automation, llm
from app.services.leads import save_new_leads
from app.services.providers.creative_jobs import _job_lead
from app.services.radar import calculate_radar_score
from app.services.scorer import ProgressionEngine

NOW = datetime.now(timezone.utc)


def stored(n=1, **fields):
    return Lead(**{
        "title": f"Show HN: Acme {n}", "url": f"https://news.ycombinator.com/item?id={n}", "source": "Show HN",
        "tech_stack": ["show_hn", "launch"], "score_rationale": [], "raw_context": "the whole post " * 100, "comfort_score": 3, **fields,
    })


def add(factory, *leads):
    async def run():
        async with factory() as db:
            db.add_all(leads)
            await db.commit()
    asyncio.run(run())


# --- every lead in one answer ---------------------------------------------------------------------------------------

def test_the_board_says_the_same_as_the_list_without_the_post(client, session_factory):
    add(session_factory,
        stored(1, company_name="Acm\u00e9", published_at=NOW, radar_score=70, enrichment_json='{"people": []}'),
        stored(2, added_details={"contact_name": "Jo"}, created_at=NOW - timedelta(days=1)),
        stored(3, created_at=NOW.replace(microsecond=0) - timedelta(days=2)))
    board = client.get("/leads/board")
    assert board.status_code == 200 and board.headers["content-type"] == "application/json"
    assert board.json() == client.get("/leads/").json() and [row["title"][-1] for row in board.json()] == ["1", "2", "3"]
    assert "the whole post" not in board.text


def test_the_board_needs_the_key_like_every_read(client, monkeypatch):
    from pydantic import SecretStr
    monkeypatch.setattr(settings, "AUTH_REQUIRED", True)
    monkeypatch.setattr(settings, "API_WRITE_KEY", SecretStr("k" * 40))
    assert client.get("/leads/board").status_code == client.get("/leads/").status_code == 401


def test_long_answers_are_packed_and_leads_are_still_kept_nowhere(client, session_factory):
    add(session_factory, *(stored(n) for n in range(40)))
    answer = client.get("/leads/board", headers={"Accept-Encoding": "gzip"})
    assert answer.headers["content-encoding"] == "gzip" and answer.headers["cache-control"] == "no-store"
    assert int(answer.headers["content-length"]) < len(answer.content) / 5
    assert "content-encoding" not in client.get("/leads/board", headers={"Accept-Encoding": "identity"}).headers


# --- files the browser may keep -------------------------------------------------------------------------------------

def test_the_page_names_each_file_by_what_is_in_it():
    """Fails after a change to a file. The right version is the start of its SHA-256: see `file_version`."""
    for name, pattern in (("styles.css", r'url\("\./([^"?]+)\?v=(\w+)"\)'), ("index.html", r'(?:src|href)="\./([^"?#]+)(?:\?v=(\w+))?"')):
        found = re.findall(pattern, (DASHBOARD_DIR / name).read_text(encoding="utf-8"))
        assert len(found) >= 2
        for file, version in found:
            assert version == file_version(DASHBOARD_DIR / file), f"{name}: {file}?v={file_version(DASHBOARD_DIR / file)}"


def test_only_the_files_of_this_version_are_kept_long(client):
    path = "/dashboard/app.js"
    version = VERSIONS[path]
    assert client.get(f"{path}?v={version}").headers["cache-control"] == KEEP.decode()
    for query in ("", "?v=0000000000", f"?v={version}&x=1"):
        assert client.get(path + query).headers["cache-control"] == ASK_AGAIN.decode()
    assert client.get("/dashboard/").headers["cache-control"] == ASK_AGAIN.decode()
    for other in ("/dashboard/none.js", "/leads/board", "/health", "/dashboard/fonts/OFL-Bricolage.txt"):
        assert client.get(other).headers["cache-control"] == "no-store", other
    assert cache_rule(path, b"", 206) is cache_rule(path, b"", 404) is None


# --- AI models ------------------------------------------------------------------------------------------------------

class Answer(BaseModel):
    text: str


def test_a_model_that_just_failed_is_asked_last_but_still_asked(monkeypatch):
    asked, up = [], {"b"}

    async def call(*, model, **_):
        asked.append(model)
        return Answer(text=model) if model in up else None

    monkeypatch.setattr(settings, "GEMINI_API_KEY", "x")
    monkeypatch.setattr(settings, "GEMINI_TRIAGE_MODEL", "a")
    monkeypatch.setattr(llm, "GEMINI_BACKUP_MODELS", ("b", "c"))
    monkeypatch.setattr(llm, "_call_gemini", call)

    def ask():
        asked.clear()
        answer = asyncio.run(llm.generate_structured_json("hi", Answer, system_instruction=""))
        return list(asked), answer and answer.text

    assert ask() == (["a", "b"], "b")
    assert ask() == (["b"], "b")
    up.clear()
    assert ask() == (["b", "c", "a"], None)
    up.add("a")
    assert ask()[1] == "a"  # all failed lately: all are tried
    llm._failed_at.clear()
    assert ask() == (["a"], "a")


# --- scans ----------------------------------------------------------------------------------------------------------

def test_sources_are_read_side_by_side_and_one_failure_stops_no_other(monkeypatch, session_factory):
    running = most = 0

    class Source:
        def __init__(self, name):
            self.name = name

        async def fetch_leads(self, keyword):
            nonlocal running, most
            running += 1
            most = max(most, running)
            await asyncio.sleep(0.01)
            running -= 1
            if self.name == "reddit":
                raise RuntimeError("down")
            return [LeadCreate(title=f"{self.name} {keyword}", url=f"https://example.org/{self.name}/{abs(hash(keyword))}", source="Show HN")]

    async def quiet(*_):
        return 0

    monkeypatch.setattr(automation, "session_factory", session_factory)
    monkeypatch.setattr(automation, "get_provider", Source)
    monkeypatch.setattr(automation, "triage_backlog", quiet)
    monkeypatch.setattr(automation, "send_hot_lead_alert", quiet)
    monkeypatch.setattr(automation, "_last_read", {})
    names = ["product_hunt", "reddit", "yc_directory", "launch_hn", "vc_funding"]
    add(session_factory, RadarConfig(enabled_sources=names))
    asyncio.run(automation.auto_sync_github_gigs())

    async def titles():
        async with session_factory() as db:
            return {t.split()[0] for t in (await db.execute(select(Lead.title))).scalars()}
    assert asyncio.run(titles()) == set(names) - {"reddit"}
    assert most == automation.SOURCES_AT_ONCE


def test_open_leads_are_scored_again_once_a_day_and_keep_the_ai_verdict(monkeypatch, session_factory):
    monkeypatch.setattr(automation, "session_factory", session_factory)
    old = dict(published_at=NOW - timedelta(days=9), created_at=NOW - timedelta(days=8), updated_at=NOW - timedelta(days=8),
               radar_score=80, ai_score=70, icp_fit=7,
               score_rationale=["Radar score: 80/100", "AI fit: 7/10 (Acme)", "Launch signal", "Fresh signal (<=48h)"])
    add(session_factory, stored(1, **old), stored(2, **old, status="contacted"), stored(3, **{**old, "updated_at": NOW}),
        stored(4, **old, added_details={"contact_name": "Jo"}))
    config = RadarConfig(industry="SaaS", offer="videos", target_location="US", weight_gap=35, weight_recency=25, weight_fit=20, weight_contact=20)

    async def run():
        await automation._refresh_scores(config)
        async with session_factory() as db:
            return (await db.execute(select(Lead).order_by(Lead.id))).scalars().all()
    first, contacted, today, added = asyncio.run(run())
    assert first.radar_score < 80 and "AI fit: 7/10 (Acme)" in first.score_rationale
    assert not any("Fresh" in note for note in first.score_rationale) and first.updated_at > NOW - timedelta(minutes=5)
    assert [x.radar_score for x in (contacted, today, added)] == [80, 80, 80]


def test_a_new_score_drops_its_old_notes_and_keeps_the_others():
    config = RadarConfig(industry="SaaS", offer="videos", target_location="US", weight_gap=35, weight_recency=25, weight_fit=20, weight_contact=20)
    lead = stored(1, published_at=NOW - timedelta(days=4), contact_email="a@acme.io", mx_verified=True,
                  score_rationale=["Radar score: 50/100", "Fresh signal (<=48h)", "Website known", "Added by research: raised a seed"])
    _, notes = calculate_radar_score(lead, config, ProgressionEngine())
    assert "Recent signal (<=7d)" in notes and "Added by research: raised a seed" in notes
    assert not {"Fresh signal (<=48h)", "Website known"} & set(notes)


# --- one hiring company, one lead -----------------------------------------------------------------------------------

def job(company, title, kind="", n=1, text=""):
    return _job_lead(title=title, company=company, url=f"https://jobs.example.org/{company}/{n}".replace(" ", "-"), text=text, kind=kind, published=NOW)


def test_a_company_that_posts_several_roles_is_stored_once_unless_a_paid_project_follows(session_factory):
    def save(*jobs):
        async def run():
            async with session_factory() as db:
                return [lead.title for lead in await save_new_leads(db, list(jobs))]
        return asyncio.run(run())

    assert len(save(job("Lunar Tea", "Video Editor", n=1), job("Lunar Tea Inc", "Creative Director", n=2))) == 1
    assert save(job("Lunar Tea", "Video Editor (remote)", n=3)) == []
    assert len(save(job("Lunar Tea", "Motion Designer", kind="freelance", n=4))) == 1
    assert save(job("Lunar Tea", "Motion Designer 2", kind="freelance", n=5)) == []
    assert len(save(job("Other Co", "Video Editor", n=6))) == 1


@pytest.mark.parametrize("link", ["https://careers.lunartea.com/jobs/12", "https://lunartea.com/legal/applicant-privacy"])
def test_a_job_ads_link_gives_the_companys_front_page(link):
    assert job("Lunar Tea", "Video Editor", text=f'<a href="{link}">Apply</a>').website_url == "https://lunartea.com"
    assert job("Lunar Tea", "Video Editor").website_url is None
