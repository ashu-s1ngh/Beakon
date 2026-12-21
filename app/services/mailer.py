import asyncio
from dataclasses import dataclass
from email.message import EmailMessage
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


DEFAULT_UNSUBSCRIBE_TEXT = "Reply 'unsubscribe' if you'd prefer not to hear from me."


def _append_unsubscribe_footer(body: str) -> str:
    clean_body = (body or "").strip()
    footer = (settings.OUTREACH_UNSUBSCRIBE_TEXT or DEFAULT_UNSUBSCRIBE_TEXT).strip()
    if not footer or footer.lower() in clean_body.lower():
        return clean_body
    return f"{clean_body}\n\n--\n{footer}"


def _append_signature(body: str, signature: str) -> str:
    """The sender's block (name, work, links) under the message, once: not again if the user pasted it in."""
    clean_body = (body or "").strip()
    block = (signature or "").strip()
    if not block or block in clean_body:
        return clean_body
    return f"{clean_body}\n\n{block}"


def _build_from_header(from_email: str) -> str:
    if not from_email or "@" not in from_email:
        raise MailerConfigError("A valid sender email must be configured before sending.")
    from_name = settings.OUTREACH_FROM_NAME.strip()
    if from_name:
        return f"{from_name} <{from_email}>"
    return from_email


def _send_via_smtp(
    *,
    to_email: str,
    subject: str,
    body: str,
    from_header: str,
    from_email: str,
) -> SendResult:
    msg = EmailMessage()
    msg["From"] = from_header
    msg["To"] = to_email
    msg["Subject"] = subject
    if settings.OUTREACH_REPLY_TO.strip():
        msg["Reply-To"] = settings.OUTREACH_REPLY_TO.strip()
    msg.set_content(body)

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

    return SendResult(provider="smtp", message_id=msg.get("Message-ID"))


async def _send_via_resend(
    *,
    to_email: str,
    subject: str,
    body: str,
    from_header: str,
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


async def send_outreach_email(
    *,
    to_email: str,
    subject: str,
    body: str,
    provider: str | None = None,
    signature: str = "",
) -> SendResult:
    """Send a single plain-text outreach email via Resend or SMTP, with the sender's signature and the opt-out line."""
    mode = provider or settings.OUTREACH_PROVIDER
    has_resend = bool(settings.RESEND_API_KEY.get_secret_value().strip())
    has_smtp = bool(settings.SMTP_HOST.strip())
    full_body = _append_unsubscribe_footer(_append_signature(body, signature))

    use_resend = mode == "resend" or (mode == "auto" and has_resend)
    use_smtp = mode == "smtp" or (mode == "auto" and not has_resend and has_smtp)

    if use_resend:
        if not has_resend:
            raise MailerConfigError("RESEND_API_KEY must be set when OUTREACH_PROVIDER=resend.")
        from_email = (settings.RESEND_FROM_EMAIL or settings.OUTREACH_FROM_EMAIL).strip()
        return await _send_via_resend(
            to_email=to_email,
            subject=subject,
            body=full_body,
            from_header=_build_from_header(from_email),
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
            from_header=_build_from_header(from_email),
            from_email=from_email,
        )

    raise MailerConfigError("No email provider configured. Set RESEND_API_KEY or SMTP_HOST in .env.")