"""Exchange delivery over authenticated SMTP. Bodies are built here and never logged."""

import logging
import os
import smtplib
import ssl
from dataclasses import dataclass
from email.message import EmailMessage

from sqlalchemy import select
from sqlalchemy.exc import SQLAlchemyError

from app.core.config import settings
from app.core.security import decrypt
from app.db import SessionLocal
from app.models import MailSettings

log = logging.getLogger(__name__)


class MailError(Exception):
    pass


@dataclass
class Config:
    host: str
    port: int
    tls_mode: str
    username: str
    password: str
    sender: str
    source: str  # "app" (Admin > Mail settings) | "env"


def config() -> Config:
    """The settings saved in the app win; the SMTP_* environment variables are the fallback."""
    try:
        with SessionLocal() as db:
            row = db.scalar(select(MailSettings))
            if row and row.host:
                return Config(row.host, row.port, row.tls_mode, row.username, decrypt(row.password_enc),
                              row.sender, "app")
    except SQLAlchemyError as e:
        log.warning("Could not read the mail settings, using the environment: %s", e.__class__.__name__)
    return Config(settings.smtp_host, settings.smtp_port, settings.smtp_tls_mode, settings.smtp_user,
                  settings.smtp_password, settings.smtp_from, "env")


def enabled() -> bool:
    c = config()
    return bool(c.host and c.sender)


def send(to: str, subject: str, body: str) -> None:
    c = config()
    if not (c.host and c.sender):
        raise MailError("E-mail is not configured. Set it up under Admin > Mail settings.")
    msg = EmailMessage()
    msg["From"], msg["To"], msg["Subject"] = c.sender, to, subject
    msg.set_content(body)
    ctx = ssl.create_default_context()  # strict certificate validation
    if os.path.isfile(settings.ad_ca_cert_file):  # an on-premises Exchange is usually signed by the domain CA
        ctx.load_verify_locations(settings.ad_ca_cert_file)
    try:
        if c.tls_mode == "ssl":
            server = smtplib.SMTP_SSL(c.host, c.port, timeout=20, context=ctx)
        else:
            server = smtplib.SMTP(c.host, c.port, timeout=20)
        with server:
            if c.tls_mode == "starttls":
                server.starttls(context=ctx)
            if c.username:
                server.login(c.username, c.password)
            server.send_message(msg)
    except (smtplib.SMTPException, OSError, ssl.SSLError) as e:
        # Only the exception class: server replies can echo message content.
        raise MailError(f"The e-mail could not be sent. Check the SMTP settings. ({e.__class__.__name__})") from e
