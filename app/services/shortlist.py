"""The daily shortlist: after a scan Beakon researches its own best leads, one at a time, and shows up to five that are
ready to pitch. Ready means all of: a site that was read and is this company's (company_match.py), a contact with the page that shows it,
a reason to write now, and a pitch written for that company. A lead that misses one is left out, so the list may be
short. It runs on Beakon's own AI keys alone, and never sends anything.

Nothing is stored but `leads.shortlist_checked_at`: the list is worked out from the leads each time it is asked for,
and the marks let the work stop when the host sleeps and go on after it wakes."""

import asyncio
from collections import Counter
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
import json
import logging
import re
from urllib.parse import urlsplit

from sqlalchemy import func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.core.filters import host_matches_company, site_key
from app.db.models import Lead, OutreachLog, SuppressedEmail, UNSENT_STATUSES
from app.services.company_news import recent_news
from app.services.added_leads import research_queue
from app.services.contacts import seniority
from app.services.email_check import BLOCKED, DISPOSABLE_DOMAINS
from app.services.pitch_rules import is_template_pitch, reveals_source
from app.services.scorer import PAID_REQUEST_TAG

logger = logging.getLogger(__name__)

SHORTLIST_SIZE = 5
MIN_SCORE = 60
LEAD_DAYS = 14  # untouched leads leave the dashboard's Active list after this
DAY = timedelta(hours=24)
RETRY_NO_AI = timedelta(hours=6)
RETRY_NO_SITE = timedelta(days=3)
RESEARCH_SECONDS = 120
NO_AI_STOP = 2  # research in a row without an answer from any model: the quota is used up, so stop for now
# How long each reason to write stays a reason, in days since the signal. New money is spent over months.
REASONS: tuple[tuple[str, frozenset[str], str, int], ...] = (
    ("asking", frozenset({PAID_REQUEST_TAG}), "Asking for this work now", 21),
    ("launch", frozenset({"launch"}), "Just launched", 30),
    ("funding", frozenset({"vc_funding", "funded"}), "New funding", 90),
    ("hiring", frozenset({"hiring"}), "Hiring", 30),
)
# Inboxes nobody buys from. info@ and hello@ stay: for a small company they are often the only address.
WRONG_INBOXES = frozenset({
    "support", "help", "billing", "legal", "privacy", "security", "abuse", "press", "media", "careers", "jobs", "hr",
    "recruiting", "talent", "dpo", "gdpr", "compliance", "accounts", "invoices", "webmaster", "postmaster",
    "grievance", "grievances", "complaints", "returns", "orders",
})
# Also as a part of the name: a shop's only address was once "uaecustomercare@".
CARE_INBOX_RE = re.compile(r"support|customer|service|helpdesk|(?:^|we|[._-])care$|no-?reply")
GREETING_RE = re.compile(r"^\s*(?:hi|hey|hello|dear)\s+([^\s,.!:;]+)", re.IGNORECASE)
GREET_ANYONE = frozenset({"there", "team", "everyone", "folks", "all", "both", "the"})
PLACEHOLDER_RE = re.compile(r"\[[^\]\n]{1,40}\]|\{[^}\n]{1,40}\}|<[a-z][^>\n]{0,30}>", re.IGNORECASE)


@dataclass(frozen=True)
class Reason:
    kind: str
    label: str
    signal: str
    date: datetime
    dated: bool  # False: the source gave no date, so `date` is when Beakon found it
    url: str


@dataclass(frozen=True)
class Contact:
    kind: str  # email, linkedin or x
    value: str
    name: str | None
    role: str | None
    proof: str
    proof_url: str | None


@dataclass(frozen=True)
class Pick:
    lead: Lead
    reason: Reason
    contact: Contact
    pitch: str
    summary: str


@dataclass
class Shortlist:
    ready: list[Pick] = field(default_factory=list)
    queue: list[Lead] = field(default_factory=list)  # to research, best first
    checked: int = 0  # researched for the list in the last 24 hours
    missed: Counter = field(default_factory=Counter)  # of those, what kept the others off it


def dossier_of(lead: Lead) -> dict:
    try:
        data = json.loads(lead.enrichment_json or "")
    except ValueError:
        return {}
    return data if isinstance(data, dict) else {}


def reason_now(lead: Lead, now: datetime) -> Reason | None:
    tags = set(lead.tech_stack or [])
    date = lead.published_at or lead.created_at
    for kind, wanted, label, days in REASONS:
        if tags & wanted and now - date <= timedelta(days=days):
            return Reason(kind, label, lead.title, date, lead.published_at is not None, lead.url)
    if news := recent_news(lead, now):
        item, found = news[0]
        label = next(label for kind, _, label, _ in REASONS if kind == item["kind"])
        return Reason(item["kind"], label, item["title"], found, True, item["url"])
    return None


def _is_theirs(domain: str, site_host: str, company: str | None) -> bool:
    return bool(domain) and (
        domain == site_host or site_host.endswith(f".{domain}") or host_matches_company(domain, company)
    )


def _dicts(value: object) -> list[dict]:
    return [v for v in value if isinstance(v, dict)] if isinstance(value, list) else []


def pick_contact(lead: Lead, dossier: dict, suppressed: frozenset[str] = frozenset()) -> Contact | None:
    """Who to write to, with where it was seen: an address at the company's own domain that takes mail, else a decision
    maker's own profile. A guessed address, another company's or a support inbox doesn't count."""
    people = _dicts(dossier.get("people"))
    if lead.email_source == "manual" and lead.contact_email and lead.contact_email.lower() not in suppressed:
        return Contact("email", lead.contact_email.lower(), None, None, "Added by you", None)

    site_host = (urlsplit(dossier.get("website_url") or "").hostname or "").removeprefix("www.")
    found = _dicts(dossier.get("contact_emails"))
    found.sort(key=lambda e: e.get("email") != dossier.get("contact_email"))  # research's own choice first
    for entry in found:
        email = str(entry.get("email") or "").lower()
        local, _, domain = email.rpartition("@")
        if (
            not local or not entry.get("page") or local in WRONG_INBOXES or CARE_INBOX_RE.search(local) or email in suppressed
            or domain in DISPOSABLE_DOMAINS or not _is_theirs(domain, site_host, lead.company_name)
            or not dossier.get("mx_verified") or dossier.get("mx_domain") != domain
            or (lead.email_checked_for == email and lead.email_status in BLOCKED)
        ):
            continue
        owner = next((p for p in people if p.get("email") == email and p.get("email_status") == "found"), {})
        proof = "Written in their own post" if entry.get("source") == "post" else "Published on their site"
        return Contact("email", email, owner.get("name"), owner.get("role"), proof, entry["page"])

    for person in people:
        if seniority(person.get("role")) < 4 or not person.get("profile_page"):
            continue
        for kind in ("linkedin", "x"):
            if person.get(kind):
                return Contact(kind, person[kind], person.get("name"), person.get("role"), "Linked from their site", person["profile_page"])
    return None


def _words(text: str | None) -> set[str]:
    return set(re.findall(r"[a-z0-9]{5,}", (text or "").lower()))


def pitch_is_ready(text: str, lead: Lead, dossier: dict) -> bool:
    """Whether a pitch may be shown as written for this company: no template, no blanks to fill in, no hint at the
    source, no name in the greeting that research didn't find, and it says something about what they make."""
    if not text or is_template_pitch(text) or reveals_source(text) or PLACEHOLDER_RE.search(text):
        return False
    names = [dossier.get("founder_name"), lead.company_name, *(p.get("name") for p in _dicts(dossier.get("people")))]
    known = {w for n in names for w in re.findall(r"\w+", str(n or "").lower())}
    greeted = GREETING_RE.match(text)
    if greeted and not set(re.findall(r"\w+", greeted.group(1).lower())) & (known | GREET_ANYONE):
        return False
    company = (lead.company_name or "").lower()
    if company and company in text.lower():
        return True
    return len(_words(dossier.get("company_summary")) & _words(text)) >= 2


def judge(lead: Lead, now: datetime, suppressed: frozenset[str] = frozenset()) -> Pick | str:
    """The lead as it is shown, or what it misses: "company", "site", "contact", "pitch" or "reason"."""
    dossier = dossier_of(lead)
    if dossier.get("company_match") in ("different", "unclear", "unanswered"):
        return "company"
    if dossier.get("site_check") != "ok" or dossier.get("company_match") != "same":
        return "site"
    reason = reason_now(lead, now)
    if reason is None:
        return "reason"
    contact = pick_contact(lead, dossier, suppressed)
    if contact is None:
        return "contact"
    pitch = str(dossier.get("outreach_pitch" if contact.kind == "email" else "outreach_dm") or "").strip()
    if not pitch_is_ready(pitch, lead, dossier):
        return "pitch"
    return Pick(lead, reason, contact, pitch, str(dossier.get("company_summary") or ""))


def _due(lead: Lead, now: datetime) -> bool:
    """Whether research could still help: never read under these rules, or it failed for something that passes."""
    dossier = dossier_of(lead)
    last = lead.shortlist_checked_at
    if last is None:
        return "company_match" not in dossier
    # Read before sites were matched with their company, or no model answered then.
    if dossier and (dossier.get("company_match") in (None, "unanswered") or dossier.get("ai_answered") is False):
        return now - last >= RETRY_NO_AI
    return dossier.get("site_check") in (None, "unread") and now - last >= RETRY_NO_SITE


def _in_turn(leads: list[Lead], checked: Counter) -> list[Lead]:
    """Best first, but each further lead of one source counts a little less: one source with fifty high scores and no
    contacts would otherwise use up every day's research. `checked` is how many of each source had their turn today.
    A lead without a site has to be found one first, so it waits too."""
    seen = Counter(checked)
    ranked = []
    for lead in sorted(leads, key=lambda item: (item.radar_score or 0, item.id), reverse=True):
        ranked.append(((lead.radar_score or 0) - 2 * seen[lead.source] - (0 if lead.website_url else 8), lead))
        seen[lead.source] += 1
    return [lead for _, lead in sorted(ranked, key=lambda pair: pair[0], reverse=True)]


async def load_shortlist(db: AsyncSession, now: datetime) -> Shortlist:
    contacted = select(OutreachLog.lead_id).where(OutreachLog.status.not_in(UNSENT_STATUSES))
    leads = (await db.execute(
        select(Lead).where(
            Lead.status.in_(("new", "qualified")), Lead.added_details.is_(None), Lead.triaged_at.is_not(None),
            func.coalesce(Lead.news_at, Lead.created_at) >= now - timedelta(days=LEAD_DAYS), Lead.id.not_in(contacted),
            or_(Lead.radar_score >= MIN_SCORE, Lead.shortlist_checked_at >= now - DAY),
        )
    )).scalars().all()
    suppressed = frozenset(e.lower() for e in (await db.execute(select(SuppressedEmail.email))).scalars())
    by_source = Counter({source: count for source, count in (await db.execute(
        select(Lead.source, func.count(Lead.id)).where(Lead.shortlist_checked_at >= now - DAY).group_by(Lead.source)
    )).all()})
    result = Shortlist(checked=by_source.total())

    ready, waiting = [], []
    for lead in leads:
        if (lead.radar_score or 0) < MIN_SCORE:
            result.missed["score"] += 1  # research showed a weaker fit than the scan did
            continue
        verdict = judge(lead, now, suppressed)
        if isinstance(verdict, Pick):
            ready.append(verdict)
            continue
        if lead.shortlist_checked_at and lead.shortlist_checked_at >= now - DAY:
            result.missed[verdict] += 1
        if _due(lead, now) and reason_now(lead, now):
            waiting.append(lead)

    sites = set()
    for pick in sorted(ready, key=lambda p: (p.lead.radar_score or 0, p.lead.id), reverse=True):
        site = site_key(dossier_of(pick.lead).get("website_url"))
        if site not in sites and len(result.ready) < SHORTLIST_SIZE:
            sites.add(site)
            result.ready.append(pick)
    if len(result.ready) == SHORTLIST_SIZE:  # a full list is only worth improving
        weakest = result.ready[-1].lead.radar_score or 0
        waiting = [lead for lead in waiting if (lead.radar_score or 0) > weakest]
    result.queue = _in_turn(waiting, by_source)
    return result


def has_ai_key() -> bool:
    return any(key.get_secret_value().strip() for key in (settings.GEMINI_API_KEY, settings.GROQ_API_KEY))


Research = Callable[[AsyncSession, Lead], Awaitable[object]]


async def fill_shortlist(sessions: Callable[[], AsyncSession], research: Research) -> int:
    """Research the best waiting leads until five are ready, the day's allowance is used or the AI stops answering."""
    done = silent = 0
    while has_ai_key():
        if research_queue.task is not None and not research_queue.task.done():
            await asyncio.wait({research_queue.task})  # what somebody asked for goes first
        now = datetime.now(timezone.utc)
        async with sessions() as db:
            state = await load_shortlist(db, now)
            if state.checked >= settings.SHORTLIST_DAILY_RESEARCH or not state.queue:
                break
            lead = state.queue[0]
            lead_id = lead.id
            lead.shortlist_checked_at = now  # first: a site that brings the app down is not read again on every start
            await db.commit()
            try:
                await asyncio.wait_for(research(db, lead), RESEARCH_SECONDS)
            except Exception as error:
                logger.warning("Shortlist research of lead %d failed: %s", lead_id, type(error).__name__)
                continue
            finally:
                done += 1
            silent = silent + 1 if dossier_of(lead).get("ai_answered") is False else 0
            if silent >= NO_AI_STOP:
                logger.warning("Shortlist stopped for now: no AI model answers")
                break
    if done:
        logger.info("Shortlist: %d lead(s) researched", done)
    return done


class ShortlistWorker:
    """One round at a time. A start during a round runs one more after it, for what a second scan brought."""

    def __init__(self) -> None:
        self.task: asyncio.Task | None = None
        self.asked = False

    @property
    def working(self) -> bool:
        return self.task is not None and not self.task.done()

    def start(self, sessions: Callable[[], AsyncSession], research: Research) -> None:
        self.asked = True
        if not self.working:
            self.task = asyncio.create_task(self._run(sessions, research))

    async def _run(self, sessions, research) -> None:
        while self.asked:
            self.asked = False
            try:
                await fill_shortlist(sessions, research)
            except Exception as error:
                logger.error("Shortlist stopped: %s", type(error).__name__)


shortlist_worker = ShortlistWorker()
