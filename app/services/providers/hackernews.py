import json
import logging
import re
from urllib.parse import urlparse

import aiohttp
from pydantic import ValidationError

from app.schemas.lead import LeadCreate
from app.services.providers.base import (
    ProviderError,
    RateLimitError,
    TIMEOUT_SECONDS,
    public_session,
    clip_text,
    parse_source_date,
    read_limited_body,
    strip_html,
)

from app.core.filters import DEFAULT_EXCLUDED_DOMAINS

logger = logging.getLogger(__name__)
PER_PAGE = 15
HN_BASE_URL = "https://hn.algolia.com/api/v1/search_by_date"
KEYWORD_RE = re.compile(r"^[A-Za-z0-9.][A-Za-z0-9 +.#_-]{0,49}$")
HREF_RE = re.compile(r'href=["\'](https://[^"\']+)["\']', re.IGNORECASE)
URL_RE = re.compile(r"https://[^\s\"'<>)\]]+")
NON_COMPANY_HOSTS = DEFAULT_EXCLUDED_DOMAINS


def _is_company_host(url: str | None) -> bool:
    if not url:
        return False
    host = (urlparse(url).hostname or "").lower()
    return bool(host) and host not in NON_COMPANY_HOSTS


def _clean_snippet(raw: str | None, limit: int = 700) -> str | None:
    if not raw:
        return None
    cleaned = strip_html(str(raw)).strip()
    return cleaned[:limit] if cleaned else None


class HackerNewsProvider:
    source_name = "show_hn"

    async def fetch_leads(self, keyword: str = "ai") -> list[LeadCreate]:
        if not KEYWORD_RE.fullmatch(keyword):
            raise ValueError("Invalid search keyword")
        params = {"tags": "show_hn", "query": keyword, "hitsPerPage": PER_PAGE}
        headers = {"Accept": "application/json", "User-Agent": "LeadSense"}
        try:
            async with public_session(
                timeout=aiohttp.ClientTimeout(total=TIMEOUT_SECONDS),
                headers=headers,
            ) as session:
                async with session.get(HN_BASE_URL, params=params, allow_redirects=False) as response:
                    if response.status == 429:
                        raise RateLimitError("Hacker News rate limit reached")
                    if response.status != 200:
                        raise ProviderError(f"Failed to fetch Show HN leads: {response.status}")
                    raw = await read_limited_body(response)
        except (aiohttp.ClientError, TimeoutError) as error:
            raise ProviderError("Hacker News request failed") from error

        try:
            payload = json.loads(raw)
        except (ValueError, RecursionError) as error:
            raise ProviderError("Hacker News answer is malformed") from error

        hits = payload.get("hits") if isinstance(payload, dict) else None
        if not isinstance(hits, list):
            raise ProviderError("Hacker News answer is malformed")

        leads: list[LeadCreate] = []
        for item in hits[:PER_PAGE]:
            if not isinstance(item, dict):
                continue
            object_id = str(item.get("objectID") or "").strip()
            raw_title = strip_html(str(item.get("title") or ""))
            if not object_id or not raw_title:
                continue
            author = strip_html(str(item.get("author") or "")) or "Unknown"
            hn_url = f"https://news.ycombinator.com/item?id={object_id}"
            raw_external = str(item.get("url") or "").strip() or None
            raw_story = str(item.get("story_text") or "")
            raw_context = _clean_snippet(raw_story)
            external_url = raw_external if _is_company_host(raw_external) else None
            if not external_url and raw_story:
                for raw_link in HREF_RE.findall(raw_story) + URL_RE.findall(raw_context or ""):
                    cleaned = raw_link.rstrip(".,;)")
                    if _is_company_host(cleaned):
                        external_url = cleaned
                        break

            # No link in the post says nothing about whether they need a demo, so no gap tag is guessed from it.
            tags = [keyword, "show_hn", "launch"]
            try:
                leads.append(
                    LeadCreate(
                        title=clip_text(raw_title),
                        url=hn_url,
                        source="Show HN",
                        author=clip_text(author),
                        tech_stack=tags,
                        website_url=external_url,
                        raw_context=raw_context,
                        published_at=parse_source_date(item.get("created_at_i") or item.get("created_at")),
                    )
                )
            except ValidationError:
                continue
        return leads