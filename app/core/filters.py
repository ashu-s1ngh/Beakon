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
})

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