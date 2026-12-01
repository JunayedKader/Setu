"""Fixed-window rate limits in the Django cache (Redis, shared by every web pod). Phase 11.

The counter code that Phase 2 wrote for login (ACC-6) lives here now, shared by every limit:
login (apps/accounts/ratelimit.py keeps its rules), placing an order, payment webhooks, and the
password-reset and resend-verification emails (SPEC §4: "rate limits on login and checkout").

How a limit works: the first hit in a window creates a counter with the window as its TTL;
later hits increment it atomically (Redis INCR), so parallel requests each get their own number
and can't all slip under the limit. At worst about twice the limit gets through across a window
edge, which is fine for abuse protection. Alternative not taken: django-ratelimit (another
dependency for ~40 lines).

Limits per IP are loose on purpose: many mobile users in Bangladesh share one public IP behind
their carrier's NAT. The tight limits are per session, account or email.
"""

import hashlib
from collections.abc import Callable
from dataclasses import dataclass
from functools import wraps
from typing import Any

from django.conf import settings
from django.core.cache import cache
from django.http import HttpRequest, HttpResponse, JsonResponse
from django.shortcuts import render


@dataclass(frozen=True)
class Limit:
    name: str  # part of the cache key, e.g. "checkout:ip"
    limit: int  # hits allowed per window
    window_seconds: int


def hit(key: str, window_seconds: int) -> int:
    """Count one hit in the key's window and return the new count."""
    cache.add(key, 0, timeout=window_seconds)  # no-op if the window already started
    try:
        return cache.incr(key)
    except ValueError:  # the key expired between add() and incr(): start a new window
        cache.set(key, 1, timeout=window_seconds)
        return 1


def _key(limit: Limit, ident: str) -> str:
    # Hashed, so no emails or session keys sit in Redis in the clear.
    return f"rl:{limit.name}:{hashlib.sha256(ident.encode()).hexdigest()}"


def allow(limit: Limit, ident: str) -> bool:
    """Count this hit; False once `ident` is over the limit in the current window."""
    return hit(_key(limit, ident), limit.window_seconds) <= limit.limit


def reset(limit: Limit, ident: str) -> None:
    cache.delete(_key(limit, ident))


def client_ip(request: HttpRequest) -> str:
    """The client's IP, trusting X-Forwarded-For only as far as our own proxies.

    Each trusted proxy (nginx in Compose; the gateway on k8s) appends the address it saw, so with
    N trusted proxies the client is the Nth entry from the right. Anything further left was sent
    by the client and could be forged. With 0, REMOTE_ADDR is used as is.
    """
    remote = str(request.META.get("REMOTE_ADDR", ""))
    trusted: int = settings.TRUSTED_PROXY_COUNT
    if trusted <= 0:
        return remote
    forwarded = [p.strip() for p in str(request.META.get("HTTP_X_FORWARDED_FOR", "")).split(",")]
    forwarded = [p for p in forwarded if p]
    if len(forwarded) < trusted:
        return remote
    return forwarded[-trusted]


def session_or_user(request: HttpRequest) -> str | None:
    """Who is acting: the account if logged in, else the session; None without a session yet."""
    if request.user.is_authenticated:
        return f"user:{request.user.pk}"
    key = request.session.session_key
    return f"session:{key}" if key else None


# --------------------------------------------------------------------------- view decorator

View = Callable[..., HttpResponse]


def limit_posts(
    *,
    rules: list[tuple[Limit, Callable[[HttpRequest], str | None]]],
    refused: Callable[[HttpRequest, Limit], HttpResponse],
) -> Callable[[View], View]:
    """Apply limits to a view's POSTs (GETs pass untouched).

    `rules` pairs each limit with a function that names who is hitting it (an IP, a session...);
    a rule whose function returns None is skipped. Every rule is counted, even after one refuses,
    so a client that keeps hammering stays over every limit it's hitting.
    """

    def decorator(view: View) -> View:
        @wraps(view)
        def wrapper(request: HttpRequest, *args: Any, **kwargs: Any) -> HttpResponse:
            if request.method == "POST":
                over: Limit | None = None
                for limit, who in rules:
                    ident = who(request)
                    if ident is not None and not allow(limit, ident) and over is None:
                        over = limit
                if over is not None:
                    response = refused(request, over)
                    response["Retry-After"] = str(over.window_seconds)
                    return response
            return view(request, *args, **kwargs)

        return wrapper

    return decorator


# --------------------------------------------------------------------------- the limits
# Owner decision 2026-12-01 (Phase 11). Login and the account emails: apps/accounts/ratelimit.py.

TEN_MINUTES = 10 * 60

# Placing an order (checkout's review POST) and the payment page's "Try again": both create an
# order or a payment and may call the provider, so they share one budget.
CHECKOUT_ACTOR = Limit("checkout:actor", 5, TEN_MINUTES)
CHECKOUT_IP = Limit("checkout:ip", 30, TEN_MINUTES)

# Payment webhooks / IPNs, per provider and IP. A genuine IPN refused here isn't lost: PAY-7's
# reconciliation asks the provider about every payment still pending after 5 minutes.
WEBHOOK_IP = Limit("webhook:ip", 120, 60)


def _too_many_page(request: HttpRequest, limit: Limit) -> HttpResponse:
    minutes = max(1, limit.window_seconds // 60)
    return render(request, "429.html", {"minutes": minutes}, status=429)


def _webhook_refused(request: HttpRequest, limit: Limit) -> HttpResponse:
    # Before the body is read and before any PaymentEvent row is written, so a flood can't grow
    # the table.
    return JsonResponse({"status": "rate_limited"}, status=429)


def _provider_and_ip(request: HttpRequest) -> str:
    provider = request.resolver_match.kwargs.get("provider", "") if request.resolver_match else ""
    return f"{provider}:{client_ip(request)}"


checkout_limited = limit_posts(
    rules=[(CHECKOUT_ACTOR, session_or_user), (CHECKOUT_IP, client_ip)],
    refused=_too_many_page,
)
webhook_limited = limit_posts(rules=[(WEBHOOK_IP, _provider_and_ip)], refused=_webhook_refused)
