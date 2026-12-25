import logging
from datetime import datetime, timedelta, timezone

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.filters import site_key
from app.db.models import Lead, RemovedLead
from app.schemas.lead import TAGS_MAX_COUNT, LeadCreate
from app.services.added_leads import company_key
from app.services.scorer import ProgressionEngine, extract_skill_tags

logger = logging.getLogger(__name__)

# A company already stored that now asks for paid work is news; the same company on a second launch site is not.
DEMAND_TAGS = frozenset({"paid_request", "hiring"})
# News that brings a deleted company back; another launch post of it does not.
NEWS_TAGS = DEMAND_TAGS | {"vc_funding", "funded"}
# Several news sites write about one round, for days. A company's next round is months away.
SAME_ROUND = timedelta(days=60)
# One company posts a role on several boards, or three roles at once: still one company to write to.
SAME_HIRING = timedelta(days=30)


def build_lead(lead_in: LeadCreate, engine: ProgressionEngine) -> Lead:
    fields = lead_in.model_dump(exclude={"url"})
    fields["tech_stack"] = extract_skill_tags(lead_in.title, list(lead_in.tech_stack or []), TAGS_MAX_COUNT)
    return Lead(
        **fields,
        url=str(lead_in.url),
        comfort_score=engine.calculate_score(fields["tech_stack"]),
    )


async def save_new_leads(db: AsyncSession, fetched: list[LeadCreate]) -> list[Lead]:
    """Store the fetched leads whose URL is not in the table yet and return the stored rows."""
    by_url: dict[str, LeadCreate] = {}
    for lead_in in fetched:
        by_url.setdefault(str(lead_in.url), lead_in)  # a URL repeated in one batch: the first copy wins
    if not by_url:
        return []

    known = set((await db.execute(select(Lead.url).where(Lead.url.in_(by_url)))).scalars())
    known |= set((await db.execute(select(RemovedLead.url).where(RemovedLead.url.in_(by_url)))).scalars())
    engine = ProgressionEngine()
    fresh = [lead_in for url, lead_in in by_url.items() if url not in known]
    # One company, one lead: the same product on Show HN, Product Hunt and GitHub was stored three times, and could
    # have been emailed three times.
    sites: set[str | None] = set()
    removed: set[str | None] = set()
    if any(site_key(lead_in.website_url) for lead_in in fresh):
        stored = (await db.execute(select(Lead.website_url).where(Lead.website_url.is_not(None)))).scalars()
        sites = {site_key(url) for url in stored}
        wanted = {site_key(lead_in.website_url) for lead_in in fresh} - {None}
        removed = set((await db.execute(select(RemovedLead.site).where(RemovedLead.site.in_(wanted)))).scalars())
    funded: set[str] = set()
    if any("vc_funding" in lead_in.tech_stack for lead_in in fresh):
        since = datetime.now(timezone.utc) - SAME_ROUND
        names = await db.execute(select(Lead.company_name).where(Lead.source == "VC Funding", Lead.created_at >= since))
        funded = {company_key(name) for name in names.scalars()} - {None}
    hiring: dict[str, bool] = {}  # company: whether a freelance or contract role of it is stored
    if any("creative_jobs" in lead_in.tech_stack for lead_in in fresh):
        since = datetime.now(timezone.utc) - SAME_HIRING
        for name, tags in await db.execute(
            select(Lead.company_name, Lead.tech_stack).where(Lead.source == "Creative Jobs", Lead.created_at >= since)
        ):
            if company := company_key(name):
                hiring[company] = hiring.get(company, False) or "paid_request" in (tags or [])
    new_leads = []
    for lead_in in fresh:
        site = site_key(lead_in.website_url)
        if site and site in sites and not DEMAND_TAGS & set(lead_in.tech_stack):
            continue
        if site and site in removed and not NEWS_TAGS & set(lead_in.tech_stack):
            continue
        # Hocco, Zouk, Metafin and Traya were each stored twice, from two news sites.
        if "vc_funding" in lead_in.tech_stack and (company := company_key(lead_in.company_name)):
            if company in funded:
                continue
            funded.add(company)
        if "creative_jobs" in lead_in.tech_stack and (company := company_key(lead_in.company_name)):
            paid = "paid_request" in lead_in.tech_stack
            if company in hiring and (hiring[company] or not paid):
                continue
            hiring[company] = paid
        sites.add(site)
        new_leads.append(build_lead(lead_in, engine))
    if not new_leads:
        return []

    db.add_all(new_leads)
    try:
        await db.commit()
    except IntegrityError:
        # Another writer stored one of these URLs after the lookup above.
        # The whole batch is dropped; the next sync picks up what is still missing.
        await db.rollback()
        logger.warning("Sync lost a race for a URL; %d lead(s) left for the next sync", len(new_leads))
        return []
    return new_leads
