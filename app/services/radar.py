from datetime import datetime, timezone
import re
from typing import Iterable
from urllib.parse import urlparse

from app.db.models import Lead, RadarConfig
from app.core.filters import is_large_company
from app.services.company_news import NEWS_NOTES, news_reasons, recent_news
from app.services.scorer import PAID_REQUEST_TAG, ProgressionEngine, detect_intent_cues, is_job_seeker_signal

LOCATION_SYNONYMS: dict[str, tuple[str, ...]] = {
    "india": ("india", "indian", "bengaluru", "bangalore", "mumbai", "delhi", "gurgaon", "gurugram", "hyderabad", "pune", "chennai", "noida", ".in"),
    "us": ("united states", "usa", "san francisco", "new york", "austin", "yc"),
    "united states": ("united states", "usa", "san francisco", "new york", "austin"),
    "europe": ("europe", "uk", "london", "berlin", "paris", "amsterdam", "eu"),
}

AGENCY_MODE_PRESETS: dict[str, dict] = {
    "video_creative": {
        "label": "Video & Creative Agency",
        "industry": "B2B SaaS, AI tools, Developer tools",
        "company_size": "2-50 employees",
        "offer": "Product videos, launch trailers & creative strategy",
        "target_location": "United States, Europe, India",
        "enabled_sources": ["product_hunt", "vc_funding", "show_hn", "reddit", "youtube"],
        "weight_gap": 40,
        "weight_recency": 30,
        "weight_fit": 20,
        "weight_contact": 10,
    },
    "ai_software": {
        "label": "AI & Software Agency",
        "industry": "AI agents, SaaS, Fintech, Healthcare, E-commerce",
        "company_size": "5-200 employees",
        "offer": "Custom AI agents, LLM automation & full-stack software",
        "target_location": "United States, Europe, India",
        "enabled_sources": ["show_hn", "hn_freelance", "vc_funding", "reddit", "product_hunt", "yc_directory"],
        "weight_gap": 35,
        "weight_recency": 25,
        "weight_fit": 25,
        "weight_contact": 15,
    },
    "full_service": {
        "label": "Film, Web & Software Studio",
        "industry": "SaaS, AI tools, Developer tools, E-commerce, Consumer apps",
        "company_size": "2-50 employees",
        "offer": "Launch and ad films, websites and stores, internal tools and automations",
        "target_location": "United States, Europe, India",
        "enabled_sources": [
            "creative_jobs", "hn_freelance", "reddit", "yc_directory", "launch_hn", "vc_funding", "product_hunt",
            "show_hn", "github_launches", "hn_hiring",
        ],
        "weight_gap": 35,
        "weight_recency": 25,
        "weight_fit": 20,
        "weight_contact": 20,
    },
}

SAFE_KEYWORD_RE = re.compile(r"^[A-Za-z0-9.][A-Za-z0-9 +.#-]{0,49}$")
OFFER_STOPWORDS = frozenset({"and", "for", "the", "with", "from", "your", "our", "into", "strategy"})


# Posts rarely use the words of the industry setting: "AI tools" is written "LLM gateway" or "agents", "developer
# tools" is written "SDK" or "open-source". A term also matches when a post uses one of the words its own words
# stand for. Whole words only, as always.
INDUSTRY_WORD_SYNONYMS: dict[str, tuple[str, ...]] = {
    "ai": ("ai", "llm", "llms", "agent", "agents", "agentic", "gpt", "genai", "machine learning", "ml model", "rag"),
    "saas": ("saas", "b2b", "software", "api"),
    "devtools": ("devtools", "developer tools", "developer tool", "sdk", "api", "cli", "open-source", "open source"),
    "developer": ("developer", "developers", "devtools", "sdk", "api", "cli", "open-source", "open source"),
    "fintech": ("fintech", "payments", "banking", "invoicing", "invoices"),
    "ecommerce": ("ecommerce", "e-commerce", "shopify", "d2c", "dtc", "online store"),
}


def industry_variants(term: str) -> list[str]:
    """The term itself, then what each of its words stands for."""
    variants = [term]
    for word in re.findall(r"[a-z0-9-]+", term):
        variants.extend(INDUSTRY_WORD_SYNONYMS.get(word, ()))
    return list(dict.fromkeys(variants))


def _split_terms(raw: str) -> list[str]:
    return [part.strip().lower() for part in re.split(r"[,;/&]+", raw or "") if part.strip()]


def _extract_offer_terms(offer: str) -> list[str]:
    words = re.findall(r"[a-z0-9]{3,}", (offer or "").lower())
    return [word for word in words if word not in OFFER_STOPWORDS]


def _term_matches(term: str, haystack: str) -> bool:
    if not term or not haystack:
        return False
    if term.startswith("."):
        return bool(re.search(rf"{re.escape(term)}(?![a-z0-9])", haystack))
    pattern = rf"(?<![a-z0-9]){re.escape(term)}(?![a-z0-9])"
    return bool(re.search(pattern, haystack))


def build_radar_search_keywords(config: RadarConfig | None, max_keywords: int = 3) -> list[str]:
    """Build up to `max_keywords` safe search keywords from the saved Radar ICP (industry first)."""
    if config is None:
        return ["saas"]

    expanded = [str(k).strip().lower() for k in (getattr(config, "expanded_keywords", None) or []) if isinstance(k, str)]
    candidates = expanded + _split_terms(config.industry)
    keywords: list[str] = []
    for candidate in candidates:
        if SAFE_KEYWORD_RE.fullmatch(candidate) and candidate not in keywords:
            keywords.append(candidate)
        if len(keywords) >= max_keywords:
            break

    return keywords or ["saas"]


# --- Which searches a scan makes ----------------------------------------------------------------------------------

# Products of every kind Monokle can film, build a site for or automate. The same three words every hour kept finding
# the same posts; one of these is added to each round, in turn.
VARIETY_KEYWORDS: tuple[str, ...] = (
    "app", "startup", "marketplace", "ecommerce", "shopify", "mobile app", "platform", "fintech", "health",
    "education", "crm", "travel", "food", "hardware", "game", "music", "real estate", "analytics", "no-code", "agency",
)
HIRING_KEYWORDS: tuple[str, ...] = ("marketing", "video", "design", "growth", "content", "website", "automation")
# These read one list, whatever the keyword: asking once is enough.
ONE_LIST_SOURCES: frozenset[str] = frozenset({
    "product_hunt", "vc_funding", "rss", "yc_directory", "github_launches", "creative_jobs", "hn_freelance", "reddit",
})


def search_plan(source: str, keywords: list[str], *, turn: int = 0) -> list[str]:
    """The searches one scan of `source` makes for the saved ideal customer. `turn` counts up from scan to scan, so
    the words that vary come round in order; the customer's own first words are always asked."""
    if source in ONE_LIST_SOURCES:
        return [",".join(keywords)]
    if source == "launch_hn":
        return ["all"]  # a few launches a week: every one is worth seeing, and a keyword hid most of them
    if source == "hn_hiring":
        return [HIRING_KEYWORDS[(turn * 2 + i) % len(HIRING_KEYWORDS)] for i in range(2)] + keywords[:1]
    if source == "show_hn":
        extra = [k for k in VARIETY_KEYWORDS if k not in keywords]
        return keywords[:3] + [extra[turn % len(extra)]]
    if source == "github":
        return keywords
    return keywords[:1]


def build_radar_search_keyword(config: RadarConfig | None) -> str:
    """Pick a safe primary search keyword from the saved Radar ICP."""
    return build_radar_search_keywords(config, max_keywords=1)[0]


def icp_text(lead: Lead) -> str:
    """What the lead itself says, for matching the ICP: its title, its text, the company's name and the host of
    its website. Left out on purpose: `tech_stack`, which holds the search keyword and each provider's fixed tags
    (Reddit tags every post `b2b` and `saas`), so it matched the industry for every lead; `url`, whose path carries
    the subreddit name (`/r/SaaS/`); and `author`, a handle that says nothing about the company."""
    website_host = (urlparse(lead.website_url).hostname or "") if lead.website_url else ""
    return " ".join([
        lead.title or "",
        lead.raw_context or "",
        lead.company_name or "",
        website_host,
    ]).lower()


def _recency_subscore(
    published_at: datetime | None, now: datetime, *, lasting: bool = False
) -> tuple[float, str | None]:
    """How fresh the signal is by the date its source gave it. With no date it is unknown: scored below a week-old
    signal, so a lead cannot look fresh just because its source left the date out.

    A `lasting` signal (new funding) fades over a quarter, not a month: a company that raised six weeks ago is still
    spending on launches, hires and content, where a six-week-old post asking for help has long been answered."""
    if published_at is None:
        return 0.4, None
    ts = published_at if published_at.tzinfo is not None else published_at.replace(tzinfo=timezone.utc)
    age_hours = max(0.0, (now - ts).total_seconds() / 3600.0)
    if lasting and age_hours > 48:
        if age_hours <= 168:
            return 0.9, "Recent signal (<=7d)"
        if age_hours <= 720:
            return 0.7, "Funded within 30d"
        if age_hours <= 2160:
            return 0.45, "Funded within 90d"
    if age_hours <= 48:
        return 1.0, "Fresh signal (<=48h)"
    if age_hours <= 168:
        return 0.6, "Recent signal (<=7d)"
    if age_hours <= 720:
        return 0.2, None
    return 0.05, "Old signal (>30d)"


def _contact_subscore(lead: Lead) -> tuple[float, str | None]:
    if lead.contact_email and lead.mx_verified:
        return 1.0, "Verified contact email (MX)"
    if lead.contact_email:
        return 0.7, "Public contact email found"
    if lead.website_url:
        return 0.5, "Website known"  # research can find people and an address there
    author = (lead.author or "").strip()
    if author and author.lower() not in {"unknown", "unknown author"}:
        return 0.3, "Author handle available"
    return 0.1, None


# How every line starts that `calculate_radar_score` writes.
SCORER_NOTES = (
    "Radar score:", "Filtered:", "Paid request:", "Needs film", "Needs web", "Needs software", "Launch signal", "Funding signal",
    "Demo/content gap", "Hiring/growth signal", "Intent phrase:", "Fresh signal", "Recent signal", "Funded within", "Old signal",
    "Industry match:", "Location match:", "Offer match:", "Verified contact email", "Public contact email", "Website known",
    "Author handle available", *NEWS_NOTES,
)


def calculate_radar_score(
    lead: Lead,
    config: RadarConfig,
    engine: ProgressionEngine,
    *,
    now: datetime | None = None,
) -> tuple[int, list[str]]:
    """Compute a 0-100 weighted Radar score and human-readable rationale for one lead."""
    current_time = now or datetime.now(timezone.utc)
    loc_terms = _split_terms(config.target_location)
    ind_terms = _split_terms(config.industry)
    offer_terms = _extract_offer_terms(config.offer)

    expanded_loc: list[str] = []
    for term in loc_terms:
        expanded_loc.extend(LOCATION_SYNONYMS.get(term, (term,)))

    haystack = icp_text(lead)

    reasons: list[str] = []

    job_seeker = is_job_seeker_signal(lead.title or "", lead.raw_context, getattr(config, "negative_keywords", None))
    if job_seeker:
        reasons.append("Filtered: job seeker / non-buyer")

    cues = detect_intent_cues(lead.title or "", lead.source or "", list(lead.tech_stack or []))
    skill_signal = engine.max_skill_signal(list(lead.tech_stack or []))
    paid_request = PAID_REQUEST_TAG in (lead.tech_stack or []) and not job_seeker
    if paid_request:
        gap_score = 1.0
        reasons.extend(cues[:3])
    elif cues:
        gap_score = min(1.0, 0.4 + 0.25 * len(cues))
        reasons.extend(cues[:3])
    elif skill_signal > 0:
        gap_score = 0.5 * skill_signal
    else:
        gap_score = 0.15

    # What happened since the lead was stored counts like a signal of its own, and its date is the newer one.
    news = recent_news(lead, current_time)
    if news and not job_seeker:
        gap_score = min(1.0, max(gap_score, 0.4) + 0.25 * len({item["kind"] for item, _ in news}))
        reasons.extend(news_reasons(lead, current_time))
    signal_dates = [date for date in (lead.published_at, *(date for _, date in news)) if date]

    # The signal's own date. `created_at` is when Beakon stored it, which made every new lead "fresh".
    recency_score, recency_reason = _recency_subscore(
        max(signal_dates, default=None), current_time,
        lasting="Funding signal" in cues or any(item["kind"] == "funding" for item, _ in news),
    )
    if recency_reason:
        reasons.append(recency_reason)

    fit_score = 0.0
    matched_ind = [t for t in ind_terms if any(_term_matches(v, haystack) for v in industry_variants(t))]
    if matched_ind:
        fit_score += 0.5
        reasons.append(f"Industry match: {matched_ind[0]}")

    matched_loc = [t for t in expanded_loc if _term_matches(t, haystack)]
    if matched_loc:
        fit_score += 0.35
        reasons.append(f"Location match: {matched_loc[0]}")

    matched_offer = [t for t in offer_terms if _term_matches(t, haystack)]
    if matched_offer:
        fit_score += 0.25
        reasons.append(f"Offer match: {matched_offer[0]}")
    if paid_request:
        fit_score = max(fit_score, 0.8)  # they are asking for the work itself, whatever their industry
    fit_score = min(1.0, fit_score)

    large = is_large_company(lead.website_url)
    if large:
        reasons.append("Filtered: large company")

    contact_score, contact_reason = _contact_subscore(lead)
    if contact_reason:
        reasons.append(contact_reason)

    w_gap = max(0, min(100, config.weight_gap))
    w_rec = max(0, min(100, config.weight_recency))
    w_fit = max(0, min(100, config.weight_fit))
    w_con = max(0, min(100, config.weight_contact))
    total_weight = w_gap + w_rec + w_fit + w_con

    if total_weight == 0:
        weighted = 0.25 * (gap_score + recency_score + fit_score + contact_score)
    else:
        weighted = (
            w_gap * gap_score
            + w_rec * recency_score
            + w_fit * fit_score
            + w_con * contact_score
        ) / total_weight

    score_100 = min(100, max(0, round(weighted * 100)))

    if job_seeker or large:
        score_100 = min(score_100, 20)
    elif fit_score == 0.0:
        score_100 = min(score_100, 35)

    reasons.insert(0, f"Radar score: {score_100}/100")

    # What this function said last time is said anew above, or no longer true: a lead read "Fresh" and "Recent" at once.
    existing = [r for r in (lead.score_rationale or []) if not r.startswith(SCORER_NOTES)]
    combined = [item[:120] for item in dict.fromkeys(reasons + existing)]
    return score_100, combined[:8]


def apply_radar_scoring(
    leads: Iterable[Lead],
    config: RadarConfig,
    engine: ProgressionEngine | None = None,
    *,
    now: datetime | None = None,
) -> None:
    """Mutate `comfort_score` (1-5), `confidence_tier`, and `score_rationale` on each lead."""
    scoring_engine = engine or ProgressionEngine()
    for lead in leads:
        score_100, rationale = calculate_radar_score(lead, config, scoring_engine, now=now)
        set_lead_score(lead, score_100, rationale)


AI_NOTE_PREFIXES = ("AI fit:", "AI triage:")
# How a "not a buyer" verdict is written down; research reads it back. A paid request gets the second wording.
LOW_INTENT_NOTES = ("AI triage: low buyer intent", "AI triage: paid work, check the fit")
PAID_REQUEST_CAP = 70


def blend_with_ai(
    base_100: int, *, buyer: bool | None, ai_score: int | None, icp_fit: int | None, paid_request: bool = False
) -> int:
    """The final 0-100 score from the rule-based score and AI triage, the one formula triage and research share.
    `buyer` False (triage said low buyer intent) caps the score; True with both AI numbers blends them in;
    None (not triaged) keeps the rule-based score."""
    if buyer is False and paid_request:
        # Someone paying for this work now is not a cold lead, even when the AI reads the post as a job ad.
        return min(PAID_REQUEST_CAP, base_100)
    if buyer is False:
        return min(25, max(5, int(base_100 * 0.35)))
    if buyer and ai_score is not None and icp_fit is not None:
        blended = round(0.65 * ai_score + 0.35 * base_100)
        return max(0, min(100, blended + (icp_fit - 5) * 2))
    return base_100


def set_lead_score(lead: Lead, score_100: int, rationale: list[str], ai_note: str | None = None) -> None:
    """Store a final score: `radar_score` keeps the 0-100 value itself, `comfort_score` (1-5) and
    `confidence_tier` are derived from it, and the rationale leads with the score and then the AI's note."""
    score_100 = max(0, min(100, int(score_100)))
    lead.radar_score = score_100
    lead.comfort_score = max(1, min(5, round(score_100 / 20)))
    lead.confidence_tier = "high_fit" if score_100 >= 75 else ("medium_fit" if score_100 >= 45 else "low_fit")
    notes = [ai_note[:120]] if ai_note else [r for r in rationale if r.startswith(AI_NOTE_PREFIXES)]
    rest = [r for r in rationale if not r.startswith("Radar score:") and not r.startswith(AI_NOTE_PREFIXES)]
    lead.score_rationale = [f"Radar score: {score_100}/100", *notes, *rest][:8]


def rescore_lead(lead: Lead, config: RadarConfig, engine: ProgressionEngine, prior_rationale: list[str] | None = None) -> None:
    """Score a lead again and keep the AI's verdict on it, if it has one. `prior_rationale` is where that verdict is
    read: a caller that has just rewritten the lead's own list passes the old one."""
    prior = list(lead.score_rationale or []) if prior_rationale is None else prior_rationale
    ai_note = next((r for r in prior if r.startswith(AI_NOTE_PREFIXES)), None)
    base_100, rationale = calculate_radar_score(lead, config, engine)
    if any(r.startswith(LOW_INTENT_NOTES) for r in prior):
        buyer: bool | None = False
    elif lead.ai_score is not None and lead.icp_fit is not None:
        buyer = True
    else:
        buyer = None
    final_100 = blend_with_ai(base_100, buyer=buyer, ai_score=lead.ai_score, icp_fit=lead.icp_fit,
                              paid_request=PAID_REQUEST_TAG in (lead.tech_stack or []))
    set_lead_score(lead, final_100, rationale, ai_note)
