"""Account rate limits, on the shared counters in config/ratelimit.py.

Login (ACC-6, Phase 2):
- Per account: 5 *failed* attempts per 15 minutes. Once reached, the account can't log in until
  the window ends, even with the right password. A successful login or a password reset clears
  the counter.
- Per IP: 5 attempts (failed or not) per minute.

Emails we send on request (Phase 11, owner decision 2026-12-01), so nobody can flood an inbox:
- Password-reset request: 3 per hour per email address, 10 per hour per IP.
- Resend verification: 3 per hour per account, 10 per hour per IP.

Emails are hashed in cache keys (config.ratelimit), so no addresses sit in Redis.
Alternative not taken: django-axes (another dependency, DB-backed counters).
"""

from config import ratelimit
from config.ratelimit import client_ip

__all__ = [
    "ACCOUNT_LIMIT",
    "IP_LIMIT",
    "allow_account_attempt",
    "allow_ip_attempt",
    "allow_password_reset",
    "allow_resend_verification",
    "client_ip",
    "reset_account",
]

ACCOUNT_LIMIT = 5
ACCOUNT_WINDOW_SECONDS = 15 * 60
IP_LIMIT = 5
IP_WINDOW_SECONDS = 60

LOGIN_ACCOUNT = ratelimit.Limit("login:acct", ACCOUNT_LIMIT, ACCOUNT_WINDOW_SECONDS)
LOGIN_IP = ratelimit.Limit("login:ip", IP_LIMIT, IP_WINDOW_SECONDS)

HOUR = 60 * 60
RESET_EMAIL = ratelimit.Limit("reset:email", 3, HOUR)
RESET_IP = ratelimit.Limit("reset:ip", 10, HOUR)
RESEND_ACCOUNT = ratelimit.Limit("resend:acct", 3, HOUR)
RESEND_IP = ratelimit.Limit("resend:ip", 10, HOUR)


def _email(email: str) -> str:
    return email.strip().lower()


def allow_ip_attempt(ip: str) -> bool:
    """Count this login attempt for the IP; False once it's over the per-minute limit."""
    return ratelimit.allow(LOGIN_IP, ip)


def allow_account_attempt(email: str) -> bool:
    """Count this attempt for the account; False once over the limit.

    Counting before the password check (not after a failure) is what makes the limit hold under
    concurrency: each request gets its own number from the atomic increment. The caller resets
    the counter on success, so only failures add up. Blocked attempts keep counting but don't
    extend the window (INCR keeps the key's TTL).
    """
    return ratelimit.allow(LOGIN_ACCOUNT, _email(email))


def reset_account(email: str) -> None:
    ratelimit.reset(LOGIN_ACCOUNT, _email(email))


def allow_password_reset(*, email: str, ip: str) -> bool:
    """Count one reset request against both limits; False if either is over."""
    by_email = ratelimit.allow(RESET_EMAIL, _email(email))
    by_ip = ratelimit.allow(RESET_IP, ip)
    return by_email and by_ip


def allow_resend_verification(*, user_id: int, ip: str) -> bool:
    by_account = ratelimit.allow(RESEND_ACCOUNT, str(user_id))
    by_ip = ratelimit.allow(RESEND_IP, ip)
    return by_account and by_ip
