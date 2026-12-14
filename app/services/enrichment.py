import json
import re
import time
from urllib.parse import parse_qs, quote_plus, unquote, urljoin, urlparse, urlsplit

import aiohttp
from pydantic import BaseModel, Field

from app.core.url_security import is_public_https_url
from app.db.models import Lead, RadarConfig
from app.services.llm import generate_structured_json
from app.services.providers.base import TIMEOUT_SECONDS, fetch_with_safe_redirects, strip_html

_last_web_search_at: float = 0.0
WEB_SEARCH_COOLDOWN_SECONDS = 8.0

EMAIL_RE = re.compile(r"\b[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}\b")
MAILTO_RE = re.compile(r'href=["\']mailto:([^"\'?#]+)', re.IGNORECASE)
TITLE_RE = re.compile(r"<title[^>]*>(.*?)</title>", re.IGNORECASE | re.DOTALL)
VIDEO_RE = re.compile(r"<video\b|youtube\.com/embed|youtu\.be/|vimeo\.com/|loom\.com/|wistia\.", re.IGNORECASE)
URL_RE = re.compile(r"https://[^\s\"'<>)\]]+")
SOCIAL_RE = re.compile(
    r"https://(?:www\.)?(?:x\.com|twitter\.com|linkedin\.com/(?:in|company))/[a-zA-Z0-9_.-]+",
    re.IGNORECASE,
)

EXCLUDED_DOMAINS = frozenset({
    "news.ycombinator.com",
    "reddit.com",
    "www.reddit.com",
    "old.reddit.com",
    "redd.it",
    "github.com",
    "www.github.com",
    "producthunt.com",
    "www.producthunt.com",
    "techcrunch.com",
    "www.techcrunch.com",
    "ycombinator.com",
    "www.ycombinator.com",
    "twitter.com",
    "x.com",
    "linkedin.com",
    "www.linkedin.com",
    "youtube.com",
    "www.youtube.com",
    "medium.com",
    "substack.com",
    "s.jina.ai",
    "r.jina.ai",
    "jina.ai",
    "duckduckgo.com",
    "html.duckduckgo.com",
    "lite.duckduckgo.com",
    "google.com",
    "www.google.com",
    "bing.com",
    "www.bing.com",
    "w3.org",
    "www.w3.org",
    "schema.org",
})

IGNORED_EMAIL_DOMAINS = frozenset({"example.com", "example.org", "sentry.io", "wixpress.com", "schema.org"})
IGNORED_EMAIL_PREFIXES = ("noreply@", "no-reply@", "donotreply@", "support@wix", "privacy@")
ASSET_EXTENSIONS = (".png", ".jpg", ".jpeg", ".gif", ".svg", ".webp", ".css", ".js")
PREFERRED_PREFIXES = ("founder", "hello", "hi", "contact", "team", "sales", "growth", "ceo")


class PitchDraft(BaseModel):
    outreach_pitch: str = Field(
        description="Under 55 words. Fresh, peer-to-peer cold email/DM referencing their signal and a concrete gap."
    )


class DossierAudit(BaseModel):
    company_summary: str = Field(description="1-2 sentence summary of what the company does.")
    detected_gaps: list[str] = Field(
        description="2-4 concrete growth, content, video, or automation gaps visible on their site."
    )
    outreach_pitch: str = Field(
        description="Under 55 words. Specific, peer-to-peer cold email/DM referencing their signal and a concrete gap."
    )


def _is_candidate_company_url(url: str | None) -> bool:
    if not url or not is_public_https_url(url):
        return False
    host = (urlparse(url).hostname or "").lower()
    if not host or host in EXCLUDED_DOMAINS:
        return False
    path = (urlparse(url).path or "").lower()
    return not any(path.endswith(ext) for ext in ASSET_EXTENSIONS)


def _normalize_root(url: str) -> str:
    parsed = urlsplit(url)
    return f"https://{parsed.netloc}"


def _pick_best_email(candidates: list[str], site_host: str) -> str | None:
    cleaned: list[str] = []
    for raw in candidates:
        email = raw.strip().lower()
        if not email or "@" not in email:
            continue
        if any(email.endswith(ext) for ext in ASSET_EXTENSIONS):
            continue
        if any(email.startswith(prefix) for prefix in IGNORED_EMAIL_PREFIXES):
            continue
        domain = email.split("@", 1)[1]
        if domain in IGNORED_EMAIL_DOMAINS:
            continue
        if email not in cleaned:
            cleaned.append(email)

    if not cleaned:
        return None

    def rank(addr: str) -> tuple[int, int]:
        local, dom = addr.split("@", 1)
        same_domain = 1 if (site_host and (dom == site_host or site_host.endswith(f".{dom}"))) else 0
        good_prefix = 1 if any(local.startswith(p) for p in PREFERRED_PREFIXES) else 0
        return (same_domain, good_prefix)

    return max(cleaned, key=rank)


async def check_domain_mx(session: aiohttp.ClientSession, domain: str) -> bool:
    """Check whether `domain` has MX records via public HTTPS DNS-over-HTTPS."""
    clean_domain = (domain or "").strip().lower()
    if not clean_domain or "." not in clean_domain:
        return False
    url = f"https://dns.google/resolve?name={clean_domain}&type=MX"
    try:
        raw = await fetch_with_safe_redirects(session, url, rate_limit_message="DNS lookup rate limited")
        if not raw:
            return False
        data = json.loads(raw.decode("utf-8", errors="ignore"))
        answers = data.get("Answer") or []
        return data.get("Status") == 0 and any(ans.get("type") == 15 for ans in answers)
    except Exception:
        return False


async def _step_a_resolve_from_post(session: aiohttp.ClientSession, lead: Lead) -> str | None:
    if _is_candidate_company_url(lead.website_url):
        return lead.website_url

    if _is_candidate_company_url(lead.url):
        return lead.url

    if "news.ycombinator.com/item" in (lead.url or ""):
        qs = parse_qs(urlparse(lead.url).query)
        item_id = (qs.get("id") or [None])[0]
        if item_id:
            try:
                raw = await fetch_with_safe_redirects(session, f"https://hn.algolia.com/api/v1/items/{item_id}")
                if raw:
                    data = json.loads(raw.decode("utf-8", errors="ignore"))
                    if _is_candidate_company_url(data.get("url")):
                        return data["url"]
                    for child in data.get("children", [])[:5]:
                        if child.get("author") == lead.author:
                            for match in URL_RE.findall(child.get("text") or ""):
                                if _is_candidate_company_url(match):
                                    return match
            except Exception:
                pass

    if "reddit.com/r/" in (lead.url or ""):
        try:
            json_url = lead.url.rstrip("/") + ".json"
            raw = await fetch_with_safe_redirects(session, json_url)
            if raw:
                payload = json.loads(raw.decode("utf-8", errors="ignore"))
                post = payload[0]["data"]["children"][0]["data"]
                if _is_candidate_company_url(post.get("url")):
                    return post["url"]
                for match in URL_RE.findall(post.get("selftext") or ""):
                    if _is_candidate_company_url(match):
                        return match
        except Exception:
            pass

    return None


async def _step_b_resolve_from_author(
    session: aiohttp.ClientSession, lead: Lead
) -> tuple[str | None, str | None, str | None]:
    author = (lead.author or "").strip()
    if not author or author in {"[deleted]", "Unknown", "None"}:
        return None, None, None

    source = (lead.source or "").lower()
    bio_text = ""
    website = None
    email = None
    social = None

    try:
        if "show hn" in source or "hacker" in source:
            raw = await fetch_with_safe_redirects(
                session, f"https://hacker-news.firebaseio.com/v0/user/{author}.json"
            )
            if raw:
                data = json.loads(raw.decode("utf-8", errors="ignore")) or {}
                bio_text = data.get("about") or ""

        elif "github" in source:
            raw = await fetch_with_safe_redirects(session, f"https://api.github.com/users/{author}")
            if raw:
                u = json.loads(raw.decode("utf-8", errors="ignore")) or {}
                blog = (u.get("blog") or "").strip()
                if blog and not blog.startswith("http"):
                    blog = f"https://{blog}"
                if _is_candidate_company_url(blog):
                    website = blog
                if u.get("email"):
                    email = str(u["email"]).strip().lower()
                if u.get("twitter_username"):
                    social = f"https://x.com/{u['twitter_username']}"
                bio_text = f"{u.get('bio') or ''} {u.get('company') or ''}"

        elif "reddit" in source:
            raw = await fetch_with_safe_redirects(
                session, f"https://www.reddit.com/user/{author}/about.json"
            )
            if raw:
                data = json.loads(raw.decode("utf-8", errors="ignore")) or {}
                sub = data.get("data", {}).get("subreddit", {})
                bio_text = f"{sub.get('public_description') or ''} {sub.get('title') or ''}"
    except Exception:
        pass

    if bio_text:
        if not website:
            for match in URL_RE.findall(bio_text):
                if _is_candidate_company_url(match):
                    website = match
                    break
        if not email:
            emails = EMAIL_RE.findall(bio_text)
            if emails:
                email = emails[0].lower()
        if not social:
            socials = SOCIAL_RE.findall(bio_text)
            if socials:
                social = socials[0]

    return website, email, social


def _extract_first_search_candidate(text: str) -> str | None:
    for encoded in re.findall(r"uddg=([^&\"']+)", text):
        candidate = unquote(encoded).rstrip(".,;)")
        if _is_candidate_company_url(candidate):
            return _normalize_root(candidate)
    for match in URL_RE.findall(text):
        candidate = match.rstrip(".,;)")
        if _is_candidate_company_url(candidate):
            return _normalize_root(candidate)
    return None


async def _step_c_search_company_web(session: aiohttp.ClientSession, lead: Lead) -> str | None:
    global _last_web_search_at
    now_mono = time.monotonic()
    if _last_web_search_at and (now_mono - _last_web_search_at) < WEB_SEARCH_COOLDOWN_SECONDS:
        return None
    _last_web_search_at = now_mono

    query_target = lead.company_name or f"{lead.author} {lead.title[:60]}"
    query = f"{query_target} official website"

    # Primary: Jina Search (clean Markdown results, bypasses DuckDuckGo bot challenges)
    try:
        jina_search_prefix = "https://" + "s.jina.ai/"
        raw = await fetch_with_safe_redirects(
            session,
            f"{jina_search_prefix}{quote_plus(query)}",
            rate_limit_message="Jina Search rate limit reached",
        )
        if raw:
            candidate = _extract_first_search_candidate(raw.decode("utf-8", errors="ignore"))
            if candidate:
                return candidate
    except Exception:
        pass

    # Fallback: DuckDuckGo Lite GET via safe redirects
    try:
        raw = await fetch_with_safe_redirects(
            session,
            "https://lite.duckduckgo.com/lite/",
            params={"q": query},
            rate_limit_message="DuckDuckGo search rate limit reached",
        )
        if raw:
            candidate = _extract_first_search_candidate(raw.decode("utf-8", errors="ignore"))
            if candidate:
                return candidate
    except Exception:
        pass

    return None


async def research_lead_website(
    lead: Lead,
    radar_config: RadarConfig | None = None,
    *,
    force: bool = False,
) -> dict:
    """
    4-step waterfall company discovery + contact extraction + cached AI dossier audit.
    """
    if not is_public_https_url(lead.url):
        raise ValueError("Lead URL must be a public HTTPS URL")
    if lead.enrichment_json and not force:
        try:
            cached = json.loads(lead.enrichment_json)
            cached["cached"] = True
            return cached
        except Exception:
            pass

    headers = {"User-Agent": "LeadSense/1.0", "Accept": "text/html,application/json,application/xhtml+xml"}
    mailto_hits: list[str] = []
    text_hits: list[str] = []
    pages_checked: list[str] = []
    collected_text: list[str] = []
    homepage_html = ""
    fallback_summary = ""

    async with aiohttp.ClientSession(
        timeout=aiohttp.ClientTimeout(total=TIMEOUT_SECONDS),
        headers=headers,
    ) as session:
        website = await _step_a_resolve_from_post(session, lead)

        prof_site, prof_email, prof_social = await _step_b_resolve_from_author(session, lead)
        website = website or prof_site
        discovered_email = lead.contact_email or prof_email
        discovered_social = lead.contact_social_url or prof_social

        if not website:
            website = await _step_c_search_company_web(session, lead)

        site_host = ""
        if website and is_public_https_url(website):
            root = _normalize_root(website)
            website = root
            site_host = (urlsplit(root).hostname or "").lower().removeprefix("www.")
            pages_to_check = [root]
            for path in ("/contact", "/about", "/team"):
                candidate = urljoin(root, path)
                if candidate not in pages_to_check:
                    pages_to_check.append(candidate)

            for page_url in pages_to_check:
                raw = None
                try:
                    raw = await fetch_with_safe_redirects(session, page_url)
                except Exception:
                    raw = None
                html = raw.decode("utf-8", errors="ignore") if raw else ""
                cleaned_page = strip_html(html) if html else ""

                # Fallback to Jina Reader for JS-rendered SPAs (React/Next.js/Framer) or 403s
                if page_url in (root, urljoin(root, "/contact")) and len(cleaned_page) < 400:
                    try:
                        jina_prefix = "https://" + "r.jina.ai/"
                        jina_raw = await fetch_with_safe_redirects(
                            session,
                            f"{jina_prefix}{page_url}",
                            rate_limit_message="Jina Reader rate limit reached",
                        )
                        if jina_raw:
                            jina_text = " ".join(jina_raw.decode("utf-8", errors="ignore").split())
                            if len(jina_text) > len(cleaned_page):
                                cleaned_page = jina_text
                    except Exception:
                        pass

                if not html and not cleaned_page:
                    if page_url == root:
                        break
                    continue

                pages_checked.append(page_url)
                if page_url == root:
                    homepage_html = html or cleaned_page
                    if html:
                        title_match = TITLE_RE.search(html)
                        if title_match:
                            fallback_summary = strip_html(title_match.group(1))[:200]
                    if not fallback_summary and cleaned_page:
                        fallback_summary = cleaned_page[:200]
                if html:
                    mailto_hits.extend(MAILTO_RE.findall(html))
                text_hits.extend(EMAIL_RE.findall(cleaned_page))
                if not discovered_social:
                    socials = SOCIAL_RE.findall(html or cleaned_page)
                    if socials:
                        discovered_social = socials[0]
                if cleaned_page:
                    collected_text.append(" ".join(cleaned_page.split())[:1500])

        best_site_email = _pick_best_email(mailto_hits, site_host) or _pick_best_email(text_hits, site_host)
        contact_email = best_site_email or discovered_email
        if best_site_email:
            email_source = (
                "mailto"
                if best_site_email in [m.strip().lower() for m in mailto_hits]
                else "website"
            )
        elif prof_email and contact_email == prof_email:
            email_source = "author_profile"
        else:
            email_source = lead.email_source

        mx_domain = contact_email.split("@", 1)[1] if (contact_email and "@" in contact_email) else site_host
        mx_verified = await check_domain_mx(session, mx_domain) if mx_domain else False

    fallback_gaps: list[str] = []
    if homepage_html:
        if not VIDEO_RE.search(homepage_html):
            fallback_gaps.append("No hero product video detected")
        if "/changelog" not in homepage_html.lower():
            fallback_gaps.append("No public changelog link on homepage")
    elif not pages_checked:
        fallback_gaps.append("Website unresolved or unreachable during check")

    offer_text = radar_config.offer if radar_config else "Product videos & creative strategy"
    site_corpus = "\n---\n".join(collected_text)[:3500] or (lead.raw_context or lead.title)

    audit = await generate_structured_json(
        prompt=(
            f"Company: {lead.company_name or lead.author}\n"
            f"Signal ({lead.source}): {lead.title}\n"
            f"Context: {lead.raw_context or 'N/A'}\n"
            f"Website: {website or 'Not found'}\n"
            f"Our Offer: {offer_text}\n\n"
            f"Website Text Snapshot:\n{site_corpus}"
        ),
        schema=DossierAudit,
        system_instruction=(
            "You are a sharp B2B agency strategist. Identify concrete gaps from the company's "
            "website/signal and write a natural, non-salesy outreach pitch strictly under 55 words."
        ),
        use_research_model=True,
    )

    merged_gaps = list(fallback_gaps)
    if audit:
        for gap in audit.detected_gaps:
            if gap not in merged_gaps:
                merged_gaps.append(gap)

    fallback_pitch = (
        f"Hey {lead.author or 'there'}, saw your launch for "
        f"{lead.company_name or lead.title[:45]} - would love to share a quick idea on "
        "sharpening your product messaging and conversion flow."
    )

    return {
        "company_name": lead.company_name,
        "website_url": website,
        "contact_email": contact_email,
        "email_source": email_source,
        "contact_social_url": discovered_social,
        "mx_verified": mx_verified,
        "mx_label": "Domain accepts email (MX)" if mx_verified else "MX not verified",
        "company_summary": audit.company_summary if audit else (fallback_summary or lead.title[:200]),
        "detected_gaps": merged_gaps,
        "outreach_pitch": audit.outreach_pitch if audit else fallback_pitch,
        "pages_checked": pages_checked,
        "cached": False,
    }

async def regenerate_outreach_pitch(
    lead: Lead,
    radar_config: RadarConfig | None = None,
    *,
    previous_pitch: str | None = None,
) -> str:
    """Regenerate only the outreach pitch from cached dossier context without re-scraping."""
    cached: dict = {}
    if lead.enrichment_json:
        try:
            loaded = json.loads(lead.enrichment_json)
            if isinstance(loaded, dict):
                cached = loaded
        except Exception:
            cached = {}

    summary = str(cached.get("company_summary") or lead.raw_context or lead.title)
    gaps = cached.get("detected_gaps") or []
    gaps_text = "; ".join(str(g) for g in gaps[:4]) if isinstance(gaps, list) and gaps else "N/A"
    offer_text = radar_config.offer if radar_config else "Product videos & creative strategy"
    prev = (previous_pitch or cached.get("outreach_pitch") or "").strip()

    draft = await generate_structured_json(
        prompt=(
            f"Company: {lead.company_name or lead.author or 'Founder'}\n"
            f"Signal ({lead.source}): {lead.title}\n"
            f"Context: {lead.raw_context or 'N/A'}\n"
            f"Website: {lead.website_url or 'Not found'}\n"
            f"Summary: {summary}\n"
            f"Detected Gaps: {gaps_text}\n"
            f"Our Offer: {offer_text}\n"
            f"Previous Pitch (write a distinctly different angle/hook): {prev or 'None'}"
        ),
        schema=PitchDraft,
        system_instruction=(
            "You are a sharp B2B agency strategist. Write a personalized, natural, peer-to-peer "
            "outreach pitch strictly under 55 words tailored to what the company actually builds. "
            "Translate any detected gaps into natural observations and NEVER repeat raw audit labels "
            "like 'No hero product video detected' verbatim. Use a fresh opening hook."
        ),
        use_research_model=True,
    )
    if draft and draft.outreach_pitch.strip():
        return draft.outreach_pitch.strip()

    raw_gap = str(gaps[0]).lower() if isinstance(gaps, list) and gaps else ""
    if "video" in raw_gap:
        gap_hint = "adding a short hero product video to show how it works in seconds"
    elif "changelog" in raw_gap:
        gap_hint = "turning product updates into quick launch clips"
    elif "unreachable" in raw_gap or "unresolved" in raw_gap:
        gap_hint = "sharpening how you showcase the product on launch"
    else:
        gap_hint = "sharpening your product messaging and demo flow"
    target = lead.company_name or lead.title[:45]
    return (
        f"Hi {lead.author or 'there'}, saw {target} on {lead.source} - "
        f"had a quick idea for {gap_hint} if you're open to a 30-second look."
    )