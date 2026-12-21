"""What an outreach pitch may not say: where LeadSense found the lead.

A pitch that opens with "saw your Launch HN post", "congrats on the $4M seed" or "noticed your trademark filing"
reads as surveillance, and it tells the recipient how they were found. The pitch talks about their product and what
we would make for it; the signal stays ours. The rule is given to the model, and the model's answer is checked,
because a model (or text planted in a scraped page) can ignore an instruction."""

import re

SOURCE_PRIVACY_RULE = (
    "Never reveal how this lead was found. Do not name or hint at the platform, feed or record it came from "
    "(Hacker News, Show HN, Launch HN, Product Hunt, Reddit, GitHub, YouTube, a job board or job post, a news "
    "article, a funding announcement, a trademark filing, a loan or any public register). Do not mention funding, "
    "money raised, investors, accelerator batches, hiring or job openings, and do not say you researched, scraped, "
    "audited or analysed them. Talk about their product, their customers and what we would make for them, as a "
    "peer who simply came across their product."
)

# Words that give the source away. Whole words, case-insensitive. Kept narrow: "launch" and "video" are allowed,
# because talking about their launch is the point.
_SOURCE_TERMS = (
    r"hacker\s?news", r"show\s?hn", r"launch\s?hn", r"ask\s?hn", r"\bhn\b", r"y\s?combinator", r"\byc\b",
    r"product\s?hunt", r"reddit", r"subreddit", r"\br/[a-z0-9_]+", r"github", r"techcrunch",
    r"who\s?is\s?hiring", r"job\s?(?:post|posting|listing|ad|opening)s?", r"you(?:'re| are)\s?hiring",
    r"\bhiring\b", r"open\s?roles?",
    r"trademark", r"uspto", r"\bfiling\b", r"\bfiled\b", r"\bsba\b", r"\bloan\b",
    r"\braised?\b", r"\braising\b", r"funding", r"funded", r"seed\s?round", r"pre-seed", r"series\s?[a-d]\b",
    r"investors?", r"\bvc\b", r"\bbatch\b",
    r"scrap(?:e|ed|ing)", r"crawl(?:ed|ing)?", r"our\s?(?:tool|software|system|radar|bot)", r"leadsense",
    r"(?:we|i)\s?(?:audited|analy[sz]ed|researched)", r"your\s?(?:website|site)\s?(?:lacks|is missing|has no)",
)
SOURCE_TERM_RE = re.compile("|".join(f"(?:{t})" for t in _SOURCE_TERMS), re.IGNORECASE)


def reveals_source(text: str | None) -> bool:
    """Whether a pitch gives away where the lead was found."""
    return bool(text) and bool(SOURCE_TERM_RE.search(text))


def safe_fallback_pitch(name: str | None, company: str | None, gap_hint: str) -> str:
    """The email used when the model gives none, or one that breaks the rule: names no source, no signal.
    Written as a real short email (greeting, the idea, why it matters, a soft ask), not a one-liner."""
    greeting = (name or "").strip().split(" ")[0] or "there"
    target = (company or "").strip() or "your product"
    return (
        f"Hi {greeting},\n\n"
        f"I came across {target} and liked what you're building. I had a quick idea for {gap_hint}.\n\n"
        "Most visitors decide in a few seconds whether a product is for them, so a short, clear piece that shows "
        "the product doing its job tends to do more than another paragraph of copy. It also gives you something "
        "you can reuse on your site, in demos and on social.\n\n"
        "Happy to put together a rough example for you first, no strings attached. Would that be useful?"
    )


def safe_fallback_dm(name: str | None, company: str | None, gap_hint: str) -> str:
    """The short direct-message version of the fallback, for LinkedIn or X."""
    greeting = (name or "").strip().split(" ")[0] or "there"
    target = (company or "").strip() or "your product"
    return (
        f"Hi {greeting}, came across {target} and had a quick idea for {gap_hint}. "
        "Happy to mock up a rough example first if that's useful?"
    )
