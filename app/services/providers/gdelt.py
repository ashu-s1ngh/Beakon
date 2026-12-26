"""Funding news from the GDELT Project (https://www.gdeltproject.org/), an open index of the world's online news.

GDELT lets anyone use its data for any purpose, commercial ones included, without a fee, if it is cited with a link. It
gives each article's headline and summary, so Beakon does not open the news sites. Its list comes as one packed file
for some minutes of every quarter of an hour, about 8 an hour with 500 KB each. Measured on 21 and 22 December 2026:
900,000 articles gave 16 companies that raised a round, all of them real, once the headlines were read as well."""

import asyncio
from collections.abc import Iterable
from datetime import datetime, timedelta, timezone
import json
import logging
import re
import time
import zlib

import aiohttp

from app.core.url_security import is_public_https_url
from app.services.providers.base import ProviderError, RateLimitError, parse_source_date, read_limited_body

logger = logging.getLogger(__name__)

# GDELT's own storage; its host name has no certificate of its own.
FILES = "https://storage.googleapis.com/data.gdeltproject.org/gdeltv3/gal"
MINUTES = (1, 2, 3, 16, 17, 18, 31, 32, 33, 46, 47, 48)  # when a file may be there
BACK = timedelta(hours=48)  # a host that sleeps when idle can miss a whole day
LATE = timedelta(minutes=30)  # a file missing for longer than this is not coming
AT_ONCE = 4
SECONDS = 45  # for one scan; what is left is read by the next one, from the newest on
MAX_PACKED, MAX_OPEN = 4_000_000, 30_000_000

_done: dict[str, datetime] = {}  # files read, or known to be missing

WORDS = (
    b"seed", b"Seed", b"SEED", b"eries A", b"eries B", b"eries C", b"eries a", b"unding round", b"unding Round", b"nvestment round",
    b"led by", b"Led by", b"enture",
)
ROUND_RE = re.compile(
    r"\bpre-?\s?seed\b|\bseed\s+(?:round|funding|financing|investment|capital|stage)\b|\b(?:\d\w*|in|a|million|mn|crore|cr)\s+seed\b|"
    r"\bseries\s+[a-c]\b|\bangel\s+round\b|\b(?:funding|financing|investment|equity|growth)\s+round\b|\bround\s+(?:led|of)\b|"
    r"\bventure\s+(?:round|funding)\b|\bled by .{2,60}(?:ventures|capital|partners|\bvc\b)",
    re.IGNORECASE,
)
# Listed companies, loans, property and gifts: money, but not a young company's round.
OTHER_MONEY_RE = re.compile(
    r"\b(?:nasdaq|nyse|tsxv?|otcqb|cse|asx|private placement|convertible|debentures?|ipo|grants?|charit\w*|loans?|"
    r"rights issue|warrants?|shares each|construction finance)\b",
    re.IGNORECASE,
)


def is_round(text: str) -> bool:
    return bool(ROUND_RE.search(text)) and not OTHER_MONEY_RE.search(text)


def pick_articles(packed: bytes) -> list[dict]:
    """The English articles of one file that speak of a funding round. Plain word tests come first: they pass over
    99 of 100 articles without reading them, which a small host needs."""
    unpack = zlib.decompressobj(wbits=31)
    try:
        body = unpack.decompress(packed, MAX_OPEN)
    except zlib.error as error:
        raise ProviderError("GDELT file is malformed") from error
    found = []
    for line in body.split(b"\n"):
        if b'"lang": "en"' not in line or not any(word in line for word in WORDS):
            continue
        try:
            row = json.loads(line)
        except ValueError:
            continue
        if not isinstance(row, dict):
            continue
        title, link = str(row.get("title") or "").strip(), str(row.get("url") or "")
        summary = str(row.get("desc") or "").strip()
        if title and is_public_https_url(link) and is_round(f"{title} {summary}"):
            found.append({"title": title, "link": link, "summary": summary, "published_at": parse_source_date(row.get("date"))})
    return found


def file_names(now: datetime) -> list[str]:
    """The files that may exist for the last two days and have not been read, newest first."""
    hour = now.replace(minute=0, second=0, microsecond=0)
    times = (hour - timedelta(hours=h) + timedelta(minutes=m) for h in range(int(BACK.total_seconds() // 3600) + 1) for m in reversed(MINUTES))
    return [name for t in times if now - BACK <= t <= now and (name := t.strftime("%Y%m%d%H%M%S")) not in _done]


async def funding_articles(session: aiohttp.ClientSession, now: datetime | None = None) -> list[dict]:
    """The last two days' articles about funding rounds, those of files read before left out."""
    now = now or datetime.now(timezone.utc)
    for name in [name for name, when in _done.items() if now - when > BACK * 2]:
        del _done[name]
    names: Iterable[str] = iter(waiting := file_names(now))
    stop = time.monotonic() + SECONDS
    found: list[dict] = []
    read = failed = 0

    async def work() -> None:
        nonlocal read, failed
        for name in names:
            if time.monotonic() > stop or failed >= AT_ONCE:
                return
            made = datetime.strptime(name, "%Y%m%d%H%M%S").replace(tzinfo=timezone.utc)
            try:
                async with session.get(f"{FILES}/{name}.gal.json.gz", allow_redirects=False) as response:
                    if response.status == 429:
                        raise RateLimitError("GDELT rate limit reached")
                    if response.status == 404:
                        if now - made > LATE:
                            _done[name] = made
                        continue
                    if response.status != 200:
                        raise ProviderError(f"GDELT answered {response.status}")
                    packed = await read_limited_body(response, MAX_PACKED)
                found.extend(await asyncio.to_thread(pick_articles, packed))
            except (aiohttp.ClientError, TimeoutError, ProviderError) as error:
                failed += 1
                logger.warning("GDELT file not read: %s", type(error).__name__)
                continue
            _done[name] = made
            read += 1

    await asyncio.gather(*(work() for _ in range(AT_ONCE)))
    if failed and not read:
        raise ProviderError("GDELT is not available")
    logger.info("GDELT: %d files read of %d waiting, %d funding articles", read, len(waiting), len(found))
    return found
