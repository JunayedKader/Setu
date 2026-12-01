"""Business logic (all writes) for this context.

Other apps call these functions; they never touch this app's models directly.
"""

from dataclasses import dataclass
from datetime import timedelta

from django.contrib.auth import authenticate
from django.contrib.auth.tokens import default_token_generator
from django.core import signing
from django.db import IntegrityError, transaction
from django.http import HttpRequest
from django.urls import reverse
from django.utils.encoding import force_bytes
from django.utils.http import urlsafe_base64_encode

from apps.accounts import ratelimit
from apps.accounts.models import Address, User
from apps.notifications import services as notifications

# ACC-2: verification links are signed (not stored) and expire after 3 days (PLAN.md decision).
VERIFY_SALT = "apps.accounts.verify-email"
VERIFICATION_MAX_AGE = timedelta(days=3)


class EmailTaken(Exception):
    """Another account already uses this email (case-insensitive, ACC-1)."""


class InvalidVerificationLink(Exception):
    """The verification link is malformed, tampered with, expired, or for a changed email."""


class InvalidCredentials(Exception):
    """Wrong email or password. Deliberately says nothing about which."""


class LoginRateLimited(Exception):
    """Too many attempts for this account or from this IP (ACC-6)."""


class EmailRateLimited(Exception):
    """Too many reset or verification emails asked for this address or from this IP (Phase 11)."""


class AddressNotFound(Exception):
    """No such address in this user's address book."""


def normalize_email(email: str) -> str:
    return email.strip().lower()


def _absolute(base_url: str, path: str) -> str:
    return base_url.rstrip("/") + path


# --------------------------------------------------------------------------- registration (ACC-1/2)


@transaction.atomic
def register(*, email: str, password: str, base_url: str) -> User:
    """Create a customer account and email a verification link. Raises EmailTaken.

    The password must already have passed Django's validators (the form does that, because
    it needs to show the errors next to the field).
    """
    email = normalize_email(email)
    if User.objects.filter(email__iexact=email).exists():
        raise EmailTaken(email)
    try:
        # Savepoint, so a lost race on the unique constraint leaves the transaction usable.
        with transaction.atomic():
            user = User.objects.create_user(email=email, password=password)
    except IntegrityError as exc:  # two sign-ups for the same email at once
        raise EmailTaken(email) from exc
    send_verification(user=user, base_url=base_url)
    return user


def make_verification_token(user: User) -> str:
    # The email is part of the signed value, so a link stops working if the email changes.
    return signing.dumps({"uid": user.pk, "email": user.email}, salt=VERIFY_SALT, compress=True)


def send_verification(*, user: User, base_url: str) -> None:
    token = make_verification_token(user)
    url = _absolute(base_url, reverse("accounts:verify_email", kwargs={"token": token}))
    notifications.send_email(to=user.email, template="verify_email", context={"url": url})


def resend_verification(*, user: User, base_url: str, ip: str) -> None:
    """The account page's "resend" button. Raises EmailRateLimited past 3 an hour (Phase 11)."""
    if not ratelimit.allow_resend_verification(user_id=user.pk, ip=ip):
        raise EmailRateLimited
    send_verification(user=user, base_url=base_url)


@transaction.atomic
def verify_email(*, token: str) -> User:
    """Mark the account verified. Using a valid link twice is harmless; it just stays verified."""
    try:
        data = signing.loads(token, salt=VERIFY_SALT, max_age=VERIFICATION_MAX_AGE)
        user = User.objects.select_for_update().get(pk=data["uid"], is_active=True)
    except (signing.BadSignature, User.DoesNotExist, KeyError, TypeError) as exc:
        # SignatureExpired is a subclass of BadSignature.
        raise InvalidVerificationLink from exc
    if user.email != data["email"]:
        raise InvalidVerificationLink
    if not user.email_verified:
        user.email_verified = True
        user.save(update_fields=["email_verified"])
    return user


# --------------------------------------------------------------------------- login (ACC-3, ACC-6)


def authenticate_with_limits(*, request: HttpRequest, email: str, password: str) -> User:
    """Check the rate limits, then the password. Raises LoginRateLimited or InvalidCredentials.

    The IP limit counts every attempt. The account attempt is counted *before* the (slow)
    password check, in one atomic increment, so parallel requests can't all slip under the limit;
    a success clears the counter, so in effect only failures accumulate. A locked account is
    refused before its password is checked. Counters exist for any email string, whether or not
    an account has it, so the lockout doesn't reveal which emails are registered.
    """
    email = normalize_email(email)
    if not ratelimit.allow_ip_attempt(ratelimit.client_ip(request)):
        raise LoginRateLimited
    if not ratelimit.allow_account_attempt(email):
        raise LoginRateLimited
    user = authenticate(request, username=email, password=password)
    if not isinstance(user, User):
        raise InvalidCredentials  # the attempt is already counted
    ratelimit.reset_account(email)
    return user


def password_was_reset(*, user: User) -> None:
    """Lift any login lockout: the owner has just proved control of the mailbox (ACC-4/ACC-6)."""
    ratelimit.reset_account(user.email)


# --------------------------------------------------------------------------- password reset (ACC-4)


def request_password_reset_limited(*, email: str, base_url: str, ip: str) -> None:
    """The reset form: request_password_reset behind the Phase 11 limits (3 an hour per email,
    10 per IP). Raises EmailRateLimited. Counts any email, registered or not, so being refused
    says nothing about whether an account exists."""
    if not ratelimit.allow_password_reset(email=normalize_email(email), ip=ip):
        raise EmailRateLimited
    request_password_reset(email=email, base_url=base_url)


def request_password_reset(*, email: str, base_url: str) -> None:
    """Email a reset link if an active account with a password has this email; else do nothing.

    The caller shows the same "check your email" page either way, so nobody can probe which
    emails are registered. The link uses Django's token generator: it expires after
    PASSWORD_RESET_TIMEOUT (1 hour) and works once, because the token hashes the password and
    the last login, and setting the new password changes the hash.
    """
    user = User.objects.filter(email__iexact=normalize_email(email), is_active=True).first()
    if user is None or not user.has_usable_password():
        return
    path = reverse(
        "accounts:password_reset_confirm",
        kwargs={
            "uidb64": urlsafe_base64_encode(force_bytes(user.pk)),
            "token": default_token_generator.make_token(user),
        },
    )
    notifications.send_email(
        to=user.email, template="password_reset", context={"url": _absolute(base_url, path)}
    )


# --------------------------------------------------------------------------- address book (ACC-5)


@dataclass(frozen=True)
class AddressData:
    name: str
    phone: str
    address_line: str
    area: str
    district: str


def _locked_addresses(user_id: int) -> list[Address]:
    """Lock the user's whole address book, so default changes can't race each other."""
    return list(Address.objects.select_for_update().filter(user_id=user_id).order_by("pk"))


def _get(addresses: list[Address], address_id: int) -> Address:
    for address in addresses:
        if address.pk == address_id:
            return address
    raise AddressNotFound(address_id)


def _make_default(addresses: list[Address], target: Address) -> None:
    # Clear the old default first: the one-default constraint is checked per statement.
    for address in addresses:
        if address.is_default and address.pk != target.pk:
            address.is_default = False
            address.save(update_fields=["is_default"])
    if not target.is_default:
        target.is_default = True
        target.save(update_fields=["is_default"])


@transaction.atomic
def add_address(*, user_id: int, data: AddressData, make_default: bool = False) -> Address:
    """Add an address. The first address in the book always becomes the default."""
    addresses = _locked_addresses(user_id)
    address = Address(user_id=user_id, is_default=False, **vars(data))
    address.full_clean(exclude=["user"])
    address.save()
    if make_default or not addresses:
        _make_default(addresses, address)
    return address


@transaction.atomic
def update_address(
    *, user_id: int, address_id: int, data: AddressData, make_default: bool = False
) -> Address:
    """Change an address and optionally make it the default, in one transaction."""
    addresses = _locked_addresses(user_id)
    address = _get(addresses, address_id)
    for field, value in vars(data).items():
        setattr(address, field, value)
    address.full_clean(exclude=["user"])
    address.save()
    if make_default:
        _make_default(addresses, address)
    return address


@transaction.atomic
def set_default_address(*, user_id: int, address_id: int) -> None:
    addresses = _locked_addresses(user_id)
    _make_default(addresses, _get(addresses, address_id))


@transaction.atomic
def delete_address(*, user_id: int, address_id: int) -> None:
    """Delete an address. If it was the default, the most recently added one takes over."""
    addresses = _locked_addresses(user_id)
    address = _get(addresses, address_id)
    # Before delete(): Django sets the deleted instance's pk to None.
    remaining = [a for a in addresses if a.pk != address_id]
    was_default = address.is_default
    address.delete()
    if was_default and remaining:
        newest = max(remaining, key=lambda a: (a.created_at, a.pk))
        _make_default(remaining, newest)
