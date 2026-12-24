"""Leads somebody found themselves (Claude, the Add lead form, a CSV): stored once, scored like the rest.

Nothing here sends anything. DM drafts stay on the lead, not in the outreach queue, so no send button reaches them."""

import asyncio
import logging
import re
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from datetime import datetime, timezone
from urllib.parse import urlsplit

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.filters import company_domain
from app.db.models import Lead, RadarConfig
from app.schemas.lead import NOTES_MAX_LENGTH, TAGS_MAX_COUNT, TEXT_MAX_LENGTH, URL_MAX_LENGTH, AddedLeadCreate, clean_context
from app.services.enrichment import ADDED_URL_PREFIX
from app.services.pitch_rules import reveals_source
from app.services.radar import rescore_lead
from app.services.scorer import ProgressionEngine, extract_skill_tags, is_funding_signal

logger = logging.getLogger(__name__)

ADDED_NOTE = "Added by research: "
# The tags the scorer reads for each kind of signal. "yc" is added only when the text names Y Combinator.
SIGNAL_TAGS: dict[str, tuple[str, ...]] = {
    "funding": ("vc_funding", "funded"),
    "launch": ("launch",),
    "hiring": ("hiring",),
    "accelerator": ("accelerator", "funded"),
    "press": ("press",),
    "other": (),
}
YC_RE = re.compile(r"\by\s?combinator\b|\byc\b", re.IGNORECASE)
COMPANY_SUFFIXES = frozenset({"inc", "llc", "ltd", "limited", "pvt", "gmbh", "corp", "corporation", "plc", "bv", "srl", "sas"})
SOCIAL_HOSTS = {"twitter.com": "x.com", "fb.com": "facebook.com"}
DETAIL_FIELDS = ("contact_name", "contact_role", "signal_type", "signal_summary", "source_url", "country", "city", "gap", "pitch_opener")
MAX_DM_DRAFTS = 20

# One at a time: two copies of a lead that arrive together must not both find nothing stored.
store_lock = asyncio.Lock()


def social_key(url: str | None) -> str | None:
    """One profile however its link was copied: no scheme, country or mobile host, query or trailing slash."""
    try:
        parts = urlsplit((url or "").strip().lower())
        host = (parts.hostname or "").rstrip(".")
    except ValueError:
        return None
    path = parts.path.rstrip("/")
    if not host or not path:
        return None  # a bare linkedin.com is nobody's profile
    host = re.sub(r"^(?:www|m|mobile)\.", "", host)
    if host.endswith(".linkedin.com"):
        host = "linkedin.com"
    query = f"?{parts.query}" if path == "/profile.php" else ""  # Facebook's old links name the person only there
    return f"{SOCIAL_HOSTS.get(host, host)}{path}{query}"


def company_key(name: str | None) -> str | None:
    words = re.findall(r"[^\W_]+", (name or "").casefold())
    while len(words) > 1 and words[-1] in COMPANY_SUFFIXES:
        words.pop()
    return " ".join(words) or None


def lead_keys(website_url: str | None, email: str | None, social: str | None, company: str | None) -> dict[str, str | None]:
    """What a lead is recognised by, in the order it is asked."""
    return {
        "domain": company_domain(website_url),
        "email": (email or "").strip().lower() or None,
        "social_url": social_key(social),
        "company_name": company_key(company),
    }


class LeadIndex:
    """Every stored lead by site, email, profile and name. Read once per request and kept up to date within it."""

    def __init__(self) -> None:
        self.known: dict[tuple[str, str], int] = {}

    @classmethod
    async def load(cls, db: AsyncSession) -> "LeadIndex":
        index = cls()
        rows = (await db.execute(select(
            Lead.id, Lead.website_url, Lead.contact_email, Lead.contact_social_url, Lead.company_name, Lead.status,
        ).order_by(Lead.id))).all()
        for row in sorted(rows, key=lambda r: r.status == "archived"):  # a live lead is a better answer than an archived one
            index.add(row.id, row.website_url, row.contact_email, row.contact_social_url, row.company_name)
        return index

    def add(self, lead_id: int, website_url: str | None, email: str | None, social: str | None, company: str | None) -> None:
        for kind, key in lead_keys(website_url, email, social, company).items():
            if key:
                self.known.setdefault((kind, key), lead_id)

    def find(self, lead_in: AddedLeadCreate) -> tuple[int, str] | None:
        keys = lead_keys(lead_in.website_url, lead_in.contact_email, lead_in.contact_social_url, lead_in.company_name)
        for kind, key in keys.items():
            if key and (kind, key) in self.known:
                return self.known[kind, key], kind
        return None


@dataclass
class AddResult:
    lead: Lead
    outcome: str  # "created", "existing" or "merged"
    matched_on: str | None = None
    merged_fields: list[str] = field(default_factory=list)
    research_queued: bool = False
    warnings: list[str] = field(default_factory=list)


def _signal_title(lead_in: AddedLeadCreate) -> str:
    summary = lead_in.signal_summary or ""
    title = f"{lead_in.company_name}: {summary}" if summary else lead_in.company_name
    if lead_in.signal_type == "funding" and not is_funding_signal(title):
        title = f"{lead_in.company_name} raised funding" + (f": {summary}" if summary else "")
    return title[:TEXT_MAX_LENGTH]


def _signal_tags(lead_in: AddedLeadCreate) -> list[str]:
    tags = list(lead_in.tags) + list(SIGNAL_TAGS.get(lead_in.signal_type or "other", ()))
    if YC_RE.search(lead_in.signal_summary or ""):
        tags.append("yc")
    return list(dict.fromkeys(tags))[:TAGS_MAX_COUNT]


def _context(lead_in: AddedLeadCreate) -> str | None:
    place = ", ".join(p for p in (lead_in.city, lead_in.country) if p)
    return clean_context(" | ".join(p for p in (place, lead_in.signal_summary, lead_in.gap) if p))


def _details(lead_in: AddedLeadCreate) -> dict:
    found = {name: getattr(lead_in, name) for name in DETAIL_FIELDS if getattr(lead_in, name)}
    if lead_in.dm_drafts:
        found["dm_drafts"] = [draft.model_dump() for draft in lead_in.dm_drafts]
    return found


async def _free_url(db: AsyncSession, lead_in: AddedLeadCreate) -> str:
    """`leads.url` is unique: the page the signal was read on, else the site or profile, else a name of our own
    (one article can be the source of five leads). The page itself is always kept in the details."""
    for url in (lead_in.source_url, lead_in.website_url, lead_in.contact_social_url):
        if url and len(url) <= URL_MAX_LENGTH:
            if (await db.execute(select(Lead.id).where(Lead.url == url))).scalar_one_or_none() is None:
                return url
    return f"{ADDED_URL_PREFIX}{time.time_ns()}"


def _note_addition(lead: Lead, summary: str | None) -> None:
    if not summary:
        return
    note = f"{ADDED_NOTE}{summary}"[:120]
    rest = [r for r in (lead.score_rationale or []) if r != note]
    lead.score_rationale = [*rest[:1], note, *rest[1:]][:8]


def _score(lead: Lead, config: RadarConfig, summary: str | None) -> None:
    rescore_lead(lead, config, ProgressionEngine())
    _note_addition(lead, summary)


def _different_sites(lead: Lead, lead_in: AddedLeadCreate) -> bool:
    ours, theirs = company_domain(lead.website_url), company_domain(lead_in.website_url)
    return bool(ours and theirs and ours != theirs)


def _merge(lead: Lead, lead_in: AddedLeadCreate, warnings: list[str]) -> list[str]:
    """Fill what is empty and append notes and DM drafts. What is there is never replaced, nor the stage changed."""
    filled: list[str] = []
    fresh = {
        "company_name": lead_in.company_name,
        "website_url": lead_in.website_url,
        "contact_email": lead_in.contact_email,
        "contact_social_url": lead_in.contact_social_url,
        "published_at": lead_in.signal_date,
        "raw_context": _context(lead_in),
        "tech_stack": _signal_tags(lead_in),
    }
    names = {"published_at": "signal_date", "tech_stack": "tags", "raw_context": None}
    for name, value in fresh.items():
        if value and not getattr(lead, name):
            setattr(lead, name, value)
            if names.get(name, name):
                filled.append(names.get(name, name))
            if name == "contact_email":
                lead.email_source, lead.mx_verified, lead.mx_checked_at = "manual", False, None

    details = dict(lead.added_details or {})
    for name in DETAIL_FIELDS:
        value = getattr(lead_in, name)
        if value and not details.get(name):
            details[name] = value
            filled.append(name)
    drafts = list(details.get("dm_drafts") or [])
    new_drafts = [d for d in (draft.model_dump() for draft in lead_in.dm_drafts) if d not in drafts]
    if len(drafts) + len(new_drafts) > MAX_DM_DRAFTS:
        warnings.append(f"A lead keeps {MAX_DM_DRAFTS} DM drafts: the rest were left out.")
        new_drafts = new_drafts[:max(0, MAX_DM_DRAFTS - len(drafts))]
    if new_drafts:
        details["dm_drafts"] = drafts + new_drafts
        filled.append("dm_drafts")
    if details != (lead.added_details or {}):
        lead.added_details = details

    notes = lead.notes or ""
    if lead_in.notes and lead_in.notes not in notes:
        joined = f"{notes}\n\n{lead_in.notes}" if notes else lead_in.notes
        if len(joined) > NOTES_MAX_LENGTH:
            warnings.append(f"Notes hold {NOTES_MAX_LENGTH} characters: the new note was left out.")
        else:
            lead.notes = joined
            filled.append("notes")
    return filled


async def add_lead(db: AsyncSession, lead_in: AddedLeadCreate, index: LeadIndex, config: RadarConfig) -> AddResult:
    """Store one lead, or find the one already stored. The caller holds `store_lock` and commits."""
    warnings = []
    if any(reveals_source(text) for text in (lead_in.pitch_opener, *(d.text for d in lead_in.dm_drafts))):
        warnings.append("The pitch opener or a DM draft says how the lead was found. Reword it before it is used.")

    match = index.find(lead_in)
    if match:
        lead = (await db.execute(select(Lead).where(Lead.id == match[0]))).scalar_one()
        result = AddResult(lead, "existing", matched_on=match[1], warnings=warnings)
        if not lead_in.merge:
            return result
        if match[1] == "company_name" and _different_sites(lead, lead_in):
            # Two companies can share a name: one's address must not end up on the other's lead.
            warnings.append("Same name but a different website, so nothing was merged. Check whether it is the same company.")
            return result
        result.merged_fields = _merge(lead, lead_in, warnings)
        if result.merged_fields:
            result.outcome = "merged"
            _score(lead, config, lead_in.signal_summary)
    else:
        title = _signal_title(lead_in)
        lead = Lead(
            title=title,
            url=await _free_url(db, lead_in),
            source=lead_in.source,
            company_name=lead_in.company_name,
            website_url=lead_in.website_url,
            contact_email=lead_in.contact_email,
            email_source="manual" if lead_in.contact_email else None,
            contact_social_url=lead_in.contact_social_url,
            raw_context=_context(lead_in),
            published_at=lead_in.signal_date,
            tech_stack=extract_skill_tags(title, _signal_tags(lead_in), TAGS_MAX_COUNT),
            notes=lead_in.notes or None,
            status=lead_in.status,
            added_details=_details(lead_in),
        )
        _score(lead, config, lead_in.signal_summary)
        db.add(lead)
        result = AddResult(lead, "created", warnings=warnings)

    if lead_in.research:
        lead.research_requested_at = datetime.now(timezone.utc)
        result.research_queued = True
    await db.flush()
    index.add(lead.id, lead.website_url, lead.contact_email, lead.contact_social_url, lead.company_name)
    return result


class ResearchQueue:
    """Researches the leads marked `research_requested_at`, oldest first and one at a time: a small server can't
    read fifty sites at once. The marks are in the database, so a restart goes on where it stopped."""

    def __init__(self) -> None:
        self.task: asyncio.Task | None = None
        self.asked = False

    def start(self, sessions: Callable[[], AsyncSession], research: Callable[[AsyncSession, Lead], Awaitable[object]]) -> None:
        self.asked = True
        if self.task is None or self.task.done():
            self.task = asyncio.create_task(self._run(sessions, research))

    async def _run(self, sessions, research) -> None:
        while self.asked:
            self.asked = False
            try:
                await drain_research(sessions, research)
            except Exception as error:
                logger.error("Research queue stopped: %s", type(error).__name__)


async def drain_research(sessions, research) -> int:
    done = 0
    while True:
        async with sessions() as db:
            lead = (await db.execute(
                select(Lead).where(Lead.research_requested_at.is_not(None)).order_by(Lead.research_requested_at, Lead.id).limit(1)
            )).scalar_one_or_none()
            if lead is None:
                return done
            lead_id = lead.id
            lead.research_requested_at = None  # taken off first: a site that brings the app down is not read forever
            await db.commit()
            try:
                await research(db, lead)
            except Exception as error:
                logger.warning("Queued research of lead %d failed: %s", lead_id, type(error).__name__)
            done += 1


research_queue = ResearchQueue()
