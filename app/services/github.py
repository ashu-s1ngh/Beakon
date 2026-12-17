import asyncio
from datetime import datetime
import json
import logging
import re

import aiohttp
from pydantic import HttpUrl, ValidationError
from app.core.config import settings
from app.schemas.lead import TEXT_MAX_LENGTH, LeadCreate

logger = logging.getLogger(__name__)

# The keyword is placed inside a quoted phrase of the GitHub search string,
# so quotes and colons must never get through.
KEYWORD_PATTERN = r"^[A-Za-z0-9.][A-Za-z0-9 +.#-]{0,49}$"

# Connecting and reading the whole answer; aiohttp's own five minutes would hold the sync button and the job's only run.
TIMEOUT_SECONDS = 10

# How many issues one sync asks for, newest first, and the most it takes from the answer.
PER_PAGE = 10

# GitHub's currently supported API version; requests using it stay stable until GitHub retires it.
HEADERS = {
    "Accept": "application/vnd.github+json",
    "User-Agent": "LeadSense",
    "X-GitHub-Api-Version": "2026-03-10",
}

# An aiohttp error's text holds the URL and what the other side said, so it is kept as the cause only.
REQUEST_FAILED = "GitHub request failed"

# Ten issues are a few hundred kilobytes at most: a larger answer is not the one asked for and is not held in memory.
MAX_ANSWER_BYTES = 1_000_000
TOO_LARGE = "GitHub answer is too large"

# Asked for in one read. Above aiohttp's 256 KiB it would raise how much aiohttp itself holds and decompresses at once.
READ_BYTES = 65_536

# The rule of aiohttp's `response.json()`, matched from the start of the lowercased header.
JSON_CONTENT_TYPE = r"application/(?:[\w.+-]+?\+)?json"
NOT_JSON = "GitHub answer is not JSON"

# A parser's error holds the whole answer, so it is kept as the cause only.
MALFORMED = "GitHub answer is malformed"

# Names the setting, never the token or what GitHub wrote back.
TOKEN_REFUSED = "GITHUB_TOKEN was refused by GitHub"

def clip(value):
    """Cut outside text to the column size: a long title is still a lead. Other types go to validation as they are."""
    return value[:TEXT_MAX_LENGTH] if isinstance(value, str) else value

class ProviderError(Exception):
    """The lead source could not be read."""

class RateLimitError(ProviderError):
    """The lead source asked us to slow down."""

class TokenRefusedError(ProviderError):
    """The lead source did not take the token it was sent."""

# The one place a lead from this source may link to: its row is shown as GitHub's.
GITHUB_HOST = "github.com"

def on_github(url: HttpUrl) -> bool:
    """Whether a validated URL is on GitHub: exactly that host, on the port `https` has when none is written.
    Asked of the parsed URL whose text gets stored, so what is judged and what is kept cannot differ."""
    return url.host == GITHUB_HOST and url.port == 443

def lead_from(item: dict, keyword: str) -> LeadCreate:
    """One search item as a lead. Nothing is read in a way that can fail: what is missing or `null` goes to the
    validator as `None`, so `ValidationError` is the one error a bad item raises."""
    user = item.get("user")
    login = user.get("login") if isinstance(user, dict) else None
    # Text with nothing in it is no login, like a missing one: one meaning for "no author" in the table.
    if isinstance(login, str) and not login.strip():
        login = None
    return LeadCreate(
        title=clip(item.get("title")),
        url=item.get("html_url"),
        source="GitHub",
        author="Unknown" if login is None else clip(login),
        tech_stack=[keyword],
        published_at=created_at(item),
    )


def created_at(item: dict) -> datetime | None:
    """When the issue was opened, from GitHub's ISO 8601 `created_at`; None when missing or unreadable.
    Parsed here rather than with the providers' helper: `app.services.providers` imports this module."""
    raw = item.get("created_at")
    if not isinstance(raw, str) or len(raw) > 64:
        return None
    try:
        return datetime.fromisoformat(raw.replace("Z", "+00:00"))
    except ValueError:
        return None

async def read_answer(response) -> bytes:
    """The body of an answer of at most `MAX_ANSWER_BYTES`; a larger one is refused, unread if it says so itself."""
    # Compared as text, so no run of digits is too long to judge. No other declared length is believed, also because
    # it is the size before decompression: the bytes are counted.
    limit = str(MAX_ANSWER_BYTES)
    declared = response.headers.get("Content-Length", "").lstrip("0")
    if declared.isascii() and declared.isdigit() and (len(declared), declared) > (len(limit), limit):
        raise ProviderError(TOO_LARGE)
    pieces, room = [], MAX_ANSWER_BYTES + 1
    # One read hands over what has arrived, not what was asked for; only an empty piece is the end.
    while room and (piece := await response.content.read(min(room, READ_BYTES))):
        pieces.append(piece)
        room -= len(piece)
    if not room:
        raise ProviderError(TOO_LARGE)
    return b"".join(pieces)

def parse_answer(body: bytes) -> dict:
    """A search answer: a JSON object whose `items` is a list."""
    try:
        data = json.loads(body)
    # `ValueError` is also what bytes in no Unicode encoding and a number of too many digits raise. Nesting deeper
    # than the stack holds is a `RecursionError`: about 130,000 levels on 16 MB, under 2,000 on a 256 KiB thread.
    except (ValueError, RecursionError) as error:
        raise ProviderError(MALFORMED) from error
    if not isinstance(data, dict) or not isinstance(data.get("items"), list):
        raise ProviderError(MALFORMED)
    return data

class GitHubProvider:
    BASE_URL = "https://api.github.com/search/issues"

    async def fetch_leads(self, keyword: str) -> list[LeadCreate]:
        if not re.fullmatch(KEYWORD_PATTERN, keyword):
            raise ValueError("Invalid search keyword")

        query = f'"{keyword}" state:open type:issue'
        params = {
            "q": query,
            "sort": "created",
            "order": "desc",
            "per_page": PER_PAGE,
        }

        # Read for each request, and never added to `HEADERS`, which every request shares.
        token = settings.GITHUB_TOKEN.get_secret_value()
        headers = {**HEADERS, "Authorization": f"Bearer {token}"} if token else HEADERS

        try:
            async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=TIMEOUT_SECONDS), headers=headers) as session:
                # No redirect is followed: the answer comes from the address above, or its status refuses it below,
                # and the token goes to no other address.
                async with session.get(self.BASE_URL, params=params, allow_redirects=False) as response:
                    if response.status == 429 or (
                        response.status == 403
                        and (response.headers.get("x-ratelimit-remaining") == "0" or "retry-after" in response.headers)
                    ):
                        raise RateLimitError(f"GitHub rate limit reached: {response.status}")
                    # Only with a token in this request: without one a 401 is not the setting's fault. The token
                    # is sent again next time; a quiet fall back to none would hide the wrong setting.
                    if response.status == 401 and token:
                        raise TokenRefusedError(TOKEN_REFUSED)
                    if response.status != 200:
                        raise ProviderError(f"Failed to fetch leads from GitHub: {response.status}")

                    if not re.match(JSON_CONTENT_TYPE, response.headers.get("Content-Type", "").lower()):
                        raise ProviderError(NOT_JSON)
                    data = parse_answer(await read_answer(response))
                    # Cut, not refused, and before anything is judged: a surplus is harmless once it is not looked
                    # at, and the first are the newest that were asked for. Count only, as for the skipped ones.
                    items = data["items"]
                    if len(items) > PER_PAGE:
                        logger.warning("GitHub answer held %d item(s) more than asked for; they were ignored", len(items) - PER_PAGE)
                    leads, skipped = [], 0
                    for item in items[:PER_PAGE]:
                        if not isinstance(item, dict):
                            skipped += 1
                            continue
                        # Only this error: any other is a mistake of ours, not a bad item, and must stay loud.
                        try:
                            lead = lead_from(item, keyword)
                        except ValidationError:
                            skipped += 1
                            continue
                        # A rule of this source, not of leads: one typed in by hand may link anywhere.
                        if on_github(lead.url):
                            leads.append(lead)
                        else:
                            skipped += 1
                    if skipped:
                        # Count only: the rejected values come from outside and stay out of the log.
                        logger.warning("GitHub sync skipped %d item(s) that failed validation", skipped)
                    return leads
        except (aiohttp.ClientError, asyncio.TimeoutError) as error:  # aiohttp's total timeout is not a ClientError
            raise ProviderError(REQUEST_FAILED) from error
