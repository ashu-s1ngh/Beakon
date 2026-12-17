import unicodedata
from datetime import datetime, timedelta, timezone
from itertools import pairwise
from typing import Annotated, Literal, Optional

from pydantic import AfterValidator, BaseModel, ConfigDict, Field, HttpUrl, StringConstraints, field_validator
from pydantic_core import PydanticCustomError

from app.core.url_security import is_public_https_url

# Sizes of the `leads.url` column and of the `title`, `source` and `author` columns.
URL_MAX_LENGTH = 255
WEBSITE_URL_MAX_LENGTH = 512
TEXT_MAX_LENGTH = 255
CONTEXT_MAX_LENGTH = 700
TAG_MAX_LENGTH = 50
TAGS_MAX_COUNT = 20
PUBLISHED_AT_MAX_AHEAD = timedelta(hours=1)

REFUSED_CATEGORIES = frozenset({"Cc", "Cf", "Zl", "Zp"})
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


def _sanitize_context_text(value: object) -> str | None:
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
        return _sanitize_context_text(value)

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
OUTREACH_CHANNELS = Literal["email", "linkedin", "x_dm"]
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
    enrichment_json: Optional[str] = None
    ai_score: Optional[int] = None
    icp_fit: Optional[int] = None
    radar_score: Optional[int] = None
    published_at: Optional[datetime] = None
    created_at: datetime
    updated_at: Optional[datetime] = None


class LeadUpdate(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True, extra="forbid")

    status: Optional[LEAD_STATUSES] = None
    assigned_to_id: Optional[int] = Field(default=None, ge=1)
    estimated_value: Optional[int] = Field(default=None, ge=0, le=10_000_000)
    notes: Optional[Annotated[str, StringConstraints(max_length=NOTES_MAX_LENGTH), PLAIN]] = None
    outreach_pitch: Optional[Annotated[str, StringConstraints(max_length=NOTES_MAX_LENGTH), PLAIN]] = None
    contact_email: Optional[Annotated[str, StringConstraints(min_length=3, max_length=255), PLAIN]] = None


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


class OutreachCreate(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True, extra="forbid")

    member_id: Optional[int] = Field(default=None, ge=1)
    step_number: int = Field(default=1, ge=1, le=4)
    channel: OUTREACH_CHANNELS = "email"
    subject: Optional[Text] = None
    body: Optional[Annotated[str, StringConstraints(min_length=1, max_length=NOTES_MAX_LENGTH), PLAIN]] = None


class OutreachUpdate(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True, extra="forbid")

    status: Optional[OUTREACH_STATUSES] = None
    subject: Optional[Text] = None
    body: Optional[Annotated[str, StringConstraints(min_length=1, max_length=NOTES_MAX_LENGTH), PLAIN]] = None


class OutreachSendRequest(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True, extra="forbid")

    provider: Optional[Literal["auto", "smtp", "resend"]] = None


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
    provider: Optional[str] = None
    provider_message_id: Optional[str] = None
    error_message: Optional[str] = None
    sent_at: Optional[datetime] = None
    replied_at: Optional[datetime] = None
    created_at: datetime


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
    "product_hunt", "vc_funding", "show_hn", "launch_hn", "hn_hiring", "reddit", "github", "youtube", "rss", "greenhouse"
]


class RadarConfigUpdate(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True, extra="forbid")

    agency_mode: Literal["video_creative", "ai_software"] = "video_creative"
    industry: ShortIcpText = "B2B SaaS, AI tools"
    company_size: Annotated[str, StringConstraints(min_length=1, max_length=100), PLAIN] = "2-50 employees"
    offer: ShortIcpText = "Product videos & creative strategy"
    target_location: ShortIcpText = "India"
    enabled_sources: list[ALLOWED_RADAR_SOURCES] = Field(
        default_factory=lambda: ["product_hunt", "vc_funding", "show_hn", "reddit", "github"],
        max_length=10,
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
    updated_at: datetime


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