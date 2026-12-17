from datetime import datetime, timedelta, timezone
import json

import aiohttp
from fastapi import APIRouter, Body, Depends, HTTPException, Query, Response
from sqlalchemy import func, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.auth import Actor, require_api_access, require_write_access
from app.core.config import settings
from app.db.models import Lead, OutreachLog, ScanRun, SuppressedEmail, TeamMember
from app.db.session import get_db
from app.schemas.lead import (
    OutreachCreate,
    OutreachResponse,
    OutreachSendRequest,
    OutreachUpdate,
    ScanRunResponse,
    SuppressionCreate,
    SuppressionResponse,
    TeamMemberCreate,
    TeamMemberResponse,
)
from app.services.pitch_rules import reveals_source, safe_fallback_pitch
from app.services.enrichment import check_domain_mx
from app.services.mailer import MailerConfigError, MailerSendError, send_outreach_email
from app.services.providers.base import public_session

router = APIRouter(tags=["Agency"], dependencies=[Depends(require_api_access)])

SENT_STATUSES = ("sent", "replied", "positive_reply")
IN_FLIGHT_OR_SENT_STATUSES = ("sending", "sent", "replied", "positive_reply")
FOLLOWUP_MIN_WAIT_DAYS = 3
DOMAIN_DEDUPE_DAYS = 30

PUBLIC_EMAIL_DOMAINS = frozenset({
    "gmail.com",
    "googlemail.com",
    "yahoo.com",
    "outlook.com",
    "hotmail.com",
    "icloud.com",
    "proton.me",
    "protonmail.com",
    "me.com",
    "live.com",
    "aol.com",
})


async def _verify_recipient_mx(domain: str) -> bool:
    if not domain or "." not in domain:
        return False
    timeout = aiohttp.ClientTimeout(total=10)
    async with public_session(timeout=timeout) as session:
        return await check_domain_mx(session, domain)


async def _enforce_daily_send_cap(db: AsyncSession, now: datetime) -> None:
    day_start = now.replace(hour=0, minute=0, second=0, microsecond=0)
    sent_today = (
        await db.execute(
            select(func.count(OutreachLog.id)).where(
                OutreachLog.status.in_(SENT_STATUSES),
                OutreachLog.sent_at >= day_start,
            )
        )
    ).scalar_one()
    if sent_today >= settings.OUTREACH_DAILY_CAP:
        raise HTTPException(
            status_code=429,
            detail=f"Daily send cap ({settings.OUTREACH_DAILY_CAP}/day) reached.",
        )


async def _ensure_not_suppressed(db: AsyncSession, recipient_email: str) -> None:
    suppressed = (
        await db.execute(
            select(SuppressedEmail.id)
            .where(func.lower(SuppressedEmail.email) == recipient_email)
            .limit(1)
        )
    ).scalar_one_or_none()
    if suppressed is not None:
        raise HTTPException(
            status_code=409,
            detail=f"{recipient_email} is on the suppression list.",
        )


async def _suppress_email_if_missing(
    db: AsyncSession,
    email: str | None,
    *,
    reason: str = "bounce",
    source: str = "outreach",
) -> None:
    clean = (email or "").strip().lower()
    if not clean or "@" not in clean or "." not in clean.split("@", 1)[1]:
        return
    existing = (
        await db.execute(
            select(SuppressedEmail.id)
            .where(func.lower(SuppressedEmail.email) == clean)
            .limit(1)
        )
    ).scalar_one_or_none()
    if existing is None:
        db.add(SuppressedEmail(email=clean, reason=reason, source=source))


async def _check_duplicate_company_send(
    db: AsyncSession,
    lead: Lead,
    recipient_email: str,
    step_number: int,
    now: datetime,
) -> None:
    if lead.status in {"replied", "booked", "proposal", "won"}:
        raise HTTPException(
            status_code=409,
            detail="Lead has already replied or progressed; follow-up email is not needed.",
        )

    lead_logs = (
        await db.execute(
            select(OutreachLog)
            .where(
                OutreachLog.lead_id == lead.id,
                OutreachLog.status.in_(IN_FLIGHT_OR_SENT_STATUSES),
            )
            .order_by(OutreachLog.step_number.desc(), OutreachLog.sent_at.desc(), OutreachLog.id.desc())
        )
    ).scalars().all()

    if any(item.status == "sending" for item in lead_logs):
        raise HTTPException(status_code=409, detail="Another outreach email to this lead is currently sending.")

    if any(item.status in {"replied", "positive_reply"} for item in lead_logs):
        raise HTTPException(status_code=409, detail="Lead has already replied; follow-up email is not needed.")

    sent_for_lead = [item for item in lead_logs if item.status == "sent"]
    if sent_for_lead:
        if step_number <= 1:
            raise HTTPException(status_code=409, detail="An outreach message has already been sent to this lead.")
        max_sent_step = max(item.step_number for item in sent_for_lead)
        if step_number <= max_sent_step:
            raise HTTPException(
                status_code=409,
                detail=f"Step {step_number} (or later) has already been sent to this lead.",
            )
        sent_times = [item.sent_at or item.created_at for item in sent_for_lead]
        latest_sent_at = max(sent_times)
        if latest_sent_at.tzinfo is None:
            latest_sent_at = latest_sent_at.replace(tzinfo=timezone.utc)
        if now - latest_sent_at < timedelta(days=FOLLOWUP_MIN_WAIT_DAYS):
            raise HTTPException(
                status_code=409,
                detail=(
                    f"Follow-up step {step_number} requires waiting {FOLLOWUP_MIN_WAIT_DAYS} days "
                    "after the previous send."
                ),
            )

    domain = recipient_email.rsplit("@", 1)[-1].strip().lower() if "@" in recipient_email else ""
    if domain and domain not in PUBLIC_EMAIL_DOMAINS:
        other_domain_logs = (
            await db.execute(
                select(OutreachLog).where(
                    OutreachLog.lead_id != lead.id,
                    OutreachLog.status.in_(IN_FLIGHT_OR_SENT_STATUSES),
                    func.lower(OutreachLog.recipient_email).like(f"%@{domain}"),
                )
            )
        ).scalars().all()
        if any(item.status == "sending" for item in other_domain_logs):
            raise HTTPException(
                status_code=409,
                detail=f"An outreach email to @{domain} is currently sending.",
            )
        if any(item.status in {"replied", "positive_reply"} for item in other_domain_logs):
            raise HTTPException(
                status_code=409,
                detail=f"A contact at @{domain} has already replied.",
            )
        cutoff = now - timedelta(days=DOMAIN_DEDUPE_DAYS)
        for item in other_domain_logs:
            sent_ts = item.sent_at or item.created_at
            if sent_ts.tzinfo is None:
                sent_ts = sent_ts.replace(tzinfo=timezone.utc)
            if sent_ts >= cutoff:
                raise HTTPException(
                    status_code=409,
                    detail=f"An outreach email was already sent to @{domain} within the last {DOMAIN_DEDUPE_DAYS} days.",
                )


@router.get("/runs/recent", response_model=list[ScanRunResponse])
async def get_recent_runs(
    limit: int = Query(10, ge=1, le=50),
    db: AsyncSession = Depends(get_db),
):
    stmt = select(ScanRun).order_by(ScanRun.started_at.desc(), ScanRun.id.desc()).limit(limit)
    result = await db.execute(stmt)
    return result.scalars().all()


@router.get("/team", response_model=list[TeamMemberResponse])
async def list_team_members(db: AsyncSession = Depends(get_db)):
    members = (await db.execute(select(TeamMember).order_by(TeamMember.id.asc()))).scalars().all()
    leads = (await db.execute(select(Lead).where(Lead.assigned_to_id.is_not(None)))).scalars().all()

    by_member: dict[int, list[Lead]] = {}
    for lead in leads:
        if lead.assigned_to_id is not None:
            by_member.setdefault(lead.assigned_to_id, []).append(lead)

    response: list[TeamMemberResponse] = []
    for member in members:
        assigned = by_member.get(member.id, [])
        response.append(
            TeamMemberResponse(
                id=member.id,
                name=member.name,
                role=member.role,
                specialty=member.specialty,
                initials=member.initials,
                avatar_color=member.avatar_color,
                is_active=member.is_active,
                assigned_count=len(assigned),
                contacted_count=sum(1 for l in assigned if l.status in {"contacted", "replied", "booked", "proposal", "won"}),
                proposal_count=sum(1 for l in assigned if l.status == "proposal"),
                won_count=sum(1 for l in assigned if l.status == "won"),
                pipeline_value=sum(l.estimated_value or 0 for l in assigned if l.status not in {"lost", "archived"}),
            )
        )
    return response


@router.post("/team", response_model=TeamMemberResponse)
async def create_team_member(
    payload: TeamMemberCreate,
    db: AsyncSession = Depends(get_db),
    actor: Actor = Depends(require_write_access),
):
    member = TeamMember(**payload.model_dump())
    db.add(member)
    try:
        await db.commit()
    except IntegrityError:
        await db.rollback()
        raise HTTPException(status_code=409, detail="A team member with this name already exists.") from None
    await db.refresh(member)
    return TeamMemberResponse(
        id=member.id,
        name=member.name,
        role=member.role,
        specialty=member.specialty,
        initials=member.initials,
        avatar_color=member.avatar_color,
        is_active=member.is_active,
    )


@router.get("/outreach/due", response_model=list[OutreachResponse])
async def get_due_outreach(
    limit: int = Query(50, ge=1, le=200),
    db: AsyncSession = Depends(get_db),
):
    stmt = (
        select(OutreachLog)
        .where(OutreachLog.status == "draft")
        .order_by(OutreachLog.step_number.asc(), OutreachLog.created_at.asc(), OutreachLog.id.asc())
        .limit(limit)
    )
    result = await db.execute(stmt)
    return result.scalars().all()


@router.get("/outreach/suppressions", response_model=list[SuppressionResponse])
async def list_suppressions(
    limit: int = Query(100, ge=1, le=500),
    db: AsyncSession = Depends(get_db),
):
    stmt = select(SuppressedEmail).order_by(SuppressedEmail.created_at.desc(), SuppressedEmail.id.desc()).limit(limit)
    result = await db.execute(stmt)
    return result.scalars().all()


@router.post("/outreach/suppressions", response_model=SuppressionResponse)
async def add_suppression(
    payload: SuppressionCreate,
    db: AsyncSession = Depends(get_db),
    actor: Actor = Depends(require_write_access),
):
    entry = SuppressedEmail(
        email=payload.email,
        reason=payload.reason,
        source=payload.source,
    )
    db.add(entry)
    try:
        await db.commit()
    except IntegrityError:
        await db.rollback()
        raise HTTPException(status_code=409, detail="Email is already on the suppression list.") from None
    await db.refresh(entry)
    return entry


@router.delete("/outreach/suppressions/{suppression_id}", status_code=204)
async def remove_suppression(
    suppression_id: int,
    db: AsyncSession = Depends(get_db),
    actor: Actor = Depends(require_write_access),
):
    entry = (
        await db.execute(select(SuppressedEmail).where(SuppressedEmail.id == suppression_id))
    ).scalar_one_or_none()
    if entry is None:
        raise HTTPException(status_code=404, detail="Suppression entry not found")
    await db.delete(entry)
    await db.commit()
    return Response(status_code=204)


@router.post("/leads/{lead_id}/outreach", response_model=OutreachResponse)
async def create_lead_outreach(
    lead_id: int,
    payload: OutreachCreate,
    db: AsyncSession = Depends(get_db),
    actor: Actor = Depends(require_write_access),
):
    lead = (await db.execute(select(Lead).where(Lead.id == lead_id))).scalar_one_or_none()
    if lead is None:
        raise HTTPException(status_code=404, detail="Lead not found")

    member_id = payload.member_id if payload.member_id is not None else lead.assigned_to_id
    if member_id is not None:
        member = (await db.execute(select(TeamMember).where(TeamMember.id == member_id))).scalar_one_or_none()
        if member is None:
            raise HTTPException(status_code=404, detail="Team member not found")

    # Defaults name no source: no post title, no username. What the user wrote themselves is theirs to send.
    ai_pitch = None
    founder_name = None
    if lead.enrichment_json:
        try:
            enrichment = json.loads(lead.enrichment_json)
            if isinstance(enrichment, dict):
                if isinstance(enrichment.get("outreach_pitch"), str):
                    ai_pitch = enrichment["outreach_pitch"].strip() or None
                if isinstance(enrichment.get("founder_name"), str):
                    founder_name = enrichment["founder_name"].strip() or None
        except Exception:
            ai_pitch = None
    if ai_pitch and reveals_source(ai_pitch):
        ai_pitch = None
    subject = payload.subject or (f"quick idea for {lead.company_name}" if lead.company_name else "quick idea")[:255]
    body = payload.body or ai_pitch or safe_fallback_pitch(
        founder_name, lead.company_name, "how your product comes across in its first few seconds"
    )

    log = OutreachLog(
        lead_id=lead.id,
        member_id=member_id,
        step_number=payload.step_number,
        channel=payload.channel,
        subject=subject,
        body=body,
        status="draft",
    )
    db.add(log)
    await db.commit()
    await db.refresh(log)
    return log


@router.patch("/outreach/{outreach_id}", response_model=OutreachResponse)
async def update_outreach(
    outreach_id: int,
    payload: OutreachUpdate,
    db: AsyncSession = Depends(get_db),
    actor: Actor = Depends(require_write_access),
):
    log = (await db.execute(select(OutreachLog).where(OutreachLog.id == outreach_id))).scalar_one_or_none()
    if log is None:
        raise HTTPException(status_code=404, detail="Outreach entry not found")

    lead = (await db.execute(select(Lead).where(Lead.id == log.lead_id))).scalar_one_or_none()
    now = datetime.now(timezone.utc)

    if payload.status == "sent" and log.status != "sent":
        await _enforce_daily_send_cap(db, now)
        log.sent_at = now
        if not log.recipient_email and lead is not None and lead.contact_email:
            log.recipient_email = lead.contact_email.strip().lower()
        if lead is not None and lead.status in {"new", "qualified"}:
            lead.status = "contacted"

    elif payload.status in {"replied", "positive_reply"}:
        log.replied_at = now
        if log.sent_at is None:
            log.sent_at = now
        if lead is not None and lead.status not in {"booked", "proposal", "won"}:
            lead.status = "replied"

    elif payload.status == "bounced":
        target_email = log.recipient_email or (lead.contact_email if lead is not None else None)
        await _suppress_email_if_missing(db, target_email, reason="bounce", source="outreach_patch")

    updates = payload.model_dump(exclude_unset=True)
    for field, value in updates.items():
        setattr(log, field, value)

    await db.commit()
    await db.refresh(log)
    return log


@router.post("/outreach/{outreach_id}/send", response_model=OutreachResponse)
async def send_outreach_entry(
    outreach_id: int,
    payload: OutreachSendRequest | None = Body(default=None),
    db: AsyncSession = Depends(get_db),
    actor: Actor = Depends(require_write_access),
):
    log = (await db.execute(select(OutreachLog).where(OutreachLog.id == outreach_id))).scalar_one_or_none()
    if log is None:
        raise HTTPException(status_code=404, detail="Outreach entry not found")
    if log.channel != "email":
        raise HTTPException(status_code=400, detail="Only email outreach entries can be sent directly.")
    if log.status != "draft":
        raise HTTPException(status_code=409, detail=f"Outreach entry is already '{log.status}'.")

    lead = (await db.execute(select(Lead).where(Lead.id == log.lead_id))).scalar_one_or_none()
    if lead is None:
        raise HTTPException(status_code=404, detail="Lead not found")
    if not lead.contact_email:
        raise HTTPException(status_code=400, detail="Lead has no contact email. Run Research or add an email first.")
    if not lead.mx_verified:
        raise HTTPException(status_code=400, detail="Recipient domain MX record is not verified.")

    now = datetime.now(timezone.utc)
    recipient = lead.contact_email.strip().lower()
    domain = recipient.rsplit("@", 1)[-1].strip().lower() if "@" in recipient else ""

    await _ensure_not_suppressed(db, recipient)
    await _enforce_daily_send_cap(db, now)
    await _check_duplicate_company_send(db, lead, recipient, log.step_number, now)

    mx_ok = await _verify_recipient_mx(domain)
    lead.mx_checked_at = now
    if not mx_ok:
        lead.mx_verified = False
        await db.commit()
        raise HTTPException(status_code=400, detail="Recipient domain MX record is not verified.")

    claim = await db.execute(
        update(OutreachLog)
        .where(OutreachLog.id == outreach_id, OutreachLog.status == "draft")
        .values(status="sending")
    )
    if claim.rowcount != 1:
        await db.rollback()
        raise HTTPException(status_code=409, detail="Outreach entry is already sending or sent.")
    await db.commit()

    try:
        result = await send_outreach_email(
            to_email=recipient,
            subject=log.subject,
            body=log.body,
            provider=payload.provider if payload else None,
        )
    except MailerConfigError as err:
        await db.execute(
            update(OutreachLog)
            .where(OutreachLog.id == outreach_id, OutreachLog.status == "sending")
            .values(status="draft", error_message=str(err)[:500])
        )
        await db.commit()
        raise HTTPException(status_code=400, detail=str(err)) from None
    except MailerSendError as err:
        await db.execute(
            update(OutreachLog)
            .where(OutreachLog.id == outreach_id, OutreachLog.status == "sending")
            .values(status="draft", error_message=str(err)[:500])
        )
        await db.commit()
        raise HTTPException(status_code=502, detail=str(err)) from None
    except Exception as exc:
        await db.execute(
            update(OutreachLog)
            .where(OutreachLog.id == outreach_id, OutreachLog.status == "sending")
            .values(status="draft", error_message=f"Unexpected send error: {type(exc).__name__}")
        )
        await db.commit()
        raise

    sent_at = datetime.now(timezone.utc)
    await db.execute(
        update(OutreachLog)
        .where(OutreachLog.id == outreach_id)
        .values(
            status="sent",
            sent_at=sent_at,
            recipient_email=recipient,
            provider=result.provider,
            provider_message_id=result.message_id,
            error_message=None,
        )
    )
    if lead.status in {"new", "qualified"}:
        await db.execute(
            update(Lead)
            .where(Lead.id == lead.id)
            .values(status="contacted")
        )

    await db.commit()
    refreshed = (await db.execute(select(OutreachLog).where(OutreachLog.id == outreach_id))).scalar_one()
    return refreshed