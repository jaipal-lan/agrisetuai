"""Transactional email channel (gated SMTP).

A no-op unless email_enabled is true AND smtp_host is configured, so dev and tests
never send mail. Mirrors the small transactional set that WhatsApp does, for users
who are off-app and reachable by email. Best-effort: a send failure never raises.
"""
from __future__ import annotations

import logging
import smtplib
from email.message import EmailMessage

from app.core.config import settings

log = logging.getLogger("agrisetu.email")


def enabled() -> bool:
    return bool(settings.email_enabled and settings.smtp_host)


def send_email(to_addr: str, subject: str, body: str) -> bool:
    """Send a plain-text email. Returns True on success, False (logged) otherwise.
    No-op returning False when the channel isn't configured."""
    if not enabled() or not to_addr:
        return False
    try:
        msg = EmailMessage()
        msg["From"] = settings.email_from
        msg["To"] = to_addr
        msg["Subject"] = subject
        msg.set_content(body)
        with smtplib.SMTP(settings.smtp_host, settings.smtp_port, timeout=10) as s:
            if settings.smtp_use_tls:
                s.starttls()
            if settings.smtp_user:
                s.login(settings.smtp_user, settings.smtp_password)
            s.send_message(msg)
        return True
    except Exception:
        log.exception("email send failed")
        return False
