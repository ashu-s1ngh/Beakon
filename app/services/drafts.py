"""Drafts waiting to be sent: when they are planned for, which one of a step counts, and which are closed.

One draft per lead, channel and step waits at a time. A newer one makes the older "replaced", an email the owner sent
themselves makes it "closed". Both keep their text and can't be sent."""

from datetime import datetime, time, timedelta, timezone
import hashlib
import re

from sqlalchemy import func, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import OutreachLog

# Asia/Kolkata: half past five ahead of UTC, all year.
INDIA = timezone(timedelta(hours=5, minutes=30), "Asia/Kolkata")
# What went out, whatever became of it.
WENT_OUT = ("sent", "replied", "positive_reply", "bounced")
MANUAL_SUBJECT = "Email from my own inbox"


def india_day(when: datetime) -> str:
    return when.astimezone(INDIA).date().isoformat()


def end_of_today(now: datetime) -> datetime:
    return datetime.combine(now.astimezone(INDIA).date() + timedelta(days=1), time(), INDIA)


async def replace_older_drafts(db: AsyncSession, lead_id: int, step_number: int, channel: str) -> datetime | None:
    """Called before a new draft is stored. Gives the planned time of the one it replaces, so the new text keeps it."""
    same = (
        OutreachLog.lead_id == lead_id, OutreachLog.step_number == step_number,
        OutreachLog.channel == channel, OutreachLog.status == "draft",
    )
    planned = (await db.execute(
        select(OutreachLog.planned_at).where(*same, OutreachLog.planned_at.is_not(None)).order_by(OutreachLog.id.desc()).limit(1)
    )).scalar_one_or_none()
    await db.execute(update(OutreachLog).where(*same).values(status="replaced"))
    return planned


async def has_newer_draft(db: AsyncSession, log: OutreachLog) -> bool:
    return (await db.execute(
        select(OutreachLog.id).where(
            OutreachLog.lead_id == log.lead_id, OutreachLog.step_number == log.step_number,
            OutreachLog.channel == log.channel, OutreachLog.status == "draft", OutreachLog.id > log.id,
        ).limit(1)
    )).scalar_one_or_none() is not None


async def close_drafts(db: AsyncSession, lead_id: int, step_number: int) -> None:
    """The owner sent this step from their own inbox. An earlier step can't be sent any more either."""
    await db.execute(
        update(OutreachLog)
        .where(
            OutreachLog.lead_id == lead_id, OutreachLog.channel == "email", OutreachLog.status == "draft",
            OutreachLog.step_number <= step_number,
        )
        .values(status="closed")
    )


def _plain(text: str | None) -> str:
    return " ".join((text or "").split()).lower()


async def already_recorded(
    db: AsyncSession, lead_id: int, *, recipient: str | None, when: datetime, step_number: int | None, subject: str, body: str,
) -> OutreachLog | None:
    """The stored email that a hand-made log is about, if there is one: Beakon sent it, or it was logged before.

    The same address, and the same step or text. A reply in the thread has the same "Re:" subject each time, so that
    counts for one day only. With no subject to compare, an email of the same day is the same one."""
    rows = (await db.execute(
        select(OutreachLog)
        .where(OutreachLog.lead_id == lead_id, OutreachLog.channel == "email", OutreachLog.status.in_(WENT_OUT))
        .order_by(OutreachLog.id.desc())
    )).scalars().all()
    subject, body = _plain(subject), _plain(body)
    for row in rows:
        if recipient and row.recipient_email and row.recipient_email.lower() != recipient:
            continue
        if step_number is not None:
            if row.step_number == step_number:
                return row
            continue
        if body and body == _plain(row.body):
            return row
        same_day = india_day(row.sent_at or row.created_at) == india_day(when)
        stored = _plain(row.subject)
        if subject and stored and stored != MANUAL_SUBJECT.lower():
            if subject == stored and (same_day or not subject.startswith("re:")):
                return row
        elif same_day:
            return row
    return None


async def last_sent_steps(db: AsyncSession, lead_ids: list[int]) -> dict[int, int]:
    """The highest email step that went out, for each of these leads. A bounced one can be sent again."""
    if not lead_ids:
        return {}
    rows = await db.execute(
        select(OutreachLog.lead_id, func.max(OutreachLog.step_number))
        .where(
            OutreachLog.lead_id.in_(lead_ids), OutreachLog.channel == "email",
            OutreachLog.status.in_(("sent", "replied", "positive_reply")),
        )
        .group_by(OutreachLog.lead_id)
    )
    return {lead_id: step for lead_id, step in rows}


def text_version(to: str, subject: str, text: str) -> str:
    """A short mark of what a card shows. Send gives it back, so an email changed since then does not go out unseen."""
    return hashlib.sha256("\0".join((to, subject, text)).encode()).hexdigest()[:16]


def without_re(subject: str | None) -> str:
    return re.sub(r"^(?:re:\s*)+", "", (subject or "").strip(), flags=re.IGNORECASE)
