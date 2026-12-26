"""The day's sending: one draft per step, planned dates, the Today page, emails sent from Gmail by hand, and results by day."""

import asyncio
from datetime import datetime, timedelta, timezone
import json

import pytest
from pydantic import SecretStr
from sqlalchemy import select, update

from app.core.config import settings
from app.db.models import Lead, OutreachLog
from app.services import drafts
from app.services.drafts import INDIA
from app.services.mailer import SendResult
from tests.test_mcp import mcp  # noqa: F401
from tests.test_outreach_tracking import fill_daily_cap, insert_lead

HELLO, MAIN = "hello@studio.example.com", "me@studio.example.com"


def run(session_factory, work):
    async def go():
        async with session_factory() as db:
            result = await work(db)
            await db.commit()
            return result

    return asyncio.run(go())


def india(days=0, clock="10:30"):
    return f"{(datetime.now(INDIA) + timedelta(days=days)).date().isoformat()}T{clock}"


def age(session_factory, log_id, **values):
    run(session_factory, lambda db: db.execute(update(OutreachLog).where(OutreachLog.id == log_id).values(**values)))


@pytest.fixture
def sent(monkeypatch):
    calls = []

    async def fake_send(**kwargs):
        calls.append(kwargs)
        return SendResult(provider="gmail", message_id=f"m{len(calls)}", from_email=kwargs.get("from_email") or MAIN)

    async def mx_ok(session, domain):
        return True

    monkeypatch.setattr("app.api.agency.send_outreach_email", fake_send)
    monkeypatch.setattr("app.api.agency.check_domain_mx", mx_ok)
    return calls


@pytest.fixture
def gmail(monkeypatch):
    for name, value in (("GMAIL_CLIENT_ID", "id"), ("GMAIL_CLIENT_SECRET", SecretStr("s")), ("GMAIL_REFRESH_TOKEN", SecretStr("t")),
                        ("GMAIL_SENDER", MAIN), ("GMAIL_SEND_AS", HELLO), ("OUTREACH_PROVIDER", "auto")):
        monkeypatch.setattr(settings, name, value)


@pytest.fixture
def lead(session_factory):
    def make(n=1, **fields):
        return insert_lead(session_factory, **{"url": f"https://fern{n}.io/x", "company_name": f"Fern {n}", "contact_email": f"jo@fern{n}.io", **fields})

    return make


def draft(client, lead_id, body="Hi Jo", **fields):
    resp = client.post(f"/leads/{lead_id}/outreach", json={"subject": "a film", "body": body, **fields})
    assert resp.status_code == 200, resp.text
    return resp.json()


def history(client, lead_id):
    return {row["id"]: row for row in client.get(f"/leads/{lead_id}/outreach").json()}


# ---------- one draft per step ----------

def test_a_newer_draft_replaces_the_older_one_which_keeps_its_text_and_cant_be_sent(client, lead, sent):
    lead_id = lead()
    old = draft(client, lead_id, "First try", planned_at=india(2))
    other_step = draft(client, lead_id, "Later", step_number=2)
    new = draft(client, lead_id, "Better")
    rows = history(client, lead_id)
    assert (rows[old["id"]]["status"], rows[old["id"]]["body"]) == ("replaced", "First try")
    assert rows[other_step["id"]]["status"] == "draft"
    assert new["planned_india"] == india(2)  # the date stays with the email, not with the old text
    assert client.post(f"/outreach/{old['id']}/send").status_code == 409
    for change in ({"status": "draft"}, {"status": "sent"}, {"body": "x"}, {"planned_at": india()}):
        assert client.patch(f"/outreach/{old['id']}", json=change).status_code == 409
    assert client.delete(f"/outreach/{old['id']}").status_code == 409
    assert client.post(f"/outreach/{new['id']}/send").status_code == 200
    assert [c["body"] for c in sent] == ["Better"]


def test_an_older_draft_that_was_never_marked_is_refused_too(client, session_factory, lead, sent):
    lead_id = lead()
    old = draft(client, lead_id, "Old")
    draft(client, lead_id, "New")
    age(session_factory, old["id"], status="draft")
    assert client.post(f"/outreach/{old['id']}/send").status_code == 409 and sent == []


# ---------- editing ----------

def test_only_drafts_can_be_edited(client, lead, sent):
    lead_id = lead()
    one = draft(client, lead_id)
    edited = client.patch(f"/outreach/{one['id']}", json={"subject": "new", "body": "A\n\nB", "planned_at": "2026-12-28T10:30" if datetime.now(INDIA).year == 2026 else india(1)})
    assert edited.status_code == 200 and (edited.json()["subject"], edited.json()["body"]) == ("new", "A\n\nB")
    assert client.patch(f"/outreach/{one['id']}", json={"subject": None, "body": None}).json()["body"] == "A\n\nB"
    assert client.post(f"/outreach/{one['id']}/send").status_code == 200
    for change in ({"subject": "x"}, {"body": "x"}, {"planned_at": None}, {"status": "draft"}):
        assert client.patch(f"/outreach/{one['id']}", json=change).status_code == 409
    row = history(client, lead_id)[one["id"]]
    assert (row["status"], row["subject"], row["body"]) == ("sent", "new", "A\n\nB")
    assert client.patch(f"/outreach/{one['id']}", json={"note": "opened it"}).json()["note"] == "opened it"


def test_a_planned_time_is_india_time_unless_it_names_its_zone(client, lead):
    one = draft(client, lead())
    year = datetime.now(INDIA).year + 1
    patch = lambda value: client.patch(f"/outreach/{one['id']}", json={"planned_at": value})  # noqa: E731
    assert patch(f"{year}-01-05T10:30").json()["planned_at"] == f"{year}-01-05T05:00:00Z"
    assert patch(f"{year}-01-05T00:00:00Z").json()["planned_india"] == f"{year}-01-05T05:30"
    assert patch("").json()["planned_at"] is None
    for bad in ("soon", "0001-01-01T00:00", "9999-12-31T23:59", "2019-01-01T10:00"):
        assert patch(bad).status_code == 422


# ---------- the lists ----------

def test_every_draft_is_listed_by_date_and_undated_ones_last(client, session_factory, lead):
    async def many(db):
        db.add_all(Lead(title=f"L{i}", url=f"https://many.io/{i}", source="manual") for i in range(130))
        await db.flush()
        for lead_id in (await db.execute(select(Lead.id))).scalars().all():
            db.add(OutreachLog(lead_id=lead_id, subject="s", body="b"))

    run(session_factory, many)
    later, sooner = draft(client, lead(1), planned_at=india(5)), draft(client, lead(2), planned_at=india(1))
    rows = client.get("/outreach/due").json()
    assert len(rows) == 132 and [r["id"] for r in rows[:2]] == [sooner["id"], later["id"]]
    assert rows[0]["company_name"] == "Fern 2" and rows[0]["contact_email"] == "jo@fern2.io" and not rows[0]["already_sent"]


def test_today_holds_what_is_due_and_what_was_left_over(client, lead, sent, gmail):
    client.put("/outreach/profile", json={"sender_name": "Jo Smith", "default_from": HELLO})
    today = draft(client, lead(1), planned_at=india(0, "23:59"))
    left = draft(client, lead(2), planned_at=india(-2))
    draft(client, lead(3), planned_at=india(1, "00:00"))
    draft(client, lead(4))
    draft(client, lead(5), planned_at=india(), channel="linkedin")
    data = client.get("/outreach/today").json()
    assert [e["id"] for e in data["emails"]] == [left["id"], today["id"]]
    card = data["emails"][0]
    assert card["days_late"] == 2 and card["problem"] is None and card["from_email"] == HELLO and not data["choose_sender"]
    assert card["final_text"].startswith("Hi Jo\n\nBest,\nJo Smith") and "unsubscribe" in card["final_text"]
    assert sent == []  # looking sends nothing


def test_a_card_says_why_its_email_cant_go(client, session_factory, lead, sent):
    cases = {
        "No email address": lead(1, contact_email=None), "suppression list": lead(2), "already replied": lead(3, status="replied"),
        "Settings": lead(4, country="USA"), "bounce": lead(5, email_status="invalid", email_checked_for="jo@fern5.io"), "already been sent": lead(6),
    }
    client.post("/outreach/suppressions", json={"email": "jo@fern2.io", "reason": "asked"})
    ids = {why: draft(client, lead_id, planned_at=india())["id"] for why, lead_id in cases.items()}
    run(session_factory, lambda db: _add(db, OutreachLog(lead_id=cases["already been sent"], subject="s", body="b", status="sent",
                                                         recipient_email="jo@fern6.io", sent_at=datetime.now(timezone.utc))))
    cards = {e["id"]: e for e in client.get("/outreach/today").json()["emails"]}
    for why, log_id in ids.items():
        assert why.lower() in (cards[log_id]["problem"] or "").lower(), (why, cards[log_id]["problem"])
        if why != "bounce":  # that one is asked again at the mail server
            assert client.post(f"/outreach/{log_id}/send").status_code in (400, 409)
    assert cards[ids["already been sent"]]["already_sent"] and sent == []


async def _add(db, row):
    db.add(row)


def test_what_the_card_shows_is_what_goes_out_or_nothing_does(client, lead, sent):
    one = draft(client, lead(), planned_at=india())
    shown = client.get("/outreach/today").json()["emails"][0]
    client.patch(f"/outreach/{one['id']}", json={"body": "Changed in Claude"})
    assert client.post(f"/outreach/{one['id']}/send", json={"version": shown["version"]}).status_code == 409 and sent == []
    again = client.get("/outreach/today").json()["emails"][0]
    assert client.post(f"/outreach/{one['id']}/send", json={"version": again["version"]}).status_code == 200
    assert sent[0]["body"] == "Changed in Claude" and sent[0]["subject"] == again["final_subject"] and sent[0]["to_email"] == again["contact_email"]
    data = client.get("/outreach/today").json()
    assert data["emails"] == [] and data["sent_today"] == 1
    assert client.post(f"/outreach/{one['id']}/send").status_code == 409 and len(sent) == 1


def test_a_card_that_moved_to_another_address_is_not_sent(client, lead, sent):
    lead_id = lead()
    one = draft(client, lead_id, planned_at=india())
    shown = client.get("/outreach/today").json()["emails"][0]
    client.patch(f"/leads/{lead_id}", json={"contact_email": "sam@fern1.io"})
    assert client.post(f"/outreach/{one['id']}/send", json={"version": shown["version"]}).status_code == 409 and sent == []


def test_the_daily_cap_holds_on_the_today_page(client, session_factory, lead, sent):
    one = draft(client, lead(), planned_at=india())
    fill_daily_cap(session_factory)
    data = client.get("/outreach/today").json()
    assert data["sent_today"] == data["daily_cap"] == 25
    assert client.post(f"/outreach/{one['id']}/send", json={"version": data["emails"][0]["version"]}).status_code == 429 and sent == []
    run(session_factory, lambda db: db.execute(update(OutreachLog).where(OutreachLog.status == "sent").values(status="bounced")))
    assert client.post(f"/outreach/{one['id']}/send").status_code == 429  # a bounce was a send too


# ---------- which address ----------

def test_first_emails_use_the_default_address_and_a_follow_up_keeps_its_first(client, session_factory, lead, sent, gmail):
    assert client.get("/outreach/today").json()["choose_sender"] is True
    assert client.put("/outreach/profile", json={"default_from": "x@elsewhere.com"}).status_code == 400
    assert client.put("/outreach/profile", json={"default_from": HELLO}).json()["default_from"] == HELLO
    assert client.put("/outreach/profile", json={"sender_name": "Jo"}).json()["default_from"] == HELLO  # left out: kept
    lead_id = lead()
    first = draft(client, lead_id)
    assert client.post(f"/outreach/{first['id']}/send", json={"provider": "auto"}).json()["sender_email"] == HELLO
    client.put("/outreach/profile", json={"default_from": MAIN})
    age(session_factory, first["id"], sent_at=datetime.now(timezone.utc) - timedelta(days=5))
    draft(client, lead_id, "Any thoughts?", step_number=2, planned_at=india())
    card = client.get("/outreach/today").json()["emails"][0]
    assert (card["from_email"], card["final_subject"], card["problem"]) == (HELLO, "Re: a film", None)
    client.post(f"/outreach/{card['id']}/send", json={"version": card["version"]})
    assert [c["from_email"] for c in sent] == [HELLO, HELLO]


def test_a_follow_up_to_an_email_logged_by_hand_keeps_its_address_and_never_quotes_the_label(client, lead, sent, gmail):
    client.put("/outreach/profile", json={"default_from": HELLO})
    lead_id = lead()
    client.post(f"/leads/{lead_id}/touches", json={"channel": "email", "from_email": MAIN, "sent_at": (datetime.now(timezone.utc) - timedelta(days=5)).isoformat()})
    draft(client, lead_id, "Any thoughts?", step_number=2, subject="about your film", planned_at=india())
    card = client.get("/outreach/today").json()["emails"][0]
    assert (card["from_email"], card["final_subject"]) == (MAIN, "about your film")


# ---------- sent from Gmail by hand ----------

def test_logging_a_gmail_email_closes_the_draft_of_that_step_only(client, lead, sent):
    lead_id = lead()
    first, second = draft(client, lead_id, "Hi", planned_at=india()), draft(client, lead_id, "Bump", step_number=2)
    log = client.post(f"/leads/{lead_id}/touches", json={"channel": "email", "subject": "a film"}).json()
    assert log["step_number"] == 1 and not log["already_recorded"]
    rows = history(client, lead_id)
    assert (rows[first["id"]]["status"], rows[first["id"]]["body"]) == ("closed", "Hi") and rows[second["id"]]["status"] == "draft"
    assert client.get("/outreach/today").json()["emails"] == []
    assert client.post(f"/outreach/{first['id']}/send").status_code == 409 and sent == []


def test_a_dm_closes_no_email_draft(client, lead):
    lead_id = lead()
    one = draft(client, lead_id)
    client.post(f"/leads/{lead_id}/touches", json={"channel": "linkedin"})
    assert history(client, lead_id)[one["id"]]["status"] == "draft"


@pytest.mark.parametrize(("again", "same"), [
    ({}, True), ({"subject": "A  Film"}, True), ({"step_number": 1}, True), ({"subject": "another idea"}, False),
    ({"step_number": 2}, False), ({"contact_detail": "sam@fern1.io", "subject": "a film"}, False),
])
def test_an_email_that_is_recorded_is_not_logged_twice(client, lead, sent, again, same):
    lead_id = lead()
    one = draft(client, lead_id)
    client.post(f"/outreach/{one['id']}/send")
    log = client.post(f"/leads/{lead_id}/touches", json={"channel": "email", **again}).json()
    assert log["already_recorded"] is same and (log["id"] == one["id"]) is same
    assert len(history(client, lead_id)) == (1 if same else 2)


def test_the_same_subject_days_later_is_the_same_email_but_a_reply_in_the_thread_is_not(client, session_factory, lead):
    lead_id = lead()
    log = lambda **k: client.post(f"/leads/{lead_id}/touches", json={"channel": "email", **k}).json()  # noqa: E731
    first = log(subject="a film", sent_at=(datetime.now(timezone.utc) - timedelta(days=9)).isoformat())
    assert log(subject="a film")["id"] == first["id"]
    second = log(subject="Re: a film", sent_at=(datetime.now(timezone.utc) - timedelta(days=4)).isoformat())
    third = log(subject="Re: a film")
    assert [second["step_number"], third["step_number"]] == [2, 3] and not third["already_recorded"]


# ---------- results ----------

def test_status_counts_by_day_in_india_and_never_guesses_a_date(client, session_factory, lead, sent):
    old = lead(1, status="won")
    a, b, c = lead(2), lead(3), lead(4)
    logs = {n: draft(client, n) for n in (a, b, c)}
    for log in logs.values():
        assert client.post(f"/outreach/{log['id']}/send").status_code == 200
    # 19:00 UTC is past midnight in India: the next day there.
    late = datetime.now(timezone.utc).replace(hour=19, minute=0, second=0, microsecond=0) - timedelta(days=3)
    age(session_factory, logs[a]["id"], sent_at=late)
    assert client.patch(f"/outreach/{logs[a]['id']}", json={"status": "bounced"}).json()["bounced_at"]
    client.post(f"/leads/{b}/reply", json={"outcome": "booked"})
    client.post(f"/leads/{c}/reply", json={"outcome": "not_interested"})
    client.patch(f"/leads/{b}", json={"status": "won"})
    data = client.get("/outreach/status").json()
    assert data["totals"] == {"sent": 3, "bounced": 1, "replied": 3, "booked": 2, "won": 2, "sent_emails": 3}
    assert data["undated"] == {"sent": 0, "bounced": 0, "replied": 1, "booked": 1, "won": 1}  # the one won before
    days = {d["day"]: d for d in data["days"]}
    assert days[drafts.india_day(datetime.now(timezone.utc))] == {"day": india()[:10], "sent": 2, "bounced": 1, "replied": 2, "booked": 1, "won": 1}
    assert days[(late + timedelta(days=1)).date().isoformat()]["sent"] == 1
    totals = client.get("/outreach/conversion").json()["totals"]
    assert (totals["replied"], totals["booked"], totals["won"]) == (3, 2, 2)  # both views count alike
    assert run(session_factory, lambda db: db.get(Lead, old)).won_at is None


def test_the_day_of_a_booking_and_a_win_is_kept_once(client, session_factory, lead):
    lead_id = lead()
    read = lambda: run(session_factory, lambda db: db.get(Lead, lead_id))  # noqa: E731
    client.patch(f"/leads/{lead_id}", json={"status": "booked"})
    booked = read().booked_at
    assert booked and read().won_at is None
    client.patch(f"/leads/{lead_id}", json={"status": "won"})
    assert read().booked_at == booked and read().won_at
    client.patch(f"/leads/{lead_id}", json={"status": "lost"})
    client.patch(f"/leads/{lead_id}", json={"status": "contacted"})  # taken up again: the booking was real
    assert read().booked_at == booked
    client.patch(f"/leads/{lead_id}", json={"status": "booked"})
    client.patch(f"/leads/{lead_id}", json={"status": "contacted"})  # that was a mistake
    assert read().booked_at is None and read().won_at is None
    before = lead(2, status="booked")
    client.patch(f"/leads/{before}", json={"status": "won"})
    old = run(session_factory, lambda db: db.get(Lead, before))
    assert old.booked_at is None and old.won_at


def test_a_bounce_can_be_taken_back_and_only_a_sent_email_bounces(client, lead, sent):
    lead_id = lead()
    one = draft(client, lead_id)
    assert client.patch(f"/outreach/{one['id']}", json={"status": "bounced"}).status_code == 409
    client.post(f"/outreach/{one['id']}/send")
    client.patch(f"/outreach/{one['id']}", json={"status": "bounced"})
    back = client.patch(f"/outreach/{one['id']}", json={"status": "sent"}).json()
    assert back["bounced_at"] is None and back["provider"] == "gmail" and back["sent_at"]


def test_older_drafts_dont_make_a_lead_contacted(client, session_factory, lead):
    from app.services.triage import _to_recheck

    lead_id = lead(triaged_at=datetime(2020, 1, 1, tzinfo=timezone.utc))
    draft(client, lead_id)
    draft(client, lead_id, "Newer")
    found = run(session_factory, lambda db: _ids(db, _to_recheck()))
    assert lead_id in found


async def _ids(db, query):
    return [row.id for row in (await db.execute(query)).scalars()]


# ---------- the connector ----------

def test_the_connector_edits_plans_lists_and_logs(mcp, client, lead, sent):  # noqa: F811
    def call(name, **args):
        result = mcp.tool(name, **args)
        assert not result["isError"], result["content"][0]["text"]
        return json.loads(result["content"][0]["text"])

    lead_id = lead()
    one = call("draft_email", lead_id=lead_id, subject="a film", body="Hi", planned_at=india(3))
    assert call("outreach_due", when="today")["drafts"] == []
    edited = call("update_draft", outreach_id=one["id"], body="Hello", planned_at=india())
    assert (edited["body"], edited["subject"]) == ("Hello", "a film")
    today = call("outreach_due", when="today")
    assert today["total"] == 1 and "Hello" in today["drafts"][0]["final_text"] and today["daily_cap"] == 25
    assert call("update_draft", outreach_id=one["id"], planned_at="")["planned_at"] is None
    assert mcp.tool("update_draft", outreach_id=one["id"])["isError"]
    call("send_email", outreach_id=one["id"])
    assert mcp.tool("update_draft", outreach_id=one["id"], body="late")["isError"]
    assert call("log_contact", lead_id=lead_id, channel="email", subject="a film")["already_recorded"]
    assert call("log_bounce", outreach_id=one["id"])["status"] == "bounced"
    assert call("pipeline_stats")["status"]["totals"]["bounced"] == 1


def test_a_long_list_of_drafts_comes_in_whole_parts(mcp, client, session_factory):  # noqa: F811
    async def many(db):
        for i in range(90):
            row = Lead(title=f"L{i}", url=f"https://many.io/{i}", source="manual")
            db.add(row)
            await db.flush()
            db.add(OutreachLog(lead_id=row.id, subject="s", body="x" * 1900))

    run(session_factory, many)
    seen, offset = [], 0
    while offset is not None:
        part = json.loads(mcp.tool("outreach_due", offset=offset)["content"][0]["text"])
        seen += [d["id"] for d in part["drafts"]]
        offset = part["next_offset"]
    assert part["total"] == 90 == len(set(seen)) == len(seen)


# ---------- the database change ----------

def test_the_migration_keeps_every_lead_and_draft(tmp_path):
    import os
    import sqlite3
    import subprocess
    import sys

    path = tmp_path / "old.db"
    env = {**os.environ, "DATABASE_URL": f"sqlite+aiosqlite:///{path}"}
    alembic = lambda *a: subprocess.run([sys.executable, "-m", "alembic", *a], env=env, capture_output=True, text=True, timeout=60, check=True)  # noqa: E731
    alembic("upgrade", "w4f5a6b7c8d9")
    db = sqlite3.connect(path)
    now = "2026-12-20 10:00:00"
    leads = [(1, "contacted"), (2, "won"), (3, "new")]
    db.executemany("INSERT INTO leads (id,title,url,source,tech_stack,comfort_score,score_rationale,status,created_at) VALUES (?,'t','https://a.io/'||?1,'s','[]',1,'[]',?,'2026-12-20 10:00:00')", leads)
    logs = [(1, 1, 1, "email", "draft"), (2, 1, 1, "email", "draft"), (3, 1, 2, "email", "draft"), (4, 1, 1, "linkedin", "draft"), (5, 2, 1, "email", "sent"), (6, 2, 1, "email", "draft"), (7, 3, 1, "email", "draft")]
    db.executemany("INSERT INTO outreach_logs (id,lead_id,step_number,channel,status,subject,body,created_at) VALUES (?,?,?,?,?,'s','text '||?1,?)", [(*row, now) for row in logs])
    db.commit()
    db.close()
    alembic("upgrade", "head")
    db = sqlite3.connect(path)
    assert db.execute("SELECT id, status, booked_at, won_at FROM leads ORDER BY id").fetchall() == [(i, s, None, None) for i, s in leads]
    rows = db.execute("SELECT id, status, body, planned_at FROM outreach_logs ORDER BY id").fetchall()
    assert [(r[0], r[2], r[3]) for r in rows] == [(i, f"text {i}", None) for i in range(1, 8)]
    assert [r[1] for r in rows] == ["replaced", "draft", "draft", "draft", "sent", "draft", "draft"]
    db.close()
