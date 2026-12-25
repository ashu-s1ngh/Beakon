"""Leads judged before the scoring rule changed are judged once more, a few batches a scan."""

import asyncio
from datetime import datetime, timedelta, timezone

import pytest
from sqlalchemy import select

from app.db.models import Lead, OutreachLog, RadarConfig
from app.services import triage

OLD = triage.RULE_SINCE - timedelta(days=2)


def lead(n, **fields):
    return Lead(**{
        "title": f"Lead {n}", "url": f"https://example.org/{n}", "source": "Show HN", "tech_stack": [], "status": "new",
        "radar_score": 50, "ai_score": 50, "icp_fit": 5, "triaged_at": OLD, "triage_attempts": 1,
        "score_rationale": ["Radar score: 50/100", "AI fit: 5/10 - old reason", "Added by research: has a store"], **fields,
    })


@pytest.fixture
def config():
    return RadarConfig(industry="SaaS", offer="films", target_location="US", weight_gap=35, weight_recency=25,
                       weight_fit=20, weight_contact=20)


def run(session_factory, config, rows, batches=5, logs=()):
    async def go():
        async with session_factory() as db:
            db.add_all([*rows, config])
            await db.flush()
            db.add_all(logs)
            await db.commit()
            done = await triage.recheck_judged(db, config, batches)
        async with session_factory() as db:
            return done, {x.title: x for x in (await db.execute(select(Lead))).scalars()}
    return asyncio.run(go())


def model(monkeypatch, *, leave_out=(), buyer=True, answers=True):
    asked = []

    async def fake(prompt, schema, **_):
        import json
        items = json.loads(prompt.split("<lead_data>\n")[1].split("\n</lead_data>")[0])
        asked.append([i["title"] for i in items])
        if not answers:
            return None
        return schema(items=[
            triage.TriageItem(id=i["id"], is_buyer_signal=buyer, icp_fit=8, ai_score=90, evidence="paid plans")
            for i in items if i["title"] not in leave_out
        ])
    monkeypatch.setattr(triage, "generate_structured_json", fake)
    return asked


def test_the_rule_date_has_passed():
    assert triage.RULE_SINCE <= datetime.now(timezone.utc)


def test_only_open_leads_judged_by_the_old_rule_are_asked_about(monkeypatch, session_factory, config):
    asked = model(monkeypatch)
    rows = [
        lead(1), lead(2, status="contacted"), lead(3, status="archived"), lead(4, added_details={"gap": "x"}),
        lead(5, triaged_at=triage.RULE_SINCE + timedelta(hours=1)), lead(6, triaged_at=None), lead(7, id=70), lead(8, id=80),
    ]
    logs = [OutreachLog(lead_id=70, channel="email", subject="hi", body="hi", status="sent"),
            OutreachLog(lead_id=80, channel="email", subject="hi", body="hi", status="draft")]
    done, after = run(session_factory, config, rows, logs=logs)
    assert done == 2 and sorted(sum(asked, [])) == ["Lead 1", "Lead 8"]
    assert after["Lead 1"].ai_score == 90 and after["Lead 1"].triaged_at > triage.RULE_SINCE
    notes = after["Lead 1"].score_rationale
    assert "Added by research: has a store" in notes and not any("old reason" in n for n in notes)
    assert after["Lead 2"].radar_score == 50 and after["Lead 1"].status == "new"


def test_funded_companies_then_the_best_scores_a_few_batches_a_scan(monkeypatch, session_factory, config):
    asked = model(monkeypatch)
    rows = [lead(n, radar_score=n) for n in range(1, 41)] + [lead(99, source="YC Directory", radar_score=3)]
    done, _ = run(session_factory, config, rows, batches=2)
    assert done == 30 and asked[0][:3] == ["Lead 99", "Lead 40", "Lead 39"] and len(asked) == 2


def test_a_lead_the_model_leaves_out_is_not_asked_about_for_ever(monkeypatch, session_factory, config):
    asked = model(monkeypatch, leave_out={"Lead 1"})
    run(session_factory, config, [lead(1), *(lead(n, radar_score=10) for n in range(2, 60))], batches=20)
    assert sum("Lead 1" in batch for batch in asked) <= triage.RECHECK_ATTEMPTS - 1


def test_without_an_answer_nothing_changes(monkeypatch, session_factory, config):
    asked = model(monkeypatch, answers=False)
    done, after = run(session_factory, config, [lead(1)])
    assert done == 0 and len(asked) == 1
    assert (after["Lead 1"].radar_score, after["Lead 1"].triage_attempts) == (50, 1)
