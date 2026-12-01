"""Payments and provider events in the admin: Admin only, read-only.

SPEC §2: staff have no access to payment data, so staff hold no payments permission. Payloads
are stored with secrets removed (PAY-9); nothing here can change a payment: money moves only
through payments.services (webhooks, reconciliation, refunds).
"""

from typing import Any

from django.contrib import admin
from django.http import HttpRequest

from apps.payments.models import Payment, PaymentEvent
from config.admin import LoggedModelAdmin


class _ReadOnly(LoggedModelAdmin):
    def has_add_permission(self, request: HttpRequest) -> bool:
        return False

    def has_change_permission(self, request: HttpRequest, obj: Any = None) -> bool:
        return False

    def has_delete_permission(self, request: HttpRequest, obj: Any = None) -> bool:
        return False


class PaymentEventInline(admin.TabularInline):  # type: ignore[type-arg]
    model = PaymentEvent
    extra = 0
    can_delete = False
    fields = ("received_at", "provider_event_id", "signature_valid", "payload")
    readonly_fields = fields

    def has_add_permission(self, request: HttpRequest, obj: Any = None) -> bool:
        return False

    def has_change_permission(self, request: HttpRequest, obj: Any = None) -> bool:
        return False


@admin.register(Payment)
class PaymentAdmin(_ReadOnly):
    list_display = ("provider_txn_id", "order", "provider", "amount_paisa", "status", "created_at")
    list_filter = ("status", "provider")
    list_select_related = ("order",)
    search_fields = ("provider_txn_id", "order__number")
    date_hierarchy = "created_at"
    inlines = (PaymentEventInline,)


@admin.register(PaymentEvent)
class PaymentEventAdmin(_ReadOnly):
    """Every webhook/IPN received, including rejected ones (PAY-5)."""

    list_display = ("received_at", "provider", "provider_event_id", "signature_valid", "payment")
    list_filter = ("provider", "signature_valid")
    list_select_related = ("payment",)
    search_fields = ("provider_event_id", "payment__provider_txn_id")
    date_hierarchy = "received_at"
