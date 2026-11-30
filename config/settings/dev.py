"""Local development (Docker Compose). Values come from .env via docker compose."""

from .base import *  # noqa: F403
from .base import INSTALLED_APPS, env

DEBUG = env.bool("DJANGO_DEBUG", default=True)

# Dev-only tooling (installed from the uv dev group, never in prod): `graph_models` for `make erd`.
INSTALLED_APPS = [*INSTALLED_APPS, "django_extensions"]

FAKE_PAYMENT_WEBHOOK_SECRET = env.str(
    "FAKE_PAYMENT_WEBHOOK_SECRET", default="dev-only-fake-webhook-secret"
)
ALLOWED_HOSTS = env.list("DJANGO_ALLOWED_HOSTS", default=["localhost", "127.0.0.1", "web"])

# In Compose every request comes through nginx, which appends the client IP to X-Forwarded-For.
TRUSTED_PROXY_COUNT = env.int("TRUSTED_PROXY_COUNT", default=1)

# All mail goes to Mailpit (NTF-3); its UI is on http://localhost:8025.
EMAIL_HOST = env.str("EMAIL_HOST", default="mailpit")
EMAIL_PORT = env.int("EMAIL_PORT", default=1025)

# Plain storage in dev: no need to run collectstatic before every start.
STORAGES = {
    "default": {"BACKEND": "django.core.files.storage.FileSystemStorage"},
    "staticfiles": {"BACKEND": "django.contrib.staticfiles.storage.StaticFilesStorage"},
}
