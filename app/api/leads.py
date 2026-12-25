from datetime import datetime, timedelta, timezone
from typing import Optional
import json
import logging
import math
from urllib.parse import urlparse

from fastapi import APIRouter, Body, Depends, HTTPException, Query, Request, Response
from sqlalchemy import func, or_, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.services.icp import expand_icp_keywords
from app.services.alerts import send_hot_lead_alert
from app.core.auth import Actor, require_api_access, require_write_access
from app.core.config import settings
from app.core.filters import build_excluded_domains, is_excluded_host
from app.db.models import Lead, RadarConfig, ScanRun
from app.db.session import get_db
from app.schemas.lead import (
    LEAD_STATUSES,
    LeadResponse,
    LeadUpdate,
    ManualLeadCreate,
    RadarConfigResponse,
    RadarConfigUpdate,
    TAGS_MAX_COUNT,
)
from app.services.automation import scan_finished
from app.services.cleanup import remember_removed
from app.services.enrichment import regenerate_outreach_pitch, research_lead_website
from app.services.outreach_profile import load_profile
from app.services.export import leads_to_csv
from app.services.github import KEYWORD_PATTERN, GitHubProvider, RateLimitError, TokenRefusedError
from app.services.leads import build_lead, save_new_leads
from app.services.limits import Cooldown, RateLimiter
from app.services.providers import (
    ProviderError as SourceProviderError,
    RateLimitError as SourceRateLimitError,
    TokenRefusedError as SourceTokenRefusedError,
    get_provider,
    list_sources,
)
from app.services.radar import (
    AGENCY_MODE_PRESETS,
    apply_radar_scoring,
    build_radar_search_keywords,
    rescore_lead,
    search_plan,
)
from app.services.scorer import ProgressionEngine
from app.services.triage import auto_triage_new_leads, triage_backlog

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/leads", tags=["Leads"], dependencies=[Depends(require_api_access)])

sync_cooldown = Cooldown(settings.SYNC_COOLDOWN_SECONDS)
source_cooldowns = {src: Cooldown(settings.SYNC_COOLDOWN_SECONDS) for src in ("show_hn", "launch_hn", "hn_hiring", "product_hunt", "vc_funding", "reddit", "youtube", "rss", "greenhouse", "yc_directory", "github_launches", "creative_jobs", "hn_freelance")}

SYNC_TOO_SOON = "Sync was started a moment ago. Try again shortly."
SYNC_RATE_LIMITED = "GitHub rate limit reached. Try again later."
SOURCE_PATTERN = r"^[a-z_]{2,20}$"

NO_VIDEO_TAG = "no_video"

MANUAL_LEAD_RATE_WINDOW_SECONDS = 60
manual_lead_rate_limiter = RateLimiter(settings.MANUAL_LEADS_PER_MINUTE, MANUAL_LEAD_RATE_WINDOW_SECONDS)
MANUAL_LEAD_RATE_LIMITED = "Manual lead creation limit reached. Try again later."

DEFAULT_LIMIT = 100
MIN_LIMIT = 1
MAX_LIMIT = 500
MIN_OFFSET = 0
MAX_OFFSET = 1_000_000


async def _get_or_create_radar(db: AsyncSession) -> RadarConfig:
    config = (await db.execute(select(RadarConfig).order_by(RadarConfig.id.asc()).limit(1))).scalar_one_or_none()
    if config is None:
        config = RadarConfig()
        db.add(config)
        await db.commit()
        await db.refresh(config)
    return config


async def _record_scan_run(
    db: AsyncSession,
    *,
    source: str,
    keyword: str,
    status: str,
    started_at: datetime,
    fetched_count: int = 0,
    saved_count: int = 0,
    error_type: str | None = None,
) -> None:
    try:
        db.add(
            ScanRun(
                source=source[:64],
                keyword=keyword[:80],
                status=status,
                fetched_count=fetched_count,
                saved_count=saved_count,
                skipped_count=max(0, fetched_count - saved_count),
                error_type=error_type[:80] if error_type else None,
                started_at=started_at,
                finished_at=datetime.now(timezone.utc),
            )
        )
        await db.commit()
    except Exception:
        await db.rollback()


@router.post("/", response_model=LeadResponse)
async def create_lead(
    lead_in: ManualLeadCreate,
    request: Request,
    db: AsyncSession = Depends(get_db),
    actor: Actor = Depends(require_write_access),
):
    client_key = request.client.host if request.client else "unknown"
    retry_after = manual_lead_rate_limiter.claim(client_key)
    if retry_after:
        raise HTTPException(
            status_code=429,
            detail=MANUAL_LEAD_RATE_LIMITED,
            headers={"Retry-After": str(retry_after)},
        )

    db_lead = build_lead(lead_in, ProgressionEngine())

    db.add(db_lead)
    try:
        await db.commit()
    except IntegrityError:
        await db.rollback()
        raise HTTPException(status_code=409, detail="A lead with this URL already exists.") from None
    await db.refresh(db_lead)

    return db_lead


@router.get("/", response_model=list[LeadResponse])
async def get_leads(
    limit: int = Query(DEFAULT_LIMIT, ge=MIN_LIMIT, le=MAX_LIMIT),
    offset: int = Query(MIN_OFFSET, ge=MIN_OFFSET, le=MAX_OFFSET),
    status: Optional[LEAD_STATUSES] = None,
    source: Optional[str] = Query(None, min_length=1, max_length=64),
    min_score: Optional[int] = Query(None, ge=0, le=100),
    q: Optional[str] = Query(None, min_length=2, max_length=80),
    db: AsyncSession = Depends(get_db),
):
    """Leads, newest first, optionally narrowed on the server: stage, source, a lowest score, words in the title,
    company or author. A filter left out narrows nothing."""
    query = select(Lead)
    if status:
        query = query.where(Lead.status == status)
    if source:
        query = query.where(Lead.source == source)
    if min_score is not None:
        query = query.where(Lead.radar_score >= min_score)
    if q:
        # LIKE wildcards in the text are matched as themselves.
        needle = "%" + q.lower().replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%"
        query = query.where(or_(*(func.lower(col).like(needle, escape="\\") for col in (Lead.title, Lead.company_name, Lead.author))))
    newest_first = query.order_by(Lead.created_at.desc(), Lead.id.desc())
    result = await db.execute(newest_first.limit(limit).offset(offset))
    return result.scalars().all()


BOARD_LIMIT = 5000
BOARD_FIELDS = tuple(LeadResponse.model_fields)


def _json_value(value: object) -> str:
    if isinstance(value, datetime):
        return value.isoformat().replace("+00:00", "Z")
    raise TypeError(type(value).__name__)


@router.get("/board", response_class=Response)
async def get_board(db: AsyncSession = Depends(get_db)):
    """Every lead for the dashboard, newest first, in one answer. The same rows and fields as `GET /leads/`, read as
    plain columns: without the post's text, which the dashboard never gets, and without building and checking an
    object per lead, which took most of the time on a small host."""
    rows = await db.execute(
        select(*(getattr(Lead, name) for name in BOARD_FIELDS))
        .order_by(Lead.created_at.desc(), Lead.id.desc()).limit(BOARD_LIMIT)
    )
    leads = [dict(zip(BOARD_FIELDS, row)) for row in rows]
    return Response(json.dumps(leads, ensure_ascii=False, separators=(",", ":"), default=_json_value), media_type="application/json")


@router.get("/usage")
async def lead_usage(db: AsyncSession = Depends(get_db)):
    """Leads the scans found this month and last month, from the scan log: deleting or archiving a lead doesn't
    lower it. There is no cap: Beakon runs on your own server."""
    now = datetime.now(timezone.utc)
    month_start = now.replace(day=1, hour=0, minute=0, second=0, microsecond=0)
    last_start = (month_start - timedelta(days=1)).replace(day=1)

    async def found(start: datetime, end: datetime) -> int:
        total = (
            await db.execute(
                select(func.coalesce(func.sum(ScanRun.saved_count), 0)).where(
                    ScanRun.started_at >= start, ScanRun.started_at < end
                )
            )
        ).scalar_one()
        return int(total or 0)

    stored = (await db.execute(select(func.count(Lead.id)))).scalar_one()
    return {
        "found_this_month": await found(month_start, now + timedelta(seconds=1)),
        "found_last_month": await found(last_start, month_start),
        "stored": int(stored or 0),
    }


@router.get("/radar", response_model=RadarConfigResponse)
async def get_radar_config(db: AsyncSession = Depends(get_db)):
    return await _get_or_create_radar(db)


@router.get("/radar/presets")
async def get_radar_presets():
    return AGENCY_MODE_PRESETS


@router.put("/radar", response_model=RadarConfigResponse)
async def update_radar_config(
    payload: RadarConfigUpdate,
    db: AsyncSession = Depends(get_db),
    actor: Actor = Depends(require_write_access),
):
    config = await _get_or_create_radar(db)
    data = payload.model_dump()
    icp_changed = any(getattr(config, f) != data[f] for f in ("industry", "offer", "company_size"))
    for field, value in data.items():
        setattr(config, field, value)
    if icp_changed or not config.expanded_keywords:
        config.expanded_keywords = await expand_icp_keywords(config)
    await db.commit()
    await db.refresh(config)
    return config


@router.get("/sources", response_model=list[str])
async def get_lead_sources():
    return list_sources()


@router.get("/export")
async def export_leads_csv(
    limit: int = Query(500, ge=MIN_LIMIT, le=1000),
    db: AsyncSession = Depends(get_db),
):
    newest_first = select(Lead).order_by(Lead.created_at.desc(), Lead.id.desc())
    result = await db.execute(newest_first.limit(limit))
    csv_body = leads_to_csv(result.scalars().all(), max_rows=limit)
    return Response(
        content=csv_body,
        media_type="text/csv; charset=utf-8",
        headers={"Content-Disposition": 'attachment; filename="signal-leads.csv"'},
    )


@router.get("/{lead_id}", response_model=LeadResponse)
async def get_lead(lead_id: int, db: AsyncSession = Depends(get_db)):
    lead = (await db.execute(select(Lead).where(Lead.id == lead_id))).scalar_one_or_none()
    if lead is None:
        raise HTTPException(status_code=404, detail="Lead not found")
    return lead


@router.get("/{lead_id}/similar", response_model=list[LeadResponse])
async def get_similar_leads(lead_id: int, db: AsyncSession = Depends(get_db)):
    target = (await db.execute(select(Lead).where(Lead.id == lead_id))).scalar_one_or_none()
    if target is None:
        raise HTTPException(status_code=404, detail="Lead not found")

    candidates = (
        await db.execute(
            select(Lead)
            .where(Lead.id != lead_id, Lead.status != "archived")
            .order_by(Lead.comfort_score.desc(), Lead.id.desc())
            .limit(100)
        )
    ).scalars().all()

    target_stack = set(target.tech_stack or [])

    def similarity_key(candidate: Lead) -> tuple[int, int, int]:
        overlap = len(target_stack & set(candidate.tech_stack or []))
        same_category = 1 if candidate.category == target.category else 0
        return (overlap, same_category, candidate.comfort_score)

    ranked = sorted(candidates, key=similarity_key, reverse=True)
    return ranked[:3]


@router.post("/{lead_id}/research")
async def research_lead(
    lead_id: int,
    force: bool = Query(False),
    db: AsyncSession = Depends(get_db),
    actor: Actor = Depends(require_write_access),
):
    lead = (await db.execute(select(Lead).where(Lead.id == lead_id))).scalar_one_or_none()
    if lead is None:
        raise HTTPException(status_code=404, detail="Lead not found")
    try:
        return await research_and_store(db, lead, force=force)
    except ResearchRefused as error:
        raise HTTPException(status_code=400, detail=str(error)) from None


PAGE_EMAIL_SOURCES = frozenset({"mailto", "form", "website", "structured data", "decision maker"})


class ResearchRefused(Exception):
    """The lead can't be researched; the text says why and is safe to show."""


def _socials_read(lead: Lead) -> set[str]:
    """The profiles the last research read on the lead's website."""
    try:
        socials = json.loads(lead.enrichment_json or "{}").get("socials") or []
        return {s["url"] for s in socials}
    except (ValueError, AttributeError, KeyError, TypeError):
        return set()


async def research_and_store(db: AsyncSession, lead: Lead, *, force: bool = False) -> dict:
    """Research one lead and save what was found; also what the queue of added leads runs."""
    radar_cfg = (await db.execute(select(RadarConfig).order_by(RadarConfig.id.asc()).limit(1))).scalar_one_or_none()

    profile = await load_profile(db)
    await db.commit()  # gives the connection back while the websites are read
    try:
        result = await research_lead_website(lead, radar_cfg, force=force, profile=profile)
    except ValueError as error:
        raise ResearchRefused(str(error)) from None

    earlier_socials = _socials_read(lead)
    if result.get("website_url"):
        if result.get("sites_rejected") and lead.website_url and lead.contact_social_url in earlier_socials:
            lead.contact_social_url = None  # read on the site that was just replaced
        lead.website_url = result["website_url"][:512]
    elif result.get("sites_rejected") and lead.website_url and lead.added_details is None:
        # The stored site and what was read there belong to someone else, so neither is this company's. (A site that
        # came with a lead somebody added is left for them to correct.)
        lead.website_url = None
        if lead.email_source in PAGE_EMAIL_SOURCES:
            lead.contact_email = lead.email_source = None
        if lead.contact_social_url in earlier_socials:
            lead.contact_social_url = None
    elif lead.website_url:
        excluded = build_excluded_domains(getattr(radar_cfg, "excluded_domains", None))
        if is_excluded_host(urlparse(lead.website_url).hostname, excluded):
            lead.website_url = None
    # An address the user found and entered themselves is kept: research adds options, it doesn't overrule them.
    kept_manual = lead.email_source == "manual" and bool(lead.contact_email)
    found_email = (result.get("contact_email") or "")[:255]
    if found_email and not kept_manual:
        lead.contact_email = found_email
        lead.email_source = result.get("email_source")
    if result.get("contact_social_url") and not lead.contact_social_url:
        lead.contact_social_url = result["contact_social_url"][:512]
    # Research's MX answer is about the domain it checked: it applies to the kept address only if that's the same.
    found_domain = found_email.rsplit("@", 1)[-1].lower() if "@" in found_email else ""
    kept_domain = (lead.contact_email or "").rsplit("@", 1)[-1].lower() if lead.contact_email else ""
    if not kept_manual or (found_domain and found_domain == kept_domain):
        lead.mx_verified = bool(result.get("mx_verified"))
        lead.mx_checked_at = datetime.now(timezone.utc)

    prior_rationale = list(lead.score_rationale or [])
    existing_rationale = list(prior_rationale)
    for gap in result.get("detected_gaps", []):
        if gap not in existing_rationale:
            existing_rationale.append(gap[:120])
    lead.score_rationale = existing_rationale[:8]

    # The homepage check feeds the score through the tag the scorer reads. Only a check that ran changes the tag:
    # an older cached dossier without the finding leaves it as it was.
    hero_video = result.get("hero_video")
    if isinstance(hero_video, bool):
        tags = [t for t in (lead.tech_stack or []) if t != NO_VIDEO_TAG]
        if not hero_video:
            tags.append(NO_VIDEO_TAG)
        lead.tech_stack = list(dict.fromkeys(tags))[:TAGS_MAX_COUNT]

    if radar_cfg is not None:
        # Scored from the full 0-100 value: rebuilding it from the 1-5 `comfort_score` was off by up to 10 points.
        rescore_lead(lead, radar_cfg, ProgressionEngine(), prior_rationale)

    cache_payload = dict(result)
    cache_payload.pop("cached", None)
    lead.enrichment_json = json.dumps(cache_payload, ensure_ascii=False)

    await db.commit()
    await db.refresh(lead)
    return {
        "lead": LeadResponse.model_validate(lead),
        "company_name": lead.company_name,
        "website_url": lead.website_url,
        "contact_social_url": lead.contact_social_url,
        "company_summary": result["company_summary"],
        "detected_gaps": result["detected_gaps"],
        "outreach_pitch": result.get("outreach_pitch", ""),
        "outreach_dm": result.get("outreach_dm", ""),
        "founder_name": result.get("founder_name"),
        "founder_role": result.get("founder_role"),
        "people": result.get("people", []),
        "contact_emails": result.get("contact_emails", []),
        "socials": result.get("socials", []),
        "mx_label": result["mx_label"],
        "pages_checked": result["pages_checked"],
        "cached": bool(result.get("cached", False)),
    }


@router.post("/{lead_id}/regenerate-pitch")
async def regenerate_lead_pitch(
    lead_id: int,
    payload: dict | None = Body(default=None),
    db: AsyncSession = Depends(get_db),
    actor: Actor = Depends(require_write_access),
):
    lead = (await db.execute(select(Lead).where(Lead.id == lead_id))).scalar_one_or_none()
    if lead is None:
        raise HTTPException(status_code=404, detail="Lead not found")

    radar_cfg = (await db.execute(select(RadarConfig).order_by(RadarConfig.id.asc()).limit(1))).scalar_one_or_none()
    previous_pitch = str((payload or {}).get("previous_pitch") or "").strip() or None
    pitch, dm = await regenerate_outreach_pitch(
        lead, radar_cfg, previous_pitch=previous_pitch, profile=await load_profile(db)
    )

    existing: dict = {}
    if lead.enrichment_json:
        try:
            loaded = json.loads(lead.enrichment_json)
            if isinstance(loaded, dict):
                existing = loaded
        except Exception:
            existing = {}
    existing["outreach_pitch"] = pitch
    existing["outreach_dm"] = dm
    lead.enrichment_json = json.dumps(existing, ensure_ascii=False)

    await db.commit()
    await db.refresh(lead)
    return {
        "lead": LeadResponse.model_validate(lead),
        "outreach_pitch": pitch,
        "outreach_dm": dm,
    }


FOLLOW_UP_DONE_STATUSES = frozenset({"replied", "booked", "proposal", "won", "lost", "archived"})


@router.patch("/{lead_id}", response_model=LeadResponse)
async def update_lead(
    lead_id: int,
    lead_in: LeadUpdate,
    db: AsyncSession = Depends(get_db),
    actor: Actor = Depends(require_write_access),
):
    db_lead = (await db.execute(select(Lead).where(Lead.id == lead_id))).scalar_one_or_none()
    if db_lead is None:
        raise HTTPException(status_code=404, detail="Lead not found")

    updates = lead_in.model_dump(exclude_unset=True)
    if "contact_email" in updates:
        raw_email = updates.pop("contact_email")
        current_email = (db_lead.contact_email or "").strip().lower()
        if raw_email:
            candidate_email = raw_email.strip().lower()
            if "@" in candidate_email and "." in candidate_email.split("@", 1)[1]:
                if candidate_email != current_email:
                    db_lead.contact_email = candidate_email
                    db_lead.email_source = "manual"
                    db_lead.mx_verified = False
                    db_lead.mx_checked_at = None
        elif db_lead.contact_email is not None:
            db_lead.contact_email = None
            db_lead.email_source = None
            db_lead.mx_verified = False
            db_lead.mx_checked_at = None
    if "outreach_pitch" in updates:
        pitch_val = updates.pop("outreach_pitch")
        try:
            cached = json.loads(db_lead.enrichment_json) if db_lead.enrichment_json else {}
            if not isinstance(cached, dict):
                cached = {}
        except Exception:
            cached = {}
        cached["outreach_pitch"] = pitch_val or ""
        db_lead.enrichment_json = json.dumps(cached, ensure_ascii=False)
    if "contact_social_url" in updates:
        db_lead.contact_social_url = updates.pop("contact_social_url") or None
    if "country" in updates:
        db_lead.country = updates.pop("country") or None
    # A lead that answered, or is out, needs no reminder; one set in the same request wins.
    if updates.get("status") in FOLLOW_UP_DONE_STATUSES and "next_follow_up_at" not in updates:
        db_lead.next_follow_up_at = None
    for field, value in updates.items():
        setattr(db_lead, field, value)

    await db.commit()
    await db.refresh(db_lead)
    return db_lead


@router.delete("/{lead_id}", status_code=204)
async def delete_lead(
    lead_id: int,
    db: AsyncSession = Depends(get_db),
    actor: Actor = Depends(require_write_access),
):
    db_lead = (await db.execute(select(Lead).where(Lead.id == lead_id))).scalar_one_or_none()
    if db_lead is None:
        raise HTTPException(status_code=404, detail="Lead not found")

    await remember_removed(db, [db_lead])
    await db.delete(db_lead)
    await db.commit()
    return Response(status_code=204)

@router.post("/triage")
async def triage_pending_leads(
    db: AsyncSession = Depends(get_db),
    actor: Actor = Depends(require_write_access),
):
    radar_cfg = (await db.execute(select(RadarConfig).order_by(RadarConfig.id.asc()).limit(1))).scalar_one_or_none()
    triaged = await auto_triage_new_leads(db, radar_cfg, batch_size=25)
    if triaged > 0:
        await db.commit()
        await scan_finished()
    return {"triaged": triaged}

@router.post("/sync", response_model=list[LeadResponse])
async def sync_github_leads(
    keyword: str = Query("fastapi", pattern=KEYWORD_PATTERN),
    source: str = Query("github", 
    pattern=SOURCE_PATTERN),
    triage: bool = Query(True),
    db: AsyncSession = Depends(get_db),
    actor: Actor = Depends(require_write_access),
):
    radar_cfg = None
    search_keywords = [keyword]
    if keyword == "radar":
        radar_cfg = (await db.execute(select(RadarConfig).order_by(RadarConfig.id.asc()).limit(1))).scalar_one_or_none()
        search_keywords = build_radar_search_keywords(radar_cfg)

    cooldown = sync_cooldown if source == "github" else source_cooldowns.get(source)
    if cooldown is not None:
        left = cooldown.claim()
        if left > 0:
            raise HTTPException(status_code=429, detail=SYNC_TOO_SOON, headers={"Retry-After": str(math.ceil(left))})

    started_at = datetime.now(timezone.utc)
    fetched_leads = []
    await db.commit()  # gives the connection back: none is held open while the source is read, which can take a minute
    if source == "github":
        github_provider = GitHubProvider()
        try:
            for kw in search_keywords:
                fetched_leads.extend(await github_provider.fetch_leads(kw))
        except RateLimitError as error:
            logger.warning("GitHub sync refused: rate limit reached")
            await _record_scan_run(db, source=source, keyword=",".join(search_keywords), status="failed", started_at=started_at, error_type=type(error).__name__)
            raise HTTPException(status_code=429, detail=SYNC_RATE_LIMITED)
        except TokenRefusedError as error:
            logger.error("GitHub sync failed: %s", error)
            await _record_scan_run(db, source=source, keyword=",".join(search_keywords), status="failed", started_at=started_at, error_type=type(error).__name__)
            raise HTTPException(status_code=502, detail="Could not fetch leads from GitHub.")
        except Exception as error:
            logger.exception("GitHub sync failed")
            await _record_scan_run(db, source=source, keyword=",".join(search_keywords), status="failed", started_at=started_at, error_type=type(error).__name__)
            raise HTTPException(status_code=502, detail="Could not fetch leads from GitHub.")
        used_keywords = ",".join(search_keywords)
    else:
        try:
            provider = get_provider(source)
        except ValueError:
            raise HTTPException(status_code=400, detail="Unknown lead source.") from None

        if keyword == "radar":
            active_keywords = search_plan(source, search_keywords, turn=int(started_at.timestamp() // 3600))
        else:
            active_keywords = search_keywords
        used_keywords = ",".join(active_keywords)
        try:
            for kw in active_keywords:
                try:
                    fetched_leads.extend(await provider.fetch_leads(kw))
                except (SourceRateLimitError, SourceProviderError):
                    # What the earlier searches found is kept: a limit on the third one used to discard all of it.
                    if not fetched_leads:
                        raise
                    logger.warning("Source %s stopped answering part way; keeping %d lead(s)", source, len(fetched_leads))
                    break
        except SourceRateLimitError as error:
            logger.warning("Source %s sync refused: rate limit reached", source)
            await _record_scan_run(db, source=source, keyword=used_keywords, status="failed", started_at=started_at, error_type=type(error).__name__)
            raise HTTPException(status_code=429, detail=f"{source} rate limit reached. Try again later.")
        except (SourceTokenRefusedError, SourceProviderError) as error:
            logger.error("Source %s sync failed: %s", source, error)
            await _record_scan_run(db, source=source, keyword=used_keywords, status="failed", started_at=started_at, error_type=type(error).__name__)
            raise HTTPException(status_code=502, detail=f"Could not fetch leads from {source}.")
        except Exception as error:
            logger.exception("Source %s sync failed", source)
            await _record_scan_run(db, source=source, keyword=used_keywords, status="failed", started_at=started_at, error_type=type(error).__name__)
            raise HTTPException(status_code=502, detail=f"Could not fetch leads from {source}.")

    saved = await save_new_leads(db, fetched_leads)
    if saved:
        if radar_cfg is None:
            radar_cfg = (await db.execute(select(RadarConfig).order_by(RadarConfig.id.asc()).limit(1))).scalar_one_or_none()
        if radar_cfg is not None:
            apply_radar_scoring(saved, radar_cfg, ProgressionEngine())
        await db.commit()  # the leads are safe before the slow AI pass
        if triage:
            await triage_backlog(db, radar_cfg)
        await db.commit()
        for item in saved:
            await db.refresh(item)
        await send_hot_lead_alert(saved)
    await _record_scan_run(
        db,
        source=source,
        keyword=used_keywords,
        status="success",
        started_at=started_at,
        fetched_count=len(fetched_leads),
        saved_count=len(saved),
    )
    await scan_finished()
    return saved

