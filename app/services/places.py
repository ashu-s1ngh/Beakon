"""Is this company American? US law (CAN-SPAM) wants a postal address in every sales email; the owner wants it in
those emails only. Read from what the source said about the place, never guessed from a .com address."""

import re
from urllib.parse import urlsplit

from app.db.models import Lead

US_NAMES = frozenset({"us", "usa", "u.s.", "u.s", "u.s.a.", "u.s.a", "united states", "united states of america", "america"})
# Without the codes that also name a country on its own: DE, ID, IL, IN.
STATES = (
    "AK|AL|AR|AZ|CA|CO|CT|DC|FL|GA|HI|IA|KS|KY|LA|MA|MD|ME|MI|MN|MO|MS|MT|NC|ND|NE|NH|NJ|NM|NV|NY|OH|OK|OR|PA|RI|SC|SD|"
    "TN|TX|UT|VA|VT|WA|WI|WV|WY"
)
# "Austin, TX", "Remote (US)", "New York City | Remote". A country's name in running text ("sells to the US") is no
# address, so US needs a separator before and after it. "Lagos, LA, Nigeria" is not in Louisiana.
US_PLACE_RE = re.compile(
    rf"\b[A-Z][a-z]+,\s(?:{STATES})\b(?!,\s(?!USA|United States)[A-Z])"
    r"|,\s?USA\b"
    r"|(?:[,(|/;]\s*|\b[Rr]emote[\s-]+)(?:USA?|U\.S\.A?\.?|United States(?: of America)?)(?=\s*(?:[),|/;.]|$|\s[A-Z]))"
    r"|\b(?:San Francisco|New York City|NYC|SF Bay Area|Silicon Valley)\b"
)
# A line that is an address typed into the message: short, with a comma and a postcode or a PO box.
POSTCODE_RE = re.compile(r"\b(?:\d{5}(?:-\d{4})?|\d{3} ?\d{3}|P\.?\s?O\.? Box \d+)\b", re.IGNORECASE)
NO_ADDRESS = (
    "This looks like a US company, and US law wants your postal address in the email. Add it under Settings, Signature "
    "and portfolio (a registered PO box counts), then send again. If the company isn't American, set its country first."
)


def has_address(body: str) -> bool:
    lines = [line.strip() for line in (body or "").splitlines() if line.strip()]
    return any("," in line and len(line) <= 200 and "?" not in line and POSTCODE_RE.search(line) for line in lines[-3:])


def is_american(lead: Lead) -> bool | None:
    """True, False, or None when nothing says where the company is."""
    country = lead.country or (lead.added_details or {}).get("country")
    if isinstance(country, str) and country.strip():
        return country.strip().lower() in US_NAMES
    host = ""
    try:
        host = urlsplit(lead.website_url or "").hostname or ""
    except ValueError:
        pass
    if host.endswith(".us") or US_PLACE_RE.search(f"{lead.title or ''} | {lead.raw_context or ''}"):
        return True
    return None
