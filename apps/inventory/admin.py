"""Django admin for stock (INV-4).

Adding an adjustment calls inventory.services.adjust_stock, which changes Variant.stock with an
atomic conditional UPDATE and writes this log row. Adjustments are an audit log, so they can't
be edited or deleted here.
"""

from typing import Any

from django import forms
from django.contrib import admin, messages
from django.http import HttpRequest

from apps.inventory import services
from apps.inventory.models import StockAdjustment
from config.admin import LoggedModelAdmin


class StockAdjustmentForm(forms.ModelForm):  # type: ignore[type-arg]
    class Meta:
        model = StockAdjustment
        fields = ("variant", "delta", "reason")
        help_texts = {  # noqa: RUF012 — Django form API
            "delta": "Units to add (positive) or remove (negative), e.g. 10 or -3.",
            "reason": "Why, e.g. 'restock from supplier' or 'damaged in storage'.",
        }

    def clean(self) -> dict[str, Any]:
        data = super().clean() or {}
        variant, delta = data.get("variant"), data.get("delta")
        if delta == 0:
            self.add_error("delta", "Enter a non-zero change.")
        elif variant is not None and delta is not None and variant.stock + delta < 0:
            # Friendly early check; the service's conditional UPDATE is what actually
            # guarantees stock never goes below zero (INV-1).
            self.add_error("delta", f"Only {variant.stock} in stock; can't remove {-delta}.")
        return data


@admin.register(StockAdjustment)
class StockAdjustmentAdmin(LoggedModelAdmin):
    form = StockAdjustmentForm
    list_display = ("created_at", "variant", "delta", "reason", "actor")
    list_select_related = ("variant",)
    list_filter = ("reason",)
    search_fields = ("variant__sku", "reason", "actor")
    autocomplete_fields = ("variant",)
    date_hierarchy = "created_at"

    def save_model(
        self, request: HttpRequest, obj: StockAdjustment, form: Any, change: bool
    ) -> None:
        # Never obj.save(): the service changes the stock and writes the log row together.
        actor = getattr(request.user, "email", "") or "staff"
        try:
            services.adjust_stock(
                variant_id=obj.variant_id, delta=obj.delta, reason=obj.reason, actor=actor
            )
        except services.InsufficientStock:
            # Lost a race with a checkout between the form check and the update.
            messages.error(request, "Not enough stock any more; nothing was changed.")
            return
        # Point the admin's success message and redirect at the row the service wrote.
        saved = StockAdjustment.objects.filter(variant_id=obj.variant_id).latest("pk")
        obj.pk = saved.pk

    def has_change_permission(self, request: HttpRequest, obj: object = None) -> bool:
        return False  # audit log: read-only

    def has_delete_permission(self, request: HttpRequest, obj: object = None) -> bool:
        return False
