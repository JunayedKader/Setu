"""User accounts in the admin: Admin only (SPEC §2: "including staff accounts").

Staff have no permission on users, so they never see emails, password hashes or the password
change form here. What someone may do comes from their role alone (accounts/permissions.py),
so the form edits the role and hides Django's superuser, groups and per-user permissions.
"""

from django.contrib import admin
from django.contrib.auth.admin import UserAdmin as DjangoUserAdmin
from django.contrib.auth.forms import BaseUserCreationForm, UserChangeForm
from django.contrib.auth.models import Group
from django.core.exceptions import ValidationError

from apps.accounts.models import User
from config.admin import LoggedModelAdmin

# Groups grant nothing in Setu (roles do), so they'd only confuse.
admin.site.unregister(Group)


class AccountCreationForm(BaseUserCreationForm):  # type: ignore[type-arg]
    class Meta:
        model = User
        fields = ("email", "role")

    def clean_email(self) -> str:
        email = str(self.cleaned_data["email"]).strip().lower()
        if User.objects.filter(email__iexact=email).exists():  # ACC-1, case-insensitive
            raise ValidationError("An account with this email already exists.")
        return email


class AccountChangeForm(UserChangeForm):  # type: ignore[type-arg]
    class Meta:
        model = User
        fields = ("email", "role", "is_active", "email_verified")

    def clean_email(self) -> str:
        email = str(self.cleaned_data["email"]).strip().lower()
        if User.objects.filter(email__iexact=email).exclude(pk=self.instance.pk).exists():
            raise ValidationError("An account with this email already exists.")
        return email


@admin.register(User)
class UserAdmin(LoggedModelAdmin, DjangoUserAdmin):  # type: ignore[type-arg]
    form = AccountChangeForm
    add_form = AccountCreationForm
    list_display = ("email", "role", "is_active", "email_verified", "date_joined", "last_login")
    list_filter = ("role", "is_active", "email_verified")
    search_fields = ("email",)
    ordering = ("email",)
    filter_horizontal = ()
    readonly_fields = ("date_joined", "last_login")
    fieldsets = (
        (None, {"fields": ("email", "password")}),
        ("Access", {"fields": ("role", "is_active", "email_verified")}),
        ("Dates", {"fields": ("date_joined", "last_login")}),
    )
    add_fieldsets = (
        (None, {"classes": ("wide",), "fields": ("email", "role", "password1", "password2")}),
    )
