import logging

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import Lead
from app.schemas.lead import TAGS_MAX_COUNT, LeadCreate
from app.services.scorer import ProgressionEngine, extract_skill_tags

logger = logging.getLogger(__name__)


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
    engine = ProgressionEngine()
    new_leads = [build_lead(lead_in, engine) for url, lead_in in by_url.items() if url not in known]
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
