"""Production. Every value comes from the environment; required ones have no default.

Full hardening (HSTS, CSP, secure cookies, `check --deploy` clean) lands in Phase 10.
"""

from .base import *  # noqa: F403
from .base import S3_STORAGE_OPTIONS, env

DEBUG = False
ALLOWED_HOSTS = env.list("DJANGO_ALLOWED_HOSTS")  # required: no default

# TLS terminates at the proxy/gateway in front of the app.
SECURE_PROXY_SSL_HEADER = ("HTTP_X_FORWARDED_PROTO", "https")
SESSION_COOKIE_SECURE = True
CSRF_COOKIE_SECURE = True

# Required: behind the gateway, REMOTE_ADDR is the gateway for every request, so the default of 0
# would put all visitors in one login rate-limit bucket (ACC-6). Usually 1 on Kubernetes.
TRUSTED_PROXY_COUNT = env.int("TRUSTED_PROXY_COUNT")

# Payments: required, no defaults (a silent `fake` default in prod would take no money).
ONLINE_PAYMENT_PROVIDER = env.str("ONLINE_PAYMENT_PROVIDER")
SITE_URL = env.str("SITE_URL")

# Object storage: required, no defaults.
S3_STORAGE_OPTIONS = {
    **S3_STORAGE_OPTIONS,
    "endpoint_url": env.str("S3_ENDPOINT_URL"),
    "access_key": env.str("S3_ACCESS_KEY"),
    "secret_key": env.str("S3_SECRET_KEY"),
    "custom_domain": env.str("MEDIA_DOMAIN"),
}
STORAGES = {
    "default": {"BACKEND": "storages.backends.s3.S3Storage", "OPTIONS": S3_STORAGE_OPTIONS},
    "staticfiles": {"BACKEND": "whitenoise.storage.CompressedManifestStaticFilesStorage"},
}
