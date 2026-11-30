"""Test settings: real Postgres and Redis (from env), everything else fast and local."""

import os

# Defaults so pytest works with no .env: inside Compose the env already points at the
# postgres/redis services; in CI the workflow sets these to the service containers.
os.environ.setdefault("DJANGO_SECRET_KEY", "test-only-not-a-secret")
os.environ.setdefault("DATABASE_URL", "postgres://setu:setu@localhost:5432/setu")
os.environ.setdefault("REDIS_URL", "redis://localhost:6379/0")

from .base import *  # noqa: F403

DEBUG = False
ALLOWED_HOSTS = ["testserver", "localhost"]

PASSWORD_HASHERS = ["django.contrib.auth.hashers.MD5PasswordHasher"]  # speed, tests only
EMAIL_BACKEND = "django.core.mail.backends.locmem.EmailBackend"

# Local-memory cache, cleared before every test (tests/conftest.py). The Redis cache would share
# db 0 with the dev stack and the Celery broker, so clearing it there would wipe their data.
# /readyz tests still hit real Redis: they use their own redis-py client, not the cache.
CACHES = {"default": {"BACKEND": "django.core.cache.backends.locmem.LocMemCache"}}
TRUSTED_PROXY_COUNT = 0

FAKE_PAYMENT_WEBHOOK_SECRET = "test-only-fake-webhook-secret"  # noqa: S105 — dummy, tests only
ONLINE_PAYMENT_PROVIDER = "fake"
SITE_URL = "http://testserver"
# Dummy store: tests never reach SSLCommerz (tests/test_payments_sslcommerz.py fakes the HTTP).
SSLCOMMERZ_STORE_ID = "test-store"
SSLCOMMERZ_STORE_PASSWORD = "test-store-password"  # noqa: S105 — dummy, tests only
SSLCOMMERZ_SANDBOX = True

# Run Celery tasks inline so tests don't need a worker.
CELERY_TASK_ALWAYS_EAGER = True
CELERY_TASK_EAGER_PROPAGATES = True

STORAGES = {
    "default": {"BACKEND": "django.core.files.storage.InMemoryStorage"},
    "staticfiles": {"BACKEND": "django.contrib.staticfiles.storage.StaticFilesStorage"},
}
