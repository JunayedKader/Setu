"""Data and simple properties only. Business logic belongs in services.py."""

from collections.abc import Iterable
from typing import Any, ClassVar

from django.contrib.auth.base_user import AbstractBaseUser, BaseUserManager
from django.contrib.auth.models import PermissionsMixin
from django.db import models
from django.db.models import Q
from django.db.models.functions import Lower
from django.utils import timezone

from apps.accounts.permissions import role_has_module_perms, role_has_perm
from apps.accounts.validators import bd_phone


class UserManager(BaseUserManager["User"]):
    """Creates users keyed by email. Emails are stored lower-cased so lookups are simple."""

    use_in_migrations = True

    def _create(self, email: str, password: str | None, **extra: Any) -> "User":
        if not email:
            raise ValueError("Users must have an email address")
        user = self.model(email=self.normalize_email(email).lower(), **extra)
        user.set_password(password)
        user.save(using=self._db)
        return user

    def create_user(self, email: str, password: str | None = None, **extra: Any) -> "User":
        extra.setdefault("role", User.Role.CUSTOMER)
        extra.setdefault("is_superuser", False)
        return self._create(email, password, **extra)

    def create_superuser(self, email: str, password: str | None = None, **extra: Any) -> "User":
        extra["role"] = User.Role.ADMIN
        extra["is_superuser"] = True
        extra.setdefault("email_verified", True)
        return self._create(email, password, **extra)

    def get_by_natural_key(self, username: str | None) -> "User":
        # Case-insensitive login (ACC-1).
        return self.get(email__iexact=username)


class User(AbstractBaseUser, PermissionsMixin):
    """Custom user with email login. Must stay the first accounts migration."""

    class Role(models.TextChoices):
        CUSTOMER = "customer", "Customer"
        STAFF = "staff", "Staff"
        ADMIN = "admin", "Admin"

    # unique=True is required by Django for USERNAME_FIELD; the Lower() constraint below is
    # what actually enforces case-insensitive uniqueness (ACC-1).
    email = models.EmailField(max_length=254, unique=True)
    email_verified = models.BooleanField(default=False)
    role = models.CharField(max_length=16, choices=Role.choices, default=Role.CUSTOMER)
    is_active = models.BooleanField(default=True)
    date_joined = models.DateTimeField(default=timezone.now)

    objects: ClassVar[UserManager] = UserManager()

    USERNAME_FIELD = "email"
    EMAIL_FIELD = "email"
    REQUIRED_FIELDS: ClassVar[list[str]] = []

    class Meta:
        constraints: ClassVar = [
            # Unique regardless of case (ACC-1): "A@x.com" and "a@x.com" are one account.
            models.UniqueConstraint(Lower("email"), name="accounts_user_email_ci_unique"),
        ]

    def __str__(self) -> str:
        return self.email

    @property
    def is_staff(self) -> bool:
        # Derived from role so the two can never disagree. Django admin reads this.
        return self.role in (self.Role.STAFF, self.Role.ADMIN)

    @property
    def is_admin(self) -> bool:
        return self.role == self.Role.ADMIN

    # ADM-4: permissions come from the role only (accounts/permissions.py). These replace
    # PermissionsMixin's versions, so `is_superuser`, groups and per-user permissions grant
    # nothing on their own: a superuser is simply someone whose role is admin.
    def has_perm(self, perm: str, obj: object = None) -> bool:
        return self.is_active and role_has_perm(self.role, perm)

    def has_perms(self, perm_list: Iterable[str], obj: object = None) -> bool:
        return all(self.has_perm(perm, obj) for perm in perm_list)

    def has_module_perms(self, app_label: str) -> bool:
        return self.is_active and role_has_module_perms(self.role, app_label)


class Address(models.Model):
    """A saved address in a customer's address book (ACC-5)."""

    user = models.ForeignKey(User, on_delete=models.CASCADE, related_name="addresses")
    name = models.CharField(max_length=100)
    phone = models.CharField(max_length=11, validators=[bd_phone])
    address_line = models.CharField(max_length=255)
    area = models.CharField(max_length=100)
    district = models.CharField(max_length=100)
    is_default = models.BooleanField(default=False)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        constraints: ClassVar = [
            models.UniqueConstraint(
                fields=["user"],
                condition=Q(is_default=True),
                name="accounts_address_one_default_per_user",
            ),
        ]

    def __str__(self) -> str:
        return f"{self.name}, {self.area}, {self.district}"
