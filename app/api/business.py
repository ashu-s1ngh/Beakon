"""The business profile: what the owner sells and to whom, and the search plan made from it."""

from fastapi import APIRouter, Depends
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.leads import _get_or_create_radar
from app.core.auth import Actor, require_api_access, require_write_access
from app.db.models import BusinessProfile
from app.db.session import get_db
from app.schemas.lead import BusinessProfileResponse, BusinessProfileUpdate
from app.services.business_profile import business_payload, load_business, search_plan

router = APIRouter(prefix="/business-profile", tags=["Business profile"], dependencies=[Depends(require_api_access)])


@router.get("", response_model=BusinessProfileResponse)
async def get_business_profile(db: AsyncSession = Depends(get_db)):
    return business_payload(await load_business(db))


@router.patch("", response_model=BusinessProfileResponse)
async def save_business_profile(
    payload: BusinessProfileUpdate,
    db: AsyncSession = Depends(get_db),
    actor: Actor = Depends(require_write_access),
):
    """Only the fields that were sent change; "" empties one."""
    profile = await load_business(db)
    if profile is None:
        profile = BusinessProfile()
        db.add(profile)
    for name, value in payload.model_dump(exclude_unset=True).items():
        setattr(profile, name, value or "")
    await db.commit()
    await db.refresh(profile)
    return business_payload(profile)


@router.get("/search-plan")
async def get_search_plan(db: AsyncSession = Depends(get_db)):
    return search_plan(await load_business(db), await _get_or_create_radar(db))
