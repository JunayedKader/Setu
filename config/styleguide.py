"""`/styleguide`: every design token and component on one page (Phase 8).

Open to everyone when DEBUG is on, and to staff otherwise; anyone else gets a 404, so production
doesn't advertise it (owner decision, 2026-12-01). It only renders demo data and writes nothing.
"""

from dataclasses import dataclass

from django import forms
from django.conf import settings
from django.core.paginator import Paginator
from django.http import Http404, HttpRequest, HttpResponse
from django.shortcuts import render

from apps.catalog.models import Variant
from apps.orders.models import Order
from apps.payments.models import Payment


@dataclass(frozen=True)
class Swatch:
    token: str
    value: str
    use: str


# Mirrors static/css/tokens.css. tests/test_design_tokens.py checks that the two agree, and checks
# the contrast ratios.
COLOURS: list[tuple[str, list[Swatch]]] = [
    (
        "Brand and accent",
        [
            Swatch("--color-brand", "#0f766e", "Primary buttons, links, focus ring"),
            Swatch("--color-brand-hover", "#115e59", "Hover on brand"),
            Swatch("--color-brand-subtle", "#f0fdfa", "Selected and tinted backgrounds"),
            Swatch("--color-accent", "#b45309", "Sale prices (text-safe amber)"),
            Swatch("--color-accent-bright", "#f59e0b", "Decoration only, never text"),
        ],
    ),
    (
        "Neutrals",
        [
            Swatch("--color-text", "#0f172a", "Body text"),
            Swatch("--color-text-muted", "#475569", "Secondary text"),
            Swatch("--color-border-strong", "#64748b", "Input borders"),
            Swatch("--color-border", "#cbd5e1", "Dividers, card edges"),
            Swatch("--color-surface-muted", "#f1f5f9", "Table heads"),
            Swatch("--color-bg", "#f8fafc", "Page background"),
        ],
    ),
    (
        "Feedback",
        [
            Swatch("--color-success-text", "#166534", "Success text"),
            Swatch("--color-warning-text", "#92400e", "Warning text"),
            Swatch("--color-danger-text", "#991b1b", "Error text"),
            Swatch("--color-danger-solid", "#b91c1c", "Danger buttons"),
            Swatch("--color-info-text", "#075985", "Info text"),
        ],
    ),
]

TYPE_SCALE = [
    ("--text-3xl", "1.875rem", "Page title (h1)"),
    ("--text-2xl", "1.5rem", "Section (h2)"),
    ("--text-xl", "1.25rem", "Subsection (h3)"),
    ("--text-lg", "1.125rem", "Card titles, totals"),
    ("--text-base", "1rem", "Body text (16px)"),
    ("--text-sm", "0.875rem", "Help text, table heads, badges"),
    ("--text-xs", "0.75rem", "Rarely: legal small print"),
]

SPACING = ["1", "2", "3", "4", "5", "6", "8", "10", "12"]


def demo_options() -> list[Variant]:
    """Unsaved variants for the option chips: in stock, on sale, low stock, out of stock."""
    return [
        Variant(pk=9001, sku="SG-37", attributes={"size": "37"}, price_paisa=125_000, stock=40),
        Variant(
            pk=9002,
            sku="SG-38",
            attributes={"size": "38"},
            price_paisa=99_000,
            compare_at_price_paisa=125_000,
            stock=12,
        ),
        Variant(pk=9003, sku="SG-39", attributes={"size": "39"}, price_paisa=125_000, stock=3),
        Variant(pk=9004, sku="SG-40", attributes={"size": "40"}, price_paisa=125_000, stock=0),
    ]


class DemoForm(forms.Form):
    """Shows every field state: required, help text, an error, a select, a checkbox."""

    name = forms.CharField(label="Full name", help_text="As it should appear on the parcel.")
    email = forms.EmailField(label="Email")
    phone = forms.CharField(
        label="Mobile number", required=False, help_text="11 digits, e.g. 01712345678."
    )
    district = forms.ChoiceField(
        label="District", choices=[("dhaka", "Dhaka"), ("chattogram", "Chattogram")]
    )
    note = forms.CharField(
        label="Delivery note", required=False, widget=forms.Textarea(attrs={"rows": 3})
    )
    remember = forms.BooleanField(label="Remember me", required=False)


def styleguide(request: HttpRequest) -> HttpResponse:
    if not (settings.DEBUG or (request.user.is_authenticated and request.user.is_staff)):
        raise Http404
    invalid_form = DemoForm(
        data={"name": "Rahim Uddin", "email": "not-an-email", "district": "dhaka"}
    )
    invalid_form.is_valid()  # populate errors for display
    context = {
        "colours": COLOURS,
        "type_scale": TYPE_SCALE,
        "spacing": SPACING,
        "form": DemoForm(),
        "invalid_form": invalid_form,
        "order_statuses": Order.Status.choices,
        "payment_statuses": Payment.Status.choices,
        "page": Paginator(range(100), 10).get_page(3),
        "options": demo_options(),
        "shipping_options": [
            ("dhaka", "Inside Dhaka", "Delivery in 1-2 days", "৳60"),
            ("outside", "Outside Dhaka", "Delivery in 3-5 days", "৳120"),
        ],
    }
    return render(request, "styleguide.html", context)
