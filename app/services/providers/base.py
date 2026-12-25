import ipaddress
import re
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
from typing import Protocol
import xml.etree.ElementTree as ET

import aiohttp
from aiohttp.abc import AbstractResolver, ResolveResult
from aiohttp.resolver import DefaultResolver

from app.core.config import settings
from app.core.url_security import is_public_https_url
from app.schemas.lead import TEXT_MAX_LENGTH, LeadCreate

from urllib.parse import urljoin, urlsplit

TIMEOUT_SECONDS = 10
MAX_ANSWER_BYTES = 1_000_000
READ_BYTES = 65_536
TOO_LARGE = "Provider answer is too large"
HTML_TAG_RE = re.compile(r"<[^>]+>")
HTML_ENTITY_RE = re.compile(r"&(#x[0-9a-fA-F]+|#[0-9]+|[a-zA-Z]+);")
NAMED_ENTITIES: dict[str, str] = {
    "amp": "&",
    "lt": "<",
    "gt": ">",
    "quot": '"',
    "apos": "'",
    "nbsp": " ",
    "sol": "/",
}
XML_FORBIDDEN_RE = re.compile(rb"<!(?:DOCTYPE|ENTITY)\b", re.IGNORECASE)


class ProviderError(Exception):
    """The lead source could not be read."""


class RateLimitError(ProviderError):
    """The lead source asked us to slow down."""


class TokenRefusedError(ProviderError):
    """The lead source did not take the token it was sent."""


class NonPublicAddressError(OSError):
    """A host name resolved to an address that is not on the public internet."""


def is_public_address(raw: str) -> bool:
    """Whether one resolved address is globally routable. An IPv4 address written inside IPv6 (`::ffff:10.0.0.1`)
    is judged as the IPv4 address it carries; anything unreadable, such as a scoped `fe80::1%eth0`, is refused."""
    try:
        address = ipaddress.ip_address(raw)
    except ValueError:
        return False
    if address.version == 6 and address.ipv4_mapped is not None:
        address = address.ipv4_mapped
    return address.is_global and not address.is_multicast


class PublicOnlyResolver(AbstractResolver):
    """Resolves like aiohttp's default resolver, then refuses the name if any address it got is not public.

    `is_public_https_url` judges the URL's text, so a public-looking name that resolves to `10.0.0.5`, `127.0.0.1` or
    `169.254.169.254` (cloud metadata) passed it. Checking here judges the very addresses aiohttp then connects to, so
    a name cannot pass with one address and be fetched at another (DNS rebinding). Every address is checked, not
    only the first, because aiohttp may fall back to the next one."""

    def __init__(self, inner: AbstractResolver | None = None) -> None:
        self._inner = inner if inner is not None else DefaultResolver()

    async def resolve(self, host: str, port: int = 0, family: int = 0) -> list[ResolveResult]:
        results = await self._inner.resolve(host, port, family)
        if not results or not all(is_public_address(str(result["host"])) for result in results):
            raise NonPublicAddressError(f"{host} does not resolve to public addresses only")
        return results

    async def close(self) -> None:
        await self._inner.close()


def public_session(**kwargs) -> aiohttp.ClientSession:
    """An `aiohttp.ClientSession` that connects only to public addresses. For every fetch whose URL or redirect
    comes from outside (prospect sites, feeds, links in posts); must be called inside a running event loop."""
    connector = aiohttp.TCPConnector(resolver=PublicOnlyResolver())
    return aiohttp.ClientSession(connector=connector, **kwargs)


class LeadProvider(Protocol):
    source_name: str

    async def fetch_leads(self, keyword: str) -> list[LeadCreate]:
        ...


def clip_text(value: object, limit: int = TEXT_MAX_LENGTH) -> object:
    return value[:limit] if isinstance(value, str) else value


def _decode_html_entity(match: re.Match[str]) -> str:
    token = match.group(1)
    if token.startswith("#x") or token.startswith("#X"):
        try:
            return chr(int(token[2:], 16))
        except ValueError:
            return match.group(0)
    if token.startswith("#"):
        try:
            return chr(int(token[1:], 10))
        except ValueError:
            return match.group(0)
    return NAMED_ENTITIES.get(token.lower(), match.group(0))


def parse_source_date(value: object) -> datetime | None:
    """A post's date as a source gives it, in UTC: Unix seconds (Reddit, HN), ISO 8601 (Atom, JSON APIs) or
    RFC 2822 (RSS `pubDate`). Anything else, or a value out of range, is None: a missing date is unknown, not now."""
    if value is None or isinstance(value, bool):
        return None
    try:
        if isinstance(value, (int, float)):
            parsed = datetime.fromtimestamp(float(value), tz=timezone.utc)
        else:
            text = str(value).strip()
            if not text or len(text) > 64:
                return None
            try:
                parsed = datetime.fromisoformat(text.replace("Z", "+00:00").replace("z", "+00:00"))
            except ValueError:
                parsed = parsedate_to_datetime(text)
    except (ValueError, TypeError, OverflowError, OSError, IndexError):
        return None
    if parsed is None:
        return None
    if parsed.tzinfo is None or parsed.utcoffset() is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc)


ATOM_NS = "{http://www.w3.org/2005/Atom}"


def feed_item_date(item: ET.Element) -> datetime | None:
    """The date of one RSS `<item>` or Atom `<entry>`: when it was published, else when it was last updated."""
    for tag in ("pubDate", f"{ATOM_NS}published", f"{ATOM_NS}updated", "{http://purl.org/dc/elements/1.1/}date"):
        found = parse_source_date(item.findtext(tag))
        if found is not None:
            return found
    return None


def strip_html(value: str) -> str:
    unescaped = HTML_ENTITY_RE.sub(_decode_html_entity, value)
    cleaned = HTML_TAG_RE.sub(" ", unescaped)
    return " ".join(cleaned.split())


async def read_limited_body(response: aiohttp.ClientResponse, max_bytes: int = MAX_ANSWER_BYTES, *, clip: bool = False) -> bytes:
    """The body, never more than `max_bytes` of it. A larger one is refused, or with `clip` cut there."""
    limit = str(max_bytes)
    declared = response.headers.get("Content-Length", "").lstrip("0")
    if not clip and declared.isascii() and declared.isdigit() and (len(declared), declared) > (len(limit), limit):
        raise ProviderError(TOO_LARGE)
    pieces, room = [], max_bytes + 1
    while room and (piece := await response.content.read(min(room, READ_BYTES))):
        pieces.append(piece)
        room -= len(piece)
    if not room and not clip:
        raise ProviderError(TOO_LARGE)
    return b"".join(pieces)[:max_bytes]


def parse_safe_xml(body: bytes) -> ET.Element:
    """Parse RSS/Atom XML while rejecting DOCTYPE/ENTITY declarations (XXE / entity expansion)."""
    if XML_FORBIDDEN_RE.search(body[:8192]):
        raise ProviderError("XML feed contains forbidden DTD or entity declarations")
    try:
        return ET.fromstring(body)
    except ET.ParseError as error:
        raise ProviderError("XML feed is malformed") from error


REDIRECT_STATUSES = frozenset({301, 302, 303, 307, 308})
MAX_REDIRECTS = 3


READER_HOST = "r.jina.ai"


def is_paused(url: str | None) -> bool:
    """Whether an address is on a site Beakon must not open (PAUSED_SITES), also when a reader service would open it."""
    parts = urlsplit(url or "")
    host = (parts.hostname or "").rstrip(".")
    if host == READER_HOST:
        return is_paused(parts.path.lstrip("/"))
    return any(host == site or host.endswith(f".{site}") for site in settings.PAUSED_SITES)


async def fetch_with_safe_redirects(
    session: aiohttp.ClientSession,
    url: str,
    *,
    params: dict[str, object] | None = None,
    headers: dict[str, str] | None = None,
    rate_limit_message: str = "Source rate limit reached",
    max_redirects: int = MAX_REDIRECTS,
    max_bytes: int = MAX_ANSWER_BYTES,
    trace: list[str] | None = None,
    clip: bool = False,
) -> bytes | None:
    """GET a public HTTPS URL while following up to `max_redirects` safe public HTTPS redirects. `trace` gets the address
    that answered, for a caller that has to know where it ended up. `clip`: of a page over `max_bytes`, its start."""
    current_url = url
    current_params = params
    for _ in range(max_redirects + 1):
        if not is_public_https_url(current_url) or is_paused(current_url):
            return None
        async with session.get(current_url, params=current_params, headers=headers, allow_redirects=False) as response:
            if response.status == 429:
                raise RateLimitError(rate_limit_message)
            if response.status in REDIRECT_STATUSES:
                location = response.headers.get("Location", "").strip()
                if not location:
                    return None
                next_url = urljoin(current_url, location)
                if not is_public_https_url(next_url):
                    return None
                current_url = next_url
                current_params = None
                continue
            if response.status != 200:
                return None
            if trace is not None:
                trace.append(current_url)
            return await read_limited_body(response, max_bytes, clip=clip)
    return None

