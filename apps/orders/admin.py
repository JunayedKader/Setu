"""Read-only Order admin: a searchable record of orders, lines and status history.

Orders are moved in the staff fulfilment view (/staff/orders/, ADM-2), which checks each
transition, logs it (ADM-4) and handles notes, the review flag and the packing slip. Nothing is
edited here. (Phase 7's transition actions were a stopgap; the fulfilment view replaced them.)
"""

from typing import Any

from django.contrib import admin
from django.http import HttpRequest
from django.urls import reverse
from django.utils.html import format_html

from apps.orders.models import Order, OrderItem, OrderNote, OrderStatusEvent
from config.admin import LoggedModelAdmin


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


class OrderNoteInline(_ReadOnlyInline):
    model = OrderNote
    fields = ("created_at", "author", "text")
    readonly_fields = ("created_at",)


@admin.register(Order)
class OrderAdmin(LoggedModelAdmin):
    list_display = (
        "number",
        "created_at",
        "status",
        "payment_method",
        "total_paisa",
        "contact_email",
        "needs_review",
        "fulfilment",
    )
    list_filter = ("needs_review", "status", "payment_method")
    search_fields = ("number", "contact_email", "contact_phone")
    date_hierarchy = "created_at"
    inlines = (OrderItemInline, OrderStatusEventInline, OrderNoteInline)

    @admin.display(description="Fulfilment")
    def fulfilment(self, obj: Order) -> str:
        return format_html(
            '<a href="{}">Open</a>', reverse("staff:order_detail", args=[obj.number])
        )

    def has_add_permission(self, request: HttpRequest) -> bool:
        return False

    def has_change_permission(self, request: HttpRequest, obj: Any = None) -> bool:
        return False  # read-only; status changes only through services

    def has_delete_permission(self, request: HttpRequest, obj: Any = None) -> bool:
        return False
