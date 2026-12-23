import re

from app.core.filters import DEFAULT_NEGATIVE_KEYWORDS, parse_csv_terms

INTENT_PHRASES: tuple[str, ...] = (
    "looking for",
    "need help",
    "recommend",
    "recommendation",
    "feedback",
    "anyone know",
    "alternative to",
    "hiring",
)

JOB_SEEKER_PHRASES: tuple[str, ...] = (
    "looking for a job",
    "looking for work",
    "looking for freelance",
    "freelance gig",
    "open to work",
    "for hire",
    "hire me",
    "seeking a role",
    "my resume",
    "my portfolio",
)

FUNDING_TERMS: tuple[str, ...] = (
    "raised",
    "seed round",
    "pre-seed round",
    "series a",
    "series b",
    "series c",
    "funding",
    "funding round",
)
# Words that mean funding only next to an amount: "raises $4M" is funding, "raises questions" is not.
FUNDING_WITH_AMOUNT_TERMS: tuple[str, ...] = ("raises", "raising", "seed", "pre-seed", "round", "backed")
# Currency signs as escapes, since source files stay ASCII: dollar, euro, pound, rupee.
MONEY_RE = re.compile(r"(?:[$\u20ac\u00a3\u20b9]\s?\d[\d,.]*\s?(?:k|m|mm|b|bn|million|billion|crore|lakh)?\b|\b\d[\d,.]*\s?(?:million|billion|crore)\b)", re.IGNORECASE)


def is_funding_signal(title: str) -> bool:
    """A funding announcement in a title: a plain funding phrase, or a raise/seed word together with an amount."""
    text = (title or "").lower()
    if any(_has_boundary_term(term, text) for term in FUNDING_TERMS):
        return True
    return bool(MONEY_RE.search(text)) and any(_has_boundary_term(term, text) for term in FUNDING_WITH_AMOUNT_TERMS)


def _has_boundary_term(term: str, text: str) -> bool:
    if not term or not text:
        return False
    pattern = rf"(?<![a-z0-9]){re.escape(term.lower())}(?![a-z0-9])"
    return bool(re.search(pattern, text.lower()))


def is_job_seeker_signal(
    title: str,
    raw_context: str | None = None,
    custom_negative_keywords: str | None = None,
) -> bool:
    """Detect job seekers / freelancers or custom negative keywords."""
    combined = f"{title or ''} {raw_context or ''}".lower()
    phrases = list(DEFAULT_NEGATIVE_KEYWORDS) + parse_csv_terms(custom_negative_keywords)
    return any(_has_boundary_term(phrase, combined) for phrase in phrases)


# --- What the agency sells, as a buyer writes it ------------------------------------------------------------------
# Used only on text where someone states a need (a job, a gig, a request). A launch post that says "video" describes
# its own product, so launches are never tagged from these.
PAID_REQUEST_TAG = "paid_request"
SERVICE_PATTERNS: dict[str, re.Pattern[str]] = {
    "film": re.compile(
        r"\b(?:video(?:s|graph\w*)?|film(?:s|ing|maker)?|motion (?:design\w*|graphics?)|animat(?:or|ion)s?|ugc|reels?|"
        r"podcasts?|commercials?|product shoots?|after effects|premiere pro|davinci)\b", re.IGNORECASE),
    "web": re.compile(
        r"\b(?:web ?sites?|landing pages?|web ?(?:design\w*|develop\w*)|webflow|framer|wordpress|shopify|squarespace|"
        r"online store|e-?commerce (?:site|store)|front[- ]?end)\b", re.IGNORECASE),
    "software": re.compile(
        r"\b(?:automations?|automate|crm|dashboards?|internal tools?|zapier|n8n|make\.com|airtable|whatsapp|chat ?bots?|"
        r"mvp|web ?apps?|mobile apps?|scrap(?:er|ing)|api integrations?|ai agents?|full[- ]?stack)\b", re.IGNORECASE),
}


def needed_services(text: str | None) -> list[str]:
    """Tags for what a request asks for: `needs_film`, `needs_web`, `needs_software`, in that order."""
    return [f"needs_{name}" for name, pattern in SERVICE_PATTERNS.items() if pattern.search(text or "")]


def detect_intent_cues(title: str, source: str, tech_stack: list[str]) -> list[str]:
    """Detect buying-intent cues from a lead's title, source, and tags using word boundaries."""
    title_lower = (title or "").lower()
    source_lower = (source or "").lower()
    tags_lower = {t.lower() for t in tech_stack}
    cues: list[str] = []

    if is_job_seeker_signal(title):
        return cues

    if PAID_REQUEST_TAG in tags_lower:
        cues.append("Paid request: someone is hiring for this now")
    cues.extend(f"Needs {name}" for name in SERVICE_PATTERNS if f"needs_{name}" in tags_lower)
    if "product_hunt" in tags_lower or "launch" in tags_lower or "show_hn" in tags_lower or "show hn" in title_lower:
        cues.append("Launch signal")
    if (
        is_funding_signal(title_lower)
        or ("vc_funding" in tags_lower and _has_boundary_term("raises", title_lower))
        or "yc" in tags_lower  # a YC batch on a Launch HN post
    ):
        cues.append("Funding signal")
    if any(tag in tags_lower for tag in ("needs_demo", "no_video", "cadence_drop")):
        cues.append("Demo/content gap")
    if any(tag in tags_lower for tag in ("hiring", "greenhouse")) or "greenhouse" in source_lower:
        cues.append("Hiring/growth signal")

    for phrase in INTENT_PHRASES:
        if _has_boundary_term(phrase, title_lower):
            cues.append(f"Intent phrase: {phrase}")
            break

    return cues


# Words in a lead's title that say what it builds, as the tag the scorer knows. Providers tag a lead mostly with the
# search keyword, so before research an AI-agent startup and a generic SaaS looked the same. Whole words only.
TITLE_TAG_ALIASES: dict[str, tuple[str, ...]] = {
    "agents": ("ai agent", "ai agents", "agentic", "agents", "agent"),
    "ai": ("ai", "llm", "llms", "gpt", "genai", "machine learning"),
    "automation": ("automation", "automations", "automate", "automates", "automating", "workflow", "workflows",
                   "zapier", "n8n", "no-code", "nocode"),
    "mcp": ("mcp",),
    "devtools": ("sdk", "cli", "api", "apis", "developer", "developers", "devtool", "devtools", "ide"),
    "open_source": ("open-source", "open source"),
    "saas": ("saas",),
    "b2b": ("b2b",),
    "video": ("video", "videos", "video editor", "video editing"),
    "ecommerce": ("shopify", "ecommerce", "e-commerce", "online store"),
    "python": ("python",),
    "django": ("django",),
    "fastapi": ("fastapi",),
    "flask": ("flask",),
}
_TITLE_TAG_RES = {
    tag: re.compile("|".join(rf"(?<![a-z0-9]){re.escape(alias)}(?![a-z0-9])" for alias in aliases))
    for tag, aliases in TITLE_TAG_ALIASES.items()
}


def extract_skill_tags(title: str, existing_tags: list[str], max_tags: int = 20) -> list[str]:
    """`existing_tags` with the tags the title names added after them, once each, at most `max_tags` in all."""
    text = (title or "").lower()
    tags = list(existing_tags)  # kept as sent, repeats included: only new tags are added
    for tag, pattern in _TITLE_TAG_RES.items():
        if len(tags) >= max_tags:
            break
        if tag not in tags and pattern.search(text):
            tags.append(tag)
    return tags[:max_tags]


class ProgressionEngine:
    def __init__(self):
        self.my_skills = {
            "python": 5,
            "fastapi": 4,
            "sqlalchemy": 4,
            "pydantic": 4,
            "sqlite": 4,
            "docker": 1,
            "aws lambda": 0,
            "selenium": 2,
            "django": 3,
            "flask": 3,
            "jwt": 3,
            "product_hunt": 5,
            "vc_funding": 5,
            "funded": 5,
            "retainer_fit": 5,
            "needs_demo": 5,
            "show_hn": 4,
            "launch_hn": 5,
            "yc": 5,
            "hn_hiring": 4,
            "hiring": 4,
            "launch": 4,
            "saas": 4,
            "b2b": 4,
            "youtube": 4,
            "reddit": 3,
            # What Monokle sells: film, web and software.
            "agents": 5,
            "automation": 5,
            "ai": 4,
            "mcp": 4,
            "devtools": 4,
            "open_source": 3,
            "video": 3,
            "ecommerce": 3,
            "paid_request": 5,
            "needs_film": 5,
            "needs_web": 5,
            "needs_software": 5,
        }

    def calculate_score(self, lead_tech_stack: list[str]) -> int:
        if not lead_tech_stack:
            return 0

        score_total = sum(self.my_skills.get(tech.lower(), 0) for tech in lead_tech_stack)
        score = (score_total + len(lead_tech_stack) // 2) // len(lead_tech_stack)
        return min(5, max(0, score))

    def max_skill_signal(self, lead_tech_stack: list[str]) -> float:
        """Return normalized 0.0-1.0 skill signal without penalizing custom keywords."""
        if not lead_tech_stack:
            return 0.0
        best = max(self.my_skills.get(tech.lower(), 0) for tech in lead_tech_stack)
        return min(1.0, max(0.0, best / 5.0))