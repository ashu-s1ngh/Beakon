"""A message in the owner's Discord or Slack when a scan finds a hot lead, so the best ones are seen within minutes.

Only what is already on the lead card goes out (title, source, score, link): no contact details, no keys. One message
per scan, with at most five leads. A failure is logged by its type and never stops a scan."""

import logging
from typing import Iterable

import aiohttp

from app.core.config import settings
from app.db.models import Lead

logger = logging.getLogger(__name__)

MAX_LEADS_PER_ALERT = 5
ALERT_TIMEOUT_SECONDS = 5


def _score(lead: Lead) -> int:
    return int(lead.radar_score or 0)


def _one_line(text: str | None, limit: int) -> str:
    # Chat apps read markdown and mentions: a title can't ping everyone or hide a link.
    clean = " ".join((text or "").split()).replace("@", "@\u200b").replace("`", "'")
    clean = clean.replace("[", "(").replace("]", ")").replace("<", "(").replace(">", ")")
    return clean[:limit]


def hot_leads(leads: Iterable[Lead], min_score: int) -> list[Lead]:
    return sorted((lead for lead in leads if _score(lead) >= min_score), key=_score, reverse=True)


def alert_text(leads: list[Lead]) -> str:
    shown = leads[:MAX_LEADS_PER_ALERT]
    lines = [f"{len(leads)} new hot lead{'s' if len(leads) != 1 else ''} in LeadSense:"]
    for lead in shown:
        link = lead.website_url or lead.url or ""
        lines.append(f"- {_score(lead)}/100 | {_one_line(lead.source, 30)} | {_one_line(lead.title, 120)} | {_one_line(link, 200)}")
    if len(leads) > len(shown):
        lines.append(f"...and {len(leads) - len(shown)} more on the dashboard.")
    return "\n".join(lines)


async def send_hot_lead_alert(leads: Iterable[Lead]) -> bool:
    """Posts one message for the hot leads among `leads`. Returns whether a message was sent."""
    url = settings.ALERT_WEBHOOK_URL.get_secret_value().strip()
    if not url:
        return False
    hot = hot_leads(leads, settings.ALERT_MIN_SCORE)
    if not hot:
        return False
    text = alert_text(hot)
    # Discord reads "content", Slack reads "text"; mentions are switched off for Discord.
    payload = (
        {"text": text}
        if "hooks.slack.com" in url
        else {"content": text, "allowed_mentions": {"parse": []}}
    )
    try:
        timeout = aiohttp.ClientTimeout(total=ALERT_TIMEOUT_SECONDS)
        async with aiohttp.ClientSession(timeout=timeout) as session:
            async with session.post(url, json=payload, allow_redirects=False) as resp:
                if resp.status >= 400:
                    logger.warning("Hot-lead alert refused (%s)", resp.status)
                    return False
        return True
    except Exception as exc:
        logger.warning("Hot-lead alert failed: %s", type(exc).__name__)
        return False
