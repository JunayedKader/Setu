"""Settings shared by every environment.

All configuration comes from environment variables (12-factor). dev.py, test.py and prod.py
only change what differs per environment; prod.py supplies no defaults for secrets.
"""

from pathlib import Path

import environ

from config.observability.logging import logging_config

BASE_DIR = Path(__file__).resolve().parent.parent.parent

env = environ.Env()

# --------------------------------------------------------------------------- core
SECRET_KEY = env.str("DJANGO_SECRET_KEY")
DEBUG = env.bool("DJANGO_DEBUG", default=False)
ALLOWED_HOSTS: list[str] = env.list("DJANGO_ALLOWED_HOSTS", default=[])
CSRF_TRUSTED_ORIGINS: list[str] = env.list("DJANGO_CSRF_TRUSTED_ORIGINS", default=[])

ROOT_URLCONF = "config.urls"
WSGI_APPLICATION = "config.wsgi.application"
DEFAULT_AUTO_FIELD = "django.db.models.BigAutoField"

# --------------------------------------------------------------------------- apps
DJANGO_APPS = [
    "django.contrib.admin",
    "django.contrib.auth",
    "django.contrib.contenttypes",
    "django.contrib.sessions",
    "django.contrib.messages",
    # Django's own widget templates, for the TemplatesSetting form renderer (FORM_RENDERER below).
    "django.forms",
    # Must come before staticfiles so runserver doesn't serve static files itself.
    "whitenoise.runserver_nostatic",
    "django.contrib.staticfiles",
]
THIRD_PARTY_APPS = [
    "rest_framework",
    # Request latency and status metrics for /metrics (Phase 11): config/observability/metrics.py
    "django_prometheus",
]
LOCAL_APPS = [
    "apps.accounts",
    "apps.catalog",
    "apps.cart",
    "apps.inventory",
    "apps.orders",
    "apps.payments",
    "apps.notifications",
    # Staff pages and the staff action log (Phase 9). An interface layer over the apps above.
    "apps.staff",
]
INSTALLED_APPS = DJANGO_APPS + THIRD_PARTY_APPS + LOCAL_APPS

MIDDLEWARE = [
    # Outermost: request ID in and out, and one access-log line per response (Phase 11).
    "config.observability.middleware.RequestIdMiddleware",
    # django-prometheus times everything between its Before (first) and After (last) halves.
    "django_prometheus.middleware.PrometheusBeforeMiddleware",
    "django.middleware.security.SecurityMiddleware",
    # CSP and Permissions-Policy on every response (Phase 11). See config/security.py.
    "config.security.SecurityHeadersMiddleware",
    "whitenoise.middleware.WhiteNoiseMiddleware",
    "django.contrib.sessions.middleware.SessionMiddleware",
    "django.middleware.common.CommonMiddleware",
    "django.middleware.csrf.CsrfViewMiddleware",
    "django.contrib.auth.middleware.AuthenticationMiddleware",
    "django.contrib.messages.middleware.MessageMiddleware",
    "django.middleware.clickjacking.XFrameOptionsMiddleware",
    "django_prometheus.middleware.PrometheusAfterMiddleware",
]

TEMPLATES = [
    {
        "BACKEND": "django.template.backends.django.DjangoTemplates",
        "DIRS": [BASE_DIR / "templates"],
        "APP_DIRS": True,
        "OPTIONS": {
            "context_processors": [
                "django.template.context_processors.request",
                "django.contrib.auth.context_processors.auth",
                "django.contrib.messages.context_processors.messages",
            ],
        },
    },
]
# Phase 8: every `{{ form }}` renders through templates/components/ (labels, help, errors).
# See config/forms.py.
FORM_RENDERER = "config.forms.SetuFormRenderer"

# --------------------------------------------------------------------------- data stores
# DATABASE_URL, e.g. postgres://setu:setu@postgres:5432/setu
DATABASES = {"default": env.db("DATABASE_URL")}
DATABASES["default"]["CONN_MAX_AGE"] = env.int("DB_CONN_MAX_AGE", default=60)
DATABASES["default"]["CONN_HEALTH_CHECKS"] = True

# REDIS_URL, e.g. redis://redis:6379/0 — used for cache, Celery and /readyz.
REDIS_URL = env.str("REDIS_URL")
CACHES = {
    "default": {
        "BACKEND": "django.core.cache.backends.redis.RedisCache",
        "LOCATION": REDIS_URL,
    }
}

# --------------------------------------------------------------------------- auth
# Custom user with email login. Set before the first migration: Django can't switch it later.
AUTH_USER_MODEL = "accounts.User"

LOGIN_URL = "accounts:login"
LOGIN_REDIRECT_URL = "accounts:account"
LOGOUT_REDIRECT_URL = "catalog:product_list"

# ACC-3: "remember me" keeps the session this long; without it the cookie ends with the browser.
SESSION_COOKIE_AGE = 14 * 24 * 60 * 60  # 2 weeks (Django's default, stated explicitly)

# ACC-4: password reset links expire after 1 hour.
PASSWORD_RESET_TIMEOUT = 60 * 60

# ACC-6: how many reverse proxies in front of Django append to X-Forwarded-For. The login rate
# limit uses it to find the real client IP. 0 = trust only REMOTE_ADDR (no proxy).
TRUSTED_PROXY_COUNT = env.int("TRUSTED_PROXY_COUNT", default=0)

AUTH_PASSWORD_VALIDATORS = [
    {"NAME": "django.contrib.auth.password_validation.UserAttributeSimilarityValidator"},
    {"NAME": "django.contrib.auth.password_validation.MinimumLengthValidator"},
    {"NAME": "django.contrib.auth.password_validation.CommonPasswordValidator"},
    {"NAME": "django.contrib.auth.password_validation.NumericPasswordValidator"},
]

# --------------------------------------------------------------------------- i18n / time
LANGUAGE_CODE = "en-us"
USE_I18N = False
USE_TZ = True  # store UTC
TIME_ZONE = "Asia/Dhaka"  # display time

# --------------------------------------------------------------------------- static files
STATIC_URL = "static/"
STATIC_ROOT = BASE_DIR / "staticfiles"
STATICFILES_DIRS = [BASE_DIR / "static"]

# --------------------------------------------------------------------------- media (uploads)
# Product images live in S3-compatible object storage (django-storages): SeaweedFS in Compose and
# on k3s. Django uploads with its own key; browsers read anonymously through the proxy at
# MEDIA_DOMAIN (nginx `/media/` → the bucket), so image URLs are plain and cacheable.
S3_STORAGE_OPTIONS = {
    "endpoint_url": env.str("S3_ENDPOINT_URL", default=""),  # e.g. http://seaweedfs:8333
    "access_key": env.str("S3_ACCESS_KEY", default=""),
    "secret_key": env.str("S3_SECRET_KEY", default=""),
    "bucket_name": env.str("S3_BUCKET", default="setu-media"),
    "region_name": "us-east-1",  # SeaweedFS ignores it, but boto3 needs one for signing
    "addressing_style": "path",  # http://host/bucket/key; no wildcard DNS needed
    "signature_version": "s3v4",
    "querystring_auth": False,  # public, unsigned URLs (the bucket is anonymous read-only)
    "file_overwrite": False,  # a name clash gets a new name; stored files never change
    "default_acl": None,  # access comes from the bucket's rules, not per-object ACLs
    "custom_domain": env.str("MEDIA_DOMAIN", default=""),  # e.g. localhost/media
    "url_protocol": env.str("MEDIA_URL_PROTOCOL", default="https:"),
}
STORAGES = {
    "default": {"BACKEND": "storages.backends.s3.S3Storage", "OPTIONS": S3_STORAGE_OPTIONS},
    "staticfiles": {"BACKEND": "whitenoise.storage.CompressedManifestStaticFilesStorage"},
}
MEDIA_URL = "/media/"

# --------------------------------------------------------------------------- payments
# HMAC secret for the `fake` provider's webhooks. Empty means the fake provider rejects every
# webhook, which is what prod gets unless someone sets it on purpose.
FAKE_PAYMENT_WEBHOOK_SECRET = env.str("FAKE_PAYMENT_WEBHOOK_SECRET", default="")
# Which provider checkout's "online payment" uses: `fake` (dev/tests) or `sslcommerz`.
ONLINE_PAYMENT_PROVIDER = env.str("ONLINE_PAYMENT_PROVIDER", default="fake")
# Public base URL of the shop, e.g. https://shop.example.com. Providers get absolute return and
# IPN URLs built from it; locally, set it to a tunnel URL to receive sandbox IPNs.
SITE_URL = env.str("SITE_URL", default="http://localhost")
# SSLCommerz store credentials (sandbox ones from developer.sslcommerz.com). Empty = not
# configured: starting a payment fails cleanly and every IPN is rejected.
SSLCOMMERZ_STORE_ID = env.str("SSLCOMMERZ_STORE_ID", default="")
SSLCOMMERZ_STORE_PASSWORD = env.str("SSLCOMMERZ_STORE_PASSWORD", default="")
SSLCOMMERZ_SANDBOX = env.bool("SSLCOMMERZ_SANDBOX", default=True)

# --------------------------------------------------------------------------- email
EMAIL_BACKEND = env.str("EMAIL_BACKEND", default="django.core.mail.backends.smtp.EmailBackend")
EMAIL_HOST = env.str("EMAIL_HOST", default="localhost")
EMAIL_PORT = env.int("EMAIL_PORT", default=25)
# Seconds before a silent SMTP server raises (OSError), so the Celery task retries (NTF-2)
# instead of blocking a worker forever.
EMAIL_TIMEOUT = env.int("EMAIL_TIMEOUT", default=10)
DEFAULT_FROM_EMAIL = env.str("DEFAULT_FROM_EMAIL", default="Setu <no-reply@setu.local>")

# --------------------------------------------------------------------------- celery
CELERY_BROKER_URL = env.str("CELERY_BROKER_URL", default=REDIS_URL)
CELERY_RESULT_BACKEND = None  # tasks report via the DB, not a result backend
CELERY_TIMEZONE = "UTC"
CELERY_TASK_ACKS_LATE = True
CELERY_WORKER_PREFETCH_MULTIPLIER = 1
# Celery's default queue name, stated so /metrics knows which Redis list to measure.
CELERY_TASK_DEFAULT_QUEUE = "celery"
# Keep our LOGGING (JSON) for worker and task lines instead of Celery's own root handler.
CELERY_WORKER_HIJACK_ROOT_LOGGER = False
CELERY_BEAT_SCHEDULE: dict[str, dict[str, object]] = {
    # INV-2 / INV-5: expire online orders unpaid after 15 min and cancel COD orders not
    # confirmed within 24 h, releasing their stock. Every minute, so stock comes back at most
    # a minute late; the job is idempotent and cheap when nothing has expired (one index scan).
    "expire-reservations": {
        "task": "apps.orders.tasks.expire_reservations",
        "schedule": 60.0,
    },
    # PAY-7: every 10 minutes, ask the provider about payments pending for more than 5 minutes
    # (a lost IPN), and close pending payments whose order ended.
    "reconcile-payments": {
        "task": "apps.payments.tasks.reconcile_payments",
        "schedule": 600.0,
    },
}

# --------------------------------------------------------------------------- DRF
REST_FRAMEWORK = {
    "DEFAULT_PERMISSION_CLASSES": ["rest_framework.permissions.IsAuthenticated"],
}

# --------------------------------------------------------------------------- health checks
# Seconds /readyz waits for each dependency before reporting it down.
READINESS_TIMEOUT_SECONDS = env.float("READINESS_TIMEOUT_SECONDS", default=1.0)

# --------------------------------------------------------------------------- logging
# One JSON object per line with the request ID and trace IDs (Phase 11, SPEC §4).
# LOG_FORMAT=text gives plain lines instead, for reading logs by eye.
LOG_FORMAT = env.str("LOG_FORMAT", default="json")
LOGGING = logging_config(log_format=LOG_FORMAT, level=env.str("LOG_LEVEL", default="INFO"))

# --------------------------------------------------------------------------- security headers
# Hosts the browser may be redirected to after a form POST, besides our own (CSP form-action,
# config/security.py): checkout sends the customer on to the payment provider's hosted page.
# SSLCommerz sandbox and live; extend when another provider is added.
CSP_FORM_ACTION_EXTRA: list[str] = env.list(
    "CSP_FORM_ACTION_EXTRA",
    default=["https://sandbox.sslcommerz.com", "https://securepay.sslcommerz.com"],
)
# Already Django's defaults, stated because Phase 11 relies on them: nosniff, same-origin
# referrers, same-origin opener, X-Frame-Options DENY.
SECURE_CONTENT_TYPE_NOSNIFF = True
SECURE_REFERRER_POLICY = "same-origin"
SECURE_CROSS_ORIGIN_OPENER_POLICY = "same-origin"
X_FRAME_OPTIONS = "DENY"
SESSION_COOKIE_HTTPONLY = True
SESSION_COOKIE_SAMESITE = "Lax"
CSRF_COOKIE_SAMESITE = "Lax"

# --------------------------------------------------------------------------- metrics
# The migrations gauges would query the database when the app starts; not needed.
PROMETHEUS_EXPORT_MIGRATIONS = False
# Upper bounds (seconds) of the request-latency histogram. Prometheus only knows how many requests
# fell under each bound and estimates p95 in between, so the target needs a bound of its own: 0.3 is
# SPEC §4's "p95 < 300 ms" (django-prometheus's defaults jump from 0.25 to 0.5). Nothing above 30:
# Gunicorn kills a request at 30 s. Every bound is one more time series per view and pod.
PROMETHEUS_LATENCY_BUCKETS = (
    0.01,
    0.025,
    0.05,
    0.075,
    0.1,
    0.2,
    0.3,
    0.5,
    0.75,
    1.0,
    2.5,
    5.0,
    10.0,
    30.0,
    float("inf"),
)
