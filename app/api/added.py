"""Adding leads found outside the scans: POST /api/leads and /api/leads/bulk. Used by Claude (app/api/mcp.py), the
dashboard's Add lead form and its CSV import. Nothing is sent and no alert goes out."""

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import ValidationError
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.leads import _get_or_create_radar, research_and_store
from app.core.auth import Actor, require_api_access, require_write_access
from app.core.config import settings
from app.db.models import Lead
from app.db.session import AsyncSessionLocal as session_factory
from app.db.session import get_db
from app.schemas.lead import AddedLeadBulkItem, AddedLeadCreate, AddedLeadResponse, AddedLeadsBulk, LeadResponse, SEARCH_SOURCE
from app.services.added_leads import AddResult, LeadIndex, add_lead, research_queue, store_lock
from app.services.business_profile import sites_used_today, web_search_problem
from app.services.limits import RateLimiter

router = APIRouter(prefix="/api/leads", tags=["Added leads"], dependencies=[Depends(require_api_access)])

added_lead_rate_limiter = RateLimiter(settings.MANUAL_LEADS_PER_MINUTE, 60)  # requests, so a bulk of 50 is one
ERRORS_SHOWN = 5


def _claim(request: Request) -> None:
    wait = added_lead_rate_limiter.claim(request.client.host if request.client else "unknown")
    if wait:
        raise HTTPException(429, "Too many leads added at once. Try again shortly.", headers={"Retry-After": str(wait)})


async def _research(db: AsyncSession, lead: Lead) -> None:
    await research_and_store(db, lead)


async def resume_research() -> None:
    research_queue.start(session_factory, _research)


async def _store(db: AsyncSession, leads_in: list[AddedLeadCreate]) -> list[AddResult]:
    config = await _get_or_create_radar(db)
    async with store_lock:
        index = await LeadIndex.load(db)
        try:
            results = [await add_lead(db, lead_in, index, config) for lead_in in leads_in]
            await db.commit()
        except IntegrityError:  # a scan stored the same address meanwhile
            await db.rollback()
            raise HTTPException(409, "Another scan stored one of these at the same moment, so nothing was added. Try again.") from None
    for result in results:
        await db.refresh(result.lead)
    if any(result.research_queued for result in results):
        await resume_research()
    return results


def _fields(result: AddResult) -> dict:
    return {
        "outcome": result.outcome, "matched_on": result.matched_on, "merged_fields": result.merged_fields,
        "research_queued": result.research_queued, "warnings": result.warnings,
        "lead": LeadResponse.model_validate(result.lead),
    }


def _plain_errors(error: ValidationError) -> list[str]:
    """What is wrong with a row, by field, without repeating what was sent."""
    found = error.errors(include_input=False, include_url=False)
    return [": ".join(p for p in (".".join(str(part)[:64] for part in e["loc"]), e["msg"]) if p) for e in found[:ERRORS_SHOWN]]


@router.post("", response_model=AddedLeadResponse)
async def add_one_lead(
    lead_in: AddedLeadCreate,
    request: Request,
    db: AsyncSession = Depends(get_db),
    actor: Actor = Depends(require_write_access),
):
    _claim(request)
    if lead_in.source == SEARCH_SOURCE and (problem := web_search_problem(lead_in, await sites_used_today(db))):
        raise HTTPException(422, problem)
    return _fields((await _store(db, [lead_in]))[0])


@router.post("/bulk", response_model=list[AddedLeadBulkItem])
async def add_many_leads(
    payload: AddedLeadsBulk,
    request: Request,
    db: AsyncSession = Depends(get_db),
    actor: Actor = Depends(require_write_access),
):
    """Up to 50 leads, one result for each in the order sent. A row that can't be read is reported, not stored."""
    _claim(request)
    answers: list[dict | None] = []
    good: list[AddedLeadCreate] = []
    used = await sites_used_today(db)
    for index, row in enumerate(payload.leads):
        try:
            lead_in = AddedLeadCreate.model_validate(row)
        except ValidationError as error:
            answers.append({"index": index, "outcome": "invalid", "errors": _plain_errors(error)})
            continue
        problem = web_search_problem(lead_in, used) if lead_in.source == SEARCH_SOURCE else None
        if problem:
            answers.append({"index": index, "outcome": "invalid", "errors": [problem]})
            continue
        good.append(lead_in)
        answers.append(None)
    stored = iter(await _store(db, good) if good else [])
    return [answer or {"index": index, **_fields(next(stored))} for index, answer in enumerate(answers)]
