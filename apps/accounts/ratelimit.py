"""Login rate limits (ACC-6), kept in the Django cache (Redis, shared by every web pod).

- Per account: 5 *failed* attempts per 15 minutes. Once reached, the account can't log in until
  the window ends, even with the right password. A successful login or a password reset clears
  the counter.
- Per IP: 5 attempts (failed or not) per minute.

Fixed windows: the first hit starts a counter with a TTL; later hits increment it. Simpler than
a sliding window and good enough for brute-force protection — at worst ~2x the limit straddles
a window edge. Emails are hashed in cache keys so no addresses sit in Redis.
Alternative not taken: django-axes (another dependency, DB-backed counters).
"""

import hashlib

from django.conf import settings
from django.core.cache import cache
from django.http import HttpRequest

ACCOUNT_LIMIT = 5
ACCOUNT_WINDOW_SECONDS = 15 * 60
IP_LIMIT = 5
IP_WINDOW_SECONDS = 60


def _account_key(email: str) -> str:
    digest = hashlib.sha256(email.strip().lower().encode()).hexdigest()
    return f"login:fail:acct:{digest}"


def _ip_key(ip: str) -> str:
    return f"login:try:ip:{ip}"


def _hit(key: str, window_seconds: int) -> int:
    """Count one hit in the key's window and return the new count."""
    cache.add(key, 0, timeout=window_seconds)  # no-op if the window already started
    try:
        return cache.incr(key)
    except ValueError:  # the key expired between add() and incr(): start a new window
        cache.set(key, 1, timeout=window_seconds)
        return 1


def allow_ip_attempt(ip: str) -> bool:
    """Count this attempt for the IP; False once it's over the per-minute limit."""
    return _hit(_ip_key(ip), IP_WINDOW_SECONDS) <= IP_LIMIT


def allow_account_attempt(email: str) -> bool:
    """Count this attempt for the account; False once over the limit.

    Counting before the password check (not after a failure) is what makes the limit hold under
    concurrency: each request gets its own number from the atomic increment. The caller resets
    the counter on success, so only failures add up. Blocked attempts keep counting but don't
    extend the window (INCR keeps the key's TTL).
    """
    return _hit(_account_key(email), ACCOUNT_WINDOW_SECONDS) <= ACCOUNT_LIMIT


def reset_account(email: str) -> None:
    cache.delete(_account_key(email))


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
