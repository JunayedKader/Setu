"""Forms for the staff catalog pages (ADM-5).

Plain Forms, not ModelForms: this app reaches the catalog only through its services and
selectors (module boundary). The services run full_clean(), so the model rules (unique slug and
SKU, CAT-1 depth, compare-at above price) are checked there; `add_service_errors` puts their
messages next to the right field.
"""

import re
from typing import Any

from django import forms
from django.core.exceptions import ValidationError
from django.utils.text import slugify

from apps.catalog import selectors as catalog_selectors

# Up to ৳99,99,99,999.99 is far beyond any price; the limit keeps the number sane.
_TAKA = re.compile(r"^(\d{1,10})(?:\.(\d{1,2}))?$")


def taka_text(paisa: int | None) -> str:
    """Paisa as the text a price field shows: 125000 → "1250", 125050 → "1250.50"."""
    if paisa is None:
        return ""
    whole, fraction = divmod(paisa, 100)
    return f"{whole}.{fraction:02d}" if fraction else str(whole)


class TakaField(forms.Field):
    """A price typed in taka ("1,250", "1250.5", "৳1250.50") → integer paisa.

    Parsed as text, never through float or Decimal (CLAUDE.md: money is integer paisa).
    """

    widget = forms.TextInput(attrs={"inputmode": "decimal", "maxlength": "20"})

    def to_python(self, value: Any) -> int | None:
        text = str(value or "").replace(",", "").replace("৳", "").strip()
        if len(text) > 20:
            raise ValidationError("Enter an amount in taka, like 1250 or 1250.50.", code="invalid")
        if not text:
            return None
        match = _TAKA.match(text)
        if not match:
            raise ValidationError("Enter an amount in taka, like 1250 or 1250.50.", code="invalid")
        whole, fraction = match.groups()
        paisa = int(whole) * 100 + int((fraction or "0").ljust(2, "0"))
        if paisa <= 0:
            raise ValidationError("The amount must be more than ৳0.", code="min_value")
        return paisa

    def prepare_value(self, value: Any) -> Any:
        return taka_text(value) if isinstance(value, int) else value


def add_service_errors(
    form: forms.Form, error: ValidationError, field_map: dict[str, str] | None = None
) -> None:
    """Show a service's ValidationError on the form: model field names are mapped to form
    fields (e.g. price_paisa → price); anything else becomes a form-wide error."""
    field_map = field_map or {}
    if not hasattr(error, "error_dict"):
        form.add_error(None, error)
        return
    for field, errors in error.message_dict.items():
        name = field_map.get(field, field)
        form.add_error(name if name in form.fields else None, errors)


def _slug_or_name(form: forms.Form) -> str:
    """An empty slug is made from the name (shown to staff after saving)."""
    data = form.cleaned_data
    slug = data.get("slug") or slugify(data.get("name") or "")
    if not slug:
        raise ValidationError({"slug": "Enter a slug (letters, numbers and hyphens)."})
    return slug


# ---------------------------------------------------------------------------- categories
class CategoryForm(forms.Form):
    name = forms.CharField(max_length=100)
    slug = forms.SlugField(
        max_length=120,
        required=False,
        help_text="Used in the shop's address. Leave empty to make it from the name.",
    )
    parent = forms.TypedChoiceField(
        required=False,
        coerce=int,
        empty_value=None,
        label="Parent category",
        help_text="Categories are at most two levels deep, so only top-level ones are listed.",
    )

    def __init__(self, *args: Any, category_id: int | None = None, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        self.fields["parent"].choices = [  # type: ignore[attr-defined]
            ("", "None (top level)"),
            *catalog_selectors.parent_choices(exclude_id=category_id),
        ]

    def clean(self) -> dict[str, Any]:
        data = super().clean() or {}
        if "name" in data:
            data["slug"] = _slug_or_name(self)
        return data


# ---------------------------------------------------------------------------- products
STATUS_CHOICES = [("", "Active and inactive"), ("active", "Active"), ("inactive", "Inactive")]


class ProductFilterForm(forms.Form):
    q = forms.CharField(
        required=False, max_length=100, label="Search", help_text="Name, slug or SKU"
    )
    category = forms.TypedChoiceField(required=False, coerce=int, empty_value=None)
    status = forms.ChoiceField(required=False, choices=STATUS_CHOICES)

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        self.fields["category"].choices = [  # type: ignore[attr-defined]
            ("", "Any category"),
            *catalog_selectors.category_choices(),
        ]

    def to_filters(self) -> catalog_selectors.StaffProductFilters:
        data = self.cleaned_data if self.is_valid() else {}
        return catalog_selectors.StaffProductFilters(
            query=data.get("q") or "",
            category_id=data.get("category"),
            status=data.get("status") or "",
        )


class ProductForm(forms.Form):
    name = forms.CharField(max_length=200)
    slug = forms.SlugField(
        max_length=220,
        required=False,
        help_text="Used in the product's address. Leave empty to make it from the name. "
        "Changing it breaks old links to the product.",
    )
    description = forms.CharField(required=False, widget=forms.Textarea(attrs={"rows": 6}))
    category = forms.TypedChoiceField(coerce=int)
    is_active = forms.BooleanField(
        required=False,
        initial=True,
        label="Active",
        help_text="Customers see an active product once it has at least one active variant.",
    )

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        self.fields["category"].choices = [  # type: ignore[attr-defined]
            ("", "Choose a category"),
            *catalog_selectors.category_choices(),
        ]

    def clean(self) -> dict[str, Any]:
        data = super().clean() or {}
        if "name" in data:
            data["slug"] = _slug_or_name(self)
        return data


# ---------------------------------------------------------------------------- variants
# Attributes the form edits; any other key a variant has (e.g. "storage" from the seed data)
# is kept as it is.
FORM_ATTRIBUTES = ("size", "colour")
VARIANT_FIELD_MAP = {"price_paisa": "price", "compare_at_price_paisa": "compare_at_price"}


class VariantForm(forms.Form):
    sku = forms.CharField(max_length=64, label="SKU", help_text="Must be unique.")
    size = forms.CharField(max_length=50, required=False)
    colour = forms.CharField(max_length=50, required=False)
    price = TakaField(label="Price (৳)", help_text="Including VAT.")
    compare_at_price = TakaField(
        required=False,
        label="Compare-at price (৳)",
        help_text="Optional “was” price, shown struck through. Must be higher than the price.",
    )

    def attributes(self, existing: dict[str, str] | None = None) -> dict[str, str]:
        attributes = {k: v for k, v in (existing or {}).items() if k not in FORM_ATTRIBUTES}
        for key in FORM_ATTRIBUTES:
            value = self.cleaned_data.get(key, "").strip()
            if value:
                attributes[key] = value
        return attributes

    @staticmethod
    def initial_for(variant: Any) -> dict[str, Any]:
        return {
            "sku": variant.sku,
            "size": variant.attributes.get("size", ""),
            "colour": variant.attributes.get("colour", ""),
            "price": variant.price_paisa,
            "compare_at_price": variant.compare_at_price_paisa,
        }


MAX_STOCK_CHANGE = 100_000


class StockAdjustmentForm(forms.Form):
    """INV-4: stock changes by an amount with a reason, never by typing a new number."""

    change = forms.IntegerField(
        min_value=-MAX_STOCK_CHANGE,
        max_value=MAX_STOCK_CHANGE,
        label="Change",
        help_text="Units to add (for example 20) or remove (for example -3).",
        widget=forms.NumberInput(attrs={"inputmode": "numeric"}),
    )
    reason = forms.CharField(
        max_length=255, help_text="For example: delivery from supplier, damaged, stock count."
    )

    def clean_change(self) -> int:
        change: int = self.cleaned_data["change"]
        if change == 0:
            raise ValidationError("Enter a change other than 0.")
        return change


# ---------------------------------------------------------------------------- photos
_ACCEPT = "image/jpeg,image/png,image/webp"
_PHOTO_HELP = "JPEG, PNG or WebP, at most 5 MB."
_ALT_HELP = (
    "Describe the photo for people who can't see it, for example “Blue cotton shirt, front”."
)


class ImageUploadForm(forms.Form):
    image = forms.FileField(
        label="Photo", help_text=_PHOTO_HELP, widget=forms.FileInput(attrs={"accept": _ACCEPT})
    )
    alt_text = forms.CharField(max_length=200, label="Alt text", help_text=_ALT_HELP)


class ImageReplaceForm(forms.Form):
    image = forms.FileField(
        label="New photo", help_text=_PHOTO_HELP, widget=forms.FileInput(attrs={"accept": _ACCEPT})
    )


class AltTextForm(forms.Form):
    alt_text = forms.CharField(max_length=200, label="Alt text", help_text=_ALT_HELP)
