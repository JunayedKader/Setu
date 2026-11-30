from typing import Any

from django import forms
from django.contrib.auth import password_validation

from apps.accounts import selectors
from apps.accounts.models import Address, User
from apps.accounts.validators import bd_phone


class RegisterForm(forms.Form):
    email = forms.EmailField(max_length=254)
    password = forms.CharField(
        widget=forms.PasswordInput(attrs={"autocomplete": "new-password"}),
        help_text=password_validation.password_validators_help_text_html(),
    )
    password_confirm = forms.CharField(
        label="Confirm password", widget=forms.PasswordInput(attrs={"autocomplete": "new-password"})
    )

    def clean_email(self) -> str:
        email: str = self.cleaned_data["email"].strip().lower()
        if selectors.email_taken(email):
            raise forms.ValidationError("An account with this email already exists.")
        return email

    def clean(self) -> dict[str, Any]:
        data = super().clean() or {}
        password, confirm = data.get("password"), data.get("password_confirm")
        if password and confirm and password != confirm:
            self.add_error("password_confirm", "The passwords don't match.")
        elif password:
            try:
                # A throwaway, unsaved user lets the similarity validator compare against the email.
                password_validation.validate_password(password, User(email=data.get("email", "")))
            except forms.ValidationError as exc:
                self.add_error("password", exc)
        return data


class LoginForm(forms.Form):
    email = forms.EmailField(max_length=254)
    password = forms.CharField(
        widget=forms.PasswordInput(attrs={"autocomplete": "current-password"})
    )
    remember_me = forms.BooleanField(required=False, label="Remember me")


class PasswordResetRequestForm(forms.Form):
    email = forms.EmailField(max_length=254)


class AddressForm(forms.Form):
    """ACC-5. A plain Form (not ModelForm): the service builds and validates the model."""

    name = forms.CharField(max_length=100)
    phone = forms.CharField(max_length=11, validators=[bd_phone], help_text="Format: 01XXXXXXXXX")
    address_line = forms.CharField(max_length=255)
    area = forms.CharField(max_length=100)
    district = forms.CharField(max_length=100)
    make_default = forms.BooleanField(required=False, label="Make this my default address")

    @classmethod
    def initial_for(cls, address: Address) -> dict[str, Any]:
        fields = ("name", "phone", "address_line", "area", "district")
        return {f: getattr(address, f) for f in fields}
