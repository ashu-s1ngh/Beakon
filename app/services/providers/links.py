"""Picking a company's own website out of a post, one rule for every source."""

import html
import re
from urllib.parse import urlsplit

from app.core.filters import ASSET_EXTENSIONS, DEFAULT_EXCLUDED_DOMAINS, is_excluded_host
from app.core.url_security import is_public_https_url

HREF_RE = re.compile(r'href=["\'](https://[^"\']+)["\']', re.IGNORECASE)
URL_RE = re.compile(r"https://[^\s\"'<>)\]]+")


def company_url(raw: str | None, excluded: frozenset[str] = DEFAULT_EXCLUDED_DOMAINS) -> str | None:
    """The link itself when it can be a company's own site, else None."""
    candidate = str(raw or "").strip().rstrip(".,;)")
    if not candidate or not is_public_https_url(candidate):
        return None
    parts = urlsplit(candidate)
    if is_excluded_host(parts.hostname, excluded) or (parts.path or "").lower().endswith(ASSET_EXTENSIONS):
        return None
    return candidate


def first_company_url(html_text: str | None, plain_text: str | None = "") -> str | None:
    # Feeds and Hacker News write links escaped ("https:&#x2F;&#x2F;acme.io").
    page = html.unescape(html_text or "")
    for raw in HREF_RE.findall(page) + URL_RE.findall(page) + URL_RE.findall(plain_text or ""):
        found = company_url(raw)
        if found:
            return found
    return None


def site_root(url: str) -> str:
    return f"https://{urlsplit(url).netloc}"
