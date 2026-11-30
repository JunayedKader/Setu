"""Checkout step forms (ORD-1): address → shipping → payment → review."""

from collections.abc import Sequence
from typing import Any, cast

from django import forms

from apps.accounts.selectors import bd_phone

ADDRESS_FIELDS = ("name", "phone", "address_line", "area", "district")
NEW_ADDRESS = "new"


class AddressFields(forms.Form):
    """The shipping address. Its phone is also the order's contact phone."""

    name = forms.CharField(max_length=100)
    phone = forms.CharField(max_length=11, validators=[bd_phone], help_text="01XXXXXXXXX")
    address_line = forms.CharField(max_length=255)
    area = forms.CharField(max_length=100)
    district = forms.CharField(max_length=100)

    def address(self) -> dict[str, str]:
        return {k: self.cleaned_data[k] for k in ADDRESS_FIELDS}


class GuestAddressForm(AddressFields):
    """Guests give an email for the order emails (SPEC §2)."""

    field_order = ("email", *ADDRESS_FIELDS)
    email = forms.EmailField()


class CustomerAddressForm(AddressFields):
    """A saved address from the address book, or a new one (used for this order only).

    The address fields are required only when "new" is chosen.
    """

    field_order = ("saved", *ADDRESS_FIELDS)
    saved = forms.ChoiceField(label="Deliver to", widget=forms.RadioSelect)

    def __init__(self, *args: Any, saved: Sequence[tuple[int, str]], **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        choices = [(str(pk), label) for pk, label in saved] + [(NEW_ADDRESS, "A new address")]
        cast(forms.ChoiceField, self.fields["saved"]).choices = choices
        if not self.is_bound and "saved" not in self.initial:
            self.initial["saved"] = choices[0][0]  # default address first (addresses_for)
        if self.data.get(self.add_prefix("saved")) != NEW_ADDRESS:
            for name in ADDRESS_FIELDS:
                self.fields[name].required = False

    def clean(self) -> dict[str, Any]:
        data = super().clean() or {}
        if data.get("saved") not in (None, NEW_ADDRESS):
            # A saved address: ignore whatever was typed into the new-address fields.
            for name in ADDRESS_FIELDS:
                self.errors.pop(name, None)
        return data


class ShippingForm(forms.Form):
    """SHP-1: the customer picks the zone. Labels carry the price for this cart."""

    zone = forms.ChoiceField(label="Delivery area", widget=forms.RadioSelect)

    def __init__(self, *args: Any, choices: Sequence[tuple[str, str]], **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        cast(forms.ChoiceField, self.fields["zone"]).choices = list(choices)


class PaymentForm(forms.Form):
    """Online payment, plus cash on delivery when the total allows it (PAY-10)."""

    payment_method = forms.ChoiceField(label="Payment method", widget=forms.RadioSelect)

    def __init__(self, *args: Any, choices: Sequence[tuple[str, str]], **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        cast(forms.ChoiceField, self.fields["payment_method"]).choices = list(choices)
