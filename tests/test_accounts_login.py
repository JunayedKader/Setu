"""ACC-3: log in / log out, "remember me"."""

import pytest
from django.conf import settings
from django.test import Client

from tests import factories as f
from tests.accounts_helpers import STRONG_PASSWORD

pytestmark = pytest.mark.django_db


def test_login_with_any_email_case(client: Client) -> None:
    user = f.UserFactory.create(email="rahim@example.com", password=STRONG_PASSWORD)
    response = client.post(
        "/accounts/login/", {"email": "Rahim@Example.com", "password": STRONG_PASSWORD}
    )
    assert response.status_code == 302
    assert response["Location"] == "/accounts/"
    assert client.session["_auth_user_id"] == str(user.pk)


def test_wrong_password_gives_a_generic_error(client: Client) -> None:
    f.UserFactory.create(email="rahim@example.com", password=STRONG_PASSWORD)
    response = client.post("/accounts/login/", {"email": "rahim@example.com", "password": "nope"})
    assert response.status_code == 200
    assert "Email or password is incorrect." in response.content.decode()
    assert "_auth_user_id" not in client.session


def test_unknown_email_gives_the_same_error(client: Client) -> None:
    response = client.post("/accounts/login/", {"email": "ghost@example.com", "password": "x"})
    assert "Email or password is incorrect." in response.content.decode()


def test_inactive_user_cannot_log_in(client: Client) -> None:
    f.UserFactory.create(email="rahim@example.com", password=STRONG_PASSWORD, is_active=False)
    client.post("/accounts/login/", {"email": "rahim@example.com", "password": STRONG_PASSWORD})
    assert "_auth_user_id" not in client.session


def test_unverified_customer_can_log_in(client: Client) -> None:
    f.UserFactory.create(email="a@example.com", password=STRONG_PASSWORD, email_verified=False)
    client.post("/accounts/login/", {"email": "a@example.com", "password": STRONG_PASSWORD})
    assert "_auth_user_id" in client.session


def test_without_remember_me_the_session_ends_with_the_browser(client: Client) -> None:
    f.UserFactory.create(email="a@example.com", password=STRONG_PASSWORD)
    response = client.post(
        "/accounts/login/", {"email": "a@example.com", "password": STRONG_PASSWORD}
    )
    assert client.session.get_expire_at_browser_close()
    cookie = response.cookies[settings.SESSION_COOKIE_NAME]
    assert cookie["max-age"] == ""  # session cookie: no expiry, dies with the browser


def test_remember_me_keeps_the_session_for_two_weeks(client: Client) -> None:
    f.UserFactory.create(email="a@example.com", password=STRONG_PASSWORD)
    response = client.post(
        "/accounts/login/",
        {"email": "a@example.com", "password": STRONG_PASSWORD, "remember_me": "on"},
    )
    assert not client.session.get_expire_at_browser_close()
    assert client.session.get_expiry_age() == 14 * 24 * 3600
    assert response.cookies[settings.SESSION_COOKIE_NAME]["max-age"] == 14 * 24 * 3600


def test_login_redirects_to_a_safe_next(client: Client) -> None:
    f.UserFactory.create(email="a@example.com", password=STRONG_PASSWORD)
    response = client.post(
        "/accounts/login/",
        {"email": "a@example.com", "password": STRONG_PASSWORD, "next": "/checkout/"},
    )
    assert response["Location"] == "/checkout/"


def test_login_ignores_an_external_next(client: Client) -> None:
    f.UserFactory.create(email="a@example.com", password=STRONG_PASSWORD)
    response = client.post(
        "/accounts/login/",
        {"email": "a@example.com", "password": STRONG_PASSWORD, "next": "https://evil.example/"},
    )
    assert response["Location"] == "/accounts/"


def test_login_keeps_the_guest_cart(client: Client) -> None:
    # Since Phase 4 the guest cart is merged into the customer's database cart on login
    # (CRT-2, tests/test_cart_merge.py); what matters here is that nothing is lost.
    variant = f.VariantFactory.create(stock=5)
    f.UserFactory.create(email="a@example.com", password=STRONG_PASSWORD)
    client.post("/cart/add/", {"variant_id": variant.pk, "quantity": 1})
    client.post("/accounts/login/", {"email": "a@example.com", "password": STRONG_PASSWORD})
    lines = client.get("/cart/").context["cart"].lines
    assert [(line.variant_id, line.quantity) for line in lines] == [(variant.pk, 1)]


def test_logout_is_post_only(client: Client) -> None:
    client.force_login(f.UserFactory.create())
    assert client.get("/accounts/logout/").status_code == 405
    response = client.post("/accounts/logout/")
    assert response.status_code == 302
    assert "_auth_user_id" not in client.session


def test_account_page_requires_login(client: Client) -> None:
    response = client.get("/accounts/")
    assert response.status_code == 302
    assert response["Location"] == "/accounts/login/?next=/accounts/"
