"""ACC-4: password reset by emailed link; expires after 1 hour; works only once."""

from datetime import datetime, timedelta

import pytest
from django.contrib.auth.tokens import PasswordResetTokenGenerator
from django.core import mail
from django.test import Client
from pytest_django import DjangoCaptureOnCommitCallbacks

from apps.accounts.models import User
from tests import factories as f
from tests.accounts_helpers import STRONG_PASSWORD, last_link

pytestmark = pytest.mark.django_db

NEW_PASSWORD = "another-long-passphrase-42"


def _request_reset(
    client: Client, capture: DjangoCaptureOnCommitCallbacks, email: str
) -> tuple[int, str]:
    with capture(execute=True):
        response = client.post("/accounts/password-reset/", {"email": email})
    return response.status_code, response["Location"]


def _set_password(client: Client, link: str) -> int:
    """Open the link, then submit the new password. Returns the final status code."""
    response = client.get(link, follow=True)
    if not response.context["validlink"]:
        return 400
    form_url = response.redirect_chain[-1][0]
    response = client.post(form_url, {"new_password1": NEW_PASSWORD, "new_password2": NEW_PASSWORD})
    return response.status_code


def test_reset_email_is_sent_for_a_known_address(
    client: Client, django_capture_on_commit_callbacks: DjangoCaptureOnCommitCallbacks
) -> None:
    f.UserFactory.create(email="a@example.com", password=STRONG_PASSWORD)
    status, location = _request_reset(client, django_capture_on_commit_callbacks, "A@example.com")
    assert (status, location) == (302, "/accounts/password-reset/sent/")
    [message] = mail.outbox
    assert message.to == ["a@example.com"]
    assert "/accounts/password-reset/" in message.body


def test_unknown_address_gets_the_same_response_and_no_email(
    client: Client, django_capture_on_commit_callbacks: DjangoCaptureOnCommitCallbacks
) -> None:
    status, location = _request_reset(
        client, django_capture_on_commit_callbacks, "ghost@example.com"
    )
    assert (status, location) == (302, "/accounts/password-reset/sent/")
    assert mail.outbox == []


def test_inactive_user_gets_no_email(
    client: Client, django_capture_on_commit_callbacks: DjangoCaptureOnCommitCallbacks
) -> None:
    f.UserFactory.create(email="a@example.com", is_active=False)
    _request_reset(client, django_capture_on_commit_callbacks, "a@example.com")
    assert mail.outbox == []


def test_link_sets_a_new_password(
    client: Client, django_capture_on_commit_callbacks: DjangoCaptureOnCommitCallbacks
) -> None:
    user = f.UserFactory.create(email="a@example.com", password=STRONG_PASSWORD)
    _request_reset(client, django_capture_on_commit_callbacks, "a@example.com")
    assert _set_password(client, last_link()) == 302
    user.refresh_from_db()
    assert user.check_password(NEW_PASSWORD)
    assert "_auth_user_id" not in client.session  # not logged in automatically


def test_link_cannot_be_reused(
    client: Client, django_capture_on_commit_callbacks: DjangoCaptureOnCommitCallbacks
) -> None:
    f.UserFactory.create(email="a@example.com", password=STRONG_PASSWORD)
    _request_reset(client, django_capture_on_commit_callbacks, "a@example.com")
    link = last_link()
    assert _set_password(client, link) == 302
    response = Client().get(link, follow=True)
    assert "This reset link isn't valid" in response.content.decode()


def test_link_expires_after_one_hour(
    client: Client,
    monkeypatch: pytest.MonkeyPatch,
    django_capture_on_commit_callbacks: DjangoCaptureOnCommitCallbacks,
) -> None:
    user = f.UserFactory.create(email="a@example.com", password=STRONG_PASSWORD)
    _request_reset(client, django_capture_on_commit_callbacks, "a@example.com")
    link = last_link()
    later = datetime.now() + timedelta(hours=1, seconds=1)
    monkeypatch.setattr(PasswordResetTokenGenerator, "_now", lambda self: later)
    assert _set_password(client, link) == 400
    user.refresh_from_db()
    assert user.check_password(STRONG_PASSWORD)


def test_link_still_works_just_before_the_hour(
    client: Client,
    monkeypatch: pytest.MonkeyPatch,
    django_capture_on_commit_callbacks: DjangoCaptureOnCommitCallbacks,
) -> None:
    f.UserFactory.create(email="a@example.com", password=STRONG_PASSWORD)
    _request_reset(client, django_capture_on_commit_callbacks, "a@example.com")
    link = last_link()
    later = datetime.now() + timedelta(minutes=59)
    monkeypatch.setattr(PasswordResetTokenGenerator, "_now", lambda self: later)
    assert _set_password(client, link) == 302


def test_weak_new_password_is_rejected(
    client: Client, django_capture_on_commit_callbacks: DjangoCaptureOnCommitCallbacks
) -> None:
    f.UserFactory.create(email="a@example.com", password=STRONG_PASSWORD)
    _request_reset(client, django_capture_on_commit_callbacks, "a@example.com")
    response = client.get(last_link(), follow=True)
    form_url = response.redirect_chain[-1][0]
    response = client.post(form_url, {"new_password1": "12345678", "new_password2": "12345678"})
    assert response.status_code == 200
    assert User.objects.get().check_password(STRONG_PASSWORD)
