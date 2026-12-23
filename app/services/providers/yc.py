"""Young Y Combinator companies, from the public directory (yc-oss.github.io mirrors it daily as JSON).

Every entry is a funded company with its website, team size and what it does, which is what the blog feed never was."""

from datetime import datetime, timezone
import json
import logging

import aiohttp
from pydantic import ValidationError

from app.schemas.lead import LeadCreate
from app.services.providers.base import (
    ProviderError,
    RateLimitError,
    REDIRECT_STATUSES,
    TIMEOUT_SECONDS,
    clip_text,
    parse_source_date,
    public_session,
    read_limited_body,
)
from app.services.providers.links import company_url

logger = logging.getLogger(__name__)
BASE_URL = "https://yc-oss.github.io/api/batches"
SEASONS = ("winter", "spring", "summer", "fall")
MAX_BATCH_BYTES = 4_000_000
MAX_TEAM = 50
PER_SCAN = 25


def recent_batches(today: datetime, count: int = 5) -> list[str]:
    """The current season's batch and the ones before it, newest first: "fall-2026", "summer-2026", ..."""
    position = today.year * 4 + (today.month - 1) // 3
    return [f"{SEASONS[(position - i) % 4]}-{(position - i) // 4}" for i in range(count)]


class YCDirectoryProvider:
    source_name = "yc_directory"

    async def fetch_leads(self, keyword: str = "all") -> list[LeadCreate]:
        companies: list[dict] = []
        answered = False
        async with public_session(
            timeout=aiohttp.ClientTimeout(total=TIMEOUT_SECONDS * 2),
            headers={"Accept": "application/json", "User-Agent": "LeadSense/1.0"},
        ) as session:
            for batch in recent_batches(datetime.now(timezone.utc)):
                found = await self._batch(session, batch)
                answered = answered or found is not None
                companies += found or []
        if not answered:
            raise ProviderError("YC directory is not available")

        # The newest first; a different part of the list each day, so each scan brings companies not seen yet.
        companies.sort(key=lambda c: c.get("launched_at") if isinstance(c.get("launched_at"), int) else 0, reverse=True)
        leads = [lead for lead in map(self._lead, companies) if lead is not None]
        if len(leads) <= PER_SCAN:
            return leads
        newest, rest = leads[:PER_SCAN // 2], leads[PER_SCAN // 2:]
        size = PER_SCAN - len(newest)
        slot = int(datetime.now(timezone.utc).timestamp() // (12 * 3600))
        start = (slot * size) % len(rest)
        return newest + (rest + rest)[start:start + size]

    @staticmethod
    async def _batch(session: aiohttp.ClientSession, batch: str) -> list[dict] | None:
        try:
            async with session.get(f"{BASE_URL}/{batch}.json", allow_redirects=False) as response:
                if response.status == 429:
                    raise RateLimitError("YC directory rate limit reached")
                if response.status in REDIRECT_STATUSES or response.status != 200:
                    return None  # a season that has not started has no file
                data = json.loads(await read_limited_body(response, MAX_BATCH_BYTES))
        except (aiohttp.ClientError, TimeoutError) as error:
            raise ProviderError("YC directory request failed") from error
        except (ValueError, RecursionError) as error:
            raise ProviderError("YC directory answer is malformed") from error
        return [c for c in data if isinstance(c, dict)] if isinstance(data, list) else None

    @staticmethod
    def _lead(company: dict) -> LeadCreate | None:
        name = str(company.get("name") or "").strip()
        website = str(company.get("website") or "").strip().replace("http://", "https://", 1)
        site = company_url(website)
        slug = str(company.get("slug") or "").strip()
        team = company.get("team_size")
        if not name or not site or not slug or str(company.get("status") or "Active") != "Active":
            return None
        if isinstance(team, int) and team > MAX_TEAM:
            return None
        batch = str(company.get("batch") or "").strip()
        pitch = str(company.get("one_liner") or "").strip()
        facts = [pitch, f"YC {batch}." if batch else "", f"Team of {team}." if isinstance(team, int) and team else "",
                 str(company.get("all_locations") or ""), str(company.get("long_description") or "")]
        try:
            return LeadCreate(
                title=clip_text(f"{name} (YC {batch}): {pitch}" if pitch else f"{name} (YC {batch})"),
                url=f"https://www.ycombinator.com/companies/{slug}",
                source="YC Directory",
                company_name=clip_text(name),
                tech_stack=["yc", "funded", "yc_directory"],
                website_url=site,
                raw_context=" ".join(f for f in facts if f),
                published_at=parse_source_date(company.get("launched_at")),
            )
        except ValidationError:
            return None
