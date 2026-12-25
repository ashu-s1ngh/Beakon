"""New things that happen to a company already stored: it launches, raises money or starts hiring.

Such a find used to be dropped as a double, or for a job post stored as a second lead. Now it is kept on the lead the
company already has: the score counts it, the reasons name it, and an old lead is back among the open ones. Companies
are told apart by their website only, because many share a name. Contacted leads get the news too: a reason to write
again. Archived ones do not."""

from datetime import datetime, timedelta, timezone

from app.db.models import Lead
from app.schemas.lead import LeadCreate

# The kinds of news: the tags that say so, how many days it counts, and how a reason begins.
KINDS: dict[str, tuple[frozenset[str], int, str]] = {
    "funding": (frozenset({"vc_funding", "funded"}), 90, "Also raised:"),
    "hiring": (frozenset({"hiring"}), 30, "Also hiring:"),
    "launch": (frozenset({"launch"}), 30, "Also launched:"),
}
NEWS_NOTES = tuple(note for _, _, note in KINDS.values())
NEWS_STATUSES = frozenset({"new", "qualified", "contacted", "replied"})
MAX_KEPT = 6
AHEAD = timedelta(days=1)  # a source's clock may run a little ahead of ours


def _kind(tags: list[str] | None) -> str | None:
    return next((kind for kind, (wanted, _, _) in KINDS.items() if wanted & set(tags or [])), None)


def _date(item: dict) -> datetime | None:
    try:
        date = datetime.fromisoformat(str(item.get("at")))
    except ValueError:
        return None
    return date if date.tzinfo else date.replace(tzinfo=timezone.utc)


def recent_news(lead: Lead, now: datetime) -> list[tuple[dict, datetime]]:
    """The lead's news that still counts, newest first, each with its date."""
    dated = [(item, _date(item)) for item in lead.news or [] if isinstance(item, dict) and item.get("kind") in KINDS]
    fresh = [(item, date) for item, date in dated if date and now - date <= timedelta(days=KINDS[item["kind"]][1])]
    return sorted(fresh, key=lambda pair: pair[1], reverse=True)


def news_reasons(lead: Lead, now: datetime) -> list[str]:
    return [f"{KINDS[item['kind']][2]} {item.get('title', '')}"[:120] for item, _ in recent_news(lead, now)][:2]


def add_news(lead: Lead, found: LeadCreate, now: datetime) -> bool:
    """Keep `found` on the lead if it says something new: another kind of news, or the same kind long after the last.
    One launch posted on three sites is one launch."""
    kind = _kind(found.tech_stack)
    url = str(found.url)
    kept = [item for item in lead.news or [] if isinstance(item, dict)]
    if kind is None or lead.status not in NEWS_STATUSES or url == lead.url or any(item.get("url") == url for item in kept):
        return False
    date = found.published_at or now
    window = timedelta(days=KINDS[kind][1])
    if now - date > window or date - now > AHEAD:
        return False
    known = [_date(item) for item in kept if item.get("kind") == kind]
    if KINDS[kind][0] & set(lead.tech_stack or []):
        known.append(lead.published_at or lead.created_at)
    if any(before and date - before <= window for before in known):
        return False
    kept.append({"kind": kind, "source": found.source, "title": found.title[:200], "url": url, "at": date.isoformat()})
    lead.news = kept[-MAX_KEPT:]
    lead.news_at = now
    lead.triage_attempts = min(lead.triage_attempts or 0, 1)  # the AI is asked again, whatever it cost before
    return True
