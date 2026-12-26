from datetime import datetime, timezone

from sqlalchemy import Boolean, DateTime, event, ForeignKey, Integer, JSON, String, Text
from sqlalchemy.engine import Dialect
from sqlalchemy.orm import Mapped, mapped_column, relationship
from sqlalchemy.types import TypeDecorator

from app.db.base import Base

# Outreach entries that never went out: waiting, replaced by a newer draft, or closed since the owner sent it themselves.
UNSENT_STATUSES = ("draft", "replaced", "closed")
BOOKED_STAGES = ("booked", "proposal", "won")


class UTCDateTime(TypeDecorator[datetime]):
    impl = DateTime(timezone=True)
    cache_ok = True

    def process_bind_param(self, value: datetime | None, dialect: Dialect) -> datetime | None:
        if value is None:
            return None
        if value.tzinfo is None or value.utcoffset() is None:
            value = value.replace(tzinfo=timezone.utc)
        value = value.astimezone(timezone.utc)
        return value.replace(tzinfo=None) if dialect.name == "sqlite" else value

    def process_result_value(self, value: datetime | None, dialect: Dialect) -> datetime | None:
        if value is None:
            return None
        if value.tzinfo is None or value.utcoffset() is None:
            return value.replace(tzinfo=timezone.utc)
        return value.astimezone(timezone.utc)


class TeamMember(Base):
    __tablename__ = "team_members"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    name: Mapped[str] = mapped_column(String(80), unique=True)
    role: Mapped[str] = mapped_column(String(80))
    specialty: Mapped[str] = mapped_column(String(32), default="fullstack")
    initials: Mapped[str] = mapped_column(String(4))
    avatar_color: Mapped[str] = mapped_column(String(24), default="#17191c")
    is_active: Mapped[bool] = mapped_column(Boolean, default=True, server_default="1")
    created_at: Mapped[datetime] = mapped_column(UTCDateTime(), default=lambda: datetime.now(timezone.utc))

    leads: Mapped[list["Lead"]] = relationship(back_populates="assignee")


class Lead(Base):
    __tablename__ = "leads"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, index=True, autoincrement=True)
    title: Mapped[str] = mapped_column(String(255))
    url: Mapped[str] = mapped_column(String(255), unique=True, index=True)
    source: Mapped[str] = mapped_column(String(255), index=True)
    author: Mapped[str | None] = mapped_column(String(255), nullable=True)
    tech_stack: Mapped[list[str]] = mapped_column(JSON, default=list)
    comfort_score: Mapped[int] = mapped_column(Integer, default=0)
    category: Mapped[str] = mapped_column(String(32), default="ai_dev", server_default="ai_dev")
    confidence_tier: Mapped[str] = mapped_column(String(32), default="medium_fit", server_default="medium_fit")
    score_rationale: Mapped[list[str]] = mapped_column(JSON, default=list)
    status: Mapped[str] = mapped_column(String(32), default="new", server_default="new", index=True)
    assigned_to_id: Mapped[int | None] = mapped_column(
        ForeignKey("team_members.id", ondelete="SET NULL"), nullable=True, index=True
    )
    estimated_value: Mapped[int | None] = mapped_column(Integer, nullable=True)
    notes: Mapped[str | None] = mapped_column(Text, nullable=True)
    raw_context: Mapped[str | None] = mapped_column(Text, nullable=True)
    company_name: Mapped[str | None] = mapped_column(String(255), nullable=True)
    website_url: Mapped[str | None] = mapped_column(String(512), nullable=True)
    # Set by hand or by Claude. Empty: read from the post (app/services/places.py).
    country: Mapped[str | None] = mapped_column(String(120), nullable=True)
    contact_email: Mapped[str | None] = mapped_column(String(255), nullable=True)
    contact_social_url: Mapped[str | None] = mapped_column(String(512), nullable=True)
    email_source: Mapped[str | None] = mapped_column(String(64), nullable=True)
    mx_verified: Mapped[bool] = mapped_column(Boolean, default=False, server_default="0")
    mx_checked_at: Mapped[datetime | None] = mapped_column(UTCDateTime(), nullable=True)
    # The last mailbox check (app/services/email_check.py), and the address it was for.
    email_status: Mapped[str | None] = mapped_column(String(32), nullable=True)
    email_checked_for: Mapped[str | None] = mapped_column(String(320), nullable=True)
    email_checked_at: Mapped[datetime | None] = mapped_column(UTCDateTime(), nullable=True)
    enrichment_json: Mapped[str | None] = mapped_column(Text, nullable=True)
    # What came with a lead somebody added themselves (contact, signal, gap, pitch opener, DM drafts); research never writes here.
    added_details: Mapped[dict | None] = mapped_column(JSON(none_as_null=True), nullable=True)
    # Set while the lead waits for research in the background (app/services/added_leads.py).
    research_requested_at: Mapped[datetime | None] = mapped_column(UTCDateTime(), nullable=True, index=True)
    # When Beakon last researched the lead by itself for the daily shortlist (app/services/shortlist.py).
    shortlist_checked_at: Mapped[datetime | None] = mapped_column(UTCDateTime(), nullable=True, index=True)
    # What happened to the company after the lead was stored, and when Beakon last found some (app/services/company_news.py).
    news: Mapped[list | None] = mapped_column(JSON(none_as_null=True), nullable=True)
    news_at: Mapped[datetime | None] = mapped_column(UTCDateTime(), nullable=True)
    ai_score: Mapped[int | None] = mapped_column(Integer, nullable=True)
    icp_fit: Mapped[int | None] = mapped_column(Integer, nullable=True)
    triage_attempts: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    triaged_at: Mapped[datetime | None] = mapped_column(UTCDateTime(), nullable=True)
    # When the signal itself was posted, as its source states it; None when the source does not say.
    # `created_at` is when Beakon stored it, which says nothing about how fresh the signal is.
    published_at: Mapped[datetime | None] = mapped_column(UTCDateTime(), nullable=True)
    # The full 0-100 score; `comfort_score` (1-5) and `confidence_tier` are derived from it.
    radar_score: Mapped[int | None] = mapped_column(Integer, nullable=True, index=True)
    # When to reach out again. Set when a message goes out (by Beakon or logged by hand), cleared by a reply.
    next_follow_up_at: Mapped[datetime | None] = mapped_column(UTCDateTime(), nullable=True, index=True)
    # The day the lead got to that stage. Empty for leads that got there before these were kept.
    booked_at: Mapped[datetime | None] = mapped_column(UTCDateTime(), nullable=True)
    won_at: Mapped[datetime | None] = mapped_column(UTCDateTime(), nullable=True)
    created_at: Mapped[datetime] = mapped_column(UTCDateTime(), default=lambda: datetime.now(timezone.utc))
    updated_at: Mapped[datetime | None] = mapped_column(
        UTCDateTime(),
        default=lambda: datetime.now(timezone.utc),
        onupdate=lambda: datetime.now(timezone.utc),
        nullable=True,
    )

    assignee: Mapped[TeamMember | None] = relationship(back_populates="leads")
    outreach_logs: Mapped[list["OutreachLog"]] = relationship(back_populates="lead", cascade="all, delete-orphan")


@event.listens_for(Lead.status, "set", active_history=True)
def _date_the_stage(lead: Lead, value: str, old: object, _event: object) -> None:
    """Every way a stage changes goes through here, so none can forget the date. A lead that is stored as booked or
    won right away has no date: nobody said when. From there back to an open stage
    is a correction, and takes the dates away; a lost lead that is taken up again keeps them."""
    if not isinstance(old, str) or value == old:
        return
    now = datetime.now(timezone.utc)
    if value in BOOKED_STAGES:
        if old not in BOOKED_STAGES and lead.booked_at is None:
            lead.booked_at = now
        if value == "won" and lead.won_at is None:
            lead.won_at = now
        elif value != "won":
            lead.won_at = None
    elif old in BOOKED_STAGES and value not in ("lost", "archived"):
        lead.booked_at = lead.won_at = None


class RemovedLead(Base):
    """Where a deleted lead was found, and its site: scans pass over both (app/services/leads.py)."""

    __tablename__ = "removed_leads"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    url: Mapped[str] = mapped_column(String(255), unique=True, index=True)
    site: Mapped[str | None] = mapped_column(String(255), nullable=True, index=True)
    removed_at: Mapped[datetime] = mapped_column(UTCDateTime(), default=lambda: datetime.now(timezone.utc))


class OutreachLog(Base):
    __tablename__ = "outreach_logs"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    lead_id: Mapped[int] = mapped_column(ForeignKey("leads.id", ondelete="CASCADE"), index=True)
    member_id: Mapped[int | None] = mapped_column(ForeignKey("team_members.id", ondelete="SET NULL"), nullable=True)
    step_number: Mapped[int] = mapped_column(Integer, default=1)
    channel: Mapped[str] = mapped_column(String(32), default="email")
    subject: Mapped[str] = mapped_column(String(255))
    body: Mapped[str] = mapped_column(Text)
    status: Mapped[str] = mapped_column(String(32), default="draft", index=True)
    # When the owner wants to send a draft. Beakon never sends one by itself.
    planned_at: Mapped[datetime | None] = mapped_column(UTCDateTime(), nullable=True, index=True)
    recipient_email: Mapped[str | None] = mapped_column(String(255), nullable=True)
    provider: Mapped[str | None] = mapped_column(String(32), nullable=True)
    provider_message_id: Mapped[str | None] = mapped_column(String(255), nullable=True)
    # The Message-ID header and Gmail thread of a sent email, so a follow-up is sent as a reply in the same thread.
    rfc_message_id: Mapped[str | None] = mapped_column(String(255), nullable=True)
    thread_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    # The From address it went out from, so a follow-up can come from the same one.
    sender_email: Mapped[str | None] = mapped_column(String(255), nullable=True)
    error_message: Mapped[str | None] = mapped_column(Text, nullable=True)
    sent_at: Mapped[datetime | None] = mapped_column(UTCDateTime(), nullable=True)
    replied_at: Mapped[datetime | None] = mapped_column(UTCDateTime(), nullable=True)
    bounced_at: Mapped[datetime | None] = mapped_column(UTCDateTime(), nullable=True)
    # For contact made outside Beakon (provider "manual"): where it went (an address, a profile, a number)
    # and what the user wants to remember about it.
    contact_detail: Mapped[str | None] = mapped_column(String(255), nullable=True)
    note: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(UTCDateTime(), default=lambda: datetime.now(timezone.utc))

    lead: Mapped[Lead] = relationship(back_populates="outreach_logs")


class ScanRun(Base):
    __tablename__ = "scan_runs"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    source: Mapped[str] = mapped_column(String(64), index=True)
    keyword: Mapped[str] = mapped_column(String(80))
    status: Mapped[str] = mapped_column(String(32), default="success")
    fetched_count: Mapped[int] = mapped_column(Integer, default=0)
    saved_count: Mapped[int] = mapped_column(Integer, default=0)
    skipped_count: Mapped[int] = mapped_column(Integer, default=0)
    error_type: Mapped[str | None] = mapped_column(String(80), nullable=True)
    started_at: Mapped[datetime] = mapped_column(UTCDateTime(), default=lambda: datetime.now(timezone.utc))
    finished_at: Mapped[datetime | None] = mapped_column(UTCDateTime(), nullable=True)


class RadarConfig(Base):
    __tablename__ = "radar_configs"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    agency_mode: Mapped[str] = mapped_column(String(32), default="video_creative", server_default="video_creative")
    industry: Mapped[str] = mapped_column(String(200), default="B2B SaaS, AI tools")
    company_size: Mapped[str] = mapped_column(String(100), default="2-50 employees")
    offer: Mapped[str] = mapped_column(String(200), default="Product videos & creative strategy")
    target_location: Mapped[str] = mapped_column(String(200), default="India")
    enabled_sources: Mapped[list[str]] = mapped_column(
        JSON, default=lambda: ["product_hunt", "vc_funding", "show_hn", "reddit", "github"]
    )
    weight_gap: Mapped[int] = mapped_column(Integer, default=40)
    weight_recency: Mapped[int] = mapped_column(Integer, default=30)
    weight_fit: Mapped[int] = mapped_column(Integer, default=20)
    weight_contact: Mapped[int] = mapped_column(Integer, default=10)
    excluded_domains: Mapped[str] = mapped_column(Text, default="", server_default="")
    negative_keywords: Mapped[str] = mapped_column(Text, default="", server_default="")
    auto_tune: Mapped[bool] = mapped_column(Boolean, default=True, server_default="1")
    # Search phrases an AI wrote from the industry and offer when they were saved; used before the literal terms.
    expanded_keywords: Mapped[list[str] | None] = mapped_column(JSON, nullable=True, default=list)
    updated_at: Mapped[datetime] = mapped_column(
        UTCDateTime(),
        default=lambda: datetime.now(timezone.utc),
        onupdate=lambda: datetime.now(timezone.utc),
    )


class SuppressedEmail(Base):
    __tablename__ = "suppressed_emails"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    email: Mapped[str] = mapped_column(String(255), unique=True, index=True)
    reason: Mapped[str] = mapped_column(String(64), default="unsubscribe", server_default="unsubscribe")
    source: Mapped[str | None] = mapped_column(String(64), nullable=True)
    created_at: Mapped[datetime] = mapped_column(UTCDateTime(), default=lambda: datetime.now(timezone.utc))


class BusinessProfile(Base):
    """What the owner's business sells, whom it helps and why they buy: one row per workspace."""

    __tablename__ = "business_profiles"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    business_name: Mapped[str] = mapped_column(String(120), default="", server_default="")
    website_url: Mapped[str] = mapped_column(String(512), default="", server_default="")
    what_we_sell: Mapped[str] = mapped_column(String(800), default="", server_default="")
    who_we_help: Mapped[str] = mapped_column(String(800), default="", server_default="")
    why_they_buy: Mapped[str] = mapped_column(String(800), default="", server_default="")
    proof: Mapped[str] = mapped_column(String(800), default="", server_default="")
    avoid: Mapped[str] = mapped_column(String(400), default="", server_default="")
    places: Mapped[str] = mapped_column(String(200), default="", server_default="")
    updated_at: Mapped[datetime] = mapped_column(
        UTCDateTime(),
        default=lambda: datetime.now(timezone.utc),
        onupdate=lambda: datetime.now(timezone.utc),
    )


class OutreachProfile(Base):
    """Who is writing, and the work shown with every email: one row per workspace."""

    __tablename__ = "outreach_profiles"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    sender_name: Mapped[str] = mapped_column(String(80), default="", server_default="")
    # The name in the From line ("Ashu from Monokle"); empty falls back to OUTREACH_FROM_NAME.
    from_name: Mapped[str] = mapped_column(String(80), default="", server_default="")
    sender_title: Mapped[str] = mapped_column(String(120), default="", server_default="")
    portfolio_url: Mapped[str] = mapped_column(String(512), default="", server_default="")
    booking_url: Mapped[str] = mapped_column(String(512), default="", server_default="")
    # Up to three pieces of work: [{"title": ..., "url": ...}].
    work_samples: Mapped[list[dict]] = mapped_column(JSON, default=list)
    closing_line: Mapped[str] = mapped_column(String(300), default="", server_default="")
    # Added only to emails to US companies, whose law asks for it.
    postal_address: Mapped[str] = mapped_column(String(200), default="", server_default="")
    # The Gmail address first emails go out from; a follow-up keeps its first email's. Empty: the account's own.
    default_from: Mapped[str] = mapped_column(String(254), default="", server_default="")
    include_in_emails: Mapped[bool] = mapped_column(Boolean, default=True, server_default="1")
    pitch_length: Mapped[str] = mapped_column(String(16), default="standard", server_default="standard")
    updated_at: Mapped[datetime] = mapped_column(
        UTCDateTime(),
        default=lambda: datetime.now(timezone.utc),
        onupdate=lambda: datetime.now(timezone.utc),
    )
