"""Celery tasks for notifications."""

from smtplib import SMTPException
from typing import Any

from celery import shared_task
from django.core.mail import send_mail
from django.template.loader import render_to_string

# NTF-2: retry transient failures (SMTP errors, connection refused/timeouts are OSError) with
# exponential backoff and jitter, capped at 10 minutes between tries, 5 retries in total.
RETRY_ON = (SMTPException, OSError)
MAX_RETRIES = 5


@shared_task(
    autoretry_for=RETRY_ON,
    retry_backoff=True,
    retry_backoff_max=600,
    retry_jitter=True,
    max_retries=MAX_RETRIES,
)
def send_email(*, to: str, template: str, context: dict[str, Any]) -> None:
    """Render a plain-text email from `templates/emails/` and send it (Mailpit locally, NTF-3)."""
    subject = render_to_string(f"emails/{template}_subject.txt", context).strip()
    body = render_to_string(f"emails/{template}.txt", context)
    send_mail(subject, body, None, [to])  # None → DEFAULT_FROM_EMAIL
