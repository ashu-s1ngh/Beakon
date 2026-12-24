"""GET /api/leads/shortlist: up to five leads that are ready to pitch (app/services/shortlist.py), and the work behind it."""

from datetime import datetime, timezone

from fastapi import APIRouter, Depends
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.agency import _mailbox_verdict
from app.api.leads import research_and_store
from app.core.auth import require_api_access
from app.core.config import settings
from app.db.models import Lead
from app.db.session import AsyncSessionLocal as session_factory
from app.db.session import get_db
from app.schemas.lead import ShortlistResponse
from app.services.email_check import verify_enabled
from app.services.shortlist import SHORTLIST_SIZE, dossier_of, has_ai_key, load_shortlist, pick_contact, shortlist_worker

router = APIRouter(prefix="/api/leads", tags=["Shortlist"], dependencies=[Depends(require_api_access)])


async def _research(db: AsyncSession, lead: Lead) -> None:
    await research_and_store(db, lead, force=True)
    if not verify_enabled():
        return
    contact = pick_contact(lead, dossier_of(lead))
    if contact is not None and contact.kind == "email":
        await _mailbox_verdict(lead, contact.value, datetime.now(timezone.utc))
        await db.commit()


async def start_shortlist() -> None:
    if settings.SHORTLIST_DAILY_RESEARCH:
        shortlist_worker.start(session_factory, _research)


@router.get("/shortlist", response_model=ShortlistResponse)
async def get_shortlist(db: AsyncSession = Depends(get_db)):
    state = await load_shortlist(db, datetime.now(timezone.utc))
    return {
        "leads": [
            {
                "lead_id": p.lead.id, "company_name": p.lead.company_name, "website_url": dossier_of(p.lead).get("website_url"),
                "radar_score": p.lead.radar_score, "source": p.lead.source, "summary": p.summary,
                "reason": p.reason, "contact": p.contact, "pitch": p.pitch,
            }
            for p in state.ready
        ],
        "size": SHORTLIST_SIZE,
        "checked_today": state.checked,
        "daily_limit": settings.SHORTLIST_DAILY_RESEARCH,
        "waiting": len(state.queue),
        "working": shortlist_worker.working,
        "ai_ready": has_ai_key(),
        "missed": dict(state.missed),
    }
