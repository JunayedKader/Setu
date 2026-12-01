"""Content-Security-Policy and Permissions-Policy headers (Phase 11, SPEC §4 Security).

Django 5.2 has no built-in CSP (6.0 adds one), so this is a small middleware of our own instead
of django-csp: one header built once from settings, no per-request work.

The policy is strict because the templates allow it: no inline `<script>`, `style=` or `on*=`
handlers anywhere (tests/test_ui.py guards that), so scripts and styles need only 'self'. That
means injected markup (XSS) can't run script even if escaping were ever missed somewhere.

- img-src: our origin plus the media origin (MEDIA_DOMAIN), for when product images are served
  from a different host than the shop (Azure Blob, Phase 18). `data:` isn't needed.
- form-action: our origin plus the payment providers' hosts. Browsers apply form-action to the
  redirect that follows a form POST, and checkout's "Place order" POST is answered with a
  redirect to the provider's hosted page; without its host, online payment would break.
- frame-ancestors 'none': nobody may frame the shop (clickjacking); X-Frame-Options DENY stays
  for old browsers.

Enforced in every environment, dev included, so a template that breaks the policy fails where
it's written, not in prod. Alternative not taken: report-only first (needs a report endpoint
and someone reading it).
"""

from collections.abc import Callable
from urllib.parse import urlsplit

from django.conf import settings
from django.http import HttpRequest, HttpResponse


def _origin(url: str) -> str | None:
    parts = urlsplit(url if "//" in url else f"//{url}")
    if not parts.netloc:
        return None
    scheme = parts.scheme or "https"
    return f"{scheme}://{parts.netloc}"


def build_policy() -> str:
    s3 = settings.S3_STORAGE_OPTIONS
    media = _origin(f"{s3['url_protocol']}//{s3['custom_domain']}") if s3["custom_domain"] else None
    img = ["'self'", *([media] if media else [])]
    forms = ["'self'", *settings.CSP_FORM_ACTION_EXTRA]
    directives = {
        "default-src": ["'self'"],
        "script-src": ["'self'"],
        "style-src": ["'self'"],
        "img-src": img,
        "font-src": ["'self'"],
        "connect-src": ["'self'"],  # HTMX requests go to our own origin only
        "object-src": ["'none'"],
        "base-uri": ["'self'"],
        "form-action": forms,
        "frame-ancestors": ["'none'"],
    }
    return "; ".join(
        f"{name} {' '.join(dict.fromkeys(values))}" for name, values in directives.items()
    )


# The shop uses none of these browser features; saying so stops injected or third-party code
# from asking for them.
PERMISSIONS_POLICY = "camera=(), microphone=(), geolocation=(), payment=(), usb=()"


class SecurityHeadersMiddleware:
    def __init__(self, get_response: Callable[[HttpRequest], HttpResponse]) -> None:
        self.get_response = get_response
        self.policy = build_policy()

    def __call__(self, request: HttpRequest) -> HttpResponse:
        response = self.get_response(request)
        # setdefault: a view may set a stricter policy of its own.
        response.headers.setdefault("Content-Security-Policy", self.policy)
        response.headers.setdefault("Permissions-Policy", PERMISSIONS_POLICY)
        return response
