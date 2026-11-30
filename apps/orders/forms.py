from django import forms
from django.core.validators import RegexValidator

bd_phone = RegexValidator(r"^01\d{9}$", "Enter a Bangladeshi mobile number: 01XXXXXXXXX.")


class CheckoutForm(forms.Form):
    """Guest checkout for the walking skeleton. Phase 5 builds the multi-step flow (ORD-1)."""

    email = forms.EmailField()
    phone = forms.CharField(max_length=11, validators=[bd_phone])
    name = forms.CharField(max_length=100)
    address_line = forms.CharField(max_length=255)
    area = forms.CharField(max_length=100)
    district = forms.CharField(max_length=100)
    zone = forms.ChoiceField(choices=[("dhaka", "Inside Dhaka"), ("outside", "Outside Dhaka")])
