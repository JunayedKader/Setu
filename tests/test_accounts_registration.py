"""ACC-1 registration and ACC-2 email verification."""

import time

import pytest
from django.core import mail
from django.test import Client
from pytest_django import DjangoCaptureOnCommitCallbacks

from apps.accounts import services
from apps.accounts.models import User
from tests import factories as f
from tests.accounts_helpers import STRONG_PASSWORD, last_link

pytestmark = pytest.mark.django_db


class TestRegister:
    def test_creates_unverified_customer_logs_in_and_emails_a_link(
        self, client: Client, django_capture_on_commit_callbacks: DjangoCaptureOnCommitCallbacks
    ) -> None:
        with django_capture_on_commit_callbacks(execute=True):
            response = client.post(
                "/accounts/register/",
                {
                    "email": "  Rahim@Example.COM ",
                    "password": STRONG_PASSWORD,
                    "password_confirm": STRONG_PASSWORD,
                },
            )
        assert response.status_code == 302
        assert response["Location"] == "/accounts/"
        user = User.objects.get()
        assert user.email == "rahim@example.com"
        assert user.role == User.Role.CUSTOMER
        assert not user.email_verified
        assert user.check_password(STRONG_PASSWORD)
        assert client.session["_auth_user_id"] == str(user.pk)
        # No "remember me" at sign-up, so the session ends with the browser (code review #3).
        assert client.session.get_expire_at_browser_close()
        [message] = mail.outbox
        assert message.to == ["rahim@example.com"]
        assert "/accounts/verify/" in message.body

    def test_email_must_be_unique_ignoring_case(self, client: Client) -> None:
        f.UserFactory.create(email="rahim@example.com")
        response = client.post(
            "/accounts/register/",
            {"email": "RAHIM@example.com", "password": STRONG_PASSWORD,
             "password_confirm": STRONG_PASSWORD},
        )  # fmt: skip
        assert response.status_code == 200
        assert "already exists" in response.content.decode()
        assert User.objects.count() == 1

    def test_service_rejects_a_taken_email(self) -> None:
        f.UserFactory.create(email="rahim@example.com")
        with pytest.raises(services.EmailTaken):
            services.register(email="Rahim@Example.com", password=STRONG_PASSWORD, base_url="")

    @pytest.mark.parametrize("password", ["12345678", "password", "short1"])
    def test_weak_passwords_are_rejected(self, client: Client, password: str) -> None:
        response = client.post(
            "/accounts/register/",
            {"email": "a@example.com", "password": password, "password_confirm": password},
        )
        assert response.status_code == 200
        assert not User.objects.exists()

    def test_password_too_similar_to_email_is_rejected(self, client: Client) -> None:
        pw = "rahimuddin2026"
        response = client.post(
            "/accounts/register/",
            {"email": "rahimuddin2026@example.com", "password": pw, "password_confirm": pw},
        )
        assert response.status_code == 200
        assert not User.objects.exists()

    def test_passwords_must_match(self, client: Client) -> None:
        response = client.post(
            "/accounts/register/",
            {"email": "a@example.com", "password": STRONG_PASSWORD, "password_confirm": "other"},
        )
        assert "match" in response.content.decode()
        assert not User.objects.exists()


class TestVerifyEmail:
    def _registered(
        self, client: Client, capture: DjangoCaptureOnCommitCallbacks
    ) -> tuple[User, str]:
        with capture(execute=True):
            client.post(
                "/accounts/register/",
                {"email": "a@example.com", "password": STRONG_PASSWORD,
                 "password_confirm": STRONG_PASSWORD},
            )  # fmt: skip
        return User.objects.get(), last_link()

    def test_link_verifies_the_email(
        self, client: Client, django_capture_on_commit_callbacks: DjangoCaptureOnCommitCallbacks
    ) -> None:
        user, link = self._registered(client, django_capture_on_commit_callbacks)
        response = client.get(link)
        assert response.status_code == 302
        user.refresh_from_db()
        assert user.email_verified

    def test_using_the_link_twice_is_harmless(
        self, client: Client, django_capture_on_commit_callbacks: DjangoCaptureOnCommitCallbacks
    ) -> None:
        user, link = self._registered(client, django_capture_on_commit_callbacks)
        client.get(link)
        assert client.get(link).status_code == 302
        user.refresh_from_db()
        assert user.email_verified

    def test_works_when_logged_out(self, client: Client) -> None:
        user = f.UserFactory.create(email_verified=False)
        token = services.make_verification_token(user)
        response = client.get(f"/accounts/verify/{token}/")
        assert response["Location"] == "/accounts/login/"
        user.refresh_from_db()
        assert user.email_verified

    def test_tampered_link_is_rejected(self, client: Client) -> None:
        user = f.UserFactory.create(email_verified=False)
        token = services.make_verification_token(user)
        response = client.get(f"/accounts/verify/{token[:-2]}xx/")
        assert response.status_code == 400
        user.refresh_from_db()
        assert not user.email_verified

    def test_link_expires_after_3_days(
        self, client: Client, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        user = f.UserFactory.create(email_verified=False)
        real_time = time.time
        # Signed 3 days and 1 second ago.
        monkeypatch.setattr(time, "time", lambda: real_time() - 3 * 24 * 3600 - 1)
        token = services.make_verification_token(user)
        monkeypatch.setattr(time, "time", real_time)
        assert client.get(f"/accounts/verify/{token}/").status_code == 400
        user.refresh_from_db()
        assert not user.email_verified

    def test_link_for_an_old_email_is_rejected(self, client: Client) -> None:
        user = f.UserFactory.create(email="old@example.com", email_verified=False)
        token = services.make_verification_token(user)
        user.email = "new@example.com"
        user.save()
        assert client.get(f"/accounts/verify/{token}/").status_code == 400

    def test_resend_sends_a_new_link(
        self, client: Client, django_capture_on_commit_callbacks: DjangoCaptureOnCommitCallbacks
    ) -> None:
        user = f.UserFactory.create(email_verified=False)
        client.force_login(user)
        with django_capture_on_commit_callbacks(execute=True):
            response = client.post("/accounts/verify/resend/")
        assert response.status_code == 302
        assert len(mail.outbox) == 1
        client.get(last_link())
        user.refresh_from_db()
        assert user.email_verified

    def test_resend_does_nothing_for_a_verified_user(
        self, client: Client, django_capture_on_commit_callbacks: DjangoCaptureOnCommitCallbacks
    ) -> None:
        client.force_login(f.UserFactory.create(email_verified=True))
        with django_capture_on_commit_callbacks(execute=True):
            client.post("/accounts/verify/resend/")
        assert mail.outbox == []

    def test_resend_needs_login_and_post(self, client: Client) -> None:
        assert client.post("/accounts/verify/resend/")["Location"].startswith("/accounts/login/")
        client.force_login(f.UserFactory.create(email_verified=False))
        assert client.get("/accounts/verify/resend/").status_code == 405
