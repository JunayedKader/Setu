"""Production. Every value comes from the environment; required ones have no default.

Full hardening (HSTS, CSP, secure cookies, `check --deploy` clean) lands in Phase 10.
"""

from .base import *  # noqa: F403
from .base import env

DEBUG = False
ALLOWED_HOSTS = env.list("DJANGO_ALLOWED_HOSTS")  # required: no default

# TLS terminates at the proxy/gateway in front of the app.
SECURE_PROXY_SSL_HEADER = ("HTTP_X_FORWARDED_PROTO", "https")
SESSION_COOKIE_SECURE = True
CSRF_COOKIE_SECURE = True

# Required: behind the gateway, REMOTE_ADDR is the gateway for every request, so the default of 0
# would put all visitors in one login rate-limit bucket (ACC-6). Usually 1 on Kubernetes.
TRUSTED_PROXY_COUNT = env.int("TRUSTED_PROXY_COUNT")
