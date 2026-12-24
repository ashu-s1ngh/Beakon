"""Clearing out useless leads: GET /api/leads/cleanup says which could go, POST deletes the ones chosen from it."""

from datetime import datetime, timezone

from fastapi import APIRouter, Depends, Query
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.auth import Actor, require_api_access, require_write_access
from app.db.session import get_db
from app.schemas.lead import CleanupPreview, CleanupRequest
from app.services.cleanup import delete_leads, find_useless

router = APIRouter(prefix="/api/leads", tags=["Cleanup"], dependencies=[Depends(require_api_access)])


@router.get("/cleanup", response_model=CleanupPreview)
async def preview_cleanup(below: int = Query(40, ge=0, le=60), db: AsyncSession = Depends(get_db)):
    found, kept = await find_useless(db, datetime.now(timezone.utc), below)
    return {
        "leads": [
            {"id": c.lead.id, "reason": c.reason, "name": c.lead.company_name or c.lead.title, "source": c.lead.source,
             "radar_score": c.lead.radar_score}
            for c in found
        ],
        "worked_on": kept,
    }


@router.post("/cleanup")
async def run_cleanup(
    body: CleanupRequest, db: AsyncSession = Depends(get_db), actor: Actor = Depends(require_write_access)
) -> dict[str, int]:
    ids = list(dict.fromkeys(body.ids))
    deleted = await delete_leads(db, ids)
    return {"deleted": deleted, "kept": len(ids) - deleted}
