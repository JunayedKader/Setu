"""Business logic (all writes) for this context.

Other apps call these functions; they never touch this app's models directly.

This module is the ONLY code that writes catalog.Variant.stock (agreed exception to the module
boundary, see the PLAN.md decision log). Every change is an atomic conditional UPDATE whose
affected row count is checked, so stock can never go below zero (INV-1).
"""

from collections.abc import Sequence
from datetime import datetime, timedelta

from django.db import transaction
from django.db.models import F

from apps.catalog.models import Variant
from apps.inventory.models import StockAdjustment, StockReservation

# INV-2: online-payment reservations expire 15 minutes after the order is placed.
ONLINE_RESERVATION_TTL = timedelta(minutes=15)
# INV-5: staff must confirm a COD order within 24 hours, so its stock is held that long.
COD_RESERVATION_TTL = timedelta(hours=24)


class InsufficientStock(Exception):
    """Raised when one or more lines can't be reserved. Nothing is reserved in that case."""

    def __init__(self, variant_ids: Sequence[int]) -> None:
        self.variant_ids = list(variant_ids)
        super().__init__(f"Insufficient stock for variants {self.variant_ids}")


def _take(variant_id: int, quantity: int) -> bool:
    """Atomically take `quantity` units. False if there aren't enough (or no such variant)."""
    updated = Variant.objects.filter(pk=variant_id, stock__gte=quantity).update(
        stock=F("stock") - quantity
    )
    return updated == 1


def reserve(*, order_id: int, lines: Sequence[tuple[int, int]], expires_at: datetime) -> None:
    """Reserve stock for every (variant_id, quantity) line of an order, or for none of them.

    Raises InsufficientStock listing every line that failed (ORD-3); the savepoint is rolled
    back, so no stock is taken.
    """
    if any(qty < 1 for _, qty in lines):
        raise ValueError("Quantities must be at least 1")
    # Lock rows in a consistent (ID) order so two checkouts can't deadlock each other.
    ordered = sorted(lines)
    with transaction.atomic():
        failed = [vid for vid, qty in ordered if not _take(vid, qty)]
        if failed:
            raise InsufficientStock(failed)
        StockReservation.objects.bulk_create(
            StockReservation(order_id=order_id, variant_id=vid, quantity=qty, expires_at=expires_at)
            for vid, qty in ordered
        )


def commit(*, order_id: int) -> int:
    """Mark an order's active reservations committed (INV-3). Returns how many changed.

    Stock was already taken at reservation time, so committing doesn't touch Variant.stock.
    """
    return StockReservation.objects.filter(
        order_id=order_id, status=StockReservation.Status.ACTIVE
    ).update(status=StockReservation.Status.COMMITTED)


def release(*, order_id: int) -> int:
    """Give back the stock of an order's active reservations (expiry, cancellation).

    Marks them released and adds each quantity back to Variant.stock. Returns the number of
    units released; a second call finds no active reservation and returns 0. Committed
    reservations (paid / confirmed orders) are never touched here: see restock().
    """
    return _give_back(order_id, StockReservation.Status.ACTIVE)


def restock(*, order_id: int) -> int:
    """Give back the stock of an order's committed reservations: a paid order was cancelled
    (ORD-5, "stock released"). Same mechanics and guarantees as release()."""
    return _give_back(order_id, StockReservation.Status.COMMITTED)


def _give_back(order_id: int, status: str) -> int:
    released = 0
    with transaction.atomic():
        # Lock the rows (in variant-ID order, like reserve()) so two callers can't both
        # release the same reservation and add its stock back twice.
        active = list(
            StockReservation.objects.select_for_update()
            .filter(order_id=order_id, status=status)
            .order_by("variant_id")
        )
        for reservation in active:
            updated = Variant.objects.filter(pk=reservation.variant_id).update(
                stock=F("stock") + reservation.quantity
            )
            if updated != 1:  # PROTECT makes this impossible; fail loudly if it ever happens
                raise Variant.DoesNotExist(f"Variant {reservation.variant_id} does not exist")
            released += reservation.quantity
        StockReservation.objects.filter(pk__in=[r.pk for r in active]).update(
            status=StockReservation.Status.RELEASED
        )
    return released


def delete_adjustments(*, variant_ids: Sequence[int]) -> list[dict[str, object]]:
    """Remove the stock-adjustment history of variants that are being deleted (ADM-5: an Admin
    deletes a never-ordered product). Returns a copy of every removed row, oldest first, for the
    staff action log, so the INV-4 history isn't lost. Never changes Variant.stock.

    Call only inside the transaction that deletes the variants: if that's refused, the rows
    come back with the rollback.
    """
    rows = StockAdjustment.objects.filter(variant_id__in=list(variant_ids)).order_by(
        "created_at", "pk"
    )
    removed: list[dict[str, object]] = [
        {
            "variant_id": a.variant_id,
            "delta": a.delta,
            "reason": a.reason,
            "actor": a.actor,
            "created_at": a.created_at.isoformat(),
        }
        for a in rows
    ]
    rows.delete()
    return removed


def adjust_stock(*, variant_id: int, delta: int, reason: str, actor: str) -> None:
    """Change stock by `delta` and log who, how much and why (INV-4)."""
    if delta == 0:
        raise ValueError("delta must not be zero")
    with transaction.atomic():
        if delta > 0:
            updated = Variant.objects.filter(pk=variant_id).update(stock=F("stock") + delta)
            if updated != 1:
                raise Variant.DoesNotExist(f"Variant {variant_id} does not exist")
        elif not _take(variant_id, -delta):
            if not Variant.objects.filter(pk=variant_id).exists():
                raise Variant.DoesNotExist(f"Variant {variant_id} does not exist")
            raise InsufficientStock([variant_id])
        StockAdjustment.objects.create(
            variant_id=variant_id, delta=delta, reason=reason, actor=actor
        )
