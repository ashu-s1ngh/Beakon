import re
import unicodedata
from datetime import datetime, timedelta, timezone
from itertools import pairwise
from typing import Annotated, Literal, Optional

from pydantic import AfterValidator, BaseModel, BeforeValidator, ConfigDict, computed_field, Field, HttpUrl, StringConstraints, field_validator, model_validator
from pydantic_core import PydanticCustomError

from app.core.url_security import is_public_https_url
from app.services.drafts import INDIA

# Sizes of the `leads.url` column and of the `title`, `source` and `author` columns.
URL_MAX_LENGTH = 255
WEBSITE_URL_MAX_LENGTH = 512
TEXT_MAX_LENGTH = 255
CONTEXT_MAX_LENGTH = 700
TAG_MAX_LENGTH = 50
TAGS_MAX_COUNT = 20
PUBLISHED_AT_MAX_AHEAD = timedelta(hours=1)

REFUSED_CATEGORIES = frozenset({"Cc", "Cf", "Zl", "Zp"})

# An address Beakon will send to: a plain local part and a named domain with a letter TLD. Refused (found
# 2026-12-21): quoted local parts ("x"@acme.io), IP literals (a@[127.0.0.1], a@1.2.3.4) and dotless domains (a@b,
# x@localhost), which were saved or even sent. Real business addresses never need them.
SENDABLE_EMAIL_RE = re.compile(
    r"^[a-z0-9](?:[a-z0-9._%+-]{0,62}[a-z0-9_%+-])?@(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.){1,8}[a-z]{2,24}$"
)


def is_sendable_email(value: str | None) -> bool:
    return bool(value) and bool(SENDABLE_EMAIL_RE.match(value.strip().lower())) and ".." not in value
JOINERS = ("\N{ZERO WIDTH JOINER}", "\N{ZERO WIDTH NON-JOINER}")


def refuse_control_characters(text: str) -> str:
    misplaced = (
        text.startswith(JOINERS)
        or text.endswith(JOINERS)
        or any(one in JOINERS and other in JOINERS for one, other in pairwise(text))
    )
    if misplaced or any(
        character not in JOINERS and unicodedata.category(character) in REFUSED_CATEGORIES
        for character in text
    ):
        raise PydanticCustomError(
            "text_has_control_characters",
            "Text should not contain control or invisible formatting characters",
        )
    return text


def clean_context(value: object) -> str | None:
    if value is None:
        return None
    text = " ".join(str(value).split())
    if not text:
        return None
    cleaned = "".join(
        ch for ch in text if ch in JOINERS or unicodedata.category(ch) not in REFUSED_CATEGORIES
    ).strip()
    return cleaned[:CONTEXT_MAX_LENGTH] or None


PLAIN = AfterValidator(refuse_control_characters)

LINE_BREAKS = ("\r\n", "\r")


def refuse_control_characters_but_line_breaks(text: str) -> str:
    """For message bodies and notes: paragraphs and tabs are kept (CRLF becomes LF); every other control or
    invisible formatting character is refused, as in one-line text."""
    for brk in LINE_BREAKS:
        text = text.replace(brk, "\n")
    for line in text.split("\n"):
        refuse_control_characters(line.replace("\t", " "))
    return text


MULTILINE = AfterValidator(refuse_control_characters_but_line_breaks)

Text = Annotated[str, StringConstraints(min_length=1, max_length=TEXT_MAX_LENGTH), PLAIN]
ContextText = Annotated[str, StringConstraints(max_length=CONTEXT_MAX_LENGTH), PLAIN]
Author = Annotated[str, StringConstraints(max_length=TEXT_MAX_LENGTH), PLAIN]
Tag = Annotated[str, StringConstraints(min_length=1, max_length=TAG_MAX_LENGTH), PLAIN]


class LeadCreate(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True, extra="forbid")

    title: Text
    url: HttpUrl
    source: Text
    author: Optional[Author] = None
    company_name: Optional[Text] = None
    tech_stack: list[Tag] = Field(default=[], max_length=TAGS_MAX_COUNT)
    website_url: Optional[str] = None
    raw_context: Optional[ContextText] = None
    published_at: Optional[datetime] = None

    @field_validator("published_at")
    @classmethod
    def published_at_in_utc_and_not_ahead(cls, value: datetime | None) -> datetime | None:
        """A source's own date, read as UTC when it names no zone. A date further ahead than clocks can drift is
        not believed (a feed could stamp its items in the future to stay "fresh" forever) and is kept as unknown."""
        if value is None:
            return None
        if value.tzinfo is None or value.utcoffset() is None:
            value = value.replace(tzinfo=timezone.utc)
        value = value.astimezone(timezone.utc)
        if value > datetime.now(timezone.utc) + PUBLISHED_AT_MAX_AHEAD:
            return None
        return value

    @field_validator("author")
    @classmethod
    def empty_author_is_none(cls, author: str | None) -> str | None:
        return author or None

    @field_validator("raw_context", mode="before")
    @classmethod
    def clean_raw_context(cls, value: object) -> str | None:
        return clean_context(value)

    @field_validator("website_url", mode="before")
    @classmethod
    def clean_website_url(cls, value: object) -> str | None:
        if value is None:
            return None
        candidate = str(value).strip()
        if not candidate or len(candidate) > WEBSITE_URL_MAX_LENGTH:
            return None
        if not is_public_https_url(candidate):
            return None
        try:
            return refuse_control_characters(candidate)
        except PydanticCustomError:
            return None

    @field_validator("url")
    @classmethod
    def url_uses_https(cls, url: HttpUrl) -> HttpUrl:
        if url.scheme != "https":
            raise PydanticCustomError("url_not_https", "URL should use the https scheme")
        return url

    @field_validator("url")
    @classmethod
    def url_has_no_credentials(cls, url: HttpUrl) -> HttpUrl:
        if url.username is not None or url.password is not None:
            raise PydanticCustomError("url_has_credentials", "URL should not contain a user name or password")
        return url

    @field_validator("url")
    @classmethod
    def url_is_public(cls, url: HttpUrl) -> HttpUrl:
        if not is_public_https_url(str(url)):
            raise PydanticCustomError("url_not_public", "URL should point to a public HTTPS host")
        return url

    @field_validator("url")
    @classmethod
    def url_fits_the_column(cls, url: HttpUrl) -> HttpUrl:
        if len(str(url)) > URL_MAX_LENGTH:
            raise PydanticCustomError(
                "url_too_long",
                "URL should have at most {max_length} characters once encoded",
                {"max_length": URL_MAX_LENGTH},
            )
        return url


class ManualLeadCreate(LeadCreate):
    source: Text

    @field_validator("source")
    @classmethod
    def source_is_manual(cls, source: str) -> str:
        if source != "manual":
            raise PydanticCustomError("source_not_manual", "Source should be manual")
        return source


LEAD_STATUSES = Literal[
    "new", "qualified", "contacted", "replied", "booked", "proposal", "won", "lost", "archived"
]
OUTREACH_STATUSES = Literal["draft", "sent", "replied", "positive_reply", "bounced"]
OUTREACH_CHANNELS = Literal["email", "linkedin", "x_dm", "instagram", "whatsapp", "phone", "in_person", "other"]
REPLY_OUTCOMES = Literal["interested", "booked", "not_interested", "unsubscribe"]
PITCH_LENGTHS = Literal["short", "standard", "detailed"]
FOLLOW_UP_MAX_DAYS = 60
MANUAL_LOG_MAX_AGE = timedelta(days=365)
NOTES_MAX_LENGTH = 2000


class LeadResponse(BaseModel):
    """A stored lead. Not derived from `LeadCreate`: reading a row must never fail on an input rule."""

    model_config = ConfigDict(from_attributes=True)

    id: int
    title: str
    url: str
    source: str
    author: Optional[str] = None
    tech_stack: list[str] = []
    comfort_score: int
    category: str = "ai_dev"
    confidence_tier: str = "medium_fit"
    score_rationale: list[str] = []
    status: str = "new"
    assigned_to_id: Optional[int] = None
    estimated_value: Optional[int] = None
    notes: Optional[str] = None
    company_name: Optional[str] = None
    website_url: Optional[str] = None
    contact_email: Optional[str] = None
    contact_social_url: Optional[str] = None
    email_source: Optional[str] = None
    mx_verified: bool = False
    mx_checked_at: Optional[datetime] = None
    email_status: Optional[str] = None
    email_checked_for: Optional[str] = None
    email_checked_at: Optional[datetime] = None
    enrichment_json: Optional[str] = None
    added_details: Optional[dict] = None
    research_requested_at: Optional[datetime] = None
    news: Optional[list[dict]] = None
    news_at: Optional[datetime] = None
    ai_score: Optional[int] = None
    icp_fit: Optional[int] = None
    radar_score: Optional[int] = None
    published_at: Optional[datetime] = None
    next_follow_up_at: Optional[datetime] = None
    created_at: datetime
    updated_at: Optional[datetime] = None


class ShortlistReason(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    kind: str
    label: str
    signal: str
    date: datetime
    dated: bool
    url: str


class ShortlistContact(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    kind: str
    value: str
    name: Optional[str] = None
    role: Optional[str] = None
    proof: str
    proof_url: Optional[str] = None


class ShortlistLead(BaseModel):
    lead_id: int
    company_name: Optional[str] = None
    website_url: Optional[str] = None
    radar_score: Optional[int] = None
    source: str
    summary: str
    reason: ShortlistReason
    contact: ShortlistContact
    pitch: str


class ShortlistResponse(BaseModel):
    leads: list[ShortlistLead]
    size: int
    checked_today: int
    daily_limit: int
    waiting: int
    working: bool
    ai_ready: bool
    missed: dict[str, int]


class CleanupLead(BaseModel):
    id: int
    reason: str
    name: str
    source: str
    radar_score: Optional[int] = None


class CleanupPreview(BaseModel):
    leads: list[CleanupLead]
    worked_on: int


class CleanupRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    ids: list[Annotated[int, Field(ge=1, le=2_147_483_647)]] = Field(min_length=1, max_length=2000)


def _utc(value: datetime) -> datetime:
    if value.tzinfo is None or value.utcoffset() is None:
        value = value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc)


def _optional_public_url(value: object, max_length: int = WEBSITE_URL_MAX_LENGTH) -> str:
    """An https link to a public host, or "" for none. Anything else is refused, not silently dropped."""
    candidate = "" if value is None else str(value).strip()
    if not candidate:
        return ""
    if len(candidate) > max_length:
        raise PydanticCustomError("url_too_long", "Link should have at most {max_length} characters", {"max_length": max_length})
    refuse_control_characters(candidate)
    if not is_public_https_url(candidate):
        raise PydanticCustomError("url_not_public", "Link should be an https:// address on a public site")
    return candidate


class LeadUpdate(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True, extra="forbid")

    status: Optional[LEAD_STATUSES] = None
    assigned_to_id: Optional[int] = Field(default=None, ge=1)
    estimated_value: Optional[int] = Field(default=None, ge=0, le=10_000_000)
    notes: Optional[Annotated[str, StringConstraints(max_length=NOTES_MAX_LENGTH), MULTILINE]] = None
    outreach_pitch: Optional[Annotated[str, StringConstraints(max_length=NOTES_MAX_LENGTH), MULTILINE]] = None
    contact_email: Optional[Annotated[str, StringConstraints(min_length=3, max_length=255), PLAIN]] = None
    # Where the company is; null leaves it to what the post says.
    country: Optional[Annotated[str, StringConstraints(max_length=120), PLAIN]] = None
    # A profile found by hand (LinkedIn, X ...); "" clears it.
    contact_social_url: Optional[str] = None
    # A reminder date; null clears it.
    next_follow_up_at: Optional[datetime] = None

    @field_validator("contact_social_url", mode="before")
    @classmethod
    def social_is_public_https(cls, value: object) -> str | None:
        return None if value is None else _optional_public_url(value)

    @field_validator("contact_email", mode="before")
    @classmethod
    def email_is_sendable(cls, value: object) -> object:
        """Blank keeps the old rules (it clears the email); anything else must be an address Beakon can send to."""
        if not isinstance(value, str) or not value.strip():
            return value
        if not is_sendable_email(value):
            raise PydanticCustomError("invalid_email", "Enter an email address like name@company.com")
        return value.strip().lower()

    @field_validator("next_follow_up_at")
    @classmethod
    def follow_up_in_utc_within_a_year(cls, value: datetime | None) -> datetime | None:
        if value is None:
            return None
        value = _utc(value)
        if value > datetime.now(timezone.utc) + MANUAL_LOG_MAX_AGE:
            raise PydanticCustomError("follow_up_too_far", "Follow-up should be within a year")
        return value


SIGNAL_TYPES = Literal["funding", "launch", "hiring", "accelerator", "press", "other"]
MAX_BULK_LEADS = 50
OneLine = Annotated[str, StringConstraints(max_length=120), PLAIN]
Detail = Annotated[str, StringConstraints(max_length=500), PLAIN]


class DmDraft(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True, extra="forbid")

    channel: OUTREACH_CHANNELS
    text: Annotated[str, StringConstraints(min_length=1, max_length=NOTES_MAX_LENGTH), MULTILINE]


def _typed_url(value: object) -> str | None:
    """A link as people type it: "Foo.ai" and "http://foo.ai" are taken as https."""
    text = "" if value is None else str(value).strip()
    if text.lower().startswith("http://"):
        text = "https://" + text[7:]
    elif text and "://" not in text:
        text = "https://" + text
    return _optional_public_url(text) or None


# Leads found by an AI searching the web; app/services/business_profile.py holds what is asked of them.
SEARCH_SOURCE = "Web search"


class AddedLeadCreate(BaseModel):
    """A lead somebody found themselves: Claude, the Add lead form or a CSV row."""

    model_config = ConfigDict(str_strip_whitespace=True, extra="forbid")

    company_name: Text
    website_url: Optional[str] = None
    contact_email: Optional[Annotated[str, StringConstraints(max_length=255), PLAIN]] = None
    contact_social_url: Optional[str] = None
    contact_name: Optional[OneLine] = None
    contact_role: Optional[OneLine] = None
    signal_type: Optional[SIGNAL_TYPES] = None
    signal_summary: Optional[Detail] = None
    signal_date: Optional[datetime] = None
    source_url: Optional[str] = None
    source: Annotated[str, StringConstraints(min_length=1, max_length=64), PLAIN] = "Manual research"
    country: Optional[OneLine] = None
    city: Optional[OneLine] = None
    gap: Optional[Detail] = None
    pitch_opener: Optional[Annotated[str, StringConstraints(max_length=1000), MULTILINE]] = None
    dm_drafts: list[DmDraft] = Field(default_factory=list, max_length=5)
    notes: Optional[Annotated[str, StringConstraints(max_length=NOTES_MAX_LENGTH), MULTILINE]] = None
    status: LEAD_STATUSES = "new"
    tags: list[Tag] = Field(default_factory=list, max_length=TAGS_MAX_COUNT)
    research: bool = False
    merge: bool = False

    @field_validator("website_url", "contact_social_url", "source_url", mode="before")
    @classmethod
    def links_are_public(cls, value: object) -> str | None:
        return _typed_url(value)

    @field_validator("contact_email")
    @classmethod
    def email_is_sendable(cls, value: str | None) -> str | None:
        if not value:
            return None
        if not is_sendable_email(value):
            raise PydanticCustomError("invalid_email", "Enter an email address like name@company.com")
        return value.lower()

    @field_validator("signal_date")
    @classmethod
    def signal_date_is_not_ahead(cls, value: datetime | None) -> datetime | None:
        if value is not None and _utc(value) > datetime.now(timezone.utc) + timedelta(days=1):
            raise PydanticCustomError("signal_date_ahead", "The signal can't be dated in the future")
        # Today's date somewhere east of here is still a few hours ahead.
        return None if value is None else min(_utc(value), datetime.now(timezone.utc))

    @field_validator("tags")
    @classmethod
    def tags_are_written_one_way(cls, value: list[str]) -> list[str]:
        return list(dict.fromkeys(re.sub(r"[\s-]+", "_", tag.lower()) for tag in value))

    @model_validator(mode="after")
    def can_be_found_again(self) -> "AddedLeadCreate":
        if not (self.website_url or self.contact_email or self.contact_social_url):
            raise PydanticCustomError("contact_missing", "Give a website_url, a contact_email or a contact_social_url")
        return self


class AddedLeadsBulk(BaseModel):
    """Each lead is checked on its own, so one bad row doesn't cost the others."""

    model_config = ConfigDict(extra="forbid")

    leads: list[dict] = Field(min_length=1, max_length=MAX_BULK_LEADS)


class AddedLeadResponse(BaseModel):
    outcome: Literal["created", "existing", "merged"]
    matched_on: Optional[Literal["domain", "email", "social_url", "company_name"]] = None
    merged_fields: list[str] = []
    research_queued: bool = False
    warnings: list[str] = []
    lead: LeadResponse


class AddedLeadBulkItem(BaseModel):
    index: int
    outcome: Literal["created", "existing", "merged", "invalid"]
    matched_on: Optional[Literal["domain", "email", "social_url", "company_name"]] = None
    merged_fields: list[str] = []
    research_queued: bool = False
    warnings: list[str] = []
    errors: list[str] = []
    lead: Optional[LeadResponse] = None


class TeamMemberCreate(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True, extra="forbid")

    name: Annotated[str, StringConstraints(min_length=1, max_length=80), PLAIN]
    role: Annotated[str, StringConstraints(min_length=1, max_length=80), PLAIN] = "Account Lead"
    specialty: Annotated[str, StringConstraints(min_length=1, max_length=32), PLAIN] = "fullstack"
    initials: Annotated[str, StringConstraints(min_length=1, max_length=4), PLAIN]
    avatar_color: Annotated[str, StringConstraints(min_length=4, max_length=24), PLAIN] = "#17191c"


class TeamMemberResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    name: str
    role: str
    specialty: str
    initials: str
    avatar_color: str
    is_active: bool = True
    assigned_count: int = 0
    contacted_count: int = 0
    proposal_count: int = 0
    won_count: int = 0
    pipeline_value: int = 0


def _india_time(value: object) -> object:
    return None if isinstance(value, str) and not value.strip() else value


def _planned(value: datetime | None) -> datetime | None:
    if value is None:
        return None
    now = datetime.now(timezone.utc)
    if not now.year - 1 <= value.year <= now.year + 2:
        raise PydanticCustomError("planned_out_of_range", "The planned date should be within a year or so")
    if value.tzinfo is None or value.utcoffset() is None:
        value = value.replace(tzinfo=INDIA)
    return value.astimezone(timezone.utc)


# When to send a draft. A time without a zone is India time; "" is no date.
PlannedAt = Annotated[Optional[datetime], BeforeValidator(_india_time), AfterValidator(_planned)]


class OutreachCreate(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True, extra="forbid")

    member_id: Optional[int] = Field(default=None, ge=1)
    step_number: int = Field(default=1, ge=1, le=4)
    channel: OUTREACH_CHANNELS = "email"
    planned_at: PlannedAt = None
    subject: Optional[Text] = None
    body: Optional[Annotated[str, StringConstraints(min_length=1, max_length=NOTES_MAX_LENGTH), MULTILINE]] = None


class OutreachUpdate(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True, extra="forbid")

    status: Optional[OUTREACH_STATUSES] = None
    planned_at: PlannedAt = None
    subject: Optional[Text] = None
    body: Optional[Annotated[str, StringConstraints(min_length=1, max_length=NOTES_MAX_LENGTH), MULTILINE]] = None
    note: Optional[Annotated[str, StringConstraints(max_length=NOTES_MAX_LENGTH), MULTILINE]] = None


ContactDetail = Annotated[str, StringConstraints(max_length=255), PLAIN]
MessageBody = Annotated[str, StringConstraints(max_length=NOTES_MAX_LENGTH), MULTILINE]


def _own_address(value: Optional[str]) -> Optional[str]:
    if value in (None, ""):
        return None
    if not is_sendable_email(value):
        raise ValueError("from_email must be an email address")
    return value.lower()


class ManualOutreachCreate(BaseModel):
    """Contact the user made outside Beakon: their own inbox, a DM, a call. Logged, never sent."""

    model_config = ConfigDict(str_strip_whitespace=True, extra="forbid")

    channel: OUTREACH_CHANNELS = "email"
    contact_detail: Optional[ContactDetail] = None
    subject: Optional[Annotated[str, StringConstraints(max_length=TEXT_MAX_LENGTH), PLAIN]] = None
    body: Optional[MessageBody] = None
    note: Optional[MessageBody] = None
    sent_at: Optional[datetime] = None
    # Left out, it is the step after the last one sent.
    step_number: Optional[int] = Field(default=None, ge=1, le=4)
    # The owner's address it went out from, so a follow-up from Beakon keeps it.
    from_email: Optional[str] = Field(default=None, max_length=254)
    follow_up_days: int = Field(default=4, ge=0, le=FOLLOW_UP_MAX_DAYS)

    @field_validator("from_email")
    @classmethod
    def from_is_an_address(cls, value: Optional[str]) -> Optional[str]:
        return _own_address(value)

    @field_validator("sent_at")
    @classmethod
    def sent_at_is_past_and_recent(cls, value: datetime | None) -> datetime | None:
        if value is None:
            return None
        value = _utc(value)
        now = datetime.now(timezone.utc)
        if value > now + PUBLISHED_AT_MAX_AHEAD:
            raise PydanticCustomError("sent_at_in_future", "A logged contact can't be in the future")
        if value < now - MANUAL_LOG_MAX_AGE:
            raise PydanticCustomError("sent_at_too_old", "A logged contact should be within the last year")
        return value


class ReplyCreate(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True, extra="forbid")

    outcome: REPLY_OUTCOMES
    note: Optional[MessageBody] = None


class WorkSample(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True, extra="forbid")

    title: Annotated[str, StringConstraints(min_length=1, max_length=80), PLAIN]
    url: str

    @field_validator("url", mode="before")
    @classmethod
    def url_is_public_https(cls, value: object) -> str:
        url = _optional_public_url(value)
        if not url:
            raise PydanticCustomError("url_required", "Each piece of work needs a link")
        return url


Long = Annotated[str, StringConstraints(max_length=800), MULTILINE]


class BusinessProfileUpdate(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True, extra="forbid")

    business_name: Annotated[str, StringConstraints(max_length=120), PLAIN] = ""
    website_url: Optional[str] = None
    what_we_sell: Long = ""
    who_we_help: Long = ""
    why_they_buy: Long = ""
    proof: Long = ""
    avoid: Annotated[str, StringConstraints(max_length=400), MULTILINE] = ""
    places: Annotated[str, StringConstraints(max_length=200), PLAIN] = ""

    @field_validator("website_url", mode="before")
    @classmethod
    def link_is_public(cls, value: object) -> str | None:
        return _typed_url(value)


class BusinessProfileResponse(BaseModel):
    business_name: str = ""
    website_url: str = ""
    what_we_sell: str = ""
    who_we_help: str = ""
    why_they_buy: str = ""
    proof: str = ""
    avoid: str = ""
    places: str = ""
    # What a good search still needs, in words.
    missing: list[str] = []
    updated_at: Optional[datetime] = None


class OutreachProfileUpdate(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True, extra="forbid")

    sender_name: Annotated[str, StringConstraints(max_length=80), PLAIN] = ""
    from_name: Annotated[str, StringConstraints(max_length=80), PLAIN] = ""
    sender_title: Annotated[str, StringConstraints(max_length=120), PLAIN] = ""
    portfolio_url: str = ""
    booking_url: str = ""
    work_samples: list[WorkSample] = Field(default_factory=list, max_length=3)
    closing_line: Annotated[str, StringConstraints(max_length=300), PLAIN] = ""
    postal_address: Annotated[str, StringConstraints(max_length=200), PLAIN] = ""
    include_in_emails: bool = True
    pitch_length: PITCH_LENGTHS = "standard"
    # Left out: stays as it is.
    default_from: Optional[str] = Field(default=None, max_length=254)

    @field_validator("default_from")
    @classmethod
    def default_from_is_an_address(cls, value: Optional[str]) -> Optional[str]:
        return "" if value == "" else _own_address(value)

    @field_validator("portfolio_url", "booking_url", mode="before")
    @classmethod
    def links_are_public_https(cls, value: object) -> str:
        return _optional_public_url(value)

    @field_validator("sender_name", "sender_title", "from_name", "postal_address")
    @classmethod
    def one_line(cls, value: str) -> str:
        return " ".join(value.split())


class OutreachProfileResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    sender_name: str = ""
    from_name: str = ""
    sender_title: str = ""
    portfolio_url: str = ""
    booking_url: str = ""
    work_samples: list[dict] = []
    closing_line: str = ""
    postal_address: str = ""
    include_in_emails: bool = True
    pitch_length: str = "standard"
    default_from: str = ""
    # What is added under every email, exactly as it will be sent ("" when nothing is).
    signature: str = ""


class OutreachSendRequest(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True, extra="forbid")

    provider: Optional[Literal["auto", "gmail", "smtp", "resend"]] = None
    # The mark of the card the owner read (GET /outreach/today). If the email is another by now, it isn't sent.
    version: Optional[Annotated[str, StringConstraints(pattern=r"^[0-9a-f]{16}$")]] = None
    # One of the Gmail send-as addresses. Left out: a follow-up uses the first email's address, a first email the default one.
    from_email: Optional[str] = Field(default=None, max_length=254)

    @field_validator("from_email")
    @classmethod
    def from_is_an_address(cls, value: Optional[str]) -> Optional[str]:
        return _own_address(value)


class OutreachResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    lead_id: int
    member_id: Optional[int] = None
    step_number: int
    channel: str
    subject: str
    body: str
    status: str
    recipient_email: Optional[str] = None
    sender_email: Optional[str] = None
    provider: Optional[str] = None
    provider_message_id: Optional[str] = None
    error_message: Optional[str] = None
    sent_at: Optional[datetime] = None
    replied_at: Optional[datetime] = None
    bounced_at: Optional[datetime] = None
    planned_at: Optional[datetime] = None
    contact_detail: Optional[str] = None
    note: Optional[str] = None
    created_at: datetime

    @computed_field
    @property
    def planned_india(self) -> Optional[str]:
        """The planned time on an Indian clock, in the form the API takes."""
        return self.planned_at.astimezone(INDIA).strftime("%Y-%m-%dT%H:%M") if self.planned_at else None


class LoggedContactResponse(OutreachResponse):
    # True when this email was in the history before: nothing was added.
    already_recorded: bool = False


class DraftResponse(OutreachResponse):
    company_name: str
    contact_email: Optional[str] = None
    # This step, or a later one, went out: the draft can't be sent.
    already_sent: bool = False


class TodayEmail(DraftResponse):
    """One email as it goes out if the owner presses Send now."""

    from_email: Optional[str] = None
    final_subject: str
    final_text: str
    version: str
    # Days since the day it was planned for.
    days_late: int = 0
    # Why it can't be sent now, in words.
    problem: Optional[str] = None


class TodayResponse(BaseModel):
    day: str
    sent_today: int
    daily_cap: int
    # More than one Gmail address and none chosen: the owner has to say which one is used.
    choose_sender: bool = False
    emails: list[TodayEmail]


class ScanRunResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    source: str
    keyword: str
    status: str
    fetched_count: int
    saved_count: int
    skipped_count: int
    error_type: Optional[str] = None
    started_at: datetime
    finished_at: Optional[datetime] = None


ShortIcpText = Annotated[str, StringConstraints(min_length=1, max_length=200), PLAIN]
ALLOWED_RADAR_SOURCES = Literal[
    "product_hunt", "vc_funding", "show_hn", "launch_hn", "hn_hiring", "reddit", "github", "youtube", "rss", "greenhouse",
    "yc_directory", "github_launches", "creative_jobs", "hn_freelance",
]


class RadarConfigUpdate(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True, extra="forbid")

    agency_mode: Literal["video_creative", "ai_software", "full_service"] = "video_creative"
    industry: ShortIcpText = "B2B SaaS, AI tools"
    company_size: Annotated[str, StringConstraints(min_length=1, max_length=100), PLAIN] = "2-50 employees"
    offer: ShortIcpText = "Product videos & creative strategy"
    target_location: ShortIcpText = "India"
    enabled_sources: list[ALLOWED_RADAR_SOURCES] = Field(
        default_factory=lambda: ["product_hunt", "vc_funding", "show_hn", "reddit"],
        max_length=20,
    )
    weight_gap: int = Field(default=40, ge=0, le=100)
    weight_recency: int = Field(default=30, ge=0, le=100)
    weight_fit: int = Field(default=20, ge=0, le=100)
    weight_contact: int = Field(default=10, ge=0, le=100)
    excluded_domains: Annotated[str, StringConstraints(max_length=1000), PLAIN] = ""
    negative_keywords: Annotated[str, StringConstraints(max_length=1000), PLAIN] = ""
    auto_tune: bool = True


class RadarConfigResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    agency_mode: str = "video_creative"
    industry: str
    company_size: str
    offer: str
    target_location: str
    enabled_sources: list[str]
    weight_gap: int
    weight_recency: int
    weight_fit: int
    weight_contact: int
    excluded_domains: str = ""
    negative_keywords: str = ""
    auto_tune: bool
    expanded_keywords: list[str] = Field(default_factory=list)
    updated_at: datetime

    @field_validator("expanded_keywords", mode="before")
    @classmethod
    def none_is_empty(cls, value: object) -> object:
        return [] if value is None else value


class SuppressionCreate(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True, extra="forbid")

    email: Annotated[str, StringConstraints(min_length=3, max_length=255), PLAIN]
    reason: Annotated[str, StringConstraints(min_length=1, max_length=64), PLAIN] = "unsubscribe"
    source: Optional[Annotated[str, StringConstraints(min_length=1, max_length=64), PLAIN]] = "manual"

    @field_validator("email")
    @classmethod
    def normalize_email(cls, value: str) -> str:
        clean = value.strip().lower()
        if "@" not in clean or "." not in clean.split("@", 1)[1]:
            raise PydanticCustomError("invalid_email", "A valid email address is required")
        return clean


class SuppressionResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    email: str
    reason: str
    source: Optional[str] = None
    created_at: datetime