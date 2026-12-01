"""Data and simple properties only. Business logic belongs in services.py.

Orders copy name, SKU and unit price into OrderItem; historical prices are never read from the
catalog. Every order-related foreign key is PROTECT: orders are never deleted.
"""

from typing import ClassVar

from django.conf import settings
from django.db import models
from django.db.models import F, Q


class Order(models.Model):
    class Status(models.TextChoices):
        # Online payment (ORD-5)
        PENDING_PAYMENT = "pending_payment", "Pending payment"
        PAID = "paid", "Paid"
        EXPIRED = "expired", "Expired"
        # Cash on delivery (ORD-5)
        PENDING_CONFIRMATION = "pending_confirmation", "Pending confirmation"
        CONFIRMED = "confirmed", "Confirmed"
        # Shared
        PACKED = "packed", "Packed"
        SHIPPED = "shipped", "Shipped"
        DELIVERED = "delivered", "Delivered"
        CANCELLED = "cancelled", "Cancelled"
        REFUNDED = "refunded", "Refunded"

    class PaymentMethod(models.TextChoices):
        ONLINE = "online", "Online payment"
        COD = "cod", "Cash on delivery"

    # SETU-YYYY-NNNNNN (ORD-4). Generated in services from a Postgres sequence.
    number = models.CharField(max_length=20, unique=True)
    user = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.PROTECT,
        null=True,  # null for guest orders
        blank=True,
        related_name="orders",
    )
    status = models.CharField(max_length=32, choices=Status.choices)
    payment_method = models.CharField(max_length=16, choices=PaymentMethod.choices)
    contact_email = models.EmailField()
    contact_phone = models.CharField(max_length=11)
    subtotal_paisa = models.PositiveBigIntegerField()
    shipping_paisa = models.PositiveBigIntegerField()
    total_paisa = models.PositiveBigIntegerField()
    shipping_address = models.JSONField()  # snapshot at order time
    # Something needs a human (PAY-6 amount mismatch, a late payment that was refunded, a refund
    # that failed). Set only through orders.services.flag_for_review.
    needs_review = models.BooleanField(default=False)
    review_reason = models.CharField(max_length=255, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        constraints: ClassVar = [
            models.CheckConstraint(
                condition=Q(total_paisa=F("subtotal_paisa") + F("shipping_paisa")),
                name="orders_order_total_is_sum",
            ),
        ]

    def __str__(self) -> str:
        return self.number


class OrderItem(models.Model):
    order = models.ForeignKey(Order, on_delete=models.PROTECT, related_name="items")
    # Kept for reporting and reorder; the snapshot fields below are the source of truth.
    variant = models.ForeignKey("catalog.Variant", on_delete=models.PROTECT, related_name="+")
    product_name = models.CharField(max_length=200)
    sku = models.CharField(max_length=64)
    unit_price_paisa = models.PositiveBigIntegerField()
    quantity = models.PositiveIntegerField()

    class Meta:
        constraints: ClassVar = [
            models.CheckConstraint(condition=Q(quantity__gte=1), name="orders_item_quantity_gte_1"),
        ]

    def __str__(self) -> str:
        return f"{self.quantity} x {self.sku}"

    @property
    def line_total_paisa(self) -> int:
        return self.unit_price_paisa * self.quantity


class OrderStatusEvent(models.Model):
    """Every status change: when, who, why (ORD-6). from_status is blank on creation."""

    order = models.ForeignKey(Order, on_delete=models.PROTECT, related_name="status_events")
    from_status = models.CharField(max_length=32, choices=Order.Status.choices, blank=True)
    to_status = models.CharField(max_length=32, choices=Order.Status.choices)
    actor = models.CharField(max_length=100)  # e.g. "customer", "system:webhook", staff email
    reason = models.CharField(max_length=255, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering: ClassVar = ["created_at", "pk"]

    def __str__(self) -> str:
        return f"{self.order_id}: {self.from_status or '-'} -> {self.to_status}"


class OrderNote(models.Model):
    """An internal staff note on an order (ADM-2). Append-only; never shown to the customer."""

    order = models.ForeignKey(Order, on_delete=models.PROTECT, related_name="notes")
    author = models.CharField(max_length=254)  # staff email
    text = models.TextField(max_length=1000)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering: ClassVar = ["created_at", "pk"]

    def __str__(self) -> str:
        return f"{self.order_id}: note by {self.author}"
