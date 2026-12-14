import logging
import re
from urllib.parse import urlparse

import aiohttp
from pydantic import ValidationError

from app.core.url_security import is_public_https_url
from app.schemas.lead import LeadCreate
from app.services.providers.base import (
    ProviderError,
    TIMEOUT_SECONDS,
    clip_text,
    fetch_with_safe_redirects,
    parse_safe_xml,
    strip_html,
)

logger = logging.getLogger(__name__)
ATOM_NS = "{http://www.w3.org/2005/Atom}"
PER_FEED = 15

PRODUCT_HUNT_FEED = "https://www.producthunt.com/feed"
VC_FUNDING_FEEDS = (
    "https://techcrunch.com/category/venture/feed/",
    "https://www.ycombinator.com/blog/rss/",
)

HREF_RE = re.compile(r'href=["\'](https://[^"\']+)["\']', re.IGNORECASE)
URL_RE = re.compile(r"https://[^\s\"'<>)\]]+")
EXCLUDED_WEBSITE_HOSTS = frozenset({
    "producthunt.com",
    "www.producthunt.com",
    "ph-files.imgix.net",
    "techcrunch.com",
    "www.techcrunch.com",
    "ycombinator.com",
    "www.ycombinator.com",
    "news.ycombinator.com",
    "twitter.com",
    "x.com",
    "linkedin.com",
    "www.linkedin.com",
    "facebook.com",
    "www.facebook.com",
    "instagram.com",
    "www.instagram.com",
    "youtube.com",
    "www.youtube.com",
    "youtu.be",
    "github.com",
    "www.github.com",
    "w3.org",
    "www.w3.org",
    "schema.org",
    "gravatar.com",
    "secure.gravatar.com",
    "wp.com",
})
ASSET_EXTENSIONS = (".png", ".jpg", ".jpeg", ".gif", ".svg", ".webp", ".css", ".js", ".xml", ".rss")


def _extract_website_url(raw_summary: str) -> str | None:
    if not raw_summary:
        return None
    candidates = HREF_RE.findall(raw_summary) + URL_RE.findall(raw_summary)
    for raw in candidates:
        candidate = raw.strip().rstrip(".,;)")
        if not is_public_https_url(candidate):
            continue
        parsed = urlparse(candidate)
        host = (parsed.hostname or "").lower()
        if not host or host in EXCLUDED_WEBSITE_HOSTS:
            continue
        if any((parsed.path or "").lower().endswith(ext) for ext in ASSET_EXTENSIONS):
            continue
        return candidate
    return None


async def _fetch_rss_items(
    feeds: tuple[str, ...],
    source_label: str,
    tags: list[str],
    keyword: str,
) -> list[LeadCreate]:
    _ = keyword
    leads: list[LeadCreate] = []
    headers = {
        "Accept": "application/rss+xml, application/atom+xml, application/xml, text/xml",
        "User-Agent": "LeadSense/1.0",
    }
    async with aiohttp.ClientSession(
        timeout=aiohttp.ClientTimeout(total=TIMEOUT_SECONDS),
        headers=headers,
    ) as session:
        for feed_url in feeds:
            if not is_public_https_url(feed_url):
                continue
            try:
                raw = await fetch_with_safe_redirects(
                    session,
                    feed_url,
                    rate_limit_message=f"{source_label} rate limit reached",
                )
                if raw is None:
                    continue
            except (aiohttp.ClientError, TimeoutError):
                continue

            try:
                root = parse_safe_xml(raw)
            except ProviderError:
                continue

            items = root.findall(".//item") or root.findall(f".//{ATOM_NS}entry")
            for item in items[:PER_FEED]:
                title = strip_html(item.findtext("title") or item.findtext(f"{ATOM_NS}title") or "")
                link = (item.findtext("link") or "").strip()
                if not link:
                    link_el = item.find(f"{ATOM_NS}link")
                    if link_el is not None:
                        link = str(link_el.attrib.get("href") or "").strip()
                if not title or not link or not is_public_https_url(link):
                    continue
                author = (
                    strip_html(
                        item.findtext("author") or item.findtext(f"{ATOM_NS}author/{ATOM_NS}name") or ""
                    )
                    or source_label
                )
                raw_summary = (
                    item.findtext("description")
                    or item.findtext(f"{ATOM_NS}summary")
                    or item.findtext(f"{ATOM_NS}content")
                    or ""
                )
                website_url = _extract_website_url(raw_summary)
                clean_summary = " ".join(strip_html(raw_summary).split())[:700] or None

                try:
                    leads.append(
                        LeadCreate(
                            title=clip_text(title),
                            url=link,
                            source=source_label,
                            author=clip_text(author),
                            tech_stack=list(tags),
                            website_url=website_url,
                            raw_context=clean_summary,
                        )
                    )
                except ValidationError:
                    continue
    return leads


class ProductHuntProvider:
    source_name = "product_hunt"

    async def fetch_leads(self, keyword: str = "all") -> list[LeadCreate]:
        return await _fetch_rss_items(
            (PRODUCT_HUNT_FEED,),
            "Product Hunt",
            ["product_hunt", "launch", "saas"],
            keyword,
        )


class VCFundingProvider:
    source_name = "vc_funding"

    async def fetch_leads(self, keyword: str = "all") -> list[LeadCreate]:
        return await _fetch_rss_items(
            VC_FUNDING_FEEDS,
            "VC Funding",
            ["vc_funding", "funded", "retainer_fit"],
            keyword,
        )