from datetime import datetime, timedelta, timezone
import json
from typing import NamedTuple

import aiohttp
from fastapi import APIRouter, Body, Depends, HTTPException, Query, Response
from sqlalchemy import case, func, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.auth import Actor, require_api_access, require_write_access
from app.core.config import settings
from app.db.models import BOOKED_STAGES, Lead, OutreachLog, OutreachProfile, ScanRun, SuppressedEmail, TeamMember
from app.db.session import get_db
from app.schemas.lead import (
    DraftResponse,
    is_sendable_email,
    LoggedContactResponse,
    ManualOutreachCreate,
    OutreachCreate,
    OutreachProfileResponse,
    OutreachProfileUpdate,
    ReplyCreate,
    OutreachResponse,
    OutreachSendRequest,
    OutreachUpdate,
    ScanRunResponse,
    SuppressionCreate,
    SuppressionResponse,
    TeamMemberCreate,
    TeamMemberResponse,
)
from app.services.drafts import (
    already_recorded, close_drafts, has_newer_draft, last_sent_steps, MANUAL_SUBJECT, replace_older_drafts, text_version, WENT_OUT, without_re,
)
from app.services.pitch_rules import reveals_source, safe_fallback_pitch
from app.services.email_check import EmailVerdict, check_email, verify_enabled
from app.services.enrichment import check_domain_mx
from app.services.mailer import (
    gmail_senders, mail_readiness, MailerConfigError, MailerSendError, outgoing_text, send_outreach_email, ThreadRef,
)
from app.services.places import NO_ADDRESS, has_address, is_american
from app.services.outreach_profile import build_signature, load_profile, profile_payload
from app.services.providers.base import public_session

router = APIRouter(tags=["Agency"], dependencies=[Depends(require_api_access)])

SENT_STATUSES = ("sent", "replied", "positive_reply")
IN_FLIGHT_OR_SENT_STATUSES = ("sending", "sent", "replied", "positive_reply")
FOLLOWUP_MIN_WAIT_DAYS = 3
DOMAIN_DEDUPE_DAYS = 30
# The reminder set when a message goes out, unless the user picks another.
DEFAULT_FOLLOW_UP_DAYS = 4
# Providers that mean Beakon itself delivered the email. Only these count against the daily cap, which protects
# the sending inbox; contact the user made elsewhere (logged by hand, provider "manual") is never capped.
PLATFORM_PROVIDERS = ("smtp", "resend", "gmail")  # every provider Beakon itself sends through counts toward the daily cap
MANUAL_PROVIDER = "manual"
PROGRESSED_STATUSES = frozenset({"replied", "booked", "proposal", "won"})
CHANNEL_SUBJECTS = {
    "email": MANUAL_SUBJECT, "linkedin": "LinkedIn message", "x_dm": "X message",
    "instagram": "Instagram message", "whatsapp": "WhatsApp message", "phone": "Phone call",
    "in_person": "Met in person", "other": "Contact",
}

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


EMAIL_CHECK_TTL = timedelta(days=30)


async def _mailbox_verdict(lead: Lead, recipient: str, now: datetime, timeout_seconds: float = 12.0) -> EmailVerdict:
    """The mailbox check for `recipient`, reused for 30 days when it was a real answer for this same address."""
    checked_at = lead.email_checked_at
    if checked_at is not None and checked_at.tzinfo is None:
        checked_at = checked_at.replace(tzinfo=timezone.utc)
    if (
        verify_enabled()
        and lead.email_status
        and lead.email_checked_for == recipient
        and checked_at is not None
        and now - checked_at < EMAIL_CHECK_TTL
    ):
        return EmailVerdict(lead.email_status, "reoon")
    verdict = await check_email(recipient, timeout_seconds=timeout_seconds)
    lead.email_status = verdict.status
    lead.email_checked_for = recipient
    lead.email_checked_at = now if verdict.definite else None
    return verdict


async def sent_today_count(db: AsyncSession, now: datetime) -> int:
    day_start = now.replace(hour=0, minute=0, second=0, microsecond=0)
    return (
        await db.execute(
            select(func.count(OutreachLog.id)).where(
                OutreachLog.status.in_(WENT_OUT),
                OutreachLog.provider.in_(PLATFORM_PROVIDERS),
                OutreachLog.sent_at >= day_start,
            )
        )
    ).scalar_one()


async def _enforce_daily_send_cap(db: AsyncSession, now: datetime) -> None:
    if await sent_today_count(db, now) >= settings.OUTREACH_DAILY_CAP:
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
                OutreachLog.channel == "email",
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


async def draft_rows(db: AsyncSession, *conditions, limit: int | None = None) -> list[tuple[OutreachLog, Lead, bool]]:
    """Waiting drafts by planned time, those without one last; each with its lead and whether that step went out already."""
    rows = (await db.execute(
        select(OutreachLog, Lead)
        .join(Lead, Lead.id == OutreachLog.lead_id)
        .where(OutreachLog.status == "draft", *conditions)
        .order_by(
            case((OutreachLog.planned_at.is_(None), 1), else_=0), OutreachLog.planned_at.asc(),
            OutreachLog.step_number.asc(), OutreachLog.created_at.asc(), OutreachLog.id.asc(),
        )
        .limit(limit)
    )).all()
    steps = await last_sent_steps(db, list({lead.id for _, lead in rows}))
    return [(log, lead, log.channel == "email" and log.step_number <= steps.get(lead.id, 0)) for log, lead in rows]


def draft_fields(log: OutreachLog, lead: Lead, already_sent: bool) -> dict:
    return {
        **OutreachResponse.model_validate(log).model_dump(exclude={"planned_india"}),
        "company_name": lead.company_name or lead.title, "contact_email": lead.contact_email, "already_sent": already_sent,
    }


@router.get("/outreach/due", response_model=list[DraftResponse])
async def get_due_outreach(
    limit: int | None = Query(None, ge=1, le=1000),
    db: AsyncSession = Depends(get_db),
):
    """Every waiting draft, unless a limit is asked for."""
    return [draft_fields(*row) for row in await draft_rows(db, limit=limit)]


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

    planned = await replace_older_drafts(db, lead.id, payload.step_number, payload.channel)
    log = OutreachLog(
        lead_id=lead.id,
        member_id=member_id,
        planned_at=payload.planned_at if "planned_at" in payload.model_fields_set else planned,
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


STATUS_WORDS = {
    "draft": "a draft", "sending": "being sent", "sent": "sent", "replied": "answered", "positive_reply": "answered",
    "bounced": "bounced", "replaced": "replaced by a newer draft", "closed": "closed: you sent it yourself",
}
# Never back to draft: an email that went out, or that was replaced, could be sent again.
NEXT_STATUSES = {
    "draft": ("sent",), "sent": ("replied", "positive_reply", "bounced"), "replied": ("positive_reply",),
    "positive_reply": ("replied",), "bounced": ("sent",),
}


@router.patch("/outreach/{outreach_id}", response_model=OutreachResponse)
async def update_outreach(
    outreach_id: int,
    payload: OutreachUpdate,
    db: AsyncSession = Depends(get_db),
    actor: Actor = Depends(require_write_access),
):
    """Text and date of a draft, and what became of an email that went out."""
    # Locked, so an edit and a press on Send can't cross each other.
    log = (await db.execute(select(OutreachLog).where(OutreachLog.id == outreach_id).with_for_update())).scalar_one_or_none()
    if log is None:
        raise HTTPException(status_code=404, detail="Outreach entry not found")

    updates = payload.model_dump(exclude_unset=True)
    for field in ("status", "subject", "body"):
        if field in updates and updates[field] is None:
            del updates[field]
    if log.status != "draft" and {"subject", "body", "planned_at"} & updates.keys():
        raise HTTPException(status_code=409, detail=f"Only a draft can be edited. This email is {STATUS_WORDS.get(log.status, log.status)}.")
    status = updates.get("status", log.status)
    if status != log.status and status not in NEXT_STATUSES.get(log.status, ()):
        if log.status == "sending":
            raise HTTPException(status_code=409, detail="This email is being sent right now.")
        raise HTTPException(status_code=409, detail=f"This email is {STATUS_WORDS.get(log.status, log.status)}, so it can't be marked {STATUS_WORDS.get(status, status)}.")

    lead = (await db.execute(select(Lead).where(Lead.id == log.lead_id))).scalar_one_or_none()
    now = datetime.now(timezone.utc)

    if status == "sent" and log.status == "bounced":
        log.bounced_at = None  # marked by mistake; the address stays blocked until the owner allows it
    elif status == "sent" and log.status != "sent":
        # Marking a draft sent records an email the user sent themselves: logged, not delivered, so not capped.
        log.sent_at = now
        log.provider = log.provider or MANUAL_PROVIDER
        if not log.recipient_email and lead is not None and lead.contact_email:
            log.recipient_email = lead.contact_email.strip().lower()
        if lead is not None:
            _after_contact(lead, now, DEFAULT_FOLLOW_UP_DAYS)

    elif status in {"replied", "positive_reply"} and "status" in updates:
        log.replied_at = log.replied_at or now
        if lead is not None and lead.status not in {"booked", "proposal", "won"}:
            lead.status = "replied"
        if lead is not None:
            lead.next_follow_up_at = None

    elif status == "bounced" and log.status != "bounced":
        log.bounced_at = now
        if lead is not None:
            lead.next_follow_up_at = None
        target_email = log.recipient_email or (lead.contact_email if lead is not None else None)
        await _suppress_email_if_missing(db, target_email, reason="bounce", source="outreach_patch")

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
        raise HTTPException(status_code=409, detail=f"This email is already {STATUS_WORDS.get(log.status, log.status)}.")
    if await has_newer_draft(db, log):
        raise HTTPException(status_code=409, detail="There is a newer draft of this email. Send that one.")

    lead = (await db.execute(select(Lead).where(Lead.id == log.lead_id))).scalar_one_or_none()
    if lead is None:
        raise HTTPException(status_code=404, detail="Lead not found")
    if not lead.contact_email:
        raise HTTPException(status_code=400, detail="Lead has no contact email. Run Research or add an email first.")
    if not is_sendable_email(lead.contact_email):
        raise HTTPException(status_code=400, detail=f"{lead.contact_email} isn't an address Beakon can send to. Fix it on the lead first.")
    # The domain's MX is checked live below for every send, so an address the user added by hand can be sent to
    # without running research again; one that fails the check is refused there.

    email = await outgoing_email(db, log, lead, await load_profile(db), payload.provider if payload else None)
    if email.address_missing:
        raise HTTPException(status_code=400, detail=NO_ADDRESS)
    if payload and payload.version and payload.version != email.version:
        raise HTTPException(status_code=409, detail="This email changed since you opened the page. Read it again, then send it.")
    checked = (log.subject, log.body)

    now = datetime.now(timezone.utc)
    recipient = email.recipient
    domain = recipient.rsplit("@", 1)[-1].strip().lower() if "@" in recipient else ""

    await _ensure_not_suppressed(db, recipient)
    await _enforce_daily_send_cap(db, now)
    await _check_duplicate_company_send(db, lead, recipient, log.step_number, now)

    mx_ok = await _verify_recipient_mx(domain)
    lead.mx_checked_at = now
    lead.mx_verified = mx_ok
    if not mx_ok:
        lead.mx_verified = False
        await db.commit()
        raise HTTPException(status_code=400, detail="Recipient domain MX record is not verified.")

    verdict = await _mailbox_verdict(lead, recipient, now)
    if verdict.blocked:
        await db.commit()
        raise HTTPException(status_code=400, detail=f"Not sent to {recipient}: {verdict.note} Find another address for this lead.")

    claim = await db.execute(
        update(OutreachLog)
        .where(
            OutreachLog.id == outreach_id, OutreachLog.status == "draft",
            OutreachLog.subject == checked[0], OutreachLog.body == checked[1],
        )
        .values(status="sending")
    )
    if claim.rowcount != 1:
        await db.rollback()
        raise HTTPException(status_code=409, detail="This email was just sent or changed. Load the page again.")
    await db.commit()

    chosen_from = (payload.from_email if payload else None) or email.from_email
    try:
        result = await send_outreach_email(
            to_email=recipient,
            subject=email.subject,
            reply_to=email.thread,
            from_email=chosen_from,
            **({"postal_address": email.postal_address} if email.postal_address else {}),
            body=checked[1],
            provider=payload.provider if payload else None,
            signature=email.signature,
            from_name=email.from_name,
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
            rfc_message_id=result.rfc_message_id,
            thread_id=result.thread_id,
            sender_email=result.from_email,
            subject=email.subject,
            error_message=None,
        )
    )
    lead_values: dict = {"next_follow_up_at": sent_at + timedelta(days=DEFAULT_FOLLOW_UP_DAYS)}
    if lead.status in {"new", "qualified"}:
        lead_values["status"] = "contacted"
    await db.execute(update(Lead).where(Lead.id == lead.id).values(**lead_values))

    await db.commit()
    refreshed = (await db.execute(select(OutreachLog).where(OutreachLog.id == outreach_id))).scalar_one()
    return refreshed


class Outgoing(NamedTuple):
    recipient: str
    subject: str
    signature: str
    postal_address: str
    address_missing: bool
    text: str
    thread: ThreadRef | None
    from_email: str | None
    from_name: str

    @property
    def version(self) -> str:
        return text_version(self.recipient, self.subject, self.text)


async def outgoing_email(
    db: AsyncSession, log: OutreachLog, lead: Lead, profile: OutreachProfile | None, provider: str | None = None
) -> Outgoing:
    """A draft exactly as it goes out: what the Today page shows is what Send sends."""
    recipient = (lead.contact_email or "").strip().lower()
    needs_address = bool(is_american(lead)) and not has_address(log.body)
    postal_address = ((profile.postal_address if profile else "") or "").strip() if needs_address else ""
    signature = build_signature(profile)
    subject, thread, first_sender = await _follow_up_thread(db, log, lead.id, recipient)
    from_email = first_sender
    if not from_email and profile is not None and profile.default_from in gmail_senders():
        way = mail_readiness()["sends_with"] if provider is None else provider
        from_email = profile.default_from if way in ("gmail", "auto") else None
    return Outgoing(
        recipient=recipient, subject=subject, signature=signature, postal_address=postal_address,
        address_missing=needs_address and not postal_address, text=outgoing_text(log.body, signature, postal_address),
        thread=thread, from_email=from_email, from_name=(profile.from_name if profile is not None else "") or "",
    )


async def _follow_up_thread(
    db: AsyncSession, log: OutreachLog, lead_id: int, recipient: str
) -> tuple[str, ThreadRef | None, str | None]:
    """A follow-up (step 2 to 4) goes out as a reply to the first email this person got: "Re:" and its subject, and
    the ids that put it in the same thread. An email sent before the ids were kept still gets the "Re:" subject,
    which most inboxes thread on. A first email, or one with no earlier email to this address, is left as it is.
    Also the address the first email came from, so the follow-up comes from the same one."""
    if log.step_number <= 1:
        return log.subject, None, None
    first = (
        await db.execute(
            select(OutreachLog)
            .where(
                OutreachLog.lead_id == lead_id,
                OutreachLog.channel == "email",
                OutreachLog.status.in_(SENT_STATUSES),
                func.lower(OutreachLog.recipient_email) == recipient,
                OutreachLog.id != log.id,
            )
            .order_by(OutreachLog.sent_at.asc(), OutreachLog.id.asc())
            .limit(1)
        )
    ).scalar_one_or_none()
    if first is None:
        return log.subject, None, None
    original = without_re(first.subject)
    if original == MANUAL_SUBJECT:  # logged by hand without its subject: that label is no subject
        original = ""
    subject = f"Re: {original}"[:255] if original else log.subject
    return subject, ThreadRef(rfc_message_id=first.rfc_message_id, thread_id=first.thread_id), first.sender_email


def _after_contact(lead: Lead, when: datetime, follow_up_days: int) -> None:
    """A message went out: the lead is in outreach, and a reminder is set (none when 0 days, or once they answered)."""
    if lead.status in {"new", "qualified"}:
        lead.status = "contacted"
    if lead.status in PROGRESSED_STATUSES or lead.status in {"lost", "archived"}:
        lead.next_follow_up_at = None
    else:
        lead.next_follow_up_at = when + timedelta(days=follow_up_days) if follow_up_days > 0 else None


async def _get_lead(db: AsyncSession, lead_id: int) -> Lead:
    lead = (await db.execute(select(Lead).where(Lead.id == lead_id))).scalar_one_or_none()
    if lead is None:
        raise HTTPException(status_code=404, detail="Lead not found")
    return lead


@router.get("/leads/{lead_id}/outreach", response_model=list[OutreachResponse])
async def list_lead_outreach(lead_id: int, db: AsyncSession = Depends(get_db)):
    """Everything that happened with this lead: drafts, sends, contact logged by hand, replies. Newest first."""
    await _get_lead(db, lead_id)
    rows = (
        await db.execute(
            select(OutreachLog)
            .where(OutreachLog.lead_id == lead_id)
            .order_by(func.coalesce(OutreachLog.sent_at, OutreachLog.created_at).desc(), OutreachLog.id.desc())
            .limit(200)
        )
    ).scalars().all()
    return rows


@router.post("/leads/{lead_id}/touches", response_model=LoggedContactResponse)
async def log_manual_outreach(
    lead_id: int,
    payload: ManualOutreachCreate,
    db: AsyncSession = Depends(get_db),
    actor: Actor = Depends(require_write_access),
):
    """Record contact made outside Beakon: an email from the user's own inbox, a DM, a call. Nothing is sent.

    Not capped and not blocked by the repeat-send guards: those protect what Beakon sends, and this is a record
    of what the user already did. Suppression still applies to email, so a blocked address isn't logged as reached.
    A logged email closes the waiting draft of its step, and one that is stored already is not stored twice."""
    lead = await _get_lead(db, lead_id)
    now = datetime.now(timezone.utc)
    when = payload.sent_at or now

    detail = (payload.contact_detail or "").strip()
    recipient = None
    if payload.channel == "email":
        candidate = (detail or lead.contact_email or "").strip().lower()
        if candidate and "@" in candidate and "." in candidate.split("@", 1)[1]:
            recipient = candidate
            await _ensure_not_suppressed(db, recipient)
    if not detail:
        detail = recipient or (lead.contact_social_url if payload.channel != "email" else "") or ""

    previous_steps = (
        await db.execute(
            select(func.max(OutreachLog.step_number)).where(
                OutreachLog.lead_id == lead.id,
                OutreachLog.channel == payload.channel,
                OutreachLog.status.in_(SENT_STATUSES),
            )
        )
    ).scalar_one_or_none() or 0

    step = payload.step_number or min(4, previous_steps + 1)

    if payload.channel == "email":
        known = await already_recorded(
            db, lead.id, recipient=recipient, when=when, step_number=payload.step_number,
            subject=payload.subject or "", body=payload.body or "",
        )
        await close_drafts(db, lead.id, known.step_number if known else step)
        if known is not None:
            await db.commit()
            await db.refresh(known)
            return LoggedContactResponse.model_validate(known).model_copy(update={"already_recorded": True})

    channel_label = CHANNEL_SUBJECTS.get(payload.channel, "Message")
    log = OutreachLog(
        lead_id=lead.id,
        member_id=lead.assigned_to_id,
        step_number=step,
        channel=payload.channel,
        sender_email=payload.from_email if payload.channel == "email" else None,
        subject=((payload.subject or "").strip() or channel_label)[:255],
        body=(payload.body or "").strip(),
        status="sent",
        recipient_email=recipient,
        provider=MANUAL_PROVIDER,
        sent_at=when,
        contact_detail=detail[:255] or None,
        note=(payload.note or "").strip() or None,
    )
    db.add(log)
    _after_contact(lead, when, payload.follow_up_days)
    await db.commit()
    await db.refresh(log)
    return log


@router.post("/leads/{lead_id}/reply", response_model=OutreachResponse | None)
async def log_lead_reply(
    lead_id: int,
    payload: ReplyCreate,
    db: AsyncSession = Depends(get_db),
    actor: Actor = Depends(require_write_access),
):
    """They answered. Marks the latest message as replied (so reply rates count it), moves the lead on, clears
    the reminder, and on 'unsubscribe' blocks the address for good."""
    lead = await _get_lead(db, lead_id)
    now = datetime.now(timezone.utc)
    latest = (
        await db.execute(
            select(OutreachLog)
            .where(OutreachLog.lead_id == lead.id, OutreachLog.status.in_(("sent", "replied", "positive_reply")))
            .order_by(func.coalesce(OutreachLog.sent_at, OutreachLog.created_at).desc(), OutreachLog.id.desc())
            .limit(1)
        )
    ).scalar_one_or_none()

    if latest is not None:
        latest.status = "positive_reply" if payload.outcome in {"interested", "booked"} else "replied"
        latest.replied_at = latest.replied_at or now
        if payload.note:
            latest.note = "\n".join(part for part in ((latest.note or "").strip(), payload.note.strip()) if part)

    if payload.outcome == "interested":
        if lead.status not in {"booked", "proposal", "won"}:
            lead.status = "replied"
    elif payload.outcome == "booked":
        if lead.status not in {"proposal", "won"}:
            lead.status = "booked"
    else:
        lead.status = "lost"
    lead.next_follow_up_at = None

    if payload.outcome == "unsubscribe":
        email = (latest.recipient_email if latest is not None else None) or lead.contact_email
        await _suppress_email_if_missing(db, email, reason="unsubscribe", source="reply")

    await db.commit()
    if latest is not None:
        await db.refresh(latest)
    return latest


@router.delete("/outreach/{outreach_id}", status_code=204)
async def delete_outreach_entry(
    outreach_id: int,
    db: AsyncSession = Depends(get_db),
    actor: Actor = Depends(require_write_access),
):
    """Remove a draft or a contact logged by hand (a mistake, a duplicate). What Beakon delivered stays: it is
    the record the send guards and the daily cap rely on."""
    log = (await db.execute(select(OutreachLog).where(OutreachLog.id == outreach_id))).scalar_one_or_none()
    if log is None:
        raise HTTPException(status_code=404, detail="Outreach entry not found")
    if log.status in ("replaced", "closed"):
        raise HTTPException(status_code=409, detail="Older drafts stay in the history. They can't be sent.")
    if log.status != "draft" and log.provider != MANUAL_PROVIDER:
        raise HTTPException(status_code=409, detail="Emails Beakon sent can't be deleted from the history.")
    lead_id = log.lead_id
    await db.delete(log)
    await db.flush()

    # If that was the only contact, the lead goes back to not contacted.
    lead = (await db.execute(select(Lead).where(Lead.id == lead_id))).scalar_one_or_none()
    if lead is not None and lead.status == "contacted":
        remaining = (
            await db.execute(
                select(func.count(OutreachLog.id)).where(
                    OutreachLog.lead_id == lead_id, OutreachLog.status.in_(SENT_STATUSES)
                )
            )
        ).scalar_one()
        if remaining == 0:
            lead.status = "new"
            lead.next_follow_up_at = None
    await db.commit()
    return Response(status_code=204)


CONTACTED_STATUSES = ("contacted", "replied", "booked", "proposal", "won", "lost")
REACHED_LOG_STATUSES = SENT_STATUSES


def has_replied():
    """They answered: the lead's stage says so, or a message to it has an answer (a "not interested" is one too)."""
    answered = select(OutreachLog.lead_id).where(OutreachLog.status.in_(("replied", "positive_reply")))
    return Lead.status.in_(tuple(PROGRESSED_STATUSES)) | Lead.booked_at.is_not(None) | Lead.id.in_(answered)


def has_booked():
    return Lead.status.in_(BOOKED_STAGES) | Lead.booked_at.is_not(None)


def has_won():
    return (Lead.status == "won") | Lead.won_at.is_not(None)


def _rate(part: int, whole: int) -> float | None:
    return round(part / whole, 4) if whole else None


@router.get("/outreach/conversion")
async def outreach_conversion(db: AsyncSession = Depends(get_db)):
    """Which sources and which channels turn into replies and calls, counted over every lead in the database, with
    the denominators shown. A lead counts as contacted once anything was sent or logged to it, or its stage says so."""
    reached = select(OutreachLog.lead_id).where(OutreachLog.status.in_(REACHED_LOG_STATUSES)).distinct()
    contacted = (Lead.status.in_(CONTACTED_STATUSES)) | (Lead.id.in_(reached))
    replied = has_replied()
    as_int = lambda cond: func.sum(case((cond, 1), else_=0))  # noqa: E731
    rows = (
        await db.execute(
            select(
                Lead.source,
                func.count(Lead.id),
                as_int(contacted),
                as_int(contacted & replied),
                as_int(contacted & has_booked()),
                as_int(has_won()),
            ).group_by(Lead.source)
        )
    ).all()
    sources = [
        {
            "source": source or "Unknown",
            "leads": int(total or 0),
            "contacted": int(reached_n or 0),
            "replied": int(replied_n or 0),
            "booked": int(booked_n or 0),
            "won": int(won_n or 0),
            "reply_rate": _rate(int(replied_n or 0), int(reached_n or 0)),
            "booked_rate": _rate(int(booked_n or 0), int(reached_n or 0)),
        }
        for source, total, reached_n, replied_n, booked_n, won_n in rows
    ]
    sources.sort(key=lambda row: (-row["contacted"], -row["leads"], row["source"]))

    channel_rows = (
        await db.execute(
            select(
                OutreachLog.channel,
                func.count(func.distinct(OutreachLog.lead_id)),
                func.count(func.distinct(case((has_replied(), OutreachLog.lead_id)))),
            )
            .join(Lead, Lead.id == OutreachLog.lead_id)
            .where(OutreachLog.status.in_(REACHED_LOG_STATUSES))
            .group_by(OutreachLog.channel)
        )
    ).all()
    channels = sorted(
        (
            {"channel": channel, "leads_contacted": int(n or 0), "replied": int(r or 0), "reply_rate": _rate(int(r or 0), int(n or 0))}
            for channel, n, r in channel_rows
        ),
        key=lambda row: -row["leads_contacted"],
    )
    totals = {key: sum(row[key] for row in sources) for key in ("leads", "contacted", "replied", "booked", "won")}
    totals["reply_rate"] = _rate(totals["replied"], totals["contacted"])
    totals["booked_rate"] = _rate(totals["booked"], totals["contacted"])
    return {"sources": sources, "channels": channels, "totals": totals}


@router.get("/outreach/providers")
async def outreach_providers():
    """Whether sending is set up, so the owner (and the dashboard) can tell before pressing Send."""
    return {**mail_readiness(), "email_check": "reoon" if verify_enabled() else "basic"}


@router.post("/outreach/email-check/{lead_id}")
async def check_lead_email(
    lead_id: int,
    db: AsyncSession = Depends(get_db),
    actor: Actor = Depends(require_write_access),
):
    """Checks the lead's address now (or reuses a check under 30 days old) and says what it means."""
    lead = (await db.execute(select(Lead).where(Lead.id == lead_id))).scalar_one_or_none()
    if lead is None:
        raise HTTPException(status_code=404, detail="Lead not found")
    if not lead.contact_email or not is_sendable_email(lead.contact_email):
        raise HTTPException(status_code=400, detail="This lead has no address to check.")
    recipient = lead.contact_email.strip().lower()
    verdict = await _mailbox_verdict(lead, recipient, datetime.now(timezone.utc), timeout_seconds=40.0)
    await db.commit()
    return {"address": recipient, "status": verdict.status, "blocked": verdict.blocked, "note": verdict.note, "by": verdict.by}


@router.get("/leads/{lead_id}/email-footer")
async def get_email_footer(lead_id: int, db: AsyncSession = Depends(get_db)):
    """Whether this company's emails need the postal address (US ones do), and the address that is added."""
    lead = (await db.execute(select(Lead).where(Lead.id == lead_id))).scalar_one_or_none()
    if lead is None:
        raise HTTPException(status_code=404, detail="Lead not found")
    american = is_american(lead)
    address = profile_payload(await load_profile(db))["postal_address"] if american else ""
    return {"american": american, "postal_address": address, "missing": bool(american and not address)}


@router.get("/outreach/profile", response_model=OutreachProfileResponse)
async def get_outreach_profile(db: AsyncSession = Depends(get_db)):
    return OutreachProfileResponse(**profile_payload(await load_profile(db)))


@router.put("/outreach/profile", response_model=OutreachProfileResponse)
async def save_outreach_profile(
    payload: OutreachProfileUpdate,
    db: AsyncSession = Depends(get_db),
    actor: Actor = Depends(require_write_access),
):
    profile = await load_profile(db)
    if profile is None:
        profile = OutreachProfile()
        db.add(profile)
    data = payload.model_dump()
    data["work_samples"] = [dict(item) for item in data["work_samples"]]
    if data["default_from"] is None:
        del data["default_from"]
    elif data["default_from"] and data["default_from"] not in gmail_senders():
        raise HTTPException(status_code=400, detail=f"{data['default_from']} isn't one of your Gmail's send-as addresses.")
    for field, value in data.items():
        setattr(profile, field, value)
    await db.commit()
    await db.refresh(profile)
    return OutreachProfileResponse(**profile_payload(profile))
