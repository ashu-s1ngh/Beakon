"""What an outreach pitch may not say: where Beakon found the lead.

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
    r"product\s?hunt", r"reddit", r"subreddit", r"remotive", r"remote\s?ok", r"we\s?work\s?remotely", r"\br/[a-z0-9_]+", r"github", r"techcrunch",
    r"who\s?is\s?hiring", r"job\s?(?:post|posting|listing|ad|opening)s?", r"you(?:'re| are)\s?hiring",
    r"\bhiring\b", r"open\s?roles?",
    r"trademark", r"uspto", r"\bfiling\b", r"\bfiled\b", r"\bsba\b", r"\bloan\b",
    r"\braised?\b", r"\braising\b", r"funding", r"funded", r"seed\s?round", r"pre-seed", r"series\s?[a-d]\b",
    r"investors?", r"\bvc\b", r"\bbatch\b",
    r"scrap(?:e|ed|ing)", r"crawl(?:ed|ing)?", r"our\s?(?:tool|software|system|radar|bot)", r"leadsense", r"beakon",
    r"(?:we|i)\s?(?:audited|analy[sz]ed|researched)", r"your\s?(?:website|site)\s?(?:lacks|is missing|has no)",
)
SOURCE_TERM_RE = re.compile("|".join(f"(?:{t})" for t in _SOURCE_TERMS), re.IGNORECASE)


def reveals_source(text: str | None) -> bool:
    """Whether a pitch gives away where the lead was found."""
    return bool(text) and bool(SOURCE_TERM_RE.search(text))


# What a model adds that the owner never said. Seen live (2026-12-21): with a portfolio link but no work samples, a
# pitch claimed "we recently created a similar breakdown for a developer tooling team, on our site below" (no such
# project, no website) and ended "Best, Team" above the real signature. Sentences claiming past work are dropped
# unless the owner listed work samples; a website, case studies and named clients are never claimed (none is set).
_ALWAYS_UNBACKED = (
    r"\bour\s+(?:web\s?site|site|case\s+stud(?:y|ies)|clients?|customers)\b", r"\bcase\s+stud(?:y|ies)\b",
    r"\bclients?\s+(?:like|such\s+as|include)\b", r"\btrusted\s+by\b",
)
_PAST_WORK = (
    r"\b(?:we|i)(?:'ve|\s+have)?\s+(?:recently\s+|just\s+|already\s+)?(?:made|created|built|produced|shot|"
    r"edited|delivered|worked\s+(?:on|with)|helped)\b",
    r"\b(?:similar|same)\s+(?:\w+\s+){0,3}for\s+(?:a|an|another|other)\b",
)
ALWAYS_UNBACKED_RE = re.compile("|".join(_ALWAYS_UNBACKED), re.IGNORECASE)
PAST_WORK_RE = re.compile("|".join(_PAST_WORK), re.IGNORECASE)
SIGN_OFF_RE = re.compile(
    r"^(?:best|best\s+regards|best\s+wishes|all\s+the\s+best|kind\s+regards|warm\s+regards|warmly|regards|"
    r"cheers|thanks|thank\s+you|many\s+thanks|sincerely|talk\s+soon)[,.!]?$",
    re.IGNORECASE,
)
_SENTENCE_SPLIT_RE = re.compile(r"(?<=[.!?])\s+")


def drop_unbacked_claims(text: str, has_samples: bool) -> str:
    """The text without sentences that claim work, a site or clients the owner never gave."""
    kept_paragraphs = []
    for paragraph in text.split("\n\n"):
        sentences = _SENTENCE_SPLIT_RE.split(paragraph.strip())
        kept = [
            s for s in sentences
            if not ALWAYS_UNBACKED_RE.search(s) and (has_samples or not PAST_WORK_RE.search(s))
        ]
        if any(s.strip() for s in kept):
            kept_paragraphs.append(" ".join(s for s in kept if s.strip()))
    return "\n\n".join(kept_paragraphs)


def strip_sign_off(text: str) -> str:
    """The text without a closing the model wrote ("Best,\nTeam"): the owner's signature is added when sending."""
    lines = text.rstrip().split("\n")
    tail_start = max(0, len(lines) - 5)
    for index in range(len(lines) - 1, tail_start - 1, -1):
        rest = [line.strip() for line in lines[index + 1:] if line.strip()]
        if index > 0 and SIGN_OFF_RE.match(lines[index].strip()) and all(len(line) <= 40 for line in rest):
            return "\n".join(lines[:index]).rstrip()
    return text.rstrip()


# Typography a person does not type in a quick email: models write non-breaking hyphens (U+2011), em dashes and
# curly quotes, and they mark a text as generated. Spam filters also score odd characters in a plain-text mail.
_TYPOGRAPHY = str.maketrans({
    "\u2010": "-", "\u2011": "-", "\u2012": "-", "\u2013": "-", "\u2212": "-",
    "\u2018": "'", "\u2019": "'", "\u201c": '"', "\u201d": '"', "\u00a0": " ", "\u202f": " ", "\u2009": " ",
})
_EM_DASH_RE = re.compile(r"\s*\u2014\s*")


def plain_typing(text: str) -> str:
    """The text with the punctuation a keyboard gives: straight quotes, plain hyphens, commas for em dashes."""
    text = _EM_DASH_RE.sub(", ", text.translate(_TYPOGRAPHY)).replace("\u2026", "...")
    return text.replace(" - ", ", ")


def tidy_pitch(text: str | None, has_samples: bool, *, min_words: int = 30) -> str:
    """The model's pitch, cleaned. Empty when the cleaning left too little of it, so the caller uses the fallback."""
    original = plain_typing((text or "").strip())
    cleaned = strip_sign_off(drop_unbacked_claims(original, has_samples))
    if cleaned == strip_sign_off(original):
        return cleaned
    return cleaned if len(cleaned.split()) >= min_words else ""


PAID_WORK = {
    "needs_film": "video and motion work", "needs_web": "website design and build", "needs_software": "software and automation work",
}


def paid_request_pitch(name: str | None, company: str | None, tags: list[str]) -> tuple[str, str] | None:
    """(email, DM) for someone paying for this work now, when the model's own can't be used: offers that work, in plain
    words, without saying where the need was seen. None when the lead isn't such a request."""
    work = next((text for tag, text in PAID_WORK.items() if tag in tags), None)
    if "paid_request" not in tags or work is None:
        return None
    greeting = (name or "").strip().split(" ")[0] or "there"
    target = (company or "").strip() or "your team"
    return (
        f"Hi {greeting},\n\n"
        f"We're a small studio that takes on {work}, project by project. If {target} could use extra hands for that "
        "right now, we can start quickly and work to your brief.\n\n"
        "Send over one small piece and we'll do a rough version first, for free, so you can judge the work before "
        "agreeing to anything. Would that be useful?",
        f"Hi {greeting}, we're a small studio that takes on {work}, project by project. "
        f"Happy to do a small rough piece for {target} first, for free, if extra hands would help?",
    )


_TEMPLATE_MARKS = (
    "I had a quick idea for", "and had a quick idea for", "We're a small studio that takes on", "we're a small studio that takes on",
)


def is_template_pitch(text: str) -> bool:
    """Whether a message is one of the fallbacks below or above, not one written for the company."""
    return any(mark in text for mark in _TEMPLATE_MARKS)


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
