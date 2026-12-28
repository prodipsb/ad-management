"""Exchange delivery over authenticated SMTP. Bodies are built here and never logged."""

import logging
import smtplib
import ssl
from email.message import EmailMessage

from app.core.config import settings

log = logging.getLogger(__name__)


class MailError(Exception):
    pass


def enabled() -> bool:
    return bool(settings.smtp_host and settings.smtp_from)


def send(to: str, subject: str, body: str) -> None:
    if not enabled():
        raise MailError("E-mail is not configured (SMTP_HOST / SMTP_FROM).")
    msg = EmailMessage()
    msg["From"], msg["To"], msg["Subject"] = settings.smtp_from, to, subject
    msg.set_content(body)
    ctx = ssl.create_default_context()  # strict certificate validation
    try:
        if settings.smtp_tls_mode == "ssl":
            server = smtplib.SMTP_SSL(settings.smtp_host, settings.smtp_port, timeout=20, context=ctx)
        else:
            server = smtplib.SMTP(settings.smtp_host, settings.smtp_port, timeout=20)
        with server:
            if settings.smtp_tls_mode == "starttls":
                server.starttls(context=ctx)
            if settings.smtp_user:
                server.login(settings.smtp_user, settings.smtp_password)
            server.send_message(msg)
    except (smtplib.SMTPException, OSError, ssl.SSLError) as e:
        # Only the exception class: server replies can echo message content.
        raise MailError(f"The e-mail could not be sent. Check the SMTP settings. ({e.__class__.__name__})") from e
