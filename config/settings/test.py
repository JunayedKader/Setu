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

FAKE_PAYMENT_WEBHOOK_SECRET = "test-only-fake-webhook-secret"  # noqa: S105 — dummy, tests only

# Run Celery tasks inline so tests don't need a worker.
CELERY_TASK_ALWAYS_EAGER = True
CELERY_TASK_EAGER_PROPAGATES = True

STORAGES = {
    "default": {"BACKEND": "django.core.files.storage.InMemoryStorage"},
    "staticfiles": {"BACKEND": "django.contrib.staticfiles.storage.StaticFilesStorage"},
}
