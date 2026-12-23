"""New products launched as open source by a company: young repositories owned by an organisation that link to the
product's own site. (The old GitHub source reads issues, which are written by developers about code, not by buyers.)"""

from datetime import datetime, timedelta, timezone
import json
import logging

import aiohttp
from pydantic import ValidationError

from app.core.config import settings
from app.core.filters import is_large_company
from app.schemas.lead import LeadCreate
from app.services.providers.base import (
    ProviderError,
    RateLimitError,
    TIMEOUT_SECONDS,
    TokenRefusedError,
    clip_text,
    parse_source_date,
    public_session,
    read_limited_body,
)
from app.services.providers.links import company_url, site_root

logger = logging.getLogger(__name__)
SEARCH_URL = "https://api.github.com/search/repositories"
PER_PAGE = 100
MAX_BYTES = 4_000_000
MAX_AGE_DAYS = 60
# Enough stars that people use it, few enough that it isn't a big company's project. Two bands, so that the small
# ones aren't crowded out of the answer.
STAR_BANDS = ("30..150", "151..3000")


class GitHubLaunchesProvider:
    source_name = "github_launches"

    async def fetch_leads(self, keyword: str = "all") -> list[LeadCreate]:
        since = (datetime.now(timezone.utc) - timedelta(days=MAX_AGE_DAYS)).date().isoformat()
        token = settings.GITHUB_TOKEN.get_secret_value()
        headers = {"Accept": "application/vnd.github+json", "User-Agent": "LeadSense"}
        if token:
            headers["Authorization"] = f"Bearer {token}"
        leads: list[LeadCreate] = []
        seen: set[str] = set()
        async with public_session(timeout=aiohttp.ClientTimeout(total=TIMEOUT_SECONDS), headers=headers) as session:
            for stars in STAR_BANDS:
                params = {
                    "q": f"created:>{since} stars:{stars} archived:false fork:false",
                    "sort": "updated", "order": "desc", "per_page": PER_PAGE,
                }
                for repo in await self._search(session, params, bool(token)):
                    lead = self._lead(repo)
                    if lead and lead.website_url not in seen:
                        seen.add(lead.website_url)
                        leads.append(lead)
        return leads

    @staticmethod
    async def _search(session: aiohttp.ClientSession, params: dict, with_token: bool) -> list[dict]:
        try:
            async with session.get(SEARCH_URL, params=params, allow_redirects=False) as response:
                if response.status in (403, 429):
                    raise RateLimitError("GitHub rate limit reached")
                if response.status == 401 and with_token:
                    raise TokenRefusedError("GITHUB_TOKEN was refused by GitHub")
                if response.status != 200:
                    raise ProviderError(f"Failed to fetch GitHub launches: {response.status}")
                data = json.loads(await read_limited_body(response, MAX_BYTES))
        except (aiohttp.ClientError, TimeoutError) as error:
            raise ProviderError("GitHub request failed") from error
        except (ValueError, RecursionError) as error:
            raise ProviderError("GitHub answer is malformed") from error
        items = data.get("items") if isinstance(data, dict) else None
        return [r for r in items if isinstance(r, dict)] if isinstance(items, list) else []

    @staticmethod
    def _lead(repo: dict) -> LeadCreate | None:
        owner = repo.get("owner") if isinstance(repo.get("owner"), dict) else {}
        site = company_url(str(repo.get("homepage") or "").replace("http://", "https://", 1))
        if owner.get("type") != "Organization" or not site or is_large_company(site):
            return None
        name = str(repo.get("name") or "").strip()
        about = str(repo.get("description") or "").strip()
        try:
            return LeadCreate(
                title=clip_text(f"{name}: {about}" if about else name),
                url=repo.get("html_url"),
                source="GitHub Launches",
                author=clip_text(str(owner.get("login") or "")) or None,
                company_name=clip_text(name),
                tech_stack=["github_launches", "launch", "open_source"],
                website_url=site_root(site),
                raw_context=about or None,
                published_at=parse_source_date(repo.get("created_at")),
            )
        except ValidationError:
            return None
