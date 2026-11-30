"""notifications: emails go through Celery after commit and never fail the request (NTF-1/2)."""

from smtplib import SMTPException
from typing import Any

import pytest
from celery.exceptions import Retry
from django.conf import settings
from django.core import mail
from django.db import transaction
from django.test import Client
from pytest_django import DjangoCaptureOnCommitCallbacks

from apps.accounts.models import User
from apps.notifications import services, tasks

pytestmark = pytest.mark.django_db


def test_email_is_rendered_and_sent_after_commit(
    django_capture_on_commit_callbacks: DjangoCaptureOnCommitCallbacks,
) -> None:
    with django_capture_on_commit_callbacks(execute=True) as callbacks:
        services.send_email(
            to="a@example.com", template="verify_email", context={"url": "http://x/v/1/"}
        )
        assert mail.outbox == []  # nothing is sent before the transaction commits
    assert len(callbacks) == 1
    [message] = mail.outbox
    assert message.to == ["a@example.com"]
    assert message.subject == "Verify your email for Setu"
    assert "http://x/v/1/" in message.body


def test_nothing_is_sent_if_the_transaction_rolls_back(
    django_capture_on_commit_callbacks: DjangoCaptureOnCommitCallbacks,
) -> None:
    with django_capture_on_commit_callbacks(execute=True) as callbacks:
        try:
            with transaction.atomic():
                services.send_email(to="a@example.com", template="verify_email", context={})
                raise RuntimeError("boom")
        except RuntimeError:
            pass
    assert callbacks == []
    assert mail.outbox == []


def test_urls_are_not_html_escaped_in_plain_text_emails(
    django_capture_on_commit_callbacks: DjangoCaptureOnCommitCallbacks,
) -> None:
    with django_capture_on_commit_callbacks(execute=True):
        services.send_email(
            to="a@example.com", template="password_reset", context={"url": "http://x/?a=1&b=2"}
        )
    assert "http://x/?a=1&b=2" in mail.outbox[0].body


def test_smtp_has_a_timeout() -> None:
    # Without one, a silent mail server blocks a worker forever and no retry happens.
    assert settings.EMAIL_TIMEOUT == 10


def test_task_retries_transient_failures_with_backoff() -> None:
    assert issubclass(SMTPException, tasks.RETRY_ON)
    assert issubclass(ConnectionRefusedError, tasks.RETRY_ON)  # mail server unreachable
    assert tasks.send_email.max_retries == tasks.MAX_RETRIES
    assert tasks.send_email.retry_backoff is True  # type: ignore[attr-defined]


def test_smtp_failure_is_retried_and_does_not_fail_the_request(
    client: Client,
    monkeypatch: pytest.MonkeyPatch,
    django_capture_on_commit_callbacks: DjangoCaptureOnCommitCallbacks,
) -> None:
    calls: list[Any] = []

    def failing_send_mail(*args: Any, **kwargs: Any) -> int:
        calls.append(args)
        raise SMTPException("mail server down")

    monkeypatch.setattr(tasks, "send_mail", failing_send_mail)
    with django_capture_on_commit_callbacks(execute=True):
        response = client.post(
            "/accounts/register/",
            {
                "email": "new@example.com",
                "password": "correct-horse-battery-staple",
                "password_confirm": "correct-horse-battery-staple",
            },
        )
    assert response.status_code == 302  # the sign-up still succeeds
    assert User.objects.filter(email="new@example.com").exists()
    assert len(calls) == 1  # tried once; the retry is scheduled, not run inline


def test_failed_send_schedules_a_retry(monkeypatch: pytest.MonkeyPatch) -> None:
    def failing_send_mail(*args: Any, **kwargs: Any) -> int:
        raise SMTPException("mail server down")

    monkeypatch.setattr(tasks, "send_mail", failing_send_mail)
    # Celery signals "try again later" by raising Retry; in eager test mode it surfaces here.
    with pytest.raises(Retry) as excinfo:
        tasks.send_email.apply(
            kwargs={"to": "a@example.com", "template": "verify_email", "context": {}}
        )
    assert isinstance(excinfo.value.exc, SMTPException)
