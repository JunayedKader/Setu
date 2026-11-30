"""Local development (Docker Compose). Values come from .env via docker compose."""

from .base import *  # noqa: F403
from .base import INSTALLED_APPS, S3_STORAGE_OPTIONS, env

DEBUG = env.bool("DJANGO_DEBUG", default=True)

# Dev-only tooling (installed from the uv dev group, never in prod): `graph_models` for `make erd`.
INSTALLED_APPS = [*INSTALLED_APPS, "django_extensions"]

FAKE_PAYMENT_WEBHOOK_SECRET = env.str(
    "FAKE_PAYMENT_WEBHOOK_SECRET", default="dev-only-fake-webhook-secret"
)
# `.trycloudflare.com`: the optional tunnel (Compose profile `tunnel`) that brings SSLCommerz
# sandbox IPNs and return redirects to this laptop.
ALLOWED_HOSTS = env.list(
    "DJANGO_ALLOWED_HOSTS", default=["localhost", "127.0.0.1", "web", ".trycloudflare.com"]
)

# In Compose every request comes through nginx, which appends the client IP to X-Forwarded-For.
TRUSTED_PROXY_COUNT = env.int("TRUSTED_PROXY_COUNT", default=1)

# All mail goes to Mailpit (NTF-3); its UI is on http://localhost:8025.
EMAIL_HOST = env.str("EMAIL_HOST", default="mailpit")
EMAIL_PORT = env.int("EMAIL_PORT", default=1025)

# Uploads go to SeaweedFS in Compose. The dummy keys match the fallbacks in docker-compose.yml,
# so a .env created before Phase 3 still works.
S3_STORAGE_OPTIONS = {
    **S3_STORAGE_OPTIONS,
    "endpoint_url": env.str("S3_ENDPOINT_URL", default="http://seaweedfs:8333"),
    "access_key": env.str("S3_ACCESS_KEY", default="dev-only-s3-access-key"),
    "secret_key": env.str("S3_SECRET_KEY", default="dev-only-s3-secret-key"),
    "custom_domain": env.str("MEDIA_DOMAIN", default="localhost/media"),
    "url_protocol": env.str("MEDIA_URL_PROTOCOL", default="http:"),  # no TLS in local dev
}
# Plain static storage in dev: no need to run collectstatic before every start.
STORAGES = {
    "default": {"BACKEND": "storages.backends.s3.S3Storage", "OPTIONS": S3_STORAGE_OPTIONS},
    "staticfiles": {"BACKEND": "django.contrib.staticfiles.storage.StaticFilesStorage"},
}
