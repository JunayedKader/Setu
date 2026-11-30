"""Signed order links (ORD-8): how a guest reaches their order from an email.

The token is the order number signed with SECRET_KEY (django.core.signing), so it can't be
guessed or made up from an order number. It doesn't expire (owner decision): it is the guest's
only way back to the order, and the page only allows cancelling while the order awaits payment
or confirmation. Changing SECRET_KEY invalidates every link.
"""

from django.core import signing

_SALT = "orders.link"


def make_token(number: str) -> str:
    return signing.dumps(number, salt=_SALT)


def number_from_token(token: str) -> str | None:
    """The order number a token was made for, or None if it's forged or damaged."""
    try:
        value = signing.loads(token, salt=_SALT)
    except signing.BadSignature:
        return None
    return value if isinstance(value, str) else None
