from datetime import date, timedelta
from typing import Any

from django import forms
from django.utils import timezone

from apps.orders import selectors as orders_selectors
from apps.orders import services as orders_services

REPORT_MAX_DAYS = 366
REPORT_DEFAULT_DAYS = 7


class OrderFilterForm(forms.Form):
    """ADM-2: the fulfilment list's query-string filters."""

    q = forms.CharField(
        required=False,
        max_length=100,
        label="Search",
        help_text="Order number, email or phone",
    )
    status = forms.ChoiceField(
        required=False, choices=[("", "Any status"), *orders_selectors.OrderStatus.choices]
    )
    payment_method = forms.ChoiceField(
        required=False,
        label="Payment",
        choices=[("", "Any payment"), *orders_selectors.PaymentMethod.choices],
    )
    needs_review = forms.BooleanField(required=False, label="Needs review only")

    def to_filters(self) -> orders_selectors.StaffOrderFilters:
        data = self.cleaned_data if self.is_valid() else {}
        return orders_selectors.StaffOrderFilters(
            status=data.get("status") or "",
            payment_method=data.get("payment_method") or "",
            needs_review=bool(data.get("needs_review")),
            query=data.get("q") or "",
        )


class ReasonForm(forms.Form):
    """Cancel and refund: the reason goes into the status history and the customer's email
    context, so it's required."""

    reason = forms.CharField(
        max_length=200,
        widget=forms.Textarea(attrs={"rows": 2}),
        help_text="Saved in the order history.",
    )


class NoteForm(forms.Form):
    text = forms.CharField(
        label="Add a note",
        max_length=orders_services.NOTE_MAX_LENGTH,
        widget=forms.Textarea(attrs={"rows": 3}),
        help_text="Only staff see notes.",
    )


class ResolveReviewForm(forms.Form):
    note = forms.CharField(
        label="What was done",
        max_length=500,
        widget=forms.Textarea(attrs={"rows": 2}),
        help_text="For example: refunded the difference by hand in the provider's panel.",
    )


def _default_range() -> tuple[date, date]:
    today = timezone.localdate()
    return today - timedelta(days=REPORT_DEFAULT_DAYS - 1), today


class SalesReportForm(forms.Form):
    """ADM-3: a date range in Asia/Dhaka, both days included. Defaults to the last 7 days."""

    start = forms.DateField(label="From", widget=forms.DateInput(attrs={"type": "date"}))
    end = forms.DateField(label="To", widget=forms.DateInput(attrs={"type": "date"}))

    def __init__(self, data: Any = None) -> None:
        start, end = _default_range()
        if not data:
            data = {"start": start.isoformat(), "end": end.isoformat()}
        super().__init__(data)

    def clean(self) -> dict[str, Any]:
        data = super().clean() or {}
        start, end = data.get("start"), data.get("end")
        if start and end:
            if end < start:
                self.add_error("end", "The end date must be on or after the start date.")
            elif (end - start).days + 1 > REPORT_MAX_DAYS:
                self.add_error("end", f"Choose at most {REPORT_MAX_DAYS} days.")
        return data

    def dates(self) -> tuple[date, date] | None:
        if not self.is_valid():
            return None
        return self.cleaned_data["start"], self.cleaned_data["end"]
