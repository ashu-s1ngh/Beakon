"""Clearing out useless leads: which ones could go and why, and deleting them for good.

A lead anybody worked on is never offered: contacted or further, marked qualified, with any message, a note, a reminder,
a teammate or an estimate on it, or added by hand or by Claude. What is deleted leaves its address behind
(`removed_leads`), so the next scan doesn't bring it back."""

from collections import defaultdict
from dataclasses import dataclass
from datetime import datetime, timedelta

from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.filters import site_key
from app.db.models import Lead, OutreachLog, RemovedLead
from app.services.added_leads import company_key

UNTOUCHED = ("new", "archived", "lost")
STALE_DAYS = 14  # as the dashboard's Active list; a YouTube channel stays a lead for longer
STALE_DAYS_YOUTUBE = 30
CHUNK = 500  # ids in one statement: SQLite takes a limited number of values
REASONS = ("low", "duplicate", "dismissed", "stale")


@dataclass(frozen=True)
class Candidate:
    lead: Lead
    reason: str


def _untouched(lead: Lead, written_to: set[int]) -> bool:
    return (
        lead.status in UNTOUCHED and lead.id not in written_to and lead.added_details is None
        and not (lead.notes or "").strip() and lead.next_follow_up_at is None and lead.assigned_to_id is None
        and lead.estimated_value is None and lead.research_requested_at is None and lead.email_source != "manual"
    )


def _doubles(leads: list[Lead], free: set[int]) -> set[int]:
    """The leads that repeat a company also stored in a better copy. Two companies may share a name, so a name counts
    only when at most one website is known for it."""
    groups = defaultdict(list)
    for lead in leads:
        if site := site_key(lead.website_url):
            groups["site", site].append(lead)
    named = defaultdict(list)
    for lead in leads:
        if name := company_key(lead.company_name):
            named[name].append(lead)
    for name, same in named.items():
        if len({site_key(lead.website_url) for lead in same} - {None}) <= 1:
            groups["name", name] = same
    found: set[int] = set()
    for same in groups.values():
        left = [lead for lead in same if lead.id not in found]
        # The copy somebody worked on stays, then the best scored, then the one with a contact, then the oldest.
        left.sort(key=lambda x: (x.id in free, -(x.radar_score or 0), not x.contact_email, x.id))
        found |= {lead.id for lead in left[1:] if lead.id in free}
    return found


async def find_useless(db: AsyncSession, now: datetime, below: int) -> tuple[list[Candidate], int]:
    """The leads that could go, each with its first reason, and how many are kept because somebody worked on them."""
    leads = list((await db.execute(select(Lead).order_by(Lead.id))).scalars())
    written_to = set((await db.execute(select(OutreachLog.lead_id))).scalars())
    free = {lead.id for lead in leads if _untouched(lead, written_to)}
    doubles = _doubles([lead for lead in leads if lead.status not in ("archived", "lost") or lead.id not in free], free)
    found = []
    for lead in leads:
        if lead.id not in free:
            continue
        days = STALE_DAYS_YOUTUBE if "youtube" in lead.source.lower() else STALE_DAYS
        if lead.status in ("archived", "lost"):
            found.append(Candidate(lead, "dismissed"))
        elif lead.radar_score is not None and lead.radar_score < below:
            found.append(Candidate(lead, "low"))
        elif lead.id in doubles:
            found.append(Candidate(lead, "duplicate"))
        elif now - (lead.news_at or lead.created_at) > timedelta(days=days):
            found.append(Candidate(lead, "stale"))
    return found, len(leads) - len(free)


async def remember_removed(db: AsyncSession, leads: list[Lead]) -> None:
    known: set[str] = set()
    for start in range(0, len(leads), CHUNK):
        urls = [lead.url for lead in leads[start:start + CHUNK]]
        known |= set((await db.execute(select(RemovedLead.url).where(RemovedLead.url.in_(urls)))).scalars())
    db.add_all(RemovedLead(url=lead.url, site=(site_key(lead.website_url) or "")[:255] or None) for lead in leads if lead.url not in known)


async def delete_leads(db: AsyncSession, ids: list[int]) -> int:
    """Delete those of `ids` that nobody worked on, also not since the list was shown. Returns how many went."""
    gone: list[Lead] = []
    for start in range(0, len(ids), CHUNK):
        part = ids[start:start + CHUNK]
        written_to = set((await db.execute(select(OutreachLog.lead_id).where(OutreachLog.lead_id.in_(part)))).scalars())
        rows = (await db.execute(select(Lead).where(Lead.id.in_(part)))).scalars()
        gone += [lead for lead in rows if _untouched(lead, written_to)]
    await remember_removed(db, gone)
    for start in range(0, len(gone), CHUNK):
        await db.execute(delete(Lead).where(Lead.id.in_([lead.id for lead in gone[start:start + CHUNK]])))
    await db.commit()
    return len(gone)
