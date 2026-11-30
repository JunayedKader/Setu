"""Read queries for this context.

Other apps read through these functions; they never touch this app's models directly.
"""

from django.db.models import QuerySet

from apps.accounts.models import Address, User

# Re-exported so other apps (orders' checkout form) can validate BD phone numbers through this
# app's public surface, as CLAUDE.md's module-boundary rule requires.
from apps.accounts.validators import bd_phone as bd_phone


def email_taken(email: str) -> bool:
    return User.objects.filter(email__iexact=email.strip()).exists()


def can_place_order(user_id: int) -> bool:
    """ACC-2: only active customers with a verified email may place orders."""
    return User.objects.filter(pk=user_id, is_active=True, email_verified=True).exists()


def addresses_for(user_id: int) -> QuerySet[Address]:
    """The user's address book: default first, then newest first."""
    return Address.objects.filter(user_id=user_id).order_by("-is_default", "-created_at", "-pk")


def address_for(*, user_id: int, address_id: int) -> Address | None:
    return Address.objects.filter(user_id=user_id, pk=address_id).first()


def checkout_defaults(user_id: int) -> dict[str, str]:
    """Initial checkout values for a logged-in customer: account email + default address."""
    user = User.objects.filter(pk=user_id).first()
    if user is None:
        return {}
    initial = {"email": user.email}
    default = Address.objects.filter(user_id=user_id, is_default=True).first()
    if default is not None:
        initial.update(
            name=default.name,
            phone=default.phone,
            address_line=default.address_line,
            area=default.area,
            district=default.district,
        )
    return initial
