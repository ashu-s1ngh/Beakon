import json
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
    parse_source_date,
    read_limited_body,
    strip_html,
)

from app.schemas.lead import CONTEXT_MAX_LENGTH as CONTEXT_LIMIT
from app.services.contacts import hidden_emails
from app.services.providers.links import company_url, first_company_url as _first_company_url
from app.services.scorer import needed_services

logger = logging.getLogger(__name__)
PER_PAGE = 15
HN_BASE_URL = "https://hn.algolia.com/api/v1/search_by_date"
KEYWORD_RE = re.compile(r"^[A-Za-z0-9.][A-Za-z0-9 +.#_-]{0,49}$")
# A search by date with no floor went back months once the week's posts were all stored.
SHOW_MAX_AGE_SECONDS = 45 * 24 * 3600


def _clean_snippet(raw: str | None, limit: int = 700) -> str | None:
    if not raw:
        return None
    cleaned = strip_html(str(raw)).strip()
    return cleaned[:limit] if cleaned else None


def _hn_session():
    return public_session(
        timeout=aiohttp.ClientTimeout(total=TIMEOUT_SECONDS),
        headers={"Accept": "application/json", "User-Agent": "LeadSense"},
    )


async def _algolia_get(session: aiohttp.ClientSession, url: str, params: dict, label: str) -> dict:
    """One request to the HN Algolia API: no redirects, capped body, JSON object or ProviderError."""
    try:
        async with session.get(url, params=params, allow_redirects=False) as response:
            if response.status == 429:
                raise RateLimitError("Hacker News rate limit reached")
            if response.status != 200:
                raise ProviderError(f"Failed to fetch {label} leads: {response.status}")
            raw = await read_limited_body(response)
    except (aiohttp.ClientError, TimeoutError) as error:
        raise ProviderError("Hacker News request failed") from error
    try:
        payload = json.loads(raw)
    except (ValueError, RecursionError) as error:
        raise ProviderError("Hacker News answer is malformed") from error
    if not isinstance(payload, dict) or not isinstance(payload.get("hits"), list):
        raise ProviderError("Hacker News answer is malformed")
    return payload


class HackerNewsProvider:
    source_name = "show_hn"

    async def fetch_leads(self, keyword: str = "ai") -> list[LeadCreate]:
        if not KEYWORD_RE.fullmatch(keyword):
            raise ValueError("Invalid search keyword")
        params = {"tags": "show_hn", "query": keyword, "hitsPerPage": PER_PAGE,
                  "numericFilters": f"created_at_i>{int(time.time()) - SHOW_MAX_AGE_SECONDS}"}
        async with _hn_session() as session:
            payload = await _algolia_get(session, HN_BASE_URL, params, "Show HN")

        hits = payload["hits"]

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
            external_url = company_url(raw_external) or _first_company_url(raw_story, raw_context)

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


# --- Launch HN --------------------------------------------------------------------------------------------------
# YC companies announce themselves as "Launch HN: Acme (YC W26) - what it does", and the post is written by the
# founders. A YC batch means the company is funded; the author is a founder.

LAUNCH_TITLE_RE = re.compile(
    r"^Launch HN:\s{0,3}(?P<company>[^()]{1,80}?)\s{0,3}(?:\((?P<batch>YC\s?[A-Z]{1,6}\s?\d{2,4})\))?"
    r"\s{0,3}(?:[-:\u2013\u2014]\s{0,3}(?P<pitch>.{0,200}))?$"
)


def parse_launch_title(title: str) -> tuple[str | None, str | None]:
    """The company name and YC batch in a Launch HN title, or (None, None) when it is not one."""
    match = LAUNCH_TITLE_RE.match(title.strip())
    if not match:
        return None, None
    company = match.group("company").strip(" -:") or None
    batch = re.sub(r"\s+", " ", match.group("batch") or "").strip() or None
    return company, batch


LAUNCH_MAX_AGE_SECONDS = 90 * 24 * 3600
LAUNCH_HITS = 100


class LaunchHNProvider:
    source_name = "launch_hn"

    async def fetch_leads(self, keyword: str = "ai") -> list[LeadCreate]:
        if not KEYWORD_RE.fullmatch(keyword):
            raise ValueError("Invalid search keyword")
        every = keyword == "all"
        params = {
            "tags": "story",
            "query": "Launch HN" if every else f"Launch HN {keyword}",
            "hitsPerPage": LAUNCH_HITS,
            # Few launches match a narrow keyword, and newest-first would then reach back years.
            "numericFilters": f"created_at_i>{int(time.time()) - LAUNCH_MAX_AGE_SECONDS}",
        }
        async with _hn_session() as session:
            payload = await _algolia_get(session, HN_BASE_URL, params, "Launch HN")

        leads: list[LeadCreate] = []
        for item in payload["hits"][:LAUNCH_HITS]:
            if not isinstance(item, dict):
                continue
            object_id = str(item.get("objectID") or "").strip()
            title = strip_html(str(item.get("title") or ""))
            company, batch = parse_launch_title(title)
            if not object_id.isdigit() or not company:
                continue
            raw_story = str(item.get("story_text") or "")
            raw_context = _clean_snippet(raw_story)
            raw_external = str(item.get("url") or "").strip() or None
            website = company_url(raw_external) or _first_company_url(raw_story, raw_context)
            tags = ["launch_hn", "launch"] if every else [keyword, "launch_hn", "launch"]
            if batch:
                tags += ["yc", "funded"]
            try:
                leads.append(
                    LeadCreate(
                        title=clip_text(title),
                        url=f"https://news.ycombinator.com/item?id={object_id}",
                        source="Launch HN",
                        author=clip_text(strip_html(str(item.get("author") or ""))) or None,
                        company_name=clip_text(company),
                        tech_stack=tags,
                        website_url=website,
                        raw_context=raw_context,
                        published_at=parse_source_date(item.get("created_at_i") or item.get("created_at")),
                    )
                )
            except ValidationError:
                continue
        return leads


# --- Who is hiring ----------------------------------------------------------------------------------------------
# On the first weekday of each month the `whoishiring` account opens "Ask HN: Who is hiring?". Each top-level
# comment is one company's post, usually "Company | Role | Location | URL", often with a hiring manager's or
# founder's email. A company hiring is a company spending; the keyword is matched by Algolia inside the comments.

HN_SEARCH_URL = "https://hn.algolia.com/api/v1/search"
HIRING_THREAD_TITLE_RE = re.compile(r"^Ask HN: Who is hiring\? \((?P<month>[A-Za-z]{3,9} \d{4})\)$")
HIRING_THREAD_TTL_SECONDS = 6 * 3600
HIRING_HITS = 40
RECRUITER_RE = re.compile(r"\b(?:recruit(?:er|ing|ment)|staffing|talent agency)\b", re.IGNORECASE)
SEEKER_RE = re.compile(r"\s*(?:location\b|seeking (?:work|freelance work|a role|employment)|for hire|available for)\b", re.IGNORECASE)
EMAIL_TEXT_RE = re.compile(r"\b[A-Za-z0-9._%+-]{1,64}@[A-Za-z0-9-]{1,63}(?:\.[A-Za-z0-9-]{1,63}){1,4}\b")
_hiring_thread: tuple[str, str, float] | None = None  # (story id, month, when found)


async def _latest_hiring_thread(session: aiohttp.ClientSession) -> tuple[str, str]:
    global _hiring_thread
    now = time.monotonic()
    if _hiring_thread and now - _hiring_thread[2] < HIRING_THREAD_TTL_SECONDS:
        return _hiring_thread[0], _hiring_thread[1]
    params = {"tags": "story,author_whoishiring", "query": "who is hiring", "hitsPerPage": 10}
    payload = await _algolia_get(session, HN_BASE_URL, params, "Who is hiring")
    for item in payload["hits"]:
        if not isinstance(item, dict):
            continue
        story_id = str(item.get("objectID") or "")
        match = HIRING_THREAD_TITLE_RE.match(str(item.get("title") or "").strip())
        if story_id.isdigit() and match:
            _hiring_thread = (story_id, match.group("month"), now)
            return story_id, match.group("month")
    raise ProviderError("No Who is hiring thread found")


def parse_hiring_post(comment_html: str) -> dict | None:
    """Company, headline, website and emails of one hiring post, or None for posts that are not a company's."""
    text = strip_html(comment_html or "")
    flat = " ".join(text.split())
    if len(flat) < 40:
        return None
    first_block = re.split(r"(?i)<p>|\n", comment_html or "", maxsplit=1)[0]
    headline = " ".join(strip_html(first_block).split())[:200] or flat[:200]
    if RECRUITER_RE.search(headline) or SEEKER_RE.match(headline):
        return None
    company = headline.split("|", 1)[0].strip(" -:")[:80] if "|" in headline else None
    emails = list(dict.fromkeys(e.lower() for e in EMAIL_TEXT_RE.findall(flat)))
    emails += [e for e in hidden_emails(comment_html, flat) if e not in emails]
    return {
        "company": company or None,
        "headline": headline,
        "website": _first_company_url(comment_html, flat),
        "emails": emails[:3],
        "text": flat,
    }


class WhoIsHiringProvider:
    source_name = "hn_hiring"

    async def fetch_leads(self, keyword: str = "ai") -> list[LeadCreate]:
        if not KEYWORD_RE.fullmatch(keyword):
            raise ValueError("Invalid search keyword")
        async with _hn_session() as session:
            story_id, month = await _latest_hiring_thread(session)
            params = {"tags": f"comment,story_{story_id}", "query": keyword, "hitsPerPage": HIRING_HITS}
            payload = await _algolia_get(session, HN_SEARCH_URL, params, "Who is hiring")

        leads: list[LeadCreate] = []
        for item in payload["hits"][:HIRING_HITS]:
            if not isinstance(item, dict):
                continue
            object_id = str(item.get("objectID") or "")
            # Top-level comments are the posts; replies are questions and chatter.
            if not object_id.isdigit() or str(item.get("parent_id") or "") != story_id:
                continue
            post = parse_hiring_post(str(item.get("comment_text") or ""))
            if not post:
                continue
            contact = f" Contact: {', '.join(post['emails'])}" if post["emails"] else ""
            context = post["text"][: CONTEXT_LIMIT - len(contact)] + contact
            try:
                leads.append(
                    LeadCreate(
                        title=clip_text(f"Hiring: {post['headline']}"),
                        url=f"https://news.ycombinator.com/item?id={object_id}",
                        source="HN Hiring",
                        author=clip_text(strip_html(str(item.get("author") or ""))) or None,
                        company_name=clip_text(post["company"]) if post["company"] else None,
                        tech_stack=[keyword, "hn_hiring", "hiring"],
                        website_url=post["website"],
                        raw_context=context,
                        published_at=parse_source_date(item.get("created_at_i") or item.get("created_at")),
                    )
                )
            except ValidationError:
                continue
            if len(leads) >= PER_PAGE:
                break
        logger.info("Who is hiring (%s): %d posts kept", month, len(leads))
        return leads


# --- Paid work, not a job ---------------------------------------------------------------------------------------
# Two monthly threads: "Freelancer? Seeking freelancer?", where a post that starts "SEEKING FREELANCER" is someone with
# paid work to give (since October 2025 other members open it, not the whoishiring account, so it is found by title),
# and the contract and part-time posts in "Who is hiring?".

FREELANCE_THREAD_RE = re.compile(r"^Ask HN: Freelancer\? Seeking freelancer\?", re.IGNORECASE)
SEEKING_FREELANCER_RE = re.compile(r"^\W*seeking (?:a )?(?:freelancers?|contractors?|agency|studio)\b", re.IGNORECASE)
CONTRACT_POST_RE = re.compile(r"\b(?:contract(?:or)?|freelance|part[- ]time|project[- ]based)\b", re.IGNORECASE)
CLOSED_POST_RE = re.compile(r"\b(?:no longer accepting|applications? closed|position filled|commission[- ]only|student)\b", re.IGNORECASE)
FREELANCE_THREADS = 3
FREELANCE_MAX_AGE_SECONDS = 70 * 24 * 3600


def _is_paid_request(text: str) -> bool:
    if CLOSED_POST_RE.search(text[:400]):
        return False
    if SEEKING_FREELANCER_RE.match(text):
        return True
    # "Full-time (contractor)" is a job, however it is paid.
    return bool(CONTRACT_POST_RE.search(text[:200])) and not re.search(r"\bfull[- ]?time\b", text[:200], re.IGNORECASE)


class HNFreelanceProvider:
    source_name = "hn_freelance"

    async def fetch_leads(self, keyword: str = "all") -> list[LeadCreate]:
        async with _hn_session() as session:
            params = {"tags": "story", "query": '"seeking freelancer"', "hitsPerPage": 10,
                      "numericFilters": f"created_at_i>{int(time.time()) - FREELANCE_MAX_AGE_SECONDS}"}
            threads = await _algolia_get(session, HN_BASE_URL, params, "Seeking freelancer")
            ids = [str(t.get("objectID") or "") for t in threads["hits"]
                   if isinstance(t, dict) and FREELANCE_THREAD_RE.match(str(t.get("title") or ""))]
            asks = [(i, "seeking freelancer") for i in ids if i.isdigit()][:FREELANCE_THREADS]
            hiring_id, _ = await _latest_hiring_thread(session)
            asks += [(hiring_id, word) for word in ("contract", "freelance", "part-time")]
            hits: dict[str, tuple[str, dict]] = {}
            for story_id, words in asks:
                params = {"tags": f"comment,story_{story_id}", "query": words, "hitsPerPage": 100}
                payload = await _algolia_get(session, HN_SEARCH_URL, params, "Paid work on HN")
                hits.update({str(h.get("objectID") or ""): (story_id, h) for h in payload["hits"] if isinstance(h, dict)})

        leads: list[LeadCreate] = []
        for object_id, (story_id, item) in hits.items():
            post = parse_hiring_post(str(item.get("comment_text") or ""))
            # Top-level comments are the posts; replies are questions and chatter.
            if not object_id.isdigit() or str(item.get("parent_id") or "") != story_id or not post or not _is_paid_request(post["text"]):
                continue
            # The headline says what the work is; a post that starts "SEEKING FREELANCER" may say it further down.
            services = needed_services(post["headline"])
            if not services and SEEKING_FREELANCER_RE.match(post["text"]):
                services = needed_services(post["text"])
            if not services:
                continue
            contact = f" Contact: {', '.join(post['emails'])}" if post["emails"] else ""
            company = post["company"] if post["company"] and not SEEKING_FREELANCER_RE.match(post["company"]) else None
            try:
                leads.append(LeadCreate(
                    title=clip_text(post["headline"]),
                    url=f"https://news.ycombinator.com/item?id={object_id}",
                    source="HN Freelance",
                    author=clip_text(strip_html(str(item.get("author") or ""))) or None,
                    company_name=clip_text(company) if company else None,
                    tech_stack=["hn_freelance", "paid_request", *services],
                    website_url=post["website"],
                    raw_context=post["text"][: CONTEXT_LIMIT - len(contact)] + contact,
                    published_at=parse_source_date(item.get("created_at_i") or item.get("created_at")),
                ))
            except ValidationError:
                continue
        return leads
