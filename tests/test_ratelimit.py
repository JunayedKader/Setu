"""Phase 11 rate limits: checkout, payment webhooks, password-reset and verification emails.

Login (ACC-6) has its own tests in tests/test_accounts_ratelimit.py; the limiter behind both is
config/ratelimit.py. The cache is cleared before every test (tests/conftest.py).
"""

import pytest
from django.core import mail
from django.test import Client
from django.test.client import RequestFactory
from pytest_django import DjangoCaptureOnCommitCallbacks

from apps.payments.models import PaymentEvent
from config import ratelimit
from tests import factories as f

pytestmark = pytest.mark.django_db


def _guest() -> Client:
    client = Client()
    client.session.save()  # the test client creates and stores a session on first access
    return client


class TestLimiter:
    def test_counts_up_to_the_limit_then_refuses(self) -> None:
        limit = ratelimit.Limit("t", 3, 60)

        assert [ratelimit.allow(limit, "a") for _ in range(4)] == [True, True, True, False]
        assert ratelimit.allow(limit, "b")  # someone else has their own budget

    def test_reset(self) -> None:
        limit = ratelimit.Limit("t", 1, 60)
        ratelimit.allow(limit, "a")
        ratelimit.reset(limit, "a")

        assert ratelimit.allow(limit, "a")

    def test_keys_are_hashed(self) -> None:
        key = ratelimit._key(ratelimit.Limit("reset:email", 3, 60), "rahim@example.com")

        assert "rahim" not in key

    def test_session_or_user(self, rf: RequestFactory) -> None:
        from django.contrib.auth.models import AnonymousUser
        from django.contrib.sessions.backends.cache import SessionStore

        user = f.UserFactory.create()
        request = rf.post("/")
        request.user = user
        assert ratelimit.session_or_user(request) == f"user:{user.pk}"

        request.user = AnonymousUser()
        request.session = SessionStore()
        assert ratelimit.session_or_user(request) is None  # no session yet: IP limit only
        request.session.save()
        assert ratelimit.session_or_user(request) == f"session:{request.session.session_key}"


class TestCheckout:
    URL = "/checkout/review/"

    def test_five_order_attempts_per_session_then_429(self) -> None:
        client = _guest()
        # Empty cart: each POST is redirected to the cart, but it still counts.
        codes = [client.post(self.URL).status_code for _ in range(6)]

        assert codes == [302] * 5 + [429]

    def test_the_429_page_says_how_long_and_keeps_the_cart(self) -> None:
        client = _guest()
        for _ in range(5):
            client.post(self.URL)

        response = client.post(self.URL)

        assert response["Retry-After"] == "600"
        html = response.content.decode()
        assert "Too many attempts" in html
        assert "about 10 minutes" in html
        assert "/cart/" in html

    def test_viewing_the_review_page_is_never_limited(self) -> None:
        client = _guest()
        for _ in range(5):
            client.post(self.URL)

        assert client.get(self.URL).status_code == 302  # the normal "cart is empty" redirect

    def test_logged_in_customers_are_counted_per_account(self) -> None:
        user = f.UserFactory.create()
        first, second = Client(), Client()  # two browsers, same account
        first.force_login(user)
        second.force_login(user)
        for _ in range(5):
            first.post(self.URL)

        assert second.post(self.URL).status_code == 429

    def test_payment_retry_shares_the_budget(self) -> None:
        client = _guest()
        for _ in range(3):
            client.post(self.URL)
        for _ in range(2):
            assert client.post("/payments/retry/no-such-txn/").status_code == 404

        assert client.post(self.URL).status_code == 429

    def test_thirty_per_ip_across_sessions(self) -> None:
        # Many phones share one carrier IP in Bangladesh, so the IP limit is loose.
        for _ in range(6):
            client = _guest()
            for _ in range(5):
                assert client.post(self.URL).status_code == 302

        assert _guest().post(self.URL).status_code == 429

    def test_other_ips_are_unaffected(self) -> None:
        for _ in range(6):
            client = _guest()
            for _ in range(5):
                client.post(self.URL)

        assert _guest().post(self.URL, REMOTE_ADDR="198.51.100.7").status_code == 302


class TestWebhook:
    def _flood(self, client: Client, provider: str, n: int) -> list[int]:
        return [
            client.post(
                f"/payments/webhook/{provider}/", "not json", content_type="application/json"
            ).status_code
            for _ in range(n)
        ]

    def test_120_a_minute_then_429_without_a_payment_event(self, client: Client) -> None:
        assert set(self._flood(client, "fake", 120)) == {400}
        events = PaymentEvent.objects.count()

        response = client.post(
            "/payments/webhook/fake/", "not json", content_type="application/json"
        )

        assert response.status_code == 429
        assert response.json() == {"status": "rate_limited"}
        assert response["Retry-After"] == "60"
        # Refused before the body is read: a flood can't grow the PaymentEvent table.
        assert PaymentEvent.objects.count() == events

    def test_each_provider_has_its_own_budget(self, client: Client) -> None:
        self._flood(client, "fake", 121)

        assert self._flood(client, "sslcommerz", 1) != [429]


class TestPasswordResetEmails:
    URL = "/accounts/password-reset/"

    def test_three_per_email_per_hour(
        self, client: Client, django_capture_on_commit_callbacks: DjangoCaptureOnCommitCallbacks
    ) -> None:
        f.UserFactory.create(email="rahim@example.com")
        with django_capture_on_commit_callbacks(execute=True):
            codes = [
                client.post(self.URL, {"email": "rahim@example.com"}).status_code for _ in range(4)
            ]

        assert codes == [302, 302, 302, 429]
        assert len(mail.outbox) == 3

    def test_the_refusal_explains_and_sends_nothing(self, client: Client) -> None:
        for _ in range(3):
            client.post(self.URL, {"email": "RAHIM@example.com "})
        mail.outbox.clear()

        response = client.post(self.URL, {"email": "rahim@example.com"})

        assert response.status_code == 429
        assert response["Retry-After"] == "3600"
        assert "Too many reset requests" in response.content.decode()
        assert mail.outbox == []

    def test_unknown_emails_are_limited_too(self, client: Client) -> None:
        # Same answer for registered and unknown emails: the limit reveals nothing.
        codes = [
            client.post(self.URL, {"email": "nobody@example.com"}).status_code for _ in range(4)
        ]

        assert codes[-1] == 429

    def test_ten_per_ip_per_hour(self, client: Client) -> None:
        for i in range(10):
            assert client.post(self.URL, {"email": f"u{i}@example.com"}).status_code == 302

        assert client.post(self.URL, {"email": "u99@example.com"}).status_code == 429


class TestResendVerification:
    URL = "/accounts/verify/resend/"

    def test_three_per_hour_then_a_message(
        self, client: Client, django_capture_on_commit_callbacks: DjangoCaptureOnCommitCallbacks
    ) -> None:
        user = f.UserFactory.create(email_verified=False)
        client.force_login(user)

        with django_capture_on_commit_callbacks(execute=True):
            for _ in range(3):
                client.post(self.URL)
            response = client.post(self.URL, follow=True)

        assert len(mail.outbox) == 3
        assert "already sent several links" in response.content.decode()
