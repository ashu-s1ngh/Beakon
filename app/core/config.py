import ipaddress
import re
from typing import Annotated, Literal
from urllib.parse import urlsplit

from pydantic import AliasChoices, AfterValidator, BeforeValidator, Field, SecretStr, field_validator
from pydantic_settings import BaseSettings, NoDecode, SettingsConfigDict
from sqlalchemy.engine import make_url

# The token goes into a request header, so no line break or control character may get that far. GitHub's tokens
# fit; one pasted with quotes or with `Bearer ` in front is refused at start-up, not by GitHub an hour later.
TOKEN_PATTERN = r"[A-Za-z0-9_-]{0,255}"

# One name the API may be called by, as a `Host` header carries it without its port: a DNS name or an IPv4 address,
# or an IPv6 address in its brackets. So no pattern (`*`), port, scheme, path, space or `@` can be an entry.
HOST_PATTERN = r"[a-z0-9.-]+|\[[0-9a-f:.]+\]"

def hide_token(value):
    return SecretStr(value) if isinstance(value, str) else value

def plain_token(secret: SecretStr) -> SecretStr:
    token = secret.get_secret_value().strip()
    if not re.fullmatch(TOKEN_PATTERN, token):
        raise ValueError("GITHUB_TOKEN may hold only ASCII letters, digits, _ and -, at most 255 of them")
    return SecretStr(token)

# Google's OAuth values (client secret, refresh token) go into a form body and a header: printable ASCII, no spaces.
OAUTH_VALUE_PATTERN = r"[\x21-\x7e]{0,2048}"


# A chat webhook for hot-lead alerts: only Discord's and Slack's own addresses, so a typo or a planted value can't
# send lead data anywhere else. The address holds the webhook's secret, so errors never repeat it.
WEBHOOK_PATTERN = (
    r"https://(?:discord\.com|discordapp\.com)/api/webhooks/\d{5,25}/[A-Za-z0-9_-]{20,128}"
    r"|https://hooks\.slack\.com/services/[A-Z0-9]{5,15}/[A-Z0-9]{5,15}/[A-Za-z0-9]{10,48}"
)


def webhook_url(secret: SecretStr) -> SecretStr:
    value = secret.get_secret_value().strip()
    if value and not re.fullmatch(WEBHOOK_PATTERN, value):
        raise ValueError("ALERT_WEBHOOK_URL must be a Discord (discord.com/api/webhooks/...) or Slack (hooks.slack.com/services/...) webhook")
    return SecretStr(value)


def header_safe(secret: SecretStr) -> SecretStr:
    value = secret.get_secret_value().strip()
    if not re.fullmatch(OAUTH_VALUE_PATTERN, value):
        raise ValueError("Gmail credentials may hold only printable characters, no spaces or line breaks")
    return SecretStr(value)


SEND_AS_PATTERN = r"[A-Za-z0-9._%+-]{1,64}@[A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)+"


def address_list(value: str) -> str:
    """Addresses as people type them: commas or semicolons between, a name and <...> around, quotes or
    mailto: in front. What's kept is the bare addresses, lowercased; anything else names the piece it can't read."""
    if any(ord(ch) < 32 or ord(ch) == 127 for ch in value or ""):
        raise ValueError("GMAIL_SEND_AS can't hold line breaks or control characters")
    found: list[str] = []
    for piece in re.split(r"[,;]", value or ""):
        piece = piece.strip().strip("'\"").strip()
        if not piece:
            continue
        inside = re.search(r"<([^<>]*)>", piece)
        candidate = (inside.group(1) if inside else piece).strip().strip("'\"").lower()
        candidate = candidate.removeprefix("mailto:").strip()
        if len(candidate) > 254 or not re.fullmatch(SEND_AS_PATTERN, candidate):
            raise ValueError(f"GMAIL_SEND_AS: {piece[:60]!r} isn't an email address. Use name@domain.com, comma-separated")
        found.append(candidate)
    return ",".join(dict.fromkeys(found))


# A provider key that goes into a request: printable ASCII, no spaces or quotes around it.
def api_key(name: str):
    def check(secret: SecretStr) -> SecretStr:
        key = secret.get_secret_value().strip().strip("'\"").strip()
        if not re.fullmatch(r"[\x21-\x7e]{0,512}", key):
            raise ValueError(f"{name} may hold only printable characters, with no spaces or line breaks")
        return SecretStr(key)
    return check


def mcp_key(secret: SecretStr) -> SecretStr:
    key = api_key("MCP_ACCESS_KEY")(secret)
    if key.get_secret_value() and len(key.get_secret_value()) < 32:
        raise ValueError("MCP_ACCESS_KEY must be at least 32 characters (a long random key)")
    return key


class Settings(BaseSettings):
    PROJECT_NAME: str = "Beakon"
    # The address of a real database carries its password; `repr=False` leaves it out of `repr` and `str` of the settings.
    DATABASE_URL: str = Field(
        default="sqlite+aiosqlite:///./leadsense.db",
        validation_alias=AliasChoices("DATABASE_URL", "Database_URL"),
        repr=False,
    )
    # Echo prints every SQL statement with its values, and only then do database errors show them too; keep it off.
    DB_ECHO: bool = False
    SCHEDULER_ENABLED: bool = True
    # The app's own public address. Render sets it by itself. When it is there, the app scans soon after it wakes.
    RENDER_EXTERNAL_URL: str = ""
    # The floor protects the GitHub search quota; the ceiling keeps scheduler date arithmetic in range.
    SYNC_INTERVAL_MINUTES: int = Field(default=60, ge=5, le=10_080)
    # Optional, empty means none: with one, GitHub's search allows 30 requests a minute and not 10.
    # pydantic repeats a refused value in its error the way the failing check received it. `hide_token` is the
    # outer of the two and runs first, so `plain_token` receives it hidden; in the other order the error shows it.
    GITHUB_TOKEN: Annotated[SecretStr, AfterValidator(plain_token), BeforeValidator(hide_token)] = SecretStr("")
    AUTH_REQUIRED: bool = False
    API_WRITE_KEY: Annotated[SecretStr, AfterValidator(plain_token), BeforeValidator(hide_token)] = SecretStr("")
    SYNC_KEYWORDS: Annotated[list[str], NoDecode] = Field(default_factory=lambda: ["fastapi"], max_length=20)
    GREENHOUSE_BOARDS: Annotated[list[str], NoDecode] = Field(default_factory=list, max_length=50)
    RSS_FEED_URLS: Annotated[list[str], NoDecode] = Field(default_factory=list, max_length=50)
    # News sites Beakon must not open, their subdomains included: their terms allow it only with permission, which was asked
    # for on 25 December 2026. Take a site off the list once it agrees; an empty value pauses none.
    PAUSED_SITES: Annotated[list[str], NoDecode] = Field(
        default_factory=lambda: ["techcrunch.com", "inc42.com", "entrackr.com"], max_length=50
    )
    YOUTUBE_CHANNEL_IDS: Annotated[list[str], NoDecode] = Field(default_factory=list, max_length=50)
    # Largest request body the API accepts, in bytes. The floor keeps every valid lead accepted
    # when the value is mistyped: the fullest one is about 22 KB in its longest JSON spelling.
    MAX_BODY_BYTES: int = Field(default=65_536, ge=32_768, le=10_485_760)
    # Seconds a request body may take to arrive in full, counted from the first read; a slower one gets 408.
    # Thirty lets the largest body through at 17 kbit/s, a poor mobile line, and a lead of a few kilobytes
    # needs a fraction of that. The floor leaves time for lost packets to be sent again.
    BODY_TIMEOUT_SECONDS: int = Field(default=30, ge=5, le=300)
    # Seconds that must pass after a sync started over the API before the next one is let through; 0 switches this off.
    SYNC_COOLDOWN_SECONDS: int = Field(default=10, ge=0, le=3_600)
    # Leads Beakon may research by itself in 24 hours for the daily shortlist, one AI call each; 0 switches it off.
    SHORTLIST_DAILY_RESEARCH: int = Field(default=20, ge=0, le=200)
    # Manual lead creations allowed per client address in one minute.
    MANUAL_LEADS_PER_MINUTE: int = Field(default=30, ge=1, le=300)
    # Browser origins that may call the API; comma-separated in the environment.
    # No cross-origin pages are trusted by default; the dashboard is served by this API. Add a development origin
    # explicitly when needed. Same-origin writes are handled separately by the origin middleware.
    CORS_ORIGINS: Annotated[list[str], NoDecode] = []
    # Names the API answers to; comma-separated in the environment. A request with any other `Host` gets 400:
    # a hostile site can point a name of its own at this machine, and its page would then count as same-origin.
    # The default names what the default serves, uvicorn on 127.0.0.1; who binds `::1` adds `[::1]`.
    ALLOWED_HOSTS: Annotated[list[str], NoDecode] = ["127.0.0.1", "localhost"]
    # The pages at `/docs` and `/redoc` and the schema they read, `/openapi.json`; off as shipped. The pages run scripts
    # from a CDN on the API's own origin, and the schema describes every endpoint to whoever can reach the API.
    # Read once, when the app is built (`docs_urls` in `app/main.py`): a changed value needs a new start.
    API_DOCS_ENABLED: bool = False
    # The lowest level of the app's own log lines that is written. Four names in capitals and nothing else, so a
    # mistyped value stops the start. No `CRITICAL`: the app has no such line, and nothing would be written at all.
    LOG_LEVEL: Literal["DEBUG", "INFO", "WARNING", "ERROR"] = "INFO"

    # Unknown `.env` keys are ignored; for known settings, `hide_input_in_errors` keeps a refused input value out of
    # startup errors and logs while still naming the field and the fault.
    model_config = SettingsConfigDict(env_file=".env", case_sensitive=True, extra="ignore", hide_input_in_errors=True)

    # app/core/config.py (add inside your Settings class)
    GEMINI_API_KEY: SecretStr = SecretStr("")
    GROQ_API_KEY: SecretStr = SecretStr("")
    GEMINI_TRIAGE_MODEL: str = "gemini-3.5-flash-lite"
    GEMINI_RESEARCH_MODEL: str = "gemini-3.8-flash"
    GROQ_MODEL: str = "openai/gpt-oss-120b"

    # Outbound email delivery ("auto" | "resend" | "smtp")
    OUTREACH_PROVIDER: Literal["auto", "gmail", "resend", "smtp"] = "auto"
    # Gmail over Google's HTTPS API: for hosts that block SMTP ports (Render's free plan). The refresh token comes from
    # `python docs/tools/gmail_auth.py`, and allows sending only (scope gmail.send), nothing else in the mailbox.
    GMAIL_CLIENT_ID: str = ""
    GMAIL_CLIENT_SECRET: Annotated[SecretStr, AfterValidator(header_safe), BeforeValidator(hide_token)] = SecretStr("")
    GMAIL_REFRESH_TOKEN: Annotated[SecretStr, AfterValidator(header_safe), BeforeValidator(hide_token)] = SecretStr("")
    GMAIL_SENDER: str = ""
    # Other addresses this Gmail may send as (Gmail settings, Accounts, "Send mail as"), comma-separated. Each send
    # can pick one; Gmail itself refuses an address it hasn't verified.
    GMAIL_SEND_AS: Annotated[str, AfterValidator(address_list)] = ""
    RESEND_API_KEY: Annotated[SecretStr, AfterValidator(plain_token), BeforeValidator(hide_token)] = SecretStr("")
    RESEND_FROM_EMAIL: str = ""
    SMTP_HOST: str = ""
    SMTP_PORT: int = Field(default=587, ge=1, le=65_535)
    SMTP_USERNAME: str = ""
    SMTP_PASSWORD: Annotated[SecretStr, BeforeValidator(hide_token)] = SecretStr("")
    SMTP_USE_TLS: bool = True
    SMTP_FROM_EMAIL: str = ""
    OUTREACH_FROM_EMAIL: str = ""
    OUTREACH_FROM_NAME: str = "Beakon"
    OUTREACH_REPLY_TO: str = ""
    OUTREACH_UNSUBSCRIBE_TEXT: str = ""
    OUTREACH_DAILY_CAP: int = Field(default=25, ge=1, le=500)

    # A message in your Discord or Slack when a scan finds a lead scoring at least ALERT_MIN_SCORE. Empty: no alerts.
    ALERT_WEBHOOK_URL: Annotated[SecretStr, AfterValidator(webhook_url), BeforeValidator(hide_token)] = SecretStr("")
    ALERT_MIN_SCORE: int = Field(default=80, ge=1, le=100)

    # Reoon (reoon.com) checks that the inbox itself exists before an email goes out. Empty: only the free checks.
    EMAIL_VERIFY_API_KEY: Annotated[SecretStr, AfterValidator(api_key("EMAIL_VERIFY_API_KEY")), BeforeValidator(hide_token)] = SecretStr("")

    # The key Claude (Duet, claude.ai) sends to use Beakon as a connector at /mcp. Empty: the connector is off.
    MCP_ACCESS_KEY: Annotated[SecretStr, AfterValidator(mcp_key), BeforeValidator(hide_token)] = SecretStr("")

    # SQLAlchemy's own error for an address it cannot read repeats the piece it stopped at, and with the `@host` left
    # out that piece is the password; the engine is built when the app is imported, so it would be printed at start-up.
    # Here the address is refused in fixed words, `from None` keeps SQLAlchemy's error from being chained behind
    # ours, and an address that can be read is handed back unchanged.
    @field_validator("DATABASE_URL")
    @classmethod
    def readable_url(cls, value):
        try:
            make_url(value)
        except Exception:
            raise ValueError("DATABASE_URL is not an address SQLAlchemy can read; it is written scheme://user:password@host:port/name") from None
        return value

    @field_validator("CORS_ORIGINS", mode="before")
    @classmethod
    def parse_origins(cls, value):
        items = value.split(",") if isinstance(value, str) else list(value)
        origins = []
        for item in items:
            origin = str(item).strip().rstrip("/")
            if not origin:
                continue
            try:
                parts = urlsplit(origin)
                port = parts.port
            except ValueError:
                raise ValueError("CORS_ORIGINS entries must be exact http(s) origins with valid hosts and ports") from None
            host = parts.hostname
            if (
                parts.scheme.lower() not in ("http", "https")
                or not host
                or parts.path
                or parts.query
                or parts.fragment
                or "?" in origin
                or "#" in origin
                or parts.netloc.endswith(":")
                or parts.username is not None
                or parts.password is not None
                or "*" in origin
                or "@" in origin
                or (port is not None and not 1 <= port <= 65_535)
            ):
                raise ValueError("CORS_ORIGINS entries must be exact http(s) origins with valid hosts and ports")
            host = host.lower()
            if ":" in host:
                try:
                    host = f"[{ipaddress.IPv6Address(host).compressed}]"
                except ValueError:
                    raise ValueError("CORS_ORIGINS entries must be exact http(s) origins with valid hosts and ports") from None
            elif re.fullmatch(r"[0-9.]+", host):
                try:
                    host = str(ipaddress.IPv4Address(host))
                except ValueError:
                    raise ValueError("CORS_ORIGINS entries must be exact http(s) origins with valid hosts and ports") from None
            elif (
                not re.fullmatch(r"[a-z0-9.-]+", host)
                or not any(character.isalnum() for character in host)
                or ".." in host
                or host.startswith((".", "-"))
                or host.endswith((".", "-"))
                or any(label.startswith("-") or label.endswith("-") for label in host.split("."))
            ):
                raise ValueError("CORS_ORIGINS entries must be exact http(s) origins with valid hosts and ports")
            scheme = parts.scheme.lower()
            default_port = 80 if scheme == "http" else 443
            normalized_port = f":{port}" if port is not None and port != default_port else ""
            origins.append(f"{scheme}://{host}{normalized_port}")
        return origins

    @field_validator("GREENHOUSE_BOARDS", "RSS_FEED_URLS", "YOUTUBE_CHANNEL_IDS", "SYNC_KEYWORDS", mode="before")
    @classmethod
    def parse_source_lists(cls, value):
        items = value.split(",") if isinstance(value, str) else list(value or [])
        return [str(item).strip() for item in items if str(item).strip()]

    @field_validator("PAUSED_SITES", mode="before")
    @classmethod
    def parse_paused_sites(cls, value):
        items = value.split(",") if isinstance(value, str) else list(value or [])
        sites = [str(item).strip().lower().removeprefix("www.") for item in items if str(item).strip()]
        for site in sites:
            # A mistyped entry would leave a site open that was meant to be paused.
            if not re.fullmatch(r"[a-z0-9-]+(?:\.[a-z0-9-]+)+", site):
                raise ValueError(f"PAUSED_SITES needs plain site names like techcrunch.com, got {site[:60]!r}")
        return sites

    @field_validator("ALLOWED_HOSTS", mode="before")
    @classmethod
    def parse_hosts(cls, value):
        items = value.split(",") if isinstance(value, str) else list(value)
        # Lower case, as browsers send a name; the comparison is exact, so a `Host` in capitals is refused.
        hosts = [str(item).strip().lower() for item in items if str(item).strip()]
        if not hosts:
            raise ValueError("ALLOWED_HOSTS needs at least one host name like 127.0.0.1: with none, every request is refused")
        for host in hosts:
            if not re.fullmatch(HOST_PATTERN, host):
                raise ValueError(f"ALLOWED_HOSTS needs plain host names like 127.0.0.1, localhost or [::1], got {host!r}")
        return hosts

settings = Settings()
