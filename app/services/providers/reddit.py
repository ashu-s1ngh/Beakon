import json
import logging
import re
from urllib.parse import urlparse

import aiohttp
from pydantic import ValidationError

from app.core.url_security import is_public_https_url
from app.core.filters import ASSET_EXTENSIONS, DEFAULT_EXCLUDED_DOMAINS
from app.schemas.lead import LeadCreate
from app.services.providers.base import (
    ProviderError,
    TIMEOUT_SECONDS,
    public_session,
    clip_text,
    fetch_with_safe_redirects,
    parse_safe_xml,
    parse_source_date,
    strip_html,
)

logger = logging.getLogger(__name__)
ATOM_NS = "{http://www.w3.org/2005/Atom}"
SUBREDDITS = ("SaaS", "startups", "Entrepreneur")
PER_SUB = 10
KEYWORD_RE = re.compile(r"^[A-Za-z0-9.][A-Za-z0-9 +.#_-]{0,49}$")
HREF_RE = re.compile(r'href=["\'](https://[^"\']+)["\']', re.IGNORECASE)
URL_RE = re.compile(r"https://[^\s\"'<>)\]]+")
REDDIT_HOSTS = DEFAULT_EXCLUDED_DOMAINS
ASSET_EXTENSIONS = ASSET_EXTENSIONS


def _extract_external_url(raw_url: str | None) -> str | None:
    candidate = str(raw_url or "").strip().rstrip(".,;)")
    if not candidate or not is_public_https_url(candidate):
        return None
    parsed = urlparse(candidate)
    host = (parsed.hostname or "").lower()
    if not host or host in REDDIT_HOSTS:
        return None
    if any((parsed.path or "").lower().endswith(ext) for ext in ASSET_EXTENSIONS):
        return None
    return candidate


def _extract_external_url_from_text(text: str | None) -> str | None:
    if not text:
        return None
    for match in HREF_RE.findall(text):
        found = _extract_external_url(match)
        if found:
            return found
    for match in URL_RE.findall(text):
        found = _extract_external_url(match)
        if found:
            return found
    return None


def _parse_json_posts(raw: bytes, keyword: str) -> list[LeadCreate] | None:
    try:
        payload = json.loads(raw)
    except (ValueError, RecursionError):
        return None
    children = payload.get("data", {}).get("children") if isinstance(payload, dict) else None
    if not isinstance(children, list):
        return None

    results: list[LeadCreate] = []
    for child in children[:PER_SUB]:
        post = child.get("data") if isinstance(child, dict) else None
        if not isinstance(post, dict):
            continue
        title = str(post.get("title") or "").strip()
        permalink = str(post.get("permalink") or "").strip()
        if not title or not permalink.startswith("/r/"):
            continue
        author = str(post.get("author") or "").strip() or "Unknown"
        post_url = f"https://www.reddit.com{permalink}"
        selftext_raw = str(post.get("selftext") or "")
        external_url = _extract_external_url(post.get("url")) or _extract_external_url_from_text(selftext_raw)
        selftext = strip_html(selftext_raw)
        raw_context = " ".join(selftext.split())[:700] or None

        try:
            results.append(
                LeadCreate(
                    title=clip_text(title),
                    url=post_url,
                    source="Reddit",
                    author=clip_text(author),
                    tech_stack=[keyword, "reddit", "b2b", "saas"],
                    website_url=external_url,
                    raw_context=raw_context,
                    published_at=parse_source_date(post.get("created_utc")),
                )
            )
        except ValidationError:
            continue
    return results


def _parse_rss_posts(raw: bytes, keyword: str) -> list[LeadCreate]:
    try:
        root = parse_safe_xml(raw)
    except ProviderError:
        return []

    results: list[LeadCreate] = []
    entries = root.findall(f".//{ATOM_NS}entry") or root.findall(".//item")
    for entry in entries[:PER_SUB]:
        title = strip_html(entry.findtext(f"{ATOM_NS}title") or entry.findtext("title") or "")
        post_url = (entry.findtext("link") or "").strip()
        if not post_url:
            link_el = entry.find(f"{ATOM_NS}link")
            if link_el is not None:
                post_url = str(link_el.attrib.get("href") or "").strip()
        if not title or not post_url or not is_public_https_url(post_url):
            continue

        raw_author = strip_html(
            entry.findtext(f"{ATOM_NS}author/{ATOM_NS}name") or entry.findtext("author") or ""
        ).strip()
        author = raw_author.removeprefix("/u/").removeprefix("u/") or "Unknown"

        content_raw = (
            entry.findtext(f"{ATOM_NS}content")
            or entry.findtext(f"{ATOM_NS}summary")
            or entry.findtext("description")
            or ""
        )
        external_url = _extract_external_url_from_text(content_raw)
        raw_context = " ".join(strip_html(content_raw).split())[:700] or None

        try:
            results.append(
                LeadCreate(
                    title=clip_text(title),
                    url=post_url,
                    source="Reddit",
                    author=clip_text(author),
                    tech_stack=[keyword, "reddit", "b2b", "saas"],
                    website_url=external_url,
                    raw_context=raw_context,
                    published_at=parse_source_date(
                        entry.findtext(f"{ATOM_NS}published") or entry.findtext(f"{ATOM_NS}updated")
                    ),
                )
            )
        except ValidationError:
            continue
    return results


class RedditProvider:
    source_name = "reddit"

    async def fetch_leads(self, keyword: str = "ai") -> list[LeadCreate]:
        if not KEYWORD_RE.fullmatch(keyword):
            raise ValueError("Invalid search keyword")

        leads: list[LeadCreate] = []
        headers = {
            "Accept": "application/json, application/atom+xml, application/rss+xml, text/xml",
            "User-Agent": "Mozilla/5.0 (compatible; LeadSense/3.0; +https://github.com/ashu-s1ngh/LeadSense_v3)",
        }
        async with public_session(
            timeout=aiohttp.ClientTimeout(total=TIMEOUT_SECONDS),
            headers=headers,
        ) as session:
            for sub in SUBREDDITS:
                params = {"q": keyword, "restrict_sr": "on", "sort": "new", "limit": PER_SUB}
                json_url = f"https://www.reddit.com/r/{sub}/search.json"
                parsed_sub_leads: list[LeadCreate] | None = None

                try:
                    raw = await fetch_with_safe_redirects(
                        session,
                        json_url,
                        params=params,
                        rate_limit_message="Reddit rate limit reached",
                    )
                    if raw is not None:
                        parsed_sub_leads = _parse_json_posts(raw, keyword)
                except (aiohttp.ClientError, TimeoutError) as error:
                    raise ProviderError("Reddit request failed") from error

                if parsed_sub_leads is None:
                    rss_url = f"https://www.reddit.com/r/{sub}/search.rss"
                    try:
                        rss_raw = await fetch_with_safe_redirects(
                            session,
                            rss_url,
                            params=params,
                            rate_limit_message="Reddit rate limit reached",
                        )
                        if rss_raw is not None:
                            parsed_sub_leads = _parse_rss_posts(rss_raw, keyword)
                    except (aiohttp.ClientError, TimeoutError) as error:
                        raise ProviderError("Reddit request failed") from error

                if parsed_sub_leads:
                    leads.extend(parsed_sub_leads)
        return leads