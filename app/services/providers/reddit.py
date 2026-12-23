"""Reddit, in two feed requests a scan: founders sharing launches, and people hiring for film, web or automation work.

It used to send up to six requests for each of three keywords, one after another, and threw everything away at the
first 429. Reddit's anonymous limit is a few requests a minute per address, so nearly every scan ended with nothing.
One request can read several communities at once ("r/a+b+c"), and after a 429 no request is sent for a while."""

import asyncio
import logging
import re
import time

import aiohttp

from pydantic import ValidationError

from app.schemas.lead import LeadCreate
from app.services.providers.base import (
    ProviderError,
    RateLimitError,
    TIMEOUT_SECONDS,
    public_session,
    clip_text,
    fetch_with_safe_redirects,
    is_public_https_url,
    parse_safe_xml,
    parse_source_date,
    strip_html,
)
from app.services.providers.links import first_company_url
from app.services.scorer import needed_services

logger = logging.getLogger(__name__)
ATOM_NS = "{http://www.w3.org/2005/Atom}"
LAUNCH_SUBREDDITS = ("SaaS", "startups", "Entrepreneur", "indiehackers", "SideProject", "ecommerce", "StartUpIndia")
HIRING_SUBREDDITS = ("forhire", "hiring", "HireAnEditor", "CreatorServices", "VideoEditingRequests", "DesignJobs", "jobbit")
PER_FEED = 50
PAUSE_SECONDS = 3.0
BACK_OFF_SECONDS = 15 * 60
RATE_LIMITED = "Reddit rate limit reached"
KEYWORD_RE = re.compile(r"^[A-Za-z0-9.][A-Za-z0-9 +.#_,-]{0,199}$")
# "[Hiring] Video editor for a YouTube channel"; "[For Hire] I edit videos" is the other side of the table.
HIRING_TITLE_RE = re.compile(r"[\[(]\s*(?:hiring|paid|task|request)\s*[\])]|\b(?:hiring|looking (?:for|to hire)|need(?:ed)?|seeking|wanted)\b", re.IGNORECASE)
FOR_HIRE_RE = re.compile(r"[\[(]\s*(?:for ?hire|offer(?:ing)?|unpaid|closed|filled)\s*[\])]|\bfor hire\b|\bavailable for\b|\bi will\b|\bmy (?:portfolio|services)\b", re.IGNORECASE)
_blocked_until = 0.0


def _post_leads(raw: bytes, *, hiring: bool) -> list[LeadCreate]:
    root = parse_safe_xml(raw)
    leads: list[LeadCreate] = []
    for entry in (root.findall(f".//{ATOM_NS}entry") or root.findall(".//item"))[:PER_FEED]:
        title = strip_html(entry.findtext(f"{ATOM_NS}title") or entry.findtext("title") or "")
        url = (entry.findtext("link") or "").strip()
        if not url:
            link_el = entry.find(f"{ATOM_NS}link")
            url = str(link_el.attrib.get("href") or "").strip() if link_el is not None else ""
        if not title or not is_public_https_url(url) or FOR_HIRE_RE.search(title):
            continue
        content = entry.findtext(f"{ATOM_NS}content") or entry.findtext(f"{ATOM_NS}summary") or entry.findtext("description") or ""
        text = " ".join(strip_html(content).split()).split(" submitted by ")[0]
        tags = ["reddit"]
        if hiring:
            services = needed_services(title) or needed_services(text)
            if not HIRING_TITLE_RE.search(title) or not services:
                continue
            tags += ["paid_request", *services]
        author = strip_html(entry.findtext(f"{ATOM_NS}author/{ATOM_NS}name") or entry.findtext("author") or "").strip()
        try:
            leads.append(LeadCreate(
                title=clip_text(title),
                url=url,
                source="Reddit",
                author=clip_text(author.removeprefix("/u/").removeprefix("u/")) or "Unknown",
                tech_stack=tags,
                website_url=first_company_url(content),
                raw_context=text[:700] or None,
                published_at=parse_source_date(entry.findtext(f"{ATOM_NS}published") or entry.findtext(f"{ATOM_NS}updated")),
            ))
        except ValidationError:
            continue
    return leads


class RedditProvider:
    source_name = "reddit"

    async def fetch_leads(self, keyword: str = "saas") -> list[LeadCreate]:
        global _blocked_until
        if not KEYWORD_RE.fullmatch(keyword):
            raise ValueError("Invalid search keyword")
        if time.monotonic() < _blocked_until:
            raise RateLimitError(RATE_LIMITED)

        terms = [t.strip() for t in keyword.split(",") if t.strip()][:4]
        launch_query = f"({' OR '.join(chr(34) + t + chr(34) for t in terms)}) (launched OR launching OR built OR feedback)"
        # The hiring feed first: if Reddit stops us after one request, that is the one worth having.
        requests = (
            (f"https://www.reddit.com/r/{'+'.join(HIRING_SUBREDDITS)}/new.rss", {"limit": PER_FEED}, True),
            (f"https://www.reddit.com/r/{'+'.join(LAUNCH_SUBREDDITS)}/search.rss",
             {"q": launch_query, "restrict_sr": "on", "sort": "new", "t": "week", "limit": PER_FEED}, False),
        )
        leads: list[LeadCreate] = []
        failure: ProviderError | None = None
        read = 0
        async with public_session(
            timeout=aiohttp.ClientTimeout(total=TIMEOUT_SECONDS),
            headers={
                "Accept": "application/atom+xml, application/rss+xml, text/xml",
                "User-Agent": "web:leadsense:3.1 (feed reader)",
            },
        ) as session:
            for number, (url, params, hiring) in enumerate(requests):
                if number:
                    await asyncio.sleep(PAUSE_SECONDS)
                try:
                    raw = await fetch_with_safe_redirects(session, url, params=params, rate_limit_message=RATE_LIMITED)
                    if raw is None:
                        failure = ProviderError("Reddit refused the request")
                        continue
                    leads += _post_leads(raw, hiring=hiring)
                    read += 1
                except RateLimitError as error:
                    _blocked_until = time.monotonic() + BACK_OFF_SECONDS
                    failure = error
                    break
                except (aiohttp.ClientError, TimeoutError):
                    failure = ProviderError("Reddit request failed")
                except ProviderError as error:
                    failure = error
        if not read and failure:
            raise failure
        return leads
