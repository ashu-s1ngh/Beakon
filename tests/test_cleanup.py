"""Clearing out useless leads: what is offered, what is never touched, and that a scan doesn't bring them back."""

import asyncio
from datetime import datetime, timedelta, timezone

import pytest
from sqlalchemy import select

from app.db.models import Lead, OutreachLog, RemovedLead
from app.schemas.lead import LeadCreate
from app.services.leads import save_new_leads

NOW = datetime.now(timezone.utc)


def lead(n: int, **changes) -> Lead:
    return Lead(**{"id": n, "title": f"Lead {n}", "url": f"https://news.example.org/{n}", "source": "Show HN", "tech_stack": ["launch"],
                   "radar_score": 12, "status": "new", "created_at": NOW, **changes})


@pytest.fixture
def store(session_factory):
    def run(*rows):
        async def add():
            async with session_factory() as db:
                db.add_all(rows)
                await db.commit()
        asyncio.run(add())
    return run


@pytest.fixture
def stored(session_factory):
    def run(model=Lead):
        async def read():
            async with session_factory() as db:
                return list((await db.execute(select(model).order_by(model.id))).scalars())
        return asyncio.run(read())
    return run


def offered(client, below=40):
    return {item["id"]: item["reason"] for item in client.get(f"/api/leads/cleanup?below={below}").json()["leads"]}


def test_each_useless_lead_is_offered_with_its_reason(client, store):
    store(
        lead(1), lead(2, radar_score=39), lead(3, radar_score=40), lead(4, radar_score=None),
        lead(5, radar_score=80, status="archived"), lead(6, radar_score=80, status="lost"),
        lead(7, radar_score=80, created_at=NOW - timedelta(days=15)),
        lead(8, radar_score=80, created_at=NOW - timedelta(days=15), source="YouTube"),
        lead(9, radar_score=70, website_url="https://www.foo.ai"), lead(10, radar_score=80, website_url="https://foo.ai/x"),
    )
    assert offered(client) == {1: "low", 2: "low", 5: "dismissed", 6: "dismissed", 7: "stale", 9: "duplicate"}
    assert offered(client, below=30) == {1: "low", 5: "dismissed", 6: "dismissed", 7: "stale", 9: "duplicate"}


WORKED_ON = [
    {"status": "contacted"}, {"status": "qualified"}, {"status": "won"}, {"notes": "call them"}, {"added_details": {"gap": "x"}},
    {"next_follow_up_at": NOW}, {"estimated_value": 500}, {"email_source": "manual"}, {"research_requested_at": NOW},
]


def test_a_lead_somebody_worked_on_is_not_offered_and_not_deleted(client, store, stored):
    rows = [lead(n, **changes) for n, changes in enumerate(WORKED_ON, 1)]
    store(*rows, lead(50), OutreachLog(lead_id=50, subject="s", body="b", status="draft"))
    body = client.get("/api/leads/cleanup").json()
    assert body == {"leads": [], "worked_on": len(rows) + 1}
    ids = [*range(1, len(rows) + 1), 50]
    assert client.post("/api/leads/cleanup", json={"ids": ids}).json() == {"deleted": 0, "kept": len(ids)}
    assert len(stored()) == len(ids)


def test_the_copy_somebody_worked_on_outlives_a_better_scored_one(client, store):
    store(lead(1, radar_score=50, website_url="https://foo.ai", status="contacted"), lead(2, radar_score=90, website_url="https://foo.ai"))
    assert offered(client) == {2: "duplicate"}


def test_one_name_with_two_sites_is_two_companies(client, store):
    store(
        lead(1, radar_score=70, company_name="Orbit", website_url="https://orbit.dev"),
        lead(2, radar_score=80, company_name="Orbit", website_url="https://orbit-health.com"),
        lead(3, radar_score=70, company_name="Kiln Inc"), lead(4, radar_score=80, company_name="kiln", website_url="https://kiln.dev"),
    )
    assert offered(client) == {3: "duplicate"}


def test_an_archived_copy_does_not_push_out_the_open_one(client, store):
    store(lead(1, radar_score=90, website_url="https://foo.ai", status="archived"), lead(2, radar_score=70, website_url="https://foo.ai"))
    assert offered(client) == {1: "dismissed"}


def test_only_the_chosen_leads_go_and_scans_do_not_bring_them_back(client, session_factory, store, stored):
    store(lead(1, website_url="https://foo.ai"), lead(2))
    assert client.post("/api/leads/cleanup", json={"ids": [1, 1, 99]}).json() == {"deleted": 1, "kept": 1}
    assert [row.id for row in stored()] == [2]

    def found(n, *tags):
        return LeadCreate(title="Foo", url=f"https://news.example.org/{n}", source="Show HN", tech_stack=list(tags), website_url="https://www.foo.ai")

    async def scan(*leads):
        async with session_factory() as db:
            return len(await save_new_leads(db, list(leads)))

    assert asyncio.run(scan(found(1, "launch"))) == 0  # the same post
    assert asyncio.run(scan(found(1, "funded"))) == 0
    assert asyncio.run(scan(found(5, "launch"))) == 0  # the same company on another launch site
    assert asyncio.run(scan(found(6, "vc_funding"))) == 1  # news


def test_deleting_one_lead_is_remembered_and_twice_is_no_error(client, store, stored):
    store(lead(1), RemovedLead(url="https://news.example.org/1"), lead(2))
    assert client.delete("/leads/1").status_code == 204 and client.delete("/leads/2").status_code == 204
    assert [row.url[-1] for row in stored(RemovedLead)] == ["1", "2"]


def test_many_leads_go_at_once(client, store, stored):
    store(*(lead(n) for n in range(1, 1201)))
    assert client.post("/api/leads/cleanup", json={"ids": list(range(1, 1201))}).json()["deleted"] == 1200
    assert stored() == [] and len(stored(RemovedLead)) == 1200


@pytest.mark.parametrize("body", [{}, {"ids": []}, {"ids": [0]}, {"ids": [1], "all": True}, {"ids": list(range(1, 2002))}])
def test_a_wrong_request_is_refused(client, body):
    assert client.post("/api/leads/cleanup", json=body).status_code == 422


def test_the_page_uses_the_addresses_the_server_answers():
    from tests.test_dashboard import JS

    assert "`${API_BASE}/api/leads/cleanup?below=" in JS and "postJson('/api/leads/cleanup'" in JS
