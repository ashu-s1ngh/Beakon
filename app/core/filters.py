"""Shared domain, email, and negative-keyword filters used across providers, scoring, and enrichment."""

import re

DEFAULT_EXCLUDED_DOMAINS: frozenset[str] = frozenset({
    "news.ycombinator.com",
    "reddit.com",
    "www.reddit.com",
    "old.reddit.com",
    "redd.it",
    "i.redd.it",
    "v.redd.it",
    "github.com",
    "www.github.com",
    "producthunt.com",
    "www.producthunt.com",
    "ph-files.imgix.net",
    "techcrunch.com",
    "www.techcrunch.com",
    "ycombinator.com",
    "www.ycombinator.com",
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
    "vimeo.com",
    "loom.com",
    "www.loom.com",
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
    "gravatar.com",
    "secure.gravatar.com",
    "wp.com",
    "arxiv.org",
    "www.arxiv.org",
    "biorxiv.org",
    "medrxiv.org",
    "huggingface.co",
    "pypi.org",
    "npmjs.com",
    "www.npmjs.com",
    "crates.io",
    "docs.google.com",
    "drive.google.com",
    "notion.site",
    "notion.so",
    "figma.com",
    "www.figma.com",
    # Stores, code hosts, job boards and shared pages: a link there is never the company's own site.
    "github.io",
    "gitlab.com",
    "apps.apple.com",
    "play.google.com",
    "claude.ai",
    "chatgpt.com",
    "discord.gg",
    "discord.com",
    "t.me",
    "wa.me",
    "bsky.app",
    "threads.net",
    "tiktok.com",
    "calendly.com",
    "cal.com",
    "forms.gle",
    "linktr.ee",
    "imgur.com",
    "dev.to",
    "ashbyhq.com",
    "greenhouse.io",
    "lever.co",
    "workable.com",
    "remotive.com",
    "remoteok.com",
    "weworkremotely.com",
    "crunchbase.com",
    "teamtailor.com",
    "indeed.com",
    "amazon.com",
    "wikipedia.org",
    # News sites the funding source reads: the article's address is not the company's.
    "entrackr.com",
    "inc42.com",
    "eu-startups.com",
    "yourstory.com",
    "sifted.eu",
    "tech.eu",
    "venturebeat.com",
    "archive.org",
})


def is_excluded_host(host: str | None, excluded: frozenset[str] = DEFAULT_EXCLUDED_DOMAINS) -> bool:
    """Whether a host, or any domain it sits under, is on the list: `docs.github.com` is GitHub's, not a startup's."""
    parts = (host or "").strip().lower().rstrip(".").split(".")
    return any(".".join(parts[i:]) in excluded for i in range(len(parts) - 1))


# Companies with their own studios and procurement: their launches fill the feeds, and a two-person studio's cold
# email never reaches a buyer there. Matched on the site's domain or Product Hunt's product slug, not on a word in a title.
LARGE_COMPANIES: frozenset[str] = frozenset({
    "openai", "anthropic", "claude", "google", "gemini", "meta", "meta-ai", "facebook", "microsoft", "apple", "amazon",
    "aws", "nvidia", "shopify", "adobe", "figma", "notion", "slack", "zoom", "canva", "spotify", "netflix", "tiktok",
    "bytedance", "samsung", "salesforce", "hubspot", "atlassian", "stripe", "cloudflare", "datadog", "datadoghq",
    "github", "gitlab", "vercel", "perplexity", "perplexity-ai", "elevenlabs", "deepseek", "mistral", "oracle", "ibm",
    "intel", "cisco", "uber", "airbnb", "linkedin", "youtube", "x", "xai", "insta-360", "insta360", "dropbox", "paypal",
    "pinterest", "okx", "bybit", "binance", "coinbase", "discord", "pendo", "crowdstrike", "okta", "zoominfo", "affirm",
})


def is_large_company(website_url: str | None = None, slug: str | None = None) -> bool:
    if slug and re.sub(r"-\d+$", "", slug.strip().lower()) in LARGE_COMPANIES:
        return True
    host = re.sub(r"^https?://", "", (website_url or "").strip().lower()).split("/")[0].split("?")[0].split(":")[0]
    labels = host.split(".")
    return len(labels) >= 2 and labels[-2] in LARGE_COMPANIES and labels[-1] in {"com", "ai", "io", "dev", "net", "so"}


_SECTION_LABELS = frozenset({"www", "careers", "jobs", "docs", "blog", "app", "console", "research", "help", "status", "go"})


def main_host(host: str | None) -> str:
    """The company's own front door: `careers.acme.io` and `docs.acme.io` are parts of `acme.io`."""
    labels = (host or "").strip().lower().rstrip(".").split(".")
    while len(labels) > 2 and labels[0] in _SECTION_LABELS and not (len(labels) == 3 and len(labels[1]) <= 3 and len(labels[2]) == 2):
        labels = labels[1:]
    return ".".join(labels)


def site_key(website_url: str | None) -> str | None:
    """The site a lead belongs to, for telling two posts by one company apart from two companies."""
    host = re.sub(r"^https?://", "", (website_url or "").strip().lower()).split("/")[0].split("?")[0].split(":")[0]
    host = main_host(host)
    return host if "." in host and not is_excluded_host(host) else None


_SHARED_ENDINGS = frozenset({"co", "com", "org", "net", "ac", "gov", "edu", "gob", "ne", "or", "in"})


def company_domain(website_url: str | None) -> str | None:
    """`site_key`, also right for short names: that one keeps the front of `www.foo.ai`, taking `foo.ai` for an ending
    like `co.uk`. The scans still use `site_key` as it is; this is for leads people add."""
    labels = (site_key(website_url) or "").split(".")
    if len(labels) == 3 and labels[0] in _SECTION_LABELS and labels[1] not in _SHARED_ENDINGS:
        labels = labels[1:]
    host = ".".join(labels)
    return host if host and not is_excluded_host(host) else None


_SITE_AFFIXES = ("get", "try", "use", "join", "hey", "with", "hello", "app", "hq", "labs", "ai", "io")


def host_matches_company(host: str | None, company: str | None) -> bool:
    """Whether a site found by a web search plausibly belongs to `company`: its domain has to spell the name (or the
    name's first word). A search for "Bicycle" once gave trekbikes.com, and the pitch would have gone to Trek."""
    words = re.findall(r"[a-z0-9]+", (company or "").lower())
    labels = (host or "").lower().removeprefix("www.").split(".")
    if not words or len(labels) < 2:
        return False
    names = {"".join(words)}
    if len(words[0]) >= 4:
        names.add(words[0])
    label = re.sub(r"[^a-z0-9]", "", labels[-2])
    whole = re.sub(r"[^a-z0-9]", "", "".join(labels[-2:]))
    forms = {label, whole}
    for affix in _SITE_AFFIXES:
        forms |= {label.removeprefix(affix), label.removesuffix(affix)}
    return bool(names & {f for f in forms if len(f) >= 2})

DEFAULT_NEGATIVE_KEYWORDS: tuple[str, ...] = (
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

IGNORED_EMAIL_DOMAINS: frozenset[str] = frozenset({
    "example.com",
    "example.org",
    "sentry.io",
    "wixpress.com",
    "schema.org",
    "w3.org",
})

# Sample addresses sites print in mock-ups and docs ("jane@acme.io", "user@company.com"): never a real contact.
PLACEHOLDER_EMAIL_DOMAINS: frozenset[str] = frozenset({
    "example.com", "example.org", "example.net", "company.com", "domain.com", "email.com", "test.com",
    "yourcompany.com", "yourdomain.com", "yoursite.com", "mycompany.com", "mydomain.com", "website.com",
})
PLACEHOLDER_DOMAIN_LABELS: frozenset[str] = frozenset({"acme", "example", "yourcompany", "yourdomain", "foo", "bar"})
PLACEHOLDER_SUFFIXES: tuple[str, ...] = (".example", ".test", ".invalid", ".localhost")
PLACEHOLDER_LOCAL_PARTS: frozenset[str] = frozenset({
    "user", "name", "you", "your", "yourname", "your.name", "firstname", "first.last", "firstname.lastname",
    "john.doe", "jane.doe", "johndoe", "janedoe", "john", "jane", "test", "email", "username",
})


def is_placeholder_email(address: str) -> bool:
    local, _, domain = (address or "").strip().lower().rpartition("@")
    if not local or not domain:
        return True
    if domain in PLACEHOLDER_EMAIL_DOMAINS or domain.endswith(PLACEHOLDER_SUFFIXES):
        return True
    if domain.split(".")[0] in PLACEHOLDER_DOMAIN_LABELS:
        return True
    return local in PLACEHOLDER_LOCAL_PARTS


IGNORED_EMAIL_PREFIXES: tuple[str, ...] = (
    "noreply@",
    "no-reply@",
    "donotreply@",
    "mailer-daemon@",
    "support@wix",
)

LOW_PRIORITY_EMAIL_PREFIXES: tuple[str, ...] = (
    "support@",
    "help@",
    "info@",
    "billing@",
    "legal@",
    "privacy@",
    "admin@",
    "abuse@",
    "security@",
    "press@",
    "jobs@",
    "careers@",
    "hr@",
    "office@",
)

LEADERSHIP_EMAIL_PREFIXES: tuple[str, ...] = (
    "founder",
    "ceo",
    "cto",
    "coo",
    "growth",
    "sales",
    "partnerships",
)

GENERAL_EMAIL_PREFIXES: tuple[str, ...] = (
    "hello",
    "hi",
    "contact",
    "team",
)

ASSET_EXTENSIONS: tuple[str, ...] = (
    ".png",
    ".jpg",
    ".jpeg",
    ".gif",
    ".svg",
    ".webp",
    ".css",
    ".js",
    ".xml",
    ".rss",
)


def parse_csv_terms(raw: str | None) -> list[str]:
    """Parse comma-separated user filter terms into clean lowercase entries."""
    if not raw:
        return []
    return [part.strip().lower() for part in re.split(r"[,;\n]+", raw) if part.strip()]


def build_excluded_domains(custom_raw: str | None = None) -> frozenset[str]:
    extras = {d.removeprefix("https://").removeprefix("http://").strip("/") for d in parse_csv_terms(custom_raw)}
    return DEFAULT_EXCLUDED_DOMAINS | {d for d in extras if d}