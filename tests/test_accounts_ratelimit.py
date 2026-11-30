"""ACC-6: 5 failed attempts per 15 minutes per account; 5 attempts per minute per IP."""

import contextlib
import time
from typing import Any

import pytest
from django.contrib.auth import authenticate as django_authenticate
from django.test import Client, RequestFactory
from pytest_django import DjangoCaptureOnCommitCallbacks, Settings

from apps.accounts import ratelimit, services
from tests import factories as f
from tests.accounts_helpers import STRONG_PASSWORD, last_link

pytestmark = pytest.mark.django_db

BLOCKED = "Too many login attempts"


def _attempt(client: Client, email: str, password: str, ip: str) -> tuple[int, str]:
    response = client.post(
        "/accounts/login/", {"email": email, "password": password}, REMOTE_ADDR=ip
    )
    return response.status_code, response.content.decode()


def _logged_in(client: Client) -> bool:
    return "_auth_user_id" in client.session


class TestPerAccount:
    """Each attempt comes from a different IP, so only the account limit applies."""

    def test_parallel_attempts_cannot_exceed_the_limit(
        self, rf: RequestFactory, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        # Simulates a burst: while the first password check is still running, 10 more requests
        # for the same account arrive from different IPs. Only ACCOUNT_LIMIT of all 11 may reach
        # the password check (code review #1: the counter used to be read, then bumped later).
        f.UserFactory.create(email="a@example.com", password=STRONG_PASSWORD)
        checked: list[str] = []
        real_authenticate = django_authenticate

        def slow_authenticate(request: Any, **kwargs: Any) -> Any:
            checked.append(kwargs["username"])
            if len(checked) == 1:
                for i in range(10):
                    with contextlib.suppress(
                        services.LoginRateLimited, services.InvalidCredentials
                    ):
                        services.authenticate_with_limits(
                            request=rf.post("/", REMOTE_ADDR=f"10.1.0.{i}"),
                            email="a@example.com",
                            password="wrong",
                        )
            return real_authenticate(request, **kwargs)

        monkeypatch.setattr(services, "authenticate", slow_authenticate)
        with pytest.raises(services.InvalidCredentials):
            services.authenticate_with_limits(
                request=rf.post("/", REMOTE_ADDR="10.2.0.1"), email="a@example.com", password="x"
            )
        assert len(checked) == ratelimit.ACCOUNT_LIMIT

    def test_password_reset_lifts_the_lockout(
        self, client: Client, django_capture_on_commit_callbacks: DjangoCaptureOnCommitCallbacks
    ) -> None:
        f.UserFactory.create(email="a@example.com", password=STRONG_PASSWORD)
        for i in range(ratelimit.ACCOUNT_LIMIT):
            _attempt(client, "a@example.com", "wrong", f"10.0.0.{i}")
        with django_capture_on_commit_callbacks(execute=True):
            client.post("/accounts/password-reset/", {"email": "a@example.com"})
        form_url = client.get(last_link(), follow=True).redirect_chain[-1][0]
        new = "another-long-passphrase-42"
        client.post(form_url, {"new_password1": new, "new_password2": new})
        status, _ = _attempt(client, "a@example.com", new, "10.0.1.1")
        assert status == 302

    def test_sixth_attempt_is_blocked_even_with_the_right_password(self, client: Client) -> None:
        f.UserFactory.create(email="a@example.com", password=STRONG_PASSWORD)
        for i in range(ratelimit.ACCOUNT_LIMIT):
            status, _ = _attempt(client, "a@example.com", "wrong", f"10.0.0.{i}")
            assert status == 200
        status, body = _attempt(client, "A@example.com", STRONG_PASSWORD, "10.0.1.1")
        assert status == 429
        assert BLOCKED in body
        assert not _logged_in(client)

    def test_lockout_ends_after_15_minutes(
        self, client: Client, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        f.UserFactory.create(email="a@example.com", password=STRONG_PASSWORD)
        for i in range(ratelimit.ACCOUNT_LIMIT):
            _attempt(client, "a@example.com", "wrong", f"10.0.0.{i}")
        real_time = time.time
        monkeypatch.setattr(time, "time", lambda: real_time() + 15 * 60 + 1)
        status, _ = _attempt(client, "a@example.com", STRONG_PASSWORD, "10.0.1.1")
        assert status == 302
        assert _logged_in(client)

    def test_four_failures_still_allow_login(self, client: Client) -> None:
        f.UserFactory.create(email="a@example.com", password=STRONG_PASSWORD)
        for i in range(ratelimit.ACCOUNT_LIMIT - 1):
            _attempt(client, "a@example.com", "wrong", f"10.0.0.{i}")
        status, _ = _attempt(client, "a@example.com", STRONG_PASSWORD, "10.0.1.1")
        assert status == 302

    def test_successful_login_resets_the_counter(self, client: Client) -> None:
        f.UserFactory.create(email="a@example.com", password=STRONG_PASSWORD)
        for i in range(ratelimit.ACCOUNT_LIMIT - 1):
            _attempt(client, "a@example.com", "wrong", f"10.0.0.{i}")
        _attempt(client, "a@example.com", STRONG_PASSWORD, "10.0.1.1")
        client.post("/accounts/logout/")
        for i in range(ratelimit.ACCOUNT_LIMIT - 1):
            _attempt(client, "a@example.com", "wrong", f"10.0.2.{i}")
        status, _ = _attempt(client, "a@example.com", STRONG_PASSWORD, "10.0.3.1")
        assert status == 302

    def test_other_accounts_are_not_affected(self, client: Client) -> None:
        f.UserFactory.create(email="b@example.com", password=STRONG_PASSWORD)
        for i in range(ratelimit.ACCOUNT_LIMIT):
            _attempt(client, "a@example.com", "wrong", f"10.0.0.{i}")
        status, _ = _attempt(client, "b@example.com", STRONG_PASSWORD, "10.0.1.1")
        assert status == 302

    def test_unknown_emails_lock_the_same_way(self, client: Client) -> None:
        # Otherwise the lockout would reveal which emails have accounts.
        for i in range(ratelimit.ACCOUNT_LIMIT):
            _attempt(client, "ghost@example.com", "wrong", f"10.0.0.{i}")
        status, _ = _attempt(client, "ghost@example.com", "wrong", "10.0.1.1")
        assert status == 429


class TestPerIP:
    def test_sixth_attempt_in_a_minute_is_blocked(self, client: Client) -> None:
        f.UserFactory.create(email="z@example.com", password=STRONG_PASSWORD)
        # Different accounts, so the per-account limit never triggers.
        for i in range(ratelimit.IP_LIMIT):
            status, _ = _attempt(client, f"u{i}@example.com", "wrong", "10.9.9.9")
            assert status == 200
        status, _ = _attempt(client, "z@example.com", STRONG_PASSWORD, "10.9.9.9")
        assert status == 429
        assert not _logged_in(client)

    def test_successful_attempts_count_too(self, client: Client) -> None:
        f.UserFactory.create(email="a@example.com", password=STRONG_PASSWORD)
        for _ in range(ratelimit.IP_LIMIT):
            status, _ = _attempt(client, "a@example.com", STRONG_PASSWORD, "10.9.9.9")
            assert status == 302
            client.post("/accounts/logout/")
        status, _ = _attempt(client, "a@example.com", STRONG_PASSWORD, "10.9.9.9")
        assert status == 429

    def test_another_ip_is_not_affected(self, client: Client) -> None:
        f.UserFactory.create(email="z@example.com", password=STRONG_PASSWORD)
        for i in range(ratelimit.IP_LIMIT):
            _attempt(client, f"u{i}@example.com", "wrong", "10.9.9.9")
        status, _ = _attempt(client, "z@example.com", STRONG_PASSWORD, "10.9.9.8")
        assert status == 302

    def test_limit_resets_after_a_minute(
        self, client: Client, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        f.UserFactory.create(email="z@example.com", password=STRONG_PASSWORD)
        for i in range(ratelimit.IP_LIMIT):
            _attempt(client, f"u{i}@example.com", "wrong", "10.9.9.9")
        real_time = time.time
        monkeypatch.setattr(time, "time", lambda: real_time() + 61)
        status, _ = _attempt(client, "z@example.com", STRONG_PASSWORD, "10.9.9.9")
        assert status == 302


class TestClientIP:
    def test_no_trusted_proxy_uses_remote_addr(
        self, rf: RequestFactory, settings: Settings
    ) -> None:
        settings.TRUSTED_PROXY_COUNT = 0
        request = rf.get("/", REMOTE_ADDR="172.18.0.5", HTTP_X_FORWARDED_FOR="1.2.3.4")
        assert ratelimit.client_ip(request) == "172.18.0.5"

    def test_one_proxy_uses_the_address_it_appended(
        self, rf: RequestFactory, settings: Settings
    ) -> None:
        settings.TRUSTED_PROXY_COUNT = 1
        # The client forged "6.6.6.6"; nginx appended the real address.
        request = rf.get("/", REMOTE_ADDR="172.18.0.5", HTTP_X_FORWARDED_FOR="6.6.6.6, 1.2.3.4")
        assert ratelimit.client_ip(request) == "1.2.3.4"

    def test_two_proxies(self, rf: RequestFactory, settings: Settings) -> None:
        settings.TRUSTED_PROXY_COUNT = 2
        request = rf.get(
            "/", REMOTE_ADDR="10.0.0.2", HTTP_X_FORWARDED_FOR="6.6.6.6, 1.2.3.4, 10.0.0.1"
        )
        assert ratelimit.client_ip(request) == "1.2.3.4"

    def test_missing_header_falls_back_to_remote_addr(
        self, rf: RequestFactory, settings: Settings
    ) -> None:
        settings.TRUSTED_PROXY_COUNT = 1
        assert ratelimit.client_ip(rf.get("/", REMOTE_ADDR="172.18.0.5")) == "172.18.0.5"
