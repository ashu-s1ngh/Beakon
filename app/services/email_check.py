"""Whether an address will take mail, checked before it is sent to: a bounce hurts the sender's reputation more
than almost anything else.

Free checks always run: throwaway-inbox domains are refused, shared inboxes (info@, support@) are flagged. With
EMAIL_VERIFY_API_KEY set, Reoon's "power" check also asks the recipient's mail server whether that inbox exists.
Only the address leaves LeadSense; the key goes to Reoon alone and is never logged."""

from dataclasses import dataclass
import json
import logging

import aiohttp

from app.core.config import settings

logger = logging.getLogger(__name__)

REOON_URL = "https://emailverifier.reoon.com/api/v1/verify"
MAX_RESPONSE_BYTES = 64 * 1024

# Reoon's statuses. Blocked: the email would bounce or harm the sender. The rest may be sent, some with a note.
BLOCKED = frozenset({"invalid", "disabled", "disposable", "spamtrap"})
NOTES = {
    "safe": "The inbox exists.",
    "valid": "The domain takes mail.",
    "role_account": "A shared inbox (info@, support@): it works, but a named person replies more often.",
    "catch_all": "Their server accepts any name, so this inbox can't be confirmed.",
    "inbox_full": "The inbox is full right now; try again in a few days.",
    "unknown": "Their mail server didn't give a clear answer.",
    "invalid": "This inbox doesn't exist: the email would bounce.",
    "disabled": "This inbox has been shut down: the email would bounce.",
    "disposable": "A throwaway inbox that expires.",
    "spamtrap": "A spam trap: sending here marks you as a spammer.",
    "not_checked": "Not checked: add a Reoon key (EMAIL_VERIFY_API_KEY) to confirm the inbox exists.",
}
REOON_STATUSES = frozenset(NOTES) - {"not_checked"}

DISPOSABLE_DOMAINS = frozenset({
    "mailinator.com", "guerrillamail.com", "guerrillamail.net", "sharklasers.com", "10minutemail.com",
    "temp-mail.org", "tempmail.com", "yopmail.com", "trashmail.com", "getnada.com", "dispostable.com",
    "maildrop.cc", "throwawaymail.com", "fakeinbox.com", "mintemail.com", "moakt.com", "emailondeck.com",
})
ROLE_NAMES = frozenset({
    "info", "support", "sales", "hello", "hi", "team", "contact", "admin", "office", "help", "founders",
    "enquiries", "inquiries", "marketing", "press", "media", "partners", "business", "careers", "jobs", "hr",
})


@dataclass(frozen=True)
class EmailVerdict:
    status: str
    by: str  # "reoon" or "basic"

    @property
    def blocked(self) -> bool:
        return self.status in BLOCKED

    @property
    def note(self) -> str:
        return NOTES.get(self.status, NOTES["unknown"])

    @property
    def definite(self) -> bool:
        """Worth remembering: a real answer from the mail server, not a timeout or the free checks alone."""
        return self.by == "reoon" and self.status not in {"unknown", "inbox_full"}


def basic_verdict(address: str) -> EmailVerdict:
    local, _, domain = address.strip().lower().rpartition("@")
    if domain in DISPOSABLE_DOMAINS:
        return EmailVerdict("disposable", "basic")
    if local in ROLE_NAMES:
        return EmailVerdict("role_account", "basic")
    return EmailVerdict("not_checked", "basic")


def verify_enabled() -> bool:
    return bool(settings.EMAIL_VERIFY_API_KEY.get_secret_value().strip())


async def check_email(address: str, timeout_seconds: float = 12.0) -> EmailVerdict:
    """The free checks, then Reoon when a key is set. Never raises: a failed lookup is "unknown"."""
    address = address.strip().lower()
    basic = basic_verdict(address)
    key = settings.EMAIL_VERIFY_API_KEY.get_secret_value().strip()
    if basic.blocked or not key:
        return basic
    try:
        timeout = aiohttp.ClientTimeout(total=timeout_seconds)
        async with aiohttp.ClientSession(timeout=timeout) as session:
            async with session.get(
                REOON_URL, params={"email": address, "key": key, "mode": "power"}, allow_redirects=False
            ) as resp:
                if resp.status != 200:
                    logger.warning("Email check answered HTTP %s", resp.status)
                    return EmailVerdict("unknown", "reoon")
                raw = await resp.content.read(MAX_RESPONSE_BYTES + 1)
        if len(raw) > MAX_RESPONSE_BYTES:
            return EmailVerdict("unknown", "reoon")
        data = json.loads(raw)
    except Exception as exc:  # the request URL holds the key: log the kind of failure only
        logger.warning("Email check failed: %s", type(exc).__name__)
        return EmailVerdict("unknown", "reoon")
    status = str(data.get("status", "")).strip().lower() if isinstance(data, dict) else ""
    return EmailVerdict(status if status in REOON_STATUSES else "unknown", "reoon")
