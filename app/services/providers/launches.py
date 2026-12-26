"""Product Hunt launches and startup funding news, from public RSS feeds and the GDELT Project's open news index."""

import asyncio
import logging
import re

import aiohttp
from pydantic import ValidationError

from app.core.filters import host_matches_company, is_large_company
from app.core.url_security import is_public_https_url
from app.schemas.lead import LeadCreate
from app.services.providers.base import (
    ProviderError,
    RateLimitError,
    TIMEOUT_SECONDS,
    public_session,
    clip_text,
    feed_item_date,
    is_paused,
    fetch_with_safe_redirects,
    parse_safe_xml,
    strip_html,
)
from app.services.providers.gdelt import funding_articles
from app.services.providers.links import HREF_RE, company_url, first_company_url, site_root

logger = logging.getLogger(__name__)
ATOM_NS = "{http://www.w3.org/2005/Atom}"
CONTENT_TAG = "{http://purl.org/rss/1.0/modules/content/}encoded"
PER_FEED = 50
FOLLOW_AT_ONCE = 4

PRODUCT_HUNT_FEED = "https://www.producthunt.com/feed"
# News of single raises. YC's blog is left out: it holds interviews and dates, never a new company (the companies
# themselves come from the YC directory source).
VC_FUNDING_FEEDS = (
    "https://techcrunch.com/category/venture/feed/",
    "https://techcrunch.com/category/startups/feed/",
    "https://www.eu-startups.com/feed/",
    "https://inc42.com/feed/",
    "https://entrackr.com/rss",
)

PH_SLUG_RE = re.compile(r"producthunt\.com/(?:products|posts)/([a-z0-9-]+)", re.IGNORECASE)


async def _feed_items(session: aiohttp.ClientSession, feed_url: str, label: str) -> list[dict]:
    """The entries of one RSS or Atom feed. Raises ProviderError when the feed can't be read."""
    try:
        raw = await fetch_with_safe_redirects(session, feed_url, rate_limit_message=f"{label} rate limit reached")
    except (aiohttp.ClientError, TimeoutError) as error:
        raise ProviderError(f"{label} request failed") from error
    if raw is None:
        raise ProviderError(f"{label} feed is not available")
    root = parse_safe_xml(raw)
    entries = []
    for item in (root.findall(".//item") or root.findall(f".//{ATOM_NS}entry"))[:PER_FEED]:
        title = strip_html(item.findtext("title") or item.findtext(f"{ATOM_NS}title") or "")
        link = (item.findtext("link") or "").strip()
        if not link:
            link_el = item.find(f"{ATOM_NS}link")
            link = str(link_el.attrib.get("href") or "").strip() if link_el is not None else ""
        if not title or not is_public_https_url(link):
            continue
        summary = (
            item.findtext("description") or item.findtext(f"{ATOM_NS}summary")
            or item.findtext(f"{ATOM_NS}content") or ""
        )
        entries.append({
            "title": title, "link": link, "summary": summary, "body": item.findtext(CONTENT_TAG) or summary,
            "author": strip_html(item.findtext("author") or item.findtext(f"{ATOM_NS}author/{ATOM_NS}name") or ""),
            "published_at": feed_item_date(item),
        })
    return entries


def _headers() -> dict[str, str]:
    return {
        "Accept": "application/rss+xml, application/atom+xml, application/xml, text/xml",
        "User-Agent": "Beakon/1.0",
    }


class ProductHuntProvider:
    """The feed gives a name and a tagline. Its "visit" links answer programs with a browser check, so a product's own
    site is looked up when the lead is researched (enrichment._guess_sites), not here."""

    source_name = "product_hunt"

    async def fetch_leads(self, keyword: str = "all") -> list[LeadCreate]:
        async with public_session(timeout=aiohttp.ClientTimeout(total=TIMEOUT_SECONDS), headers=_headers()) as session:
            entries = await _feed_items(session, PRODUCT_HUNT_FEED, "Product Hunt")

        leads: list[LeadCreate] = []
        for entry in entries:
            site = first_company_url(entry["summary"])
            if _by_large_company(entry) or is_large_company(site):
                continue
            tagline = " ".join(strip_html(entry["summary"]).split()).removesuffix("Discussion | Link").strip()
            try:
                leads.append(LeadCreate(
                    title=clip_text(entry["title"]),
                    url=entry["link"],
                    source="Product Hunt",
                    author=clip_text(entry["author"]) or "Product Hunt",
                    company_name=clip_text(entry["title"]),
                    tech_stack=["product_hunt", "launch"],
                    website_url=site,
                    raw_context=tagline or None,
                    published_at=entry["published_at"],
                ))
            except ValidationError:
                continue
        return leads


def _by_large_company(entry: dict) -> bool:
    slug = PH_SLUG_RE.search(entry["link"])
    return is_large_company(slug=slug.group(1) if slug else None)


# --- Funding news -----------------------------------------------------------------------------------------------
# A headline is a lead only when it says that one company raised a sum: "Acme raises $4M seed to ...". Opinion,
# interviews, and funds raising money for themselves are not.

_RAISE = (
    r"(?:raises?|raised|secures?|secured|lands?|landed|bags?|bagged|closes?|closed|nabs?|snags?|picks? up|"
    r"gets?|nets|scores?|collects?|completes?|completed|receives?|attracts?|pulls? in|banks?)"
)
MONEY = r"(?:[$\u20ac\u00a3\u20b9]|USD|EUR|INR|Rs\.?|US\$)\s?(?P<num>\d[\d,.]*)\s?(?P<unit>k|mn|mln|m|million|bn|b|billion|cr|crore|lakh)?\b"
MONEY_AFTER = r"(?P<num2>\d[\d,.]*)\s?(?P<unit2>mn|million|bn|billion|cr|crore)\b"
RAISE_RE = re.compile(rf"^(?P<who>.{{2,110}}?)\s+{_RAISE}\s+(?P<rest>.*)$", re.IGNORECASE)
MONEY_RE = re.compile(rf"{MONEY}|{MONEY_AFTER}", re.IGNORECASE)
INVESTOR_RE = re.compile(
    r"\b(?:ventures?|capital|partners|vc|venture firm|investors?|fund(?:s)?(?! raise)|equity|accelerator|angel network|"
    r"startups|founders)\b", re.IGNORECASE)
FUND_VEHICLE_RE = re.compile(r"\b(?:new |first |second |third |debut |\w+-only )?funds?\b(?!ing)", re.IGNORECASE)
DESCRIPTOR_RE = re.compile(
    r"^(?:.*\b(?:startup|start-up|company|firm|platform|maker|provider|brand|unicorn|developer|scaleup|scale-up|"
    r"spinout|spin-off|app|chain|(?i:startup|(?:ad|agri|bio|clean|climate|deep|ed|fin|food|health|insur|legal|med|prop)tech)|marketplace|specialist|backed|based|led|founded|(?i:brand))\s+)(?=[A-Z0-9])")
# "Deeptech's Gravity Check, Traya Nets Rs 500 Cr & More" is a week in review, not a company.
ROUNDUP_RE = re.compile(r"(?:&|\band)\s+more\b|\b(?:weekly|round-?up|this week|last week)\b", re.IGNORECASE)
# "Pani puri startup raises Rs 2 crore": a headline that says what the company is, not what it is called.
UNNAMED_RE = re.compile(
    r"\b(?:startup|start-up|company|firm|platform|maker|provider|brand|unicorn|developer|scaleup|scale-up|spinout|spin-off|"
    r"marketplace|chain|business|venture|\w+tech)$", re.IGNORECASE)
SUMMARY_NAME_RE = re.compile(r"^(?P<name>[A-Z0-9][\w.&'-]*(?:\s[A-Z0-9][\w.&'-]*){0,3})(?=,|\s\(|\s(?:has|have|is|raised|raises|secured|closed|announced|today)\b)")
CURRENCY_USD = {"\u20ac": 1.1, "\u00a3": 1.3, "\u20b9": 0.012, "eur": 1.1, "inr": 0.012, "rs": 0.012, "rs.": 0.012}
UNIT = {"k": 1e3, "m": 1e6, "mn": 1e6, "mln": 1e6, "million": 1e6, "b": 1e9, "bn": 1e9, "billion": 1e9, "cr": 1e7, "crore": 1e7, "lakh": 1e5}
# Past this a company has an in-house team and an agency of record.
MAX_RAISE_USD = 60_000_000


def parse_funding_title(title: str) -> tuple[str, float] | None:
    """(company, about how many US dollars) when a headline says that one company raised a sum, else None."""
    text = " ".join((title or "").split())
    match = RAISE_RE.match(text)
    money = MONEY_RE.search(match.group("rest")) if match else None
    if not match or not money or money.start() > 40 or ROUNDUP_RE.search(text):
        return None
    who = match.group("who").split(":")[-1].strip()
    who = re.sub(r"\s+(?:set to|likely to|to|in talks to|reportedly|has|have)$", "", who, flags=re.IGNORECASE)
    who = re.sub(r"^\S+['\u2019]s\s+(?=[A-Z0-9])", "", who)  # "Sweden's Einride"
    who = re.sub(r"^(?:exclusive|breaking|update)\W+", "", who, flags=re.IGNORECASE)
    who = re.split(r"\s*(?:,|\(|\s[-\u2013\u2014]\s)", who)[0].strip()
    company = DESCRIPTOR_RE.sub("", who).strip(" '\"\u2018\u2019\u201c\u201d")
    company = re.sub(r"['\u2019]s$", "", company)
    if not company or len(company.split()) > 4 or not re.match(r"[A-Z0-9a-z]", company):
        return None
    if INVESTOR_RE.search(company) or FUND_VEHICLE_RE.search(match.group("rest")):
        return None
    number = (money.group("num") or money.group("num2") or "").replace(",", "").strip(".")
    unit = (money.group("unit") or money.group("unit2") or "").lower()
    sign = re.match(r"[^\d\s]+", money.group(0))
    rate = CURRENCY_USD.get(sign.group(0).lower(), 1.0) if sign else (0.012 if unit in {"cr", "crore"} else 1.0)
    try:
        amount = float(number) * UNIT.get(unit, 1.0) * rate
    except ValueError:
        return None
    return (company, amount) if 10_000 <= amount <= MAX_RAISE_USD else None


def own_headline(title: str) -> str:
    """The headline without the site's name behind it: "Acme raises $4M - Example News" is "Acme raises $4M"."""
    parts = re.split(r"\s+[|\u2013\u2014-]\s+", title)
    return next((part for part in parts if parse_funding_title(part)), title)


def named_company(company: str, entry: dict) -> str | None:
    """The company's name; from the summary when the headline gives none. That one has to be in the link too, or it
    could be the investor's. None leaves the name to the AI, which reads the summary."""
    if not UNNAMED_RE.search(company):
        return company
    summary = " ".join(strip_html(entry["summary"]).split())
    match, raised = SUMMARY_NAME_RE.match(summary), parse_funding_title(summary)
    name = raised[0] if raised else match.group("name") if match else ""
    in_link = re.sub(r"[^a-z0-9]", "", entry["link"].lower())
    key = re.sub(r"[^a-z0-9]", "", name.lower())
    return name if len(key) > 2 and key in in_link and not UNNAMED_RE.search(name) else None


def _site_in_article(html_text: str, company: str) -> str | None:
    """The company's own site among an article's links: only one whose domain spells its name."""
    for raw in HREF_RE.findall(html_text or ""):
        link = company_url(raw)
        if link and host_matches_company(link.split("/")[2], company):
            return site_root(link)
    return None


class VCFundingProvider:
    source_name = "vc_funding"

    async def fetch_leads(self, keyword: str = "all") -> list[LeadCreate]:
        gate = asyncio.Semaphore(FOLLOW_AT_ONCE)
        feeds = [feed for feed in VC_FUNDING_FEEDS if not is_paused(feed)]
        if len(feeds) < len(VC_FUNDING_FEEDS):
            logger.info("Funding news: %d of %d feeds are paused", len(VC_FUNDING_FEEDS) - len(feeds), len(VC_FUNDING_FEEDS))
        failures: list[ProviderError] = []
        async with public_session(timeout=aiohttp.ClientTimeout(total=TIMEOUT_SECONDS), headers=_headers()) as session:

            async def read(feed: str) -> list[dict]:
                try:
                    return await _feed_items(session, feed, "Funding news")
                except ProviderError as error:
                    logger.warning("Funding feed %s not read: %s", feed.split("/")[2], error)
                    failures.append(error)
                    return []

            async def read_open_index() -> list[dict]:
                try:
                    return [{**entry, "open": True} for entry in await funding_articles(session)]
                except ProviderError as error:
                    logger.warning("GDELT not read: %s", error)
                    failures.append(error)
                    return []

            entries = [e for feed in await asyncio.gather(*(read(f) for f in feeds), read_open_index()) for e in feed]
            if len(failures) == len(feeds) + 1:
                raise next((f for f in failures if isinstance(f, RateLimitError)), failures[0])
            raises: list[tuple[dict, str | None]] = []
            seen: set[str] = set()
            for entry in entries:
                if entry.get("open"):
                    entry["title"] = own_headline(entry["title"])
                parsed = parse_funding_title(entry["title"])
                company = named_company(parsed[0], entry) if parsed else None
                key = (company or entry["link"]).lower()
                if parsed and key not in seen:
                    seen.add(key)
                    raises.append((entry, company))

            async def website(entry: dict, company: str | None) -> str | None:
                if entry.get("open") or not company:
                    return None  # GDELT's data is free to use, the article's page may not be: it stays closed
                found = _site_in_article(entry["body"], company)
                if found:
                    return found
                async with gate:
                    try:
                        page = await fetch_with_safe_redirects(session, entry["link"])
                    except (aiohttp.ClientError, TimeoutError, OSError, ProviderError):
                        return None
                return _site_in_article(page.decode("utf-8", errors="ignore"), company) if page else None

            sites = await asyncio.gather(*(website(e, c) for e, c in raises))
        logger.info("Funding news: %d articles, %d raises, %d with a website",
                    len(entries), len(raises), sum(1 for s in sites if s))

        leads: list[LeadCreate] = []
        for (entry, company), site in zip(raises, sites):
            try:
                leads.append(LeadCreate(
                    title=clip_text(entry["title"]),
                    url=entry["link"],
                    source="VC Funding",
                    company_name=clip_text(company) if company else None,
                    tech_stack=["vc_funding", "funded", *(["gdelt"] if entry.get("open") else [])],
                    website_url=site,
                    raw_context=" ".join(strip_html(entry["summary"]).split())[:700] or None,
                    published_at=entry["published_at"],
                ))
            except ValidationError:
                continue
        return leads
