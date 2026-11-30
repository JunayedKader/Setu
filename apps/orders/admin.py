"""Minimal, read-only Order admin with one action per staff transition (ORD-5).

A stopgap until Phase 9 (ADM-2) builds the real fulfilment view. Orders are never edited here:
every status change goes through orders.services (or payments.services when money is
involved), which checks the transition, records it (ORD-6) and emails the customer (NTF-1).
"""

from collections.abc import Callable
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


def _actor(request: HttpRequest) -> str:
    return getattr(request.user, "email", "") or "staff"


def _apply(
    request: HttpRequest,
    queryset: QuerySet[Order],
    change: Callable[[int, str], object],
    *,
    done: str,
    skipped: str,
) -> None:
    """Run `change(order_id, actor)` on each selected order; report which ones moved.

    One transaction per order (the services are atomic), so one refused order doesn't undo the
    others. A service that returns False means "nothing to do" and counts as skipped.
    """
    actor = _actor(request)
    moved: list[str] = []
    refused: list[str] = []
    for order in queryset.order_by("pk"):
        try:
            result = change(order.pk, actor)
        except services.InvalidTransition:
            result = False
        (refused if result is False else moved).append(order.number)
    if moved:
        messages.success(request, f"{done}: {', '.join(moved)}.")
    if refused:
        messages.warning(request, f"{skipped}: {', '.join(refused)}.")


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
    actions = (
        "confirm_cod_orders",
        "pack_orders",
        "ship_orders",
        "deliver_orders",
        "cancel_orders",
        "refund_returns",
    )

    @admin.action(description="Confirm selected COD orders")
    def confirm_cod_orders(self, request: HttpRequest, queryset: QuerySet[Order]) -> None:
        _apply(
            request,
            queryset,
            lambda pk, actor: services.confirm_cod(order_id=pk, actor=actor),
            done="Confirmed",
            skipped="Not confirmed (not a COD order awaiting confirmation)",
        )

    @admin.action(description="Mark selected orders packed")
    def pack_orders(self, request: HttpRequest, queryset: QuerySet[Order]) -> None:
        _apply(
            request,
            queryset,
            lambda pk, actor: services.pack_order(order_id=pk, actor=actor),
            done="Packed",
            skipped="Not packed (not paid or confirmed)",
        )

    @admin.action(description="Mark selected orders shipped")
    def ship_orders(self, request: HttpRequest, queryset: QuerySet[Order]) -> None:
        _apply(
            request,
            queryset,
            lambda pk, actor: services.ship_order(order_id=pk, actor=actor),
            done="Shipped",
            skipped="Not shipped (not packed)",
        )

    @admin.action(description="Mark selected orders delivered")
    def deliver_orders(self, request: HttpRequest, queryset: QuerySet[Order]) -> None:
        _apply(
            request,
            queryset,
            lambda pk, actor: payment_services.deliver_order(order_id=pk, actor=actor),
            done="Delivered",
            skipped="Not delivered (not shipped)",
        )

    @admin.action(description="Cancel selected orders (refunds paid ones)")
    def cancel_orders(self, request: HttpRequest, queryset: QuerySet[Order]) -> None:
        """ORD-5 / PAY-8: stock goes back on sale; refunds run in a Celery task."""
        _apply(
            request,
            queryset,
            lambda pk, actor: payment_services.cancel_order(
                order_id=pk, actor=actor, reason="cancelled by staff", by="staff"
            ),
            done="Cancelled (paid ones are being refunded)",
            skipped="Not cancelled (shipped, delivered or already closed)",
        )

    @admin.action(description="Refund selected returned orders (within 7 days of delivery)")
    def refund_returns(self, request: HttpRequest, queryset: QuerySet[Order]) -> None:
        """ORD-9. Returned goods aren't restocked automatically: use a stock adjustment."""
        _apply(
            request,
            queryset,
            lambda pk, actor: payment_services.refund_return(
                order_id=pk, actor=actor, reason="returned"
            ),
            done="Refunded",
            skipped="Not refunded (not delivered, or the 7-day return window is over)",
        )

    def has_add_permission(self, request: HttpRequest) -> bool:
        return False

    def has_change_permission(self, request: HttpRequest, obj: Any = None) -> bool:
        return False  # read-only; status changes only through services

    def has_delete_permission(self, request: HttpRequest, obj: Any = None) -> bool:
        return False
