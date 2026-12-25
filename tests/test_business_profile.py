"""The business profile, the web search the owner's Claude does with it, and the postal address US emails carry."""

import asyncio
import json
from types import SimpleNamespace

import pytest
from pydantic import SecretStr

from app.core.config import settings
from app.db.models import BusinessProfile, Lead, OutreachProfile
from app.services.business_profile import LEADS_PER_SITE_A_DAY, business_brief
from app.services.mailer import SendResult, _append_unsubscribe_footer
from app.services.places import has_address, is_american

ADDRESS = "Acme Films, PO Box 1, Pune 411001, India"


def place(text="", **kw):
    return is_american(SimpleNamespace(**{"title": "", "raw_context": text, "country": None, "added_details": None, "website_url": None, **kw}))


@pytest.mark.parametrize("text", [
    "AI for dentists. YC Winter 2026. Team of 4. San Francisco, CA, USA Founded in 2025.", "Austin, TX | Hiring", "Acme | Editor | Remote (US) | $40/h",
    "Acme | Remote, US | https://acme.example", "Boston, MA, USA; Remote", "New York City", "Denver, United States",
])
def test_a_us_place_is_seen(text):
    assert place(text) is True


@pytest.mark.parametrize("text", [
    "", "Bengaluru, KA, India", "London, England, United Kingdom", "Contact us, we help", "Sells to the US market", "Berlin, DE", "Lagos, LA, Nigeria", "Barcelona, CT, Spain; Remote",
    "We raised, US investors joined", "Tell us, Ltd",
])
def test_nothing_is_guessed_from_other_text(text):
    assert place(text) is None


def test_a_country_that_was_given_wins():
    assert place("Austin, TX", country="Canada") is False
    assert place("", country=" usa ") is True
    assert place("", added_details={"country": "United States"}) is True
    assert place("Austin, TX", added_details={"country": "India"}) is False
    assert place("", website_url="https://acme.us/") is True


def test_the_address_goes_under_the_opt_out_line_once(monkeypatch):
    monkeypatch.setattr(settings, "OUTREACH_UNSUBSCRIBE_TEXT", "")
    body = _append_unsubscribe_footer("Hi", ADDRESS)
    assert body.startswith("Hi\n\n--\nReply 'unsubscribe'") and body.endswith("\n" + ADDRESS)
    assert _append_unsubscribe_footer(body, ADDRESS) == body
    assert ADDRESS not in _append_unsubscribe_footer("Hi")


@pytest.fixture
def mail(client, session_factory, monkeypatch):
    sent = []

    async def fake_send(**kw):
        sent.append(kw)
        return SendResult(provider="gmail", message_id="m1", from_email="a@gmail.com")

    async def yes(*a, **k):
        return True

    monkeypatch.setattr("app.api.agency.send_outreach_email", fake_send)
    monkeypatch.setattr("app.api.agency._verify_recipient_mx", yes)

    def send(context, address="", country=None, body="b"):
        async def store():
            async with session_factory() as db:
                lead = Lead(title="Acme", url="https://acme.example/post", source="YC Directory", contact_email="jo@acme.example",
                            raw_context=context, country=country, email_status="valid", email_checked_for="jo@acme.example")
                db.add_all([lead, OutreachProfile(sender_name="Al", work_samples=[], postal_address=address)])
                await db.commit()
                return lead.id
        lead_id = asyncio.run(store())
        draft = client.post(f"/leads/{lead_id}/outreach", json={"step_number": 1, "channel": "email", "subject": "s", "body": body}).json()
        return lead_id, lambda: client.post(f"/outreach/{draft['id']}/send", json={"provider": "auto"})

    return sent, send


def test_a_us_email_waits_for_the_address(mail, client):
    sent, send = mail
    lead_id, go = send("Austin, TX")
    answer = go()
    assert answer.status_code == 400 and "postal address" in answer.json()["detail"] and not sent
    assert client.get(f"/leads/{lead_id}/email-footer").json() == {"american": True, "postal_address": "", "missing": True}
    assert client.patch(f"/leads/{lead_id}", json={"country": "Canada"}).status_code == 200
    assert go().status_code == 200 and "postal_address" not in sent[0]


def test_a_us_email_carries_the_address(mail):
    sent, send = mail
    _, go = send("Austin, TX", ADDRESS)
    assert go().status_code == 200 and sent[0]["postal_address"] == ADDRESS


@pytest.mark.parametrize("saved", ["", ADDRESS])
def test_an_address_typed_into_the_message_counts(mail, saved):
    sent, send = mail
    _, go = send("Austin, TX", saved, body="Hi Jo,\n\nWorth a chat?\n\nAcme Films, 12 Lake Road, Pune 411001, India")
    assert go().status_code == 200 and "postal_address" not in sent[0]


def test_numbers_in_the_text_are_no_address():
    assert not has_address("Hi,\n\nYou saved 12000 routes, nice. Worth a chat?")
    assert not has_address("") and has_address("Hi\n\n" + ADDRESS)


@pytest.mark.parametrize("context, country", [("Pune, India", None), ("Austin, TX", "India")])
def test_other_emails_do_not(mail, context, country):
    sent, send = mail
    _, go = send(context, ADDRESS, country)
    assert go().status_code == 200 and "postal_address" not in sent[0]


@pytest.fixture
def claude(client, monkeypatch):
    monkeypatch.setattr(settings, "MCP_ACCESS_KEY", SecretStr("k" * 40))

    def tool(name, **args):
        body = {"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": name, "arguments": args}}
        out = client.post("/mcp", json=body, headers={"Authorization": "Bearer " + "k" * 40}).json()["result"]
        text = out["content"][0]["text"]
        return out["isError"], text if out["isError"] else json.loads(text)

    return tool


def test_claude_saves_the_profile_and_gets_a_plan(claude, client):
    _, plan = claude("plan_lead_search")
    assert len(plan["business"]["missing"]) == 3 and plan["rules"] and plan["steps"]
    failed, saved = claude("save_business_profile", what_we_sell="Films", website_url="acme-films.com")
    assert not failed and saved["website_url"] == "https://acme-films.com" and len(saved["missing"]) == 2
    claude("save_business_profile", who_we_help="Startups")
    _, plan = claude("plan_lead_search")
    assert plan["business"]["what_we_sell"] == "Films" and plan["business"]["who_we_help"] == "Startups"
    assert client.get("/business-profile").json()["what_we_sell"] == "Films"
    assert claude("save_business_profile", what_we_sell="x" * 801)[0] and claude("save_business_profile")[0]


def found(n, **kw):
    return {"company_name": f"Firm{n}", "website_url": f"https://firm{n}films.com", "source": "Web search",
            "source_url": f"https://news-films.com/{n}", "signal_type": "funding", **kw}


def test_a_web_search_lead_needs_its_page_and_no_member_site(claude):
    assert claude("add_lead", **found(1, source_url=""))[0]
    assert claude("add_lead", **found(1, source_url="https://www.linkedin.com/in/jo"))[0]
    failed, saved = claude("add_lead", **found(1, contact_social_url="https://www.linkedin.com/company/firm1"))
    assert not failed and saved["outcome"] == "created"
    # What the owner adds by hand keeps the old rules.
    assert not claude("add_lead", company_name="Own", website_url="own-films.com", source_url="https://x.com/own/status/1")[0]


def test_one_site_is_not_copied(claude):
    _, rows = claude("add_leads_bulk", leads=[found(n) for n in range(LEADS_PER_SITE_A_DAY + 2)])
    assert [r["outcome"] for r in rows] == ["created"] * LEADS_PER_SITE_A_DAY + ["invalid"] * 2
    failed, text = claude("add_lead", **found(90))
    assert failed and "limit" in text
    assert not claude("add_lead", **found(91, source_url="https://firm91films.com/news"))[0]
    assert not claude("add_lead", **found(92, source_url="https://other-films.com/a"))[0]


def test_the_scoring_reads_the_profile():
    assert business_brief(None) == ""
    brief = business_brief(BusinessProfile(what_we_sell="Films", who_we_help="Startups", why_they_buy="", avoid="Casinos"))
    assert brief == "What we sell: Films\nWho we help: Startups\nNot for us: Casinos\n"
