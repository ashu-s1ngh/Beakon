"""Companies paying for what the agency sells: open roles for film, web and automation work on public job boards.

A role is a budget with a name on it. Freelance and contract roles are the best leads; a full-time role is still a
company that needs the work done while it hires. The boards' own terms ask for few requests, so the job runs this
source every few hours, not every round (see `SOURCE_HOURS` in automation)."""

import asyncio
from datetime import datetime, timedelta, timezone
import json
import logging
import re
from urllib.parse import urlsplit

import aiohttp
from pydantic import ValidationError

from app.schemas.lead import LeadCreate
from app.services.providers.base import (
    ProviderError,
    RateLimitError,
    TIMEOUT_SECONDS,
    clip_text,
    feed_item_date,
    fetch_with_safe_redirects,
    parse_safe_xml,
    parse_source_date,
    public_session,
    strip_html,
)
from app.services.providers.links import first_company_url
from app.core.filters import is_large_company, main_host
from app.services.scorer import needed_services

logger = logging.getLogger(__name__)
REMOTIVE_URL = "https://remotive.com/api/remote-jobs"
REMOTEOK_URL = "https://remoteok.com/api"
WWR_FEEDS = (
    "https://weworkremotely.com/categories/remote-design-jobs.rss",
    "https://weworkremotely.com/categories/remote-sales-and-marketing-jobs.rss",
)
MAX_AGE_DAYS = 30
MAX_BYTES = 6_000_000  # Remote OK answers with its whole board
MAX_LEADS = 40
# The role itself, in its title: a "Software Engineer" post that mentions video in its text is not a film job.
ROLE_RE = re.compile(
    r"\b(?:video|motion|animat\w+|film\w*|videograph\w+|ugc|podcast|multimedia|creative (?:producer|director|designer|strategist)|"
    r"content (?:creator|producer)|social media|web ?(?:designer|developer)|webflow|framer|wordpress|shopify|landing page|"
    r"automation (?:specialist|expert|consultant)|no-?code|zapier|n8n)\b", re.IGNORECASE)
CONTRACT_RE = re.compile(r"\b(?:freelanc\w+|contract\w*|part[- ]time|project[- ]based|per project)\b", re.IGNORECASE)


def _front_door(url: str | None) -> str | None:
    """A job ad links to its careers or privacy page; the company's site starts at the front."""
    return f"https://{main_host(urlsplit(url).hostname)}" if url else None


def _job_lead(*, title: str, company: str, url: str, text: str, kind: str, published: object) -> LeadCreate | None:
    title, company = title.strip(), company.strip()
    if not title or not company or not ROLE_RE.search(title) or is_large_company(slug=company.replace(" ", "-")):
        return None
    when = published if isinstance(published, datetime) else parse_source_date(published)
    if when is not None and when < datetime.now(timezone.utc) - timedelta(days=MAX_AGE_DAYS):
        return None
    plain = " ".join(strip_html(text).split())
    freelance = bool(CONTRACT_RE.search(f"{title} {kind}"))
    tags = ["creative_jobs", "hiring", *needed_services(title)]
    if freelance:
        tags.append("paid_request")
    try:
        return LeadCreate(
            title=clip_text(f"{company} is hiring: {title}{' (freelance or contract)' if freelance else ''}"),
            url=url,
            source="Creative Jobs",
            company_name=clip_text(company),
            tech_stack=tags,
            website_url=_front_door(first_company_url(text)),
            raw_context=plain or None,
            published_at=when,
        )
    except ValidationError:
        return None


class CreativeJobsProvider:
    source_name = "creative_jobs"

    async def fetch_leads(self, keyword: str = "all") -> list[LeadCreate]:
        headers = {"Accept": "application/json, application/rss+xml, text/xml", "User-Agent": "Beakon/1.0"}
        async with public_session(timeout=aiohttp.ClientTimeout(total=TIMEOUT_SECONDS * 2), headers=headers) as session:
            boards = [self._remotive(session), self._remoteok(session), *(self._wwr(session, f) for f in WWR_FEEDS)]
            answers = await asyncio.gather(*boards, return_exceptions=True)
        failures = [a for a in answers if isinstance(a, BaseException)]
        for failure in failures:
            if not isinstance(failure, (ProviderError, aiohttp.ClientError, TimeoutError, OSError)):
                raise failure
            logger.warning("A job board was not read: %s", failure if isinstance(failure, ProviderError) else type(failure).__name__)
        if len(failures) == len(answers):
            raise next((f for f in failures if isinstance(f, RateLimitError)), ProviderError("No job board could be read"))

        leads: dict[tuple[str, str], LeadCreate] = {}
        for lead in (lead for answer in answers if isinstance(answer, list) for lead in answer if lead):
            leads.setdefault(((lead.company_name or "").lower(), lead.title.lower()), lead)
        ranked = sorted(leads.values(), key=lambda item: "paid_request" in item.tech_stack, reverse=True)
        return ranked[:MAX_LEADS]

    @staticmethod
    async def _get(session: aiohttp.ClientSession, url: str, label: str) -> bytes:
        raw = await fetch_with_safe_redirects(session, url, rate_limit_message=f"{label} rate limit reached", max_bytes=MAX_BYTES)
        if raw is None:
            raise ProviderError(f"{label} is not available")
        return raw

    async def _json(self, session: aiohttp.ClientSession, url: str, label: str) -> object:
        try:
            return json.loads(await self._get(session, url, label))
        except (ValueError, RecursionError) as error:
            raise ProviderError(f"{label} answer is malformed") from error

    async def _remotive(self, session: aiohttp.ClientSession) -> list[LeadCreate | None]:
        data = await self._json(session, REMOTIVE_URL, "Remotive")
        jobs = data.get("jobs") if isinstance(data, dict) else None
        return [
            _job_lead(title=str(j.get("title") or ""), company=str(j.get("company_name") or ""), url=str(j.get("url") or ""),
                      text=str(j.get("description") or ""), kind=str(j.get("job_type") or "").replace("_", " "),
                      published=j.get("publication_date"))
            for j in (jobs if isinstance(jobs, list) else []) if isinstance(j, dict)
        ]

    async def _remoteok(self, session: aiohttp.ClientSession) -> list[LeadCreate | None]:
        data = await self._json(session, REMOTEOK_URL, "Remote OK")
        return [
            _job_lead(title=str(j.get("position") or ""), company=str(j.get("company") or ""), url=str(j.get("url") or ""),
                      text=str(j.get("description") or ""), kind=" ".join(map(str, j.get("tags") or [])),
                      published=j.get("date"))
            for j in (data if isinstance(data, list) else []) if isinstance(j, dict) and j.get("position")
        ]

    async def _wwr(self, session: aiohttp.ClientSession, feed: str) -> list[LeadCreate | None]:
        root = parse_safe_xml(await self._get(session, feed, "We Work Remotely"))
        found = []
        for item in root.findall(".//item"):
            company, _, title = strip_html(item.findtext("title") or "").partition(":")
            found.append(_job_lead(
                title=title, company=company, url=(item.findtext("link") or "").strip(),
                text=item.findtext("description") or "", kind=item.findtext("type") or "", published=feed_item_date(item),
            ))
        return found
