"""Phase 11: CSP and the other security headers, cookies, and `check --deploy` on prod settings."""

import os
import subprocess
import sys
import textwrap
from pathlib import Path

import pytest
from django.conf import settings
from django.test import Client
from pytest_django import Settings

from config import security
from tests import factories as f

pytestmark = pytest.mark.django_db

ROOT = Path(__file__).resolve().parent.parent


def _directives(policy: str) -> dict[str, list[str]]:
    out: dict[str, list[str]] = {}
    for part in policy.split(";"):
        name, *values = part.split()
        out[name] = values
    return out


class TestContentSecurityPolicy:
    @pytest.mark.parametrize(
        "path", ["/", "/no-such-page/", "/accounts/login/", "/cart/", "/admin/login/", "/healthz"]
    )
    def test_on_every_kind_of_response(self, client: Client, path: str) -> None:
        response = client.get(path)

        assert "Content-Security-Policy" in response
        assert response["Permissions-Policy"].startswith("camera=()")

    def test_scripts_and_styles_only_from_our_origin(self, client: Client) -> None:
        csp = _directives(client.get("/")["Content-Security-Policy"])

        # No 'unsafe-inline' or 'unsafe-eval' anywhere: templates have no inline code
        # (tests/test_ui.py), and htmx is told not to inject styles or eval (base.html).
        assert csp["script-src"] == ["'self'"]
        assert csp["style-src"] == ["'self'"]
        assert csp["default-src"] == ["'self'"]
        assert csp["object-src"] == ["'none'"]
        assert csp["frame-ancestors"] == ["'none'"]
        assert csp["base-uri"] == ["'self'"]

    def test_form_action_allows_the_payment_providers_redirect(self) -> None:
        csp = _directives(security.build_policy())

        assert csp["form-action"] == [
            "'self'",
            "https://sandbox.sslcommerz.com",
            "https://securepay.sslcommerz.com",
        ]

    def test_images_may_come_from_the_media_origin(self, settings: Settings) -> None:
        settings.S3_STORAGE_OPTIONS = {
            **settings.S3_STORAGE_OPTIONS,
            "custom_domain": "media.example.com/setu",
            "url_protocol": "https:",
        }

        assert _directives(security.build_policy())["img-src"] == [
            "'self'",
            "https://media.example.com",
        ]

    def test_no_media_domain_means_self_only(self, settings: Settings) -> None:
        settings.S3_STORAGE_OPTIONS = {**settings.S3_STORAGE_OPTIONS, "custom_domain": ""}

        assert _directives(security.build_policy())["img-src"] == ["'self'"]

    def test_htmx_is_configured_for_the_csp(self, client: Client) -> None:
        html = client.get("/").content.decode()

        assert '"includeIndicatorStyles": false' in html
        assert '"allowEval": false' in html


class TestOtherHeaders:
    def test_django_security_headers(self, client: Client) -> None:
        response = client.get("/")

        assert response["X-Frame-Options"] == "DENY"
        assert response["X-Content-Type-Options"] == "nosniff"
        assert response["Referrer-Policy"] == "same-origin"
        assert response["Cross-Origin-Opener-Policy"] == "same-origin"

    def test_session_cookie_is_httponly_and_lax(self, client: Client) -> None:
        user = f.UserFactory.create(email="cookie@example.com")
        user.set_password("pw-correct-horse-1")
        user.save()

        client.post(
            "/accounts/login/", {"email": "cookie@example.com", "password": "pw-correct-horse-1"}
        )

        cookie = client.cookies[settings.SESSION_COOKIE_NAME]
        assert cookie["httponly"]
        assert cookie["samesite"] == "Lax"


# --------------------------------------------------------------------------- prod settings
# Prod settings can't be loaded inside this test process (it runs config.settings.test), so a
# child process loads them with dummy values for every required variable.

PROD_ENV = {
    "DJANGO_SETTINGS_MODULE": "config.settings.prod",
    # Long enough for check --deploy (W009: 50+ characters, 5+ different ones); plainly a dummy.
    "DJANGO_SECRET_KEY": "prod-check-dummy-key-not-a-secret-" * 2,
    "DATABASE_URL": os.environ.get("DATABASE_URL", "postgres://setu:setu@localhost:5432/setu"),
    "REDIS_URL": os.environ.get("REDIS_URL", "redis://localhost:6379/0"),
    "DJANGO_ALLOWED_HOSTS": "shop.example.com,testserver",
    "TRUSTED_PROXY_COUNT": "1",
    "ONLINE_PAYMENT_PROVIDER": "sslcommerz",
    "SITE_URL": "https://shop.example.com",
    "S3_ENDPOINT_URL": "http://seaweedfs:8333",
    "S3_ACCESS_KEY": "dummy-access",
    "S3_SECRET_KEY": "dummy-secret",
    "MEDIA_DOMAIN": "shop.example.com/media",
}


def _run_prod(code: str) -> subprocess.CompletedProcess[str]:
    env = {k: v for k, v in os.environ.items() if not k.startswith(("DJANGO_", "OTEL_"))}
    env.update(PROD_ENV)
    return subprocess.run(  # noqa: S603 — fixed interpreter and script, no user input
        [sys.executable, "-c", textwrap.dedent(code)],
        cwd=ROOT,
        env=env,
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )


class TestProdSettings:
    def test_check_deploy_is_clean(self) -> None:
        result = _run_prod(
            """
            import django
            from django.core.management import call_command
            django.setup()
            call_command("check", deploy=True, fail_level="WARNING")
            """
        )

        assert result.returncode == 0, result.stderr
        assert "no issues" in result.stdout

    def test_https_redirect_hsts_and_probe_exemptions(self) -> None:
        result = _run_prod(
            """
            import django
            django.setup()
            from django.test import Client
            c = Client()
            r = c.get("/accounts/login/", HTTP_HOST="shop.example.com")
            print("plain", r.status_code, r["Location"])
            for path in ("/healthz", "/metrics"):
                print(path, c.get(path, HTTP_HOST="shop.example.com").status_code)
            s = c.get("/healthz", HTTP_HOST="shop.example.com", HTTP_X_FORWARDED_PROTO="https")
            print("hsts", s["Strict-Transport-Security"])
            """
        )

        assert result.returncode == 0, result.stderr
        out = result.stdout.splitlines()
        assert "plain 301 https://shop.example.com/accounts/login/" in out
        # The kubelet and Prometheus call over plain HTTP: no redirect for them.
        assert "/healthz 200" in out
        assert "/metrics 200" in out
        # One year, subdomains, no preload (owner decision 2026-12-01).
        assert "hsts max-age=31536000; includeSubDomains" in out

    def test_cookies_are_secure(self) -> None:
        result = _run_prod(
            """
            import django
            django.setup()
            from django.conf import settings as s
            print(s.SESSION_COOKIE_SECURE, s.CSRF_COOKIE_SECURE, s.SECURE_HSTS_PRELOAD, s.DEBUG)
            """
        )

        assert result.stdout.split() == ["True", "True", "False", "False"], result.stderr
