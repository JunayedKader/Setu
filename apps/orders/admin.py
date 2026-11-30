"""Minimal, read-only Order admin with one action: confirm a COD order (INV-5).

Phase 8 (ADM-2) replaces this with the real fulfilment view. Orders are never edited here:
every status change goes through orders.services, which checks the transition and records it.
"""

from typing import Any

from django.contrib import admin, messages
from django.db.models import QuerySet
from django.http import HttpRequest

from apps.orders import services
from apps.orders.models import Order, OrderItem, OrderStatusEvent
from apps.payments import services as payment_services


class _ReadOnlyInline(admin.TabularInline):  # type: ignore[type-arg]
    extra = 0
    can_delete = False

    def has_add_permission(self, request: HttpRequest, obj: Any = None) -> bool:
        return False

    def has_change_permission(self, request: HttpRequest, obj: Any = None) -> bool:
        return False


class OrderItemInline(_ReadOnlyInline):
    model = OrderItem
    fields = ("product_name", "sku", "unit_price_paisa", "quantity")


class OrderStatusEventInline(_ReadOnlyInline):
    model = OrderStatusEvent
    fields = ("created_at", "from_status", "to_status", "actor", "reason")
    readonly_fields = ("created_at",)


@admin.register(Order)
class OrderAdmin(admin.ModelAdmin):  # type: ignore[type-arg]
    list_display = (
        "number",
        "created_at",
        "status",
        "payment_method",
        "total_paisa",
        "contact_email",
        "needs_review",
    )
    list_filter = ("needs_review", "status", "payment_method")
    search_fields = ("number", "contact_email", "contact_phone")
    date_hierarchy = "created_at"
    inlines = (OrderItemInline, OrderStatusEventInline)
    actions = ("confirm_cod_orders", "cancel_and_refund_orders")

    @admin.action(description="Confirm selected COD orders")
    def confirm_cod_orders(self, request: HttpRequest, queryset: QuerySet[Order]) -> None:
        actor = getattr(request.user, "email", "") or "staff"
        confirmed: list[str] = []
        skipped: list[str] = []
        for order in queryset.order_by("pk"):
            try:
                changed = services.confirm_cod(order_id=order.pk, actor=actor)
            except services.InvalidTransition:
                changed = False
            (confirmed if changed else skipped).append(order.number)
        if confirmed:
            messages.success(request, f"Confirmed: {', '.join(confirmed)}.")
        if skipped:
            messages.warning(
                request,
                f"Not confirmed (not a COD order awaiting confirmation): {', '.join(skipped)}.",
            )

    @admin.action(description="Cancel selected paid orders and refund them")
    def cancel_and_refund_orders(self, request: HttpRequest, queryset: QuerySet[Order]) -> None:
        """PAY-8. Stock goes back on sale; the refund runs in a Celery task."""
        actor = getattr(request.user, "email", "") or "staff"
        cancelled: list[str] = []
        skipped: list[str] = []
        for order in queryset.order_by("pk"):
            try:
                payment_services.cancel_and_refund(
                    order_id=order.pk, actor=actor, reason="cancelled by staff"
                )
            except services.InvalidTransition:
                skipped.append(order.number)
            else:
                cancelled.append(order.number)
        if cancelled:
            messages.success(request, f"Cancelled, refund requested: {', '.join(cancelled)}.")
        if skipped:
            messages.warning(request, f"Not cancelled (not paid): {', '.join(skipped)}.")

    def has_add_permission(self, request: HttpRequest) -> bool:
        return False

    def has_change_permission(self, request: HttpRequest, obj: Any = None) -> bool:
        return False  # read-only; status changes only through services

    def has_delete_permission(self, request: HttpRequest, obj: Any = None) -> bool:
        return False
