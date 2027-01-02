"""Hides secrets in web addresses before they reach the logs (Loki) or the traces (Tempo).

Some of the shop's links work like a key: whoever has the link gets in. The email confirmation, the
password reset and a guest's order page all carry such a token in the path. Logs and traces are
kept for days and are read by more people than the customer who got the link, so the token is
replaced by ***.

A new link of this kind must be added to _SECRET_LINK. tests/test_redact.py fails if one is missing.
"""

import re
from urllib.parse import urlsplit

# Group 1 is kept, the path segment after it is the secret. It ends at the next slash, or at a
# character that can't be part of it, because the address may sit in the middle of a log line.
_SECRET_LINK = re.compile(
    r"(/accounts/verify/(?!resend/)"  # verify/resend/ is an ordinary page
    r"|/accounts/password-reset/[^/\s]+/"  # password-reset/<user>/<token>/
    r"|/orders/link/)"
    r"[^/\s\"'<>?&\\]+"
)


def hide_secret_links(text: str) -> str:
    return _SECRET_LINK.sub(r"\1***", text)


def without_query(url: str) -> str:
    """Only scheme, host and path: a payment provider's password travels in the query string."""
    parts = urlsplit(url)
    host = parts.netloc.rpartition("@")[2]  # user:password@host
    return parts._replace(netloc=host, query="", fragment="").geturl()
