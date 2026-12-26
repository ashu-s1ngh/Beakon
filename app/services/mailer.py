import asyncio
import base64
from dataclasses import dataclass, replace
from email.message import EmailMessage
from email.utils import formataddr, make_msgid
import re
import smtplib
import ssl

import aiohttp

from app.core.config import settings


class MailerConfigError(ValueError):
    """Raised when no outbound email provider or sender address is configured."""


class MailerSendError(RuntimeError):
    """Raised when the configured email provider rejects or fails to deliver a message."""


@dataclass(frozen=True)
class SendResult:
    provider: str
    message_id: str | None = None
    # The Message-ID header we set, and Gmail's thread id: what a follow-up needs to land in the same thread.
    rfc_message_id: str | None = None
    thread_id: str | None = None
    from_email: str | None = None


@dataclass(frozen=True)
class ThreadRef:
    """The first email of a conversation, for a follow-up sent as a reply to it."""
    rfc_message_id: str | None = None
    thread_id: str | None = None


# Stored ids go back into headers and API calls, so only their plain shapes are used.
RFC_MESSAGE_ID_RE = re.compile(r"^<[^<>\s]{3,250}>$")
GMAIL_THREAD_ID_RE = re.compile(r"^[0-9a-f]{6,32}$")


def _clean_thread(ref: ThreadRef | None) -> ThreadRef | None:
    if ref is None:
        return None
    rfc = ref.rfc_message_id if ref.rfc_message_id and RFC_MESSAGE_ID_RE.match(ref.rfc_message_id) else None
    thread = ref.thread_id if ref.thread_id and GMAIL_THREAD_ID_RE.match(ref.thread_id) else None
    return ThreadRef(rfc, thread) if (rfc or thread) else None


DEFAULT_UNSUBSCRIBE_TEXT = "Reply 'unsubscribe' if you'd prefer not to hear from me."


def _append_unsubscribe_footer(body: str, postal_address: str = "") -> str:
    clean_body = (body or "").strip()
    postal_address = postal_address.strip()
    if postal_address in clean_body:
        postal_address = ""
    footer = (settings.OUTREACH_UNSUBSCRIBE_TEXT or DEFAULT_UNSUBSCRIBE_TEXT).strip()
    if footer.lower() in clean_body.lower():
        footer = ""
    lines = "\n".join(line for line in (footer, postal_address) if line)
    return f"{clean_body}\n\n--\n{lines}" if lines else clean_body


def _append_signature(body: str, signature: str) -> str:
    """The sender's block (name, work, links) under the message, once: not again if the user pasted it in."""
    clean_body = (body or "").strip()
    block = (signature or "").strip()
    if not block or block in clean_body:
        return clean_body
    return f"{clean_body}\n\n{block}"


GMAIL_TOKEN_URL = "https://oauth2.googleapis.com/token"
GMAIL_SEND_URL = "https://gmail.googleapis.com/gmail/v1/users/me/messages/send"


def _clean_name(name: str) -> str:
    # One line, no control characters: a name goes into a header.
    return " ".join("".join(ch for ch in (name or "") if ch.isprintable()).split())[:80]


def _build_from_header(from_email: str, from_name: str = "") -> str:
    if not from_email or "@" not in from_email:
        raise MailerConfigError("A valid sender email must be configured before sending.")
    name = _clean_name(from_name) or _clean_name(settings.OUTREACH_FROM_NAME)
    # formataddr quotes a name with commas or quotes, so it can't become a second address.
    return formataddr((name, from_email)) if name else from_email


def _build_message(
    *, to_email: str, subject: str, body: str, from_header: str, domain: str, reply_to: ThreadRef | None = None
) -> EmailMessage:
    msg = EmailMessage()
    msg["From"] = from_header
    msg["To"] = to_email
    msg["Subject"] = subject
    msg["Message-ID"] = make_msgid(domain=domain or None)
    if reply_to and reply_to.rfc_message_id:
        # What mail apps use to show a follow-up under the first email.
        msg["In-Reply-To"] = reply_to.rfc_message_id
        msg["References"] = reply_to.rfc_message_id
    if settings.OUTREACH_REPLY_TO.strip():
        msg["Reply-To"] = settings.OUTREACH_REPLY_TO.strip()
    msg.set_content(body)
    return msg


def gmail_configured() -> bool:
    return all((
        settings.GMAIL_CLIENT_ID.strip(),
        settings.GMAIL_CLIENT_SECRET.get_secret_value(),
        settings.GMAIL_REFRESH_TOKEN.get_secret_value(),
        "@" in settings.GMAIL_SENDER,
    ))


def gmail_senders() -> list[str]:
    """The Gmail account's own address first, then its "Send mail as" addresses, each once."""
    if not gmail_configured():
        return []
    own = settings.GMAIL_SENDER.strip().lower()
    extra = [a for a in settings.GMAIL_SEND_AS.split(",") if a]
    return list(dict.fromkeys([own, *extra]))


async def _send_via_gmail(
    *, to_email: str, subject: str, body: str, from_header: str, reply_to: ThreadRef | None = None,
    from_email: str = "",
) -> SendResult:
    """Two HTTPS calls to Google: a short-lived access token from the refresh token, then the message itself.
    Neither the tokens nor Google's own error text are put in what is raised or logged: only the status."""
    sender = from_email or settings.GMAIL_SENDER.strip()
    msg = _build_message(to_email=to_email, subject=subject, body=body, from_header=from_header,
                         domain=sender.rsplit("@", 1)[-1], reply_to=reply_to)
    payload: dict[str, str] = {}
    if reply_to and reply_to.thread_id:
        payload["threadId"] = reply_to.thread_id
    raw = base64.urlsafe_b64encode(msg.as_bytes()).decode("ascii")
    timeout = aiohttp.ClientTimeout(total=15)
    try:
        async with aiohttp.ClientSession(timeout=timeout) as session:
            async with session.post(
                GMAIL_TOKEN_URL,
                data={
                    "client_id": settings.GMAIL_CLIENT_ID.strip(),
                    "client_secret": settings.GMAIL_CLIENT_SECRET.get_secret_value(),
                    "refresh_token": settings.GMAIL_REFRESH_TOKEN.get_secret_value(),
                    "grant_type": "refresh_token",
                },
            ) as resp:
                token_data = await resp.json(content_type=None)
                access = token_data.get("access_token") if isinstance(token_data, dict) else None
                if resp.status >= 400 or not isinstance(access, str) or not access:
                    raise MailerSendError(
                        f"Gmail sign-in was refused ({resp.status}). Run `python docs/tools/gmail_auth.py` again "
                        "and update GMAIL_REFRESH_TOKEN."
                    )
            async with session.post(
                GMAIL_SEND_URL,
                headers={"Authorization": f"Bearer {access}", "Content-Type": "application/json"},
                json={"raw": raw, **payload},
            ) as resp:
                data = await resp.json(content_type=None)
                if resp.status >= 400:
                    raise MailerSendError(f"Gmail refused the message ({resp.status}).")
                msg_id = data.get("id") if isinstance(data, dict) else None
                thread = data.get("threadId") if isinstance(data, dict) else None
                return SendResult(
                    provider="gmail",
                    message_id=str(msg_id) if msg_id else msg.get("Message-ID"),
                    rfc_message_id=msg.get("Message-ID"),
                    thread_id=str(thread) if thread and GMAIL_THREAD_ID_RE.match(str(thread)) else None,
                )
    except MailerSendError:
        raise
    except Exception as exc:
        raise MailerSendError(f"Gmail request failed: {type(exc).__name__}") from None


def _send_via_smtp(
    *,
    to_email: str,
    subject: str,
    body: str,
    from_header: str,
    from_email: str,
    reply_to: ThreadRef | None = None,
) -> SendResult:
    msg = _build_message(to_email=to_email, subject=subject, body=body, from_header=from_header,
                         domain=from_email.rsplit("@", 1)[-1], reply_to=reply_to)

    host = settings.SMTP_HOST.strip()
    port = settings.SMTP_PORT
    username = settings.SMTP_USERNAME.strip()
    password = settings.SMTP_PASSWORD.get_secret_value()

    use_tls = settings.SMTP_USE_TLS
    if username and password and not use_tls:
        # Without TLS the login and every message would cross the network readable by anyone on the path.
        raise MailerConfigError("SMTP_USE_TLS must be true when SMTP_USERNAME and SMTP_PASSWORD are set.")

    # smtplib's own default context does not check the server's certificate; this one does.
    tls_context = ssl.create_default_context()

    try:
        if use_tls and port == 465:
            # Port 465 speaks TLS from the first byte (implicit TLS); STARTTLS there never gets a greeting.
            with smtplib.SMTP_SSL(host, port, timeout=15, context=tls_context) as server:
                if username and password:
                    server.login(username, password)
                server.send_message(msg, from_addr=from_email, to_addrs=[to_email])
        else:
            with smtplib.SMTP(host, port, timeout=15) as server:
                if use_tls:
                    server.starttls(context=tls_context)
                if username and password:
                    server.login(username, password)
                server.send_message(msg, from_addr=from_email, to_addrs=[to_email])
    except Exception as exc:
        raise MailerSendError(f"SMTP delivery failed: {type(exc).__name__}: {exc}") from None

    return SendResult(provider="smtp", message_id=msg.get("Message-ID"), rfc_message_id=msg.get("Message-ID"))


async def _send_via_resend(
    *,
    to_email: str,
    subject: str,
    body: str,
    from_header: str,
    reply_to: ThreadRef | None = None,
) -> SendResult:
    api_key = settings.RESEND_API_KEY.get_secret_value().strip()
    payload: dict[str, object] = {
        "from": from_header,
        "to": [to_email],
        "subject": subject,
        "text": body,
    }
    if settings.OUTREACH_REPLY_TO.strip():
        payload["reply_to"] = settings.OUTREACH_REPLY_TO.strip()
    if reply_to and reply_to.rfc_message_id:
        payload["headers"] = {"In-Reply-To": reply_to.rfc_message_id, "References": reply_to.rfc_message_id}

    timeout = aiohttp.ClientTimeout(total=15)
    try:
        async with aiohttp.ClientSession(timeout=timeout) as session:
            async with session.post(
                "https://api.resend.com/emails",
                headers={
                    "Authorization": f"Bearer {api_key}",
                    "Content-Type": "application/json",
                },
                json=payload,
            ) as resp:
                data = await resp.json(content_type=None)
                if resp.status >= 400:
                    detail = data.get("message") if isinstance(data, dict) else None
                    raise MailerSendError(f"Resend API error ({resp.status}): {detail or 'request rejected'}")
                msg_id = data.get("id") if isinstance(data, dict) else None
                return SendResult(provider="resend", message_id=str(msg_id) if msg_id else None)
    except MailerSendError:
        raise
    except Exception as exc:
        raise MailerSendError(f"Resend request failed: {type(exc).__name__}") from None


def outgoing_text(body: str, signature: str, postal_address: str = "") -> str:
    """The email's whole text, as it is sent: message, signature, opt-out line and postal address."""
    return _append_unsubscribe_footer(_append_signature(body, signature), postal_address)


def mail_readiness() -> dict:
    """Which ways of sending are set up, which one "auto" would use, and the Gmail From addresses to pick from.
    Never a key or token."""
    ready = {
        "gmail": gmail_configured(),
        "resend": bool(settings.RESEND_API_KEY.get_secret_value().strip()),
        "smtp": bool(settings.SMTP_HOST.strip()),
    }
    mode = settings.OUTREACH_PROVIDER
    if mode == "auto":
        auto_uses = next((name for name in ("gmail", "resend", "smtp") if ready[name]), None)
    else:
        auto_uses = mode if ready[mode] else None
    return {
        **ready, "default_provider": mode, "sends_with": auto_uses, "daily_cap": settings.OUTREACH_DAILY_CAP,
        "senders": gmail_senders(),
    }


async def send_outreach_email(
    *,
    to_email: str,
    subject: str,
    body: str,
    provider: str | None = None,
    signature: str = "",
    from_name: str = "",
    reply_to: ThreadRef | None = None,
    from_email: str | None = None,
    postal_address: str = "",
) -> SendResult:
    """Send a single plain-text outreach email via Gmail, Resend or SMTP, with the sender's signature and the opt-out
    line. `from_email` picks one of the Gmail send-as addresses; the other ways have one fixed address."""
    mode = provider or settings.OUTREACH_PROVIDER
    has_resend = bool(settings.RESEND_API_KEY.get_secret_value().strip())
    has_smtp = bool(settings.SMTP_HOST.strip())
    full_body = outgoing_text(body, signature, postal_address)

    has_gmail = gmail_configured()
    reply_to = _clean_thread(reply_to)

    # "auto" prefers the owner's own Gmail (best delivery for one-to-one email), then Resend, then SMTP.
    use_gmail = mode == "gmail" or (mode == "auto" and has_gmail)
    use_resend = not use_gmail and (mode == "resend" or (mode == "auto" and has_resend))
    use_smtp = not use_gmail and not use_resend and (mode == "smtp" or (mode == "auto" and has_smtp))

    if use_gmail:
        if not has_gmail:
            raise MailerConfigError(
                "Gmail isn't set up: GMAIL_CLIENT_ID, GMAIL_CLIENT_SECRET, GMAIL_REFRESH_TOKEN and GMAIL_SENDER are needed."
            )
        senders = gmail_senders()
        chosen = (from_email or senders[0]).strip().lower()
        if chosen not in senders:
            raise MailerConfigError(
                f"{chosen} isn't one of this Gmail's send-as addresses. Add it in Gmail and to GMAIL_SEND_AS first."
            )
        result = await _send_via_gmail(
            to_email=to_email,
            subject=subject,
            body=full_body,
            from_header=_build_from_header(chosen, from_name),
            reply_to=reply_to,
            from_email=chosen,
        )
        return replace(result, from_email=chosen)

    if from_email:
        raise MailerConfigError("Choosing the From address works only when sending with Gmail.")

    if use_resend:
        if not has_resend:
            raise MailerConfigError("RESEND_API_KEY must be set when OUTREACH_PROVIDER=resend.")
        from_email = (settings.RESEND_FROM_EMAIL or settings.OUTREACH_FROM_EMAIL).strip()
        return await _send_via_resend(
            to_email=to_email,
            subject=subject,
            body=full_body,
            from_header=_build_from_header(from_email, from_name),
            reply_to=reply_to,
        )

    if use_smtp:
        if not has_smtp:
            raise MailerConfigError("SMTP_HOST must be set when OUTREACH_PROVIDER=smtp.")
        from_email = (settings.SMTP_FROM_EMAIL or settings.SMTP_USERNAME or settings.OUTREACH_FROM_EMAIL).strip()
        return await asyncio.to_thread(
            _send_via_smtp,
            to_email=to_email,
            subject=subject,
            body=full_body,
            from_header=_build_from_header(from_email, from_name),
            from_email=from_email,
            reply_to=reply_to,
        )

    raise MailerConfigError("No email provider configured. Set up Gmail (GMAIL_*), RESEND_API_KEY or SMTP_HOST.")