"""The day's emails, one by one, and what came of them. Nothing here sends: each email goes out through
POST /outreach/{id}/send, when the owner presses Send on it."""

from collections import Counter
from datetime import datetime, timezone

from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.agency import (
    _check_duplicate_company_send, _ensure_not_suppressed, draft_fields, draft_rows, has_booked, has_replied, has_won,
    outgoing_email, sent_today_count,
)
from app.core.auth import require_api_access
from app.core.config import settings
from app.db.models import Lead, OutreachLog
from app.db.session import get_db
from app.schemas.lead import is_sendable_email, TodayEmail, TodayResponse
from app.services.drafts import end_of_today, INDIA, india_day, WENT_OUT
from app.services.email_check import EmailVerdict
from app.services.mailer import gmail_senders, mail_readiness
from app.services.outreach_profile import load_profile
from app.services.places import NO_ADDRESS

router = APIRouter(tags=["Sending"], dependencies=[Depends(require_api_access)])


async def _problem(db: AsyncSession, log: OutreachLog, lead: Lead, address_missing: bool, now: datetime) -> str | None:
    """What Send would refuse this email for, as far as Beakon knows without asking another server."""
    if not lead.contact_email:
        return "No email address for this lead yet."
    if not is_sendable_email(lead.contact_email):
        return f"{lead.contact_email} isn't an address Beakon can send to."
    if address_missing:
        return NO_ADDRESS
    recipient = lead.contact_email.strip().lower()
    if lead.email_status and lead.email_checked_for == recipient:
        verdict = EmailVerdict(lead.email_status, "reoon")
        if verdict.blocked:
            return f"{verdict.note} Find another address for this lead."
    try:
        await _ensure_not_suppressed(db, recipient)
        await _check_duplicate_company_send(db, lead, recipient, log.step_number, now)
    except HTTPException as refused:
        return str(refused.detail)
    return None


@router.get("/outreach/today", response_model=TodayResponse)
async def todays_emails(db: AsyncSession = Depends(get_db)):
    """Emails planned for today in India, and those of earlier days that were not sent."""
    now = datetime.now(timezone.utc)
    profile = await load_profile(db)
    today = now.astimezone(INDIA).date()
    emails = []
    for log, lead, already_sent in await draft_rows(db, OutreachLog.channel == "email", OutreachLog.planned_at < end_of_today(now)):
        email = await outgoing_email(db, log, lead, profile)
        emails.append(TodayEmail(
            **draft_fields(log, lead, already_sent), from_email=email.from_email, final_subject=email.subject, final_text=email.text,
            version=email.version, days_late=max(0, (today - log.planned_at.astimezone(INDIA).date()).days),
            problem=await _problem(db, log, lead, email.address_missing, now),
        ))
    senders = gmail_senders() if mail_readiness()["sends_with"] == "gmail" else []
    return TodayResponse(
        day=today.isoformat(), sent_today=await sent_today_count(db, now), daily_cap=settings.OUTREACH_DAILY_CAP,
        choose_sender=len(senders) > 1 and (profile is None or profile.default_from not in senders), emails=emails,
    )


@router.get("/outreach/status")
async def outreach_status(days: int = Query(30, ge=1, le=366), db: AsyncSession = Depends(get_db)):
    """Sent, bounced, replied, booked and won: in total, and for each of the last days on which something happened (India time).

    Sent and bounced count messages, on every channel. Replied, booked and won count leads, by the same rules as
    /outreach/conversion. What happened before Beakon kept a date is in the total and counted under "undated"."""
    names = ("sent", "bounced", "replied", "booked", "won")
    totals, dated = Counter(), Counter()
    by_day: dict[str, Counter] = {}

    def add(name: str, when: datetime | None) -> None:
        totals[name] += 1
        if when is not None:
            dated[name] += 1
            by_day.setdefault(india_day(when), Counter())[name] += 1

    first_reply: dict[int, datetime] = {}
    emails = 0
    for lead_id, channel, status, sent_at, bounced_at, replied_at in await db.execute(
        select(OutreachLog.lead_id, OutreachLog.channel, OutreachLog.status, OutreachLog.sent_at, OutreachLog.bounced_at, OutreachLog.replied_at)
        .where(OutreachLog.status.in_(WENT_OUT))
    ):
        add("sent", sent_at)
        emails += channel == "email"
        if status == "bounced":
            add("bounced", bounced_at)
        if status in ("replied", "positive_reply") and replied_at is not None:
            first_reply[lead_id] = min(replied_at, first_reply.get(lead_id, replied_at))
    for lead_id, replied, booked, won, booked_at, won_at in await db.execute(
        select(Lead.id, has_replied(), has_booked(), has_won(), Lead.booked_at, Lead.won_at).where(has_replied() | has_booked() | has_won())
    ):
        if replied:
            add("replied", first_reply.get(lead_id))
        if booked:
            add("booked", booked_at)
        if won:
            add("won", won_at)

    today = datetime.now(INDIA).date()
    return {
        "totals": {**{name: totals[name] for name in names}, "sent_emails": emails},
        "undated": {name: totals[name] - dated[name] for name in names},
        "days": [
            {"day": day, **{name: by_day[day][name] for name in names}}
            for day in sorted(by_day, reverse=True) if (today - datetime.fromisoformat(day).date()).days < days
        ],
    }
