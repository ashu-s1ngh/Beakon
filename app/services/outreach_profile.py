"""The sender's profile: who signs the email, the work shown under it, and how long a pitch should be.

The signature is built here, once, and added by the server at send time, so every email carries the same portfolio
block and the dashboard shows exactly what will be added (it asks the API for the text, it does not rebuild it).
Links are checked when saved (https, public host); they are written as plain text, since emails go out as plain text.
"""

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import OutreachProfile

# Words in the email body the writer aims for, per setting. The signature is not counted.
PITCH_LENGTH_WORDS: dict[str, tuple[int, int]] = {
    "short": (60, 85),
    "standard": (100, 140),
    "detailed": (150, 200),
}
DEFAULT_PITCH_LENGTH = "standard"
DM_MAX_WORDS = 45


async def load_profile(db: AsyncSession) -> OutreachProfile | None:
    return (
        await db.execute(select(OutreachProfile).order_by(OutreachProfile.id.asc()).limit(1))
    ).scalar_one_or_none()


def _samples(profile: OutreachProfile | None) -> list[dict[str, str]]:
    if profile is None or not isinstance(profile.work_samples, list):
        return []
    out = []
    for item in profile.work_samples[:3]:
        if isinstance(item, dict) and isinstance(item.get("title"), str) and isinstance(item.get("url"), str):
            title, url = item["title"].strip(), item["url"].strip()
            if title and url:
                out.append({"title": title, "url": url})
    return out


def build_signature(profile: OutreachProfile | None) -> str:
    """The plain-text block added under every email, or "" when there is nothing to add or it is switched off."""
    if profile is None or not profile.include_in_emails:
        return ""
    blocks: list[str] = []

    name = (profile.sender_name or "").strip()
    title = (profile.sender_title or "").strip()
    if name:
        blocks.append("\n".join(["Best,", name] + ([title] if title else [])))

    work: list[str] = []
    samples = _samples(profile)
    if samples:
        work.append("Some recent work:")
        work.extend(f"- {s['title']}: {s['url']}" for s in samples)
    if (profile.portfolio_url or "").strip():
        work.append(f"Portfolio: {profile.portfolio_url.strip()}")
    if (profile.booking_url or "").strip():
        work.append(f"Book a quick call: {profile.booking_url.strip()}")
    if work:
        blocks.append("\n".join(work))

    if (profile.closing_line or "").strip():
        blocks.append(profile.closing_line.strip())
    return "\n\n".join(blocks)


def has_work_samples(profile: OutreachProfile | None) -> bool:
    return bool(profile and profile.include_in_emails and _samples(profile))


def has_proof(profile: OutreachProfile | None) -> bool:
    return bool(profile and profile.include_in_emails and (_samples(profile) or (profile.portfolio_url or "").strip()))


def pitch_length(profile: OutreachProfile | None) -> str:
    value = getattr(profile, "pitch_length", None)
    return value if value in PITCH_LENGTH_WORDS else DEFAULT_PITCH_LENGTH


def pitch_instructions(profile: OutreachProfile | None) -> str:
    """How to write the email body: length, shape, and the line pointing at the work linked under it."""
    low, high = PITCH_LENGTH_WORDS[pitch_length(profile)]
    signed = bool(profile and profile.include_in_emails and (profile.sender_name or "").strip())
    parts = [
        f"Write the email body in {low} to {high} words, plain text, in three or four short paragraphs separated "
        "by a blank line:",
        "1) a greeting with the person's first name if known (otherwise 'Hi there,'), then one or two specific "
        "sentences about what their product does and who it is for, showing you actually understand it;",
        "2) one concrete idea of what we would make for them, why it fits their product right now, and the result "
        "it would bring (clearer demos, more sign-ups, less time explaining), in plain words, no jargon;",
    ]
    if has_work_samples(profile):
        samples = _samples(profile)
        names = ", ".join(s["title"] for s in samples)
        parts.append(
            "3) one sentence pointing to our recent work, which is linked under the message"
            + (f" (only these exist, do not invent others: {names})" if names else "")
            + "; do not paste links;"
        )
    elif has_proof(profile):
        parts.append(
            "3) one sentence inviting them to see our work on the portfolio linked under the message; do not "
            "describe any particular project, client or result, because none is given here; do not paste links;"
        )
    else:
        parts.append("3) one sentence on how we would approach it, without claiming past clients or results;")
    parts.append(
        "then end with one easy yes-or-no question that offers something small and free first (for example a "
        "short rough sample made for their product), rather than asking for a call."
    )
    parts.append(
        "Write it the way a founder types a quick note to another founder, not like marketing copy: plain words, "
        "contractions, short sentences, varied paragraph lengths, at most one compliment and only if it is specific. "
        "One detail that shows a person really looked at their product. Never use these phrases or anything like "
        "them: 'I came across', 'I hope this finds you well', 'I would love to', 'we would love to', 'brilliant', "
        "'fantastic', 'amazing', 'game-changer', 'seamless', 'elevate', 'take it to the next level', 'in today's', "
        "'I'll keep this brief', 'quick question', 'touch base', 'synergy', 'leverage'. No em dashes, no "
        "exclamation marks, no emoji, no bullet points, no bold."
    )
    parts.append(
        "Never invent past clients, projects, results, numbers or a website: say only what is given here. "
        "Do not write a subject line."
        + (" Do not sign off or write a name: the signature is added automatically." if signed else
           " Do not sign with a name.")
    )
    parts.append(
        f"Also write dm_pitch: the same idea as a direct message of at most {DM_MAX_WORDS} words, one paragraph, "
        "no greeting line on its own."
    )
    return " ".join(parts)


def profile_payload(profile: OutreachProfile | None) -> dict:
    return {
        "sender_name": getattr(profile, "sender_name", "") or "",
        "from_name": getattr(profile, "from_name", "") or "",
        "default_from": getattr(profile, "default_from", "") or "",
        "sender_title": getattr(profile, "sender_title", "") or "",
        "portfolio_url": getattr(profile, "portfolio_url", "") or "",
        "booking_url": getattr(profile, "booking_url", "") or "",
        "work_samples": _samples(profile),
        "closing_line": getattr(profile, "closing_line", "") or "",
        "postal_address": getattr(profile, "postal_address", "") or "",
        "include_in_emails": True if profile is None else bool(profile.include_in_emails),
        "pitch_length": pitch_length(profile),
        "signature": build_signature(profile),
    }
