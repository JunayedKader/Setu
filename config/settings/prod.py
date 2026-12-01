"""Production. Every value comes from the environment; required ones have no default.

Phase 11 hardening: HTTPS only, HSTS, secure cookies; `manage.py check --deploy` passes with
`--fail-level WARNING` (CI and tests/test_security_settings.py run it).
"""

from .base import *  # noqa: F403
from .base import S3_STORAGE_OPTIONS, env

DEBUG = False
ALLOWED_HOSTS = env.list("DJANGO_ALLOWED_HOSTS")  # required: no default

# --------------------------------------------------------------------------- HTTPS
# TLS terminates at the proxy/gateway in front of the app, which tells us the original scheme.
SECURE_PROXY_SSL_HEADER = ("HTTP_X_FORWARDED_PROTO", "https")
# Plain-HTTP requests get a redirect to https://. Not the probe and scrape paths: the kubelet
# and Prometheus call the pod directly over HTTP, and a 301 would fail every probe.
SECURE_SSL_REDIRECT = env.bool("SECURE_SSL_REDIRECT", default=True)
SECURE_REDIRECT_EXEMPT = [r"^healthz$", r"^readyz$", r"^metrics$"]

# HSTS: browsers that saw the header use HTTPS only, for a year, on subdomains too.
# Owner decision 2026-12-01: no `preload`. Getting onto the browsers' built-in preload list is
# hard to undo, and a portfolio domain may be dropped later. Its check (W021) is silenced below
# for that reason only. Set SECURE_HSTS_SECONDS lower (e.g. 300) when first trying a new domain.
SECURE_HSTS_SECONDS = env.int("SECURE_HSTS_SECONDS", default=60 * 60 * 24 * 365)
SECURE_HSTS_INCLUDE_SUBDOMAINS = True
SECURE_HSTS_PRELOAD = False
SILENCED_SYSTEM_CHECKS = ["security.W021"]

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
