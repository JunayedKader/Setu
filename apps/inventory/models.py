"""Data and simple properties only. Business logic belongs in services.py.

Stock model (PLAN.md): Variant.stock is available stock. Reserving decrements it and creates an
active reservation; payment commits it; expiry or cancellation releases it (adds it back).
"""

from typing import ClassVar

from django.db import models
from django.db.models import Q


class StockReservation(models.Model):
    class Status(models.TextChoices):
        ACTIVE = "active", "Active"
        COMMITTED = "committed", "Committed"
        RELEASED = "released", "Released"

    order = models.ForeignKey(
        "orders.Order", on_delete=models.PROTECT, related_name="stock_reservations"
    )
    variant = models.ForeignKey("catalog.Variant", on_delete=models.PROTECT, related_name="+")
    quantity = models.PositiveIntegerField()
    status = models.CharField(max_length=16, choices=Status.choices, default=Status.ACTIVE)
    expires_at = models.DateTimeField()
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        constraints: ClassVar = [
            models.UniqueConstraint(
                fields=["order", "variant"], name="inventory_reservation_unique_line"
            ),
            models.CheckConstraint(
                condition=Q(quantity__gte=1), name="inventory_reservation_quantity_gte_1"
            ),
        ]
        indexes: ClassVar = [
            # The expiry job (Phase 5) scans active reservations by expiry time.
            models.Index(fields=["status", "expires_at"], name="inventory_res_status_exp_idx"),
        ]

    def __str__(self) -> str:
        return f"{self.quantity} x {self.variant_id} for order {self.order_id} ({self.status})"


class StockAdjustment(models.Model):
    """Audit log of manual stock changes (INV-4)."""

    variant = models.ForeignKey(
        "catalog.Variant", on_delete=models.PROTECT, related_name="stock_adjustments"
    )
    delta = models.IntegerField()
    reason = models.CharField(max_length=255)
    actor = models.CharField(max_length=100)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        constraints: ClassVar = [
            models.CheckConstraint(condition=~Q(delta=0), name="inventory_adjustment_nonzero"),
        ]

    def __str__(self) -> str:
        return f"{self.variant_id} {self.delta:+d} ({self.reason})"
